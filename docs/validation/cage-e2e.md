# 真实 CAGE：编译、安装、进程计数与 HTTP 回传

2026-11-28。保留首轮开发快照证据；最终交付 wheel 的完整复验记录见文末。没有修改 `torch_xpu`，没有将其算法源码纳入本仓库或 SEAL wheel。

## 结论

从原始 `cage.py` 编译并安装的 `.pyd` 与同源 Python 实现在 seed 11、12 上逐参数完全一致（`torch.equal`，最大绝对差均为 0）。每个 40 步训练实际修正 80 个参数张量，末步 `last_stats.applied=2`，参数修正非零。

两个独立进程各运行两次评测，通过正式装饰器和 OTLP/HTTP 回传当前本机接收服务。查询实际得到：

| 范围 | 调用次数 | 使用进程数 |
|---|---:|---:|
| `optimizer.cage.step` | 160 | 2 |
| `optimizer.evaluate` | 4 | 2 |
| 软件栈中所选实验版本 | 164 | 2 |

活跃部署标识 1；完成成功率 100%；独立结果记录 4，均有效；CSV 导出 4 行。两个 seed 各在两个进程重复一次，不能当成四个独立随机 seed。

本次小规模实验的 **INT8 验证损失略有变差，权重量化残差降低**；这是测得结果，不预设 CAGE 一定改善模型效果。

| seed | baseline 验证 MSE | CAGE 验证 MSE | baseline INT8 MSE | CAGE INT8 MSE | INT8 损失变化 | 量化残差降低 |
|---|---:|---:|---:|---:|---:|---:|
| 11 | 1.8213731050 | 1.8256373405 | 1.8218945265 | 1.8260294199 | +0.2270% | 41.6332% |
| 12 | 1.9792280197 | 1.9843152761 | 1.9793860912 | 1.9843620062 | +0.2514% | 38.5886% |

## 实验条件与来源

- 源：`D:/Projects/torch_xpu/torch_xpu/optim/cage.py`。
- 上游 HEAD：`72ce1e4f488b56e79aefbcf15ac8781852830fa4`。
- 原文件 SHA256：`73c51eca08cdd2fb6f881372930e25dfd946e973b93ccfd676ac5ca56ade9b99`。
- Windows x64、CPython 3.11.16、torch 2.14.1+cpu；单 CPU 线程，确定性算法。
- 模型为 `Linear(33,17)`，训练/验证样本 256/128，SGD 学习率 0.03、40 步、CAGE 常量 lambda=10。
- baseline/CAGE 同一初始权重、数据、seed 和优化器设置。
- oracle 使用 CAGE 正式注入接口：每张量 `scale=absmax/127`，四舍五入后截断至 `[-127,127]` 并反量化；权重与 bias 使用该规则，激活保持 FP32。这不是上游完整 BFP8 QAT 流程。
- 原文件逐字节复制至忽略的 `.work/cage/run-1/`；业务模块名改为 `seal_cage_experiment.cage_core`，文件内容未改。

## 产物与加载证据

- 业务 wheel：`seal_cage_experiment-0.1.0+run20261128095809.a6103748-cp311-cp311-win_amd64.whl`。
- 业务 wheel SHA256：`ee54d44441dde7e6ed40af9fb4d7fa5e054b8fefe0279d6910b6259682a387fa`。
- 实验 SEAL wheel SHA256：`b14bcffbf04535bc62053eab57b4ab60a7389e08eac29e0eba808d27d2b77951`。
- 实际加载：`.work/cage/run-1/environment/Lib/site-packages/seal_cage_experiment/cage_core.cp311-win_amd64.pyd`。
- native SHA256：`4eb9dbbf28e7faa650444e9c8cc4fdf48213691d238b205e300b2bb5a8f7bd76`。
- `seal inspect` 成功；业务 wheel 中不存在 `cage_core.py/.pyx`、生成 `.c/.cpp` 或 `.pyc`。
- 新环境从 SEAL/业务 wheel 安装；`--system-site-packages` 仅为复用已有 CPU torch 及基础依赖，因此不声称这是完全空白依赖环境。
- 执行 cwd 为 `.work/cage/run-1/outside-source/`，未添加业务源码到 PYTHONPATH，编译器不在运行进程 PATH。
- 业务进程 PID：46484、44416；session：`00cc263d-46f7-4348-b9b7-7281533ba5b0`、`5732a015-1a67-4daf-9196-d78633902382`。

## 实际执行路径

已执行并返回 0：

```powershell
& ./.venv-cage/Scripts/python.exe scripts/run_cage_e2e.py `
  --destination .work/cage/run-1 --compiler-bin .tools/mingw64/bin
```

脚本依次使用公开接口：`seal init` → `seal build --no-isolation` → `seal inspect` → 新 venv → `pip install` 两个 wheel → 禁发进程验证同源数值 → 两个启用进程调用已安装算法 → GET usage/results → GET CSV。准备脚本拒绝覆盖已有实验目录；复验时使用新 destination，并可传 `--toolkit-wheel` 指向最终产物。

原始命令、退出码和输出在 `.work/cage/run-1/commands.json` 与相邻日志中。完整证据为 `.work/cage/run-1/evidence.json`，含 `equivalence.json`、`worker-0.json`、`worker-1.json`、`api-usage.json`、`api-results.json`、`results.csv`。这些本地产物含上游算法副本，不进入公开发行。

服务地址 `http://127.0.0.1:4318`；Web/API 使用以下筛选可以复查同一批数据：

```text
stack=research-stack
project=seal-cage-experiment
version=0.1.0+run20261128095809.a6103748
```

接口沿用通用 `Metric`、`results`、`tags`、`comparison_keys` 和标准 envelope；服务端及 Web 没有添加 CAGE 分支。Web 操作、截图与未知能力验证由单独的前端验收记录覆盖。

## 最终交付 wheel 复验

R4 大积压修复后的工具 wheel SHA256：`de71b7d3258b41c2f800169bf52840a7b25ead6f212d20f1212873c8c0404bd7`。
接收端由干净 `.venv-release` 安装此 wheel 后从源码目录外启动，不使用 editable/PYTHONPATH。构建命令也由该环境的已安装工具执行：

```text
.venv-release/Scripts/python.exe scripts/run_cage_e2e.py --destination .work/cage/final-verified --compiler-bin .tools/mingw64/bin --toolkit-wheel dist/seal_toolkit-0.1.0-py3-none-any.whl
```

退出0；从头重新复制原始CAGE、构建含源码指纹的新业务wheel、inspect、安装、同源对照、双进程调用和HTTP/CSV全部通过。未复用旧业务wheel。

- 最终业务版本：`0.1.0+run20261128105853.a43a43c4`。
- 业务wheel SHA256：`3c940cef0cf165c1c371903e3852ee1388d013bbe3eca88527599d5518c80f4e`。
- native SHA256：`e5003e4032e34d7fbdcc7dd7cc7a5e3fe1409c5fb98b9fd1365e938dc5fa7600`。
- 业务进程PID：11840、26824；编译器不在运行PATH。
- HTTP：164调用/164成功、2进程、1部署，step160次、evaluate4次，4个有效结果，CSV4行。
- 同源参数比较仍逐位一致、最大差0；每个seed40步确实修正80个张量，末步applied=2。真实损失与残差同本文数值表。
- 原始命令/退出码/hash/查询/CSV/参数对照：`.work/cage/final-verified/`。业务运行环境仍复用系统CPU torch；完全干净的基础依赖隔离由Skill新库验收单独证明。

[打开最终 CAGE 数据](http://127.0.0.1:4318/?stack=research-stack&project=seal-cage-experiment&version=0.1.0%2Brun20261128105853.a43a43c4)。服务保留旧轮次，查看本轮时须保留version筛选，不能将全部历史总数说成本轮164次。
