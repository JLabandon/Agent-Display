# V1 实现和接口

## 显示和渲染

```mermaid
flowchart TD
  C["ADB 客户端"] --> S["AgentDisplayService"]
  S --> D["AgentDisplayAdapter"]
  D --> W["逻辑显示与窗口"]
  S --> V["ViewRoot 帧证据"]
  W --> F["SurfaceFlinger"]
  V --> F
  F --> S
```

`AgentDisplayAdapter` 为每个会话创建一个 private、trusted、own-content-only 的逻辑显示设备，保留独立输入 viewport，显示移除时销毁该显示的任务。运行态和输入继续走 DMS、WMS、ATMS、InputDispatcher 现有路径。窗口焦点按显示作用域管理，系统常规电源状态仍生效。T1 的 ImageReader 保留建屏需要的 Surface，原型从未持续读取它。SF 的 Agent 标记阻止这个显示加入常规输出列表，layer transaction 和输入窗口信息仍由原管线处理。

`FLAG_AGENT_RENDER_SUSPENDED` 随逻辑显示状态分发。ViewRoot 跳过允许延迟的空闲硬件 draw，保留布局、输入和业务更新。首帧、WMS/BLAST 同步、待合并事务等必要工作可继续。软件绘制、SurfaceView、TextureView 和 WebView 走常规生产，观察会带相应降级证据。这个判断只作用于目标 ViewRoot，所以同进程普通屏拥有独立 gate。RenderThread 自有动画、系统合成层、部分不可识别的自定义 GPU producer 需要在启动环境中测量剩余工作。

单屏生产器每次持有一个带 ID 的 demand。首个请求启用目标显示的绘制，结束时释放自己的 demand 并恢复空闲策略。ViewRoot 提交完成后回报 layer ID、BLAST frame number 和回执时间。截图请求附带这些帧下界。SF 在构建实际截图 layer 快照时检查对应层可见且包含目标或更晚的 buffer。Java 返回的软件图像来自带有限 fence 等待的结果。窗口证据缺失或结构覆盖不完整时输出 UNVERIFIED。帧下界与异步业务 ACK 分开验证。

## 观察与输入顺序

Pull 和 Push 调用同一个生产器。捕获前后采样交互状态。同一操作最多两次捕获尝试，带总期限。观察保存捕获时 revision，Push 另保存对应的 event revision。捕获期间发生可见版本变动会重试并可能返回 `UNSTABLE`。

| 比较项 | 原型数据 | 覆盖边界 |
|---|---|---|
| Widget | 当前目标窗口的原生 View 树，比较可交互属性、enabled、裁剪后 bounds、parent/child 路径和 view ID | 不读取文本。无可用 View 树或虚拟 Accessibility 节点时记录未知 |
| Window | WMS 可见窗口顺序、frame、touchable region、focus、input flags 和 window type | Touch occlusion 的详细 InputDispatcher policy 仍需真机核对 |
| Display | 逻辑宽高、rotation、density 和电源状态 | 图像与输入使用逻辑像素坐标 |

ViewRoot 在 layout 后与可交互属性变更后报告结构摘要。InputMonitor 在输入窗口更新时发布 WMS 描述。DMS 在逻辑显示配置变化时发布显示状态。只有已 enroll 的显示进行摘要计算，纯颜色更新不会让框架扫描整树。在同一个 UI 提交内来回变化的状态可能只留下最后一次摘要。触控遮挡采用 WMS 可见窗口次序、区域、focus 和 modal 属性，InputDispatcher 特殊窗口、SurfaceControl 动画后的几何与所有自定义节点仍需单独验证。

journal 与观察生产、PNG 编码和传输分别运行。单屏生产有序，跨连接交付按 captureSequence 与 revision 仲裁。READY 提供 cursor 和 head，Runtime 先补齐已知历史再启动决策。每个确认 revision 独立保留，过时事件可显式 SUPERSEDED，历史溢出和断线可见。结构回调登记、提交与扫描次数分开计数。在截图前后检查 WMS 窗口与配置是否与 journal 一致。订阅空闲时的定时唤醒只检查连接状态。


`act` 注入目标 display ID 的触摸事件。捕获请求接收本会话已完成的 `afterActionId`。InputDispatcher 完成回执表示输入事件完成派发，任务成功由测试夹具 ACK 和截图共同验收。原型 CLI 支持 tap、swipe 和受限的 ASCII 键盘输入。Fixture 和 WMS 能采集窗口变化，IME、手势、键盘文字输入、旋转和多显示回归的覆盖待 Linux 验收。

## 权限、生命周期与传输

- 研究命令仅在 debuggable 镜像接受 ADB shell UID。会话以随机 generation、随机 owner token、当前 Android 用户和设备逻辑 ID 绑定。它以 ADB shell 用户域为信任边界。
- 同物理机的其他授权 ADB shell 共享 UID。令牌文件由 CLI 以 `0600` 创建，创建返回的令牌写入权限为 0600 的 handle。后续经 stdin 送入，不进命令行参数。应用侧窗口查询由 system UID 发起且匹配 AgentDisplay ID。
- Launch 经过标准 `am start --user … --display …` 私屏 owner 校验。SF 捕获使用目标 token，并依赖 WMS secure/policy 检查、保护内容策略及 SF 返回的安全层信息。截图缓冲区在编码或失败后关闭。
- 会话最多 4 个，每屏一个串行 producer、一个订阅、最多 16 个可见窗口。控制与流式输出使用独立的 6／4 worker 池，通过复制的文件描述符交付结果。PNG 上限 16 MiB。每帧 transport 写入期限 5 秒。同步 JNI Binder、编码及 InputDispatcher 本身的取消粒度仍有限。
- 显式 `release` 移除显示并关闭内部 reader。ADB 消失时，后续流 I/O 错误或最长 120 秒的订阅期限结束订阅。空闲会话由五分钟租约回收。用户切换与 display removal 也由租约检查路径清扫。

### 线上格式

Create、Status、Act 和 Release 返回 JSON。Pull/Subscribe 使用大端序双 `uint32` 头，随后依次是 UTF-8 元数据和 PNG。头部两个数值分别是元数据字节数和图片字节数。READY、失败帧的图片长度为 0。目标字段包含 `displayId`、`generation`、`captureLocator`、尺寸、旋转和逻辑坐标系。计时字段为 guest `elapsedRealtimeNanos`。Host 丢弃决策使用独立的 host monotonic 时钟。

## Gate 与 Runtime

输入临近派发前检查目标会话、当前结构和观察 ID，并记录 gateCheckedNs、dispatchNs 和两者间隔。ON 拒绝过期、未知或 UNVERIFIED 的观察，滑动期间检测到已确认 revision 变化会取消手势。OFF 仅用于受控对照，仍校验会话和观察身份。最终派发与 gate 检查之间保留可测的竞争窗口。

Runtime 同时处理订阅流、planner future 和输入完成。收到更新时推进决策 epoch、尝试取消旧 future，且丢弃后续返回的过期结果。失效或乱序图片不会被用于下一次 Act。补读与恢复路径同正常 Push 交付分开计数。真实输入是否命中，以独立夹具动作回调及 PNG 状态色块核对。
