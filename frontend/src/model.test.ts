import { describe, it, expect } from 'vitest';
import { compare, conditionKey, defaultFilters, formatNumber, matchesMetric, windowError } from './model';
import type { CatalogMetric, Evaluation } from './types';
const metric={label:'Loss',unit:'loss',direction:'min' as const,baseline:'before'};
function record():Evaluation{return {
 schema_version:1,record_id:'result',kind:'evaluation_result',occurred_at:'2026-01-01T00:00:00Z',received_at:'2026-01-01T00:00:01Z',
 stack_id:'stack',project_id:'project',feature_id:'feature',version:'1',build_id:'build',install_id:'install',process_session_id:'process',
 payload:{call_id:'call',values:{before:2,after:1},metrics:{before:{...metric,baseline:null},after:{...metric}},tags:{seed:1},comparison_keys:['seed'],valid:true,issues:[]}
};}
describe('metric comparisons protect meaning',()=>{
 it('does not round tiny finite measurements to a fabricated zero',()=>{
  expect(formatNumber(1.234e-12,7)).not.toBe('0');expect(formatNumber(0,7)).toBe('0');
 });
 it('compares only explicit same-record compatible baseline',()=>{
  const r=record();expect(compare(r,'after')).toEqual({before:2,after:1,delta:-1,relative:-.5,outcome:'improved'});
  expect(compare(r,'before')).toBeNull();r.payload.metrics.before.unit='seconds';expect(compare(r,'after')).toBeNull();
 });
 it('does not fabricate percentages, direction or invalid values',()=>{
  const r=record();r.payload.values.before=0;expect(compare(r,'after')?.relative).toBeNull();
  r.payload.metrics.after.direction=null;expect(compare(r,'after')?.outcome).toBe('unknown');
  r.payload.valid=false;expect(compare(r,'after')).toBeNull();
  r.payload.valid=true;r.payload.values.after=NaN;expect(compare(r,'after')).toBeNull();
 });
 it('does not treat absent units as compatible',()=>{
  const r=record();r.payload.metrics.before.unit=null;r.payload.metrics.after.unit=null;expect(compare(r,'after')).toBeNull();
 });
 it('does not invent a finite change from overflow or group unsafe decoded integers',()=>{
  const r=record();r.payload.values.before=-1e308;r.payload.values.after=1e308;expect(compare(r,'after')).toBeNull();
  r.payload.values.before=1e-320;r.payload.values.after=1;expect(compare(r,'after')?.relative).toBeNull();
  const decoded=JSON.parse('{"seed":9007199254740993}');r.payload.tags=decoded;expect(conditionKey(r)).toBeNull();
  r.payload.tags={seed:null};expect(conditionKey(r)).toBeNull();
 });
 it('only matches own metric fields when a metric name is also an object prototype name',()=>{
  const r=record();const catalog:CatalogMetric={label:null,unit:null,direction:null,baseline:null,stack_id:'stack',project_id:'project',feature_id:'feature',metric_id:'toString',comparison_keys:['seed'],schema_signature:'signature'};
  expect(matchesMetric(r,catalog)).toBe(false);
  Object.defineProperty(r.payload.metrics,'toString',{value:{label:null,unit:null,direction:null,baseline:null},enumerable:true});
  expect(matchesMetric(r,catalog)).toBe(true);
 });
 it('keeps bool, number and string conditions separate; rejects missing conditions',()=>{
  const r=record();const n=conditionKey(r);r.payload.tags.seed=true;const b=conditionKey(r);
  r.payload.tags.seed='1';const s=conditionKey(r);expect(new Set([n,b,s]).size).toBe(3);
  delete r.payload.tags.seed;expect(conditionKey(r)).toBeNull();
  r.payload.comparison_keys=[];expect(conditionKey(r)).toBeNull();
 });
 it('separates same-name metrics by namespace and complete definition',()=>{
  const r=record();const catalog:CatalogMetric={...metric,stack_id:'stack',project_id:'project',feature_id:'feature',metric_id:'after',comparison_keys:['seed'],schema_signature:'signature'};
  expect(matchesMetric(r,catalog)).toBe(true);
  expect(matchesMetric(r,{...catalog,stack_id:'other'})).toBe(false);
  expect(matchesMetric(r,{...catalog,unit:'ms'})).toBe(false);
  expect(matchesMetric(r,{...catalog,comparison_keys:['dataset']})).toBe(false);
 });
});
describe('UTC date window',()=>{
 it('defaults to today plus six preceding days regardless of local timezone',()=>{
  expect(defaultFilters(new Date('2026-11-28T23:59:59Z'))).toMatchObject({from:'2026-11-22',to:'2026-11-29'});
 });
 it('rejects invalid, reversed and overlong dates',()=>{
  const f=defaultFilters(new Date('2026-11-28'));
  expect(windowError(f)).toBeNull();expect(windowError({...f,to:f.from})).not.toBeNull();
  expect(windowError({...f,from:'2026-02-30'})).not.toBeNull();
  expect(windowError({...f,from:'2025-01-01'})).not.toBeNull();
  expect(windowError({...f,from:'2026-11-22T12:00:00Z'})).not.toBeNull();
 });
});
