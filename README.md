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

Use an x86-64 Linux build host with at least 400 GB free disk space and 64 GB RAM. The commands below use 16 build workers and retain both build outputs. Allocate additional disk for keeping both output directories and copying images. The boot host needs readable and writable `/dev/kvm`, Cuttlefish host packages, and permission to use the relevant KVM and networking groups. The guest command allocates 4 vCPU and 8 GiB. See the [AOSP host requirements](https://source.android.com/docs/setup/start/requirements) and [Cuttlefish setup](https://source.android.com/docs/devices/cuttlefish/get-started).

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
HOME="$BUILD_RECORD/baseline-guest" launch_cvd --daemon --cpus=4 --memory_mb=8192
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
HOME="$BUILD_RECORD/patched-guest" launch_cvd --daemon --cpus=4 --memory_mb=8192
adb devices -l
# Set DEVICE_SERIAL to the patched guest listed above.
adb -s "$DEVICE_SERIAL" wait-for-device
adb -s "$DEVICE_SERIAL" shell getprop sys.boot_completed | tee "$BUILD_RECORD/patched-boot.txt"
adb -s "$DEVICE_SERIAL" shell cmd display agentdisplay help
```

## Execution phases

Android continues to manage application, window, and process lifecycle. The display session owns the execution phase and its monotonic `phaseSeq`. Render suspension is driven by a valid screenshot demand and existing Android requirements for startup and synchronization.

| Entry | Required state | Success | Rejection or interruption |
| --- | --- | --- | --- |
| `pull` | OBSERVE and the matching phase sequence | Keeps OBSERVE and returns the captured revision. A post-action Pull supplies its action ID. | No new demand for a disallowed phase. A failed capture stays in OBSERVE. |
| `think` | OBSERVE with a verified Pull from that phase | Opens THINK at the Pull's actual revision. Push mode processes newer confirmed events before the first plan. | A stale Pull-only baseline fails. Missing events after a Push baseline terminate the session. |
| `subscribe` | Live session and no existing subscription | One connection spans all rounds. `THINK_READY` identifies the phase, actual baseline revision and opening head. | Disconnect, transport failure, or expiration of the stream terminates the session. Start a new session for a new run. |
| `act` | THINK with a verified source observation | Passes the structure barrier and revision gate, enters ACT for one input sequence, and returns to OBSERVE when input finishes. | A confirmed stale observation stays in THINK for the next Push. A first-event abort, partial input, or unknown outcome ends the Runtime task. |
| `observe` | THINK and the matching phase sequence | Returns to ordinary OBSERVE. Pull-only mode uses it for a confirmed stale pre-dispatch decision. | Wrong-phase requests send no input. |
| `stop` / `release` | Authenticated session | Stops new work. Release also destroys the display. | Already-started work can finish under its original phase ticket. |

OBSERVE only admits explicit Pull. THINK alone admits new Push demand. ACT continues the admitted input sequence and records structural changes, including scroll updates. A subsequent Pull can cover ACT history that rotated out of the bounded journal. Each eligible THINK event gets its own revision and outcome, including `SUPERSEDED` when a historical image is no longer reproducible. If an unread range expires, the service stops the session and records that range. The diagnostic `journal` command lists retained events.

This checkout uses shell and frame **protocol 5**. Upgrade the host client and guest together. The Runtime waits on the same subscription for a confirmed newer revision and uses the configured task deadline (`--timeout`). Guest capture and writes have their own bounded deadlines. Unverified images are available for diagnostics. The Runtime and the service require verified evidence for planning and input, including in the revision-gate-off experiment. Partial or unknown input terminates the run with its action ID when available.

## Run device checks

Set `ANDROID_SDK_ROOT` to an SDK with Android Platform 36 and Build Tools 36.0.0, `JAVA_HOME` to JDK 17 or newer, and `TRACE_PROCESSOR` to the Perfetto CLI with CSV query support. From the AgentDisplay checkout:

```bash
bash fixtures/hwui/build.sh
adb -s "$DEVICE_SERIAL" install --no-incremental -r build/out/hwui/probe.apk
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode loop --out build/out/loop
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode push --late-planner --out build/out/push
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode phases --late-planner --out build/out/phases
python3 tests/acceptance.py --serial "$DEVICE_SERIAL" --trace-processor "$TRACE_PROCESSOR" \
  --out build/out/acceptance-smoke
bash tests/acceptance-matrix.sh "$DEVICE_SERIAL" build/out/acceptance-matrix "$TRACE_PROCESSOR"
```

Each attempt preserves its own event records and available PNGs and traces. Use a new output directory for each batch. The matrix varies the workload scene, change stimulus, and number of concurrent displays. The `loop` and `push` demos complete one action and its correlated post-action Pull. The `phases` demo keeps the subscription open across two rounds, moves the target while the first planner is active, and checks a click followed by a real list swipe. Fixture events and screenshot state codes provide independent acknowledgment. The final Pull ends the run without another THINK.

F03 checks swipe, text, and popup input. F09 checks covered ACT history, the loss of events after a Pull baseline, and termination without replay. F10 exercises the stale-input gate and two-round demo. F13 checks simultaneous displays in different phases. F09 also verifies that the default phase policy rejects concurrent Pull during THINK.

### Session policies

Use Python 3.10+ and the matching guest. Commit `62a9839` contains the protocol 4 client.
The first ordered valid View callback establishes enrollment. The 500 ms pipe wait is diagnostic.
Select a policy on creation. Each run records its effective mapping, capacity and SHA-256.

```bash
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --policy legacy --mode push --out legacy
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --policy selective --mode push --late-planner --out selective
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --policy pull-only --mode loop --out pull
python3 tests/revision.py --serial "$DEVICE_SERIAL" --cases R1 R2 R3 R4 R5 R6 R7 R8 --out revision
```

Legacy tracks raw structural changes. Pull-only keeps the same gate without subscribing.
Selective triggers on BLOCKED, LOST and MOVED. ADDED and MESSAGE are historical by default.
Use `--rule ADDED=immediate` or `--rule MESSAGE=ignore` with selective.
The history tail holds 16 items by default (`--capacity 1..32`). Planner entry advances a
session cursor. An eviction gap appears as `missedHistory`. Historical entries are never actions.
Live text is limited to 96 UTF-16 units from eligible non-editable native live regions.
Keep PNGs and synthetic test evidence private. Input equivalence after a deferred change
requires an unambiguous hit on the same clickable View at the submitted point.
A failed equivalence check requests a fresh Pull. Center sampling has limited coverage
for custom dispatch, transformed controls and recycled lists.

### First patched-image acceptance

1. Build the pinned baseline and patched images in separate output directories. Retain the resolved manifest, Soong compiler output for Java, AIDL, JNI, and SurfaceFlinger C++, and the image hashes. Boot the patched image on a host with KVM and confirm `sys.boot_completed=1`, `ro.debuggable=1`, and `protocol=5` in `cmd display agentdisplay help`.
2. Install the fixture. Run F01 for display creation, verified capture and a real input acknowledgment. Run `--mode loop` for a single correlated Pull and action, then `--mode phases --late-planner` for two rounds across one subscription.
3. Run `--cases F03 F05 F06 F07 F08 F09 F10 F13` with the trace processor. Keep the phase counters, event outcomes, stop reason, raw fixture ACKs, and trace before moving on to F01–F14. For F09, report the covered ACT range and the separate expired range required by an old Pull baseline.
4. Save the guest log with `adb -s "$DEVICE_SERIAL" logcat -d -s AgentDisplay:I` and the host demo JSON lines. Pair `phaseSeq`, revision, observation ID, and action ID within each display generation. Report host and guest timestamps in their respective clock domains.

## Observation and input evidence

A window enrollment assigns an epoch. Stable ViewRoot snapshots advance its sequence. A capture checks window population, structure sequence, BLAST producer identity, and display configuration before and after the actual SurfaceFlinger screenshot. The screenshot evidence includes the captured layer's frame bound and a completed fence. A layout or app-side report still in flight can lead to an explicit retry or failure. Mutations that begin and end within one application commit can be indistinguishable from the unchanged state. Overlapped layers, independent producers, or unknown widget coverage can leave a capture unverified.

New input is admitted against the observed revision. Once submitted, a motion or key sequence can continue across widget changes. Closing the display or changing its configuration or permitted window scope can end input early. Dispatch completion, partial input, unknown outcomes, and fixture acknowledgment are recorded independently.

Status exposes per-display phase counters for confirmed changes, suppressed triggers, admissions, capture, encoding, and delivery. Producer counters include both the admitted stage and the stage at the measured operation. Guest timestamps accompany device records and host timestamps accompany runtime records. Actual produced buffers and output use the Perfetto markers. With View tracing enabled, widget snapshot slices and thread CPU samples carry the display and window epoch. Map epochs to a display generation via enrollment markers or `status.windowEpochs` and use the per-display phase markers for time attribution. This instrumentation samples structural monitoring in every execution phase.

F05 counts normal HWUI-produced buffers keyed by logical display, layer, producer, and frame. It compares idle and observation intervals, regular GPU queues, and actual task ACK/Pull counts after trace bounds and loss checks. HWC-only output is unavailable from these markers.

## Verification status

On macOS arm64, both patches passed forward and reverse application against the pinned source trees. The Python host suite and the Java phase, renderer-demand, journal, and window-epoch checks passed. The Java harness shares admission, snapshot comparison, and lease cleanup logic with the service. The stock AVD produced an independently acknowledged fixture click and matching PNG on an ordinary virtual display. The stock AVD reported `BLOCKED` at the patched-image preflight for F01–F14. A complete Soong build, patched boot, and all patched-device acceptance remain pending.

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
bash tests/check-patches.sh /path/to/frameworks/base /path/to/frameworks/native
bash tests/check-journal.sh /path/to/patched/frameworks/base
```
