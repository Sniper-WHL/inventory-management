"""Small per-user preferences; inventory data is never stored here."""
import json
import os
import tempfile
from pathlib import Path


def default_settings_path():
    base=Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData'/'Local')
    return base/'InventoryManagement'/'settings.json'


class BackupSettings:
    def __init__(self,path=None):
        # No path gives isolated in-memory preferences for tests and embedding.
        self.path=Path(path).resolve() if path is not None else None
        self.directory=None
        self.load_error=None
        self._data={}
        if self.path is None:return
        try:
            data=json.loads(self.path.read_text(encoding='utf-8-sig'))
            if not isinstance(data,dict) or data.get('version',1)!=1:
                raise ValueError('位置设置格式无法识别')
            directory=data.get('backup_directory')
            if directory is not None and (not isinstance(directory,str) or not Path(directory).is_absolute()):
                raise ValueError('备份目录不是完整路径')
            self._data=data
            self.directory=str(Path(directory).resolve()) if directory else None
        except FileNotFoundError:
            pass
        except (OSError,ValueError) as exc:
            self.load_error='无法读取备份位置设置，请重新选择位置。'+str(exc)

    def set_directory(self,directory):
        value=str(Path(directory).resolve()) if directory is not None else None
        data={**self._data,'version':1,'backup_directory':value}
        temporary=None
        try:
            if self.path is not None:
                self.path.parent.mkdir(parents=True,exist_ok=True)
                with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=self.path.parent,
                                                 prefix='settings_',suffix='.tmp',delete=False) as stream:
                    temporary=Path(stream.name)
                    json.dump(data,stream,ensure_ascii=False,indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary,self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        # A failed atomic write leaves the old live preference in effect.
        self._data=data
        self.directory=value
        self.load_error=None
