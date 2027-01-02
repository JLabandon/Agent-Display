# AgentDisplay Prototype V1

AgentDisplay is an Android 16 QPR2 research prototype. It provides an agent with a logical display and routes input to that display. Supported hardware-accelerated View windows can suspend regular drawing at idle. Pull requests and confirmed changes to widget, window, or display state share a screenshot producer. T1 keeps an internal surface for SurfaceFlinger display setup and suppresses regular GPU output on the agent display.

| Path | Contents |
| --- | --- |
| [patches/](patches/) | Pinned Android framework and SurfaceFlinger changes |
| [environment/source-pins.json](environment/source-pins.json) | Manifest and source revisions |
| [runtime/](runtime/) | Python 3.10+ ADB client and asynchronous offline planner |
| [fixtures/](fixtures/) | Android input, rendering, and lifecycle fixtures |
| [tests/](tests/) | Host checks, device acceptance, and Perfetto queries |
| [results/](results/) | Earlier measurements and stock fixture records |

## Build and boot

Use an x86-64 Linux build host with at least 400 GB free disk space and 64 GB RAM. The commands below use 16 build workers and retain both build outputs. Allocate additional disk for keeping both output directories and copying images. The boot host needs readable and writable `/dev/kvm`, Cuttlefish host packages, and permission to use the relevant KVM and networking groups. The guest command allocates 8 vCPU and 8 GiB. See the [AOSP host requirements](https://source.android.com/docs/setup/start/requirements) and [Cuttlefish setup](https://source.android.com/docs/devices/cuttlefish/get-started).

From the AgentDisplay checkout, create the pinned AOSP checkout and prepare separate output directories. Keep the generated manifest, command transcript, logs, and hashes with both artifacts.

```bash
set -euo pipefail
export AGENT_DISPLAY_REPO="$PWD"
mkdir -p ../aosp-agentdisplay ../agentdisplay-build-record
export BUILD_RECORD="$(cd ../agentdisplay-build-record && pwd)"
cd ../aosp-agentdisplay
bash "$AGENT_DISPLAY_REPO/build/preflight.sh" "$PWD" build
repo init -u https://android.googlesource.com/platform/manifest \
  -b android16-qpr2-release --partial-clone --clone-filter=blob:none
python3 "$AGENT_DISPLAY_REPO/environment/pin-manifest.py" "$PWD"
repo sync --no-manifest-update -c -j8
repo manifest -r -o "$BUILD_RECORD/resolved-manifest.xml"
bash "$AGENT_DISPLAY_REPO/patches/apply.sh" "$PWD" --check
```

Build and boot the unmodified image first. Run the baseline in its own Cuttlefish home and boot only one of the two guests at a time.

```bash
export OUT_DIR="$PWD/out/agentdisplay-baseline"
source build/envsetup.sh
lunch aosp_cf_x86_64_only_phone-aosp_current-userdebug
set -x
m -j16 2>&1 | tee "$BUILD_RECORD/baseline-build.log"
set +x
find "$ANDROID_PRODUCT_OUT" -maxdepth 1 \( -name '*.img' -o -name '*.zip' \) -type f \
  -exec sha256sum {} + > "$BUILD_RECORD/baseline-outputs.sha256"
bash "$AGENT_DISPLAY_REPO/build/preflight.sh" "$PWD" boot
mkdir -p "$BUILD_RECORD/baseline-guest"
HOME="$BUILD_RECORD/baseline-guest" launch_cvd --daemon --cpus=8 --memory_mb=8192
adb devices -l
# Set DEVICE_SERIAL to the baseline guest listed above.
adb -s "$DEVICE_SERIAL" wait-for-device
adb -s "$DEVICE_SERIAL" shell getprop sys.boot_completed | tee "$BUILD_RECORD/baseline-boot.txt"
HOME="$BUILD_RECORD/baseline-guest" stop_cvd
```

Apply both patches, build in the patched output directory, then boot and check the prototype command.

```bash
bash "$AGENT_DISPLAY_REPO/patches/apply.sh" "$PWD" --apply
export OUT_DIR="$PWD/out/agentdisplay-patched"
source build/envsetup.sh
lunch aosp_cf_x86_64_only_phone-aosp_current-userdebug
set -x
m -j16 2>&1 | tee "$BUILD_RECORD/patched-build.log"
set +x
find "$ANDROID_PRODUCT_OUT" -maxdepth 1 \( -name '*.img' -o -name '*.zip' \) -type f \
  -exec sha256sum {} + > "$BUILD_RECORD/patched-outputs.sha256"
sha256sum "$AGENT_DISPLAY_REPO"/patches/frameworks-*.patch > "$BUILD_RECORD/patches.sha256"
mkdir -p "$BUILD_RECORD/patched-guest"
HOME="$BUILD_RECORD/patched-guest" launch_cvd --daemon --cpus=8 --memory_mb=8192
adb devices -l
# Set DEVICE_SERIAL to the patched guest listed above.
adb -s "$DEVICE_SERIAL" wait-for-device
adb -s "$DEVICE_SERIAL" shell getprop sys.boot_completed | tee "$BUILD_RECORD/patched-boot.txt"
adb -s "$DEVICE_SERIAL" shell cmd display agentdisplay help
```

## Execution and protocol 8

Protocol 7 guests require the older client. Each successful image carries `events`, e.g. `[{"type":"live","text":"Saved"}]` or `[]`. Events alone never request a frame. Pull and Push drain the same session FIFO on successful write, even when a later plan supersedes the recipient. There is no replay or acknowledgement. Capacity is 1–32 (oldest dropped), text is capped at 96 UTF-16 units, and rule digit 5 (zero-based) is fixed at 1. The client accepts live, error and toast. Standard text Toast requires a single unchanged non-secure enrolled window matching the app UID and user on the final display. Show acceptance does not guarantee visible pixels. Only changes sampled by the existing widget walk are visible.

Use a matching host and guest. The client checks the shell version before allocating a display. Protocol 5 is reproducible at commit `96532d4979709257131178f488fdec765c65c662`. Use an isolated userdebug guest. Shell UID, owner token on stdin, current user, generation and display routing remain enforced. Secure and protected captures are denied.

* OBSERVE issues one Pull with a 5000 ms default device budget. For suspended View roots, the service sends one frame request per window before collecting individual replies under a shared deadline. A positive HWUI frame callback indicates buffer production. The screenshot fence covers the returned buffer. Neither establishes which application frame SurfaceFlinger sampled. Check `captureStatus`, `drawnWindows`, `widgetCoverage`, and the fixture pixels separately.
* THINK consumes the latest Pull. The selective policy requests a full Push for blocked, lost or moved center-point receivers. A dirty bit survives the Pull-to-THINK gap and coalesces updates during capture. A superseded Push is discarded before writing. The subscriber has an overall deadline. The Pull-only preset disables proactive images. Both presets collect visible live-region labels (including descendants) and explicit TextView errors. Added controls appear on a later image only if still present.
* ACT commits at the Runtime's final serial plan check. Updates already processed invalidate late plans. Changes unknown to the Runtime can still race dispatch. Android receives one display-targeted input sequence, followed by an immediate explicit Pull. Failed or ambiguous input is never retried. INPUT_FINISHED describes dispatch only. Use the fixture log and the independent state marker to assess the target and image.

The application publishes a bounded native View snapshot on enrollment, layout, relevant widget mutation or live-region notification. Pixel-only invalidation is outside this monitor. External producers and complex hierarchies may have partial coverage. Window epochs reject obsolete callbacks. Use enrollment status and the fixture event log to check structural updates.

## Local verification

Use JDK 17+, SDK platform 36 and build-tools 36.0.0. Supply clean pinned checkouts for the index checks and a patched base for Java tests.

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
bash tests/check-patches.sh "$BASE" "$NATIVE"
bash tests/check-state.sh "$PATCHED_BASE"
python3 tests/check_view.py "$PATCHED_BASE"
python3 tests/check_enrollment.py "$PATCHED_BASE"
bash fixtures/hwui/build.sh
git diff --check
```

## Device verification after rebuilding

Use fresh output directories. The test fixture sends synthetic UI events and runs only on a dedicated test guest.

```bash
adb -s "$DEVICE_SERIAL" shell cmd display agentdisplay help
adb -s "$DEVICE_SERIAL" install -r build/out/hwui/probe.apk
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --policy selective --mode push --late-planner --out build/out/selective
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --policy pull-only --mode loop --out build/out/pull
python3 tests/revision.py --serial "$DEVICE_SERIAL" --cases R1 R2 R3 R4 R5 R6 R7 R8 R9 --out build/out/events
python3 tests/acceptance.py --serial "$DEVICE_SERIAL" --cases F01 F03 F08 F11 F14 --out build/out/functional
bash tests/acceptance-matrix.sh "$DEVICE_SERIAL" build/out/matrix "$TRACE_PROCESSOR"
```

F05 and F12 identify a unique fixture layer before and after tracing. They count
distinct buffer frames received by SurfaceFlinger from that layer. Missing
transaction data or ambiguous layers invalidate the measurement. The legacy
BUFFER key in these metrics now uses the frameSource recorded in the result.
F05 records capture requests and regular output separately. The VD controls run on the patched guest. Preserve an independent stock build for later comparisons. Host test results do not establish device correctness or performance.

## Session observation options

Use the same guest for all settings. Recreate just the affected session to change them.

```python
h = client.create(width=720, height=1280, density=320, suspend=True,
                  observation_timeout_ms=10000, encoding="webp_lossless")
frame = client.pull(h, phase_seq=h["phaseSeq"])
# After an action use client.pull(h, after=action["actionId"], phase_seq=action["phaseSeq"]).
```

```text
create W H DPI SUSPEND RULES CAPACITY [committed|produced] [OPTIONS]
control W H DPI SUSPEND HZ RULES CAPACITY [OPTIONS]
pull GENERATION REQUEST_ID PHASE_SEQ [AFTER_ACTION_ID]
```

Options in either order are `--observation-timeout-ms N` (1 through 2147483647,
default 5000) and `--encoding png|webp_lossless|rgba8888` (default png).
Both settings are echoed in creation, status and image metadata. The same
options work with demo, acceptance, revision, system smoke and draw_sync.
The frame carries two big-endian uint32 lengths, JSON then image bytes
(up to 16 MiB). Keep the original .png, .webp or .rgba alongside its JSON.
WebP lossless uses effort 50. Raw rows contain unpremultiplied RGBA bytes
from getPixels, top first, stride width times four. Check transparent RGB
and rounding separately. Use ordinary sRGB fixtures.

Each Pull starts its uptime budget at shell entry, each Push at production.
Lock, parallel window requests, capture, readback and encoding share it.
Synchronous work may finish late and be rejected. Subscription expiry,
the session lease and the caller's overall Runtime timeout still apply.
Writing has a separate 5 s limit. Only Pull uses a host command timeout of
max(15, budget in seconds + 10). Use wm, view and gfx tracing for
AgentDisplay#budget and the capture, fence, copy, compression and write
slices. Keep device elapsed time, uptime and host monotonic time separate.

PNG and raw use the standard library. Install Pillow for WebP pixel checks.
With the fixture installed, use a fresh output directory for every run.

```sh
python3 -m pip install Pillow
python3 -c 'from PIL import features; assert features.check("webp")'
python3 tests/observation_matrix.py --serial "$DEVICE_SERIAL" --out "$OUT/matrix8"
```

Add `--dry-run` to list the seven draw commands. A live run also interleaves
default and 10000 ms sessions, checks a separate 1 ms request for timeout and
demand cleanup, then checks both survivors. An unexpected success is reported
without retry. Each tap or move scores only the first resulting image.

## On-demand draw synchronization (protocol 8)

The suspended policy remains fixed while the display is ON. Initial Pull,
subsequent Pull and selective Push use the same producer. Each supported
ViewRoot consumes its pending request in performDraw before registering
the RenderThread callback. The active reply can block another request but
cannot authorize another ordinary draw. Structural updates still run.
Before sending any frame command, the producer waits for each target's
first ordered structure callback under the shared observation deadline.
The watch pipe can arrive in either order. UNKNOWN structure still proves
registration. ACT, closure or replacement of a bound window cancels the wait.
A post-send DRAW_ENROLLMENT_PENDING remains an explicit failure.
Unsupported helpers can coexist with supported roots.
An entirely unsupported set fails with
DRAW_UNSUPPORTED. Required Android sync draws, work already in flight,
RenderThread animations and external producers can add physical buffers.
DEMAND_ACTIVE describes the producer lease. renderRequestedNs marks preparation
before window enumeration, ahead of any per-window frame command.

The default window reply requires both HWUI buffer production and a commit
notification merged into the requested BLAST frame before swap. Either callback
can arrive first. The reply and deadline belong to that request. A missing
buffer, expired request or replaced producer cannot yield a successful reply.
The service still uses one shared deadline across windows. This does not
guarantee that an application has handled an asynchronous action or painted
the expected pixels. VD and always-drawing displays receive no such frame requests.

On userdebug, suspended `create W H DPI 1 rules capacity` accepts an
optional `committed` (default) or `produced` (legacy comparison) argument.
The session fixes this mode at creation. The legacy path skips the marker.
Place the mode before named options. VD and always-drawing AD reject an explicit mode.

With the fixture installed, run one independent tap or read-only move per
fresh directory. These tests stop the fixture and release the test display.

```sh
for mode in committed produced; do
  for scenario in tap move; do
    python3 tests/draw_sync.py --serial "$DEVICE_SERIAL" --mode "$mode" \
      --case "$scenario" --out "$OUT/$mode-$scenario"
  done
done
```

Omit `--mode` to test the default. Use `--display VD` or `--display AD-ALWAYS`
without a mode for control captures. Compare the first image with the fixture
events. Count extra W2 buffers between production and the reply separately.

### Audit a single session outside the framework

Record view, wm and android.surfaceflinger.transactions using the repository
Perfetto configuration. Supply a requests CSV with id (session), display,
request (wire requestId) and hash (signed Java String hashCode of requestId).

```sh
python3 tests/window_trace.py requests.csv N033 session.perfetto-trace --processor "$TRACE_PROCESSOR"
```

The source can also be a directory containing signals.csv (ts and name),
tx.csv (ts, layer_id, frame, buffer and cached), bounds.csv and health.csv.
Each JSON line describes a request and window. Times are trace nanoseconds.
demand is the UI handoff, bound the merged marker, committed the transaction
callback, produced the buffer receipt and drawn the dual confirmation.
capture and listener delimit the screenshot request. sfFrames counts distinct
layer/frame identities with consistent buffer IDs from budget entry through
write completion, including unrelated or in-flight buffers on that layer.
Missing or conflicting evidence gives unknown. Verify pixels independently.

### Inspect the captured input (debug builds only)

Pass `--pause` to the single-session test. After its initial Pull, identify
the test display stack and the exact Workload buffer layer using
`adb -s "$DEVICE_SERIAL" shell dumpsys SurfaceFlinger`. Check the session
display and window identity. Skip unidentifiable or ambiguous traces.
In another terminal set both positive filters for this test only:

```sh
adb -s "$DEVICE_SERIAL" shell setprop debug.sf.ad_stack "$STACK"
adb -s "$DEVICE_SERIAL" shell setprop debug.sf.ad_layer "$LAYER"
adb -s "$DEVICE_SERIAL" shell perfetto --txt -c - -o /data/misc/perfetto-traces/ad-sync \
  < configs/agentdisplay-perfetto.pbtxt
```

Resume the test while tracing. After capture reset both properties to -1.
The filters default to disabled. No diagnostic layer walk runs without
active SF tracing and a matching display. Secure and protected layers are
excluded. Join `markerBound`, `bufferProduced`, `transactionCommitted` and
`drawn` by display, layer, producer and frame. `captureInput` records the SF
shot sequence, stack, layer, selected frame and input buffer (`shot d l f b`).
Use one outstanding capture at a time and match its snapshot interval.
The output screenshot buffer ID belongs to a different allocation.
Treat missing or ambiguous attribution as unknown. Report frame order and
pixel correctness separately, including failed attempts.
