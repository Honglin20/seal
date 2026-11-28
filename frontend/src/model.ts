import type { CatalogMetric, Evaluation, Filters, Metric, Scalar } from './types';

export const formatNumber = (value:number|null|undefined, digits=0):string => {
  if(value == null || !Number.isFinite(value)) return '—';
  if(digits>0&&value!==0&&Math.abs(value)<Math.pow(10,-digits)) return new Intl.NumberFormat('zh-CN',{notation:'scientific',maximumSignificantDigits:6}).format(value);
  return new Intl.NumberFormat('zh-CN',{maximumFractionDigits:digits}).format(value);
};
export const formatPercent = (value:number|null):string => value == null || !Number.isFinite(value) ? '—' : new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:1}).format(value);
export function formatTime(value:string|null, dateOnly=false):string {
  if (!value) return '尚未报告';
  const parsed = new Date(value); if (!Number.isFinite(parsed.getTime())) return '无效日期';
  return new Intl.DateTimeFormat('zh-CN',{timeZone:'UTC',month:'2-digit',day:'2-digit',...(dateOnly?{}:{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false})}).format(parsed);
}
export function defaultFilters(now = new Date()):Filters {
  const today = Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),now.getUTCDate());
  const iso = (delta:number)=>new Date(today+delta*86400000).toISOString().slice(0,10);
  return {stack:'',project:'',feature:'',version:'',from:iso(-6),to:iso(1)};
}
export function readFilters(params:URLSearchParams):Filters {
  const defaults=defaultFilters();
  return Object.fromEntries(Object.entries(defaults).map(([key,value])=>[key,params.get(key)??value])) as unknown as Filters;
}
export function apiParams(filters:Filters):URLSearchParams {
  return new URLSearchParams(Object.entries(filters).filter(([,v])=>v !== ''));
}
export function windowError(filters:Filters):string|null {
  const {from,to}=filters;
  const valid=(x:string)=>/^\d{4}-\d{2}-\d{2}$/.test(x)&&Number.isFinite(Date.parse(x))&&new Date(x).toISOString().slice(0,10)===x;
  if(!valid(from)||!valid(to)) return '请输入有效的起止日期。';
  const days=(Date.parse(to)-Date.parse(from))/86400000;
  if(days<=0) return '结束日期需晚于开始日期；结束日不包含在窗口内。';
  if(days>366) return '一次最多查询 366 天，请缩短日期范围。';
  return null;
}
export function metricIdentity(metric:Metric, keys:string[]):string {
  return JSON.stringify([metric.label??null,metric.unit??null,metric.direction??null,metric.baseline??null,[...keys].sort()]);
}
export function catalogKey(metric:CatalogMetric):string {
  return JSON.stringify([metric.stack_id,metric.project_id,metric.feature_id,metric.metric_id,metric.schema_signature]);
}
export function typedValue(value:Scalar):string { return JSON.stringify([value===null?'null':typeof value,value]); }
export function conditionKey(record:Evaluation):string|null {
  const {comparison_keys:keys,tags}=record.payload;
  if(!keys.length || keys.some(key=>!Object.hasOwn(tags,key)||tags[key]===null||(typeof tags[key]==='number'&&(!Number.isFinite(tags[key])||(Number.isInteger(tags[key])&&!Number.isSafeInteger(tags[key])))))) return null;
  return JSON.stringify([...keys].sort().map(key=>[key,typedValue(tags[key])]));
}
export function matchesMetric(record:Evaluation, metric:CatalogMetric):boolean {
  if(!Object.hasOwn(record.payload.metrics, metric.metric_id)) return false;
  const definition=record.payload.metrics[metric.metric_id];
  return record.stack_id===metric.stack_id&&record.project_id===metric.project_id&&record.feature_id===metric.feature_id&&!!definition&&
    metricIdentity(definition,record.payload.comparison_keys)===metricIdentity(metric,metric.comparison_keys);
}
export interface Comparison {before:number;after:number;delta:number;relative:number|null;outcome:'improved'|'worsened'|'unchanged'|'unknown'}
export function compare(record:Evaluation, metricId:string):Comparison|null {
  const {metrics,values,valid}=record.payload; const metric=metrics[metricId];
  if(!valid||!metric?.baseline) return null;
  const baseline=metrics[metric.baseline]; const before=values[metric.baseline], after=values[metricId];
  if(!baseline||!metric.unit||baseline.unit!==metric.unit||!Number.isFinite(before)||!Number.isFinite(after)) return null;
  const delta=after-before;
  if(!Number.isFinite(delta)) return null;
  const relative=before===0?null:delta/Math.abs(before);
  return {before,after,delta,relative:relative!==null&&Number.isFinite(relative)?relative:null,outcome:!metric.direction?'unknown':delta===0?'unchanged':(metric.direction==='min'?delta<0:delta>0)?'improved':'worsened'};
}
export function conditionLabel(record:Evaluation):string {
  if(!record.payload.comparison_keys.length) return '未声明比较条件';
  return [...record.payload.comparison_keys].sort().map(key=>key+'='+JSON.stringify(record.payload.tags[key])+' ('+(record.payload.tags[key]===null?'null':typeof record.payload.tags[key])+')').join(' / ');
}
