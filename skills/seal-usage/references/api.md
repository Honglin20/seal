# SEAL API 与统计规范

发行名 seal-toolkit，导入 seal，CLI seal。当前由本地源码/wheel 安装，尚未公开发布。
基础依赖是 OpenTelemetry SDK/HTTP exporter、requests、platformdirs、psutil；构建额外 [build]，服务额外 [server]，多平台额外 [ci]。psutil 仅在本地判断退出进程，不上传 PID 或进程启动时间。

## 安装和服务

在已含 build 的开发环境构建本工具：
```text
python -m build --wheel --no-isolation
python -m pip install "./dist/seal_toolkit-0.1.0-py3-none-any.whl[server,build]"
seal serve --database seal-server.sqlite3 --host 127.0.0.1 --port 4318
```

浏览器打开 http://127.0.0.1:4318。服务接收标准 OTLP traces protobuf，不接收自定义 JSON POST。Client 自动完成编码与发送。
远程接收地址由维护者配置，服务非 loopback 监听需要不同的 SEAL_INGEST_TOKEN 和 SEAL_QUERY_TOKEN 环境值。算法客户端只需 ingest token；Web 查询 token 仅保存在当前页面内存。
客户端不跟随 HTTP 重定向，直接配置最终接收地址。参考服务每实例每秒10个接收请求、突发64个、最多8个并发接收；超限429带Retry-After，客户端保留记录并退避。

## 显式 Client

```python
from seal import Client, Metric

client = Client(
    project="example-optimizer", stack="research-stack",
    version="0.1.0", build_id="experiment-1",
    endpoint="http://127.0.0.1:4318/v1/traces",
    state_dir=".seal-state", enabled=True,
)

@client.track(
    "optimizer.evaluate",
    results={
        "baseline_loss": Metric(label="Baseline loss", unit="loss", direction="min"),
        "candidate_loss": Metric(label="Candidate loss", unit="loss",
                                 direction="min", baseline="baseline_loss"),
    },
    tags=("workload", "seed"),
    comparison_keys=("workload", "seed"),
)
def evaluate(*, workload, seed=0):
    # 替换为工程已有的真实评测。
    return compute_report(workload, seed)

report = evaluate(workload="regression-v1", seed=11)
confirmed = client.flush(timeout=5.0)
stopped = client.close(timeout=2.0)
```

维护者集成包内版本时，将 client.track 换成 from mypackage._seal import track；其它装饰器参数相同。绑定 client/flush/close 也由 _seal 导出。正常算法调用者不需操作 Client。

Client 必填 project/stack/version/build_id/endpoint。可选 state_dir、enabled、checkpoint_interval=5.0、send_interval=30.0、checkpoint_changes=1000、request_timeout=3.0、max_queue_bytes=52428800、retention_seconds=604800。
不支持 async/generator；正常返回同一对象，业务异常原样传播，遥测故障有诊断。
results 可为字段名 tuple，或 name:Metric 映射。extractor(return_value)->Mapping 可适配已有返回对象，只读取白名单。
tags 从具名参数及默认值提取，只接受字符串、有限数、bool、None；comparison_keys 必须为 tags 子集。不得自动采集全部 kwargs/self/模型/tensor。
Metric(label=None,unit=None,direction=None,baseline=None)，direction 为 min/max/None。缺失或非有限结果标记无效，不填0。
整数必须在 ±(2^53-1) 内；数值 tag 绝对值也在此范围。更大的标识用字符串以保留身份精度。浮点指标必须有限，派生差值/比例溢出显示不可计算。

flush 固定本次水位，等待接收确认，后续调用不延长等待；false 表示未完整确认，丢弃/隔离不算 ACK。
close 返回此 Client 后台资源是否已停止，不等价于发送成功；需要确认时先 flush 再 close。
关闭后原业务函数仍能调用但不新增遥测。进程退出做限时尽力发送，异常终止只保证已经提交的记录。

## 状态与恢复

SEAL_STATE_DIR 可指定状态根，默认当前用户状态目录；同根同 stack 共享随机部署 ID，目录复制也会复制 ID。
SEAL_TELEMETRY=off 停止采集和历史发送。源码开发绑定默认禁发；wheel 是否启用由 pyproject 显式设置。
本地队列默认50MiB/7天，高频计数每5秒或1000次变化落盘；最后未提交计数可能丢失。
配额/TTL按项目 namespace 隔离并持久保存，同 namespace 不同策略明确拒绝。每 stack 数据库上限256MiB，WAL16MiB压力门槛无法收缩时暂停写入并诊断；不要以删除队列来绕过故障。
```text
seal telemetry status --state-dir .seal-state
seal telemetry flush --state-dir .seal-state --timeout 10
```
没有常驻系统服务；离线队列在下次使用或显式 flush 时继续。不要清队列解决发送失败。

## 查询和效果口径

GET /api/v1/usage 与 /api/v1/results，参数 stack/project/feature/version/from/to。
日期 YYYY-MM-DD，UTC 整日 [from,to)，默认今天及前6天，最多366天。
results 另有 limit(默认50、最大200)/offset。未知参数422，未知筛选值200空。
GET /api/v1/export?kind=usage 或 kind=results 沿用筛选，返回CSV。

- 调用数是入口次数；使用进程数按进程 session 去重。不同算法的进程数不能直接相加。
- 活跃部署标识不是人数/机器数。回访是当前窗与紧邻之前等长窗的活跃部署交集。
- 完成成功率为 succeeded/(succeeded+failed)，无完成为null。
- 每次评测独立结果；同记录 baseline 才直接配对。跨记录必须指标定义与完整、类型敏感条件一致。
- baseline=0 不计算相对百分比；未知单位/方向不推断收益，NaN/缺失不参与比较。
- health 是所选项目的最后报告状态，不跟随 feature/version，不代表实时在线或实时积压。

Web 提供真实使用趋势、能力表、结果目录、兼容指标比较、记录详情和CSV。检查页面日期/过滤条件与API一致；记录的单位和方向由算法维护者声明。
