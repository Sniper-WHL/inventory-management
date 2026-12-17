'use strict';
const warehouseNames=['合格品仓库','样品仓库','不合格品仓库'],dispositionNames=['待处理','待退供应商','待报废'];
let activeWarehouse=warehouseNames[0],warehouseDisposition='',customerRows=[],customerSearch='',shipmentSearch='',shipmentPage=1,disposalPage=1;
let shippingRows=0,selectedShipmentCustomer='';
let shipmentPreview=null;
const stockColumnNames=['商品名称','供应商/品牌','型号','规格','数量','单位','库位','批号','状态','处理属性','生产日期','有效期','到期日期','备注'];
const stockVisibleColumns=()=>stockColumnNames.filter(name=>name!=='处理属性'||activeWarehouse===warehouseNames[2]);
function stockColumnSettings(){columnOrder.open('stock',stockColumnNames,stockVisibleColumns(),()=>renderStock());}
const localDate=()=>{const d=new Date();return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;};
const customerLabel=c=>`${c.code} · ${c.name}`;
function warehouseRows(){
  const q=filters.stock.toLowerCase();
  return state.positions.filter(p=>p.warehouse===activeWarehouse&&(filters.zero||p.amount!==0)&&(!filters.status||p.status===filters.status)&&
    (!warehouseDisposition||p.disposition===warehouseDisposition)&&[p.name,p.model,p.specification,p.supplier,p.brand,p.lot,p.location,p.origin,p.receipt_note].join(' ').toLowerCase().includes(q));
}
function renderWarehouseStock(viewOptions={}){
  const ticket=beginView(viewOptions);
  const bad=activeWarehouse===warehouseNames[2];
  commitView(ticket,`<div class="warehouse-tabs">${warehouseNames.map(w=>`<button data-action="warehouse" data-id="${esc(w)}" class="${w===activeWarehouse?'active':''}">${esc(w)}</button>`).join('')}</div>
  <div class="toolbar"><h3>库存明细</h3>${canWrite()?action('receipt','入库')+(bad?'':action('shipment-new','发货开单'))+action('issue',bad?'报废 / 退供应商':'其他出库')+(bad?action('transfer-sample','划转到样品库'):'')+action('transfer','仓库划转')+action('count','盘点调整'):''}<span class="spacer"></span>${action('column-order','调整列顺序','stock')}${bad?action('disposals','处理记录'):''}${isAdmin()?action('export-stock','导出全部库存'):''}</div>
  <div class="filters"><input type="search" id="stock-search" placeholder="搜索商品 / 型号 / 批号 / 库位" value="${esc(filters.stock)}"><select id="stock-status">${options([['','全部状态'],...Object.entries(stockStatusNames)],filters.status)}</select>${bad?`<select id="stock-disposition">${options(['',...dispositionNames].map(v=>[v,v||'全部处理属性']),warehouseDisposition)}</select>`:''}<label class="check"><input id="stock-zero" type="checkbox" ${filters.zero?'checked':''}>显示零库存</label>${action('clear-stock','清除筛选',null,'quiet')}</div><div id="stock-table">${warehouseTableMarkup()}</div>`);
}
function renderWarehouseTable(){
  viewState.invalidate();viewState.update($('#stock-table'),warehouseTableMarkup(),{resetScroll:true});
}
function warehouseTableMarkup(){
  const rows=warehouseRows();if(!rows.some(p=>p.id===selected))selected=null;
  const bad=activeWarehouse===warehouseNames[2];
  const columns=columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames);
  return table(columns.headers,rows.map(p=>{
    const values=[stockProductCell(p),...[supplierBrand(p)||'—',p.model,p.specification,p.quantity,p.unit,p.location||'—',p.lot||'—',stockStatusLabel(p.status),...(bad?[p.disposition]:[]),p.production_date||'—',p.shelf_life||'—',p.expiry||'—'].map(v=>`<td>${esc(v)}</td>`),`<td class="stock-receipt-note">${esc(p.receipt_note||'—')}</td>`];
    return `<tr data-row="${p.id}" class="${stockClass(p)} ${p.id===selected?'selected':''}">${columns.indices.map(i=>values[i]).join('')}</tr>`;
  }),'暂无记录','stock');
}
function locationField(name,label,value='仓1'){
  const choices=[...new Set(['仓1','仓2',...state.positions.map(p=>p.location).filter(Boolean)])];
  return `<label>${esc(label)}<input name="${esc(name)}" list="${esc(name)}-choices" value="${esc(value)}" required maxlength="300" placeholder="选择或输入库位"><datalist id="${esc(name)}-choices">${choices.map(v=>`<option value="${esc(v)}"></option>`).join('')}</datalist></label>`;
}
async function loadCustomers(){customerRows=(await api('customers')).rows;return customerRows;}
async function warehouseReceipt(){
  if(!state.products.some(p=>!p.archived))throw new Error('请先新增商品。');
  await loadCustomers();const bad=activeWarehouse===warehouseNames[2];
  const send=mutation('stock/receipt');
  const today=state.today||localDate();
  openDialog('登记入库','',field('product_id','商品',state.products.find(p=>!p.archived)?.id,'text',state.products.filter(p=>!p.archived).map(p=>[p.id,productLabel(p)]))+
    field('warehouse','仓库',activeWarehouse,'text',warehouseNames)+locationField('location','库位','仓1')+field('lot','批号','','text',null,false,false)+
    field('receipt_date','入库日期',today,'date')+
    field('production_date','生产日期','','date',null,false,false)+field('shelf_life_value','有效期时长','','number',null,false,false)+
    field('shelf_life_unit','有效期单位','year','text',[['year','年'],['month','个月'],['day','天']])+field('expiry','到期日期 / EXPIRE DATE','','date',null,false,false)+
    field('status','状态',bad?'待检':'可用','text',Object.entries(stockStatusNames))+field('disposition','处理属性',bad?'待处理':'','text',dispositionNames)+
    field('amount','入库数量')+field('reason','入库用途','采购入库','text',['采购入库','期初盘点','客户退货','样品归还','其他入库'])+
    field('customer_id','退货客户','','text',[['','请选择客户'],...customerRows.map(c=>[c.id,customerLabel(c)])])+
    field('counterparty','来源 / 对方名称','','text',null,false,false)+field('note','备注','','textarea',null,true,false),async values=>{
      await expiryCalculation;const expiry=$('#dialog-fields [name="expiry"]').value;
      await send({...values,expiry,product_id:Number(values.product_id),customer_id:values.customer_id?Number(values.customer_id):null,disposition:values.disposition||''});
    });
  $('#dialog-form').elements.receipt_date.max=today;
  updateWarehouseForm();
}
function updateWarehouseForm(){
  const form=$('#dialog-form'),warehouse=form.elements.warehouse;if(!warehouse)return;
  const returning=!!form.elements.customer_id&&form.elements.reason?.value==='客户退货';
  if(returning)warehouse.value=warehouseNames[2];
  const bad=warehouse.value===warehouseNames[2];
  const disposition=form.elements.disposition;
  if(disposition){disposition.disabled=!bad;disposition.closest('label').hidden=!bad;if(bad&&!disposition.value)disposition.value='待处理';}
  const customer=form.elements.customer_id;
  if(customer){customer.disabled=!returning;customer.closest('label').hidden=!returning;}
  if(returning&&form.elements.status)form.elements.status.value='待检';
}
function warehouseOperation(kind){
  const p=position(),counting=kind==='count',bad=p.warehouse===warehouseNames[2];
  const choices=bad?['报废','退回供应商']:['样品赠送','样品借出','备件领用','报废','其他出库'];
  openDialog(counting?'盘点调整':bad?'不合格品出库':'其他出库',`${productLabel(p)}\n${p.warehouse} / ${p.location}　批号：${p.lot||'无'}\n当前数量：${p.quantity} ${p.unit}`,
    field('amount',counting?'实际盘点数量':'出库数量')+field('reason',counting?'盘点原因':'出库用途',counting?'定期盘点':p.disposition==='待退供应商'?'退回供应商':choices[0],'text',counting?null:choices)+
    (counting?'':field('contract_no','合同号','','text',null,false,false)+field('counterparty',bad?'退货供应商':'领用人 / 对方名称','','text',null,true,false))+
    field('note',counting?'差异说明':'备注','','textarea',null,true,false),mutation('stock/'+kind,{position_id:p.id,...(counting?{expected_amount:String(p.amount)}:{})}));
}
function transferForm(targetWarehouse=''){
  const p=position();
  if(!p.amount)throw new Error('该批次没有可划转库存。');
  const send=mutation('stock/transfer',{position_id:p.id});
  openDialog(targetWarehouse==='样品仓库'?'划转到样品库':'仓库划转',`${productLabel(p)}\n来源：${p.warehouse} / ${p.location}　批号：${p.lot||'无'}\n当前数量：${p.quantity} ${p.unit}`,
    field('warehouse','目标仓库',targetWarehouse||p.warehouse,'text',warehouseNames)+locationField('location','目标库位',p.location)+
    field('disposition','目标处理属性',p.disposition||'待处理','text',dispositionNames)+field('status','目标状态',p.status,'text',Object.entries(stockStatusNames))+
    field('amount','划转数量')+field('reason','划转原因','','textarea',null,true),async values=>{
      await send({...values,disposition:values.disposition||''});
    });
  updateWarehouseForm();
}
async function renderCustomers(viewOptions={}){const ticket=beginView(viewOptions);const result=await api('customers');if(!viewCurrent(ticket))return;customerRows=result.rows;
  commitView(ticket,`<div class="toolbar"><h3>客户</h3>${canWrite()?action('customer-new','新增客户'):''}</div><div class="filters"><input id="customer-search" type="search" placeholder="搜索客户、联系人、电话或地址" value="${esc(customerSearch)}"></div><div id="customer-table">${customerTableMarkup()}</div>`);
}
function renderCustomerTable(){
  // A pending customer refresh contains the full list and will use the current search.
  viewState.update($('#customer-table'),customerTableMarkup(),{resetScroll:true});
}
function customerContacts(c){return Array.isArray(c.contacts)?c.contacts:((c.contact||c.phone)?[{name:c.contact||'',phone:c.phone||''}]:[]);}
function customerAddresses(c){return Array.isArray(c.addresses)?c.addresses:(c.address?[c.address]:[]);}
function customerValuesCell(values,cls=''){
  return `<td class="customer-contact-values ${cls}">${values.length?values.map((value,i)=>`<div>${values.length>1?(i+1)+'. ':''}${esc(value||'—')}</div>`).join(''):'—'}</td>`;
}
function customerTableMarkup(){
  const q=customerSearch.toLowerCase(),rows=customerRows.filter(c=>[c.code,c.name,c.short_name,...customerContacts(c).flatMap(p=>[p.name,p.phone]),...customerAddresses(c)].join(' ').toLowerCase().includes(q));
  return table(['编码','客户名称','客户简称','联系人','电话','收货地址','状态','操作'],rows.map(c=>{
    const contacts=customerContacts(c);
    return `<tr data-view-row="customer-${c.id}">${cells([c.code,c.name,c.short_name||'—'])}${customerValuesCell(contacts.map(p=>p.name))}${customerValuesCell(contacts.map(p=>p.phone))}${customerValuesCell(customerAddresses(c),'customer-address-values')}${cells([c.active?'在用':'已停用'])}<td>${canWrite()?action('customer-edit','编辑',c.id):'—'}</td></tr>`;
  }),'暂无记录','','customers');
}
function customerContactMarkup(contact={},index=1){return `<fieldset class="customer-contact-row"><legend>联系人${index}</legend><div class="customer-contact-fields"><label>姓名<input class="customer-contact-name" maxlength="300" value="${esc(contact.name||'')}"></label><label>电话<input class="customer-contact-phone" maxlength="300" value="${esc(contact.phone||'')}"></label>${action('customer-contact-remove','移除',null,'quiet')}</div></fieldset>`;}
function addCustomerContact(){const list=$('#customer-contact-list'),count=list.querySelectorAll('.customer-contact-row').length;if(count>=100)throw new Error('最多可填写 100 位联系人。');list.insertAdjacentHTML('beforeend',customerContactMarkup({},count+1));}
function renumberCustomerContacts(){document.querySelectorAll('#customer-contact-list legend').forEach((el,index)=>el.textContent='联系人'+(index+1));}
function customerAddressMarkup(address='',index=1){
  return `<fieldset class="customer-address-row customer-contact-row"><legend>地址${index}</legend><div class="customer-contact-fields customer-address-fields"><label>收货地址<textarea class="customer-address-input" rows="2" maxlength="1000">${esc(address)}</textarea></label>${action('customer-address-remove','移除',null,'quiet')}</div></fieldset>`;
}
function addCustomerAddress(){
  const list=$('#customer-address-list'),count=list.children.length;
  if(count>=100)throw new Error('最多可填写 100 个收货地址。');
  list.insertAdjacentHTML('beforeend',customerAddressMarkup('',count+1));
  list.lastElementChild.querySelector('textarea').focus();
}
function removeCustomerAddress(button){
  button.closest('.customer-address-row').remove();
  $('#customer-address-list').querySelectorAll('legend').forEach((el,index)=>el.textContent='地址'+(index+1));
}
function customerForm(id){const c=id?customerRows.find(c=>c.id===Number(id)):{};
  const send=mutation('customer/save',{id:id?Number(id):null,expected_revision:c.revision});
  const contacts=customerContacts(c),addresses=customerAddresses(c);
  openDialog(id?'编辑客户':'新增客户','',field('name','客户名称',c.name)+field('short_name','客户简称',c.short_name,'text',null,false,false)+
    field('code','客户编码',c.code,'text',null,false,false)+field('active','状态',c.active??1,'text',[[1,'在用'],[0,'停用']])+
    `<section class="full customer-contacts"><div class="section-title"><h3>联系人</h3>${action('customer-contact-add','添加联系人')}</div><div id="customer-contact-list">${(contacts.length?contacts:[{}]).map((p,index)=>customerContactMarkup(p,index+1)).join('')}</div></section>`+
    `<section class="full customer-contacts"><div class="section-title"><h3>收货地址</h3>${action('customer-address-add','添加地址')}</div><div id="customer-address-list">${(addresses.length?addresses:['']).map((address,index)=>customerAddressMarkup(address,index+1)).join('')}</div></section>`+
    field('notes','备注',c.notes,'textarea',null,true,false),v=>send({values:{...v,active:Number(v.active),
      contacts:[...document.querySelectorAll('#customer-contact-list .customer-contact-row')].map(row=>({name:row.querySelector('.customer-contact-name').value,phone:row.querySelector('.customer-contact-phone').value})),
      addresses:[...document.querySelectorAll('#customer-address-list .customer-address-input')].map(input=>input.value)
    }}));
}
function shipmentAddressMarkup(customer,address=''){
  const addresses=customer?customerAddresses(customer):[];
  const index=addresses.indexOf(address);
  const choice=addresses.length
    ?`<label class="shipment-address-choice">选择客户地址<select id="shipment-address-select">${options([['','手动填写'],...addresses.map((value,i)=>[i,`地址${i+1} · ${value}`])],index===-1?'':index)}</select></label>`
    :'';
  return choice+field('address','收货地址',address,'textarea',null,true,false);
}
function shipmentContactMarkup(contact={},index=1,selected=''){
  const customer=customerRows.find(c=>String(c.id)===selectedShipmentCustomer),contacts=customer?customerContacts(customer):[];
  return `<fieldset class="shipment-contact-row customer-contact-row"><legend>联系人${index}</legend>${contacts.length?`<label class="shipment-contact-choice">从客户联系人选择<select class="shipment-contact-select">${options([['','手动填写'],...contacts.map((p,i)=>[i,`联系人${i+1}：${[p.name,p.phone].filter(Boolean).join(' · ')}`])],selected)}</select></label>`:''}<div class="customer-contact-fields"><label>姓名<input class="shipment-contact-name" maxlength="300" value="${esc(contact.name||'')}"></label><label>电话<input class="shipment-contact-phone" maxlength="300" value="${esc(contact.phone||'')}"></label>${action('shipment-contact-remove','移除',null,'quiet')}</div></fieldset>`;
}
function shipmentContactValues(){return [...document.querySelectorAll('#shipment-contact-list .shipment-contact-row')].map(row=>({name:row.querySelector('.shipment-contact-name').value,phone:row.querySelector('.shipment-contact-phone').value}));}
function addShipmentContact(){const list=$('#shipment-contact-list'),count=list.querySelectorAll('.shipment-contact-row').length;if(count>=100)throw new Error('最多可填写 100 位联系人。');list.insertAdjacentHTML('beforeend',shipmentContactMarkup({},count+1));}
function renumberShipmentContacts(){document.querySelectorAll('#shipment-contact-list legend').forEach((el,index)=>el.textContent='联系人'+(index+1));}
function eligibleBatches(){return state.positions.filter(p=>p.amount>0&&p.warehouse!==warehouseNames[2]&&p.status==='可用'&&!p.is_expired&&!state.products.find(x=>x.id===p.product_id)?.archived);}
async function shipmentForm(reissueId=null){
  const original=reissueId?await api('shipment/detail?id='+Number(reissueId)):null;
  if(original&&(original.status!=='withdrawn'||original.replacement))throw new Error('该单尚未撤销或已重新开单，请刷新后核对。');
  const draft=original?.document||{};
  await loadCustomers();const customers=customerRows.filter(c=>c.active),batches=eligibleBatches();
  if(!customers.length)throw new Error('请先新增客户。');
  if(!batches.length)throw new Error('合格品或样品仓库没有可发货库存。');
  const generation=state.generation;
  const send=mutation('shipment/create',{},async result=>{closeShipmentPreview(true);await saved('已出库，单号：'+result.number);if(result.warning)notice(result.warning,true);await openShipment(result.id);});
  selectedShipmentCustomer=original?String(original.customer_id):'';
  const customer=customerRows.find(c=>String(c.id)===selectedShipmentCustomer),contacts=draft.contacts?.length?draft.contacts:[{name:draft.contact||'',phone:draft.phone||''}];
  openDialog(original?'修改后重新开单':'发货开单',original?'原单 '+draft.number+' 已撤销，确认后将生成新单号。':'',`<label class="full">客户<input name="shipment_customer" list="shipment-customers" value="${esc(customer?customerLabel(customer):'')}" placeholder="输入客户名称或编码选择" required autocomplete="off"><datalist id="shipment-customers">${customers.map(c=>`<option value="${esc(customerLabel(c))}"></option>`).join('')}</datalist></label>`+
    `<section class="full customer-contacts"><div class="section-title"><h3>联系人</h3>${action('shipment-contact-add','添加联系人')}</div><div id="shipment-contact-list">${contacts.map((c,i)=>shipmentContactMarkup(c,i+1)).join('')}</div></section>`+
    `<section class="full" id="shipment-address-fields">${shipmentAddressMarkup(customer,draft.address||'')}</section>`+
    field('ship_date','出库日期',draft.ship_date||localDate(),'date')+field('contract_no','出库合同号',draft.contract_no||'','text',null,false,false)+
    field('coa','COA',draft.coa??'随货COA','text',null,false,false)+field('reviewer','出库审核人',draft.reviewer||'')+
    `<div class="full"><div class="section-title"><h3>发货明细</h3>${action('shipment-add','添加商品')}</div><div id="shipment-lines" class="shipment-lines"></div></div>`+
    field('note','整单备注',draft.note||'','textarea',null,true,false),async values=>{
      const c=customers.find(c=>customerLabel(c)===values.shipment_customer);if(!c)throw new Error('请从列表中选择客户。');
      const items=shipmentItems(batches);
      await previewShipment({customer_id:c.id,expected_customer:c.revision,values:{...values,contacts:shipmentContactValues()},items,...(original?{replaces_id:original.id}:{})},send,generation);
    },'下一步：预览送货单');
  $('#dialog').classList.add('wide');shippingRows=0;
  if(original){
    original.items.forEach((line,index)=>{const p=batches.find(p=>p.id===line.position_id);addShipmentRow(p,false,{...draft.items[index],amount:line.amount});});
  }else addShipmentRow(batches.find(p=>p.id===selected));
}
async function previewShipment(payload,send,generation){
  const owner=$('#shipment-lines'),epoch=loginEpoch;
  const result=await api('shipment/preview',{generation,...payload});
  if(epoch!==loginEpoch||!owner.isConnected||!$('#dialog').open)return;
  shipmentPreview={payload:{...payload,preview_hash:result.preview_hash},send,busy:false};
  $('#shipment-preview-error').textContent='';$('#shipment-preview-confirm').disabled=false;
  $('#shipment-preview-body').innerHTML=`<iframe class="delivery-preview" title="确认出库前送货单预览" sandbox="allow-same-origin" srcdoc="${esc(result.html)}"></iframe>`;
  $('#shipment-preview-dialog').showModal();
}
function closeShipmentPreview(force=false){
  if(shipmentPreview?.busy&&!force)return;
  const dialog=$('#shipment-preview-dialog');if(dialog?.open)dialog.close();
  $('#shipment-preview-body')?.replaceChildren();shipmentPreview=null;
}
document.addEventListener('submit',async event=>{
  if(event.target.id!=='shipment-preview-form')return;
  event.preventDefault();const pending=shipmentPreview;if(!pending||pending.busy)return;
  pending.busy=true;$('#shipment-preview-confirm').disabled=true;$('#shipment-preview-error').textContent='';
  try{await pending.send(pending.payload);}catch(e){if(shipmentPreview===pending)$('#shipment-preview-error').textContent=e.message;}
  finally{if(shipmentPreview===pending){pending.busy=false;$('#shipment-preview-confirm').disabled=false;}}
});
document.addEventListener('cancel',event=>{if(event.target.id==='shipment-preview-dialog'){event.preventDefault();closeShipmentPreview();}},true);
function withdrawIssue(id){
  const record=movementRows.find(row=>row.id===Number(id));
  if(!record||record.kind!=='出库'||record.issue_cancelled||record.delta_milli>=0)throw new Error('请刷新后选择一条可撤销的出库记录。');
  if(record.shipment_id)return withdrawShipment(record.shipment_id);
  const amount=String(record.quantity).replace(/^-/,'');
  const batch=[record.warehouse,record.location,record.lot].filter(Boolean).join(' / ');
  const fields=`<div class="full"><strong>${esc(record.name)}</strong><br>${esc(batch)}<br>回补数量：${esc(amount)} ${esc(record.unit)}</div>`+
    '<label class="full">撤销原因<textarea name="reason" required maxlength="1000"></textarea></label>';
  const send=mutation('stock/withdraw',{id:Number(id),confirmation:'撤销出库'},()=>saved('出库已撤销，数量已回补原批次。'));
  openDialog('撤销出库','数量将回补到原批次。',fields,send,'确认撤销');
  $('#dialog-submit').classList.add('danger');
}
async function withdrawShipment(id){
  const data=await api('shipment/detail?id='+Number(id)),d=data.document;
  if(data.status!=='issued')throw new Error('该发货单已撤销，请刷新后核对。');
  const send=mutation('shipment/withdraw',{id:Number(id),confirmation:'撤回出库'},async result=>{
    await saved('已撤销 '+result.number+'，数量已回补原批次。');
  });
  const rows=d.items.map(p=>`<tr>${cells([p.name,p.quantity,p.unit,p.warehouse,p.location,p.lot])}</tr>`);
  const fields=`<p class="full">单号：${esc(d.number)}<br>客户：${esc(d.customer_name)}</p><div class="full">${table(['产品名称','回补数量','单位','仓库','库位','批号'],rows,'暂无商品','','shipment-withdraw')}</div>`+
    '<label class="full">撤销原因<textarea name="reason" required maxlength="1000"></textarea></label>';
  openDialog('撤销出库','整张发货单的数量将回补到原批次。',fields,send,'确认撤销');
  $('#dialog').classList.add('wide');$('#dialog-submit').classList.add('danger');
}
function addShipmentRow(p,choose=false,draft=null){
  if(document.querySelectorAll('.shipment-line').length>=100)throw new Error('每张单最多 100 条明细。');
  const row=document.createElement('div');row.className='shipment-line';row.dataset.line=String(++shippingRows);
  row.dataset.positionId=p?String(p.id):'';
  if(draft&&!p)row.dataset.originalLabel=[draft.name,draft.model,draft.lot].filter(Boolean).join(' · ');
  const key='ship-'+shippingRows;
  row.innerHTML=`<div class="ship-product"><span class="ship-label" id="${key}-label">商品 / 批次</span><button type="button" class="ship-select" data-action="shipment-picker" aria-labelledby="${key}-label ${key}-selected" aria-haspopup="listbox" aria-expanded="false" aria-controls="${key}-options"><span class="ship-selected-text" id="${key}-selected"></span><span class="ship-select-action"></span></button></div><label>发货数量<input class="ship-amount" required inputmode="decimal" placeholder="数量"></label><label>行备注<input class="ship-note" maxlength="500"></label>${action('shipment-remove','移除')}<div class="ship-picker-panel" hidden><div class="ship-search-row"><input type="search" class="ship-search" placeholder="搜索商品、型号、供应商、品牌或批号" aria-label="搜索商品或批次" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="${key}-options" autocomplete="off">${action('shipment-picker-close','收起')}</div><div class="ship-search-count" role="status" aria-live="polite"></div><div class="ship-options" id="${key}-options" role="listbox" aria-label="可发货商品批次"></div></div><div class="ship-details" aria-live="polite"></div>`;
  $('#shipment-lines').append(row);
  if(draft){row.querySelector('.ship-amount').value=draft.amount;row.querySelector('.ship-note').value=draft.note||'';}
  updateShipmentRows();
  if(choose)openShipmentPicker(row);
}
function shipmentBatch(row,batches=eligibleBatches()){return batches.find(p=>String(p.id)===row.dataset.positionId);}
function shipmentItems(batches){
  return [...document.querySelectorAll('.shipment-line')].map(row=>{
    const p=shipmentBatch(row,batches);
    if(!p){openShipmentPicker(row);throw new Error('请选择发货商品及批次。');}
    return {position_id:p.id,amount:row.querySelector('.ship-amount').value,note:row.querySelector('.ship-note').value};
  });
}
function filterShipmentBatches(batches,query){
  const normalize=value=>String(value??'').normalize('NFKC').toLocaleLowerCase();
  const words=normalize(query).trim().split(/\s+/).filter(Boolean);
  return batches.filter(p=>{const text=normalize([p.name,p.model,p.specification,p.supplier,p.brand,p.lot,p.warehouse,p.location,p.production_date,p.expiry].join(' '));return words.every(word=>text.includes(word));});
}
function closeShipmentPicker(row,focus=false){
  row.querySelector('.ship-picker-panel').hidden=true;
  const trigger=row.querySelector('.ship-select'),search=row.querySelector('.ship-search');
  trigger.setAttribute('aria-expanded','false');search.setAttribute('aria-expanded','false');search.removeAttribute('aria-activedescendant');
  if(focus)trigger.focus();
}
function openShipmentPicker(row){
  document.querySelectorAll('.shipment-line').forEach(other=>{if(other!==row)closeShipmentPicker(other);});
  row.querySelector('.ship-picker-panel').hidden=false;row.querySelector('.ship-select').setAttribute('aria-expanded','true');
  const search=row.querySelector('.ship-search');search.value='';search.setAttribute('aria-expanded','true');
  renderShipmentOptions(row);search.focus({preventScroll:true});
  row.querySelector('.ship-picker-panel').scrollIntoView({block:'nearest',inline:'nearest'});
}
function renderShipmentOptions(row){
  const search=row.querySelector('.ship-search'),list=row.querySelector('.ship-options'),matches=filterShipmentBatches(eligibleBatches(),search.value);
  row.dataset.activeOption='-1';search.removeAttribute('aria-activedescendant');
  row.querySelector('.ship-search-count').textContent=matches.length?`${matches.length} 个可发货批次`:'未找到匹配商品';
  list.innerHTML=matches.map(p=>`<button type="button" tabindex="-1" class="ship-choice" role="option" id="${list.id}-${p.id}" aria-selected="${String(p.id)===row.dataset.positionId}" data-action="shipment-pick" data-id="${p.id}"><span class="ship-choice-title">${esc(p.name)}</span><span class="ship-choice-info">供应商/品牌：${esc(supplierBrand(p)||'—')}<br>型号：${esc(p.model||'—')} · 规格：${esc(p.specification||'—')}</span><span class="ship-choice-info">${esc(p.warehouse)} / ${esc(p.location)} · 批号：${esc(p.lot||'无')}<br>生产日期：${esc(p.production_date||'未填')} · 到期日期：${esc(p.expiry||'未填')}</span><span class="ship-choice-stock">当前库存：<strong>${esc(p.quantity)} ${esc(p.unit)}</strong></span></button>`).join('');
  list.scrollTop=0;
}
function chooseShipmentBatch(row,id){
  const p=eligibleBatches().find(p=>String(p.id)===String(id));if(!p)throw new Error('该批次已不可发货，请重新选择。');
  row.dataset.positionId=String(p.id);updateShipmentRows();closeShipmentPicker(row,true);
}
document.addEventListener('keydown',event=>{
  if(event.isComposing)return;
  const row=event.target.closest('.shipment-line');if(!row)return;
  if(event.target.matches('.ship-select')&&event.key==='ArrowDown'){event.preventDefault();openShipmentPicker(row);return;}
  if(!event.target.matches('.ship-search')||row.querySelector('.ship-picker-panel').hidden)return;
  const choices=[...row.querySelectorAll('.ship-choice')];
  if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeShipmentPicker(row,true);}
  else if(event.key==='ArrowDown'||event.key==='ArrowUp'){
    event.preventDefault();if(!choices.length)return;
    const current=Number(row.dataset.activeOption),next=current<0?(event.key==='ArrowDown'?0:choices.length-1):(current+(event.key==='ArrowDown'?1:-1)+choices.length)%choices.length;
    row.dataset.activeOption=String(next);choices.forEach((el,index)=>el.classList.toggle('is-active',index===next));
    event.target.setAttribute('aria-activedescendant',choices[next].id);choices[next].scrollIntoView({block:'nearest',inline:'nearest'});
  }else if(event.key==='Enter'){
    event.preventDefault();const choice=choices[Math.max(0,Number(row.dataset.activeOption))];if(choice)chooseShipmentBatch(row,choice.dataset.id);
  }
});
function shipmentMilli(value){
  if(!/^\d+(\.\d{1,3})?$/.test(value.trim()))return null;
  const [whole,fraction='']=value.trim().split('.');
  const result=BigInt(whole)*1000n+BigInt(fraction.padEnd(3,'0'));
  return result>0n&&result<=9000000000000000n?result:null;
}
function shipmentQuantity(value){return (value/1000n).toString()+(value%1000n?'.'+(value%1000n).toString().padStart(3,'0').replace(/0+$/,''):'');}
function updateShipmentRows(){
  const rows=[...document.querySelectorAll('.shipment-line')],batches=eligibleBatches();
  const selections=rows.map(row=>shipmentBatch(row,batches));
  rows.forEach((row,index)=>{
    const p=selections[index],details=row.querySelector('.ship-details'),input=row.querySelector('.ship-amount');
    row.querySelector('.ship-selected-text').textContent=p?productLabel(p):row.dataset.originalLabel||'选择商品 / 批次';
    row.querySelector('.ship-select-action').textContent=p?'更换 ▾':'选择 ▾';
    input.setCustomValidity('');
    if(!p){details.textContent=row.dataset.originalLabel?'原批次当前不可发货，请重新选择。':'';return;}
    const amount=shipmentMilli(input.value),duplicate=selections.filter(x=>x?.id===p.id).length>1;
    let status='发货后剩余：—',invalid='';
    if(duplicate)invalid='同一批次请合并为一行';
    else if(input.value.trim()&&amount===null)invalid='请输入大于 0 的数量，最多 3 位小数';
    else if(amount!==null){
      const remaining=BigInt(p.amount)-amount;
      if(remaining<0n)invalid='发货数量超过当前库存';
      else status=`发货后剩余：${shipmentQuantity(remaining)} ${p.unit}`;
    }
    if(invalid)input.setCustomValidity(invalid);
    details.innerHTML=`<div class="ship-full-name">${esc(p.name)}</div><div class="ship-batch-info">供应商/品牌：${esc(supplierBrand(p)||'—')}<br>型号：${esc(p.model||'—')} · 规格：${esc(p.specification||'—')}<br>${esc(p.warehouse)} / ${esc(p.location)} · 批号：${esc(p.lot||'无')} · 生产日期：${esc(p.production_date||'未填')} · 到期日期：${esc(p.expiry||'未填')}</div><div class="ship-quantity"><span>当前库存：<strong>${esc(p.quantity)} ${esc(p.unit)}</strong></span><span class="${invalid?'ship-invalid':''}">${esc(invalid||status)}</span></div>`;
  });
}
async function renderShipments(viewOptions={}){const ticket=beginView(viewOptions);const data=await api('shipments?'+new URLSearchParams({page:shipmentPage,search:shipmentSearch}));if(!viewCurrent(ticket))return;
  commitView(ticket,`<div class="toolbar"><h3>发货单</h3>${canWrite()?action('shipment-new','发货开单'):''}</div><div class="filters"><input id="shipment-search" type="search" placeholder="搜索单号 / 客户 / 合同号" value="${esc(shipmentSearch)}">${action('shipment-search','查询')}</div>${table(['单号','出库日期','客户','合同号','状态','操作人','操作','签收单'],data.rows.map(r=>`<tr data-view-row="shipment-${r.id}">${cells([r.number,r.ship_date,r.customer_name,r.contract_no])}<td><span class="tag ${r.status==='withdrawn'?'withdrawn-tag':'good'}">${r.status==='withdrawn'?'已撤销':'已出库'}</span></td>${cells([r.operator])}<td><div class="row-actions">${action('shipment-view','查看 / 打印',r.id)}${canWrite()?(r.status==='withdrawn'?(r.replacement?action('shipment-view','查看新单',r.replacement.id):action('shipment-reissue','重新开单',r.id)):action('shipment-withdraw','撤销出库',r.id)):''}</div></td><td><div class="row-actions">${canWrite()?action('signed-upload','上传',r.id):''}${r.attachment_count?action('signed-view',`查看（${r.attachment_count}）`,r.id):(canWrite()&&r.deleted_attachment_count?action('signed-trash',`已删除（${r.deleted_attachment_count}）`,r.id):(canWrite()?'':'—'))}</div></td></tr>`),'暂无记录','','shipments')}<div class="pagination"><span>共 ${data.count} 张 · 第 ${data.page} 页</span><button data-action="shipment-prev" ${shipmentPage<=1?'disabled':''}>上一页</button><button data-action="shipment-next" ${shipmentPage*50>=data.count?'disabled':''}>下一页</button></div>`);
}
function uploadSignedDelivery(id){
  const send=mutation('shipment/attachment/upload',{shipment_id:Number(id)},()=>saved('签收单已上传。'));
  openDialog('上传签收单','',`<label class="full">签字后的发货单<input id="signed-file" type="file" required accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png"></label><p class="hint full">支持 PDF、JPG、PNG，单个文件不超过 10 MB。</p>`,async()=>{
    const file=$('#signed-file').files[0];if(!file)throw new Error('请选择签收文件。');
    if(file.size>10*1024*1024)throw new Error('单个文件不能超过 10 MB。');
    const bytes=new Uint8Array(await file.arrayBuffer());let binary='';
    for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
    await send({filename:file.name,content:btoa(binary)});
  },'上传');
}
let signedDeliveryContext=null;
async function viewSignedDeliveries(id,deleted=false){
  const data=await api('shipment/attachments?'+new URLSearchParams({id:Number(id),deleted:deleted?'1':'0'}));
  signedDeliveryContext={shipmentId:Number(id),deleted,rows:data.rows};
  openDialog(deleted?'已删除签收单':'签收单','',`<div class="full">${canWrite()?`<div class="signed-file-tools">${action(deleted?'signed-active':'signed-trash',deleted?'返回签收单':`已删除（${data.deleted_count}）`,Number(id),'quiet')}</div>`:''}${table(['文件','上传日期','上传人',...(deleted?['删除日期','删除人']:[]),'操作'],data.rows.map(r=>`<tr><td class="wrap">${esc(r.original_name)}</td>${cells([dateOnly(r.created_at),r.operator,...(deleted?[dateOnly(r.deleted_at),r.deleted_by]:[])])}<td><div class="row-actions">${deleted?`${action('signed-restore','恢复',r.id)}${action('signed-purge','永久删除',r.id,'danger')}`:`<a class="button" href="/api/shipment/attachment/view?id=${Number(r.id)}" target="_blank" rel="noopener">查看</a>${canWrite()?action('signed-delete','删除',r.id,'danger'):''}`}</div></td></tr>`),'暂无签收单','',deleted?'signed-deleted':'signed-files')}</div>`,null);
  $('#dialog').classList.add('wide');
}
function changeSignedDelivery(id,restore=false){
  const context=signedDeliveryContext,row=context?.rows.find(r=>r.id===Number(id));if(!row)throw new Error('签收单已变化，请重新打开。');
  const send=mutation('shipment/attachment/'+(restore?'restore':'delete'),{id:Number(id),...(restore?{}:{confirmation:'删除签收单'})},async()=>{await saved(restore?'签收单已恢复。':'签收单已删除。');await viewSignedDeliveries(context.shipmentId,false);});
  openDialog(restore?'恢复签收单':'删除签收单',`${row.original_name}\n${restore?'确认恢复这份签收单？':'确认删除这份签收单？删除后可在“已删除”中恢复。'}`,'',()=>send({}),restore?'确认恢复':'确认删除');
}
function purgeSignedDelivery(id){
  const context=signedDeliveryContext,row=context?.deleted&&context.rows.find(r=>r.id===Number(id));if(!row)throw new Error('签收单已变化，请重新打开。');
  const send=mutation('shipment/attachment/purge',{id:Number(id),confirmation:'永久删除签收单'},async()=>{await saved('签收单已永久删除。');await viewSignedDeliveries(context.shipmentId,true);});
  openDialog('永久删除签收单',`${row.original_name}\n永久删除后，文件将从主机移除，无法在软件中恢复。`,'',()=>send({}),'确认永久删除');
  $('#dialog-submit').classList.add('danger');
}
async function openShipment(id){const result=await api('shipment/detail?id='+Number(id)),d=result.document;
  const cancelled=result.cancellation;
  const status=cancelled?`<p class="full shipment-withdrawn">已撤销 · ${esc(dateOnly(cancelled.created_at))} · ${esc(cancelled.operator)}<br>原因：${esc(cancelled.reason)}${result.replacement?`<br>新单号：${esc(result.replacement.number)}`:''}</p>`:'';
  const correction=canWrite()?(result.status==='issued'?action('shipment-withdraw','撤销出库',id):result.replacement?action('shipment-view','查看新单',result.replacement.id):action('shipment-reissue','重新开单',id)):'';
  openDialog('送货单 '+d.number,`${d.customer_name} · ${d.ship_date}`,status+`<div class="full delivery-actions"><a class="button primary" href="/api/shipment/print?id=${Number(id)}" target="_blank" rel="noopener">打开打印预览</a>${action('shipment-download','下载 PDF',Number(id))}${action('shipment-word','下载 Word',Number(id))}${correction}</div><iframe class="full delivery-preview" title="送货单预览" src="/api/shipment/print?id=${Number(id)}"></iframe>`,null);
  $('#dialog').classList.add('wide');
}
async function renderDisposals(viewOptions={}){const ticket=beginView(viewOptions);const data=await api('disposals?page='+disposalPage);if(!viewCurrent(ticket))return;
  commitView(ticket,`<div class="toolbar"><h3>不合格品处理记录</h3>${action('warehouse',warehouseNames[2],warehouseNames[2])}</div>${table(['商品名称','供应商/品牌','数量','单位','日期','结果','仓库','库位','批号','供应商 / 对方','操作人','备注'],data.rows.map(r=>`<tr data-view-row="disposal-${r.id}">${cells([r.name,supplierBrand(r)||'—',r.quantity,r.unit,dateOnly(r.created_at),r.result,r.warehouse,r.location,r.lot,r.counterparty,r.operator,r.note])}</tr>`),'暂无记录','','disposals')}<div class="pagination"><span>共 ${data.count} 条 · 第 ${data.page} 页</span><button data-action="disposal-prev" ${disposalPage<=1?'disabled':''}>上一页</button><button data-action="disposal-next" ${disposalPage*100>=data.count?'disabled':''}>下一页</button></div>`);
}
function fillShipmentCustomer(el){
  if(el.name!=='shipment_customer')return;
  const c=customerRows.find(c=>customerLabel(c)===el.value);
  if(!c||selectedShipmentCustomer===String(c.id))return;
  selectedShipmentCustomer=String(c.id);
  $('#shipment-address-fields').innerHTML=shipmentAddressMarkup(c,customerAddresses(c)[0]||'');
  const contacts=customerContacts(c);
  $('#shipment-contact-list').innerHTML=shipmentContactMarkup(contacts[0]||{},1,contacts.length?0:'');
}
function applyShipmentContact(select){
  if(select.value==='')return;
  const c=customerRows.find(c=>String(c.id)===selectedShipmentCustomer);if(!c)return;
  const contact=customerContacts(c)[Number(select.value)];if(!contact)return;
  const row=select.closest('.shipment-contact-row');row.querySelector('.shipment-contact-name').value=contact.name||'';row.querySelector('.shipment-contact-phone').value=contact.phone||'';
}
document.addEventListener('input',event=>{
  if(event.target.id==='customer-search'){customerSearch=event.target.value;renderCustomerTable();}
  fillShipmentCustomer(event.target);
  if(event.target.matches('.shipment-contact-name,.shipment-contact-phone')){const select=event.target.closest('.shipment-contact-row').querySelector('.shipment-contact-select');if(select)select.value='';}
  if(event.target.matches('#shipment-address-fields [name="address"]')){
    const select=$('#shipment-address-select');
    if(select)select.value='';
  }
  if(event.target.matches('.ship-search'))renderShipmentOptions(event.target.closest('.shipment-line'));
  if(event.target.matches('.ship-amount'))updateShipmentRows();
});
document.addEventListener('change',event=>{
  const el=event.target;
  if(el.id==='stock-disposition'){warehouseDisposition=el.value;renderWarehouseTable();}
  if(['warehouse','reason'].includes(el.name)&&$('#dialog').open){
    if(el.name==='warehouse'&&$('#dialog-form').elements.status)$('#dialog-form').elements.status.value=el.value===warehouseNames[2]?'待检':'可用';
    updateWarehouseForm();
  }
  fillShipmentCustomer(el);
  if(el.matches('.shipment-contact-select'))applyShipmentContact(el);
  if(el.id==='shipment-address-select'&&el.value!==''){
    const c=customerRows.find(c=>String(c.id)===selectedShipmentCustomer);
    const address=c&&customerAddresses(c)[Number(el.value)];
    if(address!==undefined)$('#shipment-address-fields [name="address"]').value=address;
  }
  if(el.matches('.ship-amount'))updateShipmentRows();
});
document.addEventListener('click',async event=>{
  const button=event.target.closest('[data-action]');if(!button||button.disabled)return;
  const a=button.dataset.action,id=button.dataset.id;
  if(!['warehouse','transfer','transfer-sample','customer-new','customer-edit','customer-contact-add','customer-contact-remove','customer-address-add','customer-address-remove','shipment-contact-add','shipment-contact-remove','shipment-new','shipment-reissue','shipment-withdraw','shipment-preview-back','shipment-add','shipment-remove','shipment-picker','shipment-picker-close','shipment-pick','shipment-search','shipment-prev','shipment-next','shipment-view','shipment-download','shipment-word','signed-upload','signed-view','signed-trash','signed-active','signed-delete','signed-restore','signed-purge','disposals','disposal-prev','disposal-next'].includes(a))return;
  if(!['shipment-picker','shipment-picker-close','shipment-pick'].includes(a))button.disabled=true;
  try{
    if(a==='warehouse'){activeWarehouse=id;warehouseDisposition='';selected=null;tab='stock';renderTabs();renderStock();}
    else if(a==='transfer')transferForm();
    else if(a==='transfer-sample')transferForm(warehouseNames[1]);
    else if(a==='customer-new')customerForm();else if(a==='customer-edit')customerForm(id);
    else if(a==='customer-contact-add')addCustomerContact();else if(a==='customer-contact-remove'){button.closest('.customer-contact-row').remove();renumberCustomerContacts();}
    else if(a==='customer-address-add')addCustomerAddress();else if(a==='customer-address-remove')removeCustomerAddress(button);
    else if(a==='shipment-contact-add')addShipmentContact();else if(a==='shipment-contact-remove'){button.closest('.shipment-contact-row').remove();renumberShipmentContacts();}
    else if(a==='shipment-preview-back')closeShipmentPreview();
    else if(a==='shipment-withdraw')await withdrawShipment(id);else if(a==='shipment-reissue')await shipmentForm(Number(id));
    else if(a==='shipment-new')await shipmentForm();else if(a==='shipment-add')addShipmentRow(undefined,true);
    else if(a==='shipment-remove'){button.closest('.shipment-line').remove();updateShipmentRows();}
    else if(a==='shipment-picker'){const row=button.closest('.shipment-line');if(row.querySelector('.ship-picker-panel').hidden)openShipmentPicker(row);else closeShipmentPicker(row,true);}
    else if(a==='shipment-picker-close')closeShipmentPicker(button.closest('.shipment-line'),true);
    else if(a==='shipment-pick')chooseShipmentBatch(button.closest('.shipment-line'),id);
    else if(a==='shipment-search'){shipmentSearch=$('#shipment-search').value;shipmentPage=1;await renderShipments({resetScroll:true,resetDrafts:true});}
    else if(a==='shipment-prev'||a==='shipment-next'){shipmentPage+=a==='shipment-prev'?-1:1;await renderShipments({resetScroll:true});}
    else if(a==='shipment-view')await openShipment(id);else if(a==='shipment-download')await download('shipment/pdf?id='+Number(id));
    else if(a==='signed-upload')uploadSignedDelivery(id);else if(a==='signed-view')await viewSignedDeliveries(id);
    else if(a==='signed-trash')await viewSignedDeliveries(id,true);else if(a==='signed-active')await viewSignedDeliveries(id,false);
    else if(a==='signed-delete')changeSignedDelivery(id);else if(a==='signed-restore')changeSignedDelivery(id,true);
    else if(a==='signed-purge')purgeSignedDelivery(id);
    else if(a==='shipment-word')await download('shipment/word?id='+Number(id));
    else if(a==='disposals'){tab='disposals';disposalPage=1;await renderDisposals();}
    else if(a==='disposal-prev'||a==='disposal-next'){disposalPage+=a==='disposal-prev'?-1:1;await renderDisposals({resetScroll:true});}
  }catch(e){if($('#dialog').open)$('#dialog-error').textContent=e.message;else notice(e.message,true);}
  finally{if(button.isConnected)button.disabled=false;}
});
