"""Apply the local simulator to private displays and measure host connectivity."""
import dbus
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from usb_storage import display_values as usb_display_values
from simulation import Simulation, display_values as driving_values, indicator_values
from vehicle_services import (VehicleServices, REQUEST_FIELDS, CAPABILITIES, DisplayWriter,
                              display_values, equivalent, speed_display_values, replay_location,
                              MEDIA_NETWORK_SERVICES, media_network_values, navigation_fix,
                              GATEWAY_LOCK_SIGNALS, gateway_lock_values)
from vehicle_services import BodyRequestRouter, BODY_REQUESTS, decode_service_request
from display_bus import connect, call_many
from config_csv import CAR_CONFIG_EXTRA, pending_overrides
from display_requests import RequestRouter, DroppedCalls, load_routes, scan_request_names

bus = connect(os.environ['DBUS_SESSION_BUS_ADDRESS'])
state = Path(os.environ['TESLA_NATIVE_STATE'])
title_prefix = os.environ.get('TESLA_NATIVE_TITLE', 'Infotainment Lab | Center')
services = os.environ.get('TESLA_DV_SERVICES', 'com.tesla.CenterDisplay').split(',')
storage = state / 'storage'
storage.mkdir(parents=True, exist_ok=True)
snapshot = {'online': False, 'ip': '', 'checked_at': None}
model = VehicleServices()
vehicle_profile = {}
try:
    profile_path = Path(os.environ.get('TESLA_NATIVE_VEHICLE_PROFILE', ''))
    if profile_path.is_file():
        vehicle_profile = json.loads(profile_path.read_text()).get('signals', {})
except (OSError, ValueError, TypeError) as exc:
    print(f'Unable to load vehicle profile: {exc}', flush=True)


def atomic_json(name, value):
    temporary = state / (name + '.new')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(state / name)


def read_json(name, default=None):
    try:
        return json.loads((state / name).read_text())
    except (OSError, ValueError):
        return default


def monitor():
    global snapshot
    while True:
        online, ip, error = False, '', None
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(('1.1.1.1', 443))
                ip = sock.getsockname()[0]
            with urllib.request.urlopen('https://www.google.com/generate_204', timeout=8) as reply:
                online = reply.status == 204
        except (OSError, ValueError) as exc:
            error = str(exc)
        try:
            usage, debian = shutil.disk_usage(storage), shutil.disk_usage(state)
            snapshot = {'online': online, 'ip': ip, 'checked_at': time.time(), 'error': error,
                        'storage_path': str(storage), 'total_bytes': usage.total,
                        'free_bytes': usage.free, 'used_bytes': usage.used,
                        'debian_virtual_free_bytes': debian.free,
                        'battery_percent_simulated': model.battery_percent}
            atomic_json('host-status.json', snapshot)
            title = (f'{title_prefix} | Internet: {"online" if online else "offline"}'
                     f' | Battery: {model.battery_percent:g}% (sim)'
                     f' | Disk: {usage.free/1024**3:.1f} GiB free / {usage.total/1024**4:.2f} TiB')
            env = dict(os.environ, DISPLAY=os.environ.get('TESLA_HOST_DISPLAY', ':0'))
            ids = [] if os.environ.get('TESLA_EXTERNAL_DISPLAY') == '1' else subprocess.check_output(
                ['xdotool', 'search', '--name', '^'+re.escape(title_prefix)],
                env=env, text=True, timeout=3).split()
            for wid in ids:
                subprocess.run(['xdotool', 'set_window', '--name', title, wid], env=env, check=True, timeout=3)
        except (OSError, subprocess.SubprocessError) as exc:
            print(str(exc), flush=True)
        time.sleep(30)


def typed(value):
    if isinstance(value, list):
        return dbus.Array([typed(item) for item in value], signature='v', variant_level=1)
    if isinstance(value, bool):
        return dbus.Boolean(value, variant_level=1)
    if isinstance(value, int):
        return dbus.Int32(value, variant_level=1)
    if isinstance(value, float):
        return dbus.Double(value, variant_level=1)
    return dbus.String(value, variant_level=1)


_fsd_checked = 0.0


def hold_cluster_fsd_off():
    """Keep the cluster out of its FSD fullscreen view, which hides the navigation popup.

    This car is on Highway Autopilot, not full self-driving. The firmware sets IC_fsdFullscreenMode
    to true when the cluster starts, and again later, so check about once a second and set it back.
    """
    global _fsd_checked
    now = time.monotonic()
    if now - _fsd_checked < 1.0:
        return
    _fsd_checked = now
    try:
        values = dbus.Interface(bus.get_object('com.tesla.ClusterDisplay', '/LocalDataValue', introspect=False),
                                'com.tesla.LocalDataValue')
        ok, raw = values.DataGetValueRequest('IC_fsdFullscreenMode', timeout=1)
        if ok and str(raw) != 'false':
            values.DataSetValueRequest('IC_fsdFullscreenMode', typed('false'), timeout=1)
    except dbus.DBusException:
        pass  # the cluster is not registered yet; the next check tries again


def car_config():
    """Names the firmware restarts its UI for: the profile's keys, the known extras and any the supervisor learned."""
    learned = read_json('car-config-learned.json', [])
    return set(vehicle_profile) | CAR_CONFIG_EXTRA | set(learned if isinstance(learned, list) else [])


def app_owned():
    """Names the app's own writers keep current (vehicle services, drive controls, indicators, network, keep-alive).

    An imported value for one of these must not displace the app's model: Vehicle services would stop working.
    """
    names = set(awake) | set(network_values(snapshot)) | set(media_network_values(snapshot)) | set(indicator_values('off'))
    names |= set(speed_display_values(0, 'Miles')) | set(GATEWAY_LOCK_SIGNALS)
    for groups in (display_values(model), driving_values(controls)):
        for group in groups.values(): names |= set(group)
    names |= set(navigation_fix(model, 0))
    names |= {'LOC_estimatedLat', 'LOC_estimatedLon', 'LOC_estimatedHdg',
              'LOC_geoAccuracy', 'LOC_estimatedGeoTimestamp'}
    return names


def apply_vehicle_profile(interface):
    """Write the named MCU2 values once whenever a display service starts."""
    # A user override of a profile-owned name replaces the profile value, so the
    # two writers agree. Otherwise each display start would flip the value back
    # and the firmware would restart its UI until the supervisor gives up.
    car = car_config()
    values = {**vehicle_profile, **{n: v for n, v in config_values.items() if n in car}}
    if os.environ.get('TESLA_NATIVE_FIRMWARE_VERSION'):
        # The Service Mode panel shows this as Firmware; it is the image's own version.
        values['VAPI_carVersionString'] = os.environ['TESLA_NATIVE_FIRMWARE_VERSION']
    writer = DisplayWriter(interface, typed, batch=call_many)
    _, details = writer.apply({'profile': values})
    return details['profile']


def discover_requests():
    """Find the firmware's request names once per image; the result is cached in the session."""
    ui = Path(os.environ.get('TESLA_FIRMWARE', '/nonexistent')) / 'usr/tesla/UI'
    try:
        binary = (ui / 'bin/QtCar').stat()
        signature = [str(ui), binary.st_size, binary.st_mtime_ns]
    except OSError:
        return
    cached = read_json('display-request-names.json', {}) or {}
    names, known = cached.get('names'), cached.get('known')
    if cached.get('signature') != signature or not isinstance(names, list) or not isinstance(known, list):
        names, known = scan_request_names(ui)
        atomic_json('display-request-names.json', {'signature': signature, 'names': names, 'known': known})
    request_router.known = set(known)
    request_router.watched = set(names)


def watch_dropped_calls():
    """List D-Bus calls the firmware makes to services or methods nobody provides here."""
    if not shutil.which('dbus-monitor'):
        return
    try:
        with subprocess.Popen(['dbus-monitor', '--address', os.environ['DBUS_SESSION_BUS_ADDRESS'], "type='error'"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as process:
            for line in process.stdout:
                dropped_calls.feed(line, time.time())
    except OSError as exc:
        print(f'Unable to monitor dropped D-Bus calls: {exc}', flush=True)


def network_values(current):
    online, connected, free = current['online'], bool(current['ip']), current.get('free_bytes', 0)
    return {
        'CONN_connectedToInternet': online, 'CONN_wifiConnected': connected,
        'CONN_wifiActive': connected, 'CONN_cellConnected': False,
        'CONN_wifiInterfaceIP': current['ip'], 'CONN_wifiInternetCheckFailed': not online,
        'LINK_wifiEnabled': connected, 'LINK_wifiConnectionStatus': 'connected' if connected else 'disconnected',
        'LINK_wifiSsid': 'Local lab network', 'LINK_wifiBars': 4 if online else 0,
        'LINK_wifiState': 'online' if online else 'ready' if connected else 'idle',
        'LINK_linkState': 'wifi' if connected else '',
        'WIFI_connected': connected, 'WIFI_powered': connected,
        'WIFI_network': 'Local lab network', 'WIFI_address': current['ip'],
        'WIFI_signalQuality': 100 if online else 0,
        'SYS_CD_freeDiskSpace': f'Local disk: {free/1024**3:.1f} GiB free / {current.get("total_bytes",0)/1024**4:.2f} TiB',
        'SYS_CD_storageRunningLow': free < 5*1024**3,
    }


GATEWAY_LOCK = 'gateway-lock.json'


def gateway_lock_display_values():
    """The firmware gateway signals for the lab gateway's current lock state.

    The CAN service records the state in gateway-lock.json; the absolute expiry
    time lets the countdown stay current between its writes. Missing file or a
    malformed value means locked, which is the firmware's own default.
    """
    lock = read_json(GATEWAY_LOCK, {}) or {}
    try:
        return gateway_lock_values(lock.get('unlocked'), lock.get('unlock_expires_at') or 0, time.time())
    except (TypeError, ValueError):
        return gateway_lock_values(False, 0, time.time())


request_router = RequestRouter(routes=load_routes(state / 'request-routes.json'),
                               accepted=(read_json('display-requests-feedback.json', {}) or {}).get('accepted'))
dropped_calls = DroppedCalls()
threading.Thread(target=monitor, daemon=True).start()
threading.Thread(target=discover_requests, daemon=True).start()
threading.Thread(target=watch_dropped_calls, daemon=True).start()
time.sleep(float(os.environ.get('TESLA_NATIVE_STATE_DELAY', '10')))
# The driver, accessory-plus and display keep-alive/LCD/backlight values follow
# "Car off" (simulation rails); forcing them here kept the screens awake.
awake = {'VAPI_carType': os.environ.get('TESLA_NATIVE_CAR_TYPE', '3'),
         'GUI_audioReady': True, 'GUI_serviceModeAudioResetNeeded': False}
writers, owners, request_baseline = {}, {}, {}
media_writers, media_owners, media_network_report = {}, {}, {}
# The Service Mode backend reads vehicle values from QtCarDvServer's own store, not
# the displays'. A car-config change there restarts SpotifyServer and ChromiumAdapter,
# so VAPI_carType (the panel's chassis type) is written once per server start, and only
# when the persisted value differs.
DV_SERVER = 'com.tesla.DvServer'
dv_writer, dv_owner, dv_car_type = None, None, None
controls = Simulation()
control_report, service_report, service_details, errors = {}, {}, {}, {}
control_errors = {}
vehicle_profile_report = {}
volume_max, distance_units = {}, {}
config_stamp = None
config_values, config_values_stamp, config_report, config_skip, config_sent = {}, None, {}, set(), {}
routes_stamp = None
gateway_lock_stamp = None
next_inventory = next_requests = next_display_requests = next_services = next_slow = next_network = next_report = 0
last_controls = None
last_gps = None
last_network_stamp = None
service_dirty = True
last_source = 'defaults'
indicator_direction, indicator_since = 'off', time.monotonic()
body_router = BodyRequestRouter()

while True:
    tick = time.monotonic()
    try:
        # Named DataValue overrides from the desktop config tab. Other writers
        # skip these names so the override is not undone on the next tick.
        try:
            stamp = (state / 'config-values.json').stat().st_mtime_ns
            if stamp != config_values_stamp:
                loaded = read_json('config-values.json', {})
                if isinstance(loaded, dict):
                    # The selected firmware profile wins over stale values left
                    # by a previous Model 3/Y session.  Without this, the
                    # service mirror changes the native Cybertruck identity
                    # back to Model3 after the profile has loaded.
                    if os.environ.get('TESLA_NATIVE_CAR_TYPE') == 'Cybertruck':
                        loaded = dict(loaded)
                        loaded['VAPI_carType'] = 'Cybertruck'
                        loaded['GUI_carTypeFullName'] = 'Cybertruck'
                    config_values, config_values_stamp = loaded, stamp
                    car = car_config()
                    config_skip.clear()
                    explicit = read_json('config-explicit.json', [])
                    config_skip.update(name for name in loaded if name in car or name in explicit)  # car config and deliberate edits displace an app writer
        except FileNotFoundError:
            pass
        for writer in writers.values():
            writer.skip = config_skip
        try:
            stamp = (state / 'request-routes.json').stat().st_mtime_ns
        except FileNotFoundError:
            stamp = None
        if stamp != routes_stamp:
            request_router.routes, routes_stamp = load_routes(state / 'request-routes.json'), stamp

        # The CAN service records the gateway lock state here on each change; a
        # change makes this tick write the gateway signals to every display.
        try:
            stamp = (state / GATEWAY_LOCK).stat().st_mtime_ns
        except FileNotFoundError:
            stamp = None
        if stamp != gateway_lock_stamp:
            gateway_lock_stamp, service_dirty = stamp, True

        if tick >= next_inventory:
            next_inventory = tick + .5
            for service in MEDIA_NETWORK_SERVICES:
                try:
                    owner = str(bus.get_name_owner(service)) if bus.name_has_owner(service) else None
                    if not owner:
                        media_writers.pop(service, None)
                        media_owners.pop(service, None)
                        media_network_report.pop(service, None)
                    elif media_owners.get(service) != owner:
                        iface = dbus.Interface(bus.get_object(service, '/LocalDataValue'), 'com.tesla.LocalDataValue')
                        media_writers[service], media_owners[service] = DisplayWriter(iface, typed, batch=call_many), owner
                        next_network = 0
                except dbus.DBusException as exc:
                    errors[service] = str(exc)
            try:
                owner = str(bus.get_name_owner(DV_SERVER)) if bus.name_has_owner(DV_SERVER) else None
                if owner != dv_owner:
                    dv_owner, dv_writer = owner, owner and DisplayWriter(dbus.Interface(
                        bus.get_object(DV_SERVER, '/LocalDataValue', introspect=False), 'com.tesla.LocalDataValue'), typed)
                    dv_car_type = None
                    service_report.pop(DV_SERVER, None)
                    service_dirty = True
            except dbus.DBusException as exc:
                errors[DV_SERVER] = str(exc)
            for service in services:
                try:
                    owner = str(bus.get_name_owner(service)) if bus.name_has_owner(service) else None
                    if owner is None:
                        writers.pop(service, None)
                        owners.pop(service, None)
                        control_report.pop(service, None)
                        control_errors.pop(service, None)
                        service_report.pop(service, None)
                        service_details.pop(service, None)
                        if service == 'com.tesla.CenterDisplay':
                            body_router = BodyRequestRouter()
                        continue
                    if owners.get(service) != owner:
                        iface = dbus.Interface(bus.get_object(service, '/LocalDataValue'), 'com.tesla.LocalDataValue')
                        vehicle_profile_report[service] = apply_vehicle_profile(iface)
                        writer = DisplayWriter(iface, typed, batch=call_many)
                        ok, maximum = writer.read('GUI_audioVolumeMax')
                        volume_max[service] = maximum if ok and isinstance(maximum, (float, int)) and maximum > 0 else 10.333
                        request_baseline[service] = {}
                        writers[service], owners[service] = writer, owner
                        if service == 'com.tesla.CenterDisplay':
                            body_router = BodyRequestRouter()
                            request_router.restore(writer, time.time())
                        service_dirty = True
                        next_slow = 0
                        next_network = 0
                        last_controls = None
                except dbus.DBusException as exc:
                    errors[service] = str(exc)
        # Changes from the desktop control panel are authoritative for this tick.
        try:
            stamp = (state / 'vehicle-services.json').stat().st_mtime_ns
            changed_config = stamp != config_stamp
            if changed_config:
                model = VehicleServices.from_saved(read_json('vehicle-services.json'))
                config_stamp, service_dirty, last_source = stamp, True, 'desktop'
                errors.pop('config', None)
        except FileNotFoundError:
            changed_config = False
        except (ValueError, TypeError) as exc:
            changed_config = False
            errors['config'] = str(exc)

        # Native climate and audio controls update the same local model. Compare
        # against each display's last observed state to avoid a feedback loop.
        if tick >= next_requests:
            next_requests = tick + .25
            changes = {}
            body_readings = None
            for service in reversed(services):  # Center wins simultaneous changes.
                writer = writers.get(service)
                if not writer:
                    continue
                baseline = request_baseline.setdefault(service, {})
                try:
                    names = ['GUI_distanceUnits', *REQUEST_FIELDS.values()]
                    if service == 'com.tesla.CenterDisplay':
                        names.extend(BODY_REQUESTS)
                    readings = writer.read_many(names)
                    if service == 'com.tesla.CenterDisplay':
                        body_readings = readings
                    ok, units = readings['GUI_distanceUnits']
                    if distance_units.get(service) != units:
                        last_controls = None
                    distance_units[service] = units if ok else 'Miles'
                    for field, name in REQUEST_FIELDS.items():
                        ok, value = readings[name]
                        if not ok or value is None:
                            continue
                        old = baseline.get(name)
                        baseline[name] = value
                        value = decode_service_request(field, value, volume_max[service])
                        if changed_config:
                            continue
                        if old is None or not equivalent(old, baseline[name]):
                            try:
                                model.patched({field: value})
                                changes[field] = value
                            except (TypeError, ValueError):
                                pass
                except (dbus.DBusException, OSError) as exc:
                    errors[service] = str(exc)
            if changes:
                updated = model.patched(changes)
                if updated != model:
                    model, service_dirty, last_source = updated, True, 'native-ui'
            center_writer = writers.get('com.tesla.CenterDisplay')
            if center_writer and body_readings is not None:
                updated = body_router.poll(center_writer.interface, model, typed,
                                           desktop_changed=changed_config, readings=body_readings)
                if updated != model:
                    model, service_dirty, last_source = updated, True, 'native-ui'

        # Other settings the center display requests: accept them into their
        # status values so the UI shows the choice (see display_requests.py).
        center_writer = writers.get('com.tesla.CenterDisplay')
        if center_writer and tick >= next_display_requests:
            next_display_requests = tick + .25
            request_router.excluded = (set(REQUEST_FIELDS.values()) | set(BODY_REQUESTS) | app_owned()
                                       | car_config() | config_skip)
            try:
                # One small batch per poll: reading all ~200 names at once stalled this
                # 50ms loop for 1-2s and queued the center's GUI thread behind it. QtCar
                # saturates near 300 reads/s; with the other polls this keeps it near 220.
                request_router.poll(center_writer, time.time(), limit=16)
                errors.pop('display-requests', None)
            except (dbus.DBusException, OSError, ValueError, TypeError) as exc:
                errors['display-requests'] = str(exc)

        controls = Simulation.parse(read_json('controls.json', {}))
        current_controls = controls.as_dict()
        if controls.indicator != indicator_direction:
            indicator_direction, indicator_since = controls.indicator, tick
        if snapshot.get('checked_at') != last_network_stamp:
            next_network = 0
        replay = read_json('replay-status.json', {}) or {}
        request = read_json('replay-request.json', {}) or {}
        gps = replay_location(replay, request, time.time())
        motion_gps = read_json('fsd-motion-gps.json', {}) or {}
        if gps is None and 0 <= time.time() - motion_gps.get('updated_at', 0) < 2:
            gps = VehicleServices.parse({key: motion_gps[key]
                for key in ('latitude_deg', 'longitude_deg', 'heading_deg')})
        current_gps = gps.as_dict() if gps else None
        if current_gps is None and last_gps is not None:
            service_dirty = True

        if 'com.tesla.ClusterDisplay' in services:
            hold_cluster_fsd_off()
        gateway_lock = gateway_lock_display_values()
        for service, writer in tuple(writers.items()):
            try:
                if current_controls != last_controls or tick >= next_slow or service in control_errors:
                    driving = driving_values(controls)
                    driving['indicator'] = indicator_values(controls.indicator, tick - indicator_since)
                    # Keep ApViz motion inputs (signed/replay speed) while
                    # applying the display-unit-specific speedometer values.
                    driving['speed_kph'].update(
                        speed_display_values(controls.speed_kph, distance_units.get(service, 'Miles')))
                    control_report[service], _ = writer.apply(
                        driving, verify_cached=tick >= next_slow or service in control_errors)
                    control_errors.pop(service, None)
                indicator_report, _ = writer.apply({'indicator': indicator_values(controls.indicator, tick - indicator_since)})
                control_report.setdefault(service, {}).update(indicator_report)
                if (current_gps != last_gps or tick >= next_slow) and gps:
                    gps_signals = {k: v for k, v in display_values(gps).items()
                                   if k in ('latitude_deg', 'longitude_deg', 'heading_deg')}
                    # Native navigation reconnects can clear a fix without changing
                    # the desktop request. Confirm cached GPS values periodically.
                    gps_report, gps_details = writer.apply(gps_signals, verify_cached=tick >= next_slow)
                    service_report.setdefault(service, {}).update(gps_report)
                    service_details.setdefault(service, {}).update(gps_details)
                if service_dirty or tick >= next_services:
                    signals = display_values(model, volume_max.get(service, 10.333))
                    if gps:
                        signals = {k: v for k, v in signals.items() if k not in ('latitude_deg', 'longitude_deg', 'heading_deg')}
                    # The center display's gateway banner reads its own store, so
                    # mirror the lab gateway's lock state onto each display too.
                    signals['gateway_lock'] = gateway_lock
                    report, details = writer.apply(signals, verify_cached=tick >= next_services)
                    service_report.setdefault(service, {}).update(report)
                    service_details.setdefault(service, {}).update(details)
                    # Record our writes immediately, so they cannot be mistaken
                    # for a user request in the next 250ms native-input poll.
                    request_baseline[service] = {name: result[1] for name, result in
                                                 writer.read_many(REQUEST_FIELDS.values()).items()}
                if tick >= next_slow or current_gps != last_gps or service_dirty:
                    fix_report, fix_details = writer.apply(
                        {'gps_fix': navigation_fix(gps or model, time.time())}, verify_cached=True)
                    service_report.setdefault(service, {}).update(fix_report)
                    service_details.setdefault(service, {}).update(fix_details)
                if tick >= next_slow:
                    writer.apply({'awake': awake}, verify_cached=True)
                    _, usb_detail = writer.apply({'usb_storage': usb_display_values(state.parent)}, verify_cached=True)
                    usb_feedback = read_json('usb-storage-feedback.json', {})
                    usb_feedback[service] = usb_detail['usb_storage']
                    atomic_json('usb-storage-feedback.json', usb_feedback)
                if tick >= next_network and snapshot.get("checked_at") is not None:  # not before the first probe: the default says offline
                    writer.apply({'network': network_values(snapshot)}, verify_cached=True)
                # Recheck explicit local FSD UI inputs that firmware service defaults
                # can replace after startup. Other overrides are sent once.
                # Car-config names (the vehicle
                # profile's keys) are never written live: the firmware restarts its UI
                # for each changed one. They reach the displays through the persisted
                # store and the profile write at the next start.
                sent, car = config_sent.setdefault(service, {}), car_config()
                explicit = set(read_json('config-explicit.json', []))
                todo = pending_overrides(config_values, sent, car, explicit, refresh=tick >= next_slow)
                if todo:
                    owned = app_owned() - explicit  # a value the user set wins over the app's model
                    sent.update(todo)  # also the ones left to the app, so this is not recomputed every tick
                    todo = {name: value for name, value in todo.items() if name not in owned}
                if todo:
                    _, detail = writer.apply({'config': todo}, verify_cached=True)
                    config_report.setdefault(service, {}).update(detail['config'])
                errors.pop(service, None)
            except (dbus.DBusException, OSError, ValueError, TypeError) as exc:
                errors[service] = str(exc)
                control_errors[service] = str(exc)
                control_report[service] = {field: 'error' for field in current_controls}
        last_controls, last_gps = current_controls, current_gps
        if dv_writer and (tick >= next_services or service_dirty):
            mirrored = {'odometer_km': display_values(model, 10.333)['odometer_km'],
                        # The Service Mode backend reads gateway state from this store; this is
                        # what makes the "Confirm User Presence" modal follow the lab unlock.
                        'gateway_lock': gateway_lock,
                        # Opens the Service Mode "Alerts & DTCs" tool; the displays take it from here without a restart.
                        'alerts_panel': {'FEATURE_enableSUIAlertsPanel': True}}
            if os.environ.get('TESLA_NATIVE_FIRMWARE_VERSION'):
                mirrored['firmware_version'] = {'VAPI_carVersionString': os.environ['TESLA_NATIVE_FIRMWARE_VERSION']}
            try:
                if dv_car_type is None:
                    dv_car_type = {'VAPI_carType': config_values.get('VAPI_carType', awake['VAPI_carType'])}
                    mirrored['car_type'] = dv_car_type
                service_report[DV_SERVER] = {**service_report.get(DV_SERVER, {}), **dv_writer.apply(mirrored)[0]}
                errors.pop(DV_SERVER, None)
            except (dbus.DBusException, OSError, ValueError, TypeError) as exc:
                errors[DV_SERVER] = str(exc)
        if tick >= next_services or service_dirty:
            next_services, service_dirty = tick + 2, False
        if tick >= next_slow:
            next_slow = tick + 2
        if tick >= next_network and snapshot.get("checked_at") is not None:  # not before the first probe: the default says offline
            for service, writer in tuple(media_writers.items()):
                try:
                    _, detail = writer.apply({'network': media_network_values(snapshot)}, verify_cached=True)
                    media_network_report[service] = detail['network']
                    errors.pop(service, None)
                except (dbus.DBusException, OSError, ValueError, TypeError) as exc:
                    errors[service] = str(exc)
            next_network = tick + 30
            last_network_stamp = snapshot.get('checked_at')
        if tick >= next_report:
            now = time.time()
            atomic_json('controls-feedback.json', {'requested': current_controls, 'firmware': control_report,
                                                   'errors': control_errors,
                                                   'updated_at': now, 'tick_ms': 50,
                                                   'apply_duration_ms': round((time.monotonic()-tick)*1000, 1)})
            atomic_json('vehicle-services-feedback.json', {
                'state': model.as_dict(), 'requested': model.as_dict(), 'source': last_source,
                'config_mtime_ns': config_stamp,
                'firmware': service_report, 'signals': service_details, 'capabilities': CAPABILITIES,
                'gps_source': 'dashcam' if gps else 'desktop', 'errors': errors, 'updated_at': now,
                'media_network': media_network_report,
                'vehicle_profile': vehicle_profile_report,
                'body_requests': body_router.report,
            })
            atomic_json('display-requests-feedback.json', {**request_router.as_dict(), 'updated_at': now,
                                                           'dropped_calls': dropped_calls.snapshot()})
            atomic_json('config-values-feedback.json', {
                'requested': config_values, 'updated_at': now,
                'firmware': {name: statuses for name, statuses in config_report.items() if name in writers}})
            next_report = tick + .5
    except (dbus.DBusException, OSError, ValueError, TypeError) as exc:
        print(str(exc), flush=True)
    time.sleep(max(0, .05 - (time.monotonic() - tick)))
