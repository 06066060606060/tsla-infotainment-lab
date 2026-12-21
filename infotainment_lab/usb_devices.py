"""Explicit full-device USB/IP handoff to the native WSL host, not a file mount."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from core import atomic_json, load_json

SYS_USB = Path('/sys/bus/usb/devices')
SYS_BLOCK = Path('/sys/class/block')
USBIPD = Path('/mnt/c/Program Files/usbipd-win/usbipd.exe')
POWERSHELL = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'


def run(args, timeout=30):
    p = subprocess.run([str(x) for x in args], capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=timeout)
    if p.returncode:
        raise RuntimeError((p.stderr + '\n' + p.stdout).strip()[-2000:] or 'USB operation failed.')
    return p.stdout.lstrip('\ufeff')


def executable():
    return str(USBIPD) if USBIPD.is_file() else shutil.which('usbipd.exe')


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def linux_devices():
    result = []
    for device in sorted(SYS_USB.glob('*')):
        vid, pid = read(device / 'idVendor'), read(device / 'idProduct')
        if not vid or not pid or read(device / 'bDeviceClass') == '09':
            continue
        blocks = []
        for block in SYS_BLOCK.glob('*'):
            if device.resolve() in block.resolve().parents:
                path = Path('/dev') / block.name
                blocks.append({'path': str(path), 'readable': os.access(path, os.R_OK),
                               'writable': os.access(path, os.W_OK)})
        result.append({'bus': device.name, 'vid_pid': f'{vid}:{pid}'.lower(),
                       'description': read(device / 'product') or 'USB device',
                       'blocks': blocks})
    return result


def windows_devices(exe):
    parsed = json.loads(run([exe, 'state']))
    if not isinstance(parsed, dict) or not isinstance(parsed.get('Devices'), list):
        raise ValueError('Unsupported usbipd state format. Install usbipd-win 5 or newer.')
    result = []
    for item in parsed['Devices']:
        bus = item.get('BusId')
        if not isinstance(bus, str) or not re.fullmatch(r'[0-9]+-[0-9]+', bus):
            continue
        instance = item.get('InstanceId', '')
        match = re.search(r'VID_([0-9A-F]{4})&PID_([0-9A-F]{4})', instance, re.I)
        result.append({'busid': bus, 'description': str(item.get('Description') or 'USB device'),
                       'vid_pid': ':'.join(match.groups()).lower() if match else '',
                       'key': hashlib.sha256(instance.encode()).hexdigest(),
                       'shared': bool(item.get('PersistedGuid')),
                       'forced': bool(item.get('IsForced')),
                       'attached': bool(item.get('ClientIPAddress'))})
    return result


def status(data):
    exe = executable()
    owned = load_json(data / 'usb-devices.json', {})
    devices = windows_devices(exe) if exe else []
    for device in devices:
        device['owned'] = owned.get(device['busid']) == device['key']
    return {'wsl': bool(os.environ.get('WSL_DISTRO_NAME')), 'installed': bool(exe),
            'devices': devices, 'linux_devices': linux_devices(),
            'note': 'Full-device USB access is not read-only. Windows cannot use an attached device. '
                    'Firmware automount and startup scripts are not provided by USB/IP.'}


def admin_share(operation, busid):
    # Only these two verbs and a validated numeric bus ID can enter the UAC command.
    if operation not in ('bind', 'unbind', 'force-bind') or not re.fullmatch(r'[0-9]+-[0-9]+', busid):
        raise ValueError('Invalid USB sharing request.')
    verb = 'bind' if operation == 'force-bind' else operation
    extra = ",'--force'" if operation == 'force-bind' else ''
    # Resolve the installed executable through Windows PATH (including fresh installs).
    script = ("$ErrorActionPreference='Stop'; "
              "$p=Join-Path $env:ProgramFiles 'usbipd-win\\usbipd.exe'; "
              "if (!(Test-Path -LiteralPath $p)) { $p=(Get-Command usbipd.exe -ErrorAction Stop).Source }; "
              f"$r=Start-Process -FilePath $p -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList '{verb}','--busid','{busid}'{extra}; "
              "exit $r.ExitCode")
    encoded = base64.b64encode(script.encode('utf-16le')).decode()
    run([POWERSHELL, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded], timeout=100)


def has_mounts(devices, vid_pid):
    paths = {b['path'] for d in devices if d['vid_pid'] == vid_pid for b in d['blocks']}
    # Refuse detachment with mounted block filesystems; no force or lazy unmount.
    if not paths:
        return False
    entries = json.loads(run(['findmnt', '--json', '--output', 'SOURCE']))
    def walk(items):
        for item in items:
            if str(item.get('source', '')).split('[', 1)[0] in paths:
                return True
            if walk(item.get('children', [])):
                return True
        return False
    return walk(entries.get('filesystems', []))


def request(data, payload):
    operation = payload.get('operation', 'list')
    if operation == 'list':
        return status(data)
    if operation not in ('share', 'force-share', 'unshare', 'attach', 'detach'):
        raise ValueError('Unknown physical USB operation.')
    busid = payload.get('busid', '')
    if not isinstance(busid, str) or not re.fullmatch(r'[0-9]+-[0-9]+', busid):
        raise ValueError('Select a USB device from the current list.')
    exe = executable()
    if not exe or not os.environ.get('WSL_DISTRO_NAME'):
        raise ValueError('Windows USB handoff requires WSL and usbipd-win 5 or newer.')
    data.mkdir(parents=True, exist_ok=True)
    with (data / 'usb-devices.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        before = status(data)
        device = next((d for d in before['devices'] if d['busid'] == busid), None)
        if not device or not payload.get('key') or device['key'] != payload['key']:
            raise ValueError('USB device changed or was unplugged. Refresh and select it again.')
        owned = load_json(data / 'usb-devices.json', {})
        if operation in ('share', 'force-share', 'unshare'):
            if device['attached']:
                raise ValueError('Detach the device before changing its sharing state.')
            admin_share('force-bind' if operation == 'force-share' else 'bind' if operation == 'share' else 'unbind', busid)
        elif operation == 'attach':
            if device['attached']:
                raise ValueError('This device is already attached; its existing connection was left unchanged.')
            if not device['shared']:
                raise ValueError('Share the selected device first (Windows administrator prompt).')
            run([exe, 'attach', '--wsl', '--busid', busid], timeout=90)
            owned[busid] = device['key']
            atomic_json(data / 'usb-devices.json', owned)
        else:
            if not device['owned']:
                raise ValueError('This attachment was not created by this lab. Use its original USB manager to detach it.')
            import usb_storage
            virtual = load_json(data / 'usb-storage.json', {})
            paths = {b['path'] for d in before['linux_devices'] if d['vid_pid'] == device['vid_pid'] for b in d['blocks']}
            if virtual.get('kind') == 'physical' and virtual.get('source') in paths and usb_storage.mounted():
                raise ValueError('Eject USB storage in the lab before detaching its physical device.')
            if has_mounts(before['linux_devices'], device['vid_pid']):
                raise ValueError('The selected USB device has mounted filesystems. Unmount them before detaching.')
            run([exe, 'detach', '--busid', busid])
            owned.pop(busid, None)
            atomic_json(data / 'usb-devices.json', owned)
        for attempt in range(10):
            after = status(data)
            current = next((d for d in after['devices'] if d['busid'] == busid and d['key'] == device['key']), None)
            wanted = (current and (current['attached'] if operation == 'attach' else
                      not current['attached'] if operation == 'detach' else
                      current['forced'] if operation == 'force-share' else current['shared'] if operation == 'share' else not current['shared']))
            if wanted:
                after['operation'] = operation
                return after
            time.sleep(.2)
        raise RuntimeError('USB operation returned, but its new state was not confirmed. Refresh the device list.')


def storage_access_rule(gid):
    if type(gid) is not int or gid < 1000:
        raise ValueError('USB storage access requires a desktop user group.')
    return f'SUBSYSTEM=="block", SUBSYSTEMS=="usb", GROUP="{gid}", MODE="0640"\n'


def install_storage_access(gid, directory=Path('/etc/udev/rules.d')):
    rule = storage_access_rule(gid)
    target = directory / '99-zz-tsla-lab-usb-storage.rules'
    if any(p.is_symlink() for p in (target, directory, *directory.parents)):
        raise ValueError('Refusing a symbolic link in the USB rules path.')
    directory.mkdir(parents=True, exist_ok=True)
    target.write_text(rule)
    target.chmod(0o644)
    run(['udevadm', 'control', '--reload-rules'])
    return str(target)
