# 0001 独立显示、T1 输出与帧证据

| 决策 | 实现依据 | 确认方式 |
|---|---|---|
| 独立 adapter/device | DMS 接受 `DisplayAdapter` 设备并创建逻辑显示，生命周期沿用仓库与映射器 | F01、F11、F12 |
| T1 辅助 Surface | 固定版本 SF 的虚拟设备在无 Surface 时无法完成常规设备注册。由原型保留一个最小 BufferQueue 端点，屏蔽该设备的 regular output | Perfetto 的 `AgentDisplay#skipRegularOutput`、SF layer 与 input dump、实际 gralloc/import 证据 |
| ViewRoot 绘制粒度 | 公开 HWUI toggle 作用于进程。ViewRoot 能在 layout 之后、正常像素绘制之前读取每屏状态 | 混合进程多屏测试，窗口同步和动画 trace |
| BLAST commit + SF capture | HWUI produced buffer 与其事务 commit 回执共同约束 capture 的开始时间 | F06、F09，主动注入 timeout 和结构变化 |
| 单一观察生产器 | Pull/Push 使用相同的配置、锁和时序证据。分别记录触发与捕获 revision | F07、F08、F10 |
| 受控 ADB | V1 可用 shell 服务、消费端 PFD 和显式会话 handle 进行实验 | 伪造令牌、错屏、跨用户和 secure 拒绝测试 |

T0 可在 T1 启动验证后评估。它需要独立核验无输出 Surface 时的 SF 设备注册、输入和截图契约。GPU 独立 producer 和自定义视图的覆盖取决于后续证据。
