#include <linux/bpf.h>
#include <bpf/bpf_helpers.h>
struct { __uint(type, BPF_MAP_TYPE_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, __u32); } policy SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_RINGBUF); __uint(max_entries, 1 << 20); } events SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, __u64); } lost SEC(".maps");
struct event { __u64 time; __u32 family, protocol, blocked, bytes; unsigned char destination[16]; __u16 port, pad; };
SEC("cgroup_skb/egress")
int observe(struct __sk_buff *skb) {
    unsigned char h[40] = {}; __u32 key=0, offset=0, family=0, proto=0;
    unsigned char dst[16]={};
    if (bpf_skb_load_bytes(skb, 0, h, 20)) return 1;
    if ((h[0] >> 4) == 4) {
        if (h[16] == 127) return 1;
        family=4; proto=h[9]; offset=(h[0]&15)*4;
        __builtin_memcpy(dst,h+16,4);
    } else if ((h[0] >> 4) == 6) {
        if (bpf_skb_load_bytes(skb,0,h,40)) return 1;
        int loop=1;
        for (int i=24;i<39;i++) if (h[i]) loop=0;
        if (loop && h[39]==1) return 1;
        family=6;proto=h[6];offset=40;__builtin_memcpy(dst,h+24,16);
    } else return 1;
    __u32 *rule=bpf_map_lookup_elem(&policy,&key); __u32 deny=rule && *rule;
    unsigned char transport[14]={}; __u16 port=0; int report=1;
    if (proto==6 || proto==17) {
        if (!bpf_skb_load_bytes(skb,offset,transport,proto==6?14:4)) {
            port=((__u16)transport[2]<<8)|transport[3];
            if (proto==6 && !deny) report=(transport[13]&0x12)==2;
        }
    }
    if (report) {
        struct event *e=bpf_ringbuf_reserve(&events,sizeof(*e),0);
        if(e) { __builtin_memset(e,0,sizeof(*e));e->time=bpf_ktime_get_ns();e->family=family;e->protocol=proto;e->blocked=deny;e->bytes=skb->len;e->port=port;__builtin_memcpy(e->destination,dst,16);bpf_ringbuf_submit(e,0); }
        else { __u64 *n=bpf_map_lookup_elem(&lost,&key);if(n)__sync_fetch_and_add(n,1); }
    }
    return deny?0:1;
}
char LICENSE[] SEC("license")="GPL";
