# 构建子系统真实验证

日期：2026-11-28。以下是实际执行证据，未覆盖平台不作支持承诺。

## 环境

- Windows AMD64；开发验证 Python 3.11.16（.venv-cage），Cython 3.3.2、setuptools 79.0.1、wheel 0.47.0。
- WinLibs GCC 16.2.0 / MinGW-w64 UCRT 14.0.0，下载包 SHA256 `3c69305081e4a647144339a936244fcf7d3d9e558319e1ad7be2cd2886d4b6a1`，安装仅在忽略的 `.tools/mingw64/`。
- `SEAL_BUILD_COMPILER=mingw32` 和进程 PATH 选择工具链；64 位 MinGW 构建定义 `MS_WIN64` 以正确读取 CPython Windows 头文件。没有修改 Python 头文件或系统 PATH。
- cibuildwheel 3.4.1 实际创建 CPython 3.11.9 的独立构建/测试环境；隔离构建中 Cython 3.3.2、setuptools 84.2.1、wheel 0.48.0。

## 实际命令与结果

1. `python scripts/probe_cython.py --compiler mingw32`，退出 0：加载真正 `.pyd`，默认参数/签名、装饰器参数绑定、返回对象 identity、异常 identity、实例方法通过。原始证据 `.work/cython-probe/evidence.json`。
2. `python -m pytest tests/test_building.py -q --basetemp .work/build-tests-closure`，退出 0：**13 passed, 1 skipped**，14.75 秒。跳过项是本机权限不允许创建普通文件 symlink；Windows directory junction 的真实越界拒绝测试已通过。另验证 package-data 的父目录越界在构建前拒绝。
3. `python -m seal build .work/cibw-project --no-isolation --outdir .work/cli-wheels`，退出 0；内部标准 frontend 实际执行 `build --wheel`，委托同一 `seal.build_backend`。
4. `python -m seal inspect .work/cli-wheels/sample_algo-1.2.0-cp311-cp311-win_amd64.whl`，退出 0、valid=true。SHA256 `ff578f6aa86e5d79fc53133274b66523909a7014996c91480eea6e5826976e31`。
5. 在保护项目目录执行 `python -m build --no-isolation`，退出 **1（预期）**，请求 sdist 时明确报错并引导 `--wheel`。
6. `python -m cibuildwheel .work/cibw-project --only cp311-win_amd64 --output-dir .work/cibw-wheels`，退出 0：实际构建、独立 pip 安装、调用 `sample_algo.core.identity(7)==7` 并断言加载 `.pyd`。产物 SHA256 `8df91307584aadac5b3789507b1f0785f5457b5f34ef1f8cf79aecdc627ecb36`。工具 SEAL wheel 从本地 `.work/build-tool-wheel` 通过 PIP_FIND_LINKS 提供，未发布 PyPI。
7. `ruff check src/seal/building src/seal/build_backend.py scripts/probe_cython.py tests/test_building.py`，退出 0。

cibuildwheel 此次环境配置：

```text
CIBW_BUILD_FRONTEND=build
CIBW_ENVIRONMENT_WINDOWS=SEAL_BUILD_COMPILER=mingw32 PIP_FIND_LINKS="D:/Projects/seal/.work/build-tool-wheel" PATH="D:/Projects/seal/.tools/mingw64/bin;$PATH" SEAL_TELEMETRY=off
CIBW_TEST_COMMAND=python -c "import sample_algo; import sample_algo.core as c; assert c.identity(7)==7; assert c.__file__.endswith('.pyd'); print(c.__file__)"
```

## 验证内容与边界

测试项目同时编译 `__init__.py`、`_seal.py`、`core.py`；安装后真实 `Client.track` 的普通函数/方法、默认参数、返回对象及原异常通过。执行目录在源工程外，测试子进程的 PATH 移除了 MinGW。公开 `.pyi` 保留，受保护 `.py` 不在 wheel，原工程文件字节未改变。

错误分支覆盖初始化幂等/冲突、空匹配、路径越界、非法编译条目、自定义脚本、sdist/editable、语法编译失败、protected source 注入 wheel、package-data 重新引入源码，以及 Windows junction 越界。失败不返回旧 wheel，也不生成源码回退产物。

这里只证明 Windows CPython 3.11 的构建和导入。Linux、其他 Python 版本尚未在本证据中执行；生成 CI 矩阵不能替代它们的验证。CAGE 真算法与真实 HTTP/Web 链路由总体端到端验收记录。

## 独立审查 B1 / B2 回归

独立审查发现 protected 源码可能经 readme/license 嵌入 METADATA，及构建标识与运行时校验不一致；这两项已在构建前检查和独立 wheel 检查中修复。

- 元数据引用统一解析、校验并供暂存组装使用。readme、license、license-files、inline text 直接引用或包含完整 protected 源码（含换行等价别名）时拒绝。初始化在写绑定前完成预检；必要的正常许可证文件仍保留。
- Manifest 为每个模块记录标准化源码的长度、Adler-32 与 SHA256，未加入源码片段。独立 inspect 扫描非 native 成员的完整源码复制，滚动校验仅筛选候选，SHA256 确认；覆盖前缀正文和 setuptools 折叠的 License 头。共享函数名/部分 API 签名不当成完整源码泄漏。空源码没有实施内容，仍按路径禁止进入 wheel。
- project.name/version/stack 复用运行时 records.identifier；空白、控制字符、超过 128 字符在 init/doctor/build 阶段拒绝，init 不留下部分配置文件。
- `python -m pytest tests/test_building.py -q --basetemp .work/build-review-b1` 实际结果 **42 passed, 1 skipped，34.22 秒**。包括 15 种真实 CLI 元数据攻击构建、5 种篡改实际 native wheel 后的独立 CLI inspect，以及合法 readme/license 真构建。
- `ruff check src/seal/building tests/test_building.py` 通过。

新的完整源码检查要求 manifest 包含 source_fingerprint。旧开发产物缺少该字段时明确要求重建，不能以旧轮次的 cibuildwheel 结果证明此次修改通过；当前代码的 cibuildwheel 复验另记在下方。

### B1/B2 修改后的 cibuildwheel 实测

- 当前源码工具 snapshot：`.work/build-tool-review-snapshot/seal_toolkit-0.1.0-py3-none-any.whl`，SHA256 `eaf2ab639c19b784a726dcabe7c0cb99297c8cb6cccd5065d5771d75cec8ea74`。
- 使用该 wheel 作为 `PIP_FIND_LINKS`，实际执行 `python -m cibuildwheel .work/cibw-project --only cp311-win_amd64 --output-dir .work/cibw-review-wheels`，退出 **0**，55 秒；独立 Python 3.11.9 环境构建、安装并调用 `.pyd` 成功。
- 业务 wheel SHA256：`21b38d81134394c27c82d5cfe575b092004b71adbd8cad82030c462cd52b87a4`；当前独立 inspect 返回 valid=true，三个模块均有 source_fingerprint。
- 原始日志 `.work/cibw-review.log`，检查结果 `.work/cibw-review-inspect.json`；`.work/build-review-snapshot.json` 保留工具 wheel 内全部 building/backend 文件 SHA256，并实际核对与当前源码一致。
- 总体最终工具 wheel 若另行重建，须核对其中构建模块与该快照字节一致；有构建模块差异应重新验证。本记录不把独立构建 snapshot 当作总体最终发行物。

## 最终交付核对

最终工具wheel SHA256 `de71b7d3258b41c2f800169bf52840a7b25ead6f212d20f1212873c8c0404bd7`；其全部8个building/backend文件已逐字节/hash核对与上述真实cibuildwheel快照一致。完整29个包文件同时与当前源码逐字节一致（`.work/final-wheel.json`）。
使用全新构建目录后打包，仅保留当前静态资源，未带入旧前端bundle。最终CAGE与独立NAS库都重新构建，manifest包含source_fingerprint，并在源码外真实安装调用。完整Windows测试最终140通过、5项按平台条件跳过，详见ACCEPTANCE。
