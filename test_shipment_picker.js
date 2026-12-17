'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const context=vm.createContext({console,document:{addEventListener(){}},Date});
vm.runInContext(fs.readFileSync('lan_web/business.js','utf8'),context);
vm.runInContext(`const batches=[
 {id:1,sku:'QA-001',name:'模拟无菌硅胶连接管完整名称',supplier:'虚构供货商',brand:'测试品牌',model:'TUBE-12',specification:'内径12mm 长度1.5m',lot:'LOT-A',warehouse:'合格品仓库',location:'A-01',production_date:'2026-11-01',expiry:'2027-11-01'},
 {id:2,sku:'QA-001',name:'模拟无菌硅胶连接管完整名称',supplier:'虚构供货商',brand:'测试品牌',model:'TUBE-12',specification:'内径12mm 长度1.5m',lot:'LOT-A',warehouse:'样品仓库',location:'S-01',production_date:'2026-11-02',expiry:'2027-11-02'},
 {id:3,sku:'QA-003',name:'模拟密封圈',model:'SEAL',specification:'直径25mm',lot:'LOT-B',warehouse:'合格品仓库',location:'A-02'}
];`,context);
const run=code=>vm.runInContext(code,context);let count=0;
function ids(query,expected){assert.equal(run(`JSON.stringify(filterShipmentBatches(batches,${JSON.stringify(query)}).map(p=>p.id))`),JSON.stringify(expected));count++;}
ids('',[1,2,3]);ids('硅胶',[1,2]);ids('虚构供货商',[1,2]);ids('测试品牌',[1,2]);ids('ＴＵＢＥ－１２',[1,2]);ids('12mm',[1,2]);ids('lot-a',[1,2]);ids('测试品牌 样品',[2]);ids('LOT-A 2026-11-01',[1]);ids('A-02',[3]);ids('没有此商品',[]);
assert.equal(run(`shipmentBatch({dataset:{positionId:'2'}},batches).production_date`),'2026-11-02');count++;
assert.equal(run(`shipmentBatch({dataset:{positionId:''}},batches)`),undefined);count++;
assert.equal(run(`shipmentMilli('3.125')`),3125n);count++;
assert.equal(run(`shipmentMilli('3.1251')`),null);count++;
console.log(count+' shipment search, batch identity and quantity checks passed');
