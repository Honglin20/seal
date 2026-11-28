import { useEffect, useMemo, useState } from 'react';
import { Activity, ArrowUpRight, BarChart3, RefreshCw, ShieldCheck, SlidersHorizontal } from 'lucide-react';
import { ApiError, downloadCsv, fetchData } from './api';
import { defaultFilters, formatTime, readFilters, windowError } from './model';
import type { Filters, Results, Usage } from './types';
import { Empty, ExportButton, FeatureTable, FilterForm, Health, RecordDialog, RecordList, Stats, Trend, Versions } from './components';
import ResultsView from './ResultsView';

export default function App() {
 const [search,setSearch]=useState(window.location.search);
 const params=useMemo(()=>new URLSearchParams(search),[search]);
 const filters=useMemo(()=>readFilters(params),[params]);
 const filterKey=JSON.stringify(filters);
 const tab=params.get('tab')==='results'?'results':'usage';
 const rawOffset=Number(params.get('offset')??0);const offset=Number.isSafeInteger(rawOffset)&&rawOffset>=0?rawOffset:0;
 const [data,setData]=useState<{usage:Usage;results:Results}|null>(null);
 const [loading,setLoading]=useState(true);const [error,setError]=useState<Error|null>(null);
 const [token,setToken]=useState('');const [refresh,setRefresh]=useState(0);const [updated,setUpdated]=useState<string|null>(null);
 const [exporting,setExporting]=useState(false);const [notice,setNotice]=useState('');const [showFilters,setShowFilters]=useState(true);
 function href(patch:Record<string,string|null>) {const next=new URLSearchParams(params);Object.entries(patch).forEach(([k,v])=>v===null||v===''?next.delete(k):next.set(k,v));return '?'+next.toString();}
 function navigate(patch:Record<string,string|null>) {const next=href(patch);window.history.pushState(null,'',next);setSearch(window.location.search);}
 useEffect(()=>{const update=()=>setSearch(window.location.search);window.addEventListener('popstate',update);return()=>window.removeEventListener('popstate',update);},[]);
 useEffect(()=>{
  const controller=new AbortController();setLoading(true);setError(null);setNotice('');setData(null);
  const invalid=windowError(filters);
  if(invalid){setError(new Error(invalid));setLoading(false);return()=>controller.abort();}
  fetchData(filters,offset,token,controller.signal).then(result=>{if(!controller.signal.aborted){setData(result);setUpdated(new Date().toISOString());}})
   .catch(cause=>{if(!controller.signal.aborted)setError(cause instanceof Error?cause:new Error('无法连接服务，请确认接收服务正在运行。'));})
   .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
  return()=>controller.abort();
 },[filterKey,offset,token,refresh]);
 useEffect(()=>{const timer=setInterval(()=>{if(document.visibilityState==='visible'&&!document.querySelector('dialog[open]'))setRefresh(v=>v+1);},30000);return()=>clearInterval(timer);},[]);
 async function exportCsv(kind:'usage'|'results') {
  setExporting(true);setNotice('');
  try{await downloadCsv(kind,filters,token);setNotice('CSV 已导出，使用当前筛选范围。');}
  catch(cause){setError(cause instanceof Error?cause:new Error('导出失败，请重试。'));}
  finally{setExporting(false);}
 }
 const record=data?.results.items.find(r=>r.record_id===params.get('record'))??null;
 return <div className="app-shell"><a className="skip-link" href="#main">跳转到主要内容</a>
 <aside className="sidebar"><a className="brand" href="./" aria-label="SEAL 首页"><img src="/seal.svg" width="35" height="35" alt=""/><span translate="no">SEAL</span></a><p className="workspace-label">软件栈分析</p>
 <nav aria-label="主导航"><a href={href({tab:null,record:null,offset:null})} aria-current={tab==='usage'?'page':undefined} onClick={event=>{if(!event.ctrlKey&&!event.metaKey){event.preventDefault();navigate({tab:null,record:null,offset:null});}}}><BarChart3 size={18} aria-hidden="true"/>使用概览</a><a href={href({tab:'results',record:null})} aria-current={tab==='results'?'page':undefined} onClick={event=>{if(!event.ctrlKey&&!event.metaKey){event.preventDefault();navigate({tab:'results',record:null});}}}><Activity size={18} aria-hidden="true"/>评测结果</a></nav>
 <div className="sidebar-foot"><ShieldCheck size={18} aria-hidden="true"/><div>观察真实使用<small>进程统计与结果记录</small></div></div></aside>
 <main id="main"><header className="page-header"><div><div className="breadcrumb">SEAL <span>/</span> 分析</div><h1>{tab==='usage'?'使用概览':'评测结果'}</h1><p>{tab==='usage'?'了解软件栈的采用情况，追踪能力使用与运行结果。':'查看每次评测的指标、条件与原始记录。'}</p></div><div className="header-actions"><span className="updated" aria-live="polite">{loading?'正在获取数据…':updated?'更新于 '+formatTime(updated)+' UTC':'尚未获取数据'}</span><button className="button" onClick={()=>setRefresh(v=>v+1)} disabled={loading}><RefreshCw size={15} className={loading?'spinning':''} aria-hidden="true"/>刷新</button></div></header>
 <div className="filter-toolbar"><button className="text-button" aria-expanded={showFilters} aria-controls="filter-form" onClick={()=>setShowFilters(v=>!v)}><SlidersHorizontal size={15} aria-hidden="true"/>筛选范围</button><div><span>UTC 整日区间 · 结束日不含</span><button className="text-button" onClick={()=>navigate({...defaultFilters(),offset:null,record:null,metric:null,condition:null})}>重置</button></div></div>
 {showFilters&&<div id="filter-form"><FilterForm key={filterKey} filters={filters} usage={data?.usage??null} onApply={next=>navigate({...next,offset:null,record:null,metric:null,condition:null})}/></div>}
 {notice&&<p className="notice success" role="status">{notice}</p>}
 {error&&<section className="notice error" role="alert"><strong>{error instanceof ApiError&&error.status===401?'查询需要授权':'无法完成请求'}</strong><p>{error.message==='Failed to fetch'?'无法连接服务，请确认接收服务地址及网络连接后重试。':error.message}</p>{error instanceof ApiError&&error.status===401?<form className="auth-form" onSubmit={event=>{event.preventDefault();const form=event.currentTarget;const value=String(new FormData(form).get('token')??'').trim();if(value){setToken(value);setRefresh(v=>v+1);form.reset();}}}><label>查询令牌<input name="token" type="password" required autoComplete="off" spellCheck={false}/></label><button className="button primary">使用令牌查询</button><small>仅保存在当前页面内存，关闭页面即清除。</small></form>:<button className="button" onClick={()=>setRefresh(v=>v+1)}>重新请求</button>}</section>}
 {loading&&<div className="loading-state" role="status"><div className="skeleton summary-skeleton"/><div className="skeleton chart-skeleton"/><span>正在读取接收服务中的数据…</span></div>}
 {!loading&&data&&<>
 {tab==='usage'?<><Stats usage={data.usage}/><div className="view-toolbar"><span>当前窗口 {data.usage.window.from} 至 {data.usage.window.to}（不含）</span><ExportButton kind="usage" busy={exporting} onExport={exportCsv}/></div><Trend usage={data.usage}/><div className="overview-columns"><FeatureTable usage={data.usage} onSelect={row=>navigate({stack:row.stack_id,project:row.project_id,feature:row.feature_id,offset:null,record:null})}/><section className="panel recent"><div className="section-heading"><div><h2>最近评测</h2><p>当前窗口中的独立结果</p></div><a className="text-link" href={href({tab:'results',offset:null,record:null})} onClick={event=>{if(!event.ctrlKey&&!event.metaKey){event.preventDefault();navigate({tab:'results',offset:null,record:null});}}}>全部<ArrowUpRight size={14} aria-hidden="true"/></a></div>{data.results.items.length?<RecordList items={data.results.items.slice(0,5)} onOpen={id=>navigate({record:id})}/>:<Empty title="尚无评测结果">结果埋点上报后会显示在这里。</Empty>}</section></div><Versions usage={data.usage} onSelect={row=>navigate({stack:row.stack_id,project:row.project_id,version:row.version,offset:null,record:null,metric:null,condition:null})}/><Health usage={data.usage}/></>:<><div className="view-toolbar"><span>当前窗口 {data.results.window.from} 至 {data.results.window.to}（不含）</span><ExportButton kind="results" busy={exporting} onExport={exportCsv}/></div><ResultsView results={data.results} selected={params.get("metric")??""} condition={params.get("condition")??""} onMetric={key=>navigate({metric:key,condition:null})} onCondition={key=>navigate({condition:key})} onOpen={id=>navigate({record:id})} onPage={next=>navigate({offset:String(next),record:null,condition:null})}/></>}
 </>}
 <footer className="page-footer"><span>统计来自已上报记录；离线、关闭采集和记录丢失会影响覆盖范围。</span>{token&&<button className="text-button" onClick={()=>setToken('')}>清除查询令牌</button>}</footer>
 <RecordDialog record={record} onClose={()=>navigate({record:null})}/>
 </main></div>;
}
