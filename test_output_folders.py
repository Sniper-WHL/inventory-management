"""Create EXE-adjacent data/output folders without migrating existing user data."""
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from inventory_lan_core import InventoryService,initialize_profile,atomic_json
from inventory_paths import ensure_output_folders,read_host_settings
from inventory_server import ServerWindow


class OutputFoldersTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'程序根目录';self.root.mkdir()
        self.profile=self.root/'主机数据';self.prefs=Path(self.tmp.name)/'isolated_preferences.json'

    def tearDown(self):self.tmp.cleanup()

    def window(self,profile=None):
        app=ServerWindow(profile,preferences=self.prefs,program_folder=self.root)
        def close():
            if app.destroyed:return
            for task in app.tk.call('after','info'):app.after_cancel(task)
            app.destroy()
        self.addCleanup(close)
        return app

    def initialize(self,profile=None):
        return initialize_profile(profile or self.profile,'admin','虚构管理员','123456',program_folder=self.root)

    def test_opening_without_setup_creates_three_folders_next_to_exe(self):
        with patch('inventory_paths.sys.frozen',True,create=True),patch('inventory_paths.sys.executable',str(self.root/'program.exe')):
            app=ServerWindow(preferences=self.prefs)
            try:
                self.assertTrue((self.root/'导出文件').is_dir());self.assertTrue((self.root/'备份文件').is_dir())
                self.assertTrue(self.profile.is_dir());self.assertEqual(Path(app.profile.get()),self.profile)
                self.assertEqual(Path(app.exports.get()),self.root/'导出文件')
                self.assertEqual(Path(app.backup.get()),self.root/'备份文件')
                self.assertFalse((self.profile/'inventory.sqlite').exists())
                self.assertFalse((self.profile/'host.json').exists());self.assertIsNone(app.runner)
            finally:
                for task in app.tk.call('after','info'):app.after_cancel(task)
                app.destroy()

    def test_reopening_keeps_all_existing_output_bytes(self):
        folders=ensure_output_folders(self.root)
        original={folders['backup']/'inventory_20261109_0900_1.sqlite':b'old backup',folders['export']/'old.csv':b'old export'}
        for path,content in original.items():path.write_bytes(content)
        before={path:path.stat().st_mtime_ns for path in original}
        self.window();ensure_output_folders(self.root)
        for path,content in original.items():
            self.assertEqual(path.read_bytes(),content);self.assertEqual(path.stat().st_mtime_ns,before[path])

    def test_old_profile_is_neither_opened_nor_copied_until_user_copies_it(self):
        old=Path(self.tmp.name)/'旧位置主机数据';self.initialize(old)
        with InventoryService(old,program_folder=self.root).store() as store:
            import inventory_lan_auth as auth
            auth.audit(store.con,'虚构旧账号','旧记录','原记录保留','本机')
        original={name:(old/name).read_bytes() for name in ('host.json','inventory.sqlite')}
        atomic_json(self.prefs,{'profile':str(old),'program_directory':str(self.root)})
        app=self.window()
        self.assertEqual(Path(app.profile.get()),self.profile)
        self.assertEqual(list(self.profile.iterdir()),[])
        self.assertFalse(app.controls.winfo_manager());app.destroy()
        # Simulate the user's manual copy, without initializing a new host.
        shutil.copytree(old,self.profile,dirs_exist_ok=True)
        copied=self.window();self.assertEqual(copied.controls.winfo_manager(),'pack')
        self.assertEqual(copied.data_entry.get(),str(self.profile))
        for name,content in original.items():
            self.assertEqual((old/name).read_bytes(),content)
            self.assertEqual((self.profile/name).read_bytes(),content)

    def test_existing_adjacent_database_is_not_changed_on_open(self):
        self.initialize();path=self.profile/'inventory.sqlite';before=hashlib.sha256(path.read_bytes()).digest()
        atomic_json(self.prefs,{'profile':str(Path(self.tmp.name)/'unrelated'),'program_directory':str(self.root)})
        self.window()
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(),before)

    def test_host_folder_file_collision_is_reported_without_overwrite(self):
        self.profile.write_bytes(b'keep existing file')
        with patch('inventory_server.messagebox.showerror') as error:self.window()
        self.assertEqual(error.call_count,1);self.assertIn('主机数据',error.call_args.args[1])
        self.assertEqual(self.profile.read_bytes(),b'keep existing file')

    def test_external_data_folder_does_not_redirect_default_outputs(self):
        external=Path(self.tmp.name)/'单独保存的主机数据'
        self.initialize(external)
        app=self.window(external)
        service=InventoryService(external,program_folder=self.root)
        self.assertEqual(Path(app.backup.get()),self.root/'备份文件')
        self.assertEqual(Path(app.exports.get()),self.root/'导出文件')
        self.assertEqual(Path(service.backup_now(True)).parent,self.root/'备份文件')
        self.assertEqual(service.save_export('库存.csv',b'export').parent,self.root/'导出文件')
        self.assertFalse((external/'备份文件').exists());self.assertFalse((external/'导出文件').exists())

    def test_old_default_backups_are_preserved_and_future_copies_use_new_folder(self):
        self.initialize()
        legacy=self.root/'自动备份';legacy.mkdir();original=legacy/'inventory_old.sqlite';original.write_bytes(b'old data')
        settings=json.loads((self.profile/'host.json').read_text(encoding='utf-8'))
        settings.pop('backup_mode');settings['backup_directory']='../自动备份';atomic_json(self.profile/'host.json',settings)
        before=(self.profile/'host.json').read_bytes()
        app=self.window(self.profile)
        self.assertEqual(Path(app.backup.get()),self.root/'备份文件')
        self.assertEqual((self.profile/'host.json').read_bytes(),before)
        service=InventoryService(self.profile,program_folder=self.root)
        self.assertEqual(Path(service.backup_now(True)).parent,self.root/'备份文件')
        self.assertEqual(original.read_bytes(),b'old data')

    def test_legacy_custom_backup_setting_is_preserved(self):
        self.initialize();custom=Path(self.tmp.name)/'自选备份盘';custom.mkdir()
        original=custom/'inventory_old.sqlite';original.write_bytes(b'old custom backup')
        settings=json.loads((self.profile/'host.json').read_text(encoding='utf-8'))
        settings.pop('backup_mode');settings['backup_directory']=str(custom);atomic_json(self.profile/'host.json',settings)
        app=self.window(self.profile)
        self.assertEqual(Path(app.backup.get()),custom)
        self.assertTrue((self.root/'备份文件').is_dir());self.assertTrue((self.root/'导出文件').is_dir())
        service=InventoryService(self.profile,program_folder=self.root)
        self.assertEqual(Path(service.backup_now(True)).parent,custom)
        self.assertEqual(original.read_bytes(),b'old custom backup')

    def test_custom_choice_and_return_to_default_are_saved(self):
        self.initialize();service=InventoryService(self.profile,program_folder=self.root)
        custom=self.root/'另选位置';custom.mkdir();service.set_backup_directory(str(custom))
        self.assertEqual(read_host_settings(self.profile,self.root)['backup_mode'],'custom')
        service.set_backup_directory(str(self.root/'备份文件'))
        saved=json.loads((self.profile/'host.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['backup_mode'],'default');self.assertEqual(saved['backup_directory'],'../备份文件')

    def test_default_follows_moved_program_even_when_saved_path_was_absolute(self):
        external=Path(self.tmp.name)/'别处主机数据';self.initialize(external)
        moved=Path(self.tmp.name)/'新的程序文件夹';moved.mkdir()
        service=InventoryService(external,program_folder=moved)
        self.assertEqual(Path(service.settings['backup_directory']),moved/'备份文件')
        self.assertEqual(service.export_directory,moved/'导出文件')
        self.assertTrue(service.export_directory.is_dir());self.assertTrue((moved/'备份文件').is_dir())

    def test_missing_empty_directories_are_recreated(self):
        self.initialize()
        (self.root/'备份文件').rmdir();(self.root/'导出文件').rmdir()
        self.window(self.profile)
        self.assertTrue((self.root/'备份文件').is_dir());self.assertTrue((self.root/'导出文件').is_dir())

    def test_name_collision_reports_error_without_overwriting_file(self):
        existing=self.root/'备份文件';existing.write_bytes(b'keep this file')
        with self.assertRaisesRegex(ValueError,'无法创建.*备份文件'):ensure_output_folders(self.root)
        self.assertEqual(existing.read_bytes(),b'keep this file')
        with patch('inventory_server.messagebox.showerror') as error:
            app=self.window()
            self.assertEqual(error.call_count,1)
            self.assertFalse(app.prepare_output_folders())
            self.assertEqual(error.call_count,2)
        self.assertEqual(existing.read_bytes(),b'keep this file')

    def test_open_buttons_use_the_displayed_paths(self):
        self.initialize();app=self.window(self.profile)
        with patch('inventory_server.os.startfile') as opened:
            app.open_exports();opened.assert_called_with(self.root/'导出文件')
            app.open_backups();opened.assert_called_with(self.root/'备份文件')
            app.open_host_data();opened.assert_called_with(self.profile)


if __name__=='__main__':unittest.main()
