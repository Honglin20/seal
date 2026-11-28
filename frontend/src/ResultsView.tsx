import { useMemo } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { catalogKey, conditionKey, conditionLabel, formatNumber, formatTime, matchesMetric } from './model';
import type { Results } from './types';
import { Delta, Empty } from './components';

export default function ResultsView({results,onOpen,onPage,selected,condition,onMetric,onCondition}:{results:Results;onOpen:(id:string)=>void;onPage:(offset:number)=>void;selected:string;condition:string;onMetric:(key:string)=>void;onCondition:(key:string)=>void}) {
 const catalog=results.metric_catalog;
 const metric=catalog.find(m=>catalogKey(m)===selected);
 const matched=useMemo(()=>metric?results.items.filter(r=>matchesMetric(r,metric)):results.items,[metric,results.items]);
 const conditions=useMemo(()=>[...new Map(matched.flatMap(r=>{const key=conditionKey(r);return key?[[key,conditionLabel(r)] as const]:[];})).entries()],[matched]);
 const rows=metric&&condition?matched.filter(r=>conditionKey(r)===condition):matched;
 return <section className="panel results-panel"><div className="section-heading"><div><h2>评测记录</h2><p>总计 {formatNumber(results.total)} 条；本页有效 {formatNumber(results.items.filter(r=>r.payload.valid).length)} 条</p></div><span className="badge neutral">每次调用独立保留</span></div>
 {results.total===0?<Empty title="当前窗口没有评测结果">在评测函数声明 results 后，运行算法并刷新。仅计数的埋点不会产生评测结果。</Empty>:<>
 <div className="comparison-filters"><label>查看指标定义<select value={metric?selected:''} onChange={event=>onMetric(event.target.value)}><option value="">全部记录</option>{catalog.map(m=><option key={catalogKey(m)} value={catalogKey(m)}>{m.stack_id} / {m.project_id} / {m.feature_id} / {m.label||m.metric_id} ({m.unit||'无单位'}, {m.schema_signature.slice(0,8)})</option>)}</select></label>
 {metric&&<label>比较条件（本页）<select value={condition} onChange={event=>onCondition(event.target.value)}><option value="">各条件分别展示</option>{condition&&!conditions.some(([key])=>key===condition)&&<option value={condition}>当前条件在本页无记录</option>}{conditions.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>}
 </div>
 <p className="comparison-note">{metric?'只显示同一指标定义的记录。变化来自同次调用的显式基线；不同条件不合并。':'选择指标定义可查看数值与基线变化。未声明方向的指标不判断好坏。'} 本页共 {formatNumber(rows.length)} 条匹配，筛选本页不会改变总记录数。</p>
 {rows.length===0?<Empty title="本页没有匹配的指标记录">更换页码或清除指标条件。</Empty>:<div className="table-scroll" tabIndex={0} aria-label="评测记录表"><table><thead><tr><th>能力 / 项目</th><th>发生时间（UTC）</th>{metric&&<><th className="numeric">{metric.label||metric.metric_id}</th><th>基线变化</th></>}<th>{metric?'比较条件':'结果状态'}</th><th><span className="sr-only">详情</span></th></tr></thead><tbody>{rows.map(record=><tr key={record.record_id}><td><span className="table-identity" translate="no">{record.feature_id}</span><small translate="no">{record.stack_id} / {record.project_id} / {record.version}</small></td><td className="nowrap">{formatTime(record.occurred_at)}</td>{metric&&<><td className="numeric">{formatNumber(record.payload.values[metric.metric_id],7)}<small>{metric.unit}</small></td><td><Delta record={record} metricId={metric.metric_id}/></td></>}<td>{metric?<span className="condition" translate="no">{conditionLabel(record)}</span>:<span className={'badge '+(record.payload.valid?'good':'warn')}>{record.payload.valid?'有效':'数据不完整'}</span>}</td><td><button className="text-button" onClick={()=>onOpen(record.record_id)} aria-label={'查看 '+record.feature_id+' 记录详情'}>详情<ChevronRight size={14} aria-hidden="true"/></button></td></tr>)}</tbody></table></div>}
 <div className="pagination"><span>第 {formatNumber(results.items.length?results.offset+1:0)}–{formatNumber(results.items.length?Math.min(results.offset+results.limit,results.total):0)} 条 / 共 {formatNumber(results.total)} 条</span><div><button className="button" disabled={results.offset===0} onClick={()=>onPage(Math.max(0,results.offset-results.limit))}><ChevronLeft size={16} aria-hidden="true"/>上一页</button><button className="button" disabled={results.offset+results.limit>=results.total} onClick={()=>onPage(results.offset+results.limit)}>下一页<ChevronRight size={16} aria-hidden="true"/></button></div></div>
 </>}
 </section>;
}
