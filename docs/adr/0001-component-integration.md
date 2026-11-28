# ADR 0001：组合现成组件，保留构建与运行时边界

- 日期：2026-11-28
- 状态：方案建议；实现尚未开始。
- 背景：用户已选择 Cython、OpenTelemetry、wheel 和多平台自动构建路线，要求装饰器接入、按进程计数、持续记录，并明确暂不考虑分布式训练。

## 1. 一个工具品牌，依赖按用途安装

采用一个暂定发行包 `seal-toolkit`、导入名 `seal`。基础安装只提供运行时和遥测依赖；`[build]` 安装构建依赖，`[ci]` 安装 cibuildwheel，`[server]` 安装参考接收查询服务。组合 extra 由包元数据明确包含所需依赖。

业务 wheel 依赖基础运行时。使用算法的人不安装 Cython、编译器、cibuildwheel 或服务端依赖。客户端不会自动部署接收服务器。

与一次 fork 三个上游项目相比，通过公开接口组合更容易升级。没有证据表明需要修改上游源码，v0.1 不 fork 上游。

## 2. 一个构建后端，兼容本地和 CI

SEAL 提供薄的 PEP 517 后端，委托 Cython + setuptools 在临时构建目录工作。`seal build`、标准 wheel 构建和 cibuildwheel 必须走同一个后端，不能出现本地有保护而 CI 遗漏保护的两条路径。

首版接入范围限制为声明式 setuptools、`src` 布局、普通包与静态项目名称/版本。其他后端、自定义构建钩子、namespace package、editable install 不能被静默改写；返回明确的暂不支持信息。

完整项目是发行单位，文件/目录清单是编译单位，函数装饰器是埋点单位。三者不互相推断。构建失败不回退源码；保护清单的源码不会进入业务发布 wheel。

## 3. 工程绑定模块优于隐式全局配置

采用由 `seal init` 生成的 `myquant._seal`，业务代码只写 `from myquant._seal import track`。

绑定模块通过包内配置资源获得发布者命名空间、工程标识、接收地址和策略，创建惰性的工程客户端。配置与绑定在构建暂存区统一生成。开发源码配置默认不发送，release wheel 依据维护者显式配置启用。

这比让裸 `seal.track()` 搜索当前工作目录更可靠：用户安装 wheel 后不一定存在 `pyproject.toml`，一个进程也可能同时安装多个业务库。日常不暴露 `Client`、SDK、exporter 或手工调用 ID。

## 4. 先持久化业务记录，再使用 OTel 发送

本地 SQLite 保存版本化的记录和发送状态。发送工作线程使用 OpenTelemetry 公开的 SDK 数据对象与 `OTLPSpanExporter` 转成标准 OTLP/HTTP traces；使用记录与结果不通过抽样来降量。

不采用“先放默认 BatchSpanProcessor，等到 exporter 回调才持久化”的方案：回调前仍有一个会随进程退出丢失的内存窗口。首次使用/结果直接走持久化入口，高频统计采用明示的检查点窗口。

传输适配器不得读取 OTel 私有序列化函数，不把 Python 对象 pickle 到磁盘，不替换宿主应用的全局 TracerProvider。OTel 版本升级通过适配器契约测试验证。

## 5. 默认直达最小接收服务，事务成功才确认

OTel 负责模型和传输，不提供 SEAL 的部署活跃数、按进程去重、累计快照更新和业务效果对比。因此需有可运行的参考接收查询服务。

v0.1 基于现成 HTTP 框架（建议 FastAPI）和 SQLite 实现单节点参考服务，复用 `opentelemetry-proto` 解析 OTLP 请求。认证后的合法批次全部事务提交后才返回成功；数据库失败不得返回成功。生产规模提升再替换存储实现，不先搭大规模分析平台。

默认不要求在算法使用者机器上装 Collector。若服务器前增加 Collector，其成功响应仅确认进入该接收环节，不能被文档描述成最终数据库入库；必须单独配置和验证持久队列及端到端故障恢复。

## 6. 使用次数与业务效果独立建模

主指标是实际使用该能力的进程数，同时展示活跃部署标识和回访情况。原始函数调用次数作为辅助指标。不同算法的使用进程数不能直接相加得到软件栈进程数。

每次结果记录有独立标识，不用进程 ID 关联同进程内的多个模型评测。首版只直接收集一个评测返回值中成对的优化前后指标；跨进程、异步结果关联不在范围内。

## 7. 构建失败必须中止，遥测失败不能改变算法语义

发布保护失效直接返回非零退出码。运行时遥测故障保留算法原有返回值/异常，用限频诊断、状态查询和丢失计数暴露；不能“吞掉一切后假装成功”。协议、配置和数据格式错误在初始化检查、构建和诊断命令中明确报告。

## 依据

- [Cython 模块编译与 wheel](https://cython.readthedocs.io/en/stable/src/userguide/source_files_and_compilation.html)
- [setuptools 扩展模块](https://setuptools.pypa.io/en/latest/userguide/ext_modules.html)
- [pyproject.toml 规范](https://packaging.python.org/en/latest/specifications/pyproject-toml/)
- [OTel SDK 公开数据对象](https://opentelemetry-python.readthedocs.io/en/latest/sdk/trace.html)
- [OTel exporter 接口](https://opentelemetry-python.readthedocs.io/en/latest/sdk/trace.export.html)
- [OTel 默认批处理实现：内存队列](https://github.com/open-telemetry/opentelemetry-python/blob/main/opentelemetry-sdk/src/opentelemetry/sdk/_shared_internal/__init__.py)
- [OTLP 协议与确认语义](https://opentelemetry.io/docs/specs/otlp/)
- [Collector 持久化与故障边界](https://opentelemetry.io/docs/collector/resiliency/)
- [cibuildwheel 配置](https://cibuildwheel.pypa.io/en/stable/configuration/)
