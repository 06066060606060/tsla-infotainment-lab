# Browser patch verification — 22 October 2026

The follow-up found a reproducible V8 regression and the missing upstream ANGLE
buffer-state fix in the audited Tesla build. This supersedes the initial
version-only classification for those two entries. The WebRTC entry remains
unconfirmed for this X11 lab configuration. No arbitrary memory access, code
execution payload, sandbox escape or firmware modification was attempted.

| CVE | Verified result | Evidence limit |
| --- | --- | --- |
| CVE-2026-11645 | The targeted class-field regression fails in Tesla Chromium: expected `[2, 1.1]`, observed a number `2` and `undefined`. The corrective behavior is absent/ineffective for this case. | Demonstrates the known incorrect behavior, not a working code-execution exploit or exact C++ instruction mapping. |
| CVE-2026-10881 | The upstream `setBufferBindingDirty` correction is absent from the identified compiled `StateManagerGL::bindBuffer` path. | Static confirmation of the missing upstream change; no arbitrary-memory or exploit test was run, and alternate downstream mitigations are not exhaustively excluded. |
| CVE-2026-11074 | Not shown reachable in the current X11 session. No portal service or relevant PipeWire/portal strings/imports were found in the inspected browser. | Not a proof that the patch is present or that every possible configuration is unaffected. |

## Audited artifacts

All paths below are relative to the selected read-only firmware view under
`usr/lib/tesla-chromium/`. Loaded process mappings were checked against that view.

| Artifact | SHA-256 | GNU build ID |
| --- | --- | --- |
| `tesla-chromium-main` | `dfd8b61ac5255514a14a7ba4402de6e434b9742b805a6321eda60f1245bc45a1` | `b736cb9bd879c73916c390ba5cfe9406265095a2` |
| `libGLESv2.so` | `c5996383214fa46439f1ed4475151a31763042c1ea3b14b30396dda961738ff9` | `90c04256e5334e5bb2e0b5744af827ae76b699c5` |

The browser embeds V8 **14.8.178.28**. The loaded GLES library embeds
**ANGLE 2.1.27515, git hash a101e2d1db6d**. These match the dependency revisions
in the upstream Chromium 148.0.7778.215
[DEPS file](https://chromium.googlesource.com/chromium/src/+/148.0.7778.215/DEPS).
Embedded version metadata alone is not patch attestation; the additional checks
below establish the narrower findings in the table.

## V8: targeted behavioral check

The official fix adds a dictionary-map guard after `Map::PrepareForDataProperty`
in `TryFastAddDataProperty`, before the fast object migration/write continues.
The public regression uses a class extending Function: a computed class field
initially receives an integer, then receives a floating-point value when a
second instance is constructed.

- [Original fix](https://chromium.googlesource.com/v8/v8/+/3c869652b039fc1fc9fbe035c6af879317e8b9f3).
- [M149 fix and regression reference](https://chromium.googlesource.com/v8/v8/+/346c5c56a657a35d8c0e11c9463aeea7d83b857b).
- [Matching upstream V8 baseline](https://chromium.googlesource.com/v8/v8/+/5e24a1fd6ffb840b93ee90a800897fcb4d60eeab/src/objects/js-objects.cc)
  lacks the post-preparation dictionary-map check. This baseline fact does not,
  by itself, establish the downstream Tesla code.

The local page now offers **Run V8 patch regression**. It constructs just two
objects in a worker, checks ordinary field values and terminates the worker.
It does not groom the heap, read/write arbitrary addresses or try to execute
injected code. It is opt-in rather than part of the automatic capability checks;
a vulnerable engine can close the tab. PASS alone does not attest patch presence.

Repeated native runs reported FAIL. Typed runs explicitly reported field types:
first `number: 2`, second `undefined: undefined`, instead of `number: 1.1`.
JSON array serialization turns undefined into null, so the typed diagnostic was
added to remove that ambiguity. Browser-reported version: 148.0.7778.215.
The identical worker body returned PASS and `[2, 1.1]` under an independent
Node v22.20.0 / V8 12.4.254.21-node.33 control. That older control establishes the
expected JavaScript behavior; it is not a claim that the control has this patch.

The result is retained in the page's copyable JSON report. ERROR and TIMEOUT
produce no patch verdict. A passing capability test is never treated as a fix.

## ANGLE: compiled buffer-state path

The official fix is
[commit 1c82f3a0bd18d2046fa38ccffffbcc45891f0301](https://chromium.googlesource.com/angle/angle/+/1c82f3a0bd18d2046fa38ccffffbcc45891f0301)
([review 7774027](https://chromium-review.googlesource.com/c/angle/angle/+/7774027)).
It records internal buffer binding changes in the local dirty bits, including
pixel pack/unpack bindings. This prevents later frontend synchronization from
leaving a stale native pixel buffer bound.

The exact embedded ANGLE revision's
[StateManagerGL.cpp](https://chromium.googlesource.com/angle/angle/+/a101e2d1db6da927325273566fe8f5404fa3a9bd/src/libANGLE/renderer/gl/StateManagerGL.cpp)
lacks this change. More importantly, the actual Tesla library was disassembled:

- `gl::ToGLenum(BufferBinding)` identified at ELF virtual address `0x43f0b0`
  by its complete 13-case packed-enum conversion, including pixel pack/unpack.
- Its callers identify `StateManagerGL::bindBuffer` at `0x3e8560..0x3e85a8`.
  Its arguments, 13-entry cache at object offset `0x3e0`, cached-buffer update
  and GL dispatch match the source. Adjacent BufferGL upload calls distinguish
  the bindBuffer dispatch slot from bufferData/bufferSubData.
- On a changed binding, the native cache is written at `0x3e8581`, the enum is
  converted at `0x3e8594`, then the method restores its stack and tail-jumps to
  the native GL function at `0x3e85a4`. There is no local dirty-bit update before
  dispatch, no `setBufferBindingDirty` call, and no continuation after dispatch.

This identifies the missing upstream operation in compiled code rather than
assuming it from the version string. The normal page's WebGL renderer reports
ANGLE over D3D12/Intel through OpenGL 4.1, and the inspected GLES library is mapped
into the browser. WebGL capability alone was not used to prove the missing fix.
The addresses and layout are specific to the recorded SHA/build ID.

## WebRTC: qualified result

[Commit 9dde36ebf937da0ab92837932b253cc3d42c8dc2](https://webrtc.googlesource.com/src/+/9dde36ebf937da0ab92837932b253cc3d42c8dc2)
protects asynchronous ScreenCast/Camera portal callbacks using `PortalGuard`.
The Chromium baseline's WebRTC dependency is
`e3ee86921c57b9f8921045e77f098604803cb66c`; its screencast source lacks that guard.
That still does not establish which optional capture components Tesla compiled.

The inspected Tesla browser has no matches for `ScreenCastPortal`,
`BaseCapturerPipeWire`, `PipeWire`, the corresponding source filenames, portal
ScreenCast/Camera interface names, or the examined GDBus proxy calls. Its private
D-Bus has no `org.freedesktop.portal.Desktop`, and the lab runs X11. No capture
permissions or portal calls were exercised. These observations support a limited
runtime exposure finding, not a definitive patched/unpatched verdict.

## Changes and validation

Only the local diagnostic HTML and audit documentation changed. The page now
reports the actual graphics backend and offers the bounded V8 regression, with
PASS/FAIL/ERROR/TIMEOUT and typed result values in its JSON report. Running the
ordinary checks again retains the last regression result for the same reported
browser version. No background regression loop or automatic probe was added.

All three inline scripts parsed under Node; eight comparison boundary checks
and the regression control passed. A native rerun of ordinary checks preserved
the FAIL regression result in the JSON report; the OS session remained running.
Native screenshots and typed console results were inspected. Raw source/diff
reference downloads, disassembly notes and screenshots remain private outside
Git. No whole firmware file or browser binary was copied into the repository.
