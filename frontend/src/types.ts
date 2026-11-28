export type Scalar = string | number | boolean | null;
export interface Filters { stack:string; project:string; feature:string; version:string; from:string; to:string }
export interface Window { from:string; to:string }
export interface Totals { deployments:number; processes:number; calls:number; succeeded:number; failed:number; success_rate:number|null; duration_ms_sum:number }
export interface Feature extends Totals { stack_id:string; project_id:string; feature_id:string }
export interface Usage {
  schema_version:1; window:Window;
  summary:Totals & { returning_deployments:number };
  features:Feature[];
  daily:Array<{date:string;deployments:number;processes:number;calls:number;succeeded:number;failed:number}>;
  versions:Array<{stack_id:string;project_id:string;version:string;calls:number;processes:number}>;
  projects:Array<{stack_id:string;project_id:string}>;
  health:{last_received_at:string|null;oldest_reported_at:string|null;newest_reported_at:string|null;dropped_records:number;quarantined_records:number;pending_records:number};
}
export interface Metric {label:string|null;unit:string|null;direction:'min'|'max'|null;baseline:string|null}
export interface Evaluation {
  schema_version:1; record_id:string;kind:'evaluation_result';occurred_at:string;received_at:string;
  stack_id:string;project_id:string;version:string;build_id:string;install_id:string;process_session_id:string;feature_id:string;
  payload:{call_id:string;values:Record<string,number>;metrics:Record<string,Metric>;tags:Record<string,Scalar>;comparison_keys:string[];valid:boolean;issues:string[]}
}
export interface CatalogMetric extends Metric {stack_id:string;project_id:string;feature_id:string;metric_id:string;comparison_keys:string[];schema_signature:string}
export interface Results {schema_version:1;window:Window;items:Evaluation[];total:number;limit:number;offset:number;metric_catalog:CatalogMetric[]}
