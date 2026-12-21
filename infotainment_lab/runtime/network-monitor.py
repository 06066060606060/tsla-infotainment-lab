"""Root-owned, cgroup-scoped egress observer. Never captures packet payloads."""
import collections, ctypes as C, json, os, pwd, socket, struct, sys, time
from pathlib import Path
uid=int(sys.argv[1]); owner=pwd.getpwuid(uid)
if uid<1000: raise SystemExit('A desktop uid is required')
root=Path('/run')/f'tsla-network-{uid}';root.mkdir(exist_ok=True);os.chown(root,0,owner.pw_gid);root.chmod(0o750)
path=root/'control.sock';path.unlink(missing_ok=True)
server=socket.socket(socket.AF_UNIX);server.bind(str(path));os.chown(path,0,owner.pw_gid);path.chmod(0o660);server.listen(4);server.settimeout(.1)
lib=C.CDLL('libbpf.so.1',use_errno=True)
def declare(name,args,result):
 f=getattr(lib,name);f.argtypes=args;f.restype=result;return f
ptr=C.c_void_p; integer=C.c_int
open_obj=declare('bpf_object__open_file',[C.c_char_p,ptr],ptr)
load_obj=declare('bpf_object__load',[ptr],integer)
find_prog=declare('bpf_object__find_program_by_name',[ptr,C.c_char_p],ptr)
find_map=declare('bpf_object__find_map_fd_by_name',[ptr,C.c_char_p],integer)
attach=declare('bpf_program__attach_cgroup',[ptr,integer],ptr)
error=declare('libbpf_get_error',[ptr],C.c_long)
update=declare('bpf_map_update_elem',[integer,ptr,ptr,C.c_ulonglong],integer)
lookup=declare('bpf_map_lookup_elem',[integer,ptr,ptr],integer)
poll=declare('ring_buffer__poll',[ptr,integer],integer)
rows=collections.deque(maxlen=500); count=0
CALLBACK=C.CFUNCTYPE(integer,ptr,ptr,C.c_size_t)
@CALLBACK
def event(ctx,data,size):
 global count
 raw=C.string_at(data,size)
 stamp,family,proto,blocked,length=struct.unpack_from('<QIIII',raw)
 dest=socket.inet_ntop(socket.AF_INET if family==4 else socket.AF_INET6,raw[24:28] if family==4 else raw[24:40])
 count+=1
 rows.append({'sequence':count,'time':time.time()-(time.monotonic_ns()-stamp)/1e9,'destination':dest,'port':struct.unpack_from('<H',raw,40)[0], 'protocol':{6:'TCP',17:'UDP',1:'ICMP',58:'ICMPv6'}.get(proto,str(proto)), 'blocked':bool(blocked)})
 return 0
new_ring=declare('ring_buffer__new',[integer,CALLBACK,ptr,ptr],ptr)
obj=open_obj(b'/usr/local/lib/tsla-infotainment-network/network-egress.bpf.o',None)
if error(obj) or load_obj(obj): raise SystemExit('Unable to load egress BPF program')
policy_fd=find_map(obj,b'policy');lost_fd=find_map(obj,b'lost');key=C.c_uint(0)
ring=new_ring(find_map(obj,b'events'),event,None,None)
if error(ring): raise SystemExit('Unable to open network event ring')
state=Path('/var/lib/tsla-infotainment-network');state.mkdir(exist_ok=True)
policy_path=state/f'{uid}.json'
try: blocked=bool(json.loads(policy_path.read_text())['blocked'])
except (OSError,ValueError,KeyError): blocked=False
value=C.c_uint(int(blocked));assert update(policy_fd,C.byref(key),C.byref(value),0)==0
cg=Path(f'/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/tsla.slice/tsla-infotainment.slice')
link=None; attached_inode=None; failure='Waiting for the lab network slice'
destroy=declare('bpf_link__destroy',[ptr],integer)
while True:
 try: inode=cg.stat().st_ino
 except OSError: inode=None
 if inode!=attached_inode:
  if link: destroy(link);link=None
  attached_inode=None
  if inode:
   fd=os.open(cg,os.O_RDONLY)
   try: candidate=attach(find_prog(obj,b'observe'),fd)
   finally: os.close(fd)
   if error(candidate): failure='Cannot attach BPF to the lab slice'
   else: link=candidate;attached_inode=inode;failure=''
 poll(ring,20)
 try: client,_=server.accept()
 except socket.timeout: continue
 with client:
  client.settimeout(1)
  try:
   peer=struct.unpack('3i',client.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
   if peer not in (0,uid): raise ValueError('Wrong desktop user')
   data=client.recv(2048);request=json.loads(data)
   if request.get('operation','status')=='policy':
    if type(request.get('blocked')) is not bool: raise ValueError('Expected boolean policy')
    value=C.c_uint(int(request['blocked']))
    if update(policy_fd,C.byref(key),C.byref(value),0): raise RuntimeError('Kernel policy update failed')
    actual=C.c_uint();assert lookup(policy_fd,C.byref(key),C.byref(actual))==0
    if actual.value!=value.value: raise RuntimeError('Kernel readback mismatch')
    blocked=bool(actual.value)
    temp=policy_path.with_suffix('.new');temp.write_text(json.dumps({'blocked':blocked}));temp.replace(policy_path)
   elif request.get('operation','status')!='status': raise ValueError('Unknown network operation')
   lost=C.c_ulonglong();lookup(lost_fd,C.byref(key),C.byref(lost))
   response={'ok':True,'data':{'ready':bool(link),'blocked':blocked,'error':failure,'events':list(rows),'observed':count,'lost':lost.value,'scope':'Lab native session only; localhost is allowed'}}
  except Exception as exc: response={'ok':False,'error':str(exc)}
  try: client.sendall(json.dumps(response).encode())
  except OSError: pass
