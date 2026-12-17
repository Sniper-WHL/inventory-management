"""Fictional multi-warehouse, delivery, history and migration regression cases."""
import concurrent.futures
import base64
import csv
import datetime as dt
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid
from zipfile import ZipFile
from xml.etree import ElementTree as ET
from urllib.parse import unquote
from unittest.mock import patch

from fastapi.testclient import TestClient
from inventory_db import Store,APP_ID,SCHEMA_VERSION,MAX_MILLI
from inventory_business import WAREHOUSES,transfer,save_customer,create_shipment
from inventory_lan_core import initialize_profile,InventoryService
from inventory_lan_api import create_app
import inventory_lan_auth as auth


class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.profile=self.root/'主机数据'
        initialize_profile(self.profile,'admin','虚构管理员','123456',program_folder=self.root)
        self.service=InventoryService(self.profile,program_folder=self.root)
        with self.service.store() as s:
            auth.create_user(s.con,'operator','虚构操作员','123456','operator',False)
            auth.create_user(s.con,'viewer','虚构查看员','123456','viewer',False)
            self.pid=s.save_product(dict(sku='TEST-001',name='虚构洁净包装袋',model='M-001',specification='500×650mm，30只/包',category='产品',unit='只'),'虚构管理员')
            s.receipt(self.pid,'A-01','LOT-A','2035-01-01','可用','100','采购入库','虚构管理员',production_date='2026-01-01')
            self.pos=s.positions()[0]['id']
            cid=save_customer(s,dict(code='KH-001',name='虚构客户公司',contact='虚构收货员',phone='000-00000000',address='虚构地址'))['id']
            self.customer=dict(s.con.execute('SELECT * FROM customers WHERE id=?',(cid,)).fetchone())
        self.client=TestClient(create_app(self.service,local_http_test=True));self.client.__enter__();self.login('operator')

    def tearDown(self):self.client.__exit__(None,None,None);self.tmp.cleanup()
    def login(self,name):
        r=self.client.post('/api/auth/login',headers={'Origin':'http://testserver'},json={'username':name,'password':'123456'})
        self.assertEqual(r.status_code,200,r.text);self.csrf=r.json()['csrf']
    def post(self,path,body):return self.client.post('/api/'+path,headers={'Origin':'http://testserver','X-CSRF-Token':self.csrf},json=body)
    def body(self,**values):
        state=self.client.get('/api/state').json()
        return dict(request_id=str(uuid.uuid4()),generation=state['generation'],**values)
    def shipbody(self,**overrides):
        return self.body(customer_id=self.customer['id'],expected_customer=self.customer['revision'],values=dict(ship_date='2026-11-09',contact=self.customer['contact'],phone=self.customer['phone'],address=self.customer['address'],contract_no='虚构合同-001',coa='随货COA',reviewer='虚构审核人',note='虚构验证，非实际发货'),items=[dict(position_id=self.pos,amount='2',note='行备注')],**overrides)
    def count(self):
        with self.service.store() as s:return s.position(self.pos)['amount']

    def test_stock_audit_captures_quantities_warehouses_and_retries_only_once(self):
        receipt=self.body(product_id=self.pid,location='A-01',lot='LOT-A',expiry='2035-01-01',production_date='2026-01-01',status='合格',amount='2.5',reason='采购入库')
        issue=self.body(position_id=self.pos,amount='1.25',reason='样品赠送')
        count=self.body(position_id=self.pos,amount='99',reason='实物核对',expected_amount=101250)
        transfer=self.body(position_id=self.pos,amount='3',warehouse=WAREHOUSES[1],location='A-01',disposition='',status='待检',reason='虚构留样')
        for route,body in [('stock/receipt',receipt),('stock/issue',issue),('stock/count',count),('stock/transfer',transfer)]:
            result=self.post(route,body);self.assertEqual(result.status_code,200,result.text)
            repeated=self.post(route,body);self.assertEqual(repeated.status_code,200,repeated.text)
            self.assertEqual(result.json(),repeated.json())
        self.assertEqual(self.count(),96000)
        self.assertEqual(self.client.get('/api/audit').status_code,403)
        self.login('admin')
        rows=[r for r in self.client.get('/api/audit').json()['rows'] if r['action'] in ('入库','出库','盘点调整','仓库划转')]
        self.assertEqual(len(rows),4)
        by_action={r['action']:r['detail'] for r in rows}
        for detail in by_action.values():
            self.assertNotIn('TEST-001',detail);self.assertIn('虚构洁净包装袋',detail);self.assertIn('合格品仓库',detail)
            self.assertNotIn('请求 ',detail);self.assertNotIn(receipt['request_id'],detail)
        self.assertIn('入库 2.5 只',by_action['入库'])
        self.assertIn('出库 1.25 只',by_action['出库'])
        self.assertIn('101.25 → 99 只',by_action['盘点调整'])
        self.assertIn('合格品仓库 → 样品仓库',by_action['仓库划转'])
        self.assertIn('划转 3 只',by_action['仓库划转'])
        self.assertIn('状态 合格 → 待检',by_action['仓库划转'])
        with self.service.store() as s:
            self.assertEqual(s.con.execute('SELECT count(*) FROM lan_requests').fetchone()[0],4)
            before=s.con.execute('SELECT count(*) FROM lan_audit').fetchone()[0]
        rejected=self.post('stock/issue',self.body(position_id=self.pos,amount='999',reason='样品赠送'))
        self.assertEqual(rejected.status_code,400)
        with self.service.store() as s:self.assertEqual(s.con.execute('SELECT count(*) FROM lan_audit').fetchone()[0],before)

    def test_customer_audit_names_create_edit_and_disable(self):
        result=self.post('customer/save',self.body(values=dict(code='KH-AUDIT',name='虚构新客户')))
        self.assertEqual(result.status_code,200,result.text);cid=result.json()['id']
        customer=next(r for r in self.client.get('/api/customers').json()['rows'] if r['id']==cid)
        result=self.post('customer/save',self.body(id=cid,expected_revision=customer['revision'],values=dict(code='KH-AUDIT',name='虚构客户改名',active=0)))
        self.assertEqual(result.status_code,200,result.text)
        self.login('admin')
        rows=self.client.get('/api/audit').json()['rows']
        created=next(r for r in rows if r['action']=='新增客户');changed=next(r for r in rows if r['action']=='修改客户')
        self.assertIn('虚构新客户',created['detail']);self.assertIn('KH-AUDIT',created['detail'])
        self.assertIn('虚构客户改名',changed['detail']);self.assertIn('已停用',changed['detail'])

    def test_same_batch_can_exist_in_all_three_warehouses(self):
        with self.service.store() as s:
            for w in WAREHOUSES[1:]:s.receipt(self.pid,'A-01','LOT-A','2035-01-01','可用','3','采购入库','虚构',production_date='2026-01-01',warehouse=w)
            self.assertEqual(len(s.positions()),3);self.assertEqual({p['warehouse'] for p in s.positions()},set(WAREHOUSES))

    def test_quality_names_keep_legacy_batches_and_issue_restrictions(self):
        receipt=self.post('stock/receipt',self.body(product_id=self.pid,location='A-01',lot='LOT-A',expiry='2035-01-01',production_date='2026-01-01',status='合格',amount='2',reason='采购入库'))
        self.assertEqual(receipt.status_code,200,receipt.text)
        positions=self.client.get('/api/state').json()['positions']
        self.assertEqual(len(positions),1);self.assertEqual(positions[0]['id'],self.pos)
        result=self.post('stock/transfer',self.body(position_id=self.pos,amount='5',warehouse=WAREHOUSES[0],location='待处理区',disposition='',status='不合格',reason='虚构状态检查'))
        self.assertEqual(result.status_code,200,result.text);bad=result.json()['target_id']
        rejected=self.post('stock/issue',self.body(position_id=bad,amount='1',reason='样品赠送'))
        self.assertEqual(rejected.status_code,400);self.assertIn('合格',rejected.json()['error'])
        with self.service.store() as s:
            self.assertEqual(s.position(bad)['status'],'损坏')
            self.assertEqual(s.position(bad)['amount'],5000)
        returned=self.post('stock/transfer',self.body(position_id=bad,amount='5',warehouse=WAREHOUSES[0],location='A-01',disposition='',status='合格',reason='虚构复检'))
        self.assertEqual(returned.status_code,200,returned.text)
        self.assertEqual(returned.json()['target_id'],self.pos);self.assertEqual(self.count(),102000)

    def test_exports_and_attention_use_quality_names_without_rewriting_stored_data(self):
        with self.service.store() as s:
            for i,status in enumerate(['待检','损坏']):
                s.receipt(self.pid,'验证区',str(i),'2020-01-01',status,'2','采购入库','虚构测试',note='包装损坏记录')
            before=[tuple(p) for p in s.positions(True)]
        self.login('admin')
        for route in ('stock','movements'):
            response=self.client.get('/api/export/'+route)
            self.assertEqual(response.status_code,200,response.text)
            rows=list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
            self.assertEqual({r['状态'] for r in rows},{'合格','待检','不合格'})
            if route=='movements':self.assertTrue(any(r['备注']=='包装损坏记录' for r in rows))
        attention=self.client.get('/api/state').json()['attention']
        self.assertTrue(any(r['detail'].endswith('不合格') for r in attention))
        with self.service.store() as s:self.assertEqual([tuple(p) for p in s.positions(True)],before)

    def test_expiry_changes_current_quality_on_next_day_without_rewriting_history(self):
        class HostDate(dt.date):
            current=dt.date(2026,11,10)
            @classmethod
            def today(cls):return cls.current
        cases=[('TODAY','2026-11-10','可用'),('FUTURE','2026-11-12','可用'),
               ('NONE','','可用'),('PENDING','2026-11-09','待检'),('PAST','2026-11-09','可用')]
        with self.service.store() as s:
            for lot,expiry,status in cases:s.receipt(self.pid,'日期验证区',lot,expiry,status,'2','采购入库','虚构测试')
            before=[tuple(p) for p in s.positions(True)];movement_count=s.movement_count()
        self.login('admin')
        with patch('inventory_db.dt.date',HostDate):
            by_lot={r['lot']:r for r in self.client.get('/api/state').json()['positions']}
            self.assertEqual(by_lot['TODAY']['status'],'可用')
            self.assertEqual(by_lot['PAST']['status'],'损坏')
            HostDate.current=HostDate(2026,11,11)
            current=self.client.get('/api/state').json()
            by_lot={r['lot']:r for r in current['positions']}
            self.assertEqual(by_lot['TODAY']['status'],'损坏')
            self.assertEqual(by_lot['FUTURE']['status'],'可用')
            self.assertEqual(by_lot['NONE']['status'],'可用')
            self.assertEqual(by_lot['PENDING']['status'],'待检')
            self.assertTrue(any(r['lot']=='TODAY' and r['detail'].endswith('不合格') for r in current['attention']))
            detail=self.client.get('/api/product/detail',params={'id':self.pid}).json()
            self.assertEqual(next(r for r in detail['positions'] if r['lot']=='TODAY')['status'],'损坏')
            exported=self.client.get('/api/export/stock')
            rows=list(csv.DictReader(io.StringIO(exported.content.decode('utf-8-sig'))))
            self.assertEqual(next(r for r in rows if r['批号']=='TODAY')['状态'],'不合格')
            history=self.client.get('/api/export/movements')
            rows=list(csv.DictReader(io.StringIO(history.content.decode('utf-8-sig'))))
            self.assertEqual(next(r for r in rows if r['批号']=='TODAY')['状态'],'合格')
            rejected=self.post('stock/issue',self.body(position_id=by_lot['TODAY']['id'],amount='1',reason='样品赠送'))
            self.assertEqual(rejected.status_code,400);self.assertIn('到期日期',rejected.json()['error'])
            with self.service.store() as s:
                self.assertEqual([tuple(p) for p in s.positions(True)],before)
                self.assertEqual(s.movement_count(),movement_count)
            moved=self.post('stock/transfer',self.body(position_id=by_lot['TODAY']['id'],amount='1',warehouse=WAREHOUSES[1],location='日期验证区',disposition='',status='合格',reason='虚构日期验证'))
            self.assertEqual(moved.status_code,200,moved.text)
            target=next(r for r in self.client.get('/api/state').json()['positions'] if r['id']==moved.json()['target_id'])
            self.assertEqual(target['status'],'损坏');self.assertEqual(target['expiry'],'2026-11-10')

    def test_operator_transfers_both_ways_without_administrator_approval(self):
        result=self.post('stock/transfer',self.body(position_id=self.pos,amount='5',warehouse=WAREHOUSES[2],location='不合格区',disposition='待报废',status='待检',reason='虚构检查'))
        self.assertEqual(result.status_code,200,result.text);target=result.json()['target_id']
        response=self.post('stock/transfer',self.body(position_id=target,amount='2',warehouse=WAREHOUSES[0],location='A-01',disposition='',status='可用',reason='虚构复核合格'))
        self.assertEqual(response.status_code,200,response.text)
        with self.service.store() as s:
            self.assertEqual(sum(p['amount'] for p in s.positions()),100000)
            self.assertEqual(s.position(self.pos)['amount'],97000)
            moved=s.position(target);self.assertEqual(moved['lot'],'LOT-A');self.assertEqual(moved['production_date'],'2026-01-01')
            records=s.movements();pairs=[r for r in records if r['operation_no']==result.json()['number']]
            self.assertEqual(len(pairs),2);self.assertEqual(sum(r['delta_milli'] for r in pairs),0)

    def test_failed_target_overflow_rolls_back_both_transfer_legs(self):
        with self.service.store() as s:
            s.receipt(self.pid,'FULL','LOT-A','2035-01-01','可用',str(MAX_MILLI//1000),'采购入库','虚构',production_date='2026-01-01',warehouse=WAREHOUSES[1])
            before=s.revision();moves=s.movement_count()
            with self.assertRaisesRegex(ValueError,'累计库存'):transfer(s,self.pos,'1',WAREHOUSES[1],'FULL','','可用','虚构','虚构')
            self.assertEqual(s.position(self.pos)['amount'],100000);self.assertEqual(s.revision(),before);self.assertEqual(s.movement_count(),moves)

    def test_transfer_retry_does_not_deduct_twice_and_negative_or_same_target_is_rejected(self):
        body=self.body(position_id=self.pos,amount='4',warehouse=WAREHOUSES[1],location='A-01',disposition='',status='可用',reason='虚构留样')
        a=self.post('stock/transfer',body);b=self.post('stock/transfer',body)
        self.assertEqual(a.status_code,200);self.assertEqual(a.json(),b.json());self.assertEqual(self.count(),96000)
        with self.service.store() as s:
            for amount,w in [('-1',WAREHOUSES[1]),('1',WAREHOUSES[0])]:
                with self.assertRaises(ValueError):transfer(s,self.pos,amount,w,'A-01','','可用','虚构','虚构')

    def test_return_origin_survives_transfer_and_disposal_removes_physical_stock(self):
        body=self.body(product_id=self.pid,location='退货区',lot='RETURN',expiry='',status='待检',amount='8',reason='客户退货',warehouse=WAREHOUSES[2],disposition='待退供应商',customer_id=self.customer['id'])
        r=self.post('stock/receipt',body);self.assertEqual(r.status_code,200,r.text)
        with self.service.store() as s:
            p=next(p for p in s.positions() if p['lot']=='RETURN');self.assertEqual(p['origin'],'客户退货')
            moved=transfer(s,p['id'],'3',WAREHOUSES[1],'样品区','','可用','虚构确认','虚构')
            self.assertEqual(s.position(moved['target_id'])['origin'],'客户退货')
        issued=self.post('stock/issue',self.body(position_id=p['id'],amount='2',reason='退回供应商',counterparty='虚构供应商'))
        self.assertEqual(issued.status_code,200,issued.text)
        issued=self.post('stock/issue',self.body(position_id=p['id'],amount='3',reason='报废',note='虚构已处置'))
        self.assertEqual(issued.status_code,200,issued.text)
        rows=self.client.get('/api/disposals').json()['rows'];self.assertEqual({r['result'] for r in rows},{'已报废','已退供应商'})
        with self.service.store() as s:self.assertEqual(s.position(p['id'])['amount'],0)

    def test_return_requires_customer_and_bad_stock_cannot_be_shipped(self):
        result=self.post('stock/receipt',self.body(product_id=self.pid,location='退货区',lot='',expiry='',status='待检',amount='1',reason='客户退货',warehouse=WAREHOUSES[2]))
        self.assertEqual(result.status_code,400)
        with self.service.store() as s:
            bad=transfer(s,self.pos,'5',WAREHOUSES[2],'BAD','待处理','可用','虚构','虚构')['target_id']
        body=self.shipbody();body['items'][0]['position_id']=bad
        self.assertEqual(self.post('shipment/create',body).status_code,400)
        state=self.client.get('/api/state').json();self.assertEqual(state['products'][0]['available'],'95')

    def test_viewer_cannot_write_customers_transfers_shipments_or_returns(self):
        self.login('viewer')
        for route in ('stock/transfer','customer/save','shipment/create','stock/receipt','stock/issue'):
            self.assertEqual(self.post(route,{}).status_code,403)
        self.assertEqual(self.client.get('/api/customers').status_code,200)
        self.client.cookies.clear();self.assertEqual(self.client.get('/api/shipment/pdf?id=1').status_code,401)

    def test_customer_stale_edit_and_duplicate_code_are_rejected(self):
        c=self.customer;body=self.body(id=c['id'],expected_revision=c['revision'],values=dict(name='虚构更名',code=c['code']))
        self.assertEqual(self.post('customer/save',body).status_code,200)
        body['request_id']=str(uuid.uuid4());self.assertEqual(self.post('customer/save',body).status_code,400)
        r=self.post('customer/save',self.body(values=dict(name='虚构另一家',code=c['code'])))
        self.assertEqual(r.status_code,400)

    def test_customer_short_name_create_edit_search_and_omitted_field(self):
        created=self.post('customer/save',self.body(values=dict(name='虚构简称客户',short_name='简称甲')))
        self.assertEqual(created.status_code,200,created.text);cid=created.json()['id']
        rows=self.client.get('/api/customers',params={'search':'简称甲'}).json()['rows']
        self.assertEqual([r['id'] for r in rows],[cid]);customer=rows[0]
        changed=self.post('customer/save',self.body(id=cid,expected_revision=customer['revision'],values={**customer,'short_name':'简称乙'}))
        self.assertEqual(changed.status_code,200,changed.text)
        stale=self.post('customer/save',self.body(id=cid,expected_revision=customer['revision'],values={**customer,'short_name':'不能覆盖'}))
        self.assertEqual(stale.status_code,400)
        customer=next(r for r in self.client.get('/api/customers').json()['rows'] if r['id']==cid)
        values={k:v for k,v in customer.items() if k!='short_name'}
        self.assertEqual(self.post('customer/save',self.body(id=cid,expected_revision=customer['revision'],values=values)).status_code,200)
        self.assertEqual(self.client.get('/api/customers',params={'search':'简称乙'}).json()['rows'][0]['short_name'],'简称乙')
        customer=next(r for r in self.client.get('/api/customers').json()['rows'] if r['id']==cid)
        self.assertEqual(self.post('customer/save',self.body(id=cid,expected_revision=customer['revision'],values={**customer,'short_name':''})).status_code,200)

    def test_delivery_names_use_short_name_contract_and_preserve_frozen_content(self):
        with self.service.store() as s:
            save_customer(s,{**self.customer,'short_name':'模拟简称'},self.customer['id'],self.customer['revision'])
            self.customer=dict(s.con.execute('SELECT * FROM customers WHERE id=?',(self.customer['id'],)).fetchone())
        created=self.post('shipment/create',self.shipbody());self.assertEqual(created.status_code,200,created.text)
        sid=created.json()['id'];stem='送货单-模拟简称-虚构合同-001'
        self.assertEqual(created.json()['saved_file'],stem+'.pdf')
        for route,extension in [('pdf','pdf'),('word','docx')]:
            result=self.client.get('/api/shipment/'+route,params={'id':sid})
            self.assertEqual(result.status_code,200,result.text[:80] if result.status_code!=200 else '')
            self.assertIn(stem+'.'+extension,unquote(result.headers['Content-Disposition']))
            self.assertEqual((self.root/'导出文件'/unquote(result.headers['X-Export-Saved'])).read_bytes(),result.content)
        preview=self.client.get('/api/shipment/print',params={'id':sid}).text
        self.assertNotIn('<footer',preview);self.assertIn('出库审核人',preview)
        with self.service.store() as s:
            c=dict(s.con.execute('SELECT * FROM customers WHERE id=?',(self.customer['id'],)).fetchone())
            save_customer(s,{**c,'short_name':'后来改名'},c['id'],c['revision'])
        result=self.client.get('/api/shipment/pdf',params={'id':sid})
        self.assertIn(stem+'.pdf',unquote(result.headers['Content-Disposition']))
        self.assertEqual(self.count(),98000)

    def test_delivery_filename_fallback_and_windows_safe_characters(self):
        from inventory_delivery_names import delivery_filename
        body=self.shipbody();body['values']['contract_no']=''
        created=self.post('shipment/create',body);self.assertEqual(created.status_code,200,created.text)
        self.assertEqual(created.json()['saved_file'],'送货单-虚构客户公司-未填合同号.pdf')
        filename=delivery_filename(dict(customer_short_name='../虚构/客户:*?',contract_no='合同/01:02',customer_name='全称'),'docx')
        self.assertEqual(Path(filename).name,filename)
        self.assertFalse(any(c in filename for c in '<>:"/\\|?*'))
        long=delivery_filename(dict(customer_name='客😀'*200,contract_no='合同😀'*200),'pdf')
        self.assertLessEqual(len(long.encode('utf-16-le'))//2,255)

    def test_same_customer_contract_archives_both_documents_and_retry_reuses_copy(self):
        first=self.post('shipment/create',self.shipbody()).json()
        body=self.shipbody();body['values']['note']='第二次发货，另一张单据'
        second=self.post('shipment/create',body).json()
        self.assertNotEqual(first['saved_file'],second['saved_file'])
        files={r['saved_file']:(self.root/'导出文件'/r['saved_file']).read_bytes() for r in [first,second]}
        self.assertNotEqual(files[first['saved_file']],files[second['saved_file']])
        for issued in [first,second]:
            again=self.client.get('/api/shipment/pdf',params={'id':issued['id']})
            self.assertEqual(unquote(again.headers['X-Export-Saved']),issued['saved_file'])
            self.assertEqual(again.content,files[issued['saved_file']])
        self.assertEqual(self.count(),96000)

    def test_legacy_print_and_pdf_remove_footer_without_changing_history(self):
        sid=self.post('shipment/create',self.shipbody()).json()['id']
        with self.service.store() as s:
            row=s.con.execute('SELECT * FROM shipments WHERE id=?',(sid,)).fetchone()
            document=json.loads(row['document']);document.pop('_delivery_layout_version');document.pop('customer_short_name')
            saved=json.dumps(document,ensure_ascii=False);legacy=b'%PDF-obsolete-layout-with-footer'
            s.con.execute('UPDATE shipments SET document=?,pdf=? WHERE id=?',(saved,legacy,sid))
            c=dict(s.con.execute('SELECT * FROM customers WHERE id=?',(self.customer['id'],)).fetchone())
            save_customer(s,{**c,'short_name':'后补简称'},c['id'],c['revision']);revision=s.revision()
        first=self.client.get('/api/shipment/pdf',params={'id':sid})
        second=self.client.get('/api/shipment/pdf',params={'id':sid})
        self.assertTrue(first.content.startswith(b'%PDF-'));self.assertNotEqual(first.content,legacy)
        self.assertEqual(first.content,second.content);self.assertIn('送货单-后补简称-虚构合同-001.pdf',unquote(first.headers['Content-Disposition']))
        with self.service.store() as s:
            row=s.con.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone()
            self.assertEqual(row['document'],saved);self.assertEqual(row['pdf'],legacy);self.assertEqual(s.revision(),revision)
        self.assertEqual(self.count(),98000)

    def test_v6_customer_upgrade_preserves_stock_history_accounts_and_original_backup(self):
        target=self.root/'虚构v6.sqlite'
        with self.service.store() as s:s.backup(target)
        with closing(sqlite3.connect(target)) as con:
            from test_helpers import remove_shipment_corrections
            remove_shipment_corrections(con)
            con.execute('DROP TABLE shipment_attachments');con.execute('ALTER TABLE customers DROP COLUMN short_name');con.execute('ALTER TABLE customers DROP COLUMN contacts_json');con.execute('PRAGMA user_version=6');con.commit()
            original={t:con.execute('SELECT * FROM '+t+' ORDER BY id').fetchall() for t in ('customers','movements','positions','lan_users')}
            columns={t:','.join(r[1] for r in con.execute('PRAGMA table_info('+t+')')) for t in original}
        upgraded=Store(target).open()
        try:
            self.assertEqual(upgraded.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            for t,rows in original.items():self.assertEqual([tuple(r) for r in upgraded.con.execute('SELECT '+columns[t]+' FROM '+t+' ORDER BY id')],rows)
            self.assertEqual(upgraded.con.execute('SELECT short_name FROM customers').fetchone()[0],'')
            self.assertEqual(upgraded.con.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertFalse(upgraded.con.execute('PRAGMA foreign_key_check').fetchall())
            with closing(sqlite3.connect(upgraded.migration_backup)) as old:
                self.assertEqual(old.execute('PRAGMA user_version').fetchone()[0],6)
                self.assertEqual(old.execute('SELECT * FROM customers').fetchall(),original['customers'])
        finally:upgraded.close()

    def test_signed_delivery_pdf_creates_folder_once_and_is_viewable_by_viewer(self):
        sid=self.post('shipment/create',self.shipbody()).json()['id'];folder=self.root/'上传合同'
        self.assertFalse(folder.exists())
        pdf=self.client.get('/api/shipment/pdf',params={'id':sid}).content
        body=self.body(shipment_id=sid,filename='模拟签收单.pdf',content=base64.b64encode(pdf).decode())
        result=self.post('shipment/attachment/upload',body);self.assertEqual(result.status_code,200,result.text)
        again=self.post('shipment/attachment/upload',body);self.assertEqual(result.json(),again.json())
        aid=result.json()['id'];self.assertEqual(len(list(folder.iterdir())),1)
        self.assertEqual(next(folder.iterdir()).read_bytes(),pdf)
        self.assertEqual(self.client.get('/api/shipments').json()['rows'][0]['attachment_count'],1)
        self.login('viewer')
        rows=self.client.get('/api/shipment/attachments',params={'id':sid}).json()['rows']
        self.assertEqual(rows[0]['original_name'],'模拟签收单.pdf')
        downloaded=self.client.get('/api/shipment/attachment/file',params={'id':aid})
        self.assertEqual(downloaded.status_code,200);self.assertEqual(downloaded.content,pdf)
        self.assertIn('application/pdf',downloaded.headers['content-type'])
        self.assertEqual(downloaded.headers['X-Frame-Options'],'SAMEORIGIN')
        self.assertEqual(self.post('shipment/attachment/upload',self.body(shipment_id=sid,filename='不能上传.pdf',content=base64.b64encode(pdf).decode())).status_code,403)
        self.assertEqual(self.count(),98000)
        self.client.cookies.clear();self.assertEqual(self.client.get('/api/shipment/attachment/file',params={'id':aid}).status_code,401)

    def test_signed_images_and_multiple_files_remain_associated_with_shipment(self):
        from PIL import Image
        sid=self.post('shipment/create',self.shipbody()).json()['id'];expected=[]
        for fmt,extension in [('PNG','png'),('JPEG','jpg')]:
            buffer=io.BytesIO();Image.new('RGB',(30,20),'white').save(buffer,format=fmt);content=buffer.getvalue()
            uploaded=self.post('shipment/attachment/upload',self.body(shipment_id=sid,filename='模拟签字.'+extension,content=base64.b64encode(content).decode()))
            self.assertEqual(uploaded.status_code,200,uploaded.text)
            expected.append(content)
            response=self.client.get('/api/shipment/attachment/file',params={'id':uploaded.json()['id']})
            self.assertEqual(response.content,content);self.assertTrue(response.headers['content-type'].startswith('image/'))
        self.assertEqual(len(list((self.root/'上传合同').iterdir())),2)
        self.assertEqual(self.count(),98000)
        self.assertEqual(len(self.client.get('/api/shipment/attachments',params={'id':sid}).json()['rows']),2)

    def test_invalid_attachment_and_failed_transaction_leave_no_file_or_record(self):
        sid=self.post('shipment/create',self.shipbody()).json()['id']
        for name,data in [('脚本.html',b'<script>bad</script>'),('伪造.pdf',b'not pdf'),('伪造.png',b'bad image'),('../越界.pdf',b'%PDF-')]:
            response=self.post('shipment/attachment/upload',self.body(shipment_id=sid,filename=name,content=base64.b64encode(data).decode()))
            self.assertEqual(response.status_code,400)
        self.assertFalse((self.root/'上传合同').exists())
        pdf=self.client.get('/api/shipment/pdf',params={'id':sid}).content
        body=self.body(shipment_id=sid,filename='模拟签收.pdf',content=base64.b64encode(pdf).decode())
        with patch('inventory_lan_core.describe_success',side_effect=RuntimeError('虚构事务失败')):
            response=self.post('shipment/attachment/upload',body);self.assertEqual(response.status_code,500)
        self.assertFalse(list((self.root/'上传合同').iterdir()))
        self.assertEqual(self.client.get('/api/shipment/attachments',params={'id':sid}).json()['rows'],[])
        self.assertEqual(self.post('shipment/attachment/upload',body).status_code,200)
        self.assertEqual(self.count(),98000)

    def test_attachment_metadata_restores_and_external_files_remain_viewable(self):
        self.login('admin');sid=self.post('shipment/create',self.shipbody()).json()['id']
        pdf=self.client.get('/api/shipment/pdf',params={'id':sid}).content
        uploaded=self.post('shipment/attachment/upload',self.body(shipment_id=sid,filename='模拟签收.pdf',content=base64.b64encode(pdf).decode())).json()
        self.assertEqual(self.post('backup/run',{}).status_code,200);backup=self.client.get('/api/backups').json()['files'][0]['name']
        with self.service.store() as s:
            user=dict(s.con.execute("SELECT * FROM lan_users WHERE username='admin'").fetchone())
            self.service.restore_inventory(s,user,backup)
            self.assertEqual(s.con.execute('SELECT count(*) FROM shipment_attachments').fetchone()[0],1)
        self.login('viewer')
        response=self.client.get('/api/shipment/attachment/file',params={'id':uploaded['id']})
        self.assertEqual(response.status_code,200);self.assertEqual(response.content,pdf)
        self.assertEqual(self.count(),98000)

    def test_delivery_atomic_idempotent_and_pdf_archive_identical(self):
        body=self.shipbody();first=self.post('shipment/create',body);self.assertEqual(first.status_code,200,first.text)
        second=self.post('shipment/create',body);self.assertEqual(first.json(),second.json());self.assertEqual(self.count(),98000)
        sid=first.json()['id'];pdf=self.client.get('/api/shipment/pdf?id='+str(sid))
        self.assertEqual(pdf.status_code,200);self.assertTrue(pdf.content.startswith(b'%PDF-'))
        self.assertEqual(pdf.headers['X-Frame-Options'],'SAMEORIGIN')
        self.assertEqual((self.root/'导出文件'/first.json()['saved_file']).read_bytes(),pdf.content)
        again=self.client.get('/api/shipment/pdf?id='+str(sid));self.assertEqual(again.content,pdf.content);self.assertEqual(self.count(),98000)
        detail=self.client.get('/api/shipment/detail?id='+str(sid)).json()['document']
        self.assertEqual(detail['items'][0]['specification'],'500×650mm，30只/包')
        self.assertNotIn('price',detail);self.assertNotIn('amount',detail['items'][0])

    def test_second_line_failure_and_pdf_failure_roll_back_entire_shipment(self):
        with self.service.store() as s:
            s.receipt(self.pid,'A-02','LOT-B','','可用','1','采购入库','虚构');other=next(p['id'] for p in s.positions() if p['lot']=='LOT-B')
        body=self.shipbody();body['items'].append(dict(position_id=other,amount='2',note=''))
        self.assertEqual(self.post('shipment/create',body).status_code,400);self.assertEqual(self.count(),100000)
        with patch('inventory_delivery.render_delivery',side_effect=ValueError('虚构渲染故障')):
            self.assertEqual(self.post('shipment/create',self.shipbody()).status_code,400)
        self.assertEqual(self.count(),100000)
        with self.service.store() as s:self.assertEqual(s.con.execute('SELECT count(*) FROM shipments').fetchone()[0],0)

    def test_insufficient_expired_duplicate_and_inactive_customer_are_rejected(self):
        body=self.shipbody();body['items'][0]['amount']='101';self.assertEqual(self.post('shipment/create',body).status_code,400)
        body=self.shipbody();body['items']*=2;self.assertEqual(self.post('shipment/create',body).status_code,400)
        with self.service.store() as s:
            s.receipt(self.pid,'OLD','OLD','2020-01-01','可用','1','采购入库','虚构');old=next(p['id'] for p in s.positions() if p['lot']=='OLD')
        body=self.shipbody();body['items'][0]['position_id']=old;body['items'][0]['amount']='1';self.assertEqual(self.post('shipment/create',body).status_code,400)
        with self.service.store() as s:s.con.execute('UPDATE customers SET active=0 WHERE id=?',(self.customer['id'],))
        self.assertEqual(self.post('shipment/create',self.shipbody()).status_code,400);self.assertEqual(self.count(),100000)

    def test_snapshots_and_pdf_do_not_change_when_product_customer_are_edited(self):
        result=self.post('shipment/create',self.shipbody()).json();sid=result['id']
        before=self.client.get('/api/shipment/pdf?id='+str(sid)).content
        self.login('admin')
        audit_before=next(r for r in self.client.get('/api/audit').json()['rows'] if r['action']=='发货开单')
        self.assertIn(result['number'],audit_before['detail']);self.assertIn('虚构客户公司',audit_before['detail'])
        self.assertIn('虚构洁净包装袋 2 只',audit_before['detail'])
        with self.service.store() as s:
            p=dict(s.product(self.pid));p.update(name='虚构新商品名',specification='修改后的规格');s.save_product(p,'虚构',self.pid)
            c=dict(s.con.execute('SELECT * FROM customers WHERE id=?',(self.customer['id'],)).fetchone());c['name']='虚构新客户名'
            save_customer(s,c,c['id'],c['revision'])
        after=self.client.get('/api/shipment/pdf?id='+str(sid)).content;self.assertEqual(before,after)
        doc=self.client.get('/api/shipment/detail?id='+str(sid)).json()['document'];self.assertEqual(doc['customer_name'],'虚构客户公司')
        self.assertEqual(doc['items'][0]['name'],'虚构洁净包装袋')
        audit_after=next(r for r in self.client.get('/api/audit').json()['rows'] if r['id']==audit_before['id'])
        self.assertEqual(audit_before,audit_after)

    def test_printable_html_escapes_data_and_enforces_login_without_deduction(self):
        body=self.shipbody();body['values']['note']='<script>alert(1)</script>'
        sid=self.post('shipment/create',body).json()['id']
        self.login('viewer')
        result=self.client.get('/api/shipment/print?id='+str(sid))
        self.assertEqual(result.status_code,200,result.text)
        self.assertIn('打印送货单',result.text);self.assertIn('销售出库单',result.text)
        self.assertIn('&lt;script&gt;',result.text);self.assertNotIn('<script>alert',result.text)
        self.assertEqual(result.headers['X-Frame-Options'],'SAMEORIGIN');self.assertEqual(self.count(),98000)
        self.client.cookies.clear()
        self.assertEqual(self.client.get('/api/shipment/print?id='+str(sid)).status_code,401)

    def test_export_failure_keeps_committed_document_and_retry_does_not_deduct_again(self):
        body=self.shipbody()
        with patch.object(self.service,'save_delivery',side_effect=ValueError('虚构导出失败')):
            r=self.post('shipment/create',body);self.assertEqual(r.status_code,200);self.assertIn('warning',r.json())
        r=self.post('shipment/create',body);self.assertEqual(r.status_code,200);self.assertEqual(self.count(),98000)

    def test_word_download_frozen_editable_archived_and_authorized(self):
        body=self.shipbody();body['values']['note']='验证 <标签> & {{company_name}}\n第二行'
        sid=self.post('shipment/create',body).json()['id']
        url='/api/shipment/word?id='+str(sid)
        first=self.client.get(url);self.assertEqual(first.status_code,200,first.text[:100] if first.status_code!=200 else '')
        self.assertIn('wordprocessingml.document',first.headers['content-type'])
        self.assertEqual((self.root/'导出文件'/unquote(first.headers['X-Export-Saved'])).read_bytes(),first.content)
        with ZipFile(io.BytesIO(first.content)) as z:
            root=ET.fromstring(z.read('word/document.xml'));ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
            text=''.join(root.itertext())
            self.assertIn('虚构洁净包装袋',text);self.assertIn('验证 <标签> & {{company_name}}',text)
            intro=next(p for p in root.findall('w:body/w:p',ns) if '我司已于' in ''.join(p.itertext()))
            self.assertIsNotNone(intro.find('w:r/w:rPr/w:b',ns))
            meta=next(tbl for tbl in root.findall('w:body/w:tbl',ns) if '出库日期：' in ''.join(tbl.itertext()))
            cells=meta.findall('w:tr/w:tc/w:p',ns)
            self.assertEqual(len(cells),8)
            for index,label,value,alignment in (
                (0,'出库日期','2026-11-09','center'),
                (3,'出库合同号','虚构合同-001','center'),
                (6,'COA','随货COA','left'),
            ):
                self.assertEqual(''.join(cells[index].itertext()),label+'：')
                filled=cells[index+1]
                self.assertEqual(''.join(filled.itertext()),value)
                self.assertEqual(filled.find('w:pPr/w:jc',ns).attrib['{'+ns['w']+'}val'],alignment)
                self.assertIsNotNone(filled.find('w:pPr/w:pBdr/w:bottom',ns))
            contacts=next(tbl for tbl in root.findall('w:body/w:tbl',ns) if '联系方式：' in ''.join(tbl.itertext()))
            self.assertEqual(len(contacts.findall('w:tr/w:tc/w:p/w:pPr/w:pBdr/w:bottom',ns)),2)
            self.assertEqual(meta.find('w:tblPr/w:tblW',ns).attrib,contacts.find('w:tblPr/w:tblW',ns).attrib)
        with self.service.store() as s:
            p=dict(s.product(self.pid));p['name']='修改后的商品';s.save_product(p,'虚构',self.pid)
        self.login('viewer')
        with patch('inventory_delivery_word.render_delivery_word',side_effect=AssertionError('Frozen Word must be reused')):
            self.assertEqual(self.client.get(url).content,first.content)
        self.assertEqual(self.count(),98000)
        self.client.cookies.clear();self.assertEqual(self.client.get(url).status_code,401)

    def test_legacy_word_export_and_archive_failure_do_not_modify_inventory(self):
        sid=self.post('shipment/create',self.shipbody()).json()['id']
        with self.service.store() as s:
            row=s.con.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone()
            old=json.loads(row['document']);old.pop('_word_document')
            saved=json.dumps(old,ensure_ascii=False);s.con.execute('UPDATE shipments SET document=? WHERE id=?',(saved,sid))
            revision=s.revision();pdf=row['pdf']
        url='/api/shipment/word?id='+str(sid)
        with patch.object(self.service,'save_delivery',side_effect=ValueError('虚构导出失败')):
            first=self.client.get(url);self.assertEqual(first.status_code,200);self.assertIn('X-Export-Warning',first.headers)
        second=self.client.get(url);self.assertEqual(first.content,second.content)
        with self.service.store() as s:
            row=s.con.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone()
            self.assertEqual(row['document'],saved);self.assertEqual(row['pdf'],pdf);self.assertEqual(s.revision(),revision)
        self.assertEqual(self.count(),98000)

    def test_word_generation_failure_rolls_back_deduction_and_document(self):
        with patch('inventory_delivery_word.render_delivery_word',side_effect=ValueError('虚构 Word 故障')):
            self.assertEqual(self.post('shipment/create',self.shipbody()).status_code,400)
        self.assertEqual(self.count(),100000)
        with self.service.store() as s:self.assertEqual(s.con.execute('SELECT count(*) FROM shipments').fetchone()[0],0)

    def test_word_many_lines_preserve_text_and_control_characters_roll_back(self):
        from inventory_delivery_word import render_delivery_word
        sid=self.post('shipment/create',self.shipbody()).json()['id']
        doc=self.client.get('/api/shipment/detail?id='+str(sid)).json()['document']
        doc['items']=[dict(doc['items'][0],name='模拟长商品名'+str(i),note='文字 <&> {{company_name}}\n第二行') for i in range(100)]
        data=render_delivery_word(doc)
        self.assertEqual(data,render_delivery_word(doc))
        with ZipFile(io.BytesIO(data)) as z:
            root=ET.fromstring(z.read('word/document.xml'));ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
            products=next(tbl for tbl in root.findall('w:body/w:tbl',ns) if '模拟长商品名99' in ''.join(tbl.itertext()))
            rows=products.findall('w:tr',ns)
            self.assertEqual(len(rows),102)
            self.assertIn('模拟长商品名99',''.join(root.itertext()))
            self.assertEqual(''.join(root.itertext()).count('{{company_name}}'),100)
        body=self.shipbody();body['values']['note']='异常\x00字符'
        self.assertEqual(self.post('shipment/create',body).status_code,400)
        self.assertEqual(self.count(),98000)

    def test_restore_includes_customers_documents_and_transfers_but_keeps_accounts(self):
        self.login('admin');first=self.post('shipment/create',self.shipbody()).json()
        snapshot=self.post('backup/run',{});self.assertEqual(snapshot.status_code,200)
        backup=self.client.get('/api/backups').json()['files'][0]['name']
        with self.service.store() as s:
            transfer(s,self.pos,'4',WAREHOUSES[1],'SAMPLE','','可用','虚构','虚构')
            save_customer(s,dict(name='虚构新客户'))
            auth.create_user(s.con,'after.backup','备份后虚构账号','123456','viewer',False)
            user=dict(s.con.execute("SELECT * FROM lan_users WHERE username='admin'").fetchone())
            self.service.restore_inventory(s,user,backup)
            self.assertEqual(s.position(self.pos)['amount'],98000)
            self.assertEqual(s.con.execute('SELECT count(*) FROM customers').fetchone()[0],1)
            self.assertTrue(s.con.execute('SELECT pdf FROM shipments WHERE id=?',(first['id'],)).fetchone()[0].startswith(b'%PDF-'))
            self.assertTrue(s.con.execute("SELECT id FROM lan_users WHERE username='after.backup'").fetchone())
            self.assertEqual(s.con.execute('PRAGMA integrity_check').fetchone()[0],'ok');self.assertFalse(s.con.execute('PRAGMA foreign_key_check').fetchall())

    def test_transfer_changes_filtered_daily_balance_without_inflating_purchase_or_sales(self):
        from inventory_reports import activity_report
        with self.service.store() as s:
            transfer(s,self.pos,'4',WAREHOUSES[1],'SAMPLE','','可用','虚构','虚构')
            row=activity_report(s,30,self.pid,'A-01')['series'][-1]
            self.assertEqual(row['inbound'],100000);self.assertEqual(row['outbound'],0);self.assertEqual(row['balance'],96000)
            self.assertEqual(activity_report(s,30,self.pid)['series'][-1]['balance'],100000)

    def test_concurrent_shipments_and_transfers_cannot_overdraw_stock(self):
        shipment=self.shipbody();shipment['items'][0]['amount']='70'
        move=self.body(position_id=self.pos,amount='60',warehouse=WAREHOUSES[1],location='SAMPLE',disposition='',status='可用',reason='虚构并发')
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(self.post,'shipment/create',shipment);b=pool.submit(self.post,'stock/transfer',move)
            responses=[a.result(),b.result()]
        self.assertEqual(sorted(r.status_code for r in responses),[200,400])
        with self.service.store() as s:
            positions=s.positions(True)
            self.assertTrue(all(p['amount']>=0 for p in positions))
            shipped=s.con.execute('SELECT coalesce(sum(amount_milli),0) FROM shipment_items').fetchone()[0]
            self.assertEqual(sum(p['amount'] for p in positions)+shipped,100000)

    def test_import_separate_model_specification_and_same_batch_in_three_warehouses(self):
        from inventory_import import PRODUCTS,OPENING,read_import_file,preview_import,apply_import
        path=self.root/'虚构商品.csv'
        path.write_text('商品编码,商品名称,型号,规格,基础单位\nTEST-002,虚构滤器,M20,20英寸,件\n',encoding='utf-8-sig')
        with self.service.store() as s:
            plan=preview_import(s,read_import_file(path),PRODUCTS);self.assertTrue(plan.can_import)
            apply_import(s,plan,'虚构')
            p=s.con.execute("SELECT * FROM products WHERE sku='TEST-002'").fetchone()
            self.assertEqual((p['model'],p['specification']),('M20','20英寸'))
            path=self.root/'虚构分仓.csv'
            with path.open('w',encoding='utf-8-sig',newline='') as f:
                writer=csv.writer(f);writer.writerow(['商品编码','仓库位置','批号','数量','所属仓库','处理属性'])
                for w in WAREHOUSES:writer.writerow(['TEST-002','A','LOT','1',w,'待报废' if w==WAREHOUSES[2] else ''])
            plan=preview_import(s,read_import_file(path),OPENING);self.assertTrue(plan.can_import,[r.errors for r in plan.rows]);apply_import(s,plan,'虚构')
            self.assertEqual({r['warehouse'] for r in s.positions() if r['product_id']==p['id']},set(WAREHOUSES))
            repeated=preview_import(s,read_import_file(path),OPENING);self.assertFalse(repeated.can_import)
        self.login('admin')
        for route in ('export/stock','export/movements'):
            response=self.client.get('/api/'+route);self.assertEqual(response.status_code,200,response.text)
            rows=list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
            self.assertIn('规格',rows[0]);self.assertIn('所属仓库',rows[0]);self.assertTrue(all(len(r)==len(rows[0]) for r in rows))

    def test_v4_upgrade_preserves_original_columns_accounts_dates_and_all_stock(self):
        from test_helpers import legacy_fixture_schema
        target=self.root/'虚构v4.sqlite'
        with self.service.store() as s:
            s.receipt(self.pid,'OTHER','B','2030-02-03','损坏','2','采购入库','虚构',production_date='2028-02-03',shelf_life_value='2',shelf_life_unit='year')
            s.backup(target)
        with closing(sqlite3.connect(target)) as con:
            legacy_fixture_schema(con,4)
            originals={t:con.execute('SELECT * FROM '+t+' ORDER BY 1').fetchall() for t in ('products','positions','movements','master_history','lan_users')}
            columns={t:','.join(r[1] for r in con.execute('PRAGMA table_info('+t+')')) for t in originals}
        s=Store(target).open()
        try:
            for t,rows in originals.items():self.assertEqual([tuple(r) for r in s.con.execute('SELECT '+columns[t]+' FROM '+t+' ORDER BY 1')],rows,t)
            self.assertEqual({p['warehouse'] for p in s.positions(True)},{WAREHOUSES[0]})
            self.assertEqual(sum(p['amount'] for p in s.positions()),102000)
            self.assertEqual(s.con.execute('PRAGMA integrity_check').fetchone()[0],'ok');self.assertFalse(s.con.execute('PRAGMA foreign_key_check').fetchall())
            backup=Path(s.migration_backup)
            with closing(sqlite3.connect(backup)) as original:
                self.assertEqual(original.execute('PRAGMA user_version').fetchone()[0],4)
                self.assertEqual(original.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                for t,rows in originals.items():self.assertEqual(original.execute('SELECT * FROM '+t+' ORDER BY 1').fetchall(),rows)
        finally:s.close()
        s=Store(target).open()
        try:self.assertIsNone(s.migration_backup);self.assertEqual(sum(p['amount'] for p in s.positions()),102000)
        finally:s.close()


if __name__=='__main__':unittest.main()
