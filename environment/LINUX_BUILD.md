# Linux 构建与启动

| 项目 | 构建主机 | Cuttlefish 启动主机 |
|---|---|---|
| 系统 | x86-64 Linux，glibc ≥ 2.17，Ubuntu 22.04 LTS 可作为起点 | x86-64 Linux，Cuttlefish host packages |
| 磁盘 | AOSP 官方要求至少 400 GB 可用空间。首次部署可预留 500 GB SSD 工作空间和匹配的用户配额 | 单实例预留 40 GB 用于解包、可写镜像和 trace。以实际产物大小和实例配置核对 |
| 内存 | 官方最低 64 GB。构建和虚拟机同机运行时预留额外内存 | 单实例起点 8 GiB guest 内存，另留 host 内存 |
| CPU | 建议至少 16 个可用逻辑核。40 核机器可从 `m -j24` 开始，按共享配额调节 | 单实例起点 4 vCPU |
| 虚拟化 | 编译和打包无需 KVM | 可读写的 `/dev/kvm`，裸机 VT-x/AMD-V 或上层启用嵌套虚拟化。用户具备 `kvm`、`cvdnetwork`、`render` 组权限 |
| 网络 | 初次安装与同步需要 Repo、Google Git 和 GitHub 访问 | 本地验收经 ADB 和本地 APK 执行 |

官方参考：[AOSP 构建要求](https://source.android.com/docs/setup/start/requirements)、[构建命令](https://source.android.com/docs/setup/build/building)、[Cuttlefish 主机安装](https://source.android.com/docs/devices/cuttlefish/get-started)。

先在学校服务器上用 `df -h <工作目录>` 和用户配额确认实际可用空间。此前探测的 academy11 有 40 个逻辑核、约 350 GiB 内存，未发现 `/dev/kvm`。如共享盘空间和配额充足，可承担构建。可在另一台具备 KVM 的 Linux 主机启动配对的 host 与 guest 产物。

## 源码与补丁

安装官方构建说明列出的宿主依赖和 Repo launcher。平台 JDK/Clang 由 AOSP 工作树提供。用新目录保留基线，运行：

```bash
git clone https://github.com/JLabandon/Agent-Display.git
export AGENT_DISPLAY_REPO="$PWD/Agent-Display"
mkdir aosp-agentdisplay
cd aosp-agentdisplay
bash "$AGENT_DISPLAY_REPO/build/preflight.sh" "$PWD" build
repo init -u https://android.googlesource.com/platform/manifest \
  -b android16-qpr2-release --partial-clone --clone-filter=blob:none
python3 "$AGENT_DISPLAY_REPO/environment/pin-manifest.py" "$PWD"
repo sync --no-manifest-update -c -j8
mkdir -p out/agentdisplay
repo manifest -r -o "$PWD/out/agentdisplay/resolved-manifest.xml"
bash "$AGENT_DISPLAY_REPO/patches/apply.sh" "$PWD" --check
bash "$AGENT_DISPLAY_REPO/patches/apply.sh" "$PWD" --apply
```

[源码清单](source-pins.json) 固定 manifest 版本和两个修改项目的完整 SHA。该 manifest 对其他项目仍包含分支引用。第一次同步时产出的 `resolved-manifest.xml` 才是全树的提交锁定文件，随构建产物保留。补丁应用脚本会检查源码 SHA、工作树状态和两个补丁的可应用性。

## 构建和打包

目标为 Android 16 QPR2 Cuttlefish x86-64 phone `userdebug`。先确认同步树中的 product 和 release config 可用。以下 lunch 形式来自 AOSP 官方构建说明，当前本机尚未执行该分支的 Soong 解析。

```bash
source build/envsetup.sh
lunch aosp_cf_x86_64_only_phone-aosp_current-userdebug
get_build_var TARGET_PRODUCT
get_build_var TARGET_BUILD_VARIANT
get_build_var BUILD_ID

# 可选的早期编译检查
m -j16 framework-minus-apex services surfaceflinger

# 完整镜像和独立迁移产物
m -j24
m -j24 dist
ls out/dist/*img*.zip out/dist/cvd-host_package.tar.gz
sha256sum out/dist/*img*.zip out/dist/cvd-host_package.tar.gz \
  out/agentdisplay/resolved-manifest.xml
```

记录 `lunch` 输出、构建完成状态、镜像和 host package 的 SHA-256。在同一构建树启动可直接使用 `launch_cvd --daemon --cpus=4 --memory_mb=8192`。分主机启动时将同批次 `cvd-host_package.tar.gz`、`aosp_cf_x86_64_only_phone-img-*.zip`、manifest 和校验值复制到启动主机。按官方 Cuttlefish 文档安装 host 依赖并重新登录，使用户组生效：

```bash
bash "$AGENT_DISPLAY_REPO/build/preflight.sh" "$PWD" boot
mkdir -p cf-agentdisplay
cd cf-agentdisplay
tar xf ../cvd-host_package.tar.gz
unzip ../aosp_cf_x86_64_only_phone-img-*.zip
HOME="$PWD" ./bin/launch_cvd --daemon --cpus=4 --memory_mb=8192
adb devices -l
```

用 `adb -s <serial> shell getprop sys.boot_completed` 核对启动完成，用 `getprop ro.debuggable` 核对值为 1。运行 [README](../README.md) 中的补丁系统验收命令。普通 Google Play `user` AVD 用于 B0–B3。本项目没有覆盖本机 AVD 镜像。
