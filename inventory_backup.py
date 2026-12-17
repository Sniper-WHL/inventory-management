"""Automatic verified snapshots, separate from immediate transaction saving."""
import sqlite3
import threading
from pathlib import Path

from inventory_db import Store, BACKUP_TIMEOUT
from inventory_backup_names import timestamped_backup


class AutoBackup:
    def __init__(self,timeout=BACKUP_TIMEOUT,directory=None):
        self.saved={}
        self.paths={}
        self.saved_directories={}
        self.timeout=timeout
        self.directory=directory

    def directory_for(self,path):
        return Path(self.directory) if self.directory else Path(path).parent/'自动备份'

    def matches_revision(self,path,revision,directory=None):
        folder=Path(directory) if directory is not None else self.directory_for(path)
        return self.saved.get(path)==revision and self.saved_directories.get(path)==folder

    def needs_backup(self,store,directory=None):
        if not self.matches_revision(store.path,store.revision(),directory):return True
        last=self.paths.get(store.path)
        return not last or not Path(last).is_file()

    def run(self,store,*,timeout=None,cancel_event=None,directory=None):
        folder=Path(directory) if directory is not None else self.directory_for(store.path)
        if not self.needs_backup(store,folder):return None
        if store.con.in_transaction:
            raise ValueError('当前操作尚未提交，自动备份会稍后重试。')
        revision=store.revision()
        target=timestamped_backup(store.backup,folder,Path(store.path).stem,
                                  timeout=self.timeout if timeout is None else timeout,cancel_event=cancel_event)
        # Cache only the revision captured before copying. A concurrent change
        # will cause another backup, never a false claim that it was covered.
        self.saved[store.path]=revision
        self.paths[store.path]=str(target)
        self.saved_directories[store.path]=folder
        return str(target)

    def run_path(self,path,*,cancel_event=None,directory=None):
        """The worker owns its read-only connection; no Tk or UI connection is shared."""
        store=Store(path)
        store.con=sqlite3.connect(Path(store.path).as_uri()+'?mode=ro',uri=True,
                                  isolation_level=None,timeout=0.1)
        store.con.row_factory=sqlite3.Row
        try:
            return self.run(store,cancel_event=cancel_event,directory=directory)
        finally:
            store.close()


class BackupTask:
    def __init__(self,manager,path):
        self.path=path
        self.directory=manager.directory_for(path)
        self.result=None; self.error=None
        self.done=threading.Event(); self.cancel=threading.Event()
        self.thread=threading.Thread(target=self._run,args=(manager,),name='InventoryBackup',daemon=True)
        self.thread.start()

    def _run(self,manager):
        try:
            self.result=manager.run_path(self.path,cancel_event=self.cancel,directory=self.directory)
        except Exception as exc:
            self.error=exc
        finally:
            self.done.set()
