# 本地 CAGE 验收支架

这里仅包含合成实验与安装后运行支架，不包含 CAGE 实现。`scripts/prepare_cage.py` 在指定的全新临时目录内复制用户本地的原始 CAGE 文件，再使用 SEAL 的公开初始化和构建接口保护该模块。

`experiment.py` 展示两种普通埋点：每个优化器修正入口只记录使用；一次匹配评测返回一个 Mapping，通过 `Metric` 描述损失、量化残差、baseline 及比较条件。未来其他算法库只需声明自己的 feature 与指标，不需修改 SEAL 服务或界面。

运行完整闭环：

```powershell
python scripts/run_cage_e2e.py --destination .work/cage/new-run `
  --source-root D:/Projects/torch_xpu --server http://127.0.0.1:4318 `
  --compiler-bin .tools/mingw64/bin --toolkit-wheel path/to/seal_toolkit.whl
```

须先启动 SEAL 服务。构建进程需要 Cython 和 C 编译器；安装后的业务运行环境无需编译器。此实验使用 CPU torch 的单线程确定性路径。默认复用创建 venv 的 Python 基础环境中的 torch；SEAL 和业务库从 wheel 安装。

oracle 为权重和 bias 的逐张量对称 INT8 伪量化，激活 FP32；并非完整 BFP8 QAT。示例只证明封装、原生执行、埋点与观测链条，不能据两个 seed 推断算法整体优劣。
