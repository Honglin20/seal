import { apiParams } from './model';
import type { Filters, Results, Usage } from './types';

export class ApiError extends Error {constructor(public status:number,message:string){super(message);this.name='ApiError';}}
async function checked(response:Response):Promise<Response> {
  if(response.ok) return response;
  let detail=''; try{const body=await response.json();detail=body.error?.message??'';}catch{ /* Non-JSON proxy errors still retain status. */ }
  throw new ApiError(response.status,response.status===401?'需要查询凭据。请输入查询令牌后重试。':detail||'请求失败（HTTP '+response.status+'），请检查服务后重试。');
}
function headers(token:string):HeadersInit {return token?{Authorization:'Bearer '+token}:{};}
export async function fetchData(filters:Filters,offset:number,token:string,signal:AbortSignal):Promise<{usage:Usage;results:Results}> {
  const query=apiParams(filters); const resultsQuery=new URLSearchParams(query); resultsQuery.set('limit','50');resultsQuery.set('offset',String(offset));
  const get=async<T,>(path:string):Promise<T>=>{
    const response=await checked(await fetch(path,{headers:headers(token),signal:AbortSignal.any([signal,AbortSignal.timeout(15000)]),cache:'no-store'}));
    const body=await response.json(); if(body.schema_version!==1) throw new ApiError(0,'服务返回不兼容的数据版本，请检查服务与界面版本。'); return body as T;
  };
  const [usage,results]=await Promise.all([get<Usage>('/api/v1/usage?'+query),get<Results>('/api/v1/results?'+resultsQuery)]);
  return {usage,results};
}
export async function downloadCsv(kind:'usage'|'results',filters:Filters,token:string):Promise<void> {
  const query=apiParams(filters);query.set('kind',kind);
  const response=await checked(await fetch('/api/v1/export?'+query,{headers:headers(token),signal:AbortSignal.timeout(30000),cache:'no-store'}));
  const url=URL.createObjectURL(await response.blob());
  const a=document.createElement('a');a.href=url;a.download='seal-'+kind+'-'+filters.from+'.csv';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
