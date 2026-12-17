"""Portable host folders; resolve saved paths relative to the selected data folder."""
import json
import os
import sys
from pathlib import Path


def application_folder():
    return Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent


def output_folders(program_folder):
    root=Path(program_folder).resolve()
    return {'data':root/'主机数据','backup':root/'备份文件','export':root/'导出文件'}


def ensure_output_folders(program_folder):
    folders=output_folders(program_folder)
    for folder in folders.values():
        try:folder.mkdir(parents=True,exist_ok=True)
        except OSError as exc:
            raise ValueError(f'无法创建“{folder.name}”文件夹：{folder}。请将程序放在可写入的本地文件夹。') from exc
    return folders


def deployment_folder(profile):
    profile=Path(profile).resolve()
    # The standard layout has a named child folder. Keep explicitly selected
    # legacy/custom profiles self-contained instead of sharing their parent.
    return profile.parent if profile.name=='主机数据' else profile


def resolve_directory(profile,value):
    folder=Path(value)
    return (folder if folder.is_absolute() else Path(profile)/folder).resolve()


def saved_directory(profile,directory):
    profile=Path(profile).resolve();folder=Path(directory).resolve()
    # Paths inside the deployment folder travel with it. Explicit external
    # backup destinations remain absolute for compatibility.
    if folder.is_relative_to(profile.parent):return Path(os.path.relpath(folder,profile)).as_posix()
    return str(folder)


def backup_settings(profile,settings,directory,program_folder):
    folder=Path(directory).resolve()
    return {**settings,'backup_mode':'default' if folder==output_folders(program_folder)['backup'] else 'custom',
            'backup_directory':saved_directory(profile,folder)}


def read_host_settings(profile,program_folder=None):
    profile=Path(profile).resolve()
    program_folder=Path(program_folder).resolve() if program_folder is not None else deployment_folder(profile)
    settings=json.loads((profile/'host.json').read_text(encoding='utf-8-sig'))
    value=settings.get('backup_directory')
    configured=resolve_directory(profile,value) if value else None
    mode=settings.get('backup_mode')
    if mode not in ('default','custom'):
        # Recognize old defaults without moving or renaming their snapshots.
        defaults={root/name for root in (deployment_folder(profile),program_folder) for name in ('自动备份','备份文件')}
        mode='default' if configured is None or configured in defaults else 'custom'
    if mode=='custom' and configured is None:raise ValueError('自选备份目录未填写，请重新选择。')
    settings['backup_mode']=mode
    settings['backup_directory']=str(output_folders(program_folder)['backup'] if mode=='default' else configured)
    return settings


def default_profile(program_folder,preferences=None):
    # Never silently reopen another installation's data. Existing users copy
    # their own host folder; neither old data nor launcher preferences migrate.
    return output_folders(program_folder)['data']
