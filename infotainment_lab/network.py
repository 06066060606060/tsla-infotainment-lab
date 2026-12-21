"""Client for the privileged, session-scoped network monitor."""
import json, os, socket
from pathlib import Path


def request(payload):
    path=Path('/run')/f'tsla-network-{os.getuid()}'/'control.sock'
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(3);sock.connect(str(path));sock.sendall(json.dumps(payload).encode())
            chunks=[]
            while True:
                chunk=sock.recv(65536)
                if not chunk: break
                chunks.append(chunk)
                if sum(map(len,chunks))>2000000: raise ValueError('Network response too large')
        result=json.loads(b''.join(chunks))
    except (FileNotFoundError,ConnectionRefusedError):
        if payload.get('operation','status')!='status': raise RuntimeError('Run Runtime setup before changing network policy.')
        return {'ready':False,'blocked':False,'error':'Run Runtime setup to install the network observer.','events':[]}
    if not result.get('ok'): raise RuntimeError(result.get('error','Network observer failed'))
    return result['data']


def install(uid, package):
    import pwd, shutil, subprocess
    if os.geteuid()!=0 or uid<1000: raise ValueError('Network setup requires root and a desktop uid')
    pwd.getpwuid(uid)
    destination=Path('/usr/local/lib/tsla-infotainment-network')
    if destination.is_symlink(): raise ValueError('Refusing symbolic link in network installation')
    destination.mkdir(parents=True,exist_ok=True)
    for name in ('network-monitor.py','network-egress.bpf.c'):
        target=destination/name
        if target.is_symlink(): raise ValueError('Refusing symbolic link in network installation')
        shutil.copyfile(package/'runtime'/name,target);target.chmod(0o644)
    subprocess.run(['clang','-O2','-g','-target','bpf','-I/usr/include/x86_64-linux-gnu','-c',str(destination/'network-egress.bpf.c'),'-o',str(destination/'network-egress.bpf.o')],check=True)
    unit=Path('/etc/systemd/system')/f'tsla-network-{uid}.service'
    if unit.is_symlink(): raise ValueError('Refusing symbolic link in network service')
    unit.write_text('[Unit]\nDescription=Infotainment Lab scoped network observer\nAfter=systemd-user-sessions.service\n[Service]\nExecStart=/usr/bin/python3 '+str(destination/'network-monitor.py')+' '+str(uid)+'\nRestart=on-failure\nRestartSec=2\n[Install]\nWantedBy=multi-user.target\n')
    subprocess.run(['systemctl','daemon-reload'],check=True)
    subprocess.run(['systemctl','enable','--now',unit.name],check=True)
