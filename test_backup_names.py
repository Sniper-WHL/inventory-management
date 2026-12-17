"""Snapshot numbering, concurrency and old-file compatibility."""
import concurrent.futures
import datetime as dt
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from inventory_backup import AutoBackup
from inventory_backup_names import timestamped_backup
from inventory_db import Store,BackupCancelled
from inventory_lan_core import InventoryService,initialize_profile


class BackupNamesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.store=Store.create(self.root/'inventory.sqlite');self.folder=self.root/'自动备份'
        self.clock=patch('inventory_backup_names.dt');self.time=self.clock.start()
        self.time.datetime.now.return_value=dt.datetime(2026,11,9,13,14,27)

    def tearDown(self):
        self.clock.stop();self.store.close();self.tmp.cleanup()

    def test_minute_sequence_restart_and_legacy_files_are_unchanged(self):
        self.folder.mkdir()
        legacy=self.folder/'inventory_20261109_131359_635391_ab12cd.sqlite';legacy.write_bytes(b'old snapshot')
        first=Path(AutoBackup(directory=self.folder).run(self.store))
        self.assertEqual(first.name,'inventory_20261109_1314_1.sqlite')
        original=first.read_bytes()
        # A fresh manager represents a process restart in the same minute.
        second=Path(AutoBackup(directory=self.folder).run(self.store))
        self.assertEqual(second.name,'inventory_20261109_1314_2.sqlite')
        self.assertEqual(first.read_bytes(),original);self.assertEqual(legacy.read_bytes(),b'old snapshot')
        self.time.datetime.now.return_value=dt.datetime(2026,11,9,13,15)
        third=Path(AutoBackup(directory=self.folder).run(self.store))
        self.assertEqual(third.name,'inventory_20261109_1315_1.sqlite')
        with closing(sqlite3.connect(third)) as con:
            self.assertEqual(con.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_sequence_continues_after_maximum_even_with_gaps(self):
        self.folder.mkdir()
        for number in (1,3,12):(self.folder/f'inventory_20261109_1314_{number}.sqlite').write_bytes(b'keep')
        target=timestamped_backup(self.store.backup,self.folder)
        self.assertEqual(target.name,'inventory_20261109_1314_13.sqlite')

    def test_concurrent_backup_reservations_retry_without_overwriting(self):
        barrier=threading.Barrier(4)
        def snapshot(_):
            manager=AutoBackup(directory=self.folder)
            # Force all writers to attempt the same name before reserving it.
            original=Store.backup;first=True
            def coordinated(store,target,**options):
                nonlocal first
                if first:first=False;barrier.wait(timeout=10)
                return original(store,target,**options)
            local=Store(self.store.path)
            local.con=sqlite3.connect(Path(local.path).as_uri()+'?mode=ro',uri=True,isolation_level=None)
            local.con.row_factory=sqlite3.Row
            try:
                local.backup=lambda target,**options:coordinated(local,target,**options)
                return Path(manager.run(local))
            finally:local.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            paths=list(executor.map(snapshot,range(4)))
        self.assertEqual({p.name for p in paths},{f'inventory_20261109_1314_{n}.sqlite' for n in range(1,5)})
        for path in paths:
            with closing(sqlite3.connect(path)) as con:self.assertEqual(con.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_failure_is_not_retried_and_cancellation_removes_partial_copy(self):
        with patch.object(self.store,'backup',side_effect=PermissionError('虚构不可写')) as writer:
            with self.assertRaises(PermissionError):timestamped_backup(self.store.backup,self.folder)
            self.assertEqual(writer.call_count,1)
        event=threading.Event();event.set()
        with self.assertRaises(BackupCancelled):AutoBackup(directory=self.folder).run(self.store,cancel_event=event)
        self.assertEqual(list(self.folder.iterdir()),[])

    def test_listing_sorts_numeric_sequence_and_accepts_legacy_names(self):
        profile=initialize_profile(self.root/'主机数据','admin','虚构管理员','123456')
        service=InventoryService(profile)
        self.folder=Path(service.settings['backup_directory'])
        with service.store() as store:
            for _ in range(12):timestamped_backup(store.backup,self.folder)
            legacy=self.folder/'inventory_20261108_120000_000000_ab12cd.sqlite'
            store.backup(legacy)
        for path in self.folder.iterdir():os.utime(path,ns=(100000000000,100000000000))
        # The legacy file is explicitly older; equal-time new files use numbers.
        os.utime(legacy,ns=(90000000000,90000000000))
        names=[r['name'] for r in service.backups()]
        self.assertEqual(names[:3],[f'inventory_20261109_1314_{n}.sqlite' for n in (12,11,10)])
        self.assertEqual(service.backup_path(legacy.name),legacy)
        with service.store() as store:
            import inventory_lan_auth as auth
            user=auth.public_user(store.con.execute('SELECT * FROM lan_users').fetchone())
            self.assertTrue(service.restore_inventory(store,user,legacy.name)['ok'])
        self.assertTrue(legacy.exists())
        self.assertTrue((profile/'恢复前备份'/'inventory_20261109_1314_1.sqlite').is_file())


if __name__=='__main__':unittest.main()
