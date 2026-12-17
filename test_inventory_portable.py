"""Portable deployment and archived exports, using fictional temporary hosts."""
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote
from unittest.mock import patch

from fastapi.testclient import TestClient
from inventory_lan_core import InventoryService,initialize_profile,atomic_json
from inventory_lan_api import create_app
from inventory_paths import default_profile,read_host_settings,resolve_directory,saved_directory
from inventory_server import ServerWindow
import inventory_lan_auth as auth

PASSWORD='portable-fictional-2026'


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'旧电脑'/ '库存程序'
        self.profile=self.root/'主机数据';initialize_profile(self.profile,'fictional.admin','虚构管理员',PASSWORD)
        self.service=InventoryService(self.profile)

    def tearDown(self):self.tmp.cleanup()

    def test_defaults_and_changed_internal_backup_paths_are_relative_on_disk(self):
        settings=json.loads((self.profile/'host.json').read_text(encoding='utf-8'))
        self.assertEqual(settings['backup_directory'],'../备份文件')
        self.assertEqual(settings['backup_mode'],'default')
        self.assertEqual(Path(self.service.settings['backup_directory']),self.root/'备份文件')
        self.assertEqual(self.service.export_directory,self.root/'导出文件')
        alternate=self.root/'备用副本';alternate.mkdir()
        self.service.set_backup_directory(str(alternate))
        self.assertEqual(json.loads((self.profile/'host.json').read_text(encoding='utf-8'))['backup_directory'],'../备用副本')
        self.assertEqual(Path(read_host_settings(self.profile)['backup_directory']),alternate)
        external=Path(self.tmp.name)/'外部备份';external.mkdir()
        self.assertEqual(saved_directory(self.profile,external),str(external))

    def test_legacy_absolute_backup_configuration_remains_supported(self):
        settings=json.loads((self.profile/'host.json').read_text(encoding='utf-8'))
        settings.pop('backup_mode',None)
        legacy=Path(self.tmp.name)/'旧版单独备份';settings['backup_directory']=str(legacy)
        atomic_json(self.profile/'host.json',settings)
        self.assertEqual(Path(read_host_settings(self.profile)['backup_directory']),legacy)

    def test_copying_the_whole_folder_keeps_accounts_backups_and_exports_local(self):
        self.service.backup_now(force=True)
        exported=self.service.save_export('库存明细.csv','编码,名称\nTEST,虚构商品\n'.encode('utf-8-sig'))
        old_hash=hashlib.sha256((self.profile/'inventory.sqlite').read_bytes()).hexdigest()
        moved=Path(self.tmp.name)/'新电脑'/ '新的文件夹名';shutil.copytree(self.root,moved)
        other=InventoryService(moved/'主机数据')
        self.assertEqual(Path(other.settings['backup_directory']),moved/'备份文件')
        self.assertEqual(other.export_directory,moved/'导出文件')
        with other.store() as store:
            row=store.con.execute("SELECT * FROM lan_users WHERE username='fictional.admin'").fetchone()
            self.assertTrue(auth.verify_password(row,PASSWORD));self.assertEqual(row['role'],'admin')
        self.assertEqual((other.export_directory/exported.name).read_bytes(),exported.read_bytes())
        self.assertTrue(Path(other.backup_now(force=True)).is_relative_to(moved))
        self.assertTrue(other.save_export('库存明细.csv',b'new').is_relative_to(moved))
        self.assertEqual(hashlib.sha256((self.profile/'inventory.sqlite').read_bytes()).hexdigest(),old_hash)

    def test_moved_exe_prefers_adjacent_data_over_previous_computer_preference(self):
        prefs=Path(self.tmp.name)/'preferences.json'
        elsewhere=Path(self.tmp.name)/'其他主机';initialize_profile(elsewhere,'other.admin','虚构另一管理员',PASSWORD)
        atomic_json(prefs,{'profile':str(elsewhere)})
        self.assertEqual(default_profile(self.root,prefs),self.profile)
        atomic_json(prefs,{'profile':str(elsewhere),'program_directory':str(Path(self.tmp.name)/'旧程序位置')})
        self.assertEqual(default_profile(self.root,prefs),self.profile)
        # Old launcher preferences never redirect a newly opened program.
        atomic_json(prefs,{'profile':str(elsewhere),'program_directory':str(self.root)})
        self.assertEqual(default_profile(self.root,prefs),self.profile)
        moved=Path(self.tmp.name)/'新位置';shutil.copytree(self.root,moved)
        self.assertEqual(default_profile(moved,prefs),moved/'主机数据')

    def test_new_install_uses_adjacent_folder_when_preference_is_missing_or_stale(self):
        folder=Path(self.tmp.name)/'全新程序';prefs=Path(self.tmp.name)/'missing.json'
        self.assertEqual(default_profile(folder,prefs),folder/'主机数据')
        atomic_json(prefs,{'profile':str(Path(self.tmp.name)/'不存在')})
        self.assertEqual(default_profile(folder,prefs),folder/'主机数据')

    def test_packaged_launcher_displays_adjacent_data_and_resolved_folders(self):
        prefs=Path(self.tmp.name)/'preferences.json'
        atomic_json(prefs,{'profile':'C:/not-present/old-host'})
        with patch('inventory_server.sys.frozen',True,create=True),patch('inventory_server.sys.executable',str(self.root/'program.exe')):
            app=ServerWindow(preferences=prefs)
            try:
                self.assertEqual(Path(app.profile.get()),self.profile)
                self.assertEqual(Path(app.backup.get()),self.root/'备份文件')
                self.assertEqual(Path(app.exports.get()),self.root/'导出文件')
            finally:app.destroy()

    def test_all_reports_save_identical_bytes_with_unique_names(self):
        with TestClient(create_app(self.service,local_http_test=True)) as client:
            login=client.post('/api/auth/login',headers={'Origin':'http://testserver'},json=dict(username='fictional.admin',password=PASSWORD))
            self.assertEqual(login.status_code,200)
            for route in ('export/stock','export/movements','export/trend?days=30'):
                first=client.get('/api/'+route);self.assertEqual(first.status_code,200,first.text)
                name=unquote(first.headers['X-Export-Saved']);path=self.service.export_directory/name
                self.assertEqual(path.read_bytes(),first.content);self.assertTrue(first.content.startswith(b'\xef\xbb\xbf'))
                second=client.get('/api/'+route);self.assertEqual(second.status_code,200)
                self.assertNotEqual(first.headers['X-Export-Saved'],second.headers['X-Export-Saved'])
                self.assertEqual(path.read_bytes(),first.content)
            self.assertEqual(len(list(self.service.export_directory.glob('*.csv'))),6)

    def test_viewer_export_is_denied_without_creating_files(self):
        with self.service.store() as store:auth.create_user(store.con,'fictional.viewer','虚构查看员',PASSWORD,'viewer',False)
        with TestClient(create_app(self.service,local_http_test=True)) as client:
            client.post('/api/auth/login',headers={'Origin':'http://testserver'},json=dict(username='fictional.viewer',password=PASSWORD))
            for path in ('export/stock','export/movements','export/trend?days=30'):
                self.assertEqual(client.get('/api/'+path).status_code,403)
            self.assertTrue(self.service.export_directory.is_dir())
            self.assertEqual(list(self.service.export_directory.iterdir()),[])

    def test_failed_export_reports_failure_and_keeps_existing_files(self):
        previous=self.service.save_export('库存明细.csv',b'original')
        with patch('inventory_lan_core.os.replace',side_effect=PermissionError('fictional failure')):
            with self.assertRaisesRegex(ValueError,'未能保存导出文件'):self.service.save_export('库存明细.csv',b'next')
        self.assertEqual(previous.read_bytes(),b'original')
        self.assertEqual(list(self.service.export_directory.iterdir()),[previous])

    def test_unwritable_export_directory_does_not_report_success(self):
        self.service.export_directory.rmdir()
        self.service.export_directory.write_text('not a folder',encoding='utf-8')
        with TestClient(create_app(self.service,local_http_test=True)) as client:
            client.post('/api/auth/login',headers={'Origin':'http://testserver'},json=dict(username='fictional.admin',password=PASSWORD))
            result=client.get('/api/export/stock')
            self.assertEqual(result.status_code,400);self.assertIn('未能保存导出文件',result.json()['error'])
            with self.service.store() as store:
                self.assertEqual(store.con.execute("SELECT COUNT(*) FROM lan_audit WHERE action='导出库存'").fetchone()[0],0)


if __name__=='__main__':unittest.main()
