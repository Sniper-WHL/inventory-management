'use strict';
// Display preferences stay in this browser. They never change inventory records.
const columnOrder=(()=>{
  const prefix='inventory.column-order.v1.',cache=new Map(),definitions=new Map();let draft=null,pointerDrag=null;
  function normalize(order,catalog){
    const known=new Set(catalog),seen=new Set();
    return [...(Array.isArray(order)?order:[]),...catalog].filter(name=>known.has(name)&&!seen.has(name)&&seen.add(name));
  }
  function read(key){
    if(!cache.has(key)){
      let value=[];try{value=JSON.parse(localStorage.getItem(prefix+key)||'[]');}catch(_){}
      cache.set(key,Array.isArray(value)?value:[]);
    }
    return cache.get(key);
  }
  function plan(key,headers,catalog=headers){
    const ordered=normalize(read(key),catalog).filter(name=>headers.includes(name));
    return {headers:ordered,indices:ordered.map(name=>headers.indexOf(name))};
  }
  function save(key,order,catalog){
    const value=normalize(order,catalog);cache.set(key,value);
    try{localStorage.setItem(prefix+key,JSON.stringify(value));return true;}catch(_){return false;}
  }
  function register(key,headers){definitions.set(key,[...headers]);}
  function reorderRows(rows,indices){
    if(!rows.length||indices.every((value,index)=>value===index))return rows;
    const template=document.createElement('template');template.innerHTML='<table><tbody>'+rows.join('')+'</tbody></table>';
    return [...template.content.querySelector('tbody').rows].map(row=>{
      const cells=[...row.cells];
      if(cells.length!==indices.length||cells.some(cell=>cell.colSpan!==1))throw new Error('表格列数不一致，请刷新页面。');
      for(const index of indices)row.append(cells[index]);return row.outerHTML;
    });
  }
  function applyToTables(key){
    for(const table of document.querySelectorAll('table[data-order-table]')){
      if(table.dataset.orderTable!==key)continue;
      const headers=[...table.tHead.rows[0].cells],names=headers.map(cell=>cell.dataset.columnKey),layout=plan(key,names,definitions.get(key));
      const scroller=table.closest('.table-wrap'),top=scroller?.scrollTop,left=scroller?.scrollLeft;
      for(const row of table.rows){
        const cells=[...row.cells];if(cells.length!==names.length||cells.some(cell=>cell.colSpan!==1))continue;
        for(const index of layout.indices)row.append(cells[index]);
      }
      const cols=[...table.querySelectorAll('colgroup col')];
      if(cols.length===names.length)for(const index of layout.indices)table.querySelector('colgroup').append(cols[index]);
      if(scroller){scroller.scrollTop=top;scroller.scrollLeft=left;}
    }
  }
  function openTable(key){
    const catalog=definitions.get(key);if(!catalog)throw new Error('请重新打开表格后再调整。');
    open(key,catalog,catalog,()=>applyToTables(key));
  }
  function editor(){
    const list=document.querySelector('#column-order-list');if(!draft||!list)return;
    const top=list.scrollTop,names=draft.names.filter(name=>draft.visible.includes(name));
    list.innerHTML=names.map((name,index)=>`<li class="column-order-item" tabindex="-1" data-column-name="${esc(name)}"><span class="column-order-grip" aria-hidden="true">⋮⋮</span><span>${esc(name)}</span><div class="row-actions"><button type="button" data-action="column-up" data-id="${esc(name)}" aria-label="上移${esc(name)}" ${index===0?'disabled':''}>上移</button><button type="button" data-action="column-down" data-id="${esc(name)}" aria-label="下移${esc(name)}" ${index===names.length-1?'disabled':''}>下移</button></div></li>`).join('');
    list.scrollTop=top;
  }
  function move(name,target){
    if(!draft||!draft.visible.includes(name)||!draft.visible.includes(target)||name===target)return;
    const from=draft.names.indexOf(name),to=draft.names.indexOf(target);
    draft.names.splice(from,1);draft.names.splice(to,0,name);editor();
  }
  function step(name,direction){
    if(!draft)return;
    const names=draft.names.filter(n=>draft.visible.includes(n)),index=names.indexOf(name),target=names[index+direction];
    if(index<0||!target)return;move(name,target);
    const row=[...document.querySelectorAll('.column-order-item')].find(el=>el.dataset.columnName===name);row?.focus({preventScroll:true});
  }
  function reset(){if(draft){draft.names=[...draft.catalog];editor();}}
  function cancel(){
    finishPointer(false);draft=null;const dialog=document.querySelector('#column-order-dialog');if(dialog.open)dialog.close();
  }
  function commit(){
    if(!draft)return;
    const current=draft,persisted=save(current.key,current.names,current.catalog);cancel();
    viewState.invalidate();current.onSaved();notice(persisted?'列顺序已保存。':'列顺序已调整；当前浏览器无法保存设置，关闭页面后需重新设置。');
  }
  function open(key,catalog,visible,onSaved){
    draft={key,catalog:[...catalog],visible:[...visible],names:normalize(read(key),catalog),onSaved};
    const dialog=document.querySelector('#column-order-dialog');editor();if(!dialog.open)dialog.showModal();
  }
  document.addEventListener('submit',event=>{if(event.target.id==='column-order-form'){event.preventDefault();commit();}});
  document.addEventListener('cancel',event=>{if(event.target.id==='column-order-dialog'){event.preventDefault();cancel();}},true);
  document.addEventListener('pointerdown',event=>{
    const grip=event.target.closest?.('.column-order-grip');if(!grip||!draft||event.button!==0)return;
    event.preventDefault();const row=grip.closest('.column-order-item');
    pointerDrag={name:row.dataset.columnName,target:'',grip,pointer:event.pointerId,x:event.clientX,y:event.clientY};
    row.classList.add('dragging');try{grip.setPointerCapture(event.pointerId);}catch(_){}
  });
  document.addEventListener('pointermove',event=>{
    if(!pointerDrag||event.pointerId!==pointerDrag.pointer||Math.hypot(event.clientX-pointerDrag.x,event.clientY-pointerDrag.y)<4)return;
    event.preventDefault();const list=document.querySelector('#column-order-list');if(!list)return;
    const rect=list.getBoundingClientRect();
    if(event.clientY<rect.top+18)list.scrollTop-=16;else if(event.clientY>rect.bottom-18)list.scrollTop+=16;
    const row=document.elementFromPoint(event.clientX,event.clientY)?.closest('.column-order-item');
    pointerDrag.target=row?.dataset.columnName||'';
    document.querySelectorAll('.column-order-item').forEach(item=>item.classList.toggle('column-drop-target',item===row&&item.dataset.columnName!==pointerDrag.name));
  });
  function finishPointer(commit){
    if(!pointerDrag)return;const current=pointerDrag;pointerDrag=null;
    document.querySelectorAll('.column-order-item').forEach(row=>row.classList.remove('dragging','column-drop-target'));
    try{current.grip.releasePointerCapture(current.pointer);}catch(_){}
    if(commit&&current.target)move(current.name,current.target);
  }
  document.addEventListener('pointerup',event=>{if(pointerDrag&&event.pointerId===pointerDrag.pointer)finishPointer(true);});
  document.addEventListener('pointercancel',()=>finishPointer(false));
  document.addEventListener('lostpointercapture',()=>finishPointer(false));
  return {plan,open,openTable,register,reorderRows,step,reset,cancel,commit};
})();
