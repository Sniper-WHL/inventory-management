"""Tray lifecycle checks without creating icons or dialogs on the user's desktop."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

import httpx
from inventory_lan_core import initialize_profile
from inventory_server import ServerWindow,ServerRunner
from test_inventory_http import free_port,wait_ready


class FakeTray:
    def __init__(self,title,events):
        self.title=title;self.events=events;self.started=False;self.closed=False
    def start(self):self.started=True
    def set_title(self,title):self.title=title
    def close(self):self.closed=True
    def send(self,action,detail=''):self.events.put((action,self,detail))


class TrayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'虚构程序'
        self.profile=self.root/'主机数据'
        self.tray_patch=patch('inventory_server.SystemTray',FakeTray);self.tray_patch.start()
        self.app=ServerWindow(preferences=Path(self.tmp.name)/'prefs.json',program_folder=self.root)
        self.app.update_idletasks()

    def tearDown(self):
        runner=self.app.runner
        if runner and hasattr(runner,'thread'):
            runner.stop();runner.thread.join(timeout=12)
        self.app.destroy();self.tray_patch.stop();self.tmp.cleanup()

    def hide(self):
        self.app.minimize_to_tray();tray=self.app.tray;tray.send('ready');self.app.poll_tray()
        self.assertEqual(self.app.state(),'withdrawn');return tray

    def test_window_stays_accessible_until_icon_is_ready(self):
        self.app.minimize_to_tray();tray=self.app.tray
        self.assertTrue(tray.started);self.assertNotEqual(self.app.state(),'withdrawn')
        tray.send('ready');self.app.poll_tray();self.assertTrue(self.app.tray_hidden)
        self.assertEqual(self.app.state(),'withdrawn')

    def test_restore_and_repeat_minimizing_reuses_single_icon(self):
        tray=self.hide();tray.send('show');self.app.poll_tray()
        self.assertEqual(self.app.state(),'normal');self.assertFalse(self.app.tray_hidden)
        self.app.minimize_to_tray();self.assertIs(self.app.tray,tray)
        self.assertEqual(self.app.state(),'withdrawn');self.assertFalse(tray.closed)

    def test_native_minimize_uses_tray_and_child_unmap_is_ignored(self):
        with patch.object(self.app,'state',return_value='iconic'):
            self.app.on_minimize(SimpleNamespace(widget=object()));self.assertIsNone(self.app.tray)
            self.app.on_minimize(SimpleNamespace(widget=self.app));self.assertIsNotNone(self.app.tray)

    def test_tray_failure_restores_window_without_stopping_service(self):
        runner=SimpleNamespace(ready=True);self.app.runner=runner
        tray=self.hide();tray.send('error','虚构托盘错误')
        with patch('inventory_server.messagebox.showerror') as error:self.app.poll_tray()
        self.assertEqual(error.call_count,1);self.assertEqual(self.app.state(),'normal')
        self.assertTrue(tray.closed);self.assertIsNone(self.app.tray);self.assertIs(self.app.runner,runner)

    def test_cancel_exit_keeps_service_and_confirm_waits_for_graceful_stop(self):
        runner=SimpleNamespace(ready=True,finished=threading.Event(),stop=Mock())
        self.app.runner=runner;tray=self.hide();tray.send('exit')
        with patch('inventory_server.messagebox.askyesno',return_value=False) as confirm:self.app.poll_tray()
        confirm.assert_called_once();runner.stop.assert_not_called()
        self.assertFalse(self.app.destroyed);self.assertFalse(self.app.closing)
        tray.send('exit')
        with patch('inventory_server.messagebox.askyesno',return_value=True):self.app.poll_tray()
        runner.stop.assert_called_once();self.assertTrue(self.app.closing)
        self.assertFalse(self.app.destroyed);self.assertFalse(tray.closed)

    def test_exit_without_running_service_closes_icon_and_window(self):
        tray=self.hide();tray.send('exit');self.assertFalse(self.app.poll_tray())
        self.assertTrue(self.app.destroyed);self.assertTrue(tray.closed)

    def test_cancel_pending_hide_and_ignore_stale_icon_events(self):
        self.app.minimize_to_tray();tray=self.app.tray;self.app.restore_window()
        tray.send('ready');self.app.poll_tray();self.assertEqual(self.app.state(),'normal')
        FakeTray('stale',self.app.tray_events).send('exit');self.app.poll_tray()
        self.assertFalse(self.app.destroyed)

    def test_login_write_and_backup_work_while_hidden_and_exit_releases_host(self):
        initialize_profile(self.profile,'admin','虚构托盘管理员','123456',program_folder=self.root)
        self.app.load_profile();port=free_port()
        runner=ServerRunner(self.profile,port,local_http_test=True,program_folder=self.root)
        self.app.runner=runner;runner.start();wait_ready(runner)
        tray=self.hide();origin=f'http://127.0.0.1:{port}'
        with httpx.Client(base_url=origin,trust_env=False,timeout=8) as client:
            login=client.post('/api/auth/login',json={'username':'admin','password':'123456'},headers={'Origin':origin})
            self.assertEqual(login.status_code,200,login.text)
            result=client.post('/api/backup/run',json={},headers={'Origin':origin,'X-CSRF-Token':login.json()['csrf']})
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(client.get('/api/state').status_code,200)
        self.assertTrue(runner.ready);self.assertTrue(list((self.root/'备份文件').glob('inventory_*.sqlite')))
        tray.send('exit')
        with patch('inventory_server.messagebox.askyesno',return_value=True):self.app.poll_tray()
        runner.thread.join(timeout=12);self.assertTrue(runner.finished.is_set());self.assertFalse(runner.error)
        self.app.poll();self.assertTrue(self.app.destroyed);self.assertTrue(tray.closed)


if __name__=='__main__':unittest.main()
