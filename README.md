# SEAL

SEAL 将 Python 核心模块编译、装饰器埋点、持续遥测和结果分析放在同一个工具库中。维护者声明保护范围和采集字段，使用者安装 wheel 后照常调用算法。

发行名 `seal-toolkit`，导入名 `seal`，命令 `seal`。当前为本地 v0.1 交付，尚未公开发布 PyPI；逐项执行证据与平台范围见 [验收记录](docs/validation/ACCEPTANCE.md)。

## 一次接入，保持原来的调用方式

```python
from my_library._seal import track  # seal init 生成

@track("optimizer.step")
def step(model, batch):
    return existing_optimizer_step(model, batch)
```

同一进程调用 10,000 次：使用进程数为 1，函数调用数为 10,000。进程、部署标识与调用次数分别统计，多个算法的进程数不会简单相加。

评测入口可声明指标含义和比较条件：

```python
from seal import Metric
from my_library._seal import track

@track(
    "optimizer.evaluate",
    results={
        "baseline_loss": Metric(unit="loss", direction="min"),
        "candidate_loss": Metric(unit="loss", direction="min", baseline="baseline_loss"),
    },
    tags=("workload", "seed"),
    comparison_keys=("workload", "seed"),
)
def evaluate(*, workload, seed=0):
    return run_existing_evaluation(workload, seed)
```

只读取白名单字段，不上传完整参数、模型、tensor 或数据集。每次评测独立保存，单位、方向和条件来自声明；缺失值不填零，不兼容样本不做综合排名。NAS、剪枝或新类型算法使用相同接口。

## 本地运行

包元数据允许 Python 3.11–3.13；业务 wheel 的构建和安装实际已验证 Windows CPython 3.11，其余目标仍待执行。以下命令在本仓库执行；开发安装与业务库的保护构建是两回事。

```text
python -m pip install -e ".[build,server,test]"
seal serve --database seal-server.sqlite3 --port 4318
```

使用已构建的本地工具 wheel 时：

```text
python -m pip install "./dist/seal_toolkit-0.1.0-py3-none-any.whl[build,server]"
```

打开 http://127.0.0.1:4318 查看使用趋势、能力表、评测对比与记录详情，支持筛选和 CSV。网页静态资源随 wheel 打包，运行服务器不需要 Node。

显式应用也可直接创建 `Client`，无需生成工程绑定。完整参数、关闭/恢复行为见 [API 文档](skills/seal-usage/references/api.md)。

## 编译和交付业务库

首版支持声明式 setuptools、普通 src-layout 包、静态名称/版本。

```text
seal init ./my-library --package my_library --stack research-stack
```

编辑生成的 `pyproject.toml` 配置：

```toml
[tool.seal.build]
compile = ["src/my_library/core.py", "src/my_library/_seal.py"]

[tool.seal.telemetry]
enabled = true
endpoint = "http://127.0.0.1:4318/v1/traces"
```

接着检查、编译和安装输出的实际 wheel：

```text
seal doctor ./my-library
seal build ./my-library --no-isolation --outdir ./wheelhouse
seal inspect ./wheelhouse/<实际输出文件>.whl
python -m pip install ./wheelhouse/<实际输出文件>.whl
```

完整项目是发行单位，模块清单是编译单位，装饰器是埋点单位。建议编译算法核心和私有辅助模块，保留公开接口、配置及类型声明。

`--no-isolation` 使用当前已装好 SEAL[build] 的环境；隔离构建可用 `PIP_FIND_LINKS` 提供本地 SEAL wheel。标准 frontend 命令为 `python -m build --wheel`。受保护业务项目拒绝源码 sdist 和 editable；默认 `python -m build` 因请求 sdist 而预期失败。

Windows 需要 MSVC 或显式 MinGW-w64 UCRT 工具链；Linux 需要对应编译器。`seal ci init PATH --provider github` 生成 cibuildwheel 工作流，所有入口使用同一个保护后端。构建失败不回退源码，`inspect` 检查受保护源码和产物 manifest。

具体工程准备、编译器选择和平台约束见 [构建文档](skills/seal-usage/references/building.md)。

## 持续记录

首次能力使用和结果立即尝试 SQLite 事务；高频计数每 5 秒或 1,000 次变化检查点。后台通过官方 OpenTelemetry OTLP/HTTP exporter 批量发送，参考服务提交事务后确认，重复和乱序不会放大计数。

本地载荷默认 50 MiB、保留 7 天。进程退出后的记录在下次启用或显式 flush 时补传；最后未检查点计数可能在异常终止时丢失。遥测故障保留业务返回值/异常，并提供诊断。

```text
seal telemetry status --state-dir .seal-state
seal telemetry flush --state-dir .seal-state --timeout 10
```

`SEAL_STATE_DIR` 选择状态根。`SEAL_TELEMETRY=off` 停止采集及历史发送。源码开发绑定默认禁发，release wheel 依照显式配置启用。`flush()` 返回 false 不能当作已送达；`close()` 只表示此 Client 的后台资源是否停止。

默认服务只监听本机。外部监听需要不同的 `SEAL_INGEST_TOKEN` 和 `SEAL_QUERY_TOKEN`；查询凭据不会放进业务 wheel。统计日期按 UTC 整日窗口，部署标识不是准确人数或机器数。
接收端每实例每秒10个请求、突发64个、最多8个并发接收，超限返回429并由客户端退避。直接配置最终接收地址：客户端不会跟随 HTTP 重定向。

## 组件与边界

| 组件 | 负责的能力 |
|---|---|
| Cython / setuptools / build | 原生模块与标准 wheel |
| OpenTelemetry SDK / exporter | 标准 OTLP 编码与发送 |
| SQLite | 本地队列、服务端事务与查询 |
| FastAPI / React / TypeScript / Vite | 参考服务与分析 Web |
| cibuildwheel | 对应环境中的批量构建和安装测试 |

编译提高阅读和修改成本，不保证无法逆向、复制或强制回传。当前不归并分布式训练 rank，不自动执行评测，也不远程控制算法。单节点参考服务不宣称无界分析规模。加入 Collector 会改变确认边界，需要另行验证持久化。

## 实证与开发

- [CAGE 原始算法编译、同源对照与真实 HTTP 验收](docs/validation/cage-e2e.md)
- [构建、独立安装与实际 cibuildwheel 验证](docs/validation/BUILD_VALIDATION.md)
- [真实浏览器设计与验收](docs/validation/frontend-design.md)
- [新算法库与 Skill 独立前向验收](docs/validation/skill-forward.md)
- [配套 Skill](skills/seal-usage/SKILL.md)：可将整个 `seal-usage` 文件夹交给支持 skills 的开发助手，按文档完成新库接入。
- [冻结交付合同](docs/spec/DELIVERY_V1.md)、[实施计划](docs/plans/SEAL_V1_IMPLEMENTATION.md)、[变更记录](docs/status/CHANGELOG.md)

```text
python -m pytest
python -m build --wheel --no-isolation
```

修改前端时在 `frontend` 中执行 `npm ci`、`npm run build`；构建脚本同步静态资源。完整源码、测试和配套 Skill 在本仓库；CAGE 上游源码仅复制到忽略的本地验收目录，不纳入 SEAL 发行。
