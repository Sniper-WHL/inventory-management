'use strict';
const dashboardSeries=[['inbound','入库','#2869e8'],['outbound','出库','#b67a1f'],['adjustment','盘点','#14857a']];
let dashboardDay='';
const attentionColumnNames=['商品名称','供应商/品牌','事项','所属仓库','库位','批号','说明','操作'];
function attentionColumnSettings(){columnOrder.open('attention',attentionColumnNames,attentionColumnNames,()=>{viewState.invalidate();viewState.update($('#dashboard-attention'),attentionMarkup());});}
const dashboardNumber=value=>Number(value).toLocaleString('zh-CN',{maximumFractionDigits:3});
const reportValue=(report,value)=>report.quantity_mode?value/1000:value;

function activitySummary(report){
  return dashboardSeries.map(([key,label,color])=>{
    const value=report.series.reduce((total,day)=>total+day[key],0),amount=reportValue(report,value);
    const name=report.quantity_mode?(key==='adjustment'?'盘点净调整':'累计'+label):label+'记录';
    const text=(report.quantity_mode&&key==='adjustment'&&amount>0?'+':'')+dashboardNumber(amount);
    return `<div class="activity-total" data-summary="${key}"><span class="activity-total-label"><i style="background:${color}"></i>${name}</span><div><strong>${text}</strong><span>${esc(report.unit)}</span></div><small>${report.quantity_mode?`${report.record_totals[key]} 条记录`:'按登记记录统计'}</small></div>`;
  }).join('');
}

function activityDayText(day,report){
  return day.day+'　'+dashboardSeries.map(([key,label])=>{
    const value=reportValue(report,day[key]),prefix=report.quantity_mode&&key==='adjustment'&&value>0?'+':'';
    return (report.quantity_mode&&key==='adjustment'?'盘点净调整':label)+' '+prefix+dashboardNumber(value)+' '+report.unit;
  }).join('　');
}

function activityScale(report){
  const values=report.series.flatMap(day=>dashboardSeries.map(([key])=>reportValue(report,day[key])));
  const low=Math.min(0,...values),high=Math.max(0,...values);
  const raw=(high-low||1)/4,power=10**Math.floor(Math.log10(raw));
  let step=[1,2,5,10].find(n=>n*power>=raw)*power;
  step=Math.max(report.quantity_mode?0.001:1,step);
  return {min:Math.floor(low/step)*step,max:Math.max(step,Math.ceil(high/step)*step),step};
}

function dailyBarChart(report){
  if(!Object.values(report.record_totals).some(count=>count>0))return '<div class="activity-empty">该时段暂无入出库或盘点记录</div>';
  const scale=activityScale(report),w=Math.max(760,report.days*18+80),h=240,left=58,right=12,top=16,bottom=32;
  const plot=w-left-right,step=plot/report.series.length,bar=Math.max(2,Math.min(14,(step-5)/3));
  const y=value=>top+(scale.max-value)*(h-top-bottom)/(scale.max-scale.min),baseline=y(0);
  let grid='';
  for(let i=0;i<=Math.round((scale.max-scale.min)/scale.step);i++){
    const value=scale.min+i*scale.step;
    grid+=`<line x1="${left}" x2="${w-right}" y1="${y(value)}" y2="${y(value)}" stroke="${Math.abs(value)<scale.step/100?'#b5c4d5':'#e8edf4'}"/><text x="${left-9}" y="${y(value)+4}" text-anchor="end" fill="#64758a" font-size="12">${esc(dashboardNumber(value))}</text>`;
  }
  const tickEvery=Math.max(1,Math.ceil(report.days/7));
  const bars=report.series.map((day,i)=>{
    const center=left+step*(i+.5),description=activityDayText(day,report);
    const values=dashboardSeries.map(([key,label,color],j)=>{
      const value=reportValue(report,day[key]);if(!value)return '';
      const x=center+(j-1)*bar-bar/2,height=Math.max(1,Math.abs(y(value)-baseline));
      return `<rect x="${x}" y="${Math.min(y(value),baseline)}" width="${Math.max(1,bar-1)}" height="${height}" rx="1" fill="${color}"/>${report.days<=7?`<text x="${x+bar/2}" y="${value>=0?y(value)-5:y(value)+13}" text-anchor="middle" fill="${color}" font-size="11">${esc(dashboardNumber(value))}</text>`:''}`;
    }).join('');
    const tick=i%tickEvery===0||i===report.days-1?`<text x="${center}" y="${h-10}" text-anchor="middle" fill="#64758a" font-size="12">${day.day.slice(5)}</text>`:'';
    return `<g id="activity-day-${day.day}" class="activity-day" tabindex="0" role="img" aria-label="${esc(description)}" data-chart-day="${day.day}" data-chart-detail="${esc(description)}"><title>${esc(description)}</title><rect class="activity-day-hit" x="${left+i*step}" y="${top}" width="${step}" height="${h-top-bottom}" fill="transparent"/>${values}${tick}</g>`;
  }).join('');
  return `<div class="activity-plot"><svg viewBox="0 0 ${w} ${h}" style="min-width:${report.days>31?w:600}px" aria-label="每日入库、出库和盘点柱状图">${grid}${bars}</svg></div>`;
}

function dashboardPositions(){
  return state.positions.filter(p=>p.amount>0&&(!filters.pid||p.product_id===Number(filters.pid))&&(!filters.warehouse||p.warehouse===filters.warehouse));
}
function inventoryBreakdown(report){
  let rows,unit;
  if(filters.chart==='purposes'){
    rows=report.purposes.map(p=>({label:p.reason,value:reportValue(report,p.value),color:'#2869e8'})).sort((a,b)=>b.value-a.value);
    unit=report.unit;
  }else{
    const counts={'已过期':0,'临期':0,'未临期':0,'未填到期日期':0};
    for(const p of dashboardPositions())counts[p.is_expired?'已过期':p.is_near?'临期':p.expiry?'未临期':'未填到期日期']++;
    const colors=['#b84d5b','#b67a1f','#14857a','#94a3b8'];
    rows=Object.entries(counts).map(([label,value],i)=>({label,value,color:colors[i]}));unit='批次';
  }
  const total=rows.reduce((sum,r)=>sum+r.value,0);
  if(!total)return `<div class="activity-empty">${filters.chart==='purposes'?'该时段暂无出库记录':'当前范围没有在库批次'}</div>`;
  return `<div class="breakdown-list">${rows.map(r=>`<div class="breakdown-item"><div><span>${esc(r.label)}</span><span><strong>${dashboardNumber(r.value)}</strong> ${esc(unit)}<small>${Math.round(r.value/total*100)}%</small></span></div><div class="breakdown-track"><span style="width:${r.value/total*100}%;background:${r.color}"></span></div></div>`).join('')}</div>`;
}
function dashboardAttention(){
  return state.attention.filter(r=>(!filters.pid||r.product_id===Number(filters.pid))&&(!filters.warehouse||r.warehouse===filters.warehouse));
}
function attentionMatches(row,filter){
  const reasons=row.reasons||[row.type];
  return filter==='all'||filter==='expiry'&&reasons.some(r=>r==='已过期'||r==='临期')||filter==='low'&&row.type==='库存不足'||filter==='unqualified'&&row.warehouse==='不合格品仓库';
}
function attentionMarkup(){
  const all=dashboardAttention(),rows=all.filter(r=>attentionMatches(r,filters.attention));
  const choices=[['all','全部'],['expiry','过期 / 临期'],['low','库存不足'],['unqualified','不合格品']];
  const buttons=choices.map(([id,label])=>`<button type="button" data-action="attention-filter" data-id="${id}" class="${filters.attention===id?'active':''}" aria-pressed="${filters.attention===id}">${label}<span>${all.filter(r=>attentionMatches(r,id)).length}</span></button>`).join('');
  const columns=columnOrder.plan('attention',attentionColumnNames);
  return `<div class="attention-filters">${buttons}</div><div id="attention-table">${table(columns.headers,rows.map(r=>{
    const values=[`<td class="wrap">${esc(r.name)}</td>`,`<td>${esc(supplierBrand(r)||'—')}</td>`,`<td class="attention-reasons">${(r.reasons||[r.type]).map(reason=>`<span class="stock-alert ${reason==='已过期'?'stock-alert-danger':'stock-alert-warning'}">${esc(reason)}</span>`).join('')}</td>`,...[r.warehouse||'全部仓库',r.location||(r.position_id?'—':'全部库位'),r.lot||'—'].map(v=>`<td>${esc(v)}</td>`),`<td class="wrap">${esc(r.detail)}</td>`,`<td>${action('detail','查看',r.product_id,'quiet')}</td>`];
    return `<tr data-view-row="attention-${r.product_id}-${r.position_id||0}" class="${r.type==='已过期'?'expired':r.type==='临期'?'near':''}">${columns.indices.map(i=>values[i]).join('')}</tr>`;
  }),all.length?'当前分类没有待处理事项':'当前没有待处理事项')}</div>`;
}

async function renderDashboard(viewOptions={}){
  const ticket=beginView(viewOptions);
  const params=new URLSearchParams({days:filters.days,product_id:filters.pid,warehouse:filters.warehouse});
  const report=await api('report?'+params);if(!viewCurrent(ticket))return;
  const products=[['','全部商品'],...state.products.map(p=>[p.id,productLabel(p)+(p.archived?'（已停用）':'')])];
  const chosen=report.series.find(day=>day.day===dashboardDay)||report.series.at(-1);
  const legend=dashboardSeries.map(([,label,color])=>`<span><i style="background:${color}"></i>${label}</span>`).join('');
  commitView(ticket,`<div class="dashboard-toolbar"><div><h3>库存看板</h3><small>${report.start} 至 ${report.end} · ${report.quantity_mode?'数量单位：'+esc(report.unit):'全部商品按记录条数统计'}</small></div>${isAdmin()?action('export-trend','导出趋势 CSV',null,'quiet'):''}</div>
  <div class="filters dashboard-filters"><label>商品<select id="report-product">${options(products,filters.pid)}</select></label><label>仓库<select id="report-warehouse">${options([['','全部仓库'],...warehouseNames],filters.warehouse)}</select></label><label>时间<select id="report-days">${options([[7,'近 7 天'],[30,'近 30 天'],[90,'近 90 天']],filters.days)}</select></label>${action('report-refresh','刷新分析')}</div>
  <div class="activity-totals">${activitySummary(report)}</div>
  <div class="dashboard-charts" ${filters.collapsed?'hidden':''}><section class="chart-card activity-card"><div class="dashboard-chart-heading"><h3>每日出入库</h3><small>${report.quantity_mode?'盘点显示净增减':'单位：条'}</small></div><div class="activity-legend">${legend}</div>${dailyBarChart(report)}<div id="activity-readout" class="activity-readout" aria-live="polite">${esc(activityDayText(chosen,report))}</div><small class="chart-interaction-hint">指向或点击柱形，查看当天数据</small></section>
  <section class="chart-card breakdown-card"><div class="chart-tabs"><button data-action="chart" data-id="purposes" class="${filters.chart==='purposes'?'active':''}">出库用途</button><button data-action="chart" data-id="expiry" class="${filters.chart==='expiry'?'active':''}">当前库存效期</button></div>${inventoryBreakdown(report)}</section></div>
  <div class="section-title dashboard-attention-title"><div><h3>待处理事项</h3><small>按当前库存显示</small></div><div class="attention-table-tools">${action('column-order','调整列顺序','attention')}${action('collapse',filters.collapsed?'展开图表':'收起图表',null,'quiet')}</div></div><div id="dashboard-attention">${attentionMarkup()}</div>`);
}

for(const eventName of ['pointerover','focusin','click'])document.addEventListener(eventName,event=>{
  const day=event.target.closest?.('[data-chart-day]');if(!day)return;
  dashboardDay=day.dataset.chartDay;
  const readout=$('#activity-readout');if(readout)readout.textContent=day.dataset.chartDetail;
});
