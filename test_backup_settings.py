"""Backup destination persistence, routing, failure, and UI regression checks."""
import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from inventory_app import App
from inventory_backup import AutoBackup
from inventory_db import Store
from inventory_settings import BackupSettings
from test_helpers import close_app, pump_until, wait_for_backups


class BackupSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.folder=Path(self.tmp.name)
        self.path=self.folder/'个人设置'/'settings.json'

    def tearDown(self):self.tmp.cleanup()

    def test_choice_survives_reload_and_default_can_be_restored(self):
        settings=BackupSettings(self.path)
        selected=self.folder/'备份文件'
        settings.set_directory(selected)
        self.assertEqual(BackupSettings(self.path).directory,str(selected))
        settings.set_directory(None)
        self.assertIsNone(BackupSettings(self.path).directory)
        self.assertIsNone(settings.load_error)

    def test_failed_preference_write_keeps_previous_file_and_live_value(self):
        settings=BackupSettings(self.path)
        settings.set_directory(self.folder/'原目录')
        previous=self.path.read_bytes()
        with patch('inventory_settings.os.replace',side_effect=PermissionError('设置不可写')):
            with self.assertRaises(PermissionError):settings.set_directory(self.folder/'新目录')
        self.assertEqual(settings.directory,str(self.folder/'原目录'))
        self.assertEqual(self.path.read_bytes(),previous)
        self.assertEqual(list(self.path.parent.glob('*.tmp')),[])

    def test_invalid_settings_are_reported_without_overwriting_them(self):
        self.path.parent.mkdir()
        for data in ('{broken',json.dumps({'backup_directory':'relative/path'}),
                     json.dumps({'version':99,'backup_directory':None})):
            with self.subTest(data=data):
                self.path.write_text(data,encoding='utf-8')
                settings=BackupSettings(self.path)
                self.assertIsNotNone(settings.load_error)
                self.assertIsNone(settings.directory)
                self.assertEqual(self.path.read_text(encoding='utf-8'),data)


class BackupDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.folder=Path(self.tmp.name)
        self.store=Store.create(self.folder/'data.sqlite')
        self.store.save_product(dict(sku='A',name='虚构商品',category='产品',unit='件'),'测试')

    def tearDown(self):
        self.store.close();self.tmp.cleanup()

    def test_custom_folder_contains_verified_independent_copy_and_source_is_unchanged(self):
        before=hashlib.sha256(Path(self.store.path).read_bytes()).hexdigest()
        selected=self.folder/'另一个目录'/'备份'
        manager=AutoBackup(directory=selected)
        target=Path(manager.run(self.store))
        self.assertEqual(target.parent,selected)
        self.assertFalse((self.folder/'自动备份').exists())
        copy=Store(target).open()
        try:self.assertEqual(list(copy.con.iterdump()),list(self.store.con.iterdump()))
        finally:copy.close()
        self.assertEqual(hashlib.sha256(Path(self.store.path).read_bytes()).hexdigest(),before)

    def test_destination_change_creates_copy_even_without_a_data_change(self):
        manager=AutoBackup(directory=self.folder/'旧目录')
        first=Path(manager.run(self.store)); first_bytes=first.read_bytes()
        self.assertIsNone(manager.run(self.store))
        manager.directory=self.folder/'新目录'
        self.assertTrue(manager.needs_backup(self.store))
        second=Path(manager.run(self.store))
        self.assertEqual(second.parent,self.folder/'新目录')
        self.assertNotEqual(first,second)
        self.assertEqual(first.read_bytes(),first_bytes)
        self.assertIsNone(manager.run(self.store))

    def test_missing_snapshot_is_recreated_even_when_inventory_has_not_changed(self):
        manager=AutoBackup(directory=self.folder/'备份')
        first=Path(manager.run(self.store))
        first.rename(first.with_suffix('.moved'))
        self.assertTrue(manager.needs_backup(self.store))
        self.assertTrue(Path(manager.run(self.store)).is_file())

    def test_selected_folder_failure_never_falls_back_or_marks_backup_complete(self):
        selected=self.folder/'不是目录'
        selected.write_text('已有文件',encoding='utf-8')
        manager=AutoBackup(directory=selected)
        with self.assertRaises(FileExistsError):manager.run(self.store)
        self.assertTrue(manager.needs_backup(self.store))
        self.assertFalse((self.folder/'自动备份').exists())
        self.assertEqual(selected.read_text(encoding='utf-8'),'已有文件')

    def test_same_named_data_files_have_distinct_backups_in_shared_destination(self):
        other_folder=self.folder/'另一份数据';other_folder.mkdir()
        other=Store.create(other_folder/'data.sqlite')
        try:
            other.save_product(dict(sku='B',name='另一虚构商品',category='产品',unit='件'),'测试')
            manager=AutoBackup(directory=self.folder/'统一备份')
            first=manager.run(self.store);second=manager.run(other)
            self.assertNotEqual(first,second)
            for target,sku in ((first,'A'),(second,'B')):
                copy=Store(target).open()
                try:self.assertEqual(copy.products()[0]['sku'],sku)
                finally:copy.close()
        finally:other.close()


class BackupDirectoryUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.folder=Path(self.tmp.name)
        self.settings_path=self.folder/'设置.json'
        self.settings=BackupSettings(self.settings_path)
        self.store=Store.create(self.folder/'虚构数据.sqlite')
        self.store.save_product(dict(sku='UI',name='界面测试',category='产品',unit='件'),'测试')
        self.app=App(settings=self.settings);self.app.withdraw();self.app.attach(self.store)
        self.selected=self.folder/'自选备份';self.selected.mkdir()

    def tearDown(self):
        if not self.app._closed:
            self.app.auto_backup_enabled.set(False);self.app.toggle_auto_backup();close_app(self.app)
        self.store.close();self.tmp.cleanup()

    def test_choose_cancel_preserves_location_and_creates_no_setting(self):
        before=self.app.backup_location.get()
        with patch('inventory_app.filedialog.askdirectory',return_value=''):
            self.app.choose_backup_directory()
        self.assertEqual(self.app.backup_location.get(),before)
        self.assertFalse(self.settings_path.exists())
        self.assertIsNone(self.app._backup_task)

    def test_choice_is_visible_used_and_remembered_after_restart(self):
        connection=self.store.con;revision=self.store.revision()
        with patch('inventory_app.filedialog.askdirectory',return_value=str(self.selected)):
            self.app.choose_backup_directory()
        wait_for_backups(self.app)
        self.assertEqual(self.app.backup_location.get(),str(self.selected))
        self.assertEqual(Path(self.app.auto_backup.paths[self.store.path]).parent,self.selected)
        self.assertIs(self.store.con,connection)
        self.assertEqual(self.store.revision(),revision)
        source=self.store.path
        close_app(self.app)
        self.app=App(settings=BackupSettings(self.settings_path));self.app.withdraw()
        self.assertEqual(self.app.backup_location.get(),str(self.selected))
        self.app.attach(Store(source).open())
        self.app.flush_auto_backup();wait_for_backups(self.app)
        self.assertEqual(Path(self.app.auto_backup.paths[source]).parent,self.selected)

    def test_preference_write_failure_leaves_existing_backup_routing_active(self):
        before=self.app.backup_location.get()
        with patch.object(self.settings,'set_directory',side_effect=PermissionError('设置无法写入')), \
                patch('inventory_app.messagebox.showerror') as error:
            self.assertFalse(self.app.set_backup_directory(self.selected))
        error.assert_called_once()
        self.assertEqual(self.app.backup_location.get(),before)
        self.assertIsNone(self.app.auto_backup.directory)
        self.assertIsNone(self.app._backup_task)

    def test_choice_while_disabled_is_saved_without_starting_backup(self):
        self.app.auto_backup_enabled.set(False);self.app.toggle_auto_backup()
        self.assertTrue(self.app.set_backup_directory(self.selected))
        self.assertIsNone(self.app._backup_task)
        self.assertEqual(list(self.selected.iterdir()),[])
        self.assertEqual(BackupSettings(self.settings_path).directory,str(self.selected))
        self.app.auto_backup_enabled.set(True);self.app.toggle_auto_backup()
        self.app.flush_auto_backup();wait_for_backups(self.app)
        self.assertEqual(Path(self.app.auto_backup.paths[self.store.path]).parent,self.selected)

    def test_change_during_active_snapshot_finishes_at_new_destination(self):
        first=self.folder/'先前目录';first.mkdir()
        self.app.auto_backup.directory=str(first)
        started=threading.Event();release=threading.Event()
        actual=self.app.auto_backup.run_path
        calls=[]
        def paused(path,**kwargs):
            result=actual(path,**kwargs)
            calls.append(result)
            if len(calls)==1:
                started.set()
                if not release.wait(3):raise TimeoutError('test gate was not released')
            return result
        with patch.object(self.app.auto_backup,'run_path',side_effect=paused):
            try:
                self.app.flush_auto_backup();pump_until(self.app,started.is_set)
                self.app.set_backup_directory(self.selected)
                self.assertEqual(self.app.backup_location.get(),str(self.selected))
            finally:
                release.set();wait_for_backups(self.app)
        self.assertEqual(len(calls),2)
        self.assertEqual(Path(calls[0]).parent,first)
        self.assertEqual(Path(calls[1]).parent,self.selected)
        self.assertEqual(self.app.auto_backup.saved_directories[self.store.path],self.selected)
        self.assertEqual(self.app._backup_errors,{})

    def test_default_tracks_current_file_and_open_directory_uses_displayed_path(self):
        self.app.set_backup_directory(self.selected);wait_for_backups(self.app)
        with patch('inventory_app.os.startfile') as opened:
            self.app.open_backup_directory()
        opened.assert_called_once_with(str(self.selected))
        self.app.set_backup_directory(None);wait_for_backups(self.app)
        self.assertEqual(self.app.backup_location.get(),str(self.folder/'自动备份'))
        self.assertIsNone(BackupSettings(self.settings_path).directory)
        other_folder=self.folder/'另一数据目录';other_folder.mkdir()
        other=Store.create(other_folder/'data.sqlite')
        self.app.attach(other)
        wait_for_backups(self.app)
        self.assertEqual(self.app.backup_location.get(),str(other_folder/'自动备份'))

    def test_corrupt_settings_pause_backups_until_location_is_chosen(self):
        source=self.store.path
        close_app(self.app)
        self.settings_path.write_text('{broken',encoding='utf-8')
        self.app=App(settings=BackupSettings(self.settings_path));self.app.withdraw()
        self.app.attach(Store(source).open())
        self.assertFalse(self.app.auto_backup_enabled.get())
        self.assertIn('重新选择',self.app.backup_location.get())
        self.assertNotIn('auto_backup',self.app.jobs)
        self.assertTrue(self.app.set_backup_directory(self.selected))
        wait_for_backups(self.app)
        self.assertTrue(self.app.auto_backup_enabled.get())
        self.assertEqual(Path(self.app.auto_backup.paths[source]).parent,self.selected)

    def test_long_directory_and_controls_are_reachable_in_minimum_window(self):
        self.app.auto_backup_enabled.set(False);self.app.toggle_auto_backup()
        selected=self.selected/('较长的目录名称'*9)
        selected.mkdir()
        self.app.set_backup_directory(selected)
        self.app.deiconify();self.app.geometry('1000x640');self.app.update()
        self.assertEqual(self.app.backup_location.get(),str(selected))
        self.assertGreater(self.app.backup_location_entry.winfo_width(),200)
        for button in (self.app.backup_choose_button,self.app.backup_open_button,self.app.backup_default_button):
            self.assertTrue(button.winfo_ismapped())
            self.assertLessEqual(button.winfo_rootx()+button.winfo_width(),
                                 self.app.winfo_rootx()+self.app.winfo_width())


if __name__=='__main__':unittest.main(verbosity=2)
