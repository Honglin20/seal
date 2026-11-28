# SEAL v0.1 现行实施计划

2026-11-28。唯一现行计划。依据 SEAL_V1、DELIVERY_V1、ADR 0001/0002；冲突以 DELIVERY 冻结合同为准。用户已授权实施与 agent 分工。

## 流程与责任

已完成接口/规格对抗评审（22 项标准，0 未闭环）→ 落盘核对 → P0 组合探针 → 并行实施 → 集成验收 → 独立审查修复 → Skill 前向测试 → 提交与状态更新。

| 所有者 | 文件职责 |
|---|---|
| root | pyproject、records.py、api/runtime/identity/config、cli、集成与状态 |
| build worker | build_backend.py、building/、tests/test_build*、CI 模板 |
| server worker | server/（不含 static）、tests/test_server* |
| frontend worker | frontend/、server/static/、前端测试 |
| 后续复用 agent | CAGE 准备/E2E、Skill 文档与前向测试、独立审查 |

共享工作树，不撤销他人修改；合同变更先协调。CURRENT≤50 行，重大步骤立即更新；CHANGELOG 引用真实 commit。

## P0：组合验证

从 snnblog 创建 Python 3.11 venv 复用 CPU torch；安装依赖。真实 HTTP 验证公开 exporter+response hook 的 ACK/错误分类。真实 Cython 验证编译函数签名/默认参数/返回对象/异常及工具链。合同落盘核对后可并行实现独立模块，P0 完成前不宣称集成成立。

## P1–P3：实现

- root：共享 schema、惰性 Client/track、UTC/进程统计、SQLite/checkpoint/outbox/租约/配额/TTL、后台退避/关闭、公开 exporter、薄 CLI。
- build：src-layout 接入、暂存编译、配置/manifest/审计、拒绝 sdist/editable、不回退源码、init/doctor/cibuildwheel。
- server：OTLP 验证、原子事务、幂等/乱序、通用 JSON/CSV、鉴权/上限、静态资源。
- frontend：React/TS/Vite、真实 API、URL 筛选、趋势/能力表/指标比较/详情、CSV、空态/错误/鉴权/窄屏；按 ADR 0002 技能执行。

records 为底层；runtime 不依赖 server/build。测试覆盖正常、边界、故障语义，不只镜像实现。

## P4：wheel 与真实 CAGE

SEAL wheel 在新环境、源码 cwd 外安装使用。通用 CLI 构建小库；脚本从 torch_xpu 复制原始 CAGE 到忽略 .work/，保留 HEAD/hash，不改上游不发行其源码。编译后 native correct applied>0/参数改变，与同源 Python 数值一致。

baseline/CAGE 同 seed/初始权重/输入/优化器，声明 oracle；真实损失/量化损失/残差不预设改善。多进程多调用与离线退出恢复经 HTTP→DB→JSON→Web/CSV。未知项目/能力/指标重复同链路证明泛化。

## P5：完整验收与 Skill

A01–A15/D-A01–D-A07 逐项映射证据；包括 checkpoint kill、提交丢响应、重复/乱序/冲突、磁盘/锁/配额/TTL/鉴权/超时、禁发。时间可注入，进程/HTTP/wheel 真实执行。
浏览器计数/筛选/详情/CSV 对照 API，窄屏/键盘/空态/错误截图。独立代码审查闭合后复验。
skills/seal-usage/SKILL.md 与引用文档提供 API/构建/查询；skill-creator 验证和独立 agent 新工程前向测试。
docs/validation/ 保留环境、命令、退出码、产物 hash、结果和限制；仅声称实测平台，其余 CI 标未验证。README 改为真实命令，完成提交与状态更新。
未授权公开发布/PyPI 上传/生产部署；本次交付本地源码、wheel 与本机服务。
