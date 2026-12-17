"""Fictional checks for v1.3.10 product identity, contracts and location handling."""
import csv,io,json,sqlite3,tempfile,unittest,uuid
from contextlib import closing
from pathlib import Path
from fastapi.testclient import TestClient
from inventory_db import Store,SCHEMA_VERSION
from inventory_lan_core import initialize_profile,InventoryService
from inventory_lan_api import create_app
from inventory_business import save_customer,create_shipment,transfer
from inventory_import import read_import_file,preview_import,apply_import,PRODUCTS,OPENING,TEMPLATES

class ProductFieldTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.profile=self.root/'主机数据'
        initialize_profile(self.profile,'admin','虚构管理员','123456',program_folder=self.root)
        self.service=InventoryService(self.profile,program_folder=self.root)
        self.client=TestClient(create_app(self.service,local_http_test=True));self.client.__enter__()
        login=self.client.post('/api/auth/login',headers={'Origin':'http://testserver'},json={'username':'admin','password':'123456'})
        self.assertEqual(login.status_code,200);self.csrf=login.json()['csrf']
    def tearDown(self):self.client.__exit__(None,None,None);self.tmp.cleanup()
    def post(self,path,**values):
        data=dict(request_id=str(uuid.uuid4()),generation=self.client.get('/api/state').json()['generation'],**values)
        return self.client.post('/api/'+path,headers={'Origin':'http://testserver','X-CSRF-Token':self.csrf},json=data)
    def product(self,**values):
        data=dict(name='虚构洁净包装袋',model='M-20',specification='200×300mm',supplier='虚构供应商甲',brand='虚构品牌甲',category='产品',unit='包',minimum='0')|values
        result=self.post('product/save',values=data);self.assertEqual(result.status_code,200,result.text);return result.json()['id']
    def receipt(self,pid,location='仓1',**values):
        result=self.post('stock/receipt',product_id=pid,location=location,lot='QA-LOT',expiry='2035-01-01',status='合格',amount='20',reason='采购入库',**values)
        self.assertEqual(result.status_code,200,result.text)
        return next(p for p in self.client.get('/api/state').json()['positions'] if p['product_id']==pid and p['location']==location)['id']
    def csv(self,name,rows):
        p=self.root/name
        with p.open('w',encoding='utf-8-sig',newline='') as f:csv.writer(f).writerows(rows)
        return p
    def test_code_free_product_edit_keeps_links_and_freezes_business_details(self):
        pid=self.product();pos=self.receipt(pid)
        other=self.product(name='虚构滤芯')
        with self.service.store() as s:
            old=dict(s.product(pid));self.assertNotEqual(old['sku'],s.product(other)['sku']);before=s.movement_count()
        values={k:old[k] for k in ('name','model','specification','supplier','brand','category','unit','notes')}
        values.update(supplier='虚构供应商乙',brand='虚构品牌乙',minimum='0')
        r=self.post('product/save',id=pid,expected_product=old,values=values);self.assertEqual(r.status_code,200,r.text)
        with self.service.store() as s:
            self.assertEqual(s.product(pid)['sku'],old['sku']);self.assertEqual(s.position(pos)['supplier'],'虚构供应商乙')
            self.assertEqual(s.position(pos)['brand'],'虚构品牌乙');self.assertEqual(s.position(pos)['amount'],20000)
            previous=s.movements()[0];self.assertEqual(previous['supplier'],'虚构供应商甲');self.assertEqual(previous['brand'],'虚构品牌甲')
            self.assertEqual(s.movement_count(),before)
    def test_contract_and_custom_location_export_as_day_without_product_codes(self):
        pid=self.product();pos=self.receipt(pid,'自定冷藏区')
        result=self.post('stock/issue',position_id=pos,amount='2.5',reason='其他出库',contract_no='HT-20261110-甲')
        self.assertEqual(result.status_code,200,result.text)
        movement=self.client.get('/api/movements?search=HT-20261110-甲').json()['rows'][0]
        self.assertEqual(movement['location'],'自定冷藏区');self.assertEqual(movement['contract_no'],'HT-20261110-甲')
        self.assertEqual(movement['supplier'],'虚构供应商甲')
        for route in ['export/stock','export/movements']:
            response=self.client.get('/api/'+route);self.assertEqual(response.status_code,200,response.text)
            rows=list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))));self.assertTrue(rows)
            self.assertTrue({'供应商/品牌','库位'}<=set(rows[0]));self.assertFalse({'编码','商品编码','关联单号','供应商','品牌'}&set(rows[0]))
            self.assertEqual(list(rows[0])[:4],['商品名称','供应商/品牌','型号','规格'])
            date_headers=list(rows[0])[-5:-1] if route.endswith('stock') else list(rows[0])[-4:]
            self.assertEqual(date_headers,['生产日期','有效期时长','有效期单位','到期日期'])
            self.assertEqual(rows[0]['供应商/品牌'],'虚构供应商甲 / 虚构品牌甲')
            self.assertEqual(rows[0]['库位'],'自定冷藏区')
            if route.endswith('movements'):
                self.assertRegex(rows[0]['日期'],r'^\d{4}-\d{2}-\d{2}$');self.assertEqual(rows[0]['合同号'],'HT-20261110-甲')
                self.assertEqual(rows[0]['数量变动'],'-2.5');self.assertEqual(rows[0]['变动后数量'],'17.5')
            else:
                self.assertEqual(rows[0]['数量'],'17.5');self.assertEqual(list(rows[0])[-1],'备注')
                self.assertNotIn('来源',rows[0])
        count=self.client.get('/api/movements').json()['count']
        bad=self.post('stock/issue',position_id=pos,amount='1',reason='其他出库',contract_no='x'*301)
        self.assertEqual(bad.status_code,400);self.assertEqual(self.client.get('/api/movements').json()['count'],count)
    def test_shipment_contract_is_actual_contract_not_generated_number(self):
        pid=self.product();pos=self.receipt(pid)
        with self.service.store() as s:
            cid=save_customer(s,dict(name='虚构客户甲'))['id'];customer=s.con.execute('SELECT * FROM customers WHERE id=?',(cid,)).fetchone()
            for contract in ('真实填写格式-001',''):
                result=create_shipment(s,cid,customer['revision'],dict(ship_date='2026-11-10',contract_no=contract,reviewer='虚构审核'),[dict(position_id=pos,amount='1')],'虚构操作员')
                row=s.movements()[0];self.assertEqual(row['contract_no'],contract);self.assertEqual(row['operation_no'],result['number'])
                self.assertNotEqual(row['contract_no'],result['number'])
    def test_warehouse_transfer_preserves_quality_quantity_brand_and_locations(self):
        pid=self.product();source=self.receipt(pid,'仓2',warehouse='不合格品仓库',disposition='待处理')
        with self.service.store() as s:
            result=transfer(s,source,'3','样品仓库','自定样品架','','损坏','留样','虚构操作员')
            target=s.position(result['target_id']);self.assertEqual(target['amount'],3000);self.assertEqual(s.position(source)['amount'],17000)
            self.assertEqual(target['status'],'损坏');self.assertEqual(target['brand'],'虚构品牌甲');self.assertEqual(target['supplier'],'虚构供应商甲')
            rows=s.movements(limit=2);self.assertEqual({r['kind'] for r in rows},{'划入','划出'});self.assertEqual({r['contract_no'] for r in rows},{''})
            self.assertEqual({r['location'] for r in rows},{'仓2','自定样品架'})
    def test_movement_order_uses_full_time_with_stable_same_time_order(self):
        pid=self.product();pos=self.receipt(pid)
        with self.service.store() as s:
            s.issue(pos,'1','其他出库','虚构');s.issue(pos,'1','其他出库','虚构');ids=sorted(r['id'] for r in s.movements())
            s.con.execute('UPDATE movements SET created_at=? WHERE id=?',('2026-11-10 18:00:00',ids[0]))
            s.con.execute('UPDATE movements SET created_at=? WHERE id IN (?,?)',('2026-11-10 08:00:00',ids[1],ids[2]))
            self.assertEqual([r['id'] for r in s.movements()],[ids[0],ids[2],ids[1]])
    def test_code_free_imports_match_details_and_reject_ambiguous_names(self):
        product_file=self.csv('商品.csv',[TEMPLATES[PRODUCTS],['模拟软管','T-1','1m','虚构供应商','虚构品牌','产品','根','0','','30']])
        with self.service.store() as s:
            plan=preview_import(s,read_import_file(product_file));self.assertTrue(plan.can_import,plan.rows[0].errors);apply_import(s,plan,'虚构')
            p=s.products()[0];self.assertEqual(p['supplier'],'虚构供应商');self.assertEqual(p['name'],'模拟软管')
            s.save_product(dict(name='模拟软管',model='T-2',supplier='虚构供应商',brand='其他品牌',category='产品',unit='根'),'虚构')
            bad=self.csv('歧义.csv',[['商品名称','库位','数量'],['模拟软管','仓1','2']]);plan=preview_import(s,read_import_file(bad),OPENING)
            self.assertFalse(plan.can_import);self.assertIn('多个同名',plan.rows[0].errors[0])
            good=self.csv('库存.csv',[['商品名称','型号','供应商','品牌','库位','数量','单位'],['模拟软管','T-1','虚构供应商','虚构品牌','仓2','2','根']])
            plan=preview_import(s,read_import_file(good),OPENING);self.assertTrue(plan.can_import,plan.rows[0].errors);apply_import(s,plan,'虚构')
            self.assertEqual(s.positions()[0]['product_id'],p['id']);self.assertEqual(s.positions()[0]['amount'],2000)
            duplicate=self.csv('重复.csv',[TEMPLATES[PRODUCTS],['新增虚构商品','M','','供货商','品牌','产品','件'],['新增虚构商品','M','','供货商','品牌','产品','件']])
            plan=preview_import(s,read_import_file(duplicate));self.assertEqual(plan.error_count,2)
    def test_v5_upgrade_preserves_accounts_batches_and_delivery_documents(self):
        path=self.root/'旧版虚构.sqlite';s=Store.create(path)
        pid=s.save_product(dict(sku='OLD-001',name='旧版虚构商品',brand='旧品牌',category='产品',unit='件'),'虚构')
        s.receipt(pid,'旧库位','OLD-LOT','','可用','5','采购入库','虚构');pos=s.positions()[0]['id']
        cid=save_customer(s,dict(name='旧版虚构客户'))['id'];c=s.con.execute('SELECT * FROM customers WHERE id=?',(cid,)).fetchone()
        shipment=create_shipment(s,cid,c['revision'],dict(ship_date='2026-11-10',contract_no='旧合同-007',reviewer='虚构'),[dict(position_id=pos,amount='1')],'虚构')
        doc=tuple(s.con.execute('SELECT document,pdf FROM shipments').fetchone());count=s.movement_count();amount=s.position(pos)['amount']
        import inventory_lan_auth as auth
        auth.install_tables(s.con);auth.create_user(s.con,'oldadmin','虚构旧管理员','123456','admin',False)
        account=tuple(s.con.execute('SELECT * FROM lan_users').fetchone())
        from test_helpers import remove_shipment_corrections
        remove_shipment_corrections(s.con)
        s.con.execute('ALTER TABLE products DROP COLUMN supplier')
        s.con.execute('ALTER TABLE customers DROP COLUMN short_name')
        s.con.execute('ALTER TABLE customers DROP COLUMN contacts_json')
        s.con.execute('DROP TABLE shipment_attachments')
        for field in ('brand_snapshot','supplier_snapshot','contract_no'):s.con.execute('ALTER TABLE movements DROP COLUMN '+field)
        s.con.execute('PRAGMA user_version=5');s.close()
        upgraded=Store(path).open()
        try:
            self.assertEqual(upgraded.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertEqual(tuple(upgraded.con.execute('SELECT * FROM lan_users').fetchone()),account)
            self.assertEqual(upgraded.product(pid)['sku'],'OLD-001');self.assertEqual(upgraded.position(pos)['amount'],amount);self.assertEqual(upgraded.movement_count(),count)
            self.assertEqual(tuple(upgraded.con.execute('SELECT document,pdf FROM shipments').fetchone()),doc)
            self.assertEqual(upgraded.movements()[0]['contract_no'],'旧合同-007');self.assertEqual(upgraded.movements()[0]['brand'],'旧品牌')
            self.assertEqual(upgraded.movements()[0]['supplier'],'');self.assertEqual(upgraded.product(pid)['supplier'],'')
            self.assertIsNone(upgraded.con.execute('PRAGMA foreign_key_check').fetchone())
            with closing(sqlite3.connect(upgraded.migration_backup)) as backup:self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0],5)
        finally:upgraded.close()

    def test_receipt_notes_are_batch_specific_distinct_and_read_only(self):
        pid=self.product(notes='商品资料备注不能混入');first=self.receipt(pid,note='首批入库\n外箱完好')
        self.receipt(pid,note='追加收货');self.receipt(pid,note='首批入库\n外箱完好');self.receipt(pid,note='')
        second=self.receipt(pid,'仓2',note='另一库位的备注')
        other=self.product(name='另一商品',notes='另一商品资料备注');other_pos=self.receipt(other,note='另一个商品的入库备注')
        with self.service.store() as s:
            s.issue(first,'1','其他出库','虚构',note='出库备注不能混入')
            s.count(first,'79','盘点','虚构',note='盘点说明不能混入')
            s.receipt(pid,'仓1','另一批号','2035-01-01','合格','2','采购入库','虚构',note='另一批号的备注')
            before=[tuple(r) for r in s.con.execute('SELECT * FROM movements ORDER BY id')];changes=s.con.total_changes
            notes=s.receipt_notes()
            self.assertEqual(notes[first],'首批入库\n外箱完好\n追加收货');self.assertEqual(notes[second],'另一库位的备注')
            self.assertEqual(notes[other_pos],'另一个商品的入库备注');self.assertEqual(changes,s.con.total_changes)
            self.assertEqual(before,[tuple(r) for r in s.con.execute('SELECT * FROM movements ORDER BY id')])
        rows={p['id']:p for p in self.client.get('/api/state').json()['positions']}
        self.assertEqual(rows[first]['receipt_note'],notes[first]);self.assertEqual(rows[first]['amount'],79000)
        self.assertEqual(rows[second]['receipt_note'],'另一库位的备注')

    def test_transfers_keep_only_receipt_notes_known_at_transfer_time(self):
        pid=self.product();source=self.receipt(pid,note='首次入库备注')
        with self.service.store() as s:
            target=transfer(s,source,'5','样品仓库','仓1','','合格','取样划转','虚构')['target_id']
            self.assertEqual(s.receipt_notes()[target],'首次入库备注')
            s.receipt(pid,'仓1','QA-LOT','2035-01-01','合格','5','采购入库','虚构',note='后来追加的备注')
            self.assertEqual(s.receipt_notes()[target],'首次入库备注')
            bad=transfer(s,target,'2','不合格品仓库','仓2','待处理','不合格','复检','虚构')['target_id']
            self.assertEqual(s.receipt_notes()[bad],'首次入库备注')
            transfer(s,source,'2','样品仓库','仓1','','合格','第二次取样','虚构')
            self.assertEqual(s.receipt_notes()[target],'首次入库备注\n后来追加的备注')
            transfer(s,bad,'1','合格品仓库','仓1','','合格','复检合格','虚构')
            self.assertEqual(s.receipt_notes()[source],'首次入库备注\n后来追加的备注')
            expected=s.receipt_notes();amounts={r['id']:r['amount'] for r in s.positions(True)}
        with self.service.store() as reopened:
            self.assertEqual(reopened.receipt_notes(),expected)
            self.assertEqual({r['id']:r['amount'] for r in reopened.positions(True)},amounts)

    def test_stock_csv_exports_real_receipt_notes_last_and_keeps_origins(self):
        pid=self.product(notes='商品资料备注');pos=self.receipt(pid,note='=虚构公式\n带逗号,和引号"的备注')
        blank=self.receipt(pid,'仓2',warehouse='不合格品仓库',disposition='待处理')
        with self.service.store() as s:
            s.con.execute("UPDATE positions SET origin='客户退货' WHERE id=?",(blank,))
        state={p['id']:p for p in self.client.get('/api/state').json()['positions']}
        self.assertEqual(state[blank]['receipt_note'],'');self.assertEqual(state[blank]['origin'],'客户退货')
        response=self.client.get('/api/export/stock');self.assertEqual(response.status_code,200)
        reader=csv.DictReader(io.StringIO(response.content.decode('utf-8-sig')));rows=list(reader)
        self.assertEqual(reader.fieldnames[-1],'备注');self.assertNotIn('来源',reader.fieldnames)
        by_location={r['库位']:r for r in rows}
        self.assertEqual(by_location['仓1']['备注'],"'=虚构公式\n带逗号,和引号\"的备注")
        self.assertEqual(by_location['仓2']['备注'],'')
        records=self.client.get('/api/movements').json()['rows']
        self.assertEqual(next(r for r in records if r['position_id']==pos)['note'],'=虚构公式\n带逗号,和引号"的备注')

    def test_combined_export_import_keeps_supplier_brand_identity(self):
        first=self.product();self.receipt(first)
        self.product(supplier='虚构供应商乙',brand='虚构品牌乙')
        response=self.client.get('/api/export/stock')
        exported=list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
        exported[0].update(库位='新仓位',批号='NEW-LOT',数量='3')
        file=self.csv('合并列库存.csv',[list(exported[0])]+[list(r.values()) for r in exported])
        with self.service.store() as s:
            plan=preview_import(s,read_import_file(file),OPENING)
            self.assertTrue(plan.can_import,plan.rows[0].errors);self.assertEqual(plan.rows[0].product_id,first)
            apply_import(s,plan,'虚构')
            self.assertEqual(next(r for r in s.positions() if r['location']=='新仓位')['amount'],3000)
            duplicate=preview_import(s,read_import_file(file),OPENING)
            self.assertFalse(duplicate.can_import)
            product_file=self.csv('合并列商品.csv',[['商品名称','型号','规格','供应商/品牌','单位'],['虚构洁净包装袋','M-20','200×300mm','虚构供应商甲/虚构品牌甲','包']])
            plan=preview_import(s,read_import_file(product_file),PRODUCTS,True)
            self.assertTrue(plan.can_import,plan.rows[0].errors);apply_import(s,plan,'虚构')
            self.assertEqual(s.product(first)['supplier'],'虚构供应商甲');self.assertEqual(s.product(first)['brand'],'虚构品牌甲')
            unknown=self.csv('未知合并列商品.csv',[['商品名称','供应商/品牌','单位'],['新商品','不应猜测 / 供应商还是品牌','包']])
            plan=preview_import(s,read_import_file(unknown),PRODUCTS)
            self.assertFalse(plan.can_import);self.assertIn('分别填写',plan.rows[0].errors[0])
            s.save_product(dict(name='虚构洁净包装袋',model='M-20',specification='200×300mm',supplier='虚构供应商甲 / 虚构品牌甲',brand='',category='产品',unit='包'),'虚构')
            plan=preview_import(s,read_import_file(product_file),PRODUCTS,True)
            self.assertFalse(plan.can_import);self.assertIn('多个同名',plan.rows[0].errors[0])

if __name__=='__main__':unittest.main()
