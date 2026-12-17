"""Build a self-contained Windows LAN server into this project's dist folder."""
from pathlib import Path
import os
import shutil
import PyInstaller.__main__
from PyInstaller.utils.win32.versioninfo import VSVersionInfo, FixedFileInfo, StringFileInfo, StringTable, StringStruct, VarFileInfo, VarStruct
from inventory_version import APP_VERSION, WINDOWS_VERSION

if os.name != 'nt':
    raise SystemExit('请在 Windows 上构建 Windows EXE。')

root = Path(__file__).resolve().parent
name = '库存管理服务端_v' + APP_VERSION
dist = root / 'dist'
work = root / 'build' / ('server_v' + APP_VERSION)
work.mkdir(parents=True, exist_ok=True)
info = VSVersionInfo(ffi=FixedFileInfo(filevers=WINDOWS_VERSION, prodvers=WINDOWS_VERSION), kids=[
    StringFileInfo([StringTable('080404B0', [
        StringStruct('FileDescription', '库存管理服务端'), StringStruct('FileVersion', APP_VERSION),
        StringStruct('ProductName', '库存管理'), StringStruct('ProductVersion', APP_VERSION),
        StringStruct('OriginalFilename', name + '.exe'),
    ])]), VarFileInfo([VarStruct('Translation', [2052, 1200])]),
])
version_file = work / 'windows_version_info.txt'
version_file.write_text(str(info), encoding='utf-8')
PyInstaller.__main__.run([
    '--noconfirm', '--clean', '--onefile', '--windowed', '--name=' + name,
    '--distpath=' + str(dist), '--workpath=' + str(work), '--specpath=' + str(work),
    '--icon=' + str(root / 'assets/inventory_icon.ico'), '--version-file=' + str(version_file),
    '--add-data=' + str(root / 'assets') + ';assets', '--add-data=' + str(root / 'lan_web') + ';lan_web',
    '--hidden-import=uvicorn.logging', '--hidden-import=uvicorn.loops.asyncio',
    '--hidden-import=uvicorn.protocols.http.h11_impl', '--hidden-import=uvicorn.lifespan.on',
    '--hidden-import=pystray._win32', str(root / 'inventory_server.py'),
])
shutil.copy2(root / '使用说明.txt', dist / '使用说明.txt')
print('构建完成：', dist / (name + '.exe'))
