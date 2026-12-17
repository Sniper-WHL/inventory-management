'use strict';
// Column widths belong to this browser; resizing never rewrites inventory data.
const columnSizing=(()=>{
  const minimum=64,maximum=2400,prefix='inventory.column-widths.v1.';
  const cache=new Map();let drag=null;
  const escape=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const limit=value=>Math.max(minimum,Math.min(maximum,Math.round(value)));
  function saved(key){
    if(!cache.has(key)){
      const widths=Object.create(null);
      try{
        const raw=JSON.parse(localStorage.getItem(prefix+key)||'{}');
        if(raw&&typeof raw==='object'&&!Array.isArray(raw))for(const [name,width] of Object.entries(raw)){
          if(Number.isFinite(width)&&width>=minimum&&width<=maximum)widths[name]=Math.round(width);
        }
      }catch(_){/* Resizing also works when browser storage is unavailable. */}
      cache.set(key,widths);
    }
    return cache.get(key);
  }
  const fallback=name=>({'商品名称':240,'规格':220,'型号':140,'供应商/品牌':220,'供应商':180,'品牌':140,'批号':180,'编码':130,'数量':90,'单位':64,'备注':260}[name]||120);
  function layout(key,headers){
    const sizes=saved(key),fixed=headers.some(name=>sizes[name]);
    const widths=headers.map(name=>sizes[name]||fallback(name));
    return {
      attributes:` class="resizable-table${fixed?' columns-fixed':''}" data-resize-table="${escape(key)}"${fixed?` style="width:${widths.reduce((a,b)=>a+b,0)}px;table-layout:fixed"`:''}`,
      columns:`<colgroup>${headers.map((name,i)=>`<col data-column-key="${escape(name)}"${fixed?` style="width:${widths[i]}px"`:''}>`).join('')}</colgroup>`
    };
  }
  function handle(name){return `<span class="column-resizer" role="separator" tabindex="0" aria-orientation="vertical" aria-label="调整${escape(name)}列宽" aria-valuemin="${minimum}" aria-valuemax="${maximum}" title="拖动调整列宽，双击适应内容"></span>`;}
  const headers=table=>[...table.tHead.rows[0].cells];
  function measure(table){return Object.fromEntries(headers(table).map(th=>[th.dataset.columnKey,limit(th.getBoundingClientRect().width)]));}
  function apply(table,widths){
    const cols=[...table.querySelectorAll('colgroup col')];
    table.classList.add('columns-fixed');table.style.tableLayout='fixed';
    table.style.width=cols.reduce((total,col)=>total+(widths[col.dataset.columnKey]||fallback(col.dataset.columnKey)),0)+'px';
    for(const col of cols)col.style.width=(widths[col.dataset.columnKey]||fallback(col.dataset.columnKey))+'px';
    for(const th of headers(table))th.querySelector('.column-resizer')?.setAttribute('aria-valuenow',widths[th.dataset.columnKey]||fallback(th.dataset.columnKey));
  }
  function remember(table,widths){
    const key=table.dataset.resizeTable,sizes=saved(key);Object.assign(sizes,widths);
    try{localStorage.setItem(prefix+key,JSON.stringify(sizes));}catch(_){}
    viewState.invalidate();
  }
  function target(event){
    const grip=event.target.closest?.('.column-resizer');
    if(!grip)return null;
    return {grip,table:grip.closest('table'),name:grip.closest('th').dataset.columnKey};
  }
  function finish(commit=true){
    if(!drag)return;const current=drag;drag=null;
    if(commit)remember(current.table,current.widths);
    else if(Object.keys(current.before).length)apply(current.table,current.before);
    else{
      current.table.classList.remove('columns-fixed');current.table.style.removeProperty('width');current.table.style.removeProperty('table-layout');
      for(const col of current.table.querySelectorAll('colgroup col'))col.style.removeProperty('width');
    }
    document.body.classList.remove('resizing-columns');viewState.invalidate();
    try{current.grip.releasePointerCapture(current.pointer);}catch(_){}
  }
  document.addEventListener('pointerdown',event=>{
    const found=target(event);if(!found||event.button!==0||drag)return;
    event.preventDefault();event.stopPropagation();viewState.invalidate();
    const widths=measure(found.table);
    drag={...found,pointer:event.pointerId,start:event.clientX,width:widths[found.name],widths,before:{...saved(found.table.dataset.resizeTable)}};
    apply(found.table,widths);document.body.classList.add('resizing-columns');
    try{found.grip.setPointerCapture(event.pointerId);}catch(_){}
  });
  window.addEventListener('pointermove',event=>{
    if(!drag||event.pointerId!==drag.pointer)return;
    drag.widths[drag.name]=limit(drag.width+event.clientX-drag.start);apply(drag.table,drag.widths);
  });
  window.addEventListener('pointerup',event=>{if(drag&&event.pointerId===drag.pointer)finish();});
  window.addEventListener('pointercancel',event=>{if(drag&&event.pointerId===drag.pointer)finish(false);});
  document.addEventListener('lostpointercapture',()=>finish());
  window.addEventListener('blur',()=>finish());
  document.addEventListener('click',event=>{if(target(event)){event.preventDefault();event.stopPropagation();}},true);
  function fit(table,name){
    const cells=headers(table),index=cells.findIndex(th=>th.dataset.columnKey===name);
    const context=document.createElement('canvas').getContext('2d');if(!context)return;
    let width=minimum;
    for(const row of table.rows){
      const cell=row.cells[index];if(!cell||cell.colSpan!==1)continue;
      const style=getComputedStyle(cell);context.font=style.font;
      const content=Math.max(...cell.textContent.split('\n').map(line=>context.measureText(line).width));
      width=Math.max(width,content+parseFloat(style.paddingLeft)+parseFloat(style.paddingRight)+2);
    }
    const widths=measure(table);widths[name]=limit(width);apply(table,widths);remember(table,widths);
  }
  document.addEventListener('dblclick',event=>{const found=target(event);if(!found)return;event.preventDefault();fit(found.table,found.name);});
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&drag){event.preventDefault();finish(false);return;}
    const found=target(event);if(!found)return;
    if(event.key==='Enter'){event.preventDefault();fit(found.table,found.name);return;}
    if(!['ArrowLeft','ArrowRight'].includes(event.key))return;
    event.preventDefault();const widths=measure(found.table);
    widths[found.name]=limit(widths[found.name]+(event.key==='ArrowRight'?1:-1)*(event.shiftKey?40:10));
    apply(found.table,widths);remember(found.table,widths);
  });
  document.addEventListener('focusin',event=>{const found=target(event);if(found)found.grip.setAttribute('aria-valuenow',Math.round(found.grip.closest('th').getBoundingClientRect().width));});
  return {layout,handle};
})();
