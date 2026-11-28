# 前端设计与验证

## 编码前设计

依据 ADR 0002 与 frontend-design / web-design-guidelines。面向软件栈维护者，首屏回答谁在使用、何时调用、结果是否可比较。

色板：画布 #F5F7FA、内容 #FFFFFF、正文 #17263C、次要文字 #526478、交互 #2553C7、改善 #146C52。异常使用 #AE3342 且同时显示文字。Segoe UI / Microsoft YaHei；正文 14px，辅助 12px，标题 24px，数据 tabular-nums。

```text
SEAL / 分析         | 使用概览                     最后更新 / 刷新
使用概览            | 软件栈 项目 能力 版本 起止日期             应用
评测结果            | 进程数 / 调用次数 / 部署标识 / 完成成功率
                    | 每日调用图                         窗口与口径
                    | 能力表                  最近评测结果
                    | 最后报告队列 / 报告时间范围
```

自审：不使用营销大标题、装饰渐变或等大卡片拼贴；摘要为一条有分隔的统计带。主要视觉落在日调用柱图与带调用占比的能力列表，记录可点击追溯指标、条件、原始 ID。未知指标由元数据解释，不生成预设算法排名。窄屏收起侧栏为顶部导航，表格横向滚动，详情使用原生 dialog 并保留键盘返回。

比较：仅呈现同记录的显式 baseline 变化；跨记录浏览必须选相同指标定义及完整、类型相同的条件。页内样本标明分页范围，不将局部样本冒充总体。无方向/零 baseline/无效样本不推断好坏。

## 验证记录

- 2026-11-28：npm run build（TypeScript + Vite + 静态资源打包）通过；npm test 的 10 项规则测试通过，含数值溢出、安全整数与原型属性回归。
- 真实本机服务 http://127.0.0.1:4318：Chrome 验证空态统计与实际 HTTP 响应一致、键盘 skip link、未知项目筛选与 URL、实际 CSV 下载、390px 窄屏无横向溢出、无浏览器未捕获异常。根图标已实际加载。
- 独立临时 CLI 服务：实际 401→令牌查询→带 Authorization 的 CSV；令牌未进入 URL/localStorage/sessionStorage，reload 后需重新认证；关闭服务后显示可操作网络错误。测试子进程已关闭，令牌不保存在证据中。
- 证据：artifacts/frontend/evidence.json、auth-evidence.json 及桌面/窄屏/鉴权/错误截图；脚本 frontend/scripts/verify-browser.mjs、verify-auth.mjs。
- 真实 CAGE 数据浏览器验证通过：2 个进程、164 次调用、1 个部署标识与 HTTP 一致；4 条有效结果可打开详情，Esc 关闭并恢复焦点。选择动态指标定义和类型敏感条件会进入 URL；CSV 包含实际记录 ID。桌面与 390px 截图已检查，无页面溢出和浏览器异常。
- 此次选中的 cage_loss 真实基线 1.9792280197143555，结果 1.984315276145935，界面显示 0.3% 上升且标记“变差”；量化残差则在详情显示改善。没有预设算法收益或硬编码这些数值。
- 最新脚本执行结果保存在 artifacts/frontend/evidence.json；从 frontend 目录执行 node scripts/verify-browser.mjs 可重复查询实际服务。鉴权脚本只管理自己启动的临时服务。
- 最终wheel de71b7d3…0404bd7 的已安装服务于11:04UTC再次通过两套真实Chrome脚本，退出0。未筛选页面含各轮真实历史：20524调用、10进程、4部署、20个结果；这些不是单轮CAGE统计。最后CAGE版本筛选为164调用/2进程/4结果，新NAS0.2.1版本为10016调用/2进程/4结果。
- 鉴权脚本显式使用`.venv-release`已安装wheel、源码外cwd且无PYTHONPATH；查询token仍只在内存，测试服务结束后关闭。桌面/结果/390px完整截图已重新查看。

## 技能检查

采用 [frontend-design](https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md) 的编码前设计与截图自审，并按 [web-design-guidelines](https://github.com/vercel-labs/agent-skills/blob/main/skills/web-design-guidelines/references/command.md) 检查语义控件、标签、焦点、原生 dialog、减少动画、长文本、Intl 格式与错误/空态。不使用 Sites。
