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
| `think` | OBSERVE with an accepted Pull from that phase | Opens THINK at the Pull's actual revision. A Push session reconciles newer revisions before planning. | An invalid baseline stays in OBSERVE. Pull-only mode can refresh a stale baseline once. |
| `subscribe` | Live session with no existing subscriber | Keeps one connection across rounds. `THINK_READY` identifies the phase, Pull-covered range, and effective resume cursor. | A disconnect pauses Push. Reconnect within three seconds using the same phase and last consumed cursor. A missed THINK history is an explicit error. |
| `act` | THINK and a valid decision source | After the structure barrier and gate, enters ACT for one input sequence and returns to OBSERVE. | A stale decision stays in THINK. An admitted action that aborts before dispatch returns to OBSERVE. Partial or unknown delivery permits only recovery observation before stopping or rebuilding. |
| `observe` | THINK and the matching phase sequence | Returns to OBSERVE for an explicit recovery Pull. | A wrong-phase call leaves the session unchanged and sends no input. |
| `stop` / `release` | Authenticated session | Stops new work. Release also destroys the display. | A packet already being written can finish; the Runtime ignores its obsolete phase sequence. |

New Push demand is eligible only in THINK with a connected subscriber. Pull is eligible only in OBSERVE. Changes in OBSERVE and ACT still advance the journal. When a Pull covers revisions that rotated out of the journal during ACT, the next THINK advertises the covered interval and continues after the snapshot revision. Outstanding THINK revisions and source overflow have separate failure paths. The runtime's planner epoch identifies a planning future; the service's phase sequence identifies work on the display.

This checkout uses shell and frame protocol 2. Upgrade the host client and guest image together. A diagnostic Pull alone (including the final Pull of a demo) leaves the session in OBSERVE. A lost subscription or session stop can strand work already in SurfaceFlinger, encoding, or transport. The producer checks the phase at admission, capture, and publication, and records work that completes in a different phase.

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

F03 checks swipe, text, and popup input. F09 checks covered ACT history and explicit THINK overflow. F10 exercises the stale-input gate and two-round demo. F13 checks simultaneous displays in different phases. F09 also verifies that the default phase policy rejects concurrent Pull during THINK.

For a later device comparison, run the same workload, seed, input sequence, and planner timings with an explicitly selected continuous-Push research control. That control would share the gate, journal monitoring, and observation producer, with only Push eligibility changed. It is pending. The Revision 2 commit describes the previous continuous-subscription behavior and can help construct the control; its raw results are historical. Compare phase counters, actual trace events, acknowledged input, and post-action Pull latency within matched runs.

## Observation and input evidence

A stable ViewRoot snapshot at a draw or handler boundary can advance a window's enrollment epoch and structure sequence. A capture checks window population, structure sequence, BLAST producer identity, and display configuration before and after the actual SurfaceFlinger screenshot. The screenshot evidence includes the captured layer's frame bound and a completed fence. A layout or app-side report still in flight can lead to an explicit retry or failure. Mutations that begin and end within one application commit can be indistinguishable from the unchanged state. Overlapped layers, independent producers, or unknown widget coverage can leave a capture unverified.

New input is admitted against the observed revision. Once submitted, a motion or key sequence can continue across widget changes. Closing the display or changing its configuration or permitted window scope can end input early. Dispatch completion, partial input, unknown outcomes, and fixture acknowledgment are recorded independently.

Status exposes per-display phase counters for confirmed changes, suppressed triggers, admissions, capture, encoding, and delivery. Producer counters include both the admitted stage and the stage at the measured operation. Guest timestamps accompany device records and host timestamps accompany runtime records. Actual produced buffers and output use the Perfetto markers.

F05 counts normal HWUI-produced buffers keyed by logical display, layer, producer, and frame. It compares idle and observation intervals, regular GPU queues, and actual task ACK/Pull counts after trace bounds and loss checks. HWC-only output is unavailable from these markers.

## Verification status

On macOS arm64, both patches passed forward and reverse application against the pinned source trees. The Python host suite and the Java execution-phase, journal, and window-epoch checks passed. The Android fixture built and ran on the stock AVD, using ordinary virtual displays to verify target movement, click, and scroll acknowledgments. The stock AVD reported `BLOCKED` at the patched-image preflight for F01–F14. A complete Soong build, patched boot, and all patched-device acceptance remain pending.

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
bash tests/check-patches.sh /path/to/frameworks/base /path/to/frameworks/native
bash tests/check-journal.sh /path/to/patched/frameworks/base
```
