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

## Run device checks

Set `ANDROID_SDK_ROOT` to an SDK with Android Platform 36 and Build Tools 36.0.0, `JAVA_HOME` to JDK 17 or newer, and `TRACE_PROCESSOR` to the Perfetto CLI with CSV query support. From the AgentDisplay checkout:

```bash
bash fixtures/hwui/build.sh
adb -s "$DEVICE_SERIAL" install --no-incremental -r build/out/hwui/probe.apk
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode loop --out build/out/loop
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode push --late-planner --out build/out/push
python3 tests/acceptance.py --serial "$DEVICE_SERIAL" --trace-processor "$TRACE_PROCESSOR" \
  --out build/out/acceptance-smoke
bash tests/acceptance-matrix.sh "$DEVICE_SERIAL" build/out/acceptance-matrix "$TRACE_PROCESSOR"
```

Each attempt preserves its own event records and available PNGs and traces. Use a new output directory for each batch. The matrix varies the workload scene, change stimulus, and number of concurrent displays. The offline runtime completes one input action and its correlated post-action Pull. It settles or records the outcome of submitted input on shutdown and stops with a terminal error when a replacement observation cannot be obtained.

## Observation and input evidence

A stable ViewRoot snapshot at a draw or handler boundary can advance a window's enrollment epoch and structure sequence. A capture checks window population, structure sequence, BLAST producer identity, and display configuration before and after the actual SurfaceFlinger screenshot. The screenshot evidence includes the captured layer's frame bound and a completed fence. A layout or app-side report still in flight can lead to an explicit retry or failure. Mutations that begin and end within one application commit can be indistinguishable from the unchanged state. Overlapped layers, independent producers, or unknown widget coverage can leave a capture unverified.

New input is admitted against the observed revision. Once submitted, a motion or key sequence can continue across widget changes. Closing the display or changing its configuration or permitted window scope can end input early. Dispatch completion, partial input, unknown outcomes, and fixture acknowledgment are recorded independently.

F05 counts normal HWUI-produced buffers keyed by logical display, layer, producer, and frame. It compares idle and observation intervals, regular GPU queues, and actual task ACK/Pull counts after trace bounds and loss checks. HWC-only output is unavailable from these markers.

## Verification status

On macOS arm64, both patches passed forward and reverse application against the pinned source trees. The Python host suite and Java journal and window-epoch checks passed. The Android fixture built and ran on the stock AVD, including a scroll and an independently acknowledged click at a stale coordinate. The stock AVD reported `BLOCKED` at the patched-image preflight for F01–F14. A complete Soong build, patched boot, and all patched-device acceptance remain pending.

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
bash tests/check-patches.sh /path/to/frameworks/base /path/to/frameworks/native
bash tests/check-journal.sh /path/to/patched/frameworks/base
```
