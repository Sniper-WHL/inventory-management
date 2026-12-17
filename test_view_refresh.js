'use strict';
// Deferred responses reproduce slow-network races without touching a database.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
let checks=0;
function environment(){
  const elements=new Map(),events={document:{},window:{}};
  const document={activeElement:{matches:()=>false},addEventListener(n,fn){(events.document[n]??=[]).push(fn);},
    querySelector(s){if(!elements.has(s))elements.set(s,{open:false,style:{},addEventListener(){}});return elements.get(s);}};
  const window={addEventListener(n,fn){(events.window[n]??=[]).push(fn);}};
  const context=vm.createContext({console,document,window,URLSearchParams,Date,setTimeout:()=>{},setInterval:()=>{},fetch:()=>new Promise(()=>{})});
  for(const file of ['view-state.js','column-order.js','dashboard.js','app.js','business.js'])vm.runInContext(fs.readFileSync('lan_web/'+file,'utf8'),context);
  vm.runInContext(`user={id:1,role:'admin'};state={};tab='log';let pending=[],commits=[];
    api=path=>new Promise((resolve,reject)=>pending.push({path,resolve,reject}));
    viewState.commit=(ticket,context,html)=>{commits.push(html);return true;};`,context);
  return {context,events,document,run:code=>vm.runInContext(code,context)};
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function ok(test,message){assert.ok(test,message);checks++;}
async function main(){
  {
    const e=environment();e.run(`state={products:[],positions:[],attention:[]};tab='dashboard';filters.warehouse='合格品仓库';var oldWarehouse=renderDashboard();filters.warehouse='不合格品仓库';var newWarehouse=renderDashboard();
      var report={days:7,start:'2026-11-04',end:'2026-11-10',unit:'条',quantity_mode:false,record_totals:{inbound:1,outbound:0,adjustment:0},purposes:[],series:[{day:'2026-11-10',inbound:7,outbound:0,adjustment:0}]};
      pending[1].resolve(report);`);await tick();
    e.run(`pending[0].resolve({...report,series:[{day:'2026-11-10',inbound:99,outbound:0,adjustment:0}]});`);await tick();
    ok(e.run(`commits.length===1&&commits[0].includes('<strong>7</strong>')&&!commits[0].includes('<strong>99</strong>')`),'A stale warehouse report must not replace the current dashboard');
  }
  {
    const e=environment();e.run(`filters.log='旧查询';var oldQuery=renderLog();filters.log='新查询';var newQuery=renderLog();`);
    e.run(`pending[1].resolve({rows:[],count:23,page:1});`);await tick();
    e.run(`pending[0].resolve({rows:[],count:99,page:1});`);await tick();
    ok(e.run(`commits.length===1&&commits[0].includes('共 23 条')&&!commits[0].includes('共 99 条')`),'An older log query must not overwrite the latest query');
  }
  {
    const e=environment();e.run(`tab='customers';var oldCustomers=renderCustomers();var newCustomers=renderCustomers();`);
    e.run(`pending[1].resolve({rows:[{id:2,code:'NEW',name:'最新客户'}]});`);await tick();
    e.run(`pending[0].resolve({rows:[{id:1,code:'OLD',name:'旧客户'}]});`);await tick();
    ok(e.run(`customerRows[0].id===2&&commits.length===1`),'Stale responses must not replace the customer cache');
  }
  {
    const e=environment();e.run(`var beforeNavigation=renderLog();tab='products';beginView();tab='log';var afterNavigation=renderLog();pending[0].resolve({rows:[],count:99,page:1});`);await tick();
    ok(e.run('commits.length===0'),'Leaving and revisiting a screen must invalidate its old response');
    e.run(`pending[1].resolve({rows:[],count:1,page:1});`);await tick();
    ok(e.run('commits.length===1'),'Revisited screen can still render the current request');
  }
  {
    const e=environment();e.run(`var beforeLogout=renderLog();loginEpoch++;pending[0].resolve({rows:[],count:99,page:1});`);await tick();
    ok(e.run('commits.length===0'),'A response from the previous login must not reopen private content');
  }
  for(const block of ['document.activeElement={matches:()=>true};',"document.querySelector('#dialog').open=true;","document.querySelector('#column-order-dialog').open=true;",'viewState.invalidate();']){
    const e=environment();e.run(`var background=refresh({automatic:true});${block}pending[0].resolve({marker:'old'});`);await tick();
    ok(e.run('state.marker===undefined'),'Late background responses must respect new editing, dialogs and navigation');
  }
  {
    const e=environment();e.run(`renderMetrics=()=>{};renderTabs=()=>{};renderTab=async()=>{};
      var automatic=refresh({automatic:true});var afterSave=refresh();pending[0].resolve({marker:'before-save'});`);await tick();
    ok(e.run('pending.length===2'),'A save refresh must run after an outstanding background refresh');
    e.run(`pending[1].resolve({marker:'after-save'});`);await tick();
    ok(e.run(`state.marker==='after-save'&&!refreshing`),'The completed save is displayed and the refresh lock is released');
  }
  {
    const e=environment();e.events.document.pointerdown.forEach(fn=>fn({target:{closest:()=>null},pointerId:1,button:0}));
    ok(e.run('viewState.busy()'),'Dragging must pause background updates');
    e.events.window.pointerup.forEach(fn=>fn({pointerId:1}));
    ok(e.run('viewState.busy()'),'A short quiet interval protects the end of a gesture');
    e.document.activeElement={matches:()=>true};
    ok(e.run('viewState.busy()'),'Typing and open selects must pause background updates');
  }
  console.log(checks+' refresh race and interaction checks passed');
}
main().catch(e=>{console.error(e);process.exitCode=1;});
