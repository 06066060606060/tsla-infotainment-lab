# Network diagnostics

Diagnostics > Network observes outgoing IP packets from the native session's
`tsla-infotainment.slice` cgroup. The table shows timestamp, destination IP,
transport protocol, port when available, and kernel allow/drop decision.
Allowed does not mean a connection succeeded. TCP SYN packets represent new
connection attempts; UDP and other protocols are packet observations. When
blocking is enabled, outgoing packets on existing connections are dropped too.

The toggle blocks all non-loopback IPv4/IPv6 destinations, including LAN
addresses, for this slice. Unix sockets and localhost remain available. It
does not change networking for the desktop, Windows or unrelated WSL programs.
QEMU sessions are not supported. Restart pre-existing native sessions once to
move them into the monitored slice; the panel detects old placement.

Runtime setup installs clang/libbpf and a root-owned system service
`tsla-network-<uid>.service`. It loads a cgroup egress BPF program and serves a
local Unix control socket restricted to the desktop user. The user can request
status or a boolean policy only. Policy changes are read back from the kernel
and saved under `/var/lib/tsla-infotainment-network`. The firmware image is not
modified. Startup refuses to launch a new native session before the filter is
attached. The current development host already has the observer installed.

The UI retains the last 500 events. Ring-buffer losses are counted. No packet
payload is captured. DNS requests may appear as packets to a resolver; domain
names, DNS failures before any outgoing packet and failed syscalls which emit
no traffic are not captured. This is not a comprehensive syscall audit or a
security boundary against privileged code. The monitor must remain running;
its BPF link is process-owned. Check service health if the panel is unavailable.

Validation: controlled TCP tests with a listener on the host's non-loopback
address confirmed allow, block, loopback preservation and continued access
from an unrelated process. Both allow and drop events were received, with zero
ring-buffer losses. No firmware or real vehicle was required for these tests.
