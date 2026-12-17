'use strict';
const $=s=>document.querySelector(s), esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const roleNames={admin:'管理员',operator:'库存操作员',viewer:'只读查看员'};
let user=null,csrf='',state=null,tab='dashboard',selected=null,dialogSubmit=null,refreshing=false,version='';
let filters={stock:'',status:'',zero:false,product:'',archived:false,log:'',kind:'',page:1,days:30,pid:'',location:'',warehouse:'',attention:'all',chart:'purposes',collapsed:false};
let importPlan=null,importFile=null,previewPage=1,lastInteraction=Date.now(),loginEpoch=0,authMode='login';
let dateCalculation=0,lastCalculatedExpiry='',expiryCalculation=Promise.resolve();
let movementRows=[];
const isAdmin=()=>user?.role==='admin',canWrite=()=>user&&user.role!=='viewer';
const canEditProduct=p=>canWrite()&&!p.archived&&(isAdmin()||!p.has_records);

function notice(message,error=false){const el=$('#notice');el.textContent=message;el.hidden=!message;el.className=error?'error':'';}
function showLogin(message=''){
  viewState.reset();
  movementRows=[];
  loginEpoch++;authMode='login';user=null;csrf='';state=null;selected=null;dialogSubmit=null;importPlan=null;importFile=null;window.accountRows=[];
  columnOrder.cancel();if(typeof closeShipmentPreview==='function')closeShipmentPreview(true);if($('#dialog').open)$('#dialog').close();
  for(const id of ['content','tabs','metrics','dialog-fields'])$('#'+id).replaceChildren();
  notice('');$('#workspace').hidden=true;$('#login-screen').hidden=false;$('#login-error').textContent=message;
  $('#login-form').hidden=false;$('#login-form').elements.password.value='';$('#login-info').textContent='';
  $('#register-form').hidden=true;$('#register-form').reset();$('#register-error').textContent='';
}
function showRegistration(){
  const name=$('#login-form').elements.username.value;
  showLogin();authMode='register';$('#login-form').hidden=true;$('#register-form').hidden=false;
  $('#register-form').elements.username.value=name;$('#register-form').elements.username.focus();
}
async function api(path,data){
  const epoch=loginEpoch;
  let response;
  const headers={'X-Background-Refresh':Date.now()-lastInteraction>10000?'1':'0',...(data===undefined?{}:{'Content-Type':'application/json','X-CSRF-Token':csrf})};
  try{response=await fetch('/api/'+path,{method:data===undefined?'GET':'POST',credentials:'same-origin',headers,body:data===undefined?undefined:JSON.stringify(data)});}
  catch(e){throw new Error('连接中断，结果尚未确认。请保留窗口，恢复后重试。');}
  const result=await response.json();
  if(epoch!==loginEpoch)throw new Error('登录身份已变化，请重新操作。');
  if(!response.ok){if(response.status===401&&!['auth/login','auth/register','auth/me'].includes(path))showLogin(result.error);throw new Error(result.error||'操作未完成。');}
  return result;
}
const stockStatusNames={'可用':'合格','待检':'待检','损坏':'不合格'};
const stockStatusLabel=value=>stockStatusNames[value]??value;
const dateOnly=value=>String(value||'').slice(0,10);
const supplierBrand=p=>[p.supplier,p.brand].map(v=>String(v??'').trim()).filter(Boolean).join(' / ');
const productLabel=p=>[p.name,supplierBrand(p),p.model,p.specification].filter(Boolean).join(' · ');
function options(values,current){return values.map(v=>{let [id,label]=Array.isArray(v)?v:[v,v];return `<option value="${esc(id)}" ${String(id)===String(current)?'selected':''}>${esc(label)}</option>`;}).join('');}
function field(name,label,value='',type='text',choices=null,full=false,required=true){
  const attrs=`name="${esc(name)}" ${required?'required':''}`;
  let input=choices?`<select ${attrs}>${options(choices,value)}</select>`:type==='textarea'?`<textarea ${attrs} maxlength="2000">${esc(value)}</textarea>`:`<input ${attrs} type="${type}" value="${esc(value)}" maxlength="${type==='password'?128:300}" ${type==='password'?'autocomplete="new-password" minlength="6"':''}>`;
  return `<label class="${full?'full':''}">${esc(label)}${input}</label>`;
}
function table(headers,rows,empty='暂无记录',resizeKey='',orderKey=''){
  if(orderKey){columnOrder.register(orderKey,headers);const layout=columnOrder.plan(orderKey,headers);rows=columnOrder.reorderRows(rows,layout.indices);headers=layout.headers;}
  const sizing=resizeKey?columnSizing.layout(resizeKey,headers):{attributes:'',columns:''};
  return `${orderKey?`<div class="table-order-toolbar">${action('column-table','调整列顺序',orderKey)}</div>`:''}<div class="table-wrap"><table${sizing.attributes}${orderKey?` data-order-table="${esc(orderKey)}"`:''}>${sizing.columns}<thead><tr>${headers.map(h=>`<th${resizeKey||orderKey?` data-column-key="${esc(h)}"`:''}>${esc(h)}${resizeKey?columnSizing.handle(h):''}</th>`).join('')}</tr></thead><tbody>${rows.length?rows.join(''):`<tr><td colspan="${headers.length}" class="empty">${esc(empty)}</td></tr>`}</tbody></table></div>`;
}
function cells(values){return values.map(v=>`<td>${esc(v)}</td>`).join('');}
function action(name,label,id,cls=''){return `<button type="button" class="${cls}" data-action="${name}" data-id="${esc(id??'')}">${esc(label)}</button>`;}
function openDialog(title,intro,fields,onSubmit,submitText='确认保存'){
  $('#dialog').classList.remove('wide');
  dateCalculation++;lastCalculatedExpiry='';expiryCalculation=Promise.resolve();
  $('#dialog-title').textContent=title;$('#dialog-intro').textContent=intro;$('#dialog-fields').innerHTML=fields;$('#dialog-error').textContent='';
  $('#dialog-submit').hidden=!onSubmit;$('#dialog-submit').disabled=false;$('#dialog-submit').textContent=submitText;$('#dialog-submit').classList.remove('danger');dialogSubmit=onSubmit;
  $('#dialog-logout').hidden=!user?.must_change;
  document.querySelectorAll('#dialog [data-action="close-dialog"]').forEach(button=>button.hidden=!!user?.must_change);
  if(!$('#dialog').open)$('#dialog').showModal();
  setTimeout(()=>$('#dialog-fields input:not([readonly]),#dialog-fields select')?.focus(),0);
}
function closeDialog(){if(user?.must_change)return;$('#dialog').close();dialogSubmit=null;}
async function saved(message='已保存。'){
  $('#dialog').close();notice(message);
  try{await refresh();}catch(e){notice(message+' 页面暂未更新：'+e.message,true);}
}
function mutation(route,extra={},handler=null){
  const request_id=requestId(),generation=state.generation;
  return async data=>{const result=await api(route,{request_id,generation,...extra,...data});if(handler)await handler(result);else await saved();};
}
async function enter(data){
  authMode='workspace';user=data.user;csrf=data.csrf;version=data.version;lastInteraction=Date.now();
  $('#login-screen').hidden=true;$('#workspace').hidden=false;$('#identity').textContent=`${user.display_name} · ${roleNames[user.role]}`;$('#version').textContent='v'+version;
  $('#login-form').reset();
  if(user.must_change){changePassword(true);return;}
  if(!isAdmin()&&['users','backups','import'].includes(tab))tab='dashboard';
  await refresh();
}
function viewContext(){return loginEpoch+':'+tab+(tab==='stock'?':'+activeWarehouse:'');}
function beginView(options={}){return viewState.begin(viewContext(),options);}
function viewCurrent(ticket){return viewState.current(ticket,viewContext())&&!(ticket.automatic&&(viewState.busy()||$('#dialog').open||$('#column-order-dialog').open));}
function commitView(ticket,html){return viewCurrent(ticket)&&viewState.commit(ticket,viewContext(),html);}
function backgroundBlocked(){return user?.must_change||$('#dialog').open||$('#column-order-dialog').open||tab==='import'||viewState.busy();}
async function refresh({automatic=false}={}){
  if(!user||user.must_change||automatic&&backgroundBlocked())return;
  if(refreshing){if(automatic)return;await refreshing;return refresh();}
  const epoch=loginEpoch,view=viewState.revision();
  const work=(async()=>{
    try{
      const next=await api('state');
      // A response may arrive after a drag, dialog or navigation has started.
      if(epoch!==loginEpoch||automatic&&(backgroundBlocked()||view!==viewState.revision()))return;
      state=next;$('#connection').textContent='已连接主机';$('#connection').style.color='';$('#save-status').textContent='自动保存 · 最近更新：'+(state.last_change||'暂无操作');
      renderMetrics();renderTabs();await renderTab({automatic});
    }catch(e){if(epoch!==loginEpoch)return;$('#connection').textContent='连接未更新';$('#connection').style.color='var(--red)';throw e;}
  })();
  refreshing=work;
  try{await work;}finally{if(refreshing===work)refreshing=false;}
}
function renderMetrics(){
  const m=state.metrics;
  viewState.update($('#metrics'),[['在用商品',m.products,'products'],['在库批次 / 库位',m.positions,'stock'],['库存不足',m.low,'low'],['已过期 / 临期',m.expired+' / '+m.near,'expiry']].map(([label,value,target])=>`<button class="metric" data-action="metric" data-id="${target}"><div><small>${label}</small><span class="value">${value}</span></div><span class="arrow">›</span></button>`).join(''));
}
function renderTabs(){
  const tabs=[['dashboard','库存看板'],['stock','库存与操作'],['products','产品'],['customers','客户'],['shipments','发货单'],['log','出入库记录']];
  if(isAdmin())tabs.push(['import','批量导入'],['backups','备份管理'],['users','账号管理']);
  viewState.update($('#tabs'),tabs.map(([id,name])=>`<button data-action="tab" data-id="${id}" class="${tab===id?'active':''}" aria-current="${tab===id?'page':'false'}">${name}</button>`).join(''));
}
async function renderTab(options={}){
  if(!state)return;
  if(tab==='stock')renderStock(options);else if(tab==='products')renderProducts(options);else if(tab==='dashboard')await renderDashboard(options);
  else if(tab==='customers')await renderCustomers(options);else if(tab==='shipments')await renderShipments(options);else if(tab==='disposals')await renderDisposals(options);else if(tab==='log')await renderLog(options);else if(tab==='users')await renderUsers(options);else if(tab==='backups')await renderBackups(options);else renderImport(options);
}
function stockClass(p){return p.is_expired?'expired':p.is_near?'near':'';}
function alertBadge(label,danger=false){return `<span class="stock-alert ${danger?'stock-alert-danger':'stock-alert-warning'}">${esc(label)}</span>`;}
function stockAlert(p){
  // Days and warning flags come from the host, just like the row colour.
  const days=Number.isInteger(p.days_remaining)?p.days_remaining:null;
  if(p.is_expired)return alertBadge(days!==null&&days<0?`已过期 ${-days} 天`:'已过期',true);
  if(p.is_near)return alertBadge(days===0?'今天到期':days!==null&&days>0?`临期 · ${days} 天后到期`:'临期');
  return '';
}
function stockProductCell(p){
  const alert=stockAlert(p);
  return `<td class="stock-product-cell"><span class="stock-product-name">${esc(p.name)}</span>${alert?`<div class="stock-alert-list">${alert}</div>`:''}</td>`;
}
function stockRows(){return warehouseRows();}
function renderStock(options={}){renderWarehouseStock(options);}
function renderStockTable(){renderWarehouseTable();}
function position(){const p=state.positions.find(p=>p.id===selected);if(!p)throw new Error('请先在库存表中选择一个批次。');return p;}
async function receipt(){return warehouseReceipt();}
async function calculateReceiptExpiry(){
  const production=$('#dialog-fields [name="production_date"]'),duration=$('#dialog-fields [name="shelf_life_value"]'),unit=$('#dialog-fields [name="shelf_life_unit"]'),expiry=$('#dialog-fields [name="expiry"]');
  if(!production||!duration||!expiry)return;
  const current=++dateCalculation;
  if(!production.value||!duration.value){if(expiry.value===lastCalculatedExpiry)expiry.value='';lastCalculatedExpiry='';return;}
  try{
    const result=await api('dates/expiry?'+new URLSearchParams({production_date:production.value,shelf_life_value:duration.value,shelf_life_unit:unit.value}));
    if(current!==dateCalculation||!$('#dialog').open)return;
    expiry.value=result.expiry;lastCalculatedExpiry=result.expiry;$('#dialog-error').textContent='';
  }catch(e){if(current===dateCalculation&&$('#dialog').open)$('#dialog-error').textContent=e.message;throw e;}
}
function stockOperation(kind){return warehouseOperation(kind);}
function renderProducts(viewOptions={}){
  const ticket=beginView(viewOptions);
  commitView(ticket,`<div class="toolbar"><h3>产品</h3>${canWrite()?action('new-product','新增商品'):''}<span class="spacer"></span></div><div class="filters"><input type="search" id="product-search" placeholder="搜索商品、供应商或品牌" value="${esc(filters.product)}"><label class="check"><input type="checkbox" id="product-archived" ${filters.archived?'checked':''}>显示已停用商品</label></div><div id="product-table">${productTableMarkup()}</div>`);
}
function renderProductTable(){
  viewState.invalidate();viewState.update($('#product-table'),productTableMarkup(),{resetScroll:true});
}
function productTableMarkup(){
  const q=filters.product.toLowerCase(),rows=state.products.filter(p=>(filters.archived||!p.archived)&&[p.name,p.model,p.specification,p.supplier,p.brand].join(' ').toLowerCase().includes(q));
  return table(['商品名称','供应商/品牌','型号','规格','可用数量','单位','类别','状态','操作'],rows.map(p=>`<tr data-view-row="product-${p.id}">${cells([p.name,supplierBrand(p)||'—',p.model,p.specification,p.available,p.unit,p.category,p.archived?'已停用':'在用'])}<td><div class="row-actions">${action('detail','详情',p.id)}${canEditProduct(p)?action('edit-product','编辑',p.id):''}${isAdmin()?action(p.archived?'restore-product':'remove-product',p.archived?'恢复使用':'删除 / 停用',p.id,p.archived?'':'danger'):''}</div></td></tr>`),'暂无记录','','products');
}
function productForm(id){
  const p=id?state.products.find(p=>p.id===Number(id)):{};
  if(id&&(!p||!canEditProduct(p)))throw new Error('已有出入库记录的商品仅管理员可编辑。');
  const send=mutation('product/save',{id:id?Number(id):null,expected_product:id?p:null});
  const intro=p.has_records?'基础单位仅作名称修改，库存数量按原值显示。':'到期提醒填 0 表示当天提醒；低库存提醒填 0 表示关闭。';
  openDialog(id?'编辑商品':'新增商品',intro,
    field('name','商品名称',p.name)+field('model','型号',p.model,'text',null,false,false)+field('specification','规格',p.specification,'text',null,false,false)+field('supplier','供应商',p.supplier,'text',null,false,false)+field('brand','品牌',p.brand,'text',null,false,false)+
    field('category','类别',p.category||'产品')+field('unit','基础单位',p.unit||'件')+field('minimum','低库存提醒数量',p.minimum||'0')+field('expiry_warning_days','到期提醒提前天数',p.expiry_warning_days??30,'number')+
    field('notes','备注',p.notes,'textarea',null,true,false),values=>send({values}));
}
async function detail(id){
  const data=await api('product/detail?id='+id),p=data.product;
  const content=`<div class="full"><dl class="key-value"><dt>供应商/品牌</dt><dd>${esc(supplierBrand(p)||'—')}</dd><dt>型号 / 规格</dt><dd>${esc(p.model)} / ${esc(p.specification)}</dd><dt>类别 / 单位</dt><dd>${esc(p.category)} / ${esc(p.unit)}</dd><dt>到期提醒</dt><dd>提前 ${esc(p.expiry_warning_days)} 天</dd><dt>备注</dt><dd>${esc(p.notes||'—')}</dd></dl></div><div class="detail-table"><h3>批次与位置</h3>${table(['仓库','库位','数量','状态','处理属性','批号','生产日期','有效期','到期日期'],data.positions.map(r=>`<tr>${cells([r.warehouse,r.location,r.quantity+' '+r.unit,stockStatusLabel(r.status),r.disposition||'—',r.lot||'—',r.production_date||'—',r.shelf_life||'—',r.expiry||'—'])}</tr>`),'暂无记录','','product-positions')}</div><div class="detail-table"><h3>最近商品维护记录</h3>${table(['时间','操作人','内容'],data.history.map(r=>`<tr>${cells([dateOnly(r.created_at),r.operator])}<td class="wrap">${esc(r.details)}</td></tr>`),'暂无记录','','product-history')}</div>`;
  openDialog(p.name,'商品详情',content,null);
}
async function productAction(id,restore=false){
  const data=await api('product/detail?id='+id),p=data.product;
  if(!restore&&data.removal.has_stock)throw new Error('该商品仍有库存，不能删除或停用。');
  const verb=restore?'恢复使用':data.removal.action==='archive'?'停用商品':'删除商品';
  const intro=`${productLabel(p)}\n${restore?'恢复后可继续入出库。':data.removal.action==='archive'?'档案和历史流水会保留。':'此商品没有库存流水，将删除档案。'}操作前会生成保护备份。`;
  openDialog(verb,intro,field('reason','操作原因','','textarea',null,true),mutation(restore?'product/restore':'product/remove',{id:Number(id),revision:data.revision,action:data.removal.action}),verb);
}
async function renderLog(viewOptions={}){
  const ticket=beginView(viewOptions);
  const query=new URLSearchParams({page:filters.page,search:filters.log,kind:filters.kind});const data=await api('movements?'+query);if(!viewCurrent(ticket))return;
  movementRows=data.rows;
  commitView(ticket,`<div class="toolbar"><h3>出入库记录</h3><span class="spacer"></span>${isAdmin()?action('export-log','导出筛选结果'):''}</div><div class="filters"><input type="search" id="log-search" placeholder="搜索商品、合同号或供应商" value="${esc(filters.log)}"><select id="log-kind">${options([['','全部类型'],'入库','出库',['出库撤回','出库撤销'],'划出','划入','盘点调整'],filters.kind)}</select>${action('search-log','查询')}</div>${table(['商品名称','供应商/品牌','型号','规格','数量变动','变动后数量','单位','日期','类型','操作','合同号','仓库','库位','批号','用途','操作人','对象','备注','生产日期','有效期','到期日期'],data.rows.map(r=>`<tr data-view-row="movement-${r.id}">${cells([r.name,supplierBrand(r)||'—',r.model,r.specification,r.quantity,r.balance,r.unit,r.movement_date||dateOnly(r.created_at),r.kind_label])}<td>${canWrite()&&r.kind==='出库'&&!r.issue_cancelled&&r.delta_milli<0?action('withdraw-issue','撤销出库',r.id):'—'}</td>${cells([r.contract_no||'—',r.warehouse,r.location,r.lot||'—',r.reason,r.operator,r.counterparty,r.note,r.production_date||'—',r.shelf_life||'—',r.expiry||'—'])}</tr>`),'暂无记录','','movements')}<div class="pagination"><span>共 ${data.count} 条 · 第 ${data.page} / ${Math.max(1,Math.ceil(data.count/100))} 页</span><button data-action="log-prev" ${data.page<=1?'disabled':''}>上一页</button><button data-action="log-next" ${data.page*100>=data.count?'disabled':''}>下一页</button></div>`);
}
function changePassword(required=false){
  openDialog(required?'设置自己的密码':'修改我的密码',required?'请设置新密码，完成后重新登录。':'修改后，本账号需在所有设备上重新登录。',
    field('current_password','当前密码','','password',null,true)+field('new_password','新密码（至少 6 位）','','password',null,true)+field('confirm_password','再次输入新密码','','password',null,true),async data=>{if(data.new_password!==data.confirm_password)throw new Error('两次新密码不一致。');await api('auth/password',data);showLogin('密码已修改，请使用新密码登录。');},'修改密码');
}
async function renderUsers(viewOptions={}){
  const ticket=beginView(viewOptions);
  const [data,audit]=await Promise.all([api('users'),api('audit')]);if(!viewCurrent(ticket))return;window.accountRows=data.users;
  commitView(ticket,`<div class="toolbar"><h3>账号管理</h3>${action('new-user','新增账号')}<span class="spacer"></span></div>${table(['账号','姓名','角色','状态','密码状态','操作'],data.users.map(u=>`<tr data-view-row="user-${u.id}">${cells([u.username,u.display_name,roleNames[u.role],u.active?'启用':'停用',u.must_change?'首次登录需改密码':'已设置'])}<td><div class="row-actions">${action('edit-user','编辑账号',u.id)}${u.id!==user.id?action('delete-user','删除账号',u.id,'danger'):''}</div></td></tr>`),'暂无记录','','users')}<div class="section-title"><h3>最近账号与操作记录</h3><small>显示最近 300 条</small></div>${table(['时间','人员','操作','说明','访问地址'],audit.rows.map(r=>`<tr data-view-row="audit-${r.id}">${cells([r.time,r.actor,r.action])}<td class="wrap audit-detail">${esc(r.detail)}</td>${cells([r.address])}</tr>`),'暂无记录','','audit')}`);
}
function userForm(id){
  const u=id?window.accountRows.find(u=>u.id===Number(id)):{};
  if(!u)return;
  const own=id&&u.id===user.id;
  openDialog(own?'修改我的账号':id?'编辑账号':'新增账号',own?'保存后需重新登录。':id?'保存后，该账号需重新登录。':'初始密码需在首次登录时修改。',
    field('username','账号',u.username)+field('display_name','姓名',u.display_name)+
    (own?'':field('role','角色',u.role||'viewer','text',Object.entries(roleNames))+(id?field('active','状态',u.active,'text',[[1,'启用'],[0,'停用']]):'')+
    field('password',id?'重置密码（不修改请留空）':'初始密码（至少 6 位）','','password',null,true,!id))+
    field('current_password','管理员当前密码','','password',null,true),
    async data=>{
      if(id){data.id=Number(id);data.expected_user=u;if('active' in data)data.active=Number(data.active);if(!data.password)delete data.password;}
      const result=await api('users/save',data);
      if(result.reauthenticate){showLogin();$('#login-form').elements.username.value=result.username;$('#login-info').textContent='账号资料已保存，请重新登录。';$('#login-form').elements.password.focus();}
      else await saved('账号设置已保存。');
    });
  $('#dialog-fields [name="username"]').maxLength=32;$('#dialog-fields [name="username"]').minLength=3;
  $('#dialog-fields [name="display_name"]').maxLength=60;
}
function deleteUser(id){
  const target=window.accountRows.find(row=>row.id===Number(id));
  if(!isAdmin()||!target||target.id===user.id)return;
  openDialog('删除账号',`删除 ${target.display_name}（${target.username}）？\n删除后无法登录，历史库存及操作记录保留。`,
    field('current_password','管理员当前密码','','password',null,true),
    async data=>{await api('users/delete',{...data,id:target.id,username:target.username});await saved('账号已删除。');},'确认删除账号');
  $('#dialog-submit').classList.add('danger');
}
async function renderBackups(viewOptions={}){
  const ticket=beginView(viewOptions);
  const data=await api('backups');if(!viewCurrent(ticket))return;
  commitView(ticket,`<div class="toolbar"><h3>自动备份</h3>${action('backup-now','立即备份')}<span class="spacer"></span><span class="${data.status.error?'error':'status-good'}">${esc(data.status.message)} ${esc(data.status.last_success||'')}</span></div><div class="panel"><label>主机备份目录</label><div class="toolbar"><input class="directory" id="backup-directory" value="${esc(data.directory)}" aria-label="主机备份目录">${action('backup-location','保存位置')}</div><p class="hint">每分钟检查一次，有变化时备份。</p>${data.status.error?`<p class="error">${esc(data.status.error)}</p>`:''}</div><div class="section-title"><h3>历史备份</h3><small>最近 100 份，不自动清理</small></div>${table(['备份文件','时间','大小','操作'],data.files.map(f=>`<tr data-view-row="backup-${esc(f.name)}">${cells([f.name,f.time,(f.bytes/1024).toFixed(1)+' KB'])}<td><div class="row-actions">${action('backup-download','下载',f.name)}${action('backup-restore','恢复库存',f.name,'danger')}</div></td></tr>`),'暂无记录','','backups')}`);
}
function restoreBackup(name){
  openDialog('恢复库存备份',`所选备份：${name}\n恢复将回退之后的商品、库存及业务记录，账号和权限保留。恢复前自动备份，完成后需重新登录。`,field('confirmation','输入“恢复库存”确认','','text',null,true)+field('current_password','管理员当前密码','','password',null,true),async data=>{await api('backup/restore',{...data,name});showLogin('库存已恢复，请重新登录。');},'确认恢复库存');
}
function renderImport(viewOptions={}){
  const ticket=beginView(viewOptions);
  commitView(ticket,`<div class="toolbar"><h3>Excel / CSV 导入</h3><span class="spacer"></span>${action('import-template','下载空白模板')}</div><div class="panel"><div class="filters"><label>类型<select id="import-mode">${options([['商品资料','产品'],['期初库存','期初库存']],window.importMode||'商品资料')}</select></label><label>工作表<input id="import-sheet" placeholder="留空使用第一张表" value="${esc(window.importSheet||'')}"></label><label class="check"><input type="checkbox" id="import-update" ${window.importUpdate?'checked':''}>允许更新已有商品</label></div><div class="toolbar"><input type="file" id="import-file" accept=".csv,.xlsx" aria-label="选择导入文件">${action('import-preview','读取并预览')}</div><p class="hint">支持 XLSX / CSV，最大 5 MB。期初库存仅限无流水的明细。</p><div id="import-result"></div></div>`);if(importPlan)renderPreview();
}
function renderPreview(){
  const p=importPlan;if(!p)return;
  const start=(previewPage-1)*100,rows=p.rows.slice(start,start+100);
  $('#import-result').innerHTML=`<div class="import-summary"><span>待写入 ${p.write_count} 行</span><span>跳过 ${p.skip_count} 行</span><span class="${p.error_count?'error':''}">错误 ${p.error_count} 行</span><span>工作表：${esc(p.sheet)}</span></div>${p.problems.map(v=>`<p class="error">${esc(v)}</p>`).join('')}${table(['原行号','处理','内容','问题'],rows.map(r=>`<tr>${cells([r.number,r.action])}<td class="wrap">${esc(Object.entries(r.values).filter(([key])=>key!=='sku').map(([key,value])=>key==='status'?stockStatusLabel(value):value).join(' · '))}</td><td class="wrap error">${esc(r.errors.join('；'))}</td></tr>`),'暂无记录','','import-preview')}<div class="pagination"><span>第 ${previewPage} / ${Math.max(1,Math.ceil(p.rows.length/100))} 页</span><button data-action="preview-prev" ${previewPage<=1?'disabled':''}>上一页</button><button data-action="preview-next" ${start+100>=p.rows.length?'disabled':''}>下一页</button><button data-action="import-confirm" class="primary" ${p.can_import?'':'disabled'}>确认导入 ${p.write_count} 行</button></div>`;
}
async function previewImport(){
  const file=$('#import-file').files[0]||importFile;if(!file)throw new Error('请先选择文件。');if(file.size>5*1024*1024)throw new Error('文件不能超过 5 MB。');
  importFile=file;window.importMode=$('#import-mode').value;window.importSheet=$('#import-sheet').value;window.importUpdate=$('#import-update').checked;
  const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
  importPlan=await api('import/preview',{filename:file.name,content:btoa(binary),mode:window.importMode,sheet:window.importSheet,update_existing:window.importUpdate});
  importPlan.request_id=requestId();importPlan.generation=state.generation;previewPage=1;renderPreview();
}
async function download(path){
  const link=document.createElement('a');
  const delivery=path.startsWith('shipment/pdf')||path.startsWith('shipment/word');
  if(!path.startsWith('export/')&&!delivery){link.href='/api/'+path;link.download='';document.body.append(link);link.click();link.remove();return;}
  const epoch=loginEpoch;let response;
  try{response=await fetch('/api/'+path,{credentials:'same-origin'});}
  catch(e){throw new Error('暂时无法连接主机，请连接恢复后重新导出。');}
  if(epoch!==loginEpoch)throw new Error('登录身份已变化，请重新导出。');
  if(!response.ok){const result=await response.json();if(response.status===401)showLogin(result.error);throw new Error(result.error||'导出未完成。');}
  const data=await response.blob();if(epoch!==loginEpoch)throw new Error('登录身份已变化，请重新导出。');
  const saved=response.headers.get('X-Export-Saved');
  const disposition=response.headers.get('Content-Disposition')||'',filename=disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  link.href=URL.createObjectURL(data);link.download=saved?decodeURIComponent(saved):filename?decodeURIComponent(filename):delivery?'送货单.pdf':'导出.csv';document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  if(response.headers.get('X-Export-Warning'))notice('已开始下载；主机导出文件夹写入失败，单据仍保存在主机数据中。',true);
  else notice('已保存至主机“导出文件”并开始下载：'+link.download);
}

$('#login-form').addEventListener('submit',async event=>{event.preventDefault();loginEpoch++;const button=event.submitter;button.disabled=true;$('#login-error').textContent='';$('#login-info').textContent='';try{await enter(await api('auth/login',Object.fromEntries(new FormData(event.target))));}catch(e){if(authMode==='login')$('#login-error').textContent=e.message;}finally{button.disabled=false;}});
$('#register-form').addEventListener('submit',async event=>{
  event.preventDefault();const button=event.submitter;button.disabled=true;$('#register-error').textContent='';
  const data=Object.fromEntries(new FormData(event.target)),epoch=loginEpoch;
  try{
    if(data.password!==data.confirm_password)throw new Error('两次输入的密码不一致。');
    const result=await api('auth/register',data);showLogin();$('#login-form').elements.username.value=result.username;
    $('#login-info').textContent='注册成功，请登录。';$('#login-form').elements.password.focus();
  }catch(e){if(authMode==='register'&&epoch===loginEpoch)$('#register-error').textContent=e.message;}
  finally{button.disabled=false;}
});
$('#dialog-form').addEventListener('submit',async event=>{event.preventDefault();if(!dialogSubmit)return;const button=$('#dialog-submit');button.disabled=true;$('#dialog-error').textContent='';try{await dialogSubmit(Object.fromEntries(new FormData(event.target)));}catch(e){$('#dialog-error').textContent=e.message;}finally{button.disabled=false;}});
$('#dialog').addEventListener('cancel',event=>{if(user?.must_change)event.preventDefault();});
document.addEventListener('input',event=>{if(event.target.id==='stock-search'){filters.stock=event.target.value;renderStockTable();}if(event.target.id==='product-search'){filters.product=event.target.value;renderProductTable();}});
document.addEventListener('change',async event=>{
  const el=event.target;try{
    if(['production_date','shelf_life_value','shelf_life_unit'].includes(el.name)){expiryCalculation=calculateReceiptExpiry();await expiryCalculation;}
    if(el.name==='expiry'){dateCalculation++;lastCalculatedExpiry='';expiryCalculation=Promise.resolve();}
    if(el.id==='stock-status'){filters.status=el.value;renderStockTable();}if(el.id==='stock-zero'){filters.zero=el.checked;renderStockTable();}if(el.id==='product-archived'){filters.archived=el.checked;renderProductTable();}
    if(['report-product','report-warehouse','report-days'].includes(el.id)){filters.pid=$('#report-product').value;filters.warehouse=$('#report-warehouse').value;filters.location='';filters.days=Number($('#report-days').value);await renderDashboard();}
    if(el.id.startsWith('import-')&&el.id!=='import-result'){importPlan=null;$('#import-result').innerHTML='';}
  }catch(e){notice(e.message,true);}
});
document.addEventListener('input',event=>{if(event.target.name==='expiry'){dateCalculation++;lastCalculatedExpiry='';expiryCalculation=Promise.resolve();}});
document.addEventListener('click',async event=>{
  const row=event.target.closest('[data-row]');if(row&&!event.target.closest('button')){selected=Number(row.dataset.row);document.querySelectorAll('[data-row]').forEach(r=>r.classList.toggle('selected',r===row));return;}
  const button=event.target.closest('[data-action]');if(!button||button.disabled)return;
  const a=button.dataset.action,id=button.dataset.id;
  try{
    if(a==='show-register')showRegistration();else if(a==='show-login'){showLogin();$('#login-form').elements.username.focus();}
    else if(a==='tab'){tab=id;selected=null;renderTabs();await renderTab();}
    else if(a==='refresh')await refresh();else if(a==='logout'){await api('auth/logout',{});showLogin();}
    else if(a==='password')changePassword();else if(a==='close-dialog')closeDialog();
    else if(a==='column-order'){if(id==='stock')stockColumnSettings();else if(id==='attention')attentionColumnSettings();}
    else if(a==='column-table')columnOrder.openTable(id);
    else if(a==='column-cancel')columnOrder.cancel();
    else if(a==='column-up'||a==='column-down')columnOrder.step(id,a==='column-up'?-1:1);
    else if(a==='column-reset')columnOrder.reset();
    else if(a==='receipt')await receipt();else if(a==='issue'||a==='count')stockOperation(a);
    else if(a==='clear-stock'){filters.stock='';filters.status='';filters.zero=false;warehouseDisposition='';renderStock({resetScroll:true,resetDrafts:true});}
    else if(a==='new-product')productForm();else if(a==='edit-product')productForm(id);else if(a==='withdraw-issue')await withdrawIssue(id);else if(a==='detail')await detail(id);
    else if(a==='remove-product')await productAction(id);else if(a==='restore-product')await productAction(id,true);
    else if(a==='search-log'){filters.log=$('#log-search').value;filters.kind=$('#log-kind').value;filters.page=1;await renderLog({resetScroll:true,resetDrafts:true});}
    else if(a==='log-prev'||a==='log-next'){filters.page+=a==='log-prev'?-1:1;await renderLog({resetScroll:true});}
    else if(a==='attention-filter'){filters.attention=id;viewState.invalidate();viewState.update($('#dashboard-attention'),attentionMarkup(),{resetScroll:true});}
    else if(a==='chart'){filters.chart=id;await renderDashboard();}else if(a==='collapse'){filters.collapsed=!filters.collapsed;await renderDashboard();}else if(a==='report-refresh')await renderDashboard();
    else if(a==='metric'){tab=id==='products'?'products':id==='stock'?'stock':'dashboard';if(tab==='dashboard'){filters.pid='';filters.location='';filters.warehouse='';filters.attention=id==='low'?'low':'expiry';filters.collapsed=true;}renderTabs();await renderTab();}
    else if(a==='export-stock'){button.disabled=true;await download('export/stock');}else if(a==='export-log'){button.disabled=true;await download('export/movements?'+new URLSearchParams({search:filters.log,kind:filters.kind}));}
    else if(a==='export-trend'){button.disabled=true;await download('export/trend?'+new URLSearchParams({days:filters.days,product_id:filters.pid,warehouse:filters.warehouse}));}
    else if(a==='new-user')userForm();else if(a==='edit-user')userForm(id);else if(a==='delete-user')deleteUser(id);
    else if(a==='backup-now'){button.disabled=true;await api('backup/run',{});await renderBackups();notice('备份已完成。');}
    else if(a==='backup-location'){const r=await api('backup/location',{directory:$('#backup-directory').value});await renderBackups({resetDrafts:true});notice(r.status.error?'位置已保存，但首次备份未完成：'+r.status.error:'备份位置已保存。',!!r.status.error);}
    else if(a==='backup-download')download('backup/download?name='+encodeURIComponent(id));else if(a==='backup-restore')restoreBackup(id);
    else if(a==='import-template')download('import/template?mode='+encodeURIComponent($('#import-mode').value));
    else if(a==='import-preview'){button.disabled=true;await previewImport();}
    else if(a==='preview-prev'||a==='preview-next'){previewPage+=a==='preview-prev'?-1:1;renderPreview();}
    else if(a==='import-confirm'){button.disabled=true;const p=importPlan;const r=await api('import/apply',{token:p.token,request_id:p.request_id,generation:p.generation});importPlan=null;importFile=null;notice(`导入完成：写入 ${r.imported} 行，跳过 ${r.skipped} 行。`);await refresh();}
  }catch(e){notice(e.message,true);}finally{if(button.isConnected)button.disabled=false;}
});
for(const event of ['pointerdown','keydown','scroll'])document.addEventListener(event,()=>lastInteraction=Date.now(),{passive:true,capture:true});
setInterval(async()=>{if(!user)return;if(Date.now()-lastInteraction>=30*60*1000){await api('auth/logout',{}).catch(()=>{});showLogin('30 分钟没有操作，请重新登录。');return;}if(backgroundBlocked())return;try{await refresh({automatic:true});}catch(e){notice(e.message,true);}},10000);
const initialLoginEpoch=loginEpoch;
api('auth/me').then(data=>{if(authMode==='login'&&loginEpoch===initialLoginEpoch)return enter(data);}).catch(()=>{if(authMode==='login'&&loginEpoch===initialLoginEpoch)showLogin();});
