# 独立 Skill 前向真实执行验收

2026-11-28。独立验证 agent。最终结论：通过。已用最终工具 wheel 完成业务 0.2.1 原生构建、隔离安装、两次真实进程调用、HTTP、CSV 和真实 Chrome 验收；0.2.0 候选轮保留归档。

用户界面是维护者 `seal init/doctor/build/inspect`、使用者安装后 `tiny_lattice_nas.select_architecture/evaluate`，以及真实 HTTP、Web 与 CSV 下载。

依照 AGENTS/CURRENT 阅读必读合同背景；接入操作仅使用 `skills/seal-usage/SKILL.md`、`references/api.md`、`references/building.md`。未读取 SEAL src、测试实现或 CAGE 驱动来寻找接入答案；未修改 SEAL 核心。没有 mock、数据库注入或浏览器结果注入，也没有用测试套件代替真实执行。

新库是自行编写的确定性 NAS 枚举器：宽度 1–8、深度 1–4，在参数容量预算内最小化 `(width*depth-target)^2 + depth/100`。项目 `tiny-lattice-nas-forward`，软件栈 `skill-forward-nas-stack`，两个新能力 `nas.lattice.choose`、`nas.lattice.evaluate`；四个新指标 `seed_objective`、`chosen_objective`、`chosen_capacity`、`feasible_count`。比较条件为 workload、target、budget。

计划与驱动见 [.work/skill-forward/PLAN.md](../../.work/skill-forward/PLAN.md)，所有实际命令、CWD、环境、输出和退出码由 `run_logged.py` 保存。候选轮完整证据在 [.work/skill-forward/v020-candidate](../../.work/skill-forward/v020-candidate)。目录在 .gitignore 内；本报告不暗示这些大体积本地证据已提交。

## 最终 0.2.1 真实执行

工具 wheel：`D:/Projects/seal/dist/seal_toolkit-0.1.0-py3-none-any.whl`，SHA256 `de71b7d3258b41c2f800169bf52840a7b25ead6f212d20f1212873c8c0404bd7`。

业务 wheel：[tiny_lattice_nas_forward-0.2.1-cp311-cp311-win_amd64.whl](../../.work/skill-forward/wheelhouse/tiny_lattice_nas_forward-0.2.1-cp311-cp311-win_amd64.whl)，SHA256 `994360b6479e13fd5aa5322379bf989b19f137039050c6e9c4c38839b712a220`，build ID `a855f72939bee5d677d719a8`。

下表命令中 `B` = `D:/Projects/seal/.work/skill-forward/build-env/Scripts`，`R` = `D:/Projects/seal/.work/skill-forward/runtime-env/Scripts`。维护命令 CWD 为 `D:/Projects/seal/.work/skill-forward`，调用/查询命令 CWD 为其 `outside-source` 子目录。每条证据 JSON 都保存未缩写的真实 argv、CWD、输出及退出码。

| 真实命令/请求 | 实际观察 | 结论/退出码 | 证据 |
|---|---|---|---|
| `R/python.exe -m pip install --force-reinstall D:/Projects/seal/dist/seal_toolkit-0.1.0-py3-none-any.whl` | `Successfully installed ... seal-toolkit-0.1.0`；build 环境独立安装同 wheel 的 `[build]` | ✓ / 0 | [安装](../../.work/skill-forward/evidence/final-install-runtime-env.json) |
| `B/seal.exe init ./fresh-init-check --package tiny_lattice_nas --stack skill-forward-nas-stack`，随后相同命令 | 新目录 `changed:true`，重复 `changed:false` | ✓ / 0、0 | [首次](../../.work/skill-forward/evidence/final-fresh-init.json)、[幂等](../../.work/skill-forward/evidence/final-fresh-init-idempotent.json) |
| `B/seal.exe doctor ./tiny_lattice_nas` | `valid:true, compiler_available:true, compiler:gcc.EXE, warnings:[]` | ✓ / 0 | [doctor](../../.work/skill-forward/evidence/final-doctor-configured.json) |
| `B/seal.exe build ./tiny_lattice_nas --no-isolation --outdir ./wheelhouse` | `Successfully built tiny_lattice_nas_forward-0.2.1-cp311-cp311-win_amd64.whl` | ✓ / 0 | [完整编译 stdout](../../.work/skill-forward/evidence/final-build.json) |
| `B/seal.exe inspect ./wheelhouse/tiny_lattice_nas_forward-0.2.1-cp311-cp311-win_amd64.whl` | `valid:true`；core 与绑定均 `.pyd` | ✓ / 0 | [inspect](../../.work/skill-forward/evidence/final-inspect.json) |
| `R/python.exe -m pip install D:/Projects/seal/.work/skill-forward/wheelhouse/tiny_lattice_nas_forward-0.2.1-cp311-cp311-win_amd64.whl` | 成功替换 0.2.0 为 0.2.1 | ✓ / 0 | [安装业务包](../../.work/skill-forward/evidence/native-install.json) |
| `R/python.exe consumer.py --mode oracle --source D:/Projects/seal/.work/skill-forward/tiny_lattice_nas/src` | 关闭采集的源码原始结果：width=5、depth=2、objective=1.02、feasible=18/21；基线100.01 | ✓ / 0 | [源码输出](../../.work/skill-forward/evidence/source-oracle.json) |
| `R/python.exe consumer.py --mode first` | `.pyd` 来自 runtime site-packages；10,000 次直接选择，2 次评测及嵌套选择，1 次预期异常；flush/close=true；Node 不在 PATH | ✓ / 0 | [第一进程](../../.work/skill-forward/evidence/native-first.json) |
| `R/python.exe query_live.py --stage first` | HTTP 200：calls=10005、processes=1、deployments=1、failed=1，results.total=2 | ✓ / 0 | [第一进程 HTTP](../../.work/skill-forward/evidence/first-http.json) |
| `R/python.exe consumer.py --mode second` | 第二个实际 Python 进程，7 次直接选择、2 次评测及嵌套选择；flush/close=true；Node 不在 PATH | ✓ / 0 | [第二进程](../../.work/skill-forward/evidence/native-second.json) |
| `R/python.exe query_live.py --stage final` | HTTP 200：calls=10016、processes=2、deployments=1、succeeded=10015、failed=1；4 个独立结果 ID、2 个 session、4 个指标定义 | ✓ / 0 | [HTTP/CSV/负例完整输出](../../.work/skill-forward/evidence/final-http.json) |
| `R/python.exe audit_runtime.py` | 无 Cython/FastAPI/uvicorn/build/nodejs/playwright；system-site-packages=false；`node_on_path:null`；compiler PATH=false | ✓ / 0 | [隔离审计](../../.work/skill-forward/evidence/final-dependency-audit.json) |
| `R/seal.exe telemetry status --state-dir D:/Projects/seal/.work/skill-forward/state` | queue_records=0、dropped_records=0、quarantined_records=0、last_error_code=null | ✓ / 0 | [队列状态](../../.work/skill-forward/evidence/final-status.json) |
| `R/python.exe audit_artifacts.py` | 构建前后源文件 hash 一致；源码/两个 native 进程返回值一致；业务异常一致；wheel 无受保护源码/生成 C/C++/缓存 | ✓ / 0 | [产物与行为对照](../../.work/skill-forward/evidence/artifact-audit.json) |
| `node browser_flow.cjs` | 实际 Chrome 输入项目、版本、日期，显示 10,016/2/1，进入4条结果并下载 usage CSV；pageerror=[] | ✓ / 0 | [浏览器动作](../../.work/skill-forward/evidence/browser-flow.json)、[概览截图](../../.work/skill-forward/evidence/browser-usage.png) |
| `node browser_metrics.cjs` | 选择新指标显示1.02 loss；同次基线变化-99%；预算10筛选剩2条，详情显示100.01基线和18候选；下载results CSV | ✓ / 0 | [动作](../../.work/skill-forward/evidence/browser-metrics-corrected.json)、[条件截图](../../.work/skill-forward/evidence/browser-condition.png)、[详情](../../.work/skill-forward/evidence/browser-detail.png) |
| `R/python.exe audit_csv.py` | 浏览器 usage 2行、results 4行，全部字段逐行等于直接HTTP CSV | ✓ / 0 | [CSV对照](../../.work/skill-forward/evidence/csv-audit.json)、[usage CSV](../../.work/skill-forward/evidence/browser-usage.csv)、[results CSV](../../.work/skill-forward/evidence/browser-results.csv) |

构建设置只作用于构建进程：`SEAL_BUILD_COMPILER=mingw32`，PATH 前置 `D:/Projects/seal/.tools/mingw64/bin`。正式算法进程的 PATH 限制为 `D:/Projects/seal/.work/skill-forward/runtime-env/Scripts;C:/Windows/System32;C:/Windows`，因此运行不依赖本机 Node 或编译器可执行文件。使用 `SEAL_STATE_DIR=D:/Projects/seal/.work/skill-forward/state`，查询/浏览器驱动 `SF_VERSION=0.2.1`；source oracle 单独设置 `SEAL_TELEMETRY=off`。

实际查询示例：

```text
GET http://127.0.0.1:4318/api/v1/usage?stack=skill-forward-nas-stack&project=tiny-lattice-nas-forward&from=2026-11-28&to=2026-11-29&version=0.2.1
HTTP 200
"summary":{"deployments":1,"processes":2,"calls":10016,"succeeded":10015,"failed":1,"success_rate":0.9999001597444089,...}
```

按能力为 choose=10012、evaluate=4，均 processes=2；软件栈不会相加为4。四条结果 values 为 `chosen_capacity:10, chosen_objective:1.02, seed_objective:100.01`，budget=10 的 feasible_count=18，budget=12 为21。UI 方向/单位来自声明，未把不同预算合并成一个效果值。

负例真实结果：

- `select_architecture(budget=0)` 抛原业务 `ValueError: budget must be at least 1`，计入一次失败，未产生伪评测记录。
- `/api/v1/results?...&limit=201` 返回 HTTP 422，`INVALID_QUERY`、`limit must be 1..200 and offset a nonnegative SQLite integer`；未知 project 返回200空集。[原始错误](../../.work/skill-forward/evidence/final-invalid-limit-http.json)。
- 已接入项目版本从0.2.0改0.2.1后额外执行 `B/seal.exe init ./tiny_lattice_nas --package tiny_lattice_nas --stack skill-forward-nas-stack`，退出1，`Existing development configuration differs; refusing overwrite`。保留生成绑定，直接doctor/build成功；init是首次接入操作。[冲突原文](../../.work/skill-forward/evidence/final-init.json)。
- 最终浏览器驱动首次在页面仍显示“正在获取数据”时过早断言，退出1；把等待条件改为真实渲染的10,016/4条结果后通过。未改产品、未改返回结果。[保留加载时序失败](../../.work/skill-forward/evidence/browser-flow-loading-race.json)。

最终两个算法进程均无 PERSISTENCE_FAILED 诊断。此轮确认的是记录完整送达与页面结果；不据此推断所有并发/离线故障路径都已证明。重复执行现有consumer会增加新session与记录；复现实验应使用新的业务版本并重新确认该版本初始为空，不删除既有证据/队列制造空集。

## 0.2.0 候选轮结果

- 工具 wheel SHA256：`de7b8385cc404191c24139a1edd49c7df7f68fa941bf71f129f2ce5e06100c40`。
- 业务 wheel：`tiny_lattice_nas_forward-0.2.0-cp311-cp311-win_amd64.whl`，SHA256 `96316e61e534d0d21b69e29f9bd832c58374235595a050e65b33b0b0a46db459`。
- Windows x64 / Python 3.11.16，独立 build/runtime venv，均 `include-system-site-packages = false`。运行时环境无 Cython/FastAPI/uvicorn/build/nodejs/playwright 模块，运行时 PATH 不含 MinGW。Node/Chrome 仅用于外部 UI 验收。
- 真实编译 `core` 与生成 `_seal` 为 `.pyd`，从 `runtime-env/Lib/site-packages` 导入。安装 wheel 无受保护 `.py/.pyx`、生成 C/C++/HTML/字节码；构建前后源文件 hash 相同。
- 两次独立 Python 进程，第一轮 10,005 次入口调用、1 个进程、2 条评测；第二轮累计 10,016 次、2 个进程、4 条结果、1 个部署。调用数含评测入口与其嵌套的选择入口，以及一次预期业务异常。
- 四条结果 ID 独立，预算 10/12 各 2 条，目标值均 1.02，原始基线 100.01，可行结构数分别 18/21。业务返回与源码逐项相同；`ValueError: budget must be at least 1` 保持。
- HTTP/CSV/真实 Chrome 筛选、指标定义、详情、下载均通过。浏览器 usage CSV 2 行、results CSV 4 行，逐行与 HTTP 导出相同；页面无 JavaScript error。

首进程在无故障注入情况下出现一次 `SEAL telemetry diagnostic: PERSISTENCE_FAILED; business execution continues`。不得将这行删去或描述为完全无诊断。真实计数完整、flush/close 返回 true，CLI 最终 queue/dropped/quarantined 均 0、last_error_code=null。该次诊断不构成已证明的数据丢失；已向主负责人报告。

浏览器驱动初次错误地要求主指标表同时显示原始基线 100.01，退出码 1；实际页面将基线放在详情对话框。修正验证位置后退出码 0，原失败日志保留。这是驱动假设错误，不是产品缺陷。

## 文档与未证明范围

本轮 Skill 及其两份引用足以指导新库接入、编译、安装、结果提取、比较条件、flush/close 与查询。Windows 工具链和服务地址由任务环境提供，文档中 MinGW 与本地尚未发布 wheel 的 `--no-isolation` 指引实际可用。没有需要读取内部实现才能绕过的文档阻塞。发现一项可改善说明：版本升级无需再次init，直接doctor/build；已向文档负责人反馈。

这里只证明真实 Windows CPython 3.11 x64、直连本机 HTTP 的独立库路径；不宣称 Linux/macOS/其他 Python ABI、生产部署、远程鉴权或真实神经网络训练质量已经在本前向任务验证。
