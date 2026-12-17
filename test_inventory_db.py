import sqlite3
import tempfile
import threading
import unittest
import shutil
from unittest.mock import patch
from contextlib import closing
from pathlib import Path

from inventory_db import Store, parse_qty, fmt_qty, MAX_MILLI, SCHEMA_VERSION

_fixture_dir = tempfile.TemporaryDirectory(prefix='inventory_fixture_v1_')
LEGACY_FIXTURE = Path(_fixture_dir.name) / 'inventory_v1.sqlite'
with closing(sqlite3.connect(LEGACY_FIXTURE)) as _fixture:
    _fixture.executescript((Path(__file__).parent / 'testdata' / 'inventory_v1.sql').read_text(encoding='utf-8'))
def tearDownModule(): _fixture_dir.cleanup()


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'库存数据.sqlite'
        self.store=Store.create(self.path)
        self.pid=self.store.save_product(dict(sku='EX-01',name='示例产品',model='M-1',brand='示例',category='产品',unit='件',minimum='2'), '测试人员')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def receipt(self, amount='10',lot='L1',expiry=''):
        self.store.receipt(self.pid,'主仓 A01',lot,expiry,'可用',amount,'采购入库','测试人员')

    def test_stock_ledger_and_reopen(self):
        self.receipt()
        pos=self.store.positions()[0]
        self.store.issue(pos['id'],'3','销售发货','测试人员','客户甲')
        self.store.count(pos['id'],'6','盘点核对','测试人员')
        self.assertEqual(self.store.position(pos['id'])['amount'],6000)
        self.assertEqual([r['delta_milli'] for r in self.store.movements()],[-1000,-3000,10000])
        self.store.close(); self.store=Store(self.path).open()
        self.assertEqual(self.store.position(pos['id'])['amount'],6000)

    def test_oversell_batch_isolation_and_decimals(self):
        self.receipt('1.250','L1'); self.receipt('4','L2')
        positions=self.store.positions()
        p1=next(r for r in positions if r['lot']=='L1')
        with self.assertRaisesRegex(ValueError,'库存不足'):
            self.store.issue(p1['id'],'2','销售发货','测试人员')
        self.assertEqual(self.store.position(p1['id'])['amount'],1250)
        self.assertEqual(fmt_qty(parse_qty('1.250')),'1.25')
        with self.assertRaisesRegex(ValueError,'3 位小数'): parse_qty('0.0001')

    def test_product_uniqueness_and_immutable_unit_after_movement(self):
        with self.assertRaisesRegex(ValueError,'编码已存在'):
            self.store.save_product(dict(sku='ex-01',name='重复',category='样品',unit='件'),'测试人员')
        self.receipt()
        with self.assertRaisesRegex(ValueError,'不能更改'):
            self.store.save_product(dict(sku='EX-01',name='示例产品',model='M-1',brand='示例',category='产品',unit='箱',minimum='2'),'测试人员',self.pid)

    def test_expired_and_unavailable_stock_cannot_be_sold(self):
        self.receipt('3','OLD','2001-01-01')
        old=self.store.positions()[0]
        with self.assertRaisesRegex(ValueError,'到期日期'):
            self.store.issue(old['id'],'1','销售发货','测试人员')
        self.store.receipt(self.pid,'主仓','L2','','待检','2','采购入库','测试人员')
        pending=next(p for p in self.store.positions() if p['status']=='待检')
        with self.assertRaisesRegex(ValueError,'合格'):
            self.store.issue(pending['id'],'1','样品赠送','测试人员')

    def test_backup_and_existing_file_protection(self):
        self.receipt()
        backup=Path(self.tmp.name)/'备份.sqlite'
        self.store.backup(backup)
        copy=Store(backup).open()
        self.assertEqual(copy.positions()[0]['amount'],10000)
        copy.close()
        with self.assertRaisesRegex(ValueError,'已存在'): self.store.backup(backup)
        with self.assertRaisesRegex(ValueError,'相同'): self.store.backup(self.path)
        with self.assertRaisesRegex(ValueError,'已存在'): Store.create(self.path)

    def test_concurrent_stock_deductions_are_serialized(self):
        self.receipt()
        posid=self.store.positions()[0]['id']
        barrier=threading.Barrier(2)
        results=[]
        def worker():
            s=Store(self.path).open()
            try:
                barrier.wait()
                try:
                    s.issue(posid,'8','销售发货','测试人员')
                    results.append('ok')
                except ValueError:
                    results.append('insufficient')
            finally: s.close()
        ts=[threading.Thread(target=worker) for _ in range(2)]
        for t in ts: t.start()
        for t in ts: t.join()
        self.assertCountEqual(results,['ok','insufficient'])
        self.assertEqual(self.store.position(posid)['amount'],2000)

    def test_reject_wrong_file_without_modifying_it(self):
        p=Path(self.tmp.name)/'其他文件.sqlite'
        conn=sqlite3.connect(p); conn.execute('CREATE TABLE unrelated(x)'); conn.close()
        before=p.read_bytes()
        with self.assertRaisesRegex(ValueError,'不是受支持'):
            Store(p).open()
        self.assertEqual(before,p.read_bytes())

    def test_offline_file_handoff_to_another_computer(self):
        self.receipt()
        self.store.close()
        usb=Path(self.tmp.name)/'usb.sqlite'
        shutil.copy2(self.path,usb)
        second=Store(usb).open()
        pos=second.positions()[0]
        second.issue(pos['id'],'3','销售发货','第二台电脑')
        second.close()
        # The same file is returned only after both instances are closed.
        shutil.copy2(usb,self.path)
        self.store=Store(self.path).open()
        self.assertEqual(self.store.positions()[0]['amount'],7000)
        self.assertEqual(self.store.movements()[0]['operator'],'第二台电脑')

    def test_quantity_extremes_never_round_or_overflow_silently(self):
        for value in ('NaN','Infinity','-1','1e1000000','1e-1000000',
                      '1.00000000000000000000000000001','0.0001','9'*129):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_qty(value)
        self.assertEqual(parse_qty('9000000000000'),MAX_MILLI)
        self.assertEqual(parse_qty('1.230000'),1230)
        self.assertEqual(parse_qty('0',allow_zero=True),0)

    def test_cumulative_limit_rolls_back_movement_and_metadata(self):
        self.receipt('9000000000000')
        before=self.store.info()
        with self.assertRaisesRegex(ValueError,'累计库存'):
            self.receipt('0.001')
        self.assertEqual(self.store.positions()[0]['amount'],MAX_MILLI)
        self.assertEqual(self.store.movement_count(),1)
        self.assertEqual(self.store.info(),before)

    def test_history_preserves_name_and_model_after_rename(self):
        self.receipt()
        values=dict(self.store.product(self.pid))
        values.update(name='新名称',model='新型号',minimum='2')
        self.store.save_product(values,'编辑人',self.pid)
        self.store.issue(self.store.positions()[0]['id'],'1','销售发货','用户')
        newest,oldest=self.store.movements()
        self.assertEqual((newest['name'],newest['model']),('新名称','新型号'))
        self.assertEqual((oldest['name'],oldest['model']),('示例产品','M-1'))
        self.assertEqual(oldest['snapshot_origin'],'captured')

    def test_stale_count_cannot_overwrite_a_new_receipt(self):
        self.receipt()
        posid=self.store.positions()[0]['id']
        second=Store(self.path).open()
        try:
            second.receipt(self.pid,'主仓 A01','L1','','可用','2','采购入库','其他人')
        finally:
            second.close()
        with self.assertRaisesRegex(ValueError,'库存已被其他操作修改'):
            self.store.count(posid,'9','盘点','测试人员',expected_amount=10000)
        self.assertEqual(self.store.position(posid)['amount'],12000)
        self.assertEqual(self.store.movement_count(),2)
        self.store.count(posid,'0','盘点','测试人员',expected_amount=12000)
        self.assertEqual(self.store.position(posid)['amount'],0)

    def test_paginated_and_literal_filtered_history(self):
        self.receipt('3',lot='L_100%')
        posid=self.store.positions()[0]['id']
        self.store.issue(posid,'1','销售发货','测试人员',note='客户核对')
        self.receipt('2',lot='OTHER')
        self.assertEqual([r['id'] for r in self.store.movements(limit=2,offset=1)],[2,1])
        self.assertEqual(self.store.movement_count(search='L_100%'),2)
        self.assertEqual(self.store.movement_count(search='客户',kind='出库'),1)
        self.assertEqual(self.store.movement_count(search="' OR 1=1 --"),0)
        self.assertEqual(self.store.movement_count(search='%'),2)

    def test_v1_upgrade_preserves_stock_and_creates_original_backup(self):
        target=Path(self.tmp.name)/'旧版.sqlite'
        shutil.copy2(LEGACY_FIXTURE,target)
        with closing(sqlite3.connect(target)) as con:
            original_count=con.execute('SELECT COUNT(*) FROM movements').fetchone()[0]
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0],1)
        migrated=Store(target).open()
        try:
            self.assertEqual(migrated.movement_count(),original_count)
            self.assertEqual(migrated.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertTrue(all(r['snapshot_origin']=='legacy' for r in migrated.movements()))
            with closing(sqlite3.connect(migrated.migration_backup)) as backup:
                self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0],1)
                self.assertEqual(backup.execute('SELECT COUNT(*) FROM movements').fetchone()[0],original_count)
                self.assertEqual(backup.execute('SELECT SUM(delta_milli) FROM movements').fetchone()[0],sum(p['amount'] for p in migrated.positions()))
                self.assertEqual(backup.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        finally:
            migrated.close()
        reopened=Store(target).open()
        self.assertIsNone(reopened.migration_backup)
        reopened.close()

    def test_failed_upgrade_backup_leaves_original_file_unchanged(self):
        target=Path(self.tmp.name)/'不能备份.sqlite'
        shutil.copy2(LEGACY_FIXTURE,target)
        original=target.read_bytes()
        candidate=Store(target)
        with patch.object(Store,'backup',side_effect=OSError('磁盘空间不足')):
            with self.assertRaises(OSError): candidate.open()
        self.assertIsNone(candidate.con)
        self.assertEqual(target.read_bytes(),original)

    def test_orphaned_file_is_rejected_without_modification(self):
        self.receipt()
        target=Path(self.tmp.name)/'无效关联.sqlite'
        self.store.backup(target)
        with closing(sqlite3.connect(target)) as con:
            con.execute('DELETE FROM products')
            con.commit()
        original=target.read_bytes()
        with self.assertRaisesRegex(ValueError,'无效关联'):
            Store(target).open()
        self.assertEqual(target.read_bytes(),original)

    def test_interrupted_schema_upgrade_rolls_back_all_columns(self):
        target=Path(self.tmp.name)/'中断升级.sqlite'
        shutil.copy2(LEGACY_FIXTURE,target)
        class InterruptedStore(Store):
            def _begin(self):
                super()._begin()
                self.alters=0
                def authorize(action,*_):
                    if action==sqlite3.SQLITE_ALTER_TABLE:
                        self.alters+=1
                        if self.alters==2: return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                self.con.set_authorizer(authorize)
        candidate=InterruptedStore(target)
        with self.assertRaises(sqlite3.DatabaseError): candidate.open()
        self.assertIsNone(candidate.con)
        self.assertTrue(Path(candidate.migration_backup).is_file())
        with closing(sqlite3.connect(target)) as con:
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0],1)
            columns={r[1] for r in con.execute('PRAGMA table_info(movements)')}
            self.assertNotIn('sku_snapshot',columns)


if __name__=='__main__': unittest.main(verbosity=2)
