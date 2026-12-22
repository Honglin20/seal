---
name: seal-usage
description: 使用 SEAL 为现有 Python 算法库接入装饰器遥测、选择性编译 wheel，并启动或查询接收分析服务。适用于量化、NAS、剪枝等库的接入、构建和调用效果验证。
---

# SEAL 使用

先读取 [接口与使用规范](references/api.md)。涉及构建、发行或接入已有工程时再读 [构建流程](references/building.md)。若需要**零改业务源码、Nuitka 整包单 `.so` 编译、多库 `import`/算法监控与 `pip install -e .` 发布**，请直接使用配套的 [seal-release](../seal-release/SKILL.md)。

从用户工程现状开始：检查 pyproject.toml、包布局、公开入口、需要保护的模块和评测返回字段。SEAL v0.1 只接入声明式 setuptools 的普通 src-layout 包；不要静默重写不支持的 backend、setup.py、namespace 或动态元数据。

区分三个粒度：整个项目生成 wheel；显式文件清单决定编译范围；函数/方法装饰器决定埋点。给优化器高频入口只做使用计数，给评测入口声明结果白名单与比较条件。不能为接入而改写原算法或假设优化一定有效。

按用户实际任务选择操作，普通运行不需要重新构建或重置本地队列。维护者使用包内生成的 _seal.track，显式应用可使用 Client；不让业务调用者手工配置 SDK/exporter。发布时记录采集字段、接收地址和 SEAL_TELEMETRY=off 关闭方法。

验证必须走用户可触及的接口：
- 安装业务 wheel 后，离开源码目录调用，核对原返回值/异常、受保护模块的 .pyd/.so 来源。
- 通过实际 HTTP 查询和 Web 检查调用数与使用进程数；相同进程重复调用不能算多个进程。
- 记录真实评测值、单位、方向、比较条件；未知指标无需改 SEAL 服务或 UI。
- flush 返回 false 不能描述为已送达；保留状态和诊断，按接口检查。不要删除队列来制造成功。

如果仅配置了跨平台 CI，标记“已配置、未执行”。本库与示例代码的可用性以安装版本及实际执行为准，不暗示已上传 PyPI 或部署生产。
