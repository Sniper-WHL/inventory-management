"""Minute-based snapshot names; exclusive creation is owned by the backup writer."""
import datetime as dt
import re
from pathlib import Path


class BackupNameExists(ValueError):
    """Only a destination-name collision may be retried with a new number."""


def timestamped_backup(backup, directory, prefix='inventory', **options):
    folder=Path(directory)
    folder.mkdir(parents=True,exist_ok=True)
    minute=dt.datetime.now().strftime('%Y%m%d_%H%M')
    stem=f'{prefix}_{minute}_'
    pattern=re.compile(re.escape(stem)+r'([0-9]+)\.sqlite')
    sequence=1
    for path in folder.iterdir():
        match=pattern.fullmatch(path.name)
        if match:sequence=max(sequence,int(match[1])+1)
    while True:
        target=folder/f'{stem}{sequence}.sqlite'
        try:
            backup(target,**options)
        except BackupNameExists:
            # Another connection can reserve the same name after our scan.
            sequence+=1
        else:
            return target
