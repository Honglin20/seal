# 维护者构建流程

## 工程前置条件

需要 pyproject.toml 静态 project.name/version、普通 src-layout 包和 __init__.py。
不支持自定义 setup.py/setup.cfg/backend-hook、namespace、动态元数据、editable 业务构建。
SEAL 工具本体开发安装不受业务项目 editable 限制。

准备已有工程（示例目录）：
```text
my-library/
  pyproject.toml
  src/my_library/__init__.py
  src/my_library/core.py
```

初始 pyproject 示例：
```toml
[build-system]
requires = ["setuptools>=75", "wheel"]
build-backend = "setuptools.build_meta"
[project]
name = "my-library"
version = "0.1.0"
requires-python = ">=3.11,<3.14"
[tool.setuptools.packages.find]
where = ["src"]
namespaces = false
```

运行：
```text
seal init ./my-library --package my_library --stack research-stack
```

init 保留元数据，新增 SEAL 依赖和 backend、_seal.py、开发禁发配置。冲突会非零退出，不覆盖自定义绑定。
init 只用于首次接入。以后修改版本或构建配置，直接 doctor/build；构建会从当前 pyproject 生成发布配置，不需要再次 init 或手工修改开发禁发配置。
然后编辑同一 pyproject 的 SEAL 配置：
```toml
[tool.seal]
stack = "research-stack"
package = "my_library"
[tool.seal.build]
compile = ["src/my_library/core.py", "src/my_library/_seal.py"]
[tool.seal.telemetry]
enabled = true
endpoint = "http://127.0.0.1:4318/v1/traces"
```
这些表由 init 创建后编辑，不能重复添加 TOML 表。

在 core.py 或公开入口使用：
```python
from my_library._seal import track
@track("optimizer.step")
def step(value):
    return existing_algorithm(value)
```

核心编译与埋点独立；未装饰的私有算法也应按保护清单编译。
结果元数据需要时 from seal import Metric，具体语法见 api.md。

## 构建、检查与安装

```text
seal doctor ./my-library
seal build ./my-library --no-isolation --outdir ./wheelhouse
seal inspect ./wheelhouse/my_library-0.1.0-cp311-cp311-win_amd64.whl
python -m pip install ./wheelhouse/my_library-0.1.0-cp311-cp311-win_amd64.whl
```

wheel 文件名按实际输出选择，不照抄示例平台tag。
--no-isolation 适用于已安装本地尚未发布 SEAL[build] 的构建环境。隔离构建可用 PIP_FIND_LINKS 指向含 SEAL wheel 的目录。
标准命令是 python -m build --wheel；默认 python -m build 会请求被禁止的源码 sdist，预期失败。
Windows 默认 setuptools/MSVC。也可显式 SEAL_BUILD_COMPILER=mingw32 并在本次进程 PATH 加 MinGW-w64 UCRT bin；不修改系统 PATH。
Linux 使用标准 gcc/g++。每个目标都要对应 Python/平台工具链；不能在一个环境生成所有平台后声称已验证。

将 wheel 安装到独立环境，离开源目录运行，打印受保护模块 __file__，必须为 .pyd/.so，且算法真实结果与原实现相符。
wheel 不含受保护 .py/.pyx、生成 C/C++/注释HTML/缓存；公开 .py/.pyi 可保留。SEAL inspect 检查manifest与产物。
编译失败/空匹配/路径越界/源码泄漏必须失败，不得使用旧 wheel 或源码fallback冒充本次成功。

## 多平台

seal ci init ./my-library --provider github 生成 cibuildwheel 工作流，不上传、不发布。
检查生成的构建矩阵和 test-command，测试应导入并真实调用业务 API，默认模板只提供基础导入检查。
公开发布前另确认项目许可证、wheel依赖、接收配置和已执行平台记录。编译提高阅读成本，不承诺不可逆向或强制回传。
