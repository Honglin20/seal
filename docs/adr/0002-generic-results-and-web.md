# ADR 0002：通用指标与本地分析 Web
2026-11-28，已评审，依照 DELIVERY_V1 实施。

Metric 与 comparison_keys 声明比较语义，不硬编码算法类型。同定义、完整且类型相同的条件才能比较，同记录 baseline 显式配对。
React/TypeScript/Vite 静态资源随 server wheel 交付，使用者无需 Node；FastAPI/SQLite/OTel 复用现成库，runtime 不依赖 Web/server。
ACK 使用官方 exporter 与公开 requests response hook 验证参考服务的事务合同，不把任意 Collector ACK 解释成最终入库。

前端采用 Anthropic frontend-design 和 Vercel web-design-guidelines，禁用 Sites。
色板：画布 #F5F7FA、表面 #FFFFFF、正文 #17263C、次要 #526478、强调 #2553C7、改善 #146C52。
字体 Segoe UI / Microsoft YaHei；tabular-nums；字号 24/18/14/12。
布局左对齐：窄导航、过滤、横排摘要、主趋势与能力表、结果比较及详情；窄屏堆叠。
```text
导航 | 项目 / 日期 / 能力 / 版本 / 刷新
     | 使用进程   调用次数   活跃部署   完成成功率
     | 调用趋势 ─────────────────
     | 能力明细       | 评测结果 / 条件 / 详情
```
视觉重点是能力时间趋势与可追溯结果；结构线用于分组，不堆等大卡片、装饰 hero 或假提升率。
提供真实空态/错误/鉴权、报告新鲜度、UTC 日期口径、键盘焦点和可访问图表替代表格。截图对照真实 API/CSV。
