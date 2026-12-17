"""Single-host inventory service. All database access stays on this machine."""
import contextlib
import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import threading
import time
import tempfile
import uuid
from pathlib import Path


from inventory_db import Store,fmt_qty,effective_status
from inventory_audit import describe_success
from inventory_backup import AutoBackup
from inventory_backup_names import BackupNameExists,timestamped_backup
from inventory_reports import stock_summary,activity_report
from inventory_dates import expiry_state,format_shelf_life
from inventory_delivery_names import delivery_filename
from inventory_paths import read_host_settings,saved_directory,deployment_folder,ensure_output_folders,backup_settings
import inventory_lan_auth as auth


def atomic_json(path,value):
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temporary.open('x',encoding='utf-8') as stream:
            json.dump(value,stream,ensure_ascii=False,indent=2);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def local_addresses():
    addresses={'127.0.0.1'}
    try:
        for entry in socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET):
            address=entry[4][0]
            if ipaddress.ip_address(address).is_private and not address.startswith('169.254.'):
                addresses.add(address)
    except OSError:pass
    return sorted(addresses,key=lambda a:(a=='127.0.0.1',a))


class ProfileLock:
    def __init__(self,profile):self.path=profile/'server.lock';self.stream=None
    def acquire(self):
        if self.stream is not None:return
        try:
            self.stream=self.path.open('a+b');self.stream.seek(0)
            if self.path.stat().st_size==0:self.stream.write(b'0');self.stream.flush()
            self.stream.seek(0)
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            if self.stream is not None:self.stream.close();self.stream=None
            raise ValueError('此主机数据已由另一个服务端使用，请勿重复启动。')
    def release(self):
        if self.stream is not None:self.stream.close();self.stream=None


def initialize_profile(profile,username,display_name,password,source=None,*,program_folder=None):
    profile=Path(profile).resolve();profile.mkdir(parents=True,exist_ok=True)
    if (profile/'host.json').exists() or (profile/'inventory.sqlite').exists():
        raise ValueError('该目录已有主机数据，请使用现有配置或选择空目录。')
    auth.password_valid(password);auth.username_valid(username)
    outputs=ensure_output_folders(program_folder if program_folder is not None else deployment_folder(profile))
    temporary=profile/('initial_'+uuid.uuid4().hex+'.sqlite')
    store=None
    try:
        if source:
            source=Path(source).resolve()
            if not source.is_file():raise ValueError('原库存文件不存在。')
            deadline=time.monotonic()+10
            def progress(status,remaining,total):
                if time.monotonic()>deadline:raise ValueError('复制原库存超时，请停止原程序的写入操作后重试。')
            with contextlib.closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=2)) as incoming:
                with contextlib.closing(sqlite3.connect(temporary)) as outgoing:incoming.backup(outgoing,pages=256,progress=progress,sleep=.1)
            store=Store(temporary).open()
        else:store=Store.create(temporary)
        # An imported host backup must never bring active accounts into a new host.
        for table in ('lan_sessions','lan_requests','lan_attempts','lan_audit','lan_users','lan_account_ids'):
            store.con.execute('DROP TABLE IF EXISTS '+table)
        auth.install_tables(store.con)
        with store.transaction():
            auth.create_user(store.con,username,display_name,password,'admin',must_change=False)
            store.con.execute("INSERT OR REPLACE INTO meta VALUES('lan_generation',?)",(str(uuid.uuid4()),))
            auth.audit(store.con,username,'初始化主机','导入库存副本' if source else '新建库存')
            store._changed()
        store.close();store=None
        os.replace(temporary,profile/'inventory.sqlite')
        atomic_json(profile/'host.json',{'version':1,'backup_mode':'default','backup_directory':saved_directory(profile,outputs['backup']),'port':8443,'transport':'http'})
    finally:
        if store:store.close()
        temporary.unlink(missing_ok=True)
    return profile


class PreparedStore(Store):
    """Use an already verified pre-operation copy inside an atomic request."""
    prepared_backup=None
    def _product_action_backup(self):
        if self.con.in_transaction and self.prepared_backup:return self.prepared_backup
        return super()._product_action_backup()
    def backup(self,destination,**kwargs):
        if self.con.in_transaction and self.prepared_backup:
            # apply_import creates its own filename; copy the immutable, verified
            # preflight file, never the live database while a transaction is open.
            with open(self.prepared_backup,'rb') as source:
                try:target=open(destination,'xb')
                except FileExistsError as exc:raise BackupNameExists('备份文件已存在，请换一个文件名。') from exc
                try:
                    with target:
                        shutil.copyfileobj(source,target);target.flush();os.fsync(target.fileno())
                except Exception:
                    Path(destination).unlink(missing_ok=True)
                    raise
            return str(destination)
        return super().backup(destination,**kwargs)


class InventoryService:
    def __init__(self,profile,instance=None,*,program_folder=None):
        self.profile=Path(profile).resolve()
        self.program_folder=Path(program_folder).resolve() if program_folder is not None else deployment_folder(self.profile)
        self.settings_path=self.profile/'host.json'
        self.settings=read_host_settings(self.profile,self.program_folder)
        if self.settings.get('version')!=1:raise ValueError('主机设置格式无法识别。')
        outputs=ensure_output_folders(self.program_folder)
        self.path=self.profile/'inventory.sqlite'
        self.lock=threading.RLock();self.stop_event=threading.Event();self.thread=None
        self.instance=instance or ProfileLock(self.profile)
        self.backup_manager=AutoBackup(directory=self.settings['backup_directory'])
        self.backup_status={'message':'等待首次备份','last_success':None,'error':None}
        self.uploads={}
        self.export_directory=outputs['export']
        store=Store(self.path).open()
        try:
            for table in ('lan_users','lan_sessions','lan_requests','lan_audit'):
                store.con.execute('SELECT * FROM '+table+' LIMIT 0')
        finally:store.close()

    @contextlib.contextmanager
    def store(self):
        store=PreparedStore(self.path)
        store.con=sqlite3.connect(self.path.as_uri()+'?mode=rw',uri=True,timeout=2,isolation_level=None)
        store.con.row_factory=sqlite3.Row
        store.con.execute('PRAGMA foreign_keys=ON');store.con.execute('PRAGMA synchronous=FULL')
        try:yield store
        finally:store.close()

    def start(self):
        self.instance.acquire()
        self.thread=threading.Thread(target=self._backup_loop,name='InventoryServerBackup',daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()
        if self.thread:self.thread.join(timeout=8)
        try:
            with self.lock:
                self.backup_now()
                for item in self.uploads.values():Path(item['path']).unlink(missing_ok=True)
                self.uploads.clear()
        finally:self.instance.release()

    def _backup_loop(self):
        delay=3
        while not self.stop_event.wait(delay):
            with self.lock:self.backup_now()
            delay=60

    def backup_now(self,force=False):
        try:
            if force:self.backup_manager.saved.pop(str(self.path),None)
            with self.store() as store:result=self.backup_manager.run(store)
            self.backup_status['error']=None
            self.backup_status['message']='备份成功' if result else '备份已是最新'
            if result:self.backup_status['last_success']=time.strftime('%Y-%m-%d %H:%M:%S')
            return result
        except Exception as exc:
            self.backup_status.update(message='备份未完成',error=str(exc))
            return None

    def set_backup_directory(self,directory):
        folder=Path(directory).expanduser()
        if not folder.is_absolute() or not folder.is_dir():raise ValueError('请输入主机上已存在的完整文件夹路径。')
        saved=backup_settings(self.profile,self.settings,folder,self.program_folder)
        settings={**saved,'backup_directory':str(folder.resolve())}
        atomic_json(self.settings_path,saved)
        self.settings=settings;self.backup_manager.directory=str(folder.resolve())
        self.backup_now()

    def save_export(self,filename,data):
        """Keep an atomic, unique copy of exactly the CSV sent to the browser."""
        name=Path(filename)
        if name.name!=filename or name.suffix.lower()!='.csv':raise ValueError('导出文件名无效。')
        stamp=dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_'+uuid.uuid4().hex[:6]
        target=self.export_directory/(name.stem+'_'+stamp+'.csv')
        temporary=target.with_suffix('.tmp')
        try:
            self.export_directory.mkdir(parents=True,exist_ok=True)
            with temporary.open('xb') as stream:
                stream.write(data);stream.flush();os.fsync(stream.fileno())
            # The unpredictable suffix keeps independent exports separate.
            os.replace(temporary,target)
        except OSError as exc:
            raise ValueError('未能保存导出文件，请检查主机“导出文件”目录的写入权限和磁盘空间。') from exc
        finally:
            try:temporary.unlink(missing_ok=True)
            except OSError:pass
        return target

    def save_delivery(self,row,content=None,extension='pdf',*,filename=None):
        """Archive without overwriting a different delivery or repeating a deduction."""
        if not re.fullmatch(r'FH[0-9]{8}-[0-9]+',row['number']):raise ValueError('送货单编号无效。')
        if extension not in ('pdf','docx'):raise ValueError('送货单格式无效。')
        document=json.loads(row['document'])
        if content is None:
            if document.get('_delivery_layout_version',0)<2:
                from inventory_delivery import render_delivery
                content=render_delivery(document)
            else:content=row['pdf']
        filename=filename or delivery_filename(document,extension)
        if Path(filename).name!=filename or not filename.startswith('送货单-') or Path(filename).suffix!='.'+extension:
            raise ValueError('送货单文件名无效。')
        temporary=self.export_directory/('delivery_'+uuid.uuid4().hex+'.tmp')
        try:
            self.export_directory.mkdir(parents=True,exist_ok=True)
            with self.lock:
                for sequence in range(1,10001):
                    name=filename if sequence==1 else Path(filename).stem+'_'+str(sequence)+'.'+extension
                    target=self.export_directory/name
                    if target.exists():
                        if target.read_bytes()==content:return target
                        continue
                    with temporary.open('xb') as stream:
                        stream.write(content);stream.flush();os.fsync(stream.fileno())
                    try:os.rename(temporary,target)
                    except FileExistsError:
                        temporary.unlink(missing_ok=True);continue
                    return target
                raise ValueError('同名送货单过多，请整理主机导出文件夹后重试。')
        except OSError as exc:raise ValueError('送货单已保存在主机数据中，但导出文件夹写入失败，可从发货单记录重试下载。') from exc
        finally:
            try:temporary.unlink(missing_ok=True)
            except OSError:pass

    def state(self,store):
        today=dt.date.today()
        products=[dict(row) for row in store.products(include_has_records=True)]
        positions=[dict(row) for row in store.positions(True)]
        receipt_notes=store.receipt_notes()
        summary=stock_summary([p for p in products if not p['archived']],positions,today=today)
        for row in positions:
            row['receipt_note']=receipt_notes.get(row['id'],'')
            row['status']=effective_status(row['status'],row['expiry'],today)
            row['quantity']=fmt_qty(row['amount'])
            row['shelf_life']=format_shelf_life(row['shelf_life_value'],row['shelf_life_unit'])
            row.update(expiry_state(row['expiry'],row['expiry_warning_days'],row['amount'],today))
        for row in products:
            row['minimum']=fmt_qty(row['min_milli'])
            row['available']=fmt_qty(summary['available'].get(row['id'],0))
        info=store.info()
        return {'today':today.isoformat(),'products':products,'positions':positions,'attention':summary['attention'],
                'expiry':summary['expiry_status'],'revision':store.revision(),'generation':info['lan_generation'],
                'last_change':info.get('last_change',''),'metrics':{
                    'products':sum(not p['archived'] for p in products),
                    'positions':sum(p['amount']>0 for p in positions),
                    'low':len(summary['shortages']),'expired':summary['expiry']['已过期'],
                    'near':summary['expiry_status']['临期']}}

    def request(self,store,user,body,action,callback,preflight=False,address=''):
        request_id=body.get('request_id','')
        try:uuid.UUID(request_id)
        except (ValueError,TypeError,AttributeError):raise ValueError('请求编号无效，请重新打开操作窗口。')
        generation=store.info().get('lan_generation')
        if body.get('generation')!=generation:raise ValueError('库存已恢复或切换，请刷新页面后重新核对。')
        fingerprint=hashlib.sha256(json.dumps([action,body],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        def previous():
            row=store.con.execute('SELECT * FROM lan_requests WHERE user_id=? AND request_id=?',(user['id'],request_id)).fetchone()
            if row:
                if row['fingerprint']!=fingerprint:raise ValueError('此请求编号已用于其他内容，请重新核对。')
                return json.loads(row['response'])
        cached=previous()
        if cached is not None:return cached
        if preflight:
            target=timestamped_backup(store.backup,self.profile/'操作前备份')
            store.prepared_backup=str(target)
        try:
            with store.transaction():
                cached=previous()
                if cached is not None:return cached
                result=callback() or {'ok':True}
                audit_action,audit_detail=describe_success(store,action,body,result)
                auth.audit(store.con,user,audit_action,audit_detail,address)
                store.con.execute('INSERT INTO lan_requests VALUES(?,?,?,?,?)',
                                  (user['id'],request_id,fingerprint,json.dumps(result,ensure_ascii=False),time.time()))
                return result
        finally:store.prepared_backup=None

    def backups(self):
        folder=Path(self.settings['backup_directory'])
        result=[]
        if folder.is_dir():
            for path in folder.glob('inventory_*.sqlite'):
                if path.is_symlink():continue
                stat=path.stat()
                sequence=path.stem.rsplit('_',1)[-1]
                result.append((stat.st_mtime_ns,int(sequence) if sequence.isdecimal() else 0,
                               {'name':path.name,'bytes':stat.st_size,'time':time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(stat.st_mtime))}))
        return [item[2] for item in sorted(result,key=lambda item:(item[0],item[1],item[2]['name']),reverse=True)[:100]]

    def discard_user_uploads(self,user_id):
        for token,item in list(self.uploads.items()):
            if item['user_id']==user_id:
                del self.uploads[token]
                try:Path(item['path']).unlink(missing_ok=True)
                except OSError:pass

    def backup_path(self,name):
        if name not in {r['name'] for r in self.backups()}:raise ValueError('找不到所选备份。')
        return Path(self.settings['backup_directory'])/name

    def restore_inventory(self,store,user,name):
        path=self.backup_path(name)
        with tempfile.TemporaryDirectory(prefix='inventory_restore_') as temporary,contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as source:
            if source.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or source.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('该备份检查未通过。')
            source_id=source.execute("SELECT value FROM meta WHERE key='file_id'").fetchone()
            if not source_id or source_id[0]!=store.info()['file_id']:raise ValueError('该备份不属于当前库存文件。')
            # Upgrade a temporary verified copy. The user's old backup stays intact.
            copied=Path(temporary)/'restore.sqlite';deadline=time.monotonic()+10
            def progress(_status,_remaining,_total):
                if time.monotonic()>deadline:raise ValueError('读取备份超时，请稍后重试。')
            with contextlib.closing(sqlite3.connect(copied)) as target:source.backup(target,pages=256,progress=progress,sleep=.05)
            upgraded=Store(copied).open()
            try:
                tables=('products','positions','movements','master_history','meta','customers','shipments','shipment_items','shipment_attachments','shipment_cancellations','stock_issue_cancellations')
                data={table:upgraded.con.execute('SELECT * FROM '+table).fetchall() for table in tables}
                for table in tables:
                    if [tuple(r) for r in upgraded.con.execute('PRAGMA table_info('+table+')')]!=[tuple(r) for r in store.con.execute('PRAGMA table_info('+table+')')]:
                        raise ValueError('备份的数据结构与当前版本不一致。')
            finally:upgraded.close()
        timestamped_backup(store.backup,self.profile/'恢复前备份')
        with store.transaction():
            for table in ('stock_issue_cancellations','shipment_cancellations','shipment_attachments','shipment_items','shipments','customers','master_history','movements','positions','products','meta'):store.con.execute('DELETE FROM '+table)
            for table in tables:
                if data[table]:
                    placeholders=','.join('?' for _ in data[table][0])
                    store.con.executemany('INSERT INTO '+table+' VALUES('+placeholders+')',data[table])
            store.con.execute("INSERT OR REPLACE INTO meta VALUES('lan_generation',?)",(str(uuid.uuid4()),))
            store._changed()
            store.con.execute('DELETE FROM lan_sessions')
            auth.audit(store.con,user,'恢复库存',name)
        # Current users and permissions are deliberately preserved. Restoring
        # stock must not reactivate departed employees or reset their passwords.
        self.backup_manager.saved.clear()
        return {'ok':True,'message':'库存已恢复，所有人员需重新登录。当前账号和权限保持不变。'}
