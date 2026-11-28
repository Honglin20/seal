import { Activity, ArrowDownToLine, ChevronRight, CircleHelp, X } from 'lucide-react';
import { useEffect, useRef } from 'react';
import type { Evaluation, Feature, Filters, Usage } from './types';
import { compare, conditionLabel, formatNumber, formatPercent, formatTime, windowError } from './model';

export function Empty({title,children}:{title:string;children:React.ReactNode}) {
 return <div className="empty"><Activity size={27} aria-hidden="true"/><h3>{title}</h3><p>{children}</p></div>;
}
export function FilterForm({filters,usage,onApply}:{filters:Filters;usage:Usage|null;onApply:(filters:Filters)=>void}) {
 const errorRef=useRef<HTMLParagraphElement>(null);
 return <form className="filters" onSubmit={event=>{
   event.preventDefault();const values=Object.fromEntries(new FormData(event.currentTarget)) as unknown as Filters;
   const error=windowError(values); if(error&&errorRef.current){errorRef.current.textContent=error;errorRef.current.focus();return;}
   if(errorRef.current)errorRef.current.textContent='';onApply(values);
 }}>
   <label>软件栈<input name="stack" list="stacks" defaultValue={filters.stack} placeholder="全部软件栈…" autoComplete="off" spellCheck={false}/></label>
   <datalist id="stacks">{[...new Set(usage?.projects.map(p=>p.stack_id))].map(p=><option key={p} value={p}/>)}</datalist>
   <label>项目<input name="project" list="projects" defaultValue={filters.project} placeholder="全部项目…" autoComplete="off" spellCheck={false}/></label>
   <datalist id="projects">{[...new Set(usage?.projects.map(p=>p.project_id))].map(p=><option key={p} value={p}/>)}</datalist>
   <label>能力<input name="feature" list="features" defaultValue={filters.feature} placeholder="全部能力…" autoComplete="off" spellCheck={false}/></label>
   <datalist id="features">{[...new Set(usage?.features.map(p=>p.feature_id))].map(p=><option key={p} value={p}/>)}</datalist>
   <label>版本<input name="version" list="versions" defaultValue={filters.version} placeholder="全部版本…" autoComplete="off" spellCheck={false}/></label>
   <datalist id="versions">{[...new Set(usage?.versions.map(p=>p.version))].map(p=><option key={p} value={p}/>)}</datalist>
   <label>开始日期<input name="from" type="date" required defaultValue={filters.from} autoComplete="off"/></label>
   <label>结束日期（不含）<input name="to" type="date" required defaultValue={filters.to} autoComplete="off"/></label>
   <button className="button primary" type="submit">应用筛选</button>
   <p ref={errorRef} className="form-error" tabIndex={-1} role="alert"/>
 </form>;
}
export function Stats({usage}:{usage:Usage}) {
 const {summary:s}=usage;
 const stats=[['使用进程',formatNumber(s.processes),'同一软件栈内按进程去重','processes'],
 ['调用次数',formatNumber(s.calls),'每次实际进入能力入口','calls'],
 ['活跃部署标识',formatNumber(s.deployments),'随机标识，不等同于人数','deployments'],
 ['完成成功率',formatPercent(s.success_rate),formatNumber(s.succeeded)+' 成功 / '+formatNumber(s.failed)+' 失败','success-rate']];
 return <section className="stats" aria-label="使用统计">{stats.map(([label,value,hint,id])=><div className="stat" key={id}><span>{label}</span><strong data-testid={id}>{value}</strong><small>{hint}</small></div>)}</section>;
}
export function Trend({usage}:{usage:Usage}) {
 const byDay=new Map(usage.daily.map(row=>[row.date,row]));
 const days:Array<{date:string;calls:number;processes:number}>=[];for(let date=Date.parse(usage.window.from);date<Date.parse(usage.window.to);date+=86400000) {
   const id=new Date(date).toISOString().slice(0,10);days.push({date:id,calls:byDay.get(id)?.calls??0,processes:byDay.get(id)?.processes??0});
 }
 const max=Math.max(1,...days.map(r=>r.calls));const bar=680/Math.max(1,days.length);const marks=[...new Set([0,Math.floor((days.length-1)/2),days.length-1])];
 return <section className="panel trend"><div className="section-heading"><div><h2>调用趋势</h2><p>按调用开始日统计，UTC 自然日</p></div><span className="legend"><i/>调用次数</span></div>
 {usage.summary.calls===0?<Empty title="当前窗口还没有调用">调整筛选，或运行已接入 SEAL 的算法后刷新。</Empty>:<>
 <svg className="trend-chart" viewBox="0 0 760 220" role="img" aria-label={'每日调用次数，当前窗口共 '+formatNumber(usage.summary.calls)+' 次'}>
 {[0,.5,1].map(v=><g key={v}><line x1="55" y1={175-v*140} x2="735" y2={175-v*140} stroke="#e5eaf1" strokeDasharray="3 5"/><text x="43" y={179-v*140} textAnchor="end" className="chart-label">{formatNumber(max*v)}</text></g>)}
 {days.map((day,index)=><g key={day.date}><title>{day.date+'：'+formatNumber(day.calls)+' 次调用，'+formatNumber(day.processes)+' 个进程'}</title><rect x={55+index*bar+bar*.17} y={175-day.calls/max*140} width={Math.max(1,bar*.66)} height={day.calls/max*140} rx={Math.min(3,bar*.15)} fill="#2553c7" opacity={index===days.length-1?1:.72}/></g>)}
 {marks.map(index=>days[index]&&<text key={index} x={55+(index+.5)*bar} y="204" textAnchor="middle" className="chart-label">{formatTime(days[index].date,true)}</text>)}
 </svg>
 <details className="chart-data"><summary>查看每日数据表</summary><div className="table-scroll" tabIndex={0} aria-label="每日数据表"><table><thead><tr><th>日期（UTC）</th><th className="numeric">调用</th><th className="numeric">进程</th></tr></thead><tbody>{days.map(r=><tr key={r.date}><td>{r.date}</td><td className="numeric">{formatNumber(r.calls)}</td><td className="numeric">{formatNumber(r.processes)}</td></tr>)}</tbody></table></div></details>
 </>}</section>;
}
export function FeatureTable({usage,onSelect}:{usage:Usage;onSelect:(f:Feature)=>void}) {
 const rows=[...usage.features].sort((a,b)=>b.calls-a.calls);
 return <section className="panel"><div className="section-heading"><div><h2>能力使用</h2><p>进程数分别去重，不能相加为软件栈总数</p></div><span className="count">{formatNumber(rows.length)} 项</span></div>
 {rows.length===0?<Empty title="没有匹配的能力">清除能力或版本筛选后重试。</Empty>:<div className="table-scroll" tabIndex={0} aria-label="能力使用明细"><table><thead><tr><th>能力 / 项目</th><th className="numeric">进程</th><th className="numeric">调用</th><th className="numeric">成功率</th></tr></thead><tbody>{rows.map(row=><tr key={JSON.stringify([row.stack_id,row.project_id,row.feature_id])}><td><button className="text-button feature-link" onClick={()=>onSelect(row)}><span translate="no">{row.feature_id}</span><ChevronRight size={14} aria-hidden="true"/></button><small translate="no">{row.stack_id} / {row.project_id}</small></td><td className="numeric">{formatNumber(row.processes)}</td><td className="numeric"><span>{formatNumber(row.calls)}</span><span className="share-track"><i style={{width:(row.calls/Math.max(1,usage.summary.calls)*100)+'%'}}/></span></td><td className="numeric">{formatPercent(row.success_rate)}</td></tr>)}</tbody></table></div>}
 </section>;
}
export function Health({usage}:{usage:Usage}) {
 const h=usage.health;const reported=!!h.newest_reported_at;
 return <section className="health panel"><div className="section-heading"><div><h2>采集状态</h2><p>所选项目的最后报告队列状态；不受能力或版本筛选影响</p></div><span className={'badge '+(reported?'neutral':'muted')}>{reported?'已收到报告':'尚无报告'}</span></div>
 <div className="health-stats"><span>待发送 <b>{reported?formatNumber(h.pending_records):'—'}</b></span><span>已丢弃 <b>{reported?formatNumber(h.dropped_records):'—'}</b></span><span>已隔离 <b>{reported?formatNumber(h.quarantined_records):'—'}</b></span><span>回访部署 <b>{formatNumber(usage.summary.returning_deployments)}</b></span></div>
 <p className="health-note"><CircleHelp size={14} aria-hidden="true"/>报告范围：{formatTime(h.oldest_reported_at)} — {formatTime(h.newest_reported_at)} UTC。非实时在线或积压状态。回访按前一个等长窗口比较。</p>
 </section>;
}
export function Versions({usage,onSelect}:{usage:Usage;onSelect:(row:Usage['versions'][number])=>void}) {
 if(!usage.versions.length)return null;
 return <section className="panel versions"><details><summary>发行版本分布 <span>{formatNumber(usage.versions.length)} 个版本记录</span></summary><div className="table-scroll" tabIndex={0} aria-label="发行版本分布"><table><thead><tr><th>项目 / 软件栈</th><th>版本</th><th className="numeric">使用进程</th><th className="numeric">调用次数</th></tr></thead><tbody>{usage.versions.map(row=><tr key={JSON.stringify([row.stack_id,row.project_id,row.version])}><td translate="no">{row.project_id}<small>{row.stack_id}</small></td><td><button className="text-button" onClick={()=>onSelect(row)} translate="no">{row.version}</button></td><td className="numeric">{formatNumber(row.processes)}</td><td className="numeric">{formatNumber(row.calls)}</td></tr>)}</tbody></table></div></details></section>;
}
export function RecordList({items,onOpen}:{items:Evaluation[];onOpen:(id:string)=>void}) {
 return <div className="record-list">{items.map(record=><button className="record-row" key={record.record_id} onClick={()=>onOpen(record.record_id)}>
 <span className={'record-indicator '+(record.payload.valid?'valid':'invalid')}/><span className="record-main"><strong translate="no">{record.feature_id}</strong><small translate="no">{record.project_id} / {record.version}</small></span><span className="record-time">{formatTime(record.occurred_at)}<small>{record.payload.valid?'有效结果':'数据不完整'}</small></span><ChevronRight size={15} aria-hidden="true"/>
 </button>)}</div>;
}
const outcomes={improved:'改善',worsened:'变差',unchanged:'无变化',unknown:'仅显示变化'};
export function Delta({record,metricId}:{record:Evaluation;metricId:string}) {
 const value=compare(record,metricId);if(!value)return <span className="subtle">不可比较</span>;
 return <span className={'delta '+value.outcome}>{value.relative===null?'百分比不可计算':formatPercent(value.relative)}<small>{outcomes[value.outcome]}</small></span>;
}
export function RecordDialog({record,onClose}:{record:Evaluation|null;onClose:()=>void}) {
 const ref=useRef<HTMLDialogElement>(null);
 useEffect(()=>{if(record&&!ref.current?.open)ref.current?.showModal();if(!record&&ref.current?.open)ref.current.close();},[record]);
 return <dialog ref={ref} className="record-dialog" onCancel={event=>{event.preventDefault();onClose();}} aria-labelledby="record-title">
 {record&&<><div className="dialog-heading"><div><span className="subtle">评测记录</span><h2 id="record-title" translate="no">{record.feature_id}</h2><p>{formatTime(record.occurred_at)} UTC</p></div><button className="icon-button" onClick={onClose} aria-label="关闭记录详情"><X size={20} aria-hidden="true"/></button></div>
 <div className="dialog-content"><div className="detail-meta"><span>项目 <b translate="no">{record.project_id}</b></span><span>版本 <b translate="no">{record.version}</b></span><span>状态 <b>{record.payload.valid?'有效':'数据不完整'}</b></span></div>
 {!record.payload.valid&&<div className="notice warning"><strong>此记录不参与效果比较</strong><ul>{record.payload.issues.map((issue,i)=><li key={i}>{issue}</li>)}</ul></div>}
 <h3>指标与同次调用的基线</h3><div className="table-scroll" tabIndex={0} aria-label="记录指标"><table><thead><tr><th>指标</th><th className="numeric">数值</th><th>变化</th></tr></thead><tbody>{Object.entries(record.payload.metrics).map(([id,metric])=><tr key={id}><td><span translate="no">{metric.label||id}</span><small>{metric.unit||'未声明单位'}{metric.baseline?' / 基线 '+metric.baseline:''}</small></td><td className="numeric">{formatNumber(record.payload.values[id],7)}</td><td>{metric.baseline?<Delta record={record} metricId={id}/>:<span className="subtle">—</span>}</td></tr>)}</tbody></table></div>
 <h3>比较条件</h3><p className="condition" translate="no">{conditionLabel(record)}</p>
 <h3>已声明标签</h3><dl className="tags">{Object.entries(record.payload.tags).map(([key,value])=><div key={key}><dt translate="no">{key}</dt><dd translate="no">{JSON.stringify(value)} <small>({value===null?'null':typeof value})</small></dd></div>)}</dl>
 <details><summary>查看可追溯标识与原始记录</summary><pre translate="no">{JSON.stringify(record,null,2)}</pre></details></div></>}
 </dialog>;
}
export function ExportButton({kind,busy,onExport}:{kind:'usage'|'results';busy:boolean;onExport:(kind:'usage'|'results')=>void}) {
 return <button className="button" onClick={()=>onExport(kind)} disabled={busy}><ArrowDownToLine size={15} aria-hidden="true"/>{busy?'导出中…':'导出 CSV'}</button>;
}
