# 0002 结构事件与截图帧下界

| 决策 | 接入点 | 复核边界 |
|---|---|---|
| 以结构提交订阅代替周期采样 | ViewRoot 在 layout 后及支持的 View 属性变更后比较有界树摘要。WMS 在 InputMonitor 更新窗口提交前复制窗口。DMS 发布逻辑配置 | View 的两个稳定状态如果同处一次主线程提交，可能只看到最后一个。InputDispatcher 已应用的 region、RT 动画、自定义节点和部分裁剪未覆盖 |
| 检测与生产解耦 | 回调直接推进有界、按屏的 revision 日志。单屏生产器串行处理请求。独立有界 worker 处理订阅输出 | 每个已确认 revision 保留到可显式查到历史溢出。没有图的旧事件返回 SUPERSEDED |
| 使用 resume cursor | Subscribe 必须带上一次观察或消费的 revision。READY 回显 cursor，之后按顺序交付 | transport 断开后可按最后已处理事件恢复，客户端仍需幂等 |
| SF 检查实际截图快照 | BLAST 回复包含 layer ID 和 frame number。SF 在拿到截图 layer 快照后逐项检查可见 layer 及帧下界 | C++/JNI/AIDL 联编和独立像素 oracle 仍需在补丁镜像核验。只满足窗口提交的图标为 UNVERIFIED |
| ADB 命令有界 worker | 入口验证 debuggable 与 shell UID，复制 fd，控制与订阅分池。handle 令牌由 stdin 传递 | 同 shell UID 仍属于同一信任域。正在执行的 JNI Binder 和 PNG 编码不能由 Java deadline 强制终止 |
