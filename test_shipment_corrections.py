"""Fictional shipment preview, atomic withdrawal, replacement and restore cases."""
import base64
import concurrent.futures
from contextlib import closing
from io import BytesIO
import json
import sqlite3
import unittest
from zipfile import ZipFile

import test_inventory_business as fixtures
from inventory_business import withdraw_shipment,WAREHOUSES
from inventory_db import Store,MAX_MILLI,SCHEMA_VERSION
from inventory_reports import activity_report


class ShipmentCorrectionTests(unittest.TestCase):
    setUp=fixtures.BusinessTests.setUp
    tearDown=fixtures.BusinessTests.tearDown
    login=fixtures.BusinessTests.login
    post=fixtures.BusinessTests.post
    body=fixtures.BusinessTests.body
    shipbody=fixtures.BusinessTests.shipbody
    count=fixtures.BusinessTests.count

    def snapshot(self):
        with self.service.store() as s:
            return {table:[tuple(r) for r in s.con.execute('SELECT * FROM '+table+' ORDER BY 1')]
                    for table in ('meta','movements','shipments','shipment_items','shipment_cancellations','lan_requests','lan_audit')}

    def ship(self,body=None):
        response=self.post('shipment/create',body or self.shipbody())
        self.assertEqual(response.status_code,200,response.text)
        return response.json()['id']

    def withdraw(self,sid,**overrides):
        return self.post('shipment/withdraw',self.body(id=sid,reason='数量填写有误，虚构验证',confirmation='撤回出库',**overrides))

    def test_preview_has_no_stock_number_audit_or_request_side_effect(self):
        body=self.shipbody();before=self.snapshot()
        result=self.post('shipment/preview',body)
        self.assertEqual(result.status_code,200,result.text)
        html=result.json()['html'];self.assertIn('虚构客户公司',html);self.assertIn('虚构洁净包装袋',html)
        self.assertNotIn('<nav>',html);self.assertNotIn('<script',html)
        self.assertEqual(len(result.json()['preview_hash']),64)
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.count(),100000)
        body['preview_hash']=result.json()['preview_hash']
        sid=self.ship(body)
        self.assertEqual(self.count(),98000)
        self.assertEqual(self.client.get('/api/shipment/detail',params={'id':sid}).json()['status'],'issued')

    def test_preview_escapes_user_text_and_stale_preview_cannot_commit(self):
        body=self.shipbody();body['values']['note']='<script>alert(1)</script>'
        preview=self.post('shipment/preview',body).json()
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;',preview['html'])
        body['preview_hash']=preview['preview_hash'];body['values']['reviewer']='修改后的审核人'
        before=self.snapshot();rejected=self.post('shipment/create',body)
        self.assertEqual(rejected.status_code,400,rejected.text);self.assertIn('重新预览',rejected.json()['error'])
        self.assertEqual(self.snapshot(),before)

    def test_stock_and_product_edits_after_preview_are_rechecked(self):
        body=self.shipbody();body['preview_hash']=self.post('shipment/preview',body).json()['preview_hash']
        with self.service.store() as s:
            s.con.execute("UPDATE products SET name='预览后已改名' WHERE id=?",(self.pid,))
        self.assertEqual(self.post('shipment/create',body).status_code,400)
        body.pop('preview_hash');body['preview_hash']=self.post('shipment/preview',body).json()['preview_hash']
        with self.service.store() as s:s.issue(self.pos,'99','其他出库','另一位操作员')
        before=self.snapshot();self.assertEqual(self.post('shipment/create',body).status_code,400)
        self.assertEqual(self.snapshot(),before)

    def test_withdraw_restores_exact_original_batches_without_overwriting_later_receipt(self):
        with self.service.store() as s:
            s.receipt(self.pid,'仓2','SAMPLE','2035-01-01','可用','10','期初','虚构',warehouse=WAREHOUSES[1])
            pos2=next(p['id'] for p in s.positions() if p['warehouse']==WAREHOUSES[1])
        body=self.shipbody();body['items']=[dict(position_id=self.pos,amount='2.25',note='首行'),dict(position_id=pos2,amount='3.125',note='次行')]
        sid=self.ship(body)
        pdf=self.client.get('/api/shipment/pdf',params={'id':sid}).content
        upload=self.post('shipment/attachment/upload',self.body(shipment_id=sid,filename='虚构签收单.pdf',content=base64.b64encode(pdf).decode()))
        self.assertEqual(upload.status_code,200,upload.text)
        with self.service.store() as s:
            original=tuple(s.con.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone())
            attachments=[tuple(r) for r in s.con.execute('SELECT * FROM shipment_attachments')]
            s.receipt(self.pid,'A-01','LOT-A','2035-01-01','可用','7','采购入库','虚构',production_date='2026-01-01')
        result=self.withdraw(sid);self.assertEqual(result.status_code,200,result.text)
        with self.service.store() as s:
            self.assertEqual(s.position(self.pos)['amount'],107000);self.assertEqual(s.position(pos2)['amount'],10000)
            self.assertEqual(tuple(s.con.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone()),original)
            self.assertEqual([tuple(r) for r in s.con.execute('SELECT * FROM shipment_attachments')],attachments)
            self.assertEqual(s.con.execute("SELECT count(*) FROM movements WHERE kind='出库撤回'").fetchone()[0],2)
            self.assertEqual(s.con.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertFalse(s.con.execute('PRAGMA foreign_key_check').fetchall())
            self.assertEqual(activity_report(s,product_id=self.pid)['series'][-1]['balance'],117000)
        detail=self.client.get('/api/shipment/detail',params={'id':sid}).json()
        self.assertEqual(detail['status'],'withdrawn');self.assertEqual(detail['items'][1]['amount'],'3.125')
        self.assertEqual(detail['document']['items'][1]['note'],'次行')
        self.assertEqual(self.client.get('/api/shipment/attachments',params={'id':sid}).json()['rows'][0]['original_name'],'虚构签收单.pdf')

    def test_idempotency_and_distinct_requests_do_not_return_stock_twice(self):
        sid=self.ship();body=self.body(id=sid,reason='重复点击验证',confirmation='撤回出库')
        first=self.post('shipment/withdraw',body);self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(first.json(),self.post('shipment/withdraw',body).json())
        self.assertEqual(self.withdraw(sid).status_code,400);self.assertEqual(self.count(),100000)
        self.login('admin')
        rows=self.client.get('/api/audit').json()['rows'];logs=[r for r in rows if r['action']=='撤回出库']
        self.assertEqual(len(logs),1);self.assertIn('重复点击验证',logs[0]['detail'])

    def test_concurrent_withdrawal_has_one_winner(self):
        sid=self.ship()
        def attempt(_):
            store=Store(self.profile/'inventory.sqlite').open()
            try:
                try:withdraw_shipment(store,sid,'并发撤回验证','虚构操作员');return True
                except ValueError:return False
            finally:store.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt,range(2))),[False,True])
        self.assertEqual(self.count(),100000)

    def test_failed_second_line_rolls_back_all_returned_stock(self):
        with self.service.store() as s:
            s.receipt(self.pid,'仓2','OVERFLOW','','可用','5','期初','虚构')
            pos2=next(p['id'] for p in s.positions() if p['lot']=='OVERFLOW')
        body=self.shipbody();body['items'].append(dict(position_id=pos2,amount='2',note=''))
        sid=self.ship(body)
        with self.service.store() as s:
            current=s.position(pos2)['amount'];s._write_movement(pos2,'入库','极值测试',MAX_MILLI-current,'虚构','','')
        before=self.snapshot();result=self.withdraw(sid)
        self.assertEqual(result.status_code,400,result.text);self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.count(),98000)

    def test_permissions_confirmation_and_reason(self):
        sid=self.ship();self.login('viewer')
        self.assertEqual(self.post('shipment/preview',self.shipbody()).status_code,403)
        self.assertEqual(self.withdraw(sid).status_code,403)
        self.login('admin')
        self.assertEqual(self.post('shipment/withdraw',self.body(id=sid,reason='')).status_code,400)
        self.assertEqual(self.post('shipment/withdraw',self.body(id=sid,reason='',confirmation='撤回出库')).status_code,400)
        self.assertEqual(self.withdraw(sid).status_code,200)

    def test_admin_can_rename_unit_after_movements_without_rewriting_history(self):
        def product(pid):
            return next(p for p in self.client.get('/api/state').json()['products'] if p['id']==pid)

        sid=self.ship()
        urls=[f'/api/shipment/{fmt}?id={sid}' for fmt in ('pdf','word')]
        documents=[self.client.get(url).content for url in urls]
        original=product(self.pid)
        self.assertTrue(original['has_records'])
        updated=dict(original,unit='件',name='更新后的虚构商品',
                     expiry_warning_days=str(original['expiry_warning_days']))
        operator_edit=self.post('product/save',self.body(id=self.pid,expected_product=original,values=updated))
        self.assertEqual(operator_edit.status_code,403,operator_edit.text)

        created=self.post('product/save',self.body(values=dict(name='尚无流水的商品',category='产品',unit='包')))
        self.assertEqual(created.status_code,200,created.text)
        other_id=created.json()['id']
        other=product(other_id)
        self.assertFalse(other['has_records'])
        other_values=dict(other,unit='箱',expiry_warning_days=str(other['expiry_warning_days']))
        saved=self.post('product/save',self.body(id=other_id,expected_product=other,values=other_values))
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(product(other_id)['unit'],'箱')

        self.login('admin')
        saved=self.post('product/save',self.body(id=self.pid,expected_product=original,values=updated))
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(product(self.pid)['unit'],'件')
        self.assertEqual(product(self.pid)['name'],updated['name'])
        self.assertEqual(self.count(),98000)
        self.assertEqual([self.client.get(url).content for url in urls],documents)
        self.assertEqual(self.client.get(f'/api/shipment/detail?id={sid}').json()['document']['items'][0]['unit'],'只')
        issued=self.post('stock/issue',self.body(position_id=self.pos,amount='1',reason='样品赠送'))
        self.assertEqual(issued.status_code,200,issued.text)
        with self.service.store() as store:
            units={m['id']:m['unit'] for m in store.movements()}
            self.assertEqual(units[issued.json()['id']],'件')
            self.assertEqual(set(units.values()),{'件','只'})

    def test_direct_stock_cancellation_updates_only_the_original_batch_once(self):
        issued=self.post('stock/issue',self.body(position_id=self.pos,amount='3.5',reason='样品赠送',contract_no='QA-001'))
        self.assertEqual(issued.status_code,200,issued.text)
        movement_id=issued.json()['id']
        with self.service.store() as store:
            store.receipt(self.pid,'A-01','LOT-A','2035-01-01','可用','8','采购入库','虚构管理员',production_date='2026-01-01')
        self.assertEqual(self.count(),104500)
        payload=self.body(id=movement_id,reason='数量登记有误',confirmation='撤销出库')
        self.login('viewer')
        self.assertEqual(self.post('stock/withdraw',payload).status_code,403)
        self.login('operator')
        response=self.post('stock/withdraw',payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.post('stock/withdraw',payload).json(),response.json())
        self.assertEqual(self.post('stock/withdraw',dict(payload,request_id=self.body()['request_id'])).status_code,400)
        self.assertEqual(self.count(),108000)
        rows={row['id']:row for row in self.client.get('/api/movements').json()['rows']}
        original=rows[movement_id]
        reversal=rows[response.json()['reversal_id']]
        self.assertEqual(original['kind_label'],'出库（已撤销）')
        self.assertEqual(reversal['kind_label'],'出库撤销')
        self.assertEqual(reversal['position_id'],self.pos)
        self.assertEqual((reversal['delta_milli'],reversal['unit'],reversal['contract_no']),(3500,'只','QA-001'))
        self.login('admin')
        audited=[row for row in self.client.get('/api/audit').json()['rows'] if row['action']=='撤销出库']
        self.assertEqual(len(audited),1)
        self.assertIn('数量登记有误',audited[0]['detail'])

    def test_linked_shipment_line_can_only_be_cancelled_as_a_whole(self):
        sid=self.ship()
        movement=next(row for row in self.client.get('/api/movements').json()['rows'] if row['shipment_id']==sid)
        result=self.post('stock/withdraw',self.body(id=movement['id'],reason='虚构验证',confirmation='撤销出库'))
        self.assertEqual(result.status_code,400,result.text)
        self.assertEqual(self.count(),98000)
        self.assertEqual(self.withdraw(sid).status_code,200)
        self.assertEqual(self.count(),100000)
        cancelled=next(row for row in self.client.get('/api/movements').json()['rows'] if row['id']==movement['id'])
        self.assertTrue(cancelled['issue_cancelled'])

    def test_v11_upgrade_creates_stock_cancellation_table_and_preserves_history(self):
        sid=self.ship()
        target=self.root/'虚构v11.sqlite'
        with self.service.store() as store:
            store.backup(target)
        with closing(sqlite3.connect(target)) as original:
            original.execute('DROP TABLE stock_issue_cancellations')
            from test_helpers import remove_receipt_and_address_fields
            remove_receipt_and_address_fields(original)
            original.execute('PRAGMA user_version=11')
            original.commit()
            shipment=original.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone()
        upgraded=Store(target).open()
        try:
            self.assertEqual(upgraded.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertEqual(upgraded.con.execute('SELECT count(*) FROM stock_issue_cancellations').fetchone()[0],0)
            self.assertEqual(tuple(upgraded.con.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone()),shipment)
            self.assertEqual(upgraded.position(self.pos)['amount'],98000)
            self.assertFalse(upgraded.con.execute('PRAGMA foreign_key_check').fetchall())
            with closing(sqlite3.connect(upgraded.migration_backup)) as backup:
                self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0],11)
        finally:
            upgraded.close()

    def test_reissue_links_new_number_and_deducts_only_new_quantity(self):
        sid=self.ship();self.assertEqual(self.withdraw(sid).status_code,200)
        body=self.shipbody();body['replaces_id']=sid;body['items'][0]['amount']='3'
        body['values']['contract_no']='修改后的合同'
        body['preview_hash']=self.post('shipment/preview',body).json()['preview_hash']
        new=self.ship(body);self.assertNotEqual(new,sid);self.assertEqual(self.count(),97000)
        old=self.client.get('/api/shipment/detail',params={'id':sid}).json()
        self.assertEqual(old['replacement']['id'],new)
        self.assertEqual(self.client.get('/api/shipment/detail',params={'id':new}).json()['replaces_id'],sid)
        self.assertEqual(self.post('shipment/create',body).json()['id'],new)
        body=self.shipbody();body['replaces_id']=sid
        self.assertEqual(self.post('shipment/create',body).status_code,400)
        self.assertEqual(self.count(),97000)

    def test_withdrawn_downloads_are_marked_but_frozen_originals_remain(self):
        sid=self.ship();pdf=self.client.get('/api/shipment/pdf',params={'id':sid}).content
        with self.service.store() as s:original=tuple(s.con.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone())
        self.assertEqual(self.withdraw(sid).status_code,200)
        self.login('viewer')
        html=self.client.get('/api/shipment/print',params={'id':sid});self.assertIn('此单不再用于发货',html.text)
        newpdf=self.client.get('/api/shipment/pdf',params={'id':sid});self.assertEqual(newpdf.status_code,200)
        self.assertTrue(newpdf.content.startswith(b'%PDF'));self.assertNotEqual(newpdf.content,pdf)
        word=self.client.get('/api/shipment/word',params={'id':sid});self.assertEqual(word.status_code,200)
        with ZipFile(BytesIO(word.content)) as z:self.assertIn('已撤销',z.read('word/document.xml').decode())
        with self.service.store() as s:self.assertEqual(tuple(s.con.execute('SELECT document,pdf FROM shipments WHERE id=?',(sid,)).fetchone()),original)

    def test_backup_restore_keeps_withdrawal_and_reissue_links(self):
        sid=self.ship();self.assertEqual(self.withdraw(sid).status_code,200)
        body=self.shipbody();body['replaces_id']=sid;new=self.ship(body)
        with self.service.store() as s:
            backup=self.service.profile/'backups'/'inventory_restore_test.sqlite';backup.parent.mkdir(exist_ok=True);s.backup(backup)
            self.service.settings['backup_directory']=str(backup.parent)
            user=dict(s.con.execute("SELECT * FROM lan_users WHERE username='admin'").fetchone())
            self.service.restore_inventory(s,user,backup.name)
            self.assertEqual(s.con.execute('SELECT replaces_id FROM shipments WHERE id=?',(new,)).fetchone()[0],sid)
            self.assertEqual(s.con.execute('SELECT count(*) FROM shipment_cancellations').fetchone()[0],1)
            self.assertEqual(s.position(self.pos)['amount'],98000)
            self.assertFalse(s.con.execute('PRAGMA foreign_key_check').fetchall())

    def test_v10_migration_keeps_all_original_records_and_upgrade_backup(self):
        sid=self.ship();target=self.root/'虚构v10.sqlite'
        with self.service.store() as s:s.backup(target)
        with closing(sqlite3.connect(target)) as con:
            from test_helpers import remove_shipment_corrections
            remove_shipment_corrections(con)
            con.execute('PRAGMA user_version=10');con.commit()
            original=con.execute('SELECT * FROM shipments WHERE id=?',(sid,)).fetchone()
        upgraded=Store(target).open()
        try:
            self.assertEqual(upgraded.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertEqual(tuple(upgraded.con.execute('SELECT * FROM shipments WHERE id=?',(sid,)).fetchone())[:-1],original)
            self.assertEqual(upgraded.con.execute('SELECT count(*) FROM shipment_cancellations').fetchone()[0],0)
            with closing(sqlite3.connect(upgraded.migration_backup)) as old:self.assertEqual(old.execute('PRAGMA user_version').fetchone()[0],10)
        finally:upgraded.close()


if __name__=='__main__':unittest.main()
