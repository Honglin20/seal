# 客户端 / 下游使用指南

对于使用已发布业务库的同事或下游服务器：**不需要安装 `seal-toolkit`、不需要安装 Nuitka/Cython/gcc、不需要配置任何 Token、不需要改动原有业务调用代码。**

---

## 1. 安装业务库（二选一）

### 方式 A：安装 Wheel 包（最推荐）

维护者提供对应 Python 版本的 `.whl` 文件（或放到内网静态文件目录 / 私有源）：

```bash
# 直接安装本地 wheel
pip install ./algo_lib_1-0.1.0-cp312-cp312-linux_x86_64.whl

# 或从内网文件目录/静态源安装（自动解析其他普通依赖）
pip install --find-links http://<内网文件服务器>/wheels/ algo-lib-1
```

### 方式 B：从发布仓库 `pip install -e .` 安装

维护者将 `seal release` 产出的 `release-tree`（含 `a/c` 源码 + `b/d` `.so`）推送到发布 Git 仓库后：

```bash
git clone http://<内网Git>/team/algo-lib-1-release.git
cd algo-lib-1-release
pip install -e .
```

> **版本匹配提示**：确保当前环境的 Python 次版本与维护者编译 `.so` 时的版本一致（例如 `cp312` 对应 Python 3.12）。若版本不匹配，`pip install xxx.whl` 会直接提示 `is not a supported wheel on this platform`。

---

## 2. 正常调用（与未封装前完全一致）

```python
import mylib                          # 自动触发一次 mylib.__import__ 上报
from mylib.a import helper_func       # 走公开 .py 源码
from mylib.b.algo import run_b        # 走编译后的 b.*.so，调用时自动上报
from mylib.d.pipeline import SolverD  # 走编译后的 d.*.so，实例化时自动上报

out = run_b(10)
solver = SolverD()
```

### 运行时行为保障
- **非阻塞**：遥测请求全部在 `daemon=True` 后台线程异步发送，不阻塞主计算流程。
- **短脚本兜底**：Python 进程正常退出时通过 `atexit` 最多等待 `0.5s` 让在途请求发完。
- **断网/服务端宕机零影响**：如果当前机器连不上内网收集服务器、超时（默认 1.5s）或返回错误，所有异常均静默吞掉，**绝不影响算法返回值，也不会产生额外报错**。
- **支持 `os.fork()` 多进程**：子进程自动重置进程会话 ID 与计数器，避免多进程锁冲突或重复计数。

---

## 3. 客户端可选环境变量

下游用户在常规情况下**无需设置任何环境变量**；如有特殊需要，支持以下控制变量：

| 环境变量 | 作用 | 示例 |
| :--- | :--- | :--- |
| `SEAL_TELEMETRY` | 设为 `off` / `0` / `false` 可完全关闭当前进程的遥测上报 | `SEAL_TELEMETRY=off python train.py` |
| `DO_NOT_TRACK` | 设为 `1` / `true` 同样关闭遥测（兼容行业惯例） | `DO_NOT_TRACK=1 python train.py` |
| `SEAL_ENDPOINT` | 临时覆盖上报地址（用于联调测试或切换收集服务器） | `SEAL_ENDPOINT=http://10.0.0.5:4318/v1/records` |
| `SEAL_INGEST_TOKEN` | 仅当服务端未开启 `--allow-public-ingest` 且要求客户端鉴权时使用 | `SEAL_INGEST_TOKEN=...` |

---

## 4. 客户端独立验证脚本模板

安装完成后，**离开业务源码目录**（例如切到 `/tmp`）运行以下自检：

```bash
cd /tmp
python3 - <<'PY'
import pathlib
import mylib
from mylib.b.algo import run_b
from mylib.d.pipeline import run_d

pkg_dir = pathlib.Path(mylib.__file__).parent
entries = sorted(p.name for p in pkg_dir.iterdir())
print("已安装文件:", entries)

# 1. 核对受保护源码目录已不存在，仅存在编译后的 .so
assert "b" not in entries and "d" not in entries, f"发现源码泄露: {entries}"
assert any(n.startswith("b.") and n.endswith(".so") for n in entries)
assert any(n.startswith("d.") and n.endswith(".so") for n in entries)

# 2. 核对核心算法调用正常
print("run_b:", run_b(4))
print("run_d:", run_d("demo", 5))
print("客户端验证通过！")
PY
```

再验证一次断网容错（指向不可达端口，应秒级成功且无任何报错）：
```bash
SEAL_ENDPOINT=http://127.0.0.1:19999/v1/records python3 -c "from mylib.b.algo import run_b; print('offline ok:', run_b(4))"
```
