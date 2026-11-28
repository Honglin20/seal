import { chromium, expect } from '@playwright/test';
import { mkdir, writeFile, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
const base=process.env.SEAL_WEB_URL||'http://127.0.0.1:4318';
const out=resolve('../artifacts/frontend');await mkdir(out,{recursive:true});
const browser=await chromium.launch({headless:true,channel:process.env.SEAL_BROWSER_CHANNEL||(process.platform==='win32'?'chrome':undefined)});
const page=await browser.newPage({viewport:{width:1440,height:1050}});
const errors=[];page.on('pageerror',error=>errors.push(error.message));
const evidence={base,at:new Date().toISOString(),checks:[]};
const number=value=>new Intl.NumberFormat('zh-CN',{maximumFractionDigits:0}).format(value);
try{
 const response=page.waitForResponse(r=>r.url().includes('/api/v1/usage')&&r.ok());await page.goto(base);
 const usage=await(await response).json();
 await expect(page.getByTestId('calls')).toHaveText(number(usage.summary.calls));
 await expect(page.getByTestId('processes')).toHaveText(number(usage.summary.processes));
 await expect(page.getByRole('heading',{name:'使用概览'})).toBeVisible();
 expect(await page.locator('img').evaluateAll(images=>images.every(image=>image.complete&&image.naturalWidth>0))).toBe(true);
 evidence.summary=usage.summary;evidence.checks.push('visible statistics equal actual HTTP response');
 if(usage.features.length){
  const visible=await page.locator('[aria-label="能力使用明细"] tbody tr').evaluateAll(rows=>rows.map(row=>[...row.querySelectorAll('td')].map(cell=>cell.textContent)));
  for(const feature of usage.features){const row=visible.find(cells=>cells[0].includes(feature.feature_id)&&cells[0].includes(feature.project_id)&&cells[0].includes(feature.stack_id));expect(row).toBeTruthy();expect(row[1]).toBe(number(feature.processes));expect(row[2]).toBe(number(feature.calls));}
  evidence.checks.push('each capability process/call count equals actual HTTP response');
 }
 await page.screenshot({path:resolve(out,'overview-desktop.png'),fullPage:true});
 await page.keyboard.press('Tab');await expect(page.getByRole('link',{name:'跳转到主要内容'})).toBeFocused();
 evidence.checks.push('keyboard skip link focus');
 await page.getByRole('link',{name:'评测结果',exact:true}).click();
 await expect(page.getByRole('heading',{name:'评测结果',exact:true})).toBeVisible();
 const results=await(await page.request.get(base+'/api/v1/results')).json();
 if(results.total){
  const detail=page.getByRole('button',{name:/查看 .* 记录详情/}).first();await detail.click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByRole('heading',{name:'指标与同次调用的基线'})).toBeVisible();
  await page.screenshot({path:resolve(out,'result-detail.png'),fullPage:true});
  await page.keyboard.press('Escape');await expect(page.getByRole('dialog')).not.toBeVisible();
  evidence.checks.push('actual evaluation detail and keyboard Escape');
  const metric=results.metric_catalog.find(m=>m.baseline&&m.unit&&results.items.some(r=>r.payload.metrics[m.metric_id]));
  if(metric){
   const key=JSON.stringify([metric.stack_id,metric.project_id,metric.feature_id,metric.metric_id,metric.schema_signature]);
   await page.getByLabel('查看指标定义').selectOption(key);
   expect(new URL(page.url()).searchParams.get('metric')).toBe(key);
   const first=results.items.find(r=>r.stack_id===metric.stack_id&&r.project_id===metric.project_id&&r.feature_id===metric.feature_id&&r.payload.metrics[metric.metric_id]);
   const after=first.payload.values[metric.metric_id],before=first.payload.values[metric.baseline];
   const percentage=before===0?'百分比不可计算':new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:1}).format((after-before)/Math.abs(before));
   await expect(page.getByRole('table').locator('tbody tr').first()).toContainText(percentage);
   const conditions=await page.getByLabel('比较条件（本页）').locator('option').evaluateAll(options=>options.map(o=>o.value).filter(Boolean));
   if(conditions.length){await page.getByLabel('比较条件（本页）').selectOption(conditions[0]);expect(new URL(page.url()).searchParams.get('condition')).toBe(conditions[0]);}
   evidence.comparison={metric:metric.metric_id,before,after,displayed_relative:percentage,condition_groups:conditions.length};
   evidence.checks.push('metric definition and typed condition selection in URL; baseline change equals actual record');
  }
 }else{await expect(page.getByRole('heading',{name:'当前窗口没有评测结果'})).toBeVisible();evidence.checks.push('real empty results state');}
 await page.screenshot({path:resolve(out,'results-desktop.png'),fullPage:true});
 if(results.total){const downloadPromise=page.waitForEvent('download');await page.getByRole('button',{name:'导出 CSV'}).click();const download=await downloadPromise;await download.saveAs(resolve(out,'results.csv'));const csv=await readFile(resolve(out,'results.csv'),'utf8');expect(csv).toContain(results.items[0].record_id);evidence.checks.push('actual results CSV contains record ID');}
 await page.getByRole('link',{name:'使用概览',exact:true}).click();
 await page.locator('input[name="project"]').fill('unmatched-frontend-check-'+Date.now());
 const unknownResponse=page.waitForResponse(r=>r.url().includes('/api/v1/usage')&&r.ok());
 await page.getByRole('button',{name:'应用筛选'}).click();const unknown=await(await unknownResponse).json();
 expect(unknown.summary.calls).toBe(0);await expect(page.getByTestId('calls')).toHaveText('0');
 await expect(page.getByRole('heading',{name:'当前窗口还没有调用'})).toBeVisible();
 expect(new URL(page.url()).searchParams.get('project')).toMatch(/^unmatched-frontend-check-/);
 evidence.checks.push('unknown project filter: real empty HTTP response, URL state and UI');
 const downloadPromise=page.waitForEvent('download');await page.getByRole('button',{name:'导出 CSV'}).click();
 const download=await downloadPromise;const csvPath=resolve(out,'filtered-usage.csv');await download.saveAs(csvPath);
 const csv=await readFile(csvPath,'utf8');expect(csv.length).toBeGreaterThan(0);
 evidence.checks.push('actual filtered CSV download');evidence.csv_bytes=Buffer.byteLength(csv);
 const resetResponse=page.waitForResponse(r=>r.url().includes('/api/v1/usage')&&r.ok());
 await page.getByRole('button',{name:'重置',exact:true}).click();await resetResponse;await expect(page.getByTestId('calls')).toBeVisible();
 await page.setViewportSize({width:390,height:844});await page.screenshot({path:resolve(out,'overview-mobile.png'),fullPage:true});
 const geometry=await page.evaluate(()=>({viewport:window.innerWidth,page:document.documentElement.scrollWidth}));
 expect(geometry.page).toBeLessThanOrEqual(geometry.viewport);evidence.mobile=geometry;evidence.checks.push('390px mobile layout has no page overflow');
 expect(errors).toEqual([]);evidence.checks.push('no browser uncaught exceptions');
 await writeFile(resolve(out,'evidence.json'),JSON.stringify(evidence,null,2));console.log(JSON.stringify(evidence,null,2));
}finally{await browser.close();}
