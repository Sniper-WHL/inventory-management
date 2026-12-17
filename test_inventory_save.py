"""Save in place and independent Save As copies, using temporary inventory only."""
import hashlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from inventory_app import App
from inventory_db import Store
from test_helpers import close_app


class SaveDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'原库存.sqlite'
        self.store=Store.create(self.path)
        self.pid=self.store.save_product(dict(sku='SAVE-01',name='虚构保存测试商品',
                                             category='产品',unit='件'),'测试人员')
        self.store.receipt(self.pid,'测试位置','批次一','','可用','5','采购入库','测试人员')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_save_in_place_preserves_identity_history_and_filename(self):
        revision=self.store.revision()
        digest=hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertEqual(self.store.save(),str(self.path))
        self.assertEqual(self.store.revision(),revision)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),digest)
        self.assertEqual(list(self.path.parent.glob('*.sqlite')),[self.path])
        with closing(Store(self.path).open()) as reopened:
            self.assertEqual(reopened.positions()[0]['amount'],5000)
            self.assertEqual(reopened.movement_count(),1)

    def test_save_checkpoints_wal_into_current_file(self):
        self.store.con.execute('PRAGMA journal_mode=WAL')
        self.store.con.execute('PRAGMA wal_autocheckpoint=0')
        self.store.receipt(self.pid,'测试位置','批次一','','可用','2','采购入库','测试人员')
        self.store.save()
        # Immutable mode reads only the main database, so this proves the WAL was flushed.
        with closing(sqlite3.connect(self.path.as_uri()+'?immutable=1',uri=True)) as con:
            self.assertEqual(con.execute('SELECT SUM(delta_milli) FROM movements').fetchone()[0],7000)

    def test_busy_checkpoint_is_not_reported_as_saved(self):
        self.store.con.execute('PRAGMA journal_mode=WAL')
        self.store.con.execute('PRAGMA wal_autocheckpoint=0')
        self.store.con.execute('PRAGMA busy_timeout=20')
        with closing(sqlite3.connect(self.path)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM movements').fetchall()
            self.store.receipt(self.pid,'测试位置','批次一','','可用','1','采购入库','测试人员')
            with self.assertRaisesRegex(ValueError,'其他程序'):
                self.store.save()
        self.store.save()
        self.assertEqual(self.store.positions()[0]['amount'],6000)

    def test_save_and_save_as_never_commit_an_unfinished_operation(self):
        destination=self.path.with_name('未提交副本.sqlite')
        self.store.con.execute('BEGIN IMMEDIATE')
        try:
            self.store.con.execute("UPDATE products SET name='尚未确认的修改'")
            for action in (self.store.save,lambda:self.store.save_as(destination),
                           lambda:self.store.backup(destination)):
                with self.assertRaisesRegex(ValueError,'尚未提交'):
                    action()
                self.assertTrue(self.store.con.in_transaction)
            self.assertFalse(destination.exists())
        finally:
            self.store.con.execute('ROLLBACK')
        self.assertEqual(self.store.products()[0]['name'],'虚构保存测试商品')

    def test_save_as_copies_all_tables_and_later_changes_are_independent(self):
        target=self.path.with_name('独立副本.sqlite')
        digest=hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertEqual(self.store.save_as(target),str(target))
        with closing(Store(target).open()) as copy:
            tables=[row[0] for row in self.store.con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            for name in tables:
                self.assertEqual([tuple(row) for row in self.store.con.execute(f'SELECT * FROM "{name}"')],
                                 [tuple(row) for row in copy.con.execute(f'SELECT * FROM "{name}"')])
            copy.receipt(self.pid,'测试位置','批次一','','可用','2','采购入库','测试人员')
            copy.save()
            self.assertEqual(copy.positions()[0]['amount'],7000)
        self.assertEqual(self.store.positions()[0]['amount'],5000)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),digest)

    def test_save_as_same_file_or_hardlink_saves_current_file(self):
        self.assertEqual(self.store.save_as(self.path),str(self.path))
        alias=self.path.with_name('相同文件硬链接.sqlite')
        os.link(self.path,alias)
        self.assertEqual(self.store.save_as(alias),str(self.path))
        self.assertEqual(self.store.movement_count(),1)

    def test_save_as_preserves_existing_other_file(self):
        target=self.path.with_name('已有文件.sqlite')
        target.write_bytes(b'existing data must stay untouched')
        before=target.read_bytes()
        with self.assertRaisesRegex(ValueError,'已存在'):
            self.store.save_as(target)
        self.assertEqual(target.read_bytes(),before)
        self.assertEqual(self.store.positions()[0]['amount'],5000)


class SaveUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'界面原库存.sqlite'
        self.app=App()
        self.app.withdraw()
        self.app.auto_backup_enabled.set(False)
        self.store=Store.create(self.path)
        self.pid=self.store.save_product(dict(sku='UI-SAVE',name='虚构界面测试商品',
                                             category='产品',unit='件'),'测试人员')
        self.app.attach(self.store)

    def tearDown(self):
        close_app(self.app)
        self.tmp.cleanup()

    def test_save_uses_current_file_without_asking_for_another_filename(self):
        with patch('inventory_app.filedialog.asksaveasfilename') as chooser:
            self.app.save_file()
        chooser.assert_not_called()
        self.assertIs(self.app.store,self.store)
        self.assertIn(str(self.path),self.app.feedback.get())
        self.assertIn('手动保存',self.app.save_status.get())

    def test_save_as_switches_following_operations_and_display_to_new_file(self):
        target=self.path.with_name('界面新库存.sqlite')
        with patch('inventory_app.filedialog.asksaveasfilename',return_value=str(target)):
            self.app.save_as_file()
        self.assertEqual(self.app.store.path,str(target))
        self.assertIsNone(self.store.con)
        self.assertIn(str(target),self.app.current.get())
        self.assertIn('后续修改',self.app.feedback.get())
        self.app.store.receipt(self.pid,'测试仓库','','','可用','3','采购入库','测试人员')
        self.app.save_file()
        self.app.refresh()
        with closing(Store(self.path).open()) as original:
            self.assertEqual(original.movement_count(),0)
        with closing(Store(target).open()) as copy:
            self.assertEqual(copy.positions()[0]['amount'],3000)

    def test_cancel_save_as_preserves_current_connection_and_creates_nothing(self):
        before=set(Path(self.tmp.name).iterdir())
        with patch('inventory_app.filedialog.asksaveasfilename',return_value=''):
            self.app.save_as_file()
        self.assertIs(self.app.store,self.store)
        self.assertEqual(set(Path(self.tmp.name).iterdir()),before)

    def test_save_as_same_path_does_not_reopen_or_close_current_connection(self):
        with patch('inventory_app.filedialog.asksaveasfilename',return_value=str(self.path)):
            self.app.save_as_file()
        self.assertIs(self.app.store,self.store)
        self.assertIsNotNone(self.store.con)
        self.assertIn('已保存到当前文件',self.app.feedback.get())

    def test_failed_save_as_preserves_current_file_and_reports_failure(self):
        target=self.path.with_name('失败副本.sqlite')
        with patch('inventory_app.filedialog.asksaveasfilename',return_value=str(target)), \
             patch.object(self.store,'backup',side_effect=PermissionError('测试：目录不可写')), \
             patch('inventory_app.messagebox.showerror') as error:
            self.app.save_as_file()
        error.assert_called_once()
        self.assertIs(self.app.store,self.store)
        self.assertFalse(target.exists())

    def test_refresh_failure_after_copy_keeps_original_active_and_copy_readable(self):
        target=self.path.with_name('已完成副本.sqlite')
        with patch('inventory_app.filedialog.asksaveasfilename',return_value=str(target)), \
             patch.object(self.app,'refresh',side_effect=[RuntimeError('测试：刷新失败'),None]), \
             patch('inventory_app.messagebox.showwarning') as warning, \
             patch('inventory_app.messagebox.showerror') as error:
            self.app.save_as_file()
        error.assert_not_called()
        warning.assert_called_once()
        self.assertIn('副本已保存',warning.call_args.args[0])
        self.assertIs(self.app.store,self.store)
        self.assertIsNotNone(self.store.con)
        with closing(Store(target).open()) as copy:
            self.assertEqual(copy.products()[0]['sku'],'UI-SAVE')

    def test_save_failure_does_not_show_success_status(self):
        before=self.app.save_status.get()
        with patch.object(self.store,'save',side_effect=PermissionError('测试：文件只读')), \
             patch('inventory_app.messagebox.showerror') as error:
            self.app.save_file()
        error.assert_called_once()
        self.assertEqual(self.app.save_status.get(),before)

    def test_no_open_file_gives_clear_instruction_for_both_actions(self):
        self.store.close()
        self.app.store=None
        with patch('inventory_app.messagebox.showinfo') as info, \
             patch('inventory_app.filedialog.asksaveasfilename') as chooser:
            self.app.save_file()
            self.app.save_as_file()
        self.assertEqual(info.call_count,2)
        chooser.assert_not_called()


if __name__=='__main__':
    unittest.main(verbosity=2)
