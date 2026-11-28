# SEAL 协作规则
遵循用户 12-Rule 与 SDD：接口确认→ADR→计划→实施→状态更新。
新任务先读本文件、docs/status/CURRENT.md 及必读文件。CURRENT 不超过 50 行。
用户已授权按计划 agent 分工开发、真实 CAGE 本机 HTTP/Web 验收、独立审查和 Skill 前向测试。
所有 agent 共享工作树，按现行计划分配文件，不撤销他人修改；公共合同变更先协调。
不修改 D:/Projects/torch_xpu；复制源码仅用于忽略目录内的本地验收。
前端使用 frontend-design 与 web-design-guidelines；禁止 Sites。
不得用 mock/CI 配置/设计文档代替真实 wheel、HTTP、浏览器执行。
重要阶段立即更新 CURRENT；完成项进 CHANGELOG 引用真实 commit；完成任务清空 CURRENT。
Git 由旧沙箱账号创建，命令可使用 git -c safe.directory=D:/Projects/seal。
禁止 AutoDL release/销毁；本任务无需远程实例。
