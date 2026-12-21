"""Mount folders read-write and disk images or physical USB volumes read-only."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from core import atomic_json, load_json

MEDIA = Path('/mnt/media')
LIGHTSHOW = Path('/mnt/lightshow')


def mountpoint():
    return MEDIA / f'usb-infotainment-lab-{os.getuid()}'


def prepare(uid, gid):
    """Called only by administrator dependency setup; never take over existing paths."""
    target = MEDIA / f'usb-infotainment-lab-{uid}'
    for path in (MEDIA.parent, MEDIA, target):
        if path.is_symlink():
            raise ValueError(f'USB setup refuses symbolic link: {path}')
    MEDIA.mkdir(exist_ok=True)
    if not target.exists():
        target.mkdir(mode=0o755)
        os.chown(target, uid, gid)
    if target.stat().st_uid != uid or not target.is_dir():
        raise ValueError(f'USB mount directory is not owned by the desktop user: {target}')

    if LIGHTSHOW.is_symlink():
        if LIGHTSHOW.readlink() != target:
            raise ValueError('The LightShow path belongs to another configuration; it was not changed.')
    elif LIGHTSHOW.exists():
        raise ValueError('The LightShow path already exists; it was not changed.')
    else:
        LIGHTSHOW.symlink_to(target, target_is_directory=True)


def mounted():
    # FUSE may still be mounted when stat fails after an appliance crash.
    target = str(mountpoint())
    return any(len(fields := line.split()) > 4 and fields[4] == target
               for line in Path('/proc/self/mountinfo').read_text().splitlines())


def status(data):
    record = load_json(data / 'usb-storage.json', {})
    return dict(record, mounted=mounted(), mountpoint=str(mountpoint()), read_only=record.get('read_only', True),
                firmware_detection=media_detection(data, record),
                lightshow_path_ready=LIGHTSHOW.is_symlink() and LIGHTSHOW.readlink() == mountpoint(),
                signal_readback=load_json(data / 'session/usb-storage-feedback.json', {}),
                missing_tools=[t for t in ('bindfs', 'fuseiso', 'guestmount', 'guestfish') if not shutil.which(t)],
                prepared=mounted() or mountpoint().is_dir())



def media_detection(data, record):
    if not mounted():
        return 'Not mounted'
    key = json.dumps(record, sort_keys=True)
    cached = load_json(data / 'usb-indexing.json', {})
    if cached.get('mount_key') == key:
        return cached['result']
    try:
        log = data / 'session/center.log'
        with log.open('rb') as stream:
            info = os.fstat(stream.fileno())
            previous = record.get('log_offset', 0) if record.get('log_inode') == info.st_ino else 0
            stream.seek(max(min(previous, info.st_size), info.st_size - 4194304))
            lines = stream.read(4194304).decode('utf-8', errors='replace').splitlines()
        for line in reversed(lines):
            if str(mountpoint()) not in line:
                continue
            if 'library loaded' in line or 'Finished indexing' in line:
                atomic_json(data / 'usb-indexing.json', {'mount_key': key, 'result': 'Media library indexed'})
                return 'Media library indexed'
            if 'failed to compute hash' in line:
                return 'Media indexing failed (filesystem hash)'
    except OSError:
        pass
    return 'Waiting for media indexer'


def run(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=100)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[-2000:] or 'USB mount command failed.')
    return result.stdout


def request(data, payload, source=None):
    operation = payload.get('operation', 'status')
    if operation == 'status':
        return status(data)
    if operation not in ('mount', 'eject'):
        raise ValueError('Unknown USB storage operation.')
    data.mkdir(parents=True, exist_ok=True)
    with (data / 'usb-storage.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = mountpoint()
        record = load_json(data / 'usb-storage.json', {})
        if operation == 'eject':
            if mounted():
                if record.get('mountpoint') != str(target) or not record.get('owned'):
                    raise ValueError('Refusing to eject an unrecorded mount.')
                run(['fusermount3', '-u', str(target)])
                if mounted():
                    raise RuntimeError('USB storage is still mounted; close media playback and try again.')
            atomic_json(data / 'usb-storage.json', {})
            return status(data)
        if mounted():
            raise ValueError('Eject the current USB storage first.')
        if target.is_symlink() or any(p.is_symlink() for p in target.parents):
            raise ValueError('USB mount path must not be a symbolic link.')
        if not target.is_dir() or target.stat().st_uid != os.getuid():
            raise ValueError('Run Runtime setup first to prepare the USB mount directory.')
        if any(target.iterdir()):
            raise ValueError('USB mount directory is not empty; its contents were left unchanged.')
        if not source or not Path(source).is_absolute():
            raise ValueError('Choose an absolute source path.')
        path = Path(source).resolve(strict=True)
        if path == target or path in target.parents or target in path.parents:
            raise ValueError('Source overlaps the USB mount directory.')
        kind = payload.get('kind', 'folder')
        if kind == 'folder':
            if not path.is_dir():
                raise ValueError('Select a folder.')
            # The selected lab folder is an operator-controlled test payload. Keep
            # suid/device-node protections, while allowing an interpreter or an
            # explicitly executable test script to run from the virtual USB.
            args = ['bindfs', '--no-allow-other', '-o', 'rw,nosuid,nodev', str(path), str(target)]
        elif kind in ('image', 'physical'):
            if kind == 'physical':
                validate_physical_source(path)
            elif not path.is_file() or path.suffix.lower() not in ('.iso', '.img'):
                raise ValueError('Select a regular .iso or raw .img file; UF2 is not a disk image.')
            if kind == 'image' and path.suffix.lower() == '.iso':
                args = ['fuseiso', '-n', str(path), str(target), '-o', 'ro,nosuid,nodev,noexec']
            else:
                if not shutil.which('guestfish') or not shutil.which('guestmount'):
                    raise ValueError('Image mounting needs guestmount and guestfish. Run Runtime setup.')
                partition = payload.get('partition', '').strip()
                listing = run(['guestfish', '--ro', '--format=raw', '-a', str(path), 'run', ':', 'list-filesystems'])
                devices = [line.split(':', 1)[0] for line in listing.splitlines()
                           if re.match(r'^/dev/[a-zA-Z0-9/]+:', line) and line.split(':', 1)[1].strip() not in ('swap', 'unknown')]
                if not partition and len(devices) == 1:
                    partition = devices[0]
                if partition not in devices:
                    raise ValueError('Select a filesystem in the Partition field: ' + ', '.join(devices))
                args = ['guestmount', '--ro', '--format=raw', '-a', str(path), '-m', partition,
                        '-o', 'ro', '-o', 'nosuid', '-o', 'nodev', '-o', 'noexec', str(target)]
        else:
            raise ValueError('Unknown USB storage kind.')
        if not shutil.which(args[0]):
            raise ValueError(f'{args[0]} is missing. Run Runtime setup to install USB dependencies.')
        # Record ownership before spawning so a timed-out FUSE command remains ejectable.
        try:
            log_info = (data / 'session/center.log').stat()
            log_inode, log_offset = log_info.st_ino, log_info.st_size
        except OSError:
            log_inode, log_offset = 0, 0
        atomic_json(data / 'usb-storage.json', dict(owned=True, mountpoint=str(target), source=str(path),
            kind=kind, read_only=kind != 'folder', log_inode=log_inode, log_offset=log_offset))
        launch_mount(args)
        if not mounted():
            raise RuntimeError('The command returned without a visible USB mount.')
        return status(data)


def display_values(data):
    """Report only an owned, actually mounted virtual media source."""
    record = load_json(data / 'usb-storage.json', {})
    present = bool(record.get('owned') and record.get('mountpoint') == str(mountpoint()) and mounted())
    return {'GUI_usbMediaMounted': int(present),
            'GUI_usbDevicesMounted': int(present),
            'GUI_usbTotalMounts': int(present),
            'GUI_usbLightshowMounted': int(present and LIGHTSHOW.is_symlink()
                and LIGHTSHOW.readlink() == mountpoint()
                and (mountpoint() / 'LightShow').is_dir())}


def validate_physical_source(path):
    from usb_devices import linux_devices, has_mounts
    device = next((d for d in linux_devices() if any(b['path'] == str(path) for b in d['blocks'])), None)
    if device is None or not path.is_block_device():
        raise ValueError('Select a physical USB block device reported by Linux; internal disks are not accepted.')
    if has_mounts([device], device['vid_pid']):
        raise ValueError('Unmount this USB device from other applications before opening it in the lab.')
    if not os.access(path, os.R_OK):
        raise ValueError('Read permission is missing for this USB device. Grant the desktop user read-only device access before mounting.')


def launch_mount(args):
    if args[0] != 'guestmount':
        run(args)
        return
    unit = 'tsla-infotainment-usb-storage.service'
    run(['systemd-run', '--user', '--collect', '--unit=' + unit, '--service-type=exec',
         '--', *args[:1], '--no-fork', *args[1:]])
    deadline = time.monotonic() + 70
    while time.monotonic() < deadline:
        if mounted():
            try:
                mountpoint().stat()
                return
            except OSError:
                pass
        time.sleep(.25)
    subprocess.run(['systemctl', '--user', 'stop', unit], capture_output=True, timeout=15)
    raise RuntimeError('The storage appliance did not become ready. See journalctl --user -u ' + unit)
