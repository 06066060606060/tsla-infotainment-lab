# Browser security review — 22 October 2026

The running lab uses Tesla's Chromium **148.0.7778.215** on Linux x86-64.
Its upstream version is behind published security fixes. Treat Internet browsing
as potentially exposed until the vendor patch set or a corrected build is verified.
The initial review was version-based. The [patch verification follow-up](browser-patch-verification.md) now reproduces the V8 regression and identifies the missing ANGLE fix in compiled code; the WebRTC case remains unconfirmed. No code-execution exploit was demonstrated.
No exploit was run and no vendor authentication or sandbox was disabled.

## Identification and evidence

- Project: `/home/xroot/tesla/tsla-infotainment-lab`.
- Running executable relative to the selected read-only firmware view:
  `usr/lib/tesla-chromium/tesla-chromium-main`.
- `--version`: `Chromium 148.0.7778.215`.
- SHA-256: `dfd8b61ac5255514a14a7ba4402de6e434b9742b805a6321eda60f1245bc45a1`.
- GNU build ID: `b736cb9bd879c73916c390ba5cfe9406265095a2`.
- Five browser instances: web browser, card, theater, media and Service Mode.
- The ordinary User-Agent is reduced to `Chrome/148.0.0.0`; UA Client Hints
  reports Chromium 148.0.7778.215, matching the executable.
- The upstream Linux 148.0.7778.215 release dates to 27 May 2026.
  [Google release bulletin](https://chromereleases.googleblog.com/2026/05/stable-channel-update-for-desktop_0877304591.html).
- As a current stable comparison, Google released Linux 156.0.8078.47 on
  20 October 2026. This does not establish Tesla compatibility or authorize
  substituting a stock binary.
  [Google release bulletin](https://chromereleases.googleblog.com/2026/10/stable-channel-update-for-desktop_02018666648.html).

## Selected known vulnerabilities

These entries match the detected upstream version and available components.
The initial candidates have now received targeted checks; see the linked
[patch verification evidence](browser-patch-verification.md) and limits for each entry. Stable release thresholds alone do not
model Extended Stable branches, backported fixes or downstream configuration.
No matching Tesla patch manifest was established during this review.

| CVE | Published issue / vendor severity | Stable fix reference | Assessment |
| --- | --- | --- | --- |
| [CVE-2026-11645](https://nvd.nist.gov/vuln/detail/CVE-2026-11645) | V8 out-of-bounds read/write; High; exploitation reported and listed in CISA KEV | 149.0.7827.103 (NVD reference) | Targeted regression fails: second field is undefined instead of 1.1. Corrective behavior absent/ineffective for this case. |
| [CVE-2026-10881](https://chromereleases.googleblog.com/2026/06/stable-channel-update-for-desktop.html) | ANGLE out-of-bounds read/write; Critical | 149.0.7827.53 | Missing upstream dirty-state update identified in the compiled bindBuffer function. No exploit test performed. |
| [CVE-2026-11074](https://nvd.nist.gov/vuln/detail/CVE-2026-11074) | Linux WebRTC use-after-free; Medium according to Chromium | 149.0.7827.53 | Portal-specific path not observed in this X11 session. Patch status remains unresolved. |

The 27 May bulletin's fixes are already part of the nominal detected baseline;
CVE numbers listed in that bulletin must not be reported as missing merely
because a Windows build number ends in .216 instead of Linux's .215.
This selected list is not a complete CVE inventory. Library-specific issues in
Widevine (manifest version 4.10.3050.0), media codecs and Tesla extensions were
not exhaustively assessed.

## Protections and lab configuration

- A sampled renderer has `Seccomp=2`, one filter, `NoNewPrivs=1`, no effective
  capabilities, and separate user, PID and network namespaces. A sampled
  utility process has equivalent indicators. The normal browser renderer was
  checked separately. These demonstrate active kernel isolation; they do not
  certify all sandbox policies or rule out escape vulnerabilities.
- `--disable-setuid-sandbox` is present. This disables the setuid helper;
  it is **not** equivalent to `--no-sandbox`. The observed renderer uses the
  namespace/seccomp sandbox. Browser main processes normally have broader access.
- The lab uses `--in-process-gpu` and `NetworkServiceInProcess2`. GPU and network
  processing share the browser process, reducing process separation compared
  with the standard multiprocess configuration. These options are existing
  compatibility workarounds, and were not changed during this review.
- The inspected browser command lines have no `--no-sandbox`,
  `--disable-web-security`, `--ignore-certificate-errors` or remote-debugging
  switch. This check does not prove that every protection is enabled.
- Browser processes run as the desktop user (UID 1000), and the sampled
  AppArmor label is `unconfined`. The read-only firmware mount does not isolate
  browser access to files or the network after a browser-process compromise.
- The media browser treats its one local HTTP origin as secure. Ordinary
  browsing does not have this override. No broad certificate exception was found.
- Firmware policy files restrict downloads, extensions and capture permissions;
  their presence was inspected, but actual policy loading was not certified.
  `ComponentUpdatesEnabled=false` concerns component updates; it is not proof
  that the firmware's browser binary has or lacks its own update mechanism.

## Local test page and validation

`infotainment_lab/runtime/welcome.html` preserves the existing touch, keyboard,
audio, video, scrolling and graphics checks and the user's external test link.
An invalid UTF-8 sequence and broken quote in the local HTTP handler had stopped
its first script from parsing; that handler is now valid UTF-8/JavaScript.
The added section provides:

- Full version identification through UA Client Hints, with reduced-UA fallback.
- Context/isolation signals, clearly separated from OS sandbox verification.
- Bounded arithmetic, a tiny WebAssembly function returning 42, and one WebGL
  color-clear/readback test. No malformed input or memory pressure is generated.
- WebRTC API presence without creating peers, accessing media or opening sockets.
- Three linked upstream advisories with explicitly qualified version assessments.
- A local JSON report for copying; no remote report upload or external script.

The page was copied into the running engine's runtime directory and reloaded in
its existing native browser. The native console report confirmed Linux Chromium
148.0.7778.215 and PASS for JavaScript, WebAssembly and WebGL. The loopback HTTP
context is secure according to the web platform, while crossOriginIsolated is
false; neither is a TLS or exploitability result. The local HTTP button returned
HTTP 200 and screenshots were inspected. Both inline scripts passed Node syntax
checking, and eight version/platform comparison boundary checks passed.
A separate headless invocation exited without producing results and was not
used as evidence. Private screenshots, raw process details and the original page
backup remain outside this repository.

## Recommended next changes

Use a supported, security-updated vendor build that preserves Tesla integration,
or keep the legacy browser limited to trusted local fixtures and use an updated
host browser for Internet pages. For stronger separation, run the whole lab in a
dedicated account or disposable VM. Any change to GPU/network process isolation
needs a separate compatibility test; no launch settings were changed here.
The follow-up establishes targeted V8 and ANGLE findings on this exact build.
A complete vendor patch inventory and the WebRTC patch status still require the
matching source/build configuration or further binary verification. The failing
V8 regression means this build must not be treated as fully security-corrected.
