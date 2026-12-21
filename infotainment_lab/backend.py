"""Linux worker. The Windows GUI invokes it through WSL with argv, never a shell.

Every response is one JSON object. Long operations run off the GUI thread.
Firmware stays in a user-owned, read-only FUSE mount; only dependency setup
requires privilege. Runtime data never belongs to the source repository.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import errno
import io
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import pwd
import shutil
import subprocess
import sys
import time

from core import PACKAGE, atomic_json, load_json, profile_for, public_report, safe_id, sha256_file, validate_image
from simulation import Simulation
from camera_source import source_config, camera_health, FRAME_BYTES, WIDTH, HEIGHT
from browser import MODES, browser_url, media_health
from replay import replay_request, manual_takeover, controls_lock
import config_csv
import display_scale
import market
import vehicle_options
import firmware_files
import debug_logs
import usb_storage
import usb_devices
import network
from vehicle_services import VehicleServices, CAPABILITIES
from host_graphics import selection as graphics_selection

DATA = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "tsla-infotainment-lab"
UNIT = "tsla-infotainment-lab.service"
PACKAGES = ["clang", "libbpf-dev", "bindfs", "fuseiso", "guestmount", "guestfish", "linux-image-amd64", "squashfs-tools", "squashfuse", "fuse3", "fuse-overlayfs", "gcc", "binutils", "libx11-dev", "python3-dbus", "python3-gi",
            "dbus-x11", "xserver-xephyr", "x11-utils", "xdotool", "mesa-utils", "pulseaudio-utils",
            "alsa-utils", "libasound2-plugins", "libnss3", "libgbm1", "libatk-bridge2.0-0", "pkexec",
            "libxkbcommon-x11-0", "libxcb-cursor0", "libegl1", "libgl1", "libglx-mesa0", "python3-pil", "ffmpeg",
            "apparmor", "apparmor-utils", "gstreamer1.0-tools", "gstreamer1.0-alsa", "gstreamer1.0-plugins-base",
            "gstreamer1.0-plugins-good"]
COMMANDS = ["unsquashfs", "squashfuse", "fusermount3", "fuse-overlayfs", "gcc", "readelf", "Xephyr", "xdpyinfo",
            "xdotool", "glxinfo", "dbus-run-session", "systemd-run", "pactl", "ffmpeg", "ffprobe",
            "apparmor_parser", "aa-exec"]


def run(argv, *, timeout=30, check=True, env=None):
    result = subprocess.run([str(a) for a in argv], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout, env=env)
    if check and result.returncode:
        detail = (result.stderr or result.stdout).strip()[-3000:]
        raise RuntimeError(detail or f"{argv[0]} exited with code {result.returncode}")
    return result


def systemctl(*args, check=False):
    return run(["systemctl", "--user", *args], check=check)


def probe() -> dict:
    missing = [c for c in COMMANDS if not shutil.which(c)]
    for module in ("dbus", "gi"):
        if importlib.util.find_spec(module) is None:
            missing.append("python3-" + module)
    if importlib.util.find_spec('PIL') is None:
        missing.append('python3-pil')
    display = bool(os.environ.get("DISPLAY"))
    if display and shutil.which("xdpyinfo"):
        display = run(["xdpyinfo"], timeout=8, check=False).returncode == 0
    is_wsl = "microsoft" in platform.release().lower()
    audio = bool(os.environ.get("PULSE_SERVER") or (Path("/run/user") / str(os.getuid()) / "pulse/native").exists())
    return {"platform": "Windows / WSL2" if is_wsl else "Linux / X11",
            "host_gpu_selection": graphics_selection() if is_wsl else {},
            "architecture": platform.machine(), "missing": missing, "display_available": display,
            "audio_available": audio, "systemd_available": bool(shutil.which("systemctl")) and systemctl("show-environment").returncode == 0,
            "fuse_available": os.access("/dev/fuse", os.R_OK | os.W_OK), "root_user": os.getuid() == 0,
            "runtime_ready": all(os.access(p, os.W_OK) for p in ('/opt/games/run/chromium-cache-files', '/opt/games/run/i2v')),
            "library": load_json(DATA / "library.json", []), "status": status()}


def read_image_text(image: Path, member: str, required=True, max_length=200) -> str:
    result = run(["unsquashfs", "-cat", image, member], timeout=30, check=False)
    if result.returncode and required:
        raise ValueError(f"The image is missing {member}.")
    text = result.stdout.strip()
    if len(text) > max_length:
        raise ValueError("Unexpected firmware metadata length.")
    return text if result.returncode == 0 else ""


def import_image(filename: str) -> dict:
    if not shutil.which("unsquashfs"):
        raise RuntimeError("Install the runtime dependencies before importing firmware.")
    image = validate_image(Path(filename))
    version = read_image_text(image, "etc/customer-version", required=False)
    if version:
        variant = read_image_text(image, "etc/product-variants")
        if not variant:
            product = read_image_text(image, "etc/product", required=False)
            platform_name = read_image_text(image, "etc/product-platform", required=False)
            variant = f"{product}_{platform_name}" if product and platform_name else "unknown"
        profile = profile_for(version, variant)
        kind = "firmware"
    else:
        # Map VERSION files include a release on the first line followed by
        # build details. Keep firmware metadata limits separate from these.
        metadata = read_image_text(image, "VERSION", max_length=16384)
        version = metadata.splitlines()[0].strip() if metadata else ''
        engine = read_image_text(image, "NAVENGINE")
        match = re.fullmatch(r'(NA|EU)-\d{4}(?:\.\d+){1,3}(?:-[A-Za-z0-9]+)?', version)
        if not match or engine != "TeslaMaps":
            raise ValueError("Use a North America (NA-) or Europe (EU-) TeslaMaps SquashFS image.")
        variant = {'NA': 'North America', 'EU': 'Europe'}[match.group(1)]
        profile, kind = None, "map"
    digest = sha256_file(image)
    item = {"id": digest[:16], "sha256": digest, "path": str(image), "filename": image.name,
            "bytes": image.stat().st_size, "mtime_ns": image.stat().st_mtime_ns,
            "version": version, "variant": variant, "kind": kind,
            "profile": profile["id"] if profile else None,
            "supported": bool(profile) or kind == "map", "imported_at": time.time()}
    library = load_json(DATA / "library.json", [])
    library = [entry for entry in library if entry["id"] != item["id"]] + [item]
    atomic_json(DATA / "library.json", library)
    return item


def library_item(identifier: str) -> dict:
    safe_id(identifier)
    item = next((entry for entry in load_json(DATA / "library.json", []) if entry["id"] == identifier), None)
    if not item:
        raise ValueError("Import this image again; it is not in the library.")
    image = validate_image(Path(item["path"]))
    info = image.stat()
    if info.st_size != item["bytes"] or info.st_mtime_ns != item["mtime_ns"]:
        raise ValueError("This image changed after import. Re-import it before starting.")
    return item


def release_mount(mount: Path) -> bool:
    """Unmount one of this application's own FUSE mounts; True once it is gone.

    A process that still has files open (a Console shell, a firmware process that
    outlived the service) makes a plain unmount fail as busy. The image is mounted
    read-only, so a lazy unmount is safe: the path detaches now and the FUSE daemon
    exits when the last of those processes lets go. A dead mount ("transport
    endpoint is not connected") is cleared the same way.
    """
    for flags in ([], ["-z"]):
        if not os.path.ismount(mount) and not stale_mount(mount):
            return True
        run(["fusermount3", "-u", *flags, mount], check=False)
    return not os.path.ismount(mount) and not stale_mount(mount)


def stale_mount(mount: Path) -> bool:
    try:
        os.stat(mount)
    except OSError as error:
        return error.errno == errno.ENOTCONN
    return False


def mounted_image(item: dict) -> Path:
    mount = DATA / "mounts" / safe_id(item["id"])
    if stale_mount(mount):  # left behind by a squashfuse that died; mount the image again
        release_mount(mount)
    mount.mkdir(parents=True, exist_ok=True)
    if not os.path.ismount(mount):
        if any(mount.iterdir()):
            raise RuntimeError("The firmware mount directory is not empty. No files were changed.")
        run(["squashfuse", "-o", "ro,nosuid,nodev", item["path"], mount], timeout=30)
    return mount


def firmware_replacements(identifier, operation='list', target=None, filename=None, vm_directory=None):
    item = library_item(identifier)
    if item['kind'] != 'firmware':
        raise ValueError('Select a firmware image before managing replacements.')
    with firmware_files.lock(DATA):
        upper = firmware_files.tree(DATA, identifier)
        if operation != 'list':
            phase = status().get('phase')
            config = session_config(require_active=False)
            if phase in ('starting', 'running', 'degraded', 'stopping') and config.get('firmware_id') == identifier:
                raise RuntimeError('Stop this firmware session before editing its replacements.')
            view = DATA / 'views' / identifier
            if not release_mount(view):
                raise RuntimeError('The previous replacement view could not be released.')
            from qemu_runtime import read_state, process_identity
            directory = Path(vm_directory) if vm_directory else DATA / 'virtual-desktop'
            state = read_state(directory)
            identity = state.get('process', {})
            if identity and process_identity(identity.get('pid')) == identity:
                launched = state.get('files', {}).get('firmware')
                if launched and Path(launched).resolve() == Path(item['path']).resolve():
                    raise RuntimeError('Stop this firmware VM before editing its replacements.')
        if operation == 'put':
            values = firmware_files.put(DATA, identifier, mounted_image(item), target, filename)
        elif operation == 'remove':
            values = firmware_files.remove(DATA, identifier, target)
        elif operation == 'list':
            values = firmware_files.entries(upper)
        else:
            raise ValueError('Unknown replacement operation.')
        return {'id': identifier, 'files': values}


def firmware_view(item, root, single_display=False):
    upper = firmware_files.tree(DATA, item['id'])
    mount = firmware_files.private_directory(DATA / 'views') / safe_id(item['id'])
    if not release_mount(mount):
        raise RuntimeError('The previous replacement view could not be released.')
    layer = firmware_files.layout_layer(root, DATA / 'layout' / safe_id(item['id'])) if single_display else None
    return firmware_files.mount_view(root, upper, mount, run, [layer])


def verify_builds(root: Path, profile: dict):
    for name, key in (("QtCar", "center_build_id"), ("QtCarCluster", "cluster_build_id")):
        if name == "QtCarCluster" and profile.get("single_display"):
            continue
        executable = (root / "usr/tesla/UI/bin" / name).resolve(strict=True)
        if not executable.is_relative_to(root.resolve()):
            raise ValueError("Firmware executable resolves outside the read-only mount.")
        if profile.get("experimental"):
            with executable.open("rb") as stream:
                header = stream.read(20)
            if len(header) != 20 or header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
                raise ValueError(f"{name} requires a different architecture; this launch profile needs x86_64 ELF.")
            if not profile.get(key):
                continue
        notes = run(["readelf", "-n", executable]).stdout
        if profile[key] not in notes:
            raise ValueError(f"{name} does not match the tested build. A new compatibility profile is required.")


def status() -> dict:
    record = load_json(DATA / "session/status.json", {"phase": "stopped", "components": {}})
    if shutil.which("systemctl"):
        active = systemctl("is-active", UNIT).stdout.strip()
        if active not in ("active", "activating") and record.get("phase") not in ("stopped", "failed"):
            record["phase"] = "stopped"
        record["service"] = active or "inactive"
    record["host"] = load_json(DATA / "session/host-status.json", {})
    record["display_link"] = load_json(DATA / "session/display-link.json", {})
    record["controls"] = load_json(DATA / "session/controls-feedback.json", {})
    record['replay'] = load_json(DATA / 'session/replay-status.json', {})
    record['vehicle_services'] = load_json(DATA / 'session/vehicle-services-feedback.json', {})
    record['alerts'] = sorted(load_json(DATA / 'session/vehicle-alerts.json', {}))
    record['config_values'] = dict(load_json(DATA / 'session/config-values-feedback.json', {}),
                                   conflicts=load_json(DATA / 'session/config-conflicts.json', []),
                                   restarts=load_json(DATA / 'session/config-restarts.json', []),
                                   car_config=load_json(DATA / 'session/car-config-learned.json', []))
    record['market'] = market.current(load_json(DATA / 'session/config-values.json', {}))
    record['vehicle'] = vehicle_options.current(load_json(DATA / 'session/config-values.json', {}))
    record['service_capabilities'] = CAPABILITIES
    try:
        with (DATA / 'session/center.log').open('rb') as source:
            source.seek(max(0, source.seek(0, 2) - 65536))
            media_log = source.read(65536).decode('utf-8', errors='replace')
    except OSError:
        media_log = ''
    record['media'] = media_health(record.get('components', {}), media_log)
    record['camera'] = camera_health(load_json(DATA / 'session/camera-status.json', {}),
                                     load_json(DATA / 'session/camera-consumer.json', {}),
                                     record.get('phase') in ('starting', 'running', 'degraded'))
    return record


def stage_runtime(destination: Path):
    """Keep session sources on Linux storage after a packaged launcher exits."""
    destination.mkdir(parents=True, exist_ok=True)
    for source in sorted(PACKAGE.glob('*.py')):
        shutil.copy2(source, destination / source.name)
    shutil.copy2(PACKAGE / 'profiles.json', destination / 'profiles.json')
    shutil.copytree(PACKAGE / 'runtime', destination / 'runtime', dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))


def start(identifier: str, map_id: str | None, browser: bool, cluster: bool):
    with firmware_files.lock(DATA):
        return _start(identifier, map_id, browser, cluster)


def _start(identifier: str, map_id: str | None, browser: bool, cluster: bool):
    if os.getuid() == 0:
        raise RuntimeError("Run the application as a normal desktop user, not root.")
    environment = probe()
    if environment["missing"]:
        raise RuntimeError("Install runtime dependencies: " + ", ".join(environment["missing"]))
    if environment['architecture'] != 'x86_64':
        raise RuntimeError('This firmware profile requires an x86_64 Linux system.')
    if not environment['runtime_ready']:
        raise RuntimeError('Use Prepare computer to set up the runtime folders, then start again.')
    if not environment['fuse_available']:
        raise RuntimeError('The desktop user cannot access /dev/fuse. Enable FUSE in this Linux environment.')
    if not environment["display_available"]:
        raise RuntimeError("No Linux display is available. On Windows, enable WSLg and update the host GPU driver. On Linux, open an X11 or XWayland desktop session.")
    if not environment["systemd_available"]:
        raise RuntimeError("The user service manager is unavailable. Enable systemd in this WSL distribution or sign into a Linux desktop session.")
    if systemctl("is-active", UNIT).returncode == 0:
        return status()
    # The vendor apps use fixed local IPC endpoints. Avoid colliding with an
    # unrelated existing research session instead of killing its processes.
    if run(["pgrep", "-x", "QtCar"], check=False).returncode == 0:
        raise RuntimeError("Another QtCar session is running. Stop it before starting Infotainment Lab.")
    item = library_item(identifier)
    profile = profile_for(item["version"], item["variant"])
    if item["kind"] != "firmware" or not profile:
        raise ValueError("This firmware has been identified but has no tested launch profile yet.")
    root = mounted_image(item)
    verify_builds(root, profile)
    root = firmware_view(item, root, bool(profile.get('single_display')))
    if profile.get("single_display"):
        cluster = False
    if profile.get("experimental") and browser:
        for member in ("usr/tesla/UI/bin/SpotifyServer", "usr/tesla/UI/bin/ChromiumAdapter",
                       "usr/bin/media-webapp-server", "opt/media-webapp"):
            if not (root / member).exists():
                raise ValueError(f"Generic MCU2 media dependency missing: {member}. Disable browsers to try the display runtime.")
    maps = None
    if map_id:
        map_item = library_item(map_id)
        if map_item["kind"] != "map":
            raise ValueError("Select a map image for the map slot.")
        maps = str(mounted_image(map_item))
    session = DATA / "session"
    session.mkdir(parents=True, exist_ok=True)
    # Stage only our sources into stable Linux storage. A packaged Windows
    # application's temporary extraction directory must not own the session.
    runtime = DATA / "engine"
    stage_runtime(runtime)
    config = {"firmware": str(root), "managed_mounts": True, "single_display": bool(profile.get("single_display")), "firmware_version": item["version"], "firmware_id": identifier, "map_id": map_id, "state": str(session), "profile": profile["id"],
              "vehicle_type": profile.get("vehicle_type"), "ui_target": profile.get("ui_target"),
              "display_size": profile.get("display_size"),
              "browser": browser, "cluster": cluster, "maps": maps,
              "display": os.environ.get("DISPLAY", ":0"), "pulse": os.environ.get("PULSE_SERVER", ""),
              "wsl": "microsoft" in platform.release().lower(),
              "display_scale": display_scale.firmware_scale(bool(profile.get("single_display")),
                                                              base_size=profile.get("display_size"))}
    atomic_json(session / "config.json", config)
    # A request from a previous session must never restart the next QtCar.
    for path in (session / 'center-restart.request', session / 'center-restart-status.json'):
        path.unlink(missing_ok=True)
    atomic_json(session / 'controls.json', Simulation().as_dict())
    camera = load_json(session / 'camera-source.json', {})
    if camera.get('mode') == 'replay':
        camera.update(autoplay=False, changed_at=time.time())
        atomic_json(session / 'camera-source.json', camera)
    atomic_json(session / 'controls-feedback.json', {})
    atomic_json(session / 'config-values-feedback.json', {})
    atomic_json(session / 'config-conflicts.json', [])
    atomic_json(session / 'config-restarts.json', [])
    atomic_json(session / 'vehicle-alerts.json', {})
    atomic_json(session / 'camera-consumer.json', {})
    atomic_json(session / 'camera-status.json', {'phase': 'starting'})
    atomic_json(session / "status.json", {"phase": "starting", "profile": profile["id"], "components": {}})
    systemctl("reset-failed", UNIT)
    extra_env = ['--setenv=XAUTHORITY=' + os.environ['XAUTHORITY']] if os.environ.get('XAUTHORITY') else []
    systemctl("start", "tsla-infotainment.slice", check=True)
    # Install the kernel filter before any firmware process can send packets.
    for attempt in range(40):
        if network.request({"operation": "status"}).get("ready"):
            break
        time.sleep(.1)
    else:
        raise RuntimeError("Network observer is not ready. Run Runtime setup before starting the session.")
    run(["systemd-run", "--user", "--slice=tsla-infotainment.slice", "--unit=" + UNIT, "--collect", *extra_env, "--property=KillMode=control-group",
         "--property=TimeoutStopSec=8", "/usr/bin/python3", runtime / "supervisor.py", session / "config.json"])
    return status()


def session_config(require_active=True):
    if require_active and systemctl('is-active', UNIT).returncode != 0:
        raise RuntimeError('Start a session before using its display tools.')
    return load_json(DATA / 'session/config.json', {})


def set_camera(mode, filename=None):
    config = source_config(mode, filename)
    if mode == 'raw' and Path(config['path']).resolve() == (DATA / 'session/camera/back.rgb').resolve():
        raise ValueError('Select the upstream writer output, not this session\'s camera output.')
    with controls_lock(DATA / 'session'):
        atomic_json(DATA / 'session/camera-source.json', config)
        atomic_json(DATA / 'session/replay-request.json', replay_request('play' if mode == 'replay' else 'manual'))
    return config


def set_replay(payload):
    session_config()
    request = replay_request(**payload)
    if request['action'] == 'manual':
        return manual_takeover(DATA / 'session')
    if load_json(DATA / 'session/camera-source.json', {}).get('mode') != 'replay':
        raise ValueError('Choose a dashcam recording before using replay controls.')
    atomic_json(DATA / 'session/replay-request.json', request)
    return request


def vehicle_services_state():
    path = DATA / 'session/vehicle-services.json'
    feedback = load_json(DATA / 'session/vehicle-services-feedback.json', {})
    # Repeated wheel presses can arrive before the next feedback report. Keep
    # the latest request until the runtime acknowledges that file version.
    if path.exists() and feedback.get('config_mtime_ns') != path.stat().st_mtime_ns:
        return VehicleServices.from_saved(load_json(path, {})).as_dict()
    return VehicleServices.from_saved(feedback.get('state') or load_json(path, {})).as_dict()


def publish_can_state(**state):
    """Keep the CAN service's view in step with the desktop. Never fatal."""
    try:
        import can_service
        if can_service.running(can_service_state()):
            can_service.request(can_service_state(), {'action': 'state', **state}, timeout=1)
    except Exception:
        pass


def set_vehicle_services(payload):
    result = VehicleServices.parse(vehicle_services_state()).patched(payload).as_dict()
    atomic_json(DATA / 'session/vehicle-services.json', result)
    publish_can_state(vehicle_services=result)
    return result


MAX_ALERTS = 100
ALERT_NAME = re.compile(r'[A-Z][A-Z0-9]{1,15}_[a-z][0-9]{3}(_[A-Za-z0-9_]{1,64})?')  # e.g. BMS_w001_HW_Over_Current


def image_alert_names():
    """Alert names the image's QtCar defines (compiled into libQtCarAlerts), or None when it cannot be read."""
    lib = next(iter(sorted((Path(session_config(False).get('firmware') or '/nonexistent') / 'usr/tesla/UI/lib')
                           .glob('libQtCarAlerts.so*'))), None)
    try:
        data = lib.read_bytes() if lib else None
    except OSError:
        return None
    return data and {m.decode() for m in re.findall(rb'(?<![A-Za-z0-9_])[A-Z][A-Z0-9]{1,15}_[a-z][0-9]{3}_[A-Za-z0-9_]{1,64}', data)}


def set_vehicle_alerts(payload):
    """Raise or clear alerts by name; runtime/alertd.py serves them to the Service Mode panel."""
    path = DATA / 'session/vehicle-alerts.json'
    alerts = {} if payload.get('clear_all') else load_json(path, {})
    for name in payload.get('clear', []):
        alerts.pop(str(name), None)
    known = image_alert_names() if payload.get('set') else None
    for name in payload.get('set', []):
        if not ALERT_NAME.fullmatch(str(name)):
            raise ValueError(f'{str(name)[:80]} is not an alert name (for example BMS_w001_HW_Over_Current).')
        if known and name not in known:
            # QtCar lists an alert it does not define as a blank row.
            raise ValueError(f'{name} is not defined by this firmware image; use its full name, for example BMS_w001_HW_Over_Current.')
        alerts.setdefault(name, time.time())
    if len(alerts) > MAX_ALERTS:
        raise ValueError(f'At most {MAX_ALERTS} alerts can be active.')
    atomic_json(path, alerts)
    return sorted(alerts)


MAX_CONFIG_VALUE = 65536  # some settings are base64 blobs of a few KB (GUI_homePlaceHistoryItem is 2.3 KB)


def set_config_values(payload):
    """Merge named DataValue overrides for the runtime to write to the displays.

    One bad entry never fails the rest: the valid ones are stored and the names that were
    not stored come back in `rejected`.
    """
    path = DATA / 'session/config-values.json'
    values = load_json(path, {})
    explicit_path = DATA / 'session/config-explicit.json'
    explicit = set(load_json(explicit_path, []))
    # The GUI knows the selected device's layout; the last session's config is only a fallback.
    single = payload.get('single_display', load_json(DATA / 'session/config.json', {}).get('single_display'))
    refused = config_csv.unsupported_car(payload.get('values', {}), bool(single))
    if refused:
        raise ValueError(refused)
    rejected = []
    for name in payload.get('remove', []):
        values.pop(str(name), None)
        explicit.discard(str(name))
    for name, value in payload.get('values', {}).items():
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}', str(name)) or config_csv.private(str(name)):
            rejected.append(str(name)[:60])
        elif isinstance(value, bool) or isinstance(value, (int, float)) or (isinstance(value, str) and len(value) <= MAX_CONFIG_VALUE and '\x00' not in value):
            values[name] = value
            (explicit.add if name in payload.get('explicit', []) else explicit.discard)(name)
        else:
            rejected.append(name)
    atomic_json(path, values)
    atomic_json(explicit_path, sorted(explicit & values.keys()))
    return {'count': len(values), 'rejected': rejected}


def can_service_state() -> Path:
    path = DATA / 'session'
    path.mkdir(parents=True, exist_ok=True)
    return path


def can_start(backend_choice='auto', create=False, port=20200, restart=False, profile='lab'):
    """Start the CAN and gateway service as an ordinary user process.

    A profile other than lab first downloads its public signal databases, at a
    pinned commit, into the data directory (never into the repository).
    """
    import can_profiles
    import can_service

    can_profiles.profile(profile)
    databases = DATA / 'can-databases'
    can_profiles.fetch(profile, databases)
    state = can_service_state()
    if can_service.running(state):
        status = can_service.request(state, {'action': 'status'})
        if (status.get('revision') == can_service.SERVICE_REVISION and status.get('profile', 'lab') == profile
                and not restart):
            return dict(status, already_running=True)
        # A service started before an update keeps running its old code, so the
        # panel would report stale behaviour. Replace it.
        try:
            can_service.request(state, {'action': 'stop'}, timeout=2)
        except Exception:
            pass
        for _ in range(50):
            if not can_service.running(state):
                break
            time.sleep(.1)
        else:
            raise RuntimeError('The previous CAN service did not stop. End that process, then start again.')
    log = (state / 'can-gateway.log').open('a')
    # Its own session: the service outlives the panel call that started it, which
    # would otherwise take it down when the launcher's terminal or process group ends.
    process = subprocess.Popen([sys.executable, str(PACKAGE / 'can_service.py'), '--state', str(state),
                               '--backend', backend_choice, '--bridge-port', str(int(port)),
                               '--profile', profile, '--databases', str(databases),
                               *(['--create-interfaces'] if create else [])],
                              stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                              cwd=str(PACKAGE), start_new_session=True)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('The CAN gateway service exited during startup. Open Diagnostics for its log.')
        if can_service.running(state):
            return dict(can_service.request(state, {'action': 'status'}), pid=process.pid)
        time.sleep(.2)
    process.terminate()
    raise RuntimeError('The CAN gateway service did not become ready in time.')


def can_call(payload):
    import can_service

    if not isinstance(payload, dict):
        raise ValueError('CAN requests must be an object.')
    if payload.get('action') == 'unlock' and 'secret' in payload:
        # The whole handshake in one call: the secret never leaves this
        # process, and the panel no longer depends on two round trips.
        import hashlib
        import hmac

        secret = payload['secret']
        if not isinstance(secret, str) or not secret:
            raise ValueError('Enter the gateway lab secret.')
        challenge = can_service.request(can_service_state(), {'action': 'challenge'})['challenge']
        response = hmac.new(secret.encode(), bytes.fromhex(challenge), hashlib.sha256).hexdigest()[:32]
        return can_service.request(can_service_state(), {'action': 'unlock', 'response': response})
    if payload.get('action') == 'os-trace':
        import native_traffic
        return dict(native_traffic.snapshot(can_service_state()), observation=True)
    if payload.get('action') == 'os-dbc':
        import native_traffic
        return dict(native_traffic.set_dbc(can_service_state(), payload.get('path', '')), os_dbc=True)
    if payload.get('action') == 'os-injection':
        import native_injection
        return native_injection.change_config(can_service_state(), payload)
    return can_service.request(can_service_state(), payload)


def can_status():
    import can_service

    state = can_service_state()
    if not can_service.running(state):
        from can_bus import backend_report
        return {'service': 'stopped', 'environment': backend_report()}
    return can_service.request(state, {'action': 'status'})


def can_setup(names=None):
    """Create the virtual CAN interfaces once. This is the only privileged step."""
    from can_bus import create_vcan, vcan_supported
    from can_profiles import MAX_CHANNELS

    names = names or tuple(f'vcan{index}' for index in range(MAX_CHANNELS))

    if os.geteuid() != 0:
        raise RuntimeError('Creating virtual CAN interfaces needs an administrator. The service itself runs without root.')
    if not vcan_supported():
        raise RuntimeError('This kernel does not expose SocketCAN. The software CAN hub needs no setup.')
    run(['modprobe', 'vcan'], check=False)
    return {'interfaces': [create_vcan(name) for name in names]}


def open_browser(mode, url=None):
    import dbus
    config = session_config()
    if not config.get('browser'): raise RuntimeError('Enable Chromium when starting this device.')
    if mode not in MODES: raise ValueError('Unknown browser view.')
    address = (DATA / 'session/dbus-address').read_text().strip()
    bus = dbus.bus.BusConnection(address)
    center = dbus.Interface(bus.get_object('com.tesla.CenterDisplayDbus', '/CenterDisplayDbus'), 'com.tesla.CenterDisplayDbus')
    target = browser_url(url) if url else load_json(DATA / 'session/browser-page.json', {}).get('url')
    if not target: raise RuntimeError('The local browser page is still starting.')
    if mode == 'theater':
        center.startApp('browser', 'theater', '', signature='sss', timeout=5)
    else:
        center.openUrl(target, timeout=5)
        center.maximizeAppWindow('browser', mode != 'card', timeout=5)
    focus_display('center')
    return {'mode': mode, 'requested': True}


def steering_button(action):
    import dbus
    from steering import execute
    config = session_config()
    bus = dbus.bus.BusConnection((DATA / 'session/dbus-address').read_text().strip())
    center = dbus.Interface(bus.get_object('com.tesla.CenterDisplay', '/CenterDisplayDbus'), 'com.tesla.CenterDisplayDbus')
    cluster = (dbus.Interface(bus.get_object('com.tesla.ClusterDisplay', '/ClusterDisplayDbus'),
                              'com.tesla.ClusterDisplayDbus') if config.get('cluster') else None)
    return execute(action, center, cluster, vehicle_services_state, set_vehicle_services)


def camera_preview():
    from PIL import Image
    session_config()
    path = DATA / 'session/camera/back.rgb'
    if not path.exists():
        return {'image': ''}
    with path.open('rb') as source:
        data = source.read(FRAME_BYTES + 1)
    if len(data) != FRAME_BYTES:
        return {'image': ''}
    frame = Image.frombytes('RGB', (WIDTH, HEIGHT), data)
    frame.thumbnail((800, 450))
    stream = io.BytesIO()
    frame.save(stream, format='JPEG', quality=80)
    return {'image': base64.b64encode(stream.getvalue()).decode('ascii')}


def capture_displays(preview=False):
    config = session_config()
    displays = {}
    for name in ('center', 'cluster'):
        if name == 'cluster' and not config.get('cluster'):
            continue
        display = config.get(name + '_display', '')
        pattern = r':[01]\.0' if config.get('display_backend') == 'provided' else r':(?:19|[2-5][0-9])'
        if not re.fullmatch(pattern, display):
            raise RuntimeError('The session display is not ready yet.')
        displays[name] = display
    from PIL import ImageGrab
    images = {}
    for name, display in displays.items():
        frame = ImageGrab.grab(xdisplay=display)
        if preview:
            frame.thumbnail((700, 600))
        stream = io.BytesIO()
        frame.save(stream, format='PNG')
        images[name] = base64.b64encode(stream.getvalue()).decode('ascii')
    return {'images': images, 'captured_at': time.time()}


def focus_display(name):
    config = session_config()
    if name not in ('center', 'cluster'):
        raise ValueError('Unknown display.')
    if name == 'cluster' and not config.get('cluster'):
        raise RuntimeError('The instrument display is disabled for this session.')
    if config.get('display_backend') == 'provided':
        # The host raises the owning QEMU window; no Xephyr window exists here.
        return {'display': name, 'guest': True}
    title = 'Infotainment Lab | ' + ('Center' if name == 'center' else 'Instruments')
    env = dict(os.environ, DISPLAY=config['display'])
    matches = run(['xdotool', 'search', '--onlyvisible', '--name', '^' + re.escape(title)], env=env, check=False).stdout.split()
    if not matches:
        raise RuntimeError('The display window is not ready. Wait for startup to finish.')
    for identifier in matches:
        if identifier.isdigit():
            run(['xdotool', 'windowraise', identifier], env=env)
            run(['xdotool', 'windowfocus', identifier], env=env, check=False)
    return {'display': name}


def restart():
    # A failed session is inactive but keeps its config, so Restart still works after a crash.
    config = session_config(require_active=False)
    if not config.get('firmware'):
        raise RuntimeError('Start a session first.')
    identifier = config.get('firmware_id') or Path(config['firmware']).name
    map_id = config.get('map_id') or (Path(config['maps']).name if config.get('maps') else None)
    library_item(identifier)
    if map_id:
        library_item(map_id)
    stop()
    return start(identifier, map_id, config['browser'], config['cluster'])


def restart_center():
    """Ask the running supervisor to restart only the center QtCar process."""
    session_config()
    state = DATA / 'session'
    token = f'{time.time_ns()}-{os.getpid()}'
    status_path = state / 'center-restart-status.json'
    request_path = state / 'center-restart.request'
    atomic_json(status_path, {'token': token, 'state': 'requested', 'updated_at': time.time()})
    atomic_json(request_path, {'token': token, 'requested_at': time.time()})
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        status = load_json(status_path, {})
        if status.get('token') == token and status.get('state') in ('running', 'failed'):
            if status.get('state') == 'failed':
                raise RuntimeError(status.get('error', 'QtCar could not be restarted.'))
            return status
        if systemctl('is-active', UNIT).returncode != 0:
            raise RuntimeError('The infotainment session stopped while QtCar was restarting.')
        time.sleep(.1)
    return {'token': token, 'state': 'requested', 'message': 'The supervisor is still processing the restart request.'}


def stop():
    if systemctl('is-active', UNIT).stdout.strip() in ('active', 'activating', 'deactivating'):
        systemctl("stop", UNIT, check=True)
    usb_storage.request(DATA, {"operation": "eject"})
    atomic_json(DATA / "session/status.json", {"phase": "stopped", "components": {}})
    # Unmount only this application's own FUSE mounts, after its clients stop.
    for directory in ('views', 'mounts'):
        for mount in (DATA / directory).glob('*'):
            release_mount(mount)
    return status()


def factory_reset():
    """Drop every cached artefact so the next start behaves like a first import.

    Removes the session state, the copied engine, FUSE mount points and the
    library index. The user's firmware, map and QEMU guest files are untouched.
    """
    stop()  # also releases the image mounts, lazily when something still holds them
    # Never delete through a mount: rmtree would walk into the firmware image.
    held = [str(m) for directory in ('views', 'mounts') for m in (DATA / directory).glob('*') if not release_mount(m)]
    if held:
        raise RuntimeError("The firmware image could not be unmounted (fusermount3 refused it), so nothing was deleted. "
                           f"Run `fusermount3 -uz {held[0]}` or restart WSL, then try Full reset again.")
    for name in ("session", "engine", "views", "mounts", "replacements", "layout"):
        target = DATA / name
        if target.is_symlink():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)
    (DATA / "library.json").unlink(missing_ok=True)
    return {"reset": True, "status": status()}


SECURITYFS = "securityfs /sys/kernel/security securityfs defaults 0 0\n"


def keep_apparmor_loaded(systemd=Path("/run/systemd/system"), fstab=Path("/etc/fstab"), wsl=None):
    """Have the AppArmor service reload the profiles after every reboot or `wsl --shutdown`.

    WSL does not mount securityfs at boot, and apparmor.service refuses to start without it.
    """
    if wsl is None:
        wsl = "microsoft" in platform.release().lower()
    if wsl and not fstab.is_symlink() and "securityfs" not in (fstab.read_text() if fstab.exists() else ""):
        with fstab.open("a") as file:
            file.write(SECURITYFS)
    if systemd.is_dir() and shutil.which("systemctl"):
        run(["systemctl", "enable", "apparmor"], check=False)


def setup(uid: int):
    if os.geteuid() != 0:
        raise RuntimeError("Dependency setup needs an administrator. The infotainment session itself runs without root.")
    owner = pwd.getpwuid(uid)
    if uid < 1000:
        raise ValueError("Choose a normal desktop user for runtime ownership.")
    run(["apt-get", "update"], timeout=300)
    run(["apt-get", "install", "-y", *PACKAGES], timeout=900)
    usb_storage.prepare(owner.pw_uid, owner.pw_gid)
    usb_devices.install_storage_access(owner.pw_gid)
    network.install(uid, PACKAGE)
    policy_source = PACKAGE / "runtime/media-apparmor.profile"
    policy_target = Path("/etc/apparmor.d/tsla-infotainment-lab-media")
    if policy_target.is_symlink():
        raise RuntimeError("The media AppArmor policy path is a symbolic link; automatic setup has left it unchanged.")
    shutil.copyfile(policy_source, policy_target)
    policy_target.chmod(0o644)
    if Path("/sys/module/apparmor/parameters/enabled").read_text().strip().upper() == "Y":
        run(["apparmor_parser", "-r", policy_target])
    keep_apparmor_loaded()
    for name in ("/run/chromium", "/run/chromium/policies", "/run/chromium/policies/chromium", "/run/chromium/policies/chromium-card", "/run/chromium/policies/chromium-fullscreen", "/opt/games/run", "/opt/games/run/chromium-cache-files", "/opt/games/run/i2v"):
        path = Path(name)
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise RuntimeError("A runtime directory is a symbolic link; automatic setup has left it unchanged.")
        if not path.exists():
            path.mkdir(parents=True, mode=0o755)
            os.chown(path, owner.pw_uid, owner.pw_gid)
    return {"installed": True, "media_profiles": "installed"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("probe", "import", "start", "stop", "status", "usb-storage", "usb-devices", "network", "setup", "report", "debug", "firmware-files", "controls", "preview", "capture", "focus", "restart", "center-restart", "camera", "camera-preview", "replay", "vehicle-services", "vehicle-alerts", "config-values", "browser", "steering", "can", "can-start", "can-status", "can-setup", "factory-reset", "qemu-check", "ssh-key", "qemu-start", "qemu-status", "qemu-stop"))
    parser.add_argument('--button')
    parser.add_argument('--target')
    parser.add_argument('--replacement-operation', choices=('list', 'put', 'remove'), default='list')
    parser.add_argument('--can-backend', choices=('auto', 'socketcan', 'software'), default='auto')
    parser.add_argument('--bridge-port', type=int, default=20200)
    parser.add_argument('--create-interfaces', action='store_true')
    parser.add_argument('--can-profile', default='lab')
    parser.add_argument('--engine', choices=('native', 'qemu'), default='native')
    parser.add_argument('--vm-directory')
    parser.add_argument('--source', choices=('pattern', 'video', 'raw', 'off', 'replay'), default='pattern')
    parser.add_argument('--mode', choices=tuple(MODES), default='browser')
    parser.add_argument('--url')
    parser.add_argument('--display', choices=('center', 'cluster'), default='center')
    parser.add_argument("--path")
    parser.add_argument("--id")
    parser.add_argument("--map-id")
    parser.add_argument("--uid", type=int, default=1000)
    parser.add_argument("--payload", default="{}")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-cluster", action="store_true")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--internet", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == 'ssh-key' and args.engine != 'qemu':
            raise ValueError('The SSH console needs the virtual-hardware (QEMU) engine.')
        if args.action == 'network':
            if args.engine != 'native':
                raise ValueError('The network observer currently supports native sessions only.')
            result = network.request(json.loads(args.payload or '{}'))
            group = systemctl('show', UNIT, '--property=ControlGroup', '--value').stdout.strip()
            if group and '/tsla-infotainment.slice/' not in group:
                result.update(ready=False, error='Restart the Tesla session to place it inside the network filter.')
        elif args.action == 'usb-devices':
            if args.engine != 'native':
                raise ValueError('Physical USB handoff currently supports the native WSL engine, not the QEMU guest.')
            result = usb_devices.request(DATA, json.loads(args.payload or '{}'))
        elif args.action == 'usb-storage':
            if args.engine != 'native':
                raise ValueError('USB folder/image mounting is available in the native engine only.')
            result = usb_storage.request(DATA, json.loads(args.payload or '{}'), args.path)
        elif args.action == 'firmware-files':
            result = firmware_replacements(args.id or '', args.replacement_operation, args.target, args.path, args.vm_directory)
        elif args.engine == 'qemu' and args.action not in ('import', 'factory-reset', 'qemu-check', 'qemu-start', 'qemu-status', 'qemu-stop', 'center-restart'):
            sys.path.insert(0, str(PACKAGE.parent))
            from infotainment_lab.virtual_control import dispatch
            result = dispatch(args, sys.modules[__name__])
        elif args.action == "probe": result = probe()
        elif args.action == "import": result = import_image(args.path or "")
        elif args.action == 'qemu-check':
            from qemu_boot import boot_check
            item = library_item(args.id or '')
            if item['kind'] != 'firmware':
                raise ValueError('Select a firmware image for the QEMU boot check.')
            result = boot_check(Path(item['path']), DATA / 'qemu' / item['id'])
        elif args.action in ('qemu-start', 'qemu-status', 'qemu-stop'):
            from qemu_runtime import start as vm_start, status as vm_status, shutdown as vm_shutdown
            item = library_item(args.id or '')
            if item['kind'] != 'firmware':
                raise ValueError('Select a firmware image for the VM.')
            directory = DATA / 'qemu' / item['id']
            if args.action == 'qemu-start':
                result = vm_start(directory, graphics=not args.headless, internet=args.internet)
            elif args.action == 'qemu-status':
                result = vm_status(directory)
            else:
                result = vm_shutdown(directory)
        elif args.action == "start": result = start(args.id or "", args.map_id, not args.no_browser, not args.no_cluster)
        elif args.action == "stop": result = stop()
        elif args.action == "status": result = status()
        elif args.action == 'debug': result = debug_logs.snapshot(DATA / 'session', UNIT)
        elif args.action == "factory-reset": result = factory_reset()
        elif args.action == "setup": result = setup(args.uid)
        elif args.action == 'restart': result = restart()
        elif args.action == 'center-restart':
            if args.engine != 'native':
                raise ValueError('Controlled QtCar restart is available for the native engine only.')
            result = restart_center()
        elif args.action == 'camera': result = set_camera(args.source, args.path)
        elif args.action == 'camera-preview': result = camera_preview()
        elif args.action == 'replay': result = set_replay(json.loads(args.payload))
        elif args.action == 'vehicle-services': result = set_vehicle_services(json.loads(args.payload))
        elif args.action == 'vehicle-alerts': result = set_vehicle_alerts(json.loads(args.payload))
        elif args.action == 'config-values': result = set_config_values(json.loads(args.payload))
        elif args.action == 'browser': result = open_browser(args.mode, args.url)
        elif args.action == 'steering': result = steering_button(args.button)
        elif args.action == 'can':
            payload = json.loads(args.payload)
            if args.path and isinstance(payload, dict) and payload.get('action') == 'os-dbc':
                payload['path'] = args.path
            result = can_call(payload)
        elif args.action == 'can-start':
            result = can_start(args.can_backend, args.create_interfaces, args.bridge_port, profile=args.can_profile)
        elif args.action == 'can-status': result = can_status()
        elif args.action == 'can-setup': result = can_setup()
        elif args.action in ('preview', 'capture'): result = capture_displays(args.action == 'preview')
        elif args.action == 'focus': result = focus_display(args.display)
        elif args.action == "report": result = public_report(status(), probe())
        elif args.action == "controls":
            result = Simulation.parse(json.loads(args.payload)).as_dict()
            publish_can_state(simulation=result)
            result = manual_takeover(DATA / 'session', result)
        print(json.dumps({"ok": True, "data": result}, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(1)


def serve():
    """Answer one JSON argv per stdin line with one JSON line, so the GUI skips the interpreter start and imports per call."""
    requests, replies = os.fdopen(os.dup(0), encoding='utf-8'), os.fdopen(os.dup(1), 'w', encoding='utf-8')
    for fd in (0, 1):  # children must not read requests or write into the reply stream
        os.dup2(os.open(os.devnull, os.O_RDWR), fd)
    for line in requests:
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                main(json.loads(line))
        except SystemExit:
            pass
        except Exception as exc:
            out.write(json.dumps({"ok": False, "error": str(exc)}))
        lines = out.getvalue().strip().splitlines()
        replies.write((lines[-1] if lines else json.dumps({"ok": False, "error": "The backend returned no output."})) + "\n")
        replies.flush()


if __name__ == "__main__":
    serve() if sys.argv[1:] == ["serve"] else main()
