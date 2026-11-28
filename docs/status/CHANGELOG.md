# CHANGELOG

## 2026-11-28：SEAL v0.1 本地交付完成

- Commit `042f866a7152186cc58a48b03fa5edae8e145a23`：统一Cython保护构建、装饰器/Metric、持久OTLP遥测、SQLite接收查询、React分析Web、维护CLI与独立使用Skill。
- 选择性编译完整wheel，源码/元数据泄漏检查，真实cibuildwheel；补齐进程去重、固定flush水位、离线/kill恢复、fork安全、配额/限时/限流/凭据隔离及大积压分块。
- 最终工具wheel SHA256 `de71b7d3258b41c2f800169bf52840a7b25ead6f212d20f1212873c8c0404bd7`；干净安装服务保留于 http://127.0.0.1:4318。
- 最终CAGE实际native参数同源一致，2进程/164调用/4结果；独立Skill接入NAS新库，2进程/10016调用/4结果，HTTP/Web/CSV一致。
- Windows完整140通过/5平台条件跳过，WSL真fork4通过，前端10通过，真实浏览器/依赖隔离/独立审查闭环。详情见[验收索引](../validation/ACCEPTANCE.md)。
- 本地wheel、Skill zip和SHA256在dist；原始证据在忽略目录.work/artifacts；未发布PyPI、未部署生产，未修改torch_xpu上游。

## 2026-11-28：冻结交付合同

- Commit `5cf3894`：落盘独立评审后的通用指标、生命周期、事务确认、查询/Web/Skill 合同与唯一实施计划；新 agent 实际文件核对通过。
- 执行环境恢复，进入 P0；原始历史记录中的“尚无 Git”仅描述当时状态。

## 2026-11-28：统一工具库需求与实施方案

- 整理 Cython、OpenTelemetry、SQLite、cibuildwheel 的组合边界，明确完整项目打包与选择性编译。
- 收敛为工程绑定装饰器，补齐进程计数、跨库去重、跨天统计、结果提取和持续记录契约。
- 明确最小接收查询服务、事务确认、重试去重、产物源码检查及 P0–P5 验收路径。
- 本轮只编写与校验文档，未实现、构建、部署或发布软件。
- 校验通过：6 份 Markdown 的代码围栏、7 个本地链接、4 个 Python 示例语法、1 个 TOML 示例，以及 R01–R12 / A01–A15 编号完整性。
- Commit：无；当前目录尚未初始化 Git 仓库，本次文件未提交。
