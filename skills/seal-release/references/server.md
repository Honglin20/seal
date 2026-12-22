# 服务端配置与运维指南

一台 `seal serve` 实例可同时监控多个不同业务库，按 `stack`（软件栈/团队）与 `project`（具体库名）自动隔离统计，自带 SQLite 存储与 React Web 看板（**不需要安装 Node.js**）。

---

## 1. 安装服务端

在你的内网收集服务器上创建独立虚拟环境并安装：

```bash
python3 -m venv /opt/seal-server
/opt/seal-server/bin/pip install --upgrade pip
/opt/seal-server/bin/pip install "/path/to/seal[server]"
# 或使用预先打好的 wheel：
# /opt/seal-server/bin/pip install "./seal_toolkit-0.1.0-py3-none-any.whl[server]"
```

> 若服务器完全无外网，先在有网/内网镜像机用 `pip download "./seal[server]" -d ./server-wheels` 下载所有依赖包，拷到服务器后执行 `pip install --no-index --find-links ./server-wheels "seal-toolkit[server]"`。

---

## 2. 启动方式

### 方式 A：纯公司内网直连（最简，推荐）

使用 `--allow-public-ingest` 允许内网各机器无需配置 Token 直接上报到 `/v1/records`（和 `/v1/traces`），同时**强制使用 `SEAL_QUERY_TOKEN` 保护看板查询和 CSV 导出**：

```bash
mkdir -p /var/lib/seal
export SEAL_QUERY_TOKEN="替换成你自己的强随机密钥"

/opt/seal-server/bin/seal serve \
  --database /var/lib/seal/seal-server.sqlite3 \
  --host 0.0.0.0 \
  --port 4318 \
  --allow-public-ingest
```

验证服务健康：
```bash
curl http://127.0.0.1:4318/healthz
# 预期返回: {"status":"ok","schema_version":1}
```

> 确保服务器防火墙（如 `ufw` / `firewalld` / 安全组）对公司内网网段放行 `4318/tcp`。

### 方式 B：systemd 常驻服务（推荐生产/长期运行）

新建 `/etc/systemd/system/seal-server.service`：

```ini
[Unit]
Description=SEAL Telemetry Collector & Analytics Web
After=network.target

[Service]
Type=simple
User=seal
WorkingDirectory=/var/lib/seal
Environment="SEAL_QUERY_TOKEN=替换成你自己的强随机密钥"
ExecStart=/opt/seal-server/bin/seal serve \
  --database /var/lib/seal/seal-server.sqlite3 \
  --host 0.0.0.0 \
  --port 4318 \
  --allow-public-ingest
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
```

启用并查看状态：
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now seal-server
sudo systemctl status seal-server
```

### 方式 C：需要 HTTPS / 域名 / IP 限流时（Nginx 反向代理）

此时让 `seal serve` 只监听本机 `127.0.0.1:4318`，并同时配置 `SEAL_INGEST_TOKEN` 和 `SEAL_QUERY_TOKEN`，由 Nginx 仅对上报路径注入 `SEAL_INGEST_TOKEN`：

```nginx
limit_req_zone $binary_remote_addr zone=seal_ingest:10m rate=10r/s;

server {
    listen 443 ssl http2;
    server_name seal.internal.company.com;

    ssl_certificate     /etc/nginx/ssl/seal.crt;
    ssl_certificate_key /etc/nginx/ssl/seal.key;

    # 轻量 JSON 入口（seal release 客户端默认使用）
    location = /v1/records {
        limit_req zone=seal_ingest burst=30 nodelay;
        client_max_body_size 1m;
        proxy_pass http://127.0.0.1:4318/v1/records;
        proxy_set_header Host $host;
        proxy_set_header Authorization "Bearer 内部INGEST密钥";
    }

    # OTLP 入口（兼容旧版 seal init/build 客户端）
    location = /v1/traces {
        limit_req zone=seal_ingest burst=30 nodelay;
        client_max_body_size 1m;
        proxy_pass http://127.0.0.1:4318/v1/traces;
        proxy_set_header Host $host;
        proxy_set_header Authorization "Bearer 内部INGEST密钥";
    }

    # Web 看板与查询 API（由用户提供 SEAL_QUERY_TOKEN）
    location / {
        proxy_pass http://127.0.0.1:4318;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

> **重要**：客户端 `endpoint` 务必填最终地址（例如 `https://seal.internal.company.com/v1/records`），不要填会被 301/302 重定向的地址。

---

## 3. 查看统计数据（Web 看板 & API）

### 3.1 Web 看板
浏览器打开 `http://<内网IP>:4318/`，在页面右上角填入 `SEAL_QUERY_TOKEN`（仅存于当前页面内存），即可按 **Stack → Project（具体库名）→ Feature（import / 各算法）→ 日期范围** 筛选趋势、调用数、活跃主机数并导出 CSV。

### 3.2 HTTP API 查询示例

1. **查看整个内网栈下所有库汇总**：
   ```bash
   curl -H "Authorization: Bearer $SEAL_QUERY_TOKEN" \
     "http://<内网IP>:4318/api/v1/usage?stack=intranet"
   ```
2. **查看指定库（如 `algo-lib-1`）的 `import` 次数与各算法调用次数**：
   ```bash
   curl -H "Authorization: Bearer $SEAL_QUERY_TOKEN" \
     "http://<内网IP>:4318/api/v1/usage?stack=intranet&project=algo-lib-1&from=2026-12-01&to=2026-12-31"
   ```
   返回的 `features` 数组中：
   - `feature_id = "mylib.__import__"`：`calls` 为该库被 import 的进程次数，`deployments` 为活跃主机/部署数；
   - `feature_id = "b.algo"`（或 `b.algo.run_b`）：该文件/算法被调用的总次数、`succeeded`/`failed` 与总耗时 `duration_ms_sum`。
3. **导出 CSV**：
   ```bash
   curl -H "Authorization: Bearer $SEAL_QUERY_TOKEN" \
     "http://<内网IP>:4318/api/v1/export?kind=usage&stack=intranet&project=algo-lib-1" \
     -o algo-lib-1-usage.csv
   ```

---

## 4. 服务端限流与排障速查

- **内置保护**：每实例默认接收限流 `10 req/s`、突发 `64`、最大并发 `8`，单批请求上限 `1 MiB`。
- **`401 Unauthorized`**：
  - 上报口报 401：检查启动时是否忘了加 `--allow-public-ingest`（或 Nginx 未注入 `SEAL_INGEST_TOKEN`）；
  - 查询口报 401：检查请求头是否带 `Authorization: Bearer <SEAL_QUERY_TOKEN>`。
- **`415 Unsupported Media Type`**：`/v1/records` 要求 `Content-Type: application/json`，`/v1/traces` 要求 `application/x-protobuf`。
- **数据备份**：直接定时备份 SQLite 文件（建议使用 `sqlite3 /var/lib/seal/seal-server.sqlite3 ".backup /backup/seal.sqlite3"`，不要直接 `cp` 正在写入的 WAL 数据库）。
