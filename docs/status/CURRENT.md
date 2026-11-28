# 当前任务
- 目标：SEAL 编译、持续遥测、通用分析 Web、Skill 与真实 CAGE 端到端验收。
- 状态：落盘合同核对通过，进入 P0；root 实现 runtime，三个 worker 分别负责 build/server/frontend。
- 已完成：22 项标准独立规格审查（0 未闭环）；CAGE 来源与 CPU torch 调研；Git 初始化。
- 前端：React/TypeScript/Vite；frontend-design 与 web-design-guidelines；禁止 Sites。
- 验收源：D:/Projects/torch_xpu，只读上游，复制仅 .work/。
- 下一步：P0 exporter/Cython 探针；按已核对合同分工实现，随后真实 CAGE/HTTP/Web/Skill 验收。

## 必读文件
- docs/spec/SEAL_V1.md
- docs/spec/DELIVERY_V1.md
- docs/adr/0002-generic-results-and-web.md
- docs/plans/SEAL_V1_IMPLEMENTATION.md
- docs/status/CHANGELOG.md
