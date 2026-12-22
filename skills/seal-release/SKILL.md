---
name: seal-release
description: 使用 SEAL 零侵入发布流水线为多个 Python 算法库自动注入 import 与算法调用遥测、将指定子包编译为单个 .so（保留其余 .py 源码）、产出 wheel 或支持 pip install -e . 的发布目录，并配置内网收集服务端与客户端验证。适用于多库统一监控、核心算法封装与内网部署。
---

# SEAL 零侵入编译发布与多库监控

本 Skill 覆盖 **服务端部署 → 维护者零改代码编译发布 → 客户端安装使用 → 全链路验收** 完整流程。操作前按阶段阅读对应参考文档：

- 服务端部署、鉴权与查询：[服务端配置指南](references/server.md)
- 维护者 `seal.toml` 配置、Nuitka/Cython 编译与双格式打包：[编译与发布指南](references/release.md)
- 下游用户安装、环境变量与离线行为：[客户端使用指南](references/client.md)

*(若需要手动 `@track` 装饰器、评测指标对比或本地 SQLite 离线补传，改用同仓库的 [seal-usage](../seal-usage/SKILL.md)。)*

---

## 完整端到端流程（四阶段）

### 阶段一：配置并启动收集服务端（内网一台机器，监控所有库）

1. 在内网收集服务器上安装 `seal-toolkit[server]`（无外网时用离线 wheelhouse 安装）。
2. 设置看板与查询鉴权密钥 `SEAL_QUERY_TOKEN`（客户端上报无需配置 Token）。
3. 启动服务，放开内网接收写入：
   ```bash
   export SEAL_QUERY_TOKEN="替换为高强度查询密钥"
   seal serve \
     --database /var/lib/seal/seal-server.sqlite3 \
     --host 0.0.0.0 \
     --port 4318 \
     --allow-public-ingest
   ```
4. 自检连通性：`curl http://<内网IP>:4318/healthz` 返回 `{"status":"ok","schema_version":1}`。
5. 生产常驻建议配 `systemd`（如涉及公网或需限流再前置 Nginx），完整模板见 [server.md](references/server.md)。

---

### 阶段二：维护者配置与编译发布（不改动业务库任何源码）

> **核心原则**：严禁为接入遥测而修改原业务库源码。所有插桩与编译只在临时 staging 目录执行。

1. 在与目标运行环境 **同架构、同 Python 次版本** 的 Linux 构建机上安装 `seal-toolkit[release]`（含 Nuitka / gcc / strip）。
2. 检查目标业务库目录（支持 `src/<pkg>` 或根目录 `<pkg>` 布局），确认哪些子包需要编译保护（如 `b`、`d`），哪些保持纯 `.py`（如 `a`、`c`）。
3. 生成独立的声明式配置 `seal.toml`：
   ```bash
   seal release-init ./my-lib \
     --package mylib \
     --name algo-lib-1 \
     --stack intranet \
     --target b --target d \
     --endpoint http://<内网IP>:4318/v1/records
   ```
4. 按需编辑 `seal.toml`（详见 [release.md](references/release.md)）：
   - `compile.backend`：默认 `"nuitka"`（每个目标子包打成 **1 个 `.so`**）；也支持 `"cython"` 或 `"none"`。
   - `telemetry.track_import = true`：自动统计 `<package>.__import__` 次数。
   - `telemetry.track_modules = ["b", "d"]`：指定监控哪些模块/目录。
   - `telemetry.granularity`：`"module"`（按文件级上报，如 `b.algo`，推荐）或 `"symbol"`（按函数/类名上报，如 `b.algo.run_b`）。
   - `output.formats = ["wheel", "release-tree"]`：同时产出 `.whl` 和支持 `pip install -e .` 的发布目录。
5. 一键构建：
   ```bash
   seal release ./my-lib --outdir ./dist
   ```
6. 接入第 2、第 N 个业务库时，只需为每个库准备各自的 `seal.toml`（赋予不同 `library.name`，共享同一个 `stack` 与 `endpoint`），重复步骤 5 即可。

---

### 阶段三：客户端 / 下游用户要做什么

**下游用户零额外配置、零 `seal-toolkit` 依赖、调用代码零改动**（完整说明见 [client.md](references/client.md)）：

- **方式 A（Wheel 安装，推荐）**：拿到 `dist/*.whl` 直接安装：
  ```bash
  pip install ./algo_lib_1-0.1.0-cp312-cp312-linux_x86_64.whl
  ```
- **方式 B（代码 + `.so` 仓库，支持 `pip install -e .`）**：维护者把 `dist/<name>-<version>-release/` 推到发布仓库，下游照常：
  ```bash
  git clone <发布仓库地址> && cd <仓库目录>
  pip install -e .
  ```
- 安装后照常 `import mylib` 和调用 `mylib.a` / `mylib.b` / `mylib.c` / `mylib.d`。
- 连得上收集服务器就后台异步上报；连不上/断网静默跳过，绝不阻塞或抛异常。
- 如需手动关闭遥测，设置环境变量 `SEAL_TELEMETRY=off`（或 `DO_NOT_TRACK=1`）。

---

### 阶段四：发布前必做验收清单

执行以下 5 项核对，全部通过再交付：

1. **原仓零改动**：执行 `git status` 确认业务源码仓库没有任何业务文件被修改。
2. **源码防泄露**：检查产出的 `.whl` 或 `release-tree` 中，受保护目录（如 `b/`、`d/`）的 `.py` 源码已彻底移除，仅存在 `b.*.so` / `d.*.so`；未保护目录（如 `a/`、`c/`）保持完整 `.py`。
3. **干净环境验证**：在全新独立 venv 中（离开源码目录、不安装 `seal-toolkit` 和 `nuitka`）安装产出物，正常调用公开模块和编译模块，确认返回值/异常与原实现一致。
4. **多库看板核对**：访问 `http://<内网IP>:4318`（或带 `Authorization: Bearer <SEAL_QUERY_TOKEN>` 调用 `/api/v1/usage?stack=<stack>&project=<name>`），确认：
   - `<package>.__import__` 计数准确；
   - 各算法模块/函数/类调用计数准确；
   - 多个不同库按 `project` 正确区分、互不串数。
5. **断网容错验证**：设置 `SEAL_ENDPOINT=http://127.0.0.1:19999/v1/records` 运行业务调用，确认无报错、无明显卡顿。

---

## 注意事项与边界

- **Python ABI 匹配**：编译出的 `.so` 绑定 Linux 架构与 Python 次版本（如 `cp312` 对应 Python 3.12）。若内网有多个 Python 版本，须在对应版本的 Python 环境中分别执行 `seal release`。
- **安全边界**：编译 + `strip` 大幅提高逆向阅读源码的成本，但不承诺理论上不可逆向或强制阻止本地抓包屏蔽。
- **平台证据**：只对实际完成构建与运行验证的目标 OS / Python 版本声明可用。
