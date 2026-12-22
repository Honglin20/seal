# 维护者编译与发布指南（零改业务代码）

`seal release` 读取独立的 `seal.toml`，在临时 staging 副本上完成「内联零依赖运行时 → AST 自动埋点 → 编译指定目录为 `.so` → 输出 `wheel` / `release-tree`」，**原业务代码仓库一行不改**。

---

## 1. 构建机前置准备

在 Linux 构建机（需与目标部署机器 **同 CPU 架构、同 Python 次版本**，如 `x86_64` + `Python 3.12`）准备构建环境：

```bash
# 确认 C 编译器与 strip 可用
gcc --version
strip --version

# 创建构建虚拟环境并安装 seal-toolkit[release]
python3 -m venv /opt/seal-builder
/opt/seal-builder/bin/pip install --upgrade pip
/opt/seal-builder/bin/pip install "/path/to/seal[release]"
# 如需使用 Cython 后端，额外安装 [build]：
# /opt/seal-builder/bin/pip install "/path/to/seal[release,build]"
```

> **支持的项目布局**：同时支持 `src/<package>/` 布局和根目录平铺 `<package>/` 布局；无论原仓库是否已有 `pyproject.toml` 或 `setup.py` 均可接入。

---

## 2. 生成与编写 `seal.toml`

假设你的业务库目录如下（想编译 `b/`、`d/`，保持 `a/`、`c/` 纯源码不动）：

```text
my-lib/
├── pyproject.toml        # 可选，已有则自动继承 name/version/dependencies
└── mylib/
    ├── __init__.py
    ├── a/                # 保持纯 .py
    ├── b/                # 编译成单个 b.*.so
    ├── c/                # 保持纯 .py
    └── d/                # 编译成单个 d.*.so
```

快速生成配置模板：
```bash
/opt/seal-builder/bin/seal release-init ./my-lib \
  --package mylib \
  --name algo-lib-1 \
  --stack intranet \
  --target b --target d \
  --endpoint http://10.x.x.x:4318/v1/records
```

完整 `seal.toml` 配置说明：

```toml
[library]
name = "algo-lib-1"                 # 看板里的 project 标识（每个库保持唯一）
package = "mylib"                   # Python 顶层 import 包名
stack = "intranet"                  # 软件栈/团队分组（多库共用同一个 stack 便于汇总）
version = "0.1.0"                   # 不填则自动读取 pyproject.toml 中的 version

[compile]
backend = "nuitka"                  # "nuitka"（每目录1个.so，推荐）| "cython"（每文件1个.so）| "none"
targets = ["b", "d"]                # 相对 package 的子包路径（支持嵌套如 "sub/core"，不可互相嵌套）
strip = true                        # Linux 下自动 strip --strip-unneeded 去除调试符号
compile_runtime = false             # 设为 true 可把内联的 _seal_rt.py 也编成 _seal_rt.*.so

[telemetry]
enabled = true
endpoint = "http://10.x.x.x:4318/v1/records"
track_import = true                 # 在顶层 __init__.py 自动注入 "<package>.__import__"（每进程只报 1 次）
track_modules = ["b", "d"]          # 监控范围（支持目录名、精确模块、通配符或精确符号）
granularity = "module"              # "module"（按文件上报）| "symbol"（按函数/类名上报）
request_timeout = 1.5               # 单次上报超时秒数（后台线程执行，失败静默忽略）

[output]
formats = ["wheel", "release-tree"] # 支持只选其一或两者同时输出
```

### `track_modules` 匹配规则与粒度说明

| 配置写法 | 匹配范围 | `granularity="module"` 上报的 `feature_id` | `granularity="symbol"` 上报的 `feature_id` |
| :--- | :--- | :--- | :--- |
| `"b"` | `mylib/b/` 下所有模块 | `b.algo`、`b.quantizer` 等（按文件） | `b.algo.run_b`、`b.algo.SolverB` |
| `"d.pipeline"` | 仅 `mylib/d/pipeline.py` | `d.pipeline` | `d.pipeline.run_d` |
| `"d.*"` | `mylib/d/` 下一级/多级匹配 | 对应相对模块名 | 对应模块名 + 符号名 |
| `"d.pipeline:run_d"` | 仅指定单个函数或类 | `d.pipeline` | `d.pipeline.run_d` |

- **函数追踪**：自动包裹匹配模块中的顶层公开 `def` 与 `async def` 函数（`_` 开头的私有辅助函数默认不包裹，避免内部噪音）。
- **类追踪**：自动包裹顶层公开类的实例化（`__init__`），不侵入具体方法，保持 `isinstance()`、子类继承、`super()` 语义不变，且子类调用 `super().__init__()` **不会重复计数**。

---

## 3. 执行编译与打包

```bash
/opt/seal-builder/bin/seal release ./my-lib --outdir ./dist
```

执行成功会输出 JSON 摘要，包含：
- `import_hooked`：是否成功注入库级 `import` 埋点；
- `instrumented_modules`：实际完成埋点的模块与 `feature_id` 列表；
- `compiled`：每个目标目录生成的 `.so` 路径；
- `outputs`：最终产物路径。

### 两种产物结构对照

1. **`wheel` 产物**：`./dist/algo_lib_1-0.1.0-cp312-cp312-linux_x86_64.whl`
   - 压缩包内只有：
     - `mylib/__init__.py`、`mylib/_seal_rt.py`（若 `compile_runtime=true` 则为 `_seal_rt.*.so`）
     - `mylib/a/*.py`、`mylib/c/*.py`（原样源码）
     - `mylib/b.cpython-312-x86_64-linux-gnu.so`、`mylib/d.cpython-312-x86_64-linux-gnu.so`
   - **不含** `mylib/b/` 和 `mylib/d/` 源码目录，且**不依赖 `seal-toolkit`**。

2. **`release-tree` 产物**：`./dist/algo-lib-1-0.1.0-release/`
   - 完整的「公开 `.py` + 编译 `.so` + `pyproject.toml`」目录（已剔除 `b/`、`d/` 源码和 `seal.toml`）。
   - 直接推送到你们的发布 Git 仓库后，下游用户 `git clone` 并运行 `pip install -e .` 即可正常使用。

---

## 4. 构建后自检命令

```bash
# 1) 确认原业务仓库零改动
git -C ./my-lib status

# 2) 核对 wheel 内文件清单（确认无 b/*.py、d/*.py 泄露）
python3 -m zipfile -l ./dist/algo_lib_1-*.whl

# 3) 核对 release-tree 目录（确认 b/、d/ 目录已替换为单个 .so）
find ./dist/algo-lib-1-*-release -maxdepth 3
```

---

## 5. 多库接入与扩展规范

- **新增第 N 个库**：在对应库仓库外或仓库根目录新增一份 `seal.toml`（修改 `library.name`、`library.package`、`compile.targets`），指向同一台收集服务器的 `endpoint`，执行 `seal release <repo> --config <seal.toml>` 即可。
- **扩展新编译器或打包器**：可通过 `seal.release.register_compiler(CompilerBackend)` 与 `seal.release.register_packager(ReleasePackager)` 注册自定义策略，无需修改流水线主逻辑。
- **多 Python 版本支持**：若内网同时存在 Python 3.10 / 3.11 / 3.12，在各版本 Python 环境下分别执行一次 `seal release` 生成对应 `cp310`/`cp311`/`cp312` wheel 即可。
