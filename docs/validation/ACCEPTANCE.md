# SEAL v0.1 验收索引

2026-11-28。本地交付完成；不包含 PyPI 发布或生产部署。最终工具wheel、已安装接收服务、CAGE与独立新库使用同一份交付版本。
实现提交：`042f866a7152186cc58a48b03fa5edae8e145a23`；后续状态归档不改变交付wheel内容。

## 最终结果

- 工具：`dist/seal_toolkit-0.1.0-py3-none-any.whl`，SHA256 `de71b7d3258b41c2f800169bf52840a7b25ead6f212d20f1212873c8c0404bd7`。29个包文件与当前源码逐字节一致，仅含当前4个静态Web文件；8个构建子系统文件与已通过真实cibuildwheel的快照逐字节一致。
- Windows CPython3.11.16：完整pytest **140 passed, 5 skipped in121.76s**，退出0；5项跳过为普通symlink权限1项及Windows没有os.fork的4项。真实Windows junction越界测试通过。
- WSL Ubuntu26.04/CPython3.12.13：四项真实fork测试另行 **4 passed in14.11s**；不宣称Linux native wheel已验证。
- 前端：Vitest **10 passed**，TypeScript/Vite构建成功；最终真实Chrome主流程与独立鉴权/错误流程均退出0，桌面与390px截图已人工视觉检查。
- 独立Skill：validator通过；新NAS库从干净环境构建安装，运行时无Cython/FastAPI/build且PATH无Node/编译器；最终10016调用、2进程、1部署、4结果，经HTTP/Web/CSV核对。
- CAGE：最终native与同源Python参数逐位一致；2进程/164调用/4独立结果，HTTP与CSV一致。具体指标与实验限制见CAGE报告。
- 独立审查所有必须修复项闭环；Ruff、pip check、Skill验证通过。测试与原始证据分别在`.work/final-pytest.xml`、`.work/final-wheel.json`、`.work/cage/final-verified/`、`.work/skill-forward/`、`artifacts/frontend/`。

## 基础合同

| 标准 | 实际验证入口 |
|---|---|
| A01 单进程10000调用 | test_runtime.py：真实4线程10000调用、HTTP查得1进程10000成功 |
| A02 双进程及多能力 | test_runtime.py 双独立解释器；CAGE双进程、多个能力，栈去重 |
| A03 多线程/多个库 | test_runtime.py 多Client同stack；test_lifecycle.py 单Client关闭及flush水位隔离 |
| A04 返回/异常/故障 | test_runtime.py identity、原异常；probe_cython.py 原生函数；test_lifecycle.py logging/存储恢复 |
| A05 离线退出补传 | test_recovery.py 独立进程、先关闭网络再开启真实HTTP转发、新CLI补传500调用 |
| A06 检查点前后kill | test_recovery.py barrier+kill：已提交500调用恢复；未提交高频尾部只恢复1个入口 |
| A07 重复/乱序/丢响应 | test_server.py 原子冲突及序列；test_transport.py 提交后断响应、重发仍7调用1进程 |
| A08 UTC/空闲/延迟 | test_runtime.py 跨午夜回写开始日；test_outbox.py 活session跨TTL、两天前积压；health不制造使用 |
| A09 无效结果/比较 | test_runtime/lifecycle/transport.py 无效结果保留；test_server.py 独立结果及定义目录；前端model.test.ts类型敏感条件和溢出 |
| A10 真实native安装 | test_building.py 安装并加载.pyd；CAGE同源逐参数对照；新库Skill独立安装 |
| A11 构建失败/源码误入 | test_building.py 编译失败、空匹配、越界、METADATA/license/data源码副本，失败不回退 |
| A12 三个构建入口 | BUILD_VALIDATION.md：标准build --wheel、seal build、实际cibuildwheel |
| A13 故障/配额/超时 | test_outbox.py 实际SQLite FULL/WAL/锁/TTL/租约/401；test_lifecycle.py 有界flush/close；maintenance专项 |
| A14 禁发/导入/开发 | test_disabled.py 真实请求日志确认off阻止旧队列和CLI、源码绑定零请求；test_lifecycle.py import-only子进程退出零请求 |
| A15 逐目标执行 | Windows CPython3.11 native wheel；其余平台wheel未验证，CI矩阵不是执行证据 |

所有测试入口位于仓库 tests/；基础测试同时包含规则单测和真实TCP/子进程操作，不能单靠“测试通过”替代下列安装及浏览器验收。

## 交付合同

| 标准 | 证据 |
|---|---|
| D-A01 工具wheel新环境 | 最终工具wheel、干净.venv-release服务、Skill独立基础runtime依赖检查 |
| D-A02 原始CAGE | [来源、同源对照、真实指标](cage-e2e.md) |
| D-A03 完整数据链路 | CAGE双进程实际HTTP/DB；recovery与transport真实补传/kill/丢响应 |
| D-A04 专业Web | [浏览器截图、筛选、CSV、窄屏、鉴权](frontend-design.md) |
| D-A05 未知能力/指标 | [全新NAS库独立接入](skill-forward.md)，通用组件不修改 |
| D-A06 Skill独立使用 | 同上；仅凭Skill/API在新目录编写、构建、安装与查询 |
| D-A07 审查与闭环 | [所有审查项闭环](review.md)，含N1/N2/N3与R4大积压；[运行时补充](runtime.md)、[CLI限时](maintenance.md)、[服务准入](server-limits.md) |

## 边界

编译提高阅读与修改成本，不保证不可逆向或强制回传。部署ID不是人数或机器数。异常终止可能损失最后检查点后的计数，队列淘汰/隔离会明确影响flush结果。CAGE数值实验使用CPU小模型与明确INT8 oracle，不能推广为所有模型的性能结论。
