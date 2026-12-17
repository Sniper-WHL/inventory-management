'use strict';
// Update a screen without replacing its scroll containers, controls or unchanged rows.
const viewState=(()=>{
  let serial=0,screen='',lastActivity=0,pointerHeld=false;
  const noteActivity=()=>{lastActivity=Date.now();};
  for(const name of ['wheel','scroll','keydown','input','touchmove'])document.addEventListener(name,noteActivity,{passive:true,capture:true});
  document.addEventListener('pointerdown',()=>{pointerHeld=true;noteActivity();},{passive:true,capture:true});
  for(const name of ['pointerup','pointercancel'])window.addEventListener(name,()=>{pointerHeld=false;noteActivity();},{passive:true,capture:true});
  window.addEventListener('blur',()=>{pointerHeld=false;});
  function busy(){return pointerHeld||Date.now()-lastActivity<800||document.activeElement?.matches('input,select,textarea,[contenteditable="true"]');}
  function key(node){
    if(node.nodeType!==1)return '';
    return node.id?'id:'+node.id:node.hasAttribute('data-row')?'row:'+node.dataset.row:
      node.hasAttribute('data-view-row')?'item:'+node.dataset.viewRow:
      node.hasAttribute('data-action')?'action:'+node.dataset.action+':'+node.dataset.id:'';
  }
  function patch(old,next){
    if(old.nodeType!==1){if(old.nodeValue!==next.nodeValue)old.nodeValue=next.nodeValue;return;}
    for(const attr of [...old.attributes])if(!next.hasAttribute(attr.name))old.removeAttribute(attr.name);
    for(const attr of next.attributes)if(old.getAttribute(attr.name)!==attr.value)old.setAttribute(attr.name,attr.value);
    reconcile(old,[...next.childNodes]);
    if(old.matches('input:not([type="file"]),textarea,select')){
      if(old.value!==next.value)old.value=next.value;
      if(old.matches('input[type="checkbox"],input[type="radio"]')&&old.checked!==next.checked)old.checked=next.checked;
    }
  }
  function reconcile(parent,nodes){
    const existing=[...parent.childNodes],used=new Set(),keyed=new Map(existing.map(n=>[key(n),n]).filter(([k])=>k));
    let cursor=parent.firstChild;
    for(const next of nodes){
      const id=key(next);
      let old=id?keyed.get(id):existing.find(n=>!used.has(n)&&!key(n)&&n.nodeType===next.nodeType&&n.nodeName===next.nodeName);
      if(old&&used.has(old))old=null;
      if(old&&(old.nodeType!==next.nodeType||old.nodeName!==next.nodeName))old=null;
      if(old){used.add(old);if(old!==cursor)parent.insertBefore(old,cursor);patch(old,next);}
      else {old=next.cloneNode(true);parent.insertBefore(old,cursor);}
      cursor=old.nextSibling;
    }
    for(const old of existing)if(!used.has(old)&&old.parentNode===parent)old.remove();
  }
  function defaultValue(el){
    if(el.matches('select'))return [...el.options].find(o=>o.defaultSelected)?.value||el.options[0]?.value||'';
    return el.defaultValue;
  }
  function update(root,html,{preserve=true,resetScroll=false,resetDrafts=false}={}){
    const template=document.createElement('template');template.innerHTML=html;
    if(!preserve){root.replaceChildren(template.content);return;}
    if(!resetDrafts){
      // Keep unsubmitted searches and a typed backup path, including after focus leaves them.
      for(const next of template.content.querySelectorAll('input[id]:not([type="file"]),textarea[id],select[id]')){
        const old=root.querySelector('#'+CSS.escape(next.id));if(!old)continue;
        if(defaultValue(old)===defaultValue(next)&&old.value!==defaultValue(old))next.value=old.value;
        if(next.matches('[type="checkbox"],[type="radio"]')&&old.defaultChecked===next.defaultChecked)next.checked=old.checked;
      }
    }
    const page={x:window.scrollX,y:window.scrollY};
    const scrolls=[root,...root.querySelectorAll('.table-wrap')].map(el=>{
      const rect=el.getBoundingClientRect(),head=el.querySelector('thead')?.getBoundingClientRect().height||0;
      const anchor=el.scrollTop>0?[...el.querySelectorAll('tbody tr[data-row],tbody tr[data-view-row]')].find(r=>r.getBoundingClientRect().bottom>rect.top+head+1):null;
      return {el,top:el.scrollTop,left:el.scrollLeft,anchor,offset:anchor?anchor.getBoundingClientRect().top-rect.top:0};
    });
    reconcile(root,[...template.content.childNodes]);
    for(const s of scrolls){
      if(!s.el.isConnected)continue;
      let top=resetScroll?0:s.top;
      if(!resetScroll&&s.anchor?.isConnected)top=s.el.scrollTop+s.anchor.getBoundingClientRect().top-s.el.getBoundingClientRect().top-s.offset;
      if(s.el.scrollTop!==top)s.el.scrollTop=top;
      if(s.el.scrollLeft!==s.left)s.el.scrollLeft=s.left;
    }
    if(window.scrollX!==page.x||window.scrollY!==page.y)window.scrollTo(page.x,page.y);
  }
  return {
    busy,update,
    begin(context,options={}){return {serial:++serial,context,...options};},
    current(ticket,context){return ticket.serial===serial&&ticket.context===context;},
    revision(){return serial;},
    invalidate(){serial++;},
    reset(){serial++;screen='';},
    commit(ticket,context,html){
      if(!this.current(ticket,context)||ticket.automatic&&busy())return false;
      const root=document.querySelector('#content');
      update(root,html,{preserve:screen===context,resetScroll:ticket.resetScroll,resetDrafts:ticket.resetDrafts});screen=context;return true;
    }
  };
})();
