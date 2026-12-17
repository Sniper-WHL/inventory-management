"""Authenticated signed-delivery files stored beside the host executable."""
import hashlib
import html
import io
import os
from pathlib import Path
import re
import uuid

from PIL import Image
from inventory_db import timestamp

MAX_ATTACHMENT_BYTES=10*1024*1024
ATTACHMENT_JSON_LIMIT=MAX_ATTACHMENT_BYTES*4//3+16384
MEDIA={'.pdf':'application/pdf','.jpg':'image/jpeg','.jpeg':'image/jpeg','.png':'image/png'}


def install_schema(con):
    con.execute('''CREATE TABLE shipment_attachments (
        id INTEGER PRIMARY KEY,shipment_id INTEGER NOT NULL REFERENCES shipments(id),
        stored_name TEXT NOT NULL UNIQUE,original_name TEXT NOT NULL,media_type TEXT NOT NULL,
        byte_size INTEGER NOT NULL,sha256 TEXT NOT NULL,operator TEXT NOT NULL,created_at TEXT NOT NULL)''')
    con.execute('CREATE INDEX idx_attachment_shipment ON shipment_attachments(shipment_id)')


def install_deletion(con):
    con.execute("ALTER TABLE shipment_attachments ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''")
    con.execute("ALTER TABLE shipment_attachments ADD COLUMN deleted_by TEXT NOT NULL DEFAULT ''")


def install_purge(con):
    con.execute("ALTER TABLE shipment_attachments ADD COLUMN purged_at TEXT NOT NULL DEFAULT ''")
    con.execute("ALTER TABLE shipment_attachments ADD COLUMN purged_by TEXT NOT NULL DEFAULT ''")


def render_image_preview(attachment_id,filename):
    name=html.escape(filename,quote=True)
    source='/api/shipment/attachment/file?id='+str(int(attachment_id))
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{name} · 签收单</title><link rel="stylesheet" href="/assets/attachment.css"></head>
<body class="attachment-view"><header class="attachment-toolbar"><span title="{name}">{name}</span>
<a href="{source}" download="{name}">下载图片</a></header>
<main class="attachment-preview"><img src="{source}" alt="{name}"></main></body></html>'''


def attachment_path(program_folder,stored_name,deleted=False):
    if not re.fullmatch(r'FH[0-9]{8}-[0-9]+-签收-[0-9]+\.(pdf|png|jpg)',stored_name):
        raise ValueError('签收单文件名无效。')
    root=Path(program_folder).resolve();folder=root/'上传合同'
    if deleted:folder=folder/'已删除'
    target=folder/stored_name
    if not folder.resolve().is_relative_to(root) or target.resolve().parent!=folder.resolve():
        raise ValueError('签收单保存位置无效。')
    return target


def active_attachment_path(program_folder,stored_name):
    target=attachment_path(program_folder,stored_name)
    # A restored database backup can refer to an original now in the recycle folder.
    archived=attachment_path(program_folder,stored_name,True)
    return archived if not target.is_file() and archived.is_file() else target


def change_attachment_state(store,program_folder,attachment_id,deleted,operator,moved):
    row=store.con.execute('''SELECT a.*,s.number FROM shipment_attachments a
        JOIN shipments s ON s.id=a.shipment_id WHERE a.id=?''',(attachment_id,)).fetchone()
    if row is None:raise ValueError('签收单不存在。')
    if row['purged_at']:raise ValueError('签收单已永久删除，无法恢复。')
    result={'ok':True,'id':attachment_id,'shipment_id':row['shipment_id'],'filename':row['original_name'],'number':row['number']}
    if bool(row['deleted_at'])==deleted:return result
    original=attachment_path(program_folder,row['stored_name'])
    archived=attachment_path(program_folder,row['stored_name'],True)
    source=active_attachment_path(program_folder,row['stored_name']) if deleted else archived
    target=archived if deleted else original
    if not deleted and not source.is_file() and not original.is_file():raise ValueError('签收文件未找到，无法恢复。')
    try:
        if source.is_file() and source!=target:
            if target.exists():
                if hashlib.sha256(target.read_bytes()).hexdigest()!=row['sha256']:raise ValueError('目标位置有不同的同名文件，请先核对“上传合同”文件夹。')
            else:
                target.parent.mkdir(parents=True,exist_ok=True)
                source.rename(target);moved.append((source,target))
        elif not deleted and original.is_file() and hashlib.sha256(original.read_bytes()).hexdigest()!=row['sha256']:
            raise ValueError('同名签收文件内容不一致，无法恢复。')
        store.con.execute('UPDATE shipment_attachments SET deleted_at=?,deleted_by=? WHERE id=?',
            (timestamp() if deleted else '',operator if deleted else '',attachment_id))
        store._changed();return result
    except OSError as exc:raise ValueError('签收文件暂时无法移动，请关闭正在使用该文件的软件后重试。') from exc


def rollback_moves(moved):
    for source,target in reversed(moved):
        if target.is_file() and not source.exists():target.rename(source)


def purge_attachment(store,program_folder,attachment_id,operator,removed):
    row=store.con.execute('''SELECT a.*,s.number FROM shipment_attachments a
        JOIN shipments s ON s.id=a.shipment_id WHERE a.id=?''',(attachment_id,)).fetchone()
    if row is None:raise ValueError('签收单不存在。')
    result={'ok':True,'id':attachment_id,'shipment_id':row['shipment_id'],'filename':row['original_name'],'number':row['number']}
    if row['purged_at']:return result
    if not row['deleted_at']:raise ValueError('请先将签收单移到“已删除”，再永久删除。')
    # Read both possible copies before removing either. The temporary in-memory
    # bytes are only used to undo a failed database transaction, never saved as a backup.
    copies=[]
    try:
        for deleted in (False,True):
            path=attachment_path(program_folder,row['stored_name'],deleted)
            if path.is_symlink():raise ValueError('签收文件位置异常，无法永久删除。')
            if path.exists():
                if not path.is_file() or path.stat().st_size>MAX_ATTACHMENT_BYTES:raise ValueError('签收文件内容已变化，请核对后重试。')
                data=path.read_bytes()
                if hashlib.sha256(data).hexdigest()!=row['sha256']:raise ValueError('签收文件内容已变化，请核对后重试。')
                copies.append((path,data))
        for path,data in copies:
            path.unlink();removed.append((path,data))
        # Retain a tombstone so IDs and stored filenames are never reused for a
        # different upload, and old restore requests cannot revive this file.
        store.con.execute('UPDATE shipment_attachments SET purged_at=?,purged_by=? WHERE id=?',
            (timestamp(),operator,attachment_id))
        store._changed();return result
    except OSError as exc:raise ValueError('签收文件暂时无法删除，请关闭正在使用该文件的软件后重试。') from exc


def rollback_removed_files(removed):
    for path,data in reversed(removed):
        with path.open('xb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())


def store_attachment(store,program_folder,shipment_id,filename,data,operator,written):
    row=store.con.execute('SELECT number FROM shipments WHERE id=?',(shipment_id,)).fetchone()
    if row is None:raise ValueError('发货单不存在。')
    if not isinstance(filename,str) or not filename or len(filename)>200 or Path(filename).name!=filename or re.search(r'[<>:"/\\|?*\x00-\x1f]',filename):
        raise ValueError('上传文件名无效。')
    suffix=Path(filename).suffix.lower()
    if suffix not in MEDIA:raise ValueError('仅支持 PDF、JPG、PNG 文件。')
    if not data or len(data)>MAX_ATTACHMENT_BYTES:raise ValueError('单个签收文件不能超过 10 MB，且不能为空。')
    if suffix=='.pdf':
        if not data.startswith(b'%PDF-'):raise ValueError('PDF 文件内容无效。')
    else:
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.format!=('PNG' if suffix=='.png' else 'JPEG'):raise ValueError('图片格式与扩展名不一致。')
                image.verify()
        except Exception as exc:raise ValueError('图片文件无法读取，请选择有效的 JPG 或 PNG。') from exc
    extension='jpg' if suffix=='.jpeg' else suffix[1:]
    sequence=1
    while True:
        name=f"{row['number']}-签收-{sequence}.{extension}"
        target=attachment_path(program_folder,name)
        archived=attachment_path(program_folder,name,True)
        if not target.exists() and not archived.exists() and not store.con.execute('SELECT 1 FROM shipment_attachments WHERE stored_name=?',(name,)).fetchone():break
        sequence+=1
    temporary=target.with_name('attachment_'+uuid.uuid4().hex+'.tmp')
    try:
        target.parent.mkdir(parents=True,exist_ok=True)
        with temporary.open('xb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.rename(temporary,target);written.append(target)
        created=timestamp()
        saved=store.con.execute('''INSERT INTO shipment_attachments
            (shipment_id,stored_name,original_name,media_type,byte_size,sha256,operator,created_at)
            VALUES(?,?,?,?,?,?,?,?)''',(shipment_id,name,filename,MEDIA[suffix],len(data),hashlib.sha256(data).hexdigest(),operator,created))
        store._changed()
        return {'ok':True,'id':saved.lastrowid,'filename':filename,'number':row['number']}
    except OSError as exc:raise ValueError('签收单保存失败，请检查“上传合同”文件夹的写入权限和磁盘空间。') from exc
    finally:temporary.unlink(missing_ok=True)
