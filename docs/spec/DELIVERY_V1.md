# SEAL v0.1 交付合同

2026-11-28。用户确认方向并授权实施。spec-reviewer 与独立 evaluator 对 22 项验收完成对抗评审，未闭环设计问题 0。同项以本文件覆盖基础 SEAL_V1；其他原要求继续有效。审查通过不等于实现或验收通过。

## 1. 架构和公开接口

通用编译、埋点、持久队列、OTLP 接收、查询、Web、Skill；CAGE 仅作验收对象，不增加算法特判。共享 records 为底层；runtime 依赖 persistence/transport，不导入 server/build/UI。

Client(project, stack, version, build_id, endpoint, state_dir=None, enabled=True)。
Metric(label=None, unit=None, direction=None, baseline=None) 为不可变描述，direction=min/max/None。
client.track(feature, *, results=(), tags=(), comparison_keys=(), extractor=None)。
results 接受 tuple[str,...] 或 dict[str,Metric]；extractor(return_value)->Mapping 仅用于从返回值提取白名单，不序列化完整对象。
tags 从绑定且合并默认值的参数中取标量；comparison_keys 必须为 tags 子集。
同步函数/方法保持返回对象与异常实例和原业务 traceback 栈段；async/generator 显式拒绝。
bind(package) 从 _seal_config.json 创建惰性 Client；生成的 _seal.py 导出 track。源码默认禁发，暂存构建生成 release 配置。不扫描 cwd、不改宿主 Provider。
SEAL_TELEMETRY=off 停止采集和旧队列发送；state_dir 或 SEAL_STATE_DIR 设置状态根。同根/stack 共享 install_id，进程内所有 Client 共享 session，跨进程不同；fork 重置锁/线程/连接。

client.flush(timeout=3.0)->bool：先提交本 Client 快照，捕获 record_id/版本水位，后续调用不扩展水位。只有 ACK 算成功，丢弃/隔离不算。
client.close(timeout=3.0)->bool：是否已停止该 Client 后台资源；不强杀 requests，保留未确认记录，不影响其他 Client。若共享 sender 须引用计数。关闭后 wrapper 仍执行业务但不新增遥测，限频 CLIENT_CLOSED。

## 2. 记录协议

标准 OTLP/HTTP traces protobuf。每个短 span 的 seal.record 为 canonical JSON envelope，seal.schema_version=1。
公开 ReadableSpan 和官方 OTLPSpanExporter；无私有序列化/pickle。
单记录 64 KiB，批次 1 MiB；canonical JSON 键排序、ensure_ascii=False、紧凑分隔、禁止 NaN。
hash 包含业务 envelope，排除 OTel 外壳和 received_at。

固定 envelope 字段：schema_version=1、record_id UUID、kind、occurred_at UTC ISO Z、stack_id、project_id、version、build_id、install_id UUID、process_session_id UUID、feature_id、payload。
身份字段非空，上限 128 字符；metric/tag 字段名 64 字符，tag 字符串 256 字符；results/tags 各最多 32。拒绝未知字段。health feature_id=null，usage/result 必须非空。

跨 Python/JSON/浏览器的整数范围固定为 ±(2^53-1)，计数和序列为该范围内非负整数；数值 tag 的绝对值也不得超出此范围，超大标识应显式用字符串。Metric 浮点值可为任意有限 IEEE-754 数，差值或比例溢出时不可计算，不产生无限百分比。超界采集值保留为无效记录和问题，不截断/舍入为另一条件。

- usage_snapshot payload：day(YYYY-MM-DD)、sequence 正整数、started/succeeded/failed 非负整数、duration_ms_sum 有限非负数、last_called_at UTC。完成数不得大于 started。key=(stack,project,build,install,session,feature,day)。新序列累计不回退；同 key/sequence 异 payload 冲突；旧 sequence 不覆盖新值。开始 UTC 日归桶，跨日结束回写开始日。
- evaluation_result payload：call_id UUID、values 数值字典、metrics 描述字典(label/unit/direction/baseline)、tags 标量字典、comparison_keys 字符串数组、valid bool、issues 字符串数组。缺失/非法/NaN/Inf 不填零，valid=false 保留有效项与问题；成功返回后每次独立记录。
- telemetry_health payload：sequence、queue_records、queue_bytes、dropped_records、quarantined_records、last_error_code(null/固定错误代码)。最新 key=(stack,project,install)，sequence SQLite 事务跨进程递增；掉弃/隔离持久累计，session 仅来源。queue 仅当前 namespace 业务 outbox，不含 health；health 可合并。

同 record_id 异 canonical 内容冲突。所有合法记录整批事务提交，失败整批回滚。

## 3. 本地持久化和确认

首次入口和结果立即尝试 SQLite 事务；累计每 5 秒/1000 次变化检查点；发送每 30 秒/阈值，首次启用唤醒。
载荷预算 50 MiB/7 天；SQLite/WAL 有维护上限；先合并过时快照，再确定性淘汰并计数。
载荷策略按 (stack,project) 持久保存并隔离；同 namespace 冲突策略明确报错，维护 CLI 不覆盖策略。每 stack SQLite 数据库最大 256 MiB，WAL 达 16 MiB 时尝试检查点，无法收缩则停止继续写入并诊断；这是压力门槛，单次事务可暂时超过。只用本地 PID/create_time 验证进程结束后清理累计状态，不将这些本地元数据上传。
并发领取租约及到期恢复，DB busy 有界；遥测失败不替换业务返回/异常。import/off/dev-source 零请求/usage。

ACK 仅当官方 exporter SUCCESS 且公开 requests.Session response hook 验证 HTTP 200、application/x-protobuf、合法 ExportTraceServiceResponse 且无 partial_success。
仅对直达参考接收端承诺事务 ACK；Collector 不能沿用此保证。
禁止自动跟随 HTTP 重定向；3xx 不确认、不向 Location 转发正文或凭据。
partial_success 保留原 ID，诊断并有界重试；400/409/413 原子批次错误有界二分、单条隔离；401/403 暂停 endpoint 并保留；429/5xx/网络未知错误指数退避+jitter。不能只因 FAILURE 判永久错误。
服务端 commit 后 ACK，DB 错误不返 200；OTLP 错误用 google.rpc.Status protobuf。

## 4. HTTP 与查询

create_app(database_path, *, ingest_token=None, query_token=None)。
POST /v1/traces；GET /healthz；GET /api/v1/usage、/api/v1/results、/api/v1/export；GET /、/assets 提供打包静态 Web。
接收端每实例令牌桶 10 请求/秒、突发 64，最多 8 个并发接收；鉴权后、读取 body 前准入，超限返回 OTLP 429 和 Retry-After；不占查询额度。

通用筛选 stack/project/feature/version/from/to。日期仅 YYYY-MM-DD，UTC 整日 [from,to)，默认 [today-6,tomorrow)，最大 366 天。未知参数、非法日期/分页/窗口 422；未知筛选值 200 空集。
results limit 默认 50 上限 200，offset>=0；occurred_at DESC、record_id 稳定排序。查询错误 {error:{code,message,details},request_id}。

usage 响应字段：
- schema_version:1、window:{from,to}
- summary:{deployments,processes,calls,succeeded,failed,success_rate,duration_ms_sum,returning_deployments}
- features:[{stack_id,project_id,feature_id,deployments,processes,calls,succeeded,failed,success_rate,duration_ms_sum}]
- daily:[{date,deployments,processes,calls,succeeded,failed}]
- versions:[{stack_id,project_id,version,calls,processes}]
- projects:[{stack_id,project_id}]
- health:{last_received_at,oldest_reported_at,newest_reported_at,dropped_records,quarantined_records,pending_records}

processes 按(stack,session)去重，deployments 按(stack,install)去重。成功率 succeeded/(succeeded+failed)，无完成为 null。
回访为当前窗与紧邻之前等长窗活跃部署交集，筛选相同。
health 只按 stack/project/install 范围，不随 feature/version；UI 标注“所选项目的最后报告队列状态”，时间范围来自各部署最新报告，无报告为 null。

results 响应 schema_version、window、items(完整 envelope+received_at)、total、limit、offset、metric_catalog。
目录项 stack_id/project_id/feature_id/metric_id/label/unit/direction/baseline/comparison_keys/schema_signature。
目录键前四项+signature。signature 覆盖描述和排序 comparison_keys，不含取值。
跨记录比较要求相同签名、完整且类型敏感的条件取值一致，区分 1/true/"1"。
同记录 baseline 仅两值有效且同单位比较，baseline=0 不算相对百分比，direction 未知不判断好坏。不得按 metric_id 合并异定义。

export kind=usage|results，沿用通用筛选，CSV 防公式注入。
CLI 默认 loopback；非 loopback 必须显式接收与查询鉴权。首次 401 后 UI 可输入 query token，仅存 JS 内存，Authorization Bearer，不进 URL/localStorage/静态包。CSV 用带 header 的 fetch/blob。

## 5. 构建和真实算法

CLI、PEP 517、cibuildwheel 同一后端。标准成功命令 python -m build --wheel；默认 python -m build 因先请求 sdist 而预期失败。
声明式 setuptools src-layout、静态名称/版本、普通包；不支持 backend/hook/editable/namespace 明确失败。
空匹配/越界/链接越界/编译失败/源码泄漏不产生源码回退 wheel，源树不改。
manifest 记录保护模块与产物、配置/工具版本/tag，无绝对路径/凭据。
审计排除受保护 .py/.pyx、生成 C/C++/HTML、字节码/缓存，允许公开 .pyi。

CAGE 来源 D:/Projects/torch_xpu/torch_xpu/optim/cage.py，HEAD 72ce1e4f488b56e79aefbcf15ac8781852830fa4；本地复制仅 .work/，记录 SHA256，不修改上游，不将其源码纳入 SEAL 发行。
主验证从 snnblog Python 3.11 派生，CPU torch；加载 native CAGE.correct，applied>0、参数改变，并与同一原始 Python 源数值对照。
baseline/CAGE 同 seed/初始化/输入/优化器；明确 INT8 oracle，记录真实损失/量化损失/残差，不预设改善。

## 6. 交付验收

- D-A01：SEAL wheel 新环境安装，源码 cwd 外公开 API/CLI；运行时依赖分离，server 含静态资源。
- D-A02：真实 CAGE 来源 hash→编译→安装→native correct 非零→同源对照。
- D-A03：双真实进程/多调用，经实际 HTTP/DB、离线退出恢复、重复/乱序/丢响应。
- D-A04：浏览器计数/筛选/结果/CSV 对照 API，空态/错误/窄屏/键盘/截图。
- D-A05：未知 project/feature/metric 经 HTTP→查询→UI→CSV，不改通用组件，无 CAGE 特判，不误比较。
- D-A06：独立 agent 只凭 Skill/API 在新目录创建小库、埋点、构建、安装、调用/查询/UI 查看，保留真实命令产物；预制 CAGE 脚本不替代。
- D-A07：最终代码审查闭合，A01–A15/D-A01–D-A07 每项映射证据；CI 配置不能冒充执行。

A01 真实 10000 次/进程与 HTTP 查询；A02 真双进程+多 feature；A03 多线程/Client 与关闭隔离；A04 identity/原异常/故障隔离含编译函数；A05 独立进程离线恢复；A06 barrier 控制落盘后/检查点前 kill；A07 同 ID 异内容/同 seq 异内容/回退/乱序/提交丢响应；A08 UTC 午夜/跨日/空闲；A09 无效值/兼容比较；A10 真安装/native；A11 构建失败不复用旧产物；A12 所有入口同规则；A13 只读/满盘/锁/限额/TTL/鉴权/超时；A14 真请求日志验证 off/import；A15 逐目标真执行，只宣称实测平台。
