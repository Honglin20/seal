# CLI 补发限时与租约恢复验收

日期：2026-11-28。环境：Windows，本仓库 `.venv-cage` Python 3.11。以下使用真实本机 HTTP、SQLite 文件和 `python -m seal telemetry flush` 子进程；没有替换发送器、数据库或时间函数。

## 修复合同

- `flush_pending(..., timeout)` 的调用线程只等待固定截止时间内的结果。发现队列、读取水位、发送、状态确认及清理均由 daemon 线程处理；单次补发最多同时发送 4 个 namespace。
- 发现队列、Outbox 初始化、状态查询和事务均传递单调时钟 deadline。发现错误向调用者传播，CLI 返回非零并输出原因。
- 只确认调用开始时捕获的记录；ACK 后从待确认集合移除。丢弃、隔离及失去本地收据不能算成功。
- HTTP 请求的读超时属于无数据超时，不能约束持续滴流的响应。CLI 截止后返回 `confirmed: false` 并可退出；未确认的记录和租约留在 SQLite，进程消失后依靠 15 秒租约自然恢复。
- 在仍存活的发送线程中，已收到的有效 ACK 在原预算不足时可额外获得 50ms 落盘预算，cycle 结束也以最多 50ms 释放自身租约，避免短发送周期将正常记录困住 15 秒。调用线程不等待这些清理。
- runtime 自有 SQLite 连接从打开到关闭均持有进程内 fork gate；fork 前等待短数据库作用域结束，父进程释放 gate，子进程重建 gate。gate 不覆盖 HTTP 和业务锁，普通 deadline 调用获取 gate 也受截止时间约束。`Outbox.connection` 和 `maintenance.discover` 的只读连接均覆盖。

## 执行与观察

```powershell
./.venv-cage/Scripts/python.exe -m pytest tests/test_outbox.py tests/test_maintenance.py -q -s
```

最终完整组合执行：28 passed in 30.39s（Outbox 17 项与 maintenance 11 项）。上一轮为 27 passed in 30.33s，下表记录上一轮实测值；新增 gate 测试已纳入最终组合。

| 真实场景 | 可观察结果 |
| --- | --- |
| 12 个 project namespace，分布于 3 个 stack | CLI 1.281 秒成功退出；全部本地记录 ACK；真实 Store 12 行 |
| 每 30ms 发送 3 字节的 HTTP 200 有效 protobuf 响应，完整响应需约 6 秒 | `--timeout 0.4` 的 CLI 在 0.906 秒退出并报告未确认；同机空 CLI 启动为 0.516 秒 |
| 上一场景服务端已持久化、CLI 未收到完整 ACK | 本地记录仍 pending 且租约尚未过期；真实等待 15 秒租约到期，第二次 CLI 0.719 秒完成 ACK；两次投递在 Store 中仍只有 1 行 |
| 一个滴流 endpoint 与另一个正常 endpoint | API timeout 0.3 秒，实际 0.313 秒返回 False；正常 endpoint 的记录已持久 ACK |
| 实际 SQLite `BEGIN IMMEDIATE` 写锁，6 个 namespace | `--timeout 0.03` 的 CLI 0.640 秒非零退出，没有丢记录；解锁后全部 6 行恢复投递 |
| 正常 Sender 周期预算 50ms，响应持续送字节并在约 100ms 后完成 | 收到的有效 ACK 仍落盘，租约清空，不等待 15 秒 |
| 另一个本地线程持有 runtime SQLite gate | Outbox 20ms 与 flush 30ms deadline 均终止等待，释放 gate 后线程正常结束 |
| namespace 数据损坏 | API 抛出错误，CLI 非零并报告原因，不静默当作空队列成功 |
| 同 stack 的两个 project 已有持久保留策略 | discovery 复用同一 Outbox，不覆盖原配额或 TTL |

进程计时包含解释器启动与导入；`--timeout` 从补发函数进入时计，不宣称整个 Python 启动过程也受该参数限制。Windows 调度可能带来少量等待唤醒误差。

`ruff format`、`ruff check` 对修改的 runtime 与测试文件通过。Unix 真实 fork 复核由负责 Client 生命周期的独立工作流执行，结果记录在对应 fork 验收证据中；本文件不以 Windows 测试代替 fork 验收。
