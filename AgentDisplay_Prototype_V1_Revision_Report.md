# AgentDisplay V1 修订验证报告

本轮基于 Android 16 QPR2 的固定 manifest、frameworks/base 和 frameworks/native 版本。完整哈希见 [source-pins.json](environment/source-pins.json)。[初版报告](AgentDisplay_Prototype_V1_Report.md) 与历史基线继续保留。

| 项目 | 本机结果 | 补丁镜像验收 |
|---|---|---|
| 事件驱动 Push | ViewRoot、WMS、DMS 按结构变化写入有界 revision journal。Java 运行测试通过，涵盖补读、重连和溢出 | 等待镜像，尚无实际挂起期间的自动图像样本 |
| Pull 帧证明 | HWUI buffer、BLAST commit、SF 截图快照帧下界及捕获 fence 已接入源码。两份补丁通过正反向检查，18 个 Java 文件通过语法检查 | Soong / AIDL / JNI 联编及实际 frame ID 对齐待测 |
| Scoped suspension | 画面生产开关保留独立 T1 adapter 和辅助 Surface。按窗口记录 HWUI buffer 及 SF GPU queue 的代码已加入 | 实际 idle 像素生产、常规输出与输入连续性待测 |
| Runtime | 13 项 Python 测试通过，涵盖可控 future、取消与迟到结果、READY 补读、乱序和 gate reject | 实机协调 Action 与 Push 待测 |
| 夹具和像素校验 | 两次普通 VD W1 探针各收到一次点击 ACK。两张独立截图均解出状态码 1 和目标中心 (360, 640) | 补丁路径下首次 fresh 成功率待测 |
| F01–F14 | 编排入口已接入场景、独立尝试目录、输入和截图判定。现有 AVD 预检 14 项 BLOCKED | 完整试跑与重复组等待补丁镜像 |
| 全树构建 | Mac arm64，现有 AVD 为 Android 16 Google Play user，ro.debuggable=0 | 全树 resolved manifest、镜像、编译日志与产物哈希待 Linux 构建 |
| 性能 | 保留历史 1 Hz、30 Hz 等普通 VD 数据。修订轮只执行小规模 fixture smoke | P95、系统 CPU、gralloc、功耗和 T0 评估待核心功能通过 |

[Host 检查输出](results/revision-validation/host-checks.txt) · [普通 VD 像素校验](results/revision-validation/fixture-oracle.json) · [F01–F14 预检](results/revision-validation/stock-acceptance-summary.json)

## 验收覆盖

- F01–F04 检查设备身份、释放、心跳与生命周期、点击／滑动／文本的具名回调。B0/B1/B2 与 T1 可经同一事件比较器观测。
- F05 检查可读取的 HWUI 实际 buffer 回执、SF 截图帧下界和 GPU 虚拟显示成功 queue。系统 CPU、gralloc、HWC-only 输出和完整开销拆分需要补丁镜像的额外 trace。
- F06–F10 检查 Act 后 PNG、结构事件和图像的一次交付、同进程邻屏隔离、过期 action 及有界 journal。额外的真实传输饱和、旋转和 IME 兼容性、检测到交付之间的 stale action 分布尚未测量。
- F11–F14 检查基本授权、断链、secure 窗口、2／4 屏槽位、Settings 与独立 surface 路径。跨用户切换、底层 SF 权限负测试和所有在途释放组合仍需独立执行。App 或特定 producer 超出能力范围时报告 UNSUPPORTED。

本机截图校验只覆盖普通 VirtualDisplay 的测试夹具。F01–F14 日志中的 BLOCKED 来自 stock AVD 预检，未执行补丁系统验收。AIDL 的本机预处理在 sparse worktree 遇到平台 import 缺失，记录于 [aidl-check.txt](results/revision-validation/aidl-check.txt)。本轮没有模型请求。

## 下次集成

按 [Linux 构建说明](environment/LINUX_BUILD.md) 在获准的 x86-64 Linux 工作区先解析 lunch、构建并启动固定的未修改基线镜像，保存首次同步后的全树 resolved manifest。再应用两份补丁，依次验证增量构建、完整 userdebug、Cuttlefish 启动和 [设备验收命令](README.md#固定设备验收)。启动主机需要 KVM。编译与启动可分离。先验证 T1，再决定是否开展 T0。
