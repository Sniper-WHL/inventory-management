import json
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from inventory_app import App
from inventory_backup import AutoBackup
from test_helpers import close_app, wait_for_backups
from inventory_db import Store,SCHEMA_VERSION
from inventory_import import read_import_file,preview_import,PRODUCTS,OPENING


class ProductActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'data.sqlite'
        self.store=Store.create(self.path)
        self.pid=self.store.save_product(dict(sku='P-001',name='测试商品',category='产品',unit='件',minimum='2'),'用户')

    def tearDown(self):
        self.store.close(); self.tmp.cleanup()

    def empty_history(self):
        self.store.receipt(self.pid,'A','LOT','','可用','1','采购入库','用户')
        pos=self.store.positions()[0]['id']
        self.store.issue(pos,'1','销售发货','用户')
        return pos

    def test_unused_product_is_deleted_with_backup_and_audit(self):
        result=self.store.remove_product(self.pid,'小王','录入错误')
        self.assertEqual(result['action'],'delete')
        self.assertIsNone(self.store.product(self.pid))
        self.assertEqual(self.store.con.execute('SELECT COUNT(*) FROM master_history').fetchone()[0],0)
        self.assertEqual(self.store.con.execute('PRAGMA foreign_key_check').fetchall(),[])
        audit=json.loads(next(v for k,v in self.store.info().items() if k.startswith('product_deleted_')))
        self.assertEqual(audit['product']['sku'],'P-001'); self.assertEqual(audit['operator'],'小王')
        backup=Store(result['backup']).open()
        try:self.assertIsNotNone(backup.product(self.pid))
        finally:backup.close()
        new_id=self.store.save_product(dict(sku='P-001',name='重建商品',category='产品',unit='件'),'用户')
        self.assertFalse(self.store.product(new_id)['archived'])

    def test_zero_stock_with_history_is_archived_and_history_is_unchanged(self):
        self.empty_history()
        before=[dict(row) for row in self.store.movements()]
        result=self.store.remove_product(self.pid,'用户','不再销售')
        self.assertEqual(result['action'],'archive')
        self.assertTrue(self.store.product(self.pid)['archived'])
        self.assertEqual(self.store.products(include_archived=False),[])
        self.assertEqual([dict(row) for row in self.store.movements()],before)
        self.assertEqual(self.store.con.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_any_remaining_stock_blocks_removal_including_unavailable_stock(self):
        for index,status in enumerate(('可用','待检','损坏')):
            self.store.receipt(self.pid,'A',str(index),'2000-01-01',status,'1','采购入库','用户')
        before=self.store.info()
        with self.assertRaisesRegex(ValueError,'仍有库存'):self.store.remove_product(self.pid,'用户','删除')
        self.assertEqual(self.store.info(),before)
        self.assertFalse(self.store.product(self.pid)['archived'])

    def test_archived_product_blocks_stock_count_and_edits_until_restored(self):
        pos=self.empty_history(); self.store.remove_product(self.pid,'用户','停用')
        with self.assertRaisesRegex(ValueError,'已停用'):
            self.store.receipt(self.pid,'A','NEW','','可用','1','采购入库','用户')
        with self.assertRaisesRegex(ValueError,'已停用'):self.store.count(pos,'1','盘点','用户')
        with self.assertRaisesRegex(ValueError,'已停用'):self.store.issue(pos,'1','销售发货','用户')
        values=dict(self.store.product(self.pid)); values['minimum']='2'
        with self.assertRaisesRegex(ValueError,'已停用'):self.store.save_product(values,'用户',self.pid)
        self.store.restore_product(self.pid,'用户','重新使用')
        self.store.receipt(self.pid,'A','NEW','','可用','1','采购入库','用户')
        self.assertFalse(self.store.product(self.pid)['archived'])
        self.assertEqual(sum(row['amount'] for row in self.store.positions()),1000)

    def test_backup_failure_never_deletes_or_archives(self):
        before=self.store.info()
        with patch.object(self.store,'backup',side_effect=OSError('空间不足')):
            with self.assertRaises(OSError):self.store.remove_product(self.pid,'用户','删除')
        self.assertIsNotNone(self.store.product(self.pid)); self.assertEqual(self.store.info(),before)

    def test_delete_failure_rolls_back_history_product_and_audit(self):
        before=self.store.info()
        history=[tuple(row) for row in self.store.con.execute('SELECT * FROM master_history')]
        def authorizer(action,arg1,*_):
            return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_DELETE and arg1=='products' else sqlite3.SQLITE_OK
        self.store.con.set_authorizer(authorizer)
        try:
            with self.assertRaises(sqlite3.DatabaseError):self.store.remove_product(self.pid,'用户','删除')
        finally:self.store.con.set_authorizer(None)
        self.assertIsNotNone(self.store.product(self.pid))
        self.assertEqual([tuple(row) for row in self.store.con.execute('SELECT * FROM master_history')],history)
        self.assertEqual(self.store.info(),before)
        self.assertFalse(self.store.con.in_transaction)

    def test_new_stock_during_backup_cannot_be_deleted(self):
        original=self.store.backup
        def backup_and_receive(destination):
            original(destination)
            self.store.receipt(self.pid,'A','','','可用','1','采购入库','其他操作人')
        with patch.object(self.store,'backup',side_effect=backup_and_receive):
            with self.assertRaisesRegex(ValueError,'数据已变化'):self.store.remove_product(self.pid,'用户','删除')
        self.assertIsNotNone(self.store.product(self.pid))
        self.assertEqual(self.store.positions()[0]['amount'],1000)

    def test_stale_confirmation_missing_actor_and_reason_do_not_write(self):
        revision=self.store.revision()
        self.store.save_product(dict(sku='B',name='其他商品',category='产品',unit='件'),'用户')
        with self.assertRaisesRegex(ValueError,'数据已变化'):
            self.store.remove_product(self.pid,'用户','删除',expected_revision=revision)
        for operator,reason in (('','原因'),('用户','')):
            with self.assertRaises(ValueError):self.store.remove_product(self.pid,operator,reason)
        self.assertIsNotNone(self.store.product(self.pid))

    def test_archived_status_is_restorable_after_reopening(self):
        self.empty_history(); self.store.remove_product(self.pid,'用户','停用')
        self.store.close(); self.store=Store(self.path).open()
        self.assertEqual(self.store.archived_product_ids(),{self.pid})
        self.store.restore_product(self.pid,'用户','恢复')
        self.assertEqual(self.store.archived_product_ids(),set())
        self.assertEqual(self.store.movement_count(),2)

    def test_import_does_not_reactivate_archived_product(self):
        self.empty_history(); self.store.remove_product(self.pid,'用户','停用')
        path=Path(self.tmp.name)/'product.csv'
        path.write_text('商品编码,商品名称,基础单位\nP-001,新名字,件\n',encoding='utf-8-sig')
        source=read_import_file(path)
        self.assertEqual(preview_import(self.store,source,PRODUCTS).rows[0].action,'跳过已停用商品')
        self.assertEqual(preview_import(self.store,source,PRODUCTS,True).error_count,1)
        path.write_text('商品编码,仓库位置,数量\nP-001,B,1\n',encoding='utf-8-sig')
        self.assertEqual(preview_import(self.store,read_import_file(path),OPENING).error_count,1)

    def make_v2(self):
        target=Path(self.tmp.name)/'version2.sqlite'
        self.store.backup(target)
        with closing(sqlite3.connect(target)) as connection:
            from test_helpers import legacy_fixture_schema
            legacy_fixture_schema(connection,2)
        return target

    def test_v2_upgrade_keeps_captured_snapshots_and_has_verified_v2_backup(self):
        self.empty_history()
        target=self.make_v2()
        upgraded=Store(target).open()
        try:
            self.assertEqual(upgraded.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertFalse(upgraded.product(self.pid)['archived'])
            self.assertTrue(all(row['snapshot_origin']=='captured' for row in upgraded.movements()))
            self.assertEqual(upgraded.movement_count(),2)
            with closing(sqlite3.connect(upgraded.migration_backup)) as backup:
                self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0],2)
                self.assertEqual(backup.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        finally:upgraded.close()

    def test_v2_backup_failure_preserves_original(self):
        target=self.make_v2(); before=target.read_bytes()
        with patch.object(Store,'backup',side_effect=OSError('备份失败')):
            with self.assertRaises(OSError):Store(target).open()
        self.assertEqual(target.read_bytes(),before)


class AutoBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store.create(Path(self.tmp.name)/'data.sqlite')
        self.backup=AutoBackup()

    def tearDown(self):
        self.store.close(); self.tmp.cleanup()

    def test_verified_snapshot_only_when_revision_changes(self):
        first=self.backup.run(self.store)
        self.assertTrue(Path(first).is_file())
        self.assertIsNone(self.backup.run(self.store))
        self.store.save_product(dict(sku='A',name='商品',category='产品',unit='件'),'用户')
        second=self.backup.run(self.store)
        self.assertNotEqual(first,second)
        copy=Store(second).open()
        try:self.assertEqual(len(copy.products()),1)
        finally:copy.close()

    def test_failed_backup_keeps_pending_revision_and_retries(self):
        with patch.object(self.store,'backup',side_effect=OSError('空间不足')):
            with self.assertRaises(OSError):self.backup.run(self.store)
        self.assertTrue(self.backup.needs_backup(self.store))
        self.assertTrue(Path(self.backup.run(self.store)).is_file())
        self.assertFalse(self.backup.needs_backup(self.store))

    def test_backup_never_runs_inside_uncommitted_transaction(self):
        with self.store.transaction():
            with self.assertRaisesRegex(ValueError,'尚未提交'):self.backup.run(self.store)
        self.assertTrue(self.backup.needs_backup(self.store))


class ProductActionUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.app=App(); self.app.withdraw()
        self.path=Path(self.tmp.name)/'data.sqlite'
        self.store=Store.create(self.path)
        self.app.attach(self.store)
        self.pid=self.store.save_product(dict(sku='P-001',name='测试商品',category='产品',unit='件',minimum='2'),'用户')
        self.app.refresh()

    def tearDown(self):
        close_app(self.app); self.tmp.cleanup()

    def select(self):
        self.app.product_tree.selection_set(str(self.pid))

    def empty_history(self):
        self.store.receipt(self.pid,'A','','','可用','1','采购入库','用户')
        self.store.issue(self.store.positions()[0]['id'],'1','销售发货','用户')
        self.app.refresh()

    def submit(self,dialog):
        dialog.variables['operator'].set('操作人')
        with patch('inventory_app.messagebox.showinfo'):dialog.on_submit()

    def test_unused_product_deleted_through_confirmation_dialog(self):
        self.select(); dialog=self.app.delete_product()
        self.assertEqual(dialog.title(),'删除商品')
        self.submit(dialog)
        self.assertIsNone(self.store.product(self.pid))
        self.assertEqual(self.app.product_tree.get_children(),())
        self.assertEqual(self.app.metrics['products'].get(),'0')

    def test_cancel_does_not_change_product_or_data(self):
        before=self.store.info(); self.select()
        dialog=self.app.delete_product(); dialog.destroy()
        self.assertIsNotNone(self.store.product(self.pid))
        self.assertEqual(self.store.info(),before)

    def test_archive_is_hidden_excluded_from_alerts_and_can_be_restored(self):
        self.empty_history(); self.select()
        dialog=self.app.delete_product()
        self.assertEqual(dialog.title(),'停用商品')
        self.submit(dialog)
        self.assertEqual(self.app.product_tree.get_children(),())
        self.assertEqual(self.app.metrics['products'].get(),'0')
        self.assertEqual(self.app.metrics['low'].get(),'0')
        self.assertEqual(self.app.dashboard.summary['shortages'],[])
        self.app.show_archived.set(True); self.app.refresh_products()
        self.assertEqual(self.app.product_tree.item(str(self.pid),'values')[8],'已停用')
        self.select(); self.submit(self.app.restore_product())
        self.assertFalse(self.store.product(self.pid)['archived'])
        self.assertEqual(self.app.metrics['products'].get(),'1')
        self.assertEqual(self.app.metrics['low'].get(),'1')

    def test_remaining_stock_blocks_removal_before_dialog(self):
        self.store.receipt(self.pid,'A','','','可用','1','采购入库','用户')
        self.app.refresh(); self.select()
        with patch('inventory_app.messagebox.showinfo') as info:
            self.assertIsNone(self.app.delete_product())
        info.assert_called_once()
        self.assertEqual(self.store.positions()[0]['amount'],1000)

    def test_auto_backup_can_be_off_while_confirmed_data_remains_saved(self):
        self.app.auto_backup_enabled.set(False); self.app.toggle_auto_backup()
        self.assertNotIn('auto_backup',self.app.jobs)
        second=Store(self.path).open()
        try:self.assertIsNotNone(second.product(self.pid))
        finally:second.close()
        self.app.auto_backup_enabled.set(True); self.app.toggle_auto_backup()
        self.app.flush_auto_backup()
        wait_for_backups(self.app)
        snapshot=self.app.auto_backup.paths[self.app.store.path]
        self.assertTrue(Path(snapshot).is_file())
        self.assertIn('自动备份成功',self.app.backup_status.get())
        self.assertIn('最近保存',self.app.save_status.get())

    def test_switching_files_backs_up_previous_file_without_blocking_new_file(self):
        next_store=Store.create(Path(self.tmp.name)/'next.sqlite')
        self.app.attach(next_store)
        wait_for_backups(self.app)
        self.assertIs(self.app.store,next_store)
        self.assertIsNone(self.store.con)
        snapshot=self.app.auto_backup.paths[str(self.path.resolve())]
        copy=Store(snapshot).open()
        try:self.assertIsNotNone(copy.product(self.pid))
        finally:copy.close()


if __name__=='__main__':unittest.main(verbosity=2)
