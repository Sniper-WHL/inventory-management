'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
let checks=0;
const verify=(value,message)=>{assert.ok(value,message);checks++;};
function environment(storage=new Map(),unavailable=false){
  const list={innerHTML:'',scrollTop:120},orderDialog={open:false,showModal(){this.open=true;},close(){this.open=false;}},parentDialog={open:true,content:'keep product details'};
  const document={addEventListener(){},querySelector:s=>s==='#column-order-list'?list:s==='#column-order-dialog'?orderDialog:s==='#dialog'?parentDialog:null,querySelectorAll:()=>[]};
  const context=vm.createContext({console,document,URLSearchParams,Date,localStorage:{getItem:key=>{if(unavailable)throw Error('blocked');return storage.get(key)||null;},setItem:(key,value)=>{if(unavailable)throw Error('blocked');storage.set(key,value);}}});
  vm.runInContext(`const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    const viewState={invalidate(){}};let savedSubmit,refreshed=0,message='',selected=1;let filters={stock:'',status:'',zero:false,pid:'',warehouse:'',attention:'all'};let state={positions:[],attention:[]};
    function openDialog(a,b,c,submit){savedSubmit=submit;} function closeDialog(){} function notice(text){message=text;}
    function action(name,text,id){return '<button>'+esc(text)+'</button>';} function cells(values){return values.map(v=>'<td>'+esc(v)+'</td>').join('');}
    function table(headers,rows){return {headers,rows};} function supplierBrand(p){return [p.supplier,p.brand].filter(Boolean).join(' / ');}
    function stockClass(){return '';} function stockProductCell(p){return '<td>'+esc(p.name)+'</td>';} function stockStatusLabel(s){return s;}
    function renderStock(){refreshed++;}`,context);
  for(const file of ['column-order.js','business.js','dashboard.js'])vm.runInContext(fs.readFileSync('lan_web/'+file,'utf8'),context);
  return {storage,run:code=>vm.runInContext(code,context)};
}
async function main(){
  const storage=new Map(),e=environment(storage);
  e.run(`columnOrder.register('products',['商品名称','型号','操作']);columnOrder.openTable('products');`);
  verify(e.run(`document.querySelector('#column-order-dialog').open`),'A dedicated order dialog opens above a detail dialog');
  verify(e.run(`document.querySelector('#dialog').open&&document.querySelector('#dialog').content==='keep product details'`),'Opening settings preserves the existing product dialog');
  e.run(`columnOrder.step('操作',-1);columnOrder.step('操作',-1);columnOrder.commit()`);
  verify(e.run(`columnOrder.plan('products',['商品名称','型号','操作']).headers[0]`)==='操作','A general table saves its own preference');
  verify(e.run(`!document.querySelector('#column-order-dialog').open&&document.querySelector('#dialog').open`),'Saving settings returns to the original detail dialog');
  verify(e.run(`columnOrder.plan('customers',['客户名称','联系人']).headers[0]`)==='客户名称','Customer settings remain independent from product settings');
  const defaults=e.run('JSON.stringify(stockVisibleColumns())');
  verify(e.run(`JSON.stringify(columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers)`)===defaults,'Default columns remain ordered and include location');
  e.run(`stockColumnSettings();for(let i=0;i<6;i++)columnOrder.step('库位',-1);`);
  verify(e.run(`columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers[0]`)==='商品名称','Unsaved dialog edits must not change the displayed table');
  await e.run('columnOrder.commit()');
  verify(e.run(`columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers[0]`)==='库位','Saving applies the chosen first column');
  verify(e.run('refreshed')===1,'Saving triggers one screen refresh');
  verify(e.run(`columnOrder.plan('attention',attentionColumnNames).headers[0]`)==='商品名称','Stock and attention preferences are independent');
  const reopened=environment(storage);
  verify(reopened.run(`columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers[0]`)==='库位','Column order survives opening a new browser page');
  e.run(`activeWarehouse='不合格品仓库'`);
  verify(e.run(`columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers.includes('处理属性')`),'Switching to unqualified stock includes its extra column');
  verify(e.run(`columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers.length`)===14,'Warehouse switching neither loses nor duplicates columns');
  e.run(`activeWarehouse='合格品仓库';stockColumnSettings();columnOrder.step('数量',-1);stockColumnSettings();`);await e.run('columnOrder.commit()');
  verify(e.run(`columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers[0]`)==='库位','Closing an unsaved edit preserves the saved order');
  e.run('stockColumnSettings();columnOrder.reset()');await e.run('columnOrder.commit()');
  verify(e.run(`JSON.stringify(columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers)`)===defaults,'Restore default resets the complete layout');
  const broken=environment(new Map([['inventory.column-order.v1.stock','{bad json']]));
  verify(broken.run(`columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers.length`)===13,'Corrupt browser settings do not break inventory');
  const stale=environment(new Map([['inventory.column-order.v1.stock',JSON.stringify(['库位','不存在的旧列','库位','商品名称'])]]));
  const names=JSON.parse(stale.run(`JSON.stringify(columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers)`));
  verify(names.length===13&&new Set(names).size===13&&names[0]==='库位','Old settings discard unknown/duplicate columns and include new columns');
  const blocked=environment(new Map(),true);blocked.run(`stockColumnSettings();columnOrder.step('库位',-1);`);await blocked.run('columnOrder.commit()');
  verify(blocked.run(`columnOrder.plan('stock',stockVisibleColumns(),stockColumnNames).headers.indexOf('库位')`)===5,'Sorting still works when browser persistence is blocked');
  verify(blocked.run('message').includes('无法保存'),'The user is told when browser settings cannot persist');
  e.run(`state.positions=[{id:1,warehouse:'合格品仓库',amount:1000,name:'模拟产品',supplier:'模拟供应商',brand:'模拟品牌',model:'MODEL-A',specification:'SPEC-A',quantity:'1',unit:'件',location:'仓2',lot:'LOT-A',status:'合格',production_date:'2026-01-01',shelf_life:'1年',expiry:'2027-01-01',receipt_note:'<测试备注>'}];stockColumnSettings();for(let i=0;i<6;i++)columnOrder.step('库位',-1);`);await e.run('columnOrder.commit()');
  const stock=JSON.parse(e.run('JSON.stringify(warehouseTableMarkup())'));
  verify(stock.headers[0]==='库位'&&stock.rows[0].includes('<td>仓2</td>'),'The reordered location cell is present');
  const cells=[...stock.rows[0].matchAll(/<td[^>]*>(.*?)<\/td>/g)].map(m=>m[1]);
  for(const [name,value] of [['库位','仓2'],['商品名称','模拟产品'],['批号','LOT-A'],['型号','MODEL-A'],['备注','&lt;测试备注&gt;']])verify(cells[stock.headers.indexOf(name)]===value,'Values stay matched to '+name+' after column reordering');
  e.run(`state.attention=[{type:'临期',product_id:1,position_id:1,name:'模拟产品',warehouse:'合格品仓库',location:'仓1',lot:'LOT-A',detail:'临期'}, {type:'临期',product_id:1,position_id:2,name:'模拟产品',warehouse:'合格品仓库',location:'仓2',lot:'LOT-A',detail:'临期'}, {type:'库存不足',product_id:2,position_id:null,name:'另一模拟产品',warehouse:'',location:'',lot:'',detail:'可用 0 件'}];`);
  const attention=JSON.parse(e.run('JSON.stringify(attentionMarkup())'));
  // attentionMarkup returns HTML, while its table helper exposes row data here.
  verify(attention.includes('attention-table'),'The attention table still renders');
  e.run(`table=(headers,rows)=>JSON.stringify({headers,rows});`);
  const markup=e.run('attentionMarkup()');
  verify(markup.includes('仓1')&&markup.includes('仓2'),'Pending items distinguish identical lots in different locations');
  verify(markup.includes('全部库位'),'Product-level shortages are not assigned to an arbitrary location');
  console.log(checks+' column ordering, persistence and location checks passed');
}
main().catch(e=>{console.error(e);process.exitCode=1;});
