"""Windows launcher for the browser-based LAN inventory service."""
import argparse
import json
import logging
import os
from pathlib import Path
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
import webbrowser

import uvicorn
from inventory_lan_core import InventoryService,ProfileLock,initialize_profile,local_addresses,atomic_json
from inventory_lan_api import create_app
from inventory_theme import apply_theme,FONT,NAVY,BG
from inventory_version import APP_VERSION
from inventory_paths import default_profile,read_host_settings,deployment_folder,application_folder,output_folders,ensure_output_folders,backup_settings
from inventory_tray import SystemTray

SERVER_NAME='库存管理服务端'


class ServerRunner:
    def __init__(self,profile,port=8443,local_http_test=False,*,save_settings=False,program_folder=None):
        if isinstance(port,bool) or not isinstance(port,int) or not 1024<=port<=65535:raise ValueError('端口需为 1024～65535。')
        self.profile=Path(profile).resolve();self.port=port;self.local_http_test=local_http_test
        self.program_folder=Path(program_folder).resolve() if program_folder is not None else deployment_folder(self.profile)
        self.transport='http';self.save_settings=save_settings
        self.server=None;self.service=None;self.error=None;self.finished=threading.Event()
        self.thread=threading.Thread(target=self.run,name='InventoryLANServer',daemon=True)
    def start(self):self.thread.start()
    def run(self):
        instance=ProfileLock(self.profile)
        try:
            instance.acquire()
            ensure_output_folders(self.program_folder)
            if self.save_settings:
                path=self.profile/'host.json';settings=read_host_settings(self.profile,self.program_folder)
                settings=backup_settings(self.profile,settings,settings['backup_directory'],self.program_folder)
                settings.update(port=self.port,transport=self.transport);atomic_json(path,settings)
            self.service=InventoryService(self.profile,instance=instance,program_folder=self.program_folder)
            app=create_app(self.service,local_http_test=self.local_http_test,
                           allow_lan_http=self.transport=='http' and not self.local_http_test)
            config=uvicorn.Config(app,host='127.0.0.1' if self.local_http_test else '0.0.0.0',port=self.port,
                http='h11',ws='none',loop='asyncio',log_config=None,access_log=False,server_header=False,
                proxy_headers=False,limit_concurrency=32,timeout_keep_alive=5,timeout_graceful_shutdown=10)
            self.server=uvicorn.Server(config);self.server.run()
        except BaseException as exc:
            self.error=str(exc) if str(exc) not in ('','1') else '服务未能启动，请检查端口是否已被占用。'
            logging.exception('Server startup or execution failed')
        finally:
            if self.service and self.service.thread and not self.service.stop_event.is_set():self.service.close()
            instance.release();self.finished.set()
    def stop(self):
        if self.server:self.server.should_exit=True
    @property
    def ready(self):return bool(self.server and self.server.started and not self.server.should_exit and not self.finished.is_set())


class ServerWindow(tk.Tk):
    def __init__(self,profile=None,preferences=None,*,program_folder=None,local_http_test=False):
        super().__init__();self.title(SERVER_NAME+' v'+APP_VERSION);self.geometry('850x740');self.minsize(740,560)
        apply_theme(self);self.configure(bg=BG)
        self.runner=None;self.closing=False;self.worker=None;self.work_error=None;self.work_done=None
        self.local_http_test=local_http_test
        self.tray=None;self.tray_ready=False;self.tray_pending=False;self.tray_hidden=False
        self.tray_events=queue.SimpleQueue();self.restore_state='normal';self.destroyed=False
        try:self.iconbitmap(default=str(Path(__file__).resolve().parent/'assets'/'inventory_icon.ico'))
        except tk.TclError:pass
        self.preferences=Path(preferences) if preferences else Path(os.environ.get('LOCALAPPDATA',Path.home()))/'InventoryManagement'/'server_launcher.json'
        folder=Path(program_folder).resolve() if program_folder is not None else application_folder()
        self.program_folder=folder
        chosen=profile or default_profile(folder,self.preferences)
        self.profile=tk.StringVar(value=str(Path(chosen).resolve()));self.port=tk.StringVar(value='8443')
        self.username=tk.StringVar(value='admin');self.display_name=tk.StringVar(value='管理员')
        self.password=tk.StringVar();self.confirm=tk.StringVar();self.source=tk.StringVar()
        self.status=tk.StringVar(value='请完成首次设置。');self.urls=tk.StringVar()
        self.backup=tk.StringVar();self.exports=tk.StringVar();self.backup_status=tk.StringVar();self._build();self.load_profile()
        self.prepare_output_folders()
        self.protocol('WM_DELETE_WINDOW',self.on_close);self.after(250,self.poll)
        self.bind('<Unmap>',self.on_minimize,add='+');self.bind('<Configure>',self.remember_window_state,add='+')
    def _build(self):
        top=tk.Frame(self,bg=NAVY,padx=24,pady=18);top.pack(fill='x')
        ttk.Button(top,text='最小化到托盘',command=self.minimize_to_tray).pack(side='right',padx=(12,0))
        tk.Label(top,text='库存管理服务端',font=(FONT,19,'bold'),fg='white',bg=NAVY).pack(anchor='w')
        tk.Label(top,text='局域网访问 · 主机集中保存',font=(FONT,10),fg='#B4C8DF',bg=NAVY).pack(anchor='w',pady=(6,0))
        scroll=ttk.Frame(self,style='App.TFrame');scroll.pack(fill='both',expand=True)
        self.canvas=tk.Canvas(scroll,bg=BG,highlightthickness=0)
        scrollbar=ttk.Scrollbar(scroll,orient='vertical',command=self.canvas.yview)
        scrollbar.pack(side='right',fill='y');self.canvas.pack(side='left',fill='both',expand=True)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        body=ttk.Frame(self.canvas,padding=22,style='App.TFrame');self.body=body
        item=self.canvas.create_window((0,0),window=body,anchor='nw')
        body.bind('<Configure>',lambda event:self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>',lambda event:self.canvas.itemconfigure(item,width=event.width))
        self.bind('<MouseWheel>',lambda event:self.canvas.yview_scroll(int(-event.delta/120),'units'))
        ttk.Label(body,text='主机数据目录',style='PageMuted.TLabel').pack(anchor='w')
        row=ttk.Frame(body,style='App.TFrame');row.pack(fill='x',pady=(5,12))
        ttk.Entry(row,textvariable=self.profile,state='readonly').pack(side='left',fill='x',expand=True)
        self.choose_button=ttk.Button(row,text='选择目录',command=self.choose_profile);self.choose_button.pack(side='left',padx=(8,0))
        self.setup=ttk.LabelFrame(body,text='首次设置',padding=14)
        self.setup.columnconfigure(1,weight=1);self.setup.columnconfigure(3,weight=1)
        for index,(label,var,secret) in enumerate([('管理员账号',self.username,False),('姓名',self.display_name,False),('管理员密码',self.password,True),('再次输入密码',self.confirm,True)]):
            r=index//2;c=(index%2)*2
            ttk.Label(self.setup,text=label).grid(row=r,column=c,sticky='w',padx=(0,8),pady=4)
            ttk.Entry(self.setup,textvariable=var,show='●' if secret else '',width=20).grid(row=r,column=c+1,sticky='ew',padx=(0,12),pady=4)
        ttk.Label(self.setup,text='密码至少 6 位。',style='Muted.TLabel').grid(row=2,column=0,columnspan=4,sticky='w',pady=5)
        ttk.Entry(self.setup,textvariable=self.source,state='readonly').grid(row=3,column=0,columnspan=3,sticky='ew',pady=5)
        ttk.Button(self.setup,text='导入旧数据副本…',command=self.choose_source).grid(row=3,column=3,padx=(8,0))
        ttk.Label(self.setup,text='可导入旧库存副本；留空则新建库存。',style='Muted.TLabel').grid(row=4,column=0,columnspan=4,sticky='w',pady=4)
        self.initialize_button=ttk.Button(self.setup,text='创建主机与管理员',style='Accent.TButton',command=self.initialize)
        self.initialize_button.grid(row=5,column=0,columnspan=4,sticky='e',pady=(8,0))
        self.controls=ttk.LabelFrame(body,text='运行服务',padding=14)
        bar=ttk.Frame(self.controls);bar.pack(fill='x')
        ttk.Label(bar,text='端口').pack(side='left');self.port_entry=ttk.Entry(bar,textvariable=self.port,width=8);self.port_entry.pack(side='left',padx=(8,18))
        self.start_button=ttk.Button(bar,text='启动服务',style='Accent.TButton',command=self.start_server);self.start_button.pack(side='left')
        self.stop_button=ttk.Button(bar,text='停止服务',command=self.stop_server);self.stop_button.pack(side='left',padx=8)
        self.browser_button=ttk.Button(bar,text='本机打开工作台',command=self.open_browser);self.browser_button.pack(side='left')
        ttk.Label(self.controls,textvariable=self.status,style='Save.TLabel',wraplength=700).pack(anchor='w',pady=(12,8))
        ttk.Label(self.controls,text='访问地址（电脑 / 手机）',style='Muted.TLabel').pack(anchor='w')
        self.url_entry=ttk.Entry(self.controls,textvariable=self.urls,state='readonly');self.url_entry.pack(fill='x',pady=(4,8))
        ttk.Label(self.controls,text='局域网 HTTP · 传输未加密',style='Muted.TLabel',wraplength=640).pack(anchor='w')
        certbar=ttk.Frame(self.controls);certbar.pack(fill='x',pady=(8,4))
        ttk.Button(certbar,text='打开使用说明',command=self.open_instructions).pack(side='left')
        backupbar=ttk.Frame(self.controls);backupbar.pack(fill='x',pady=(12,4))
        ttk.Label(backupbar,text='备份位置').pack(side='left');ttk.Entry(backupbar,textvariable=self.backup,state='readonly').pack(side='left',fill='x',expand=True,padx=8)
        ttk.Button(backupbar,text='打开文件夹',command=self.open_backups).pack(side='left')
        self.backup_button=ttk.Button(backupbar,text='更改位置…',command=self.choose_backup);self.backup_button.pack(side='left',padx=(8,0))
        ttk.Label(self.controls,textvariable=self.backup_status,style='Muted.TLabel',wraplength=700).pack(anchor='w')
        exportbar=ttk.Frame(self.controls);exportbar.pack(fill='x',pady=(12,4))
        ttk.Label(exportbar,text='导出位置').pack(side='left');ttk.Entry(exportbar,textvariable=self.exports,state='readonly').pack(side='left',fill='x',expand=True,padx=8)
        ttk.Button(exportbar,text='打开文件夹',command=self.open_exports).pack(side='left')
        databar=ttk.Frame(self.controls);databar.pack(fill='x',pady=(12,4))
        ttk.Label(databar,text='主机数据').pack(side='left')
        self.data_entry=ttk.Entry(databar,textvariable=self.profile,state='readonly')
        self.data_entry.pack(side='left',fill='x',expand=True,padx=8)
        ttk.Button(databar,text='打开文件夹',command=self.open_host_data).pack(side='left')
        ttk.Button(self.controls,text='主机管理员密码恢复…',command=self.recover_admin,style='Quiet.TButton').pack(anchor='e',pady=(8,0))
        self.note=ttk.Label(body,text='使用期间请保持主机开机、服务运行。',style='PageMuted.TLabel',wraplength=760)
        self.note.pack(side='bottom',anchor='w',pady=(12,0))
    def load_profile(self):
        folder=Path(self.profile.get());configured=(folder/'host.json').is_file()
        outputs=output_folders(self.program_folder)
        self.exports.set(str(outputs['export']));self.backup.set(str(outputs['backup']))
        self.urls.set('');self.port.set('8443')
        self.setup.pack_forget();self.controls.pack_forget()
        if configured:
            try:
                settings=read_host_settings(folder,self.program_folder)
                self.port.set(str(settings.get('port',8443)));self.backup.set(settings['backup_directory'])
                self.status.set('服务已停止。')
                self.controls.pack(fill='x',pady=(0,12),before=self.note)
            except (OSError,ValueError,KeyError) as exc:messagebox.showerror('设置无法读取',str(exc),parent=self)
        else:self.setup.pack(fill='x',pady=(0,12),before=self.note)
        self.stop_button.configure(state='disabled');self.browser_button.configure(state='disabled')
    def choose_profile(self):
        if self.runner and not self.runner.finished.is_set():return
        path=filedialog.askdirectory(title='选择主机数据目录',parent=self)
        if path:self.profile.set(path);self.source.set('');self.load_profile()
    def choose_source(self):
        path=filedialog.askopenfilename(title='选择要复制到主机的库存文件',parent=self,filetypes=[('库存数据','*.sqlite'),('全部文件','*.*')])
        if path:self.source.set(path)
    def initialize(self):
        if not self.prepare_output_folders():return
        if self.password.get()!=self.confirm.get():messagebox.showerror('密码不一致','请重新核对两次密码。',parent=self);return
        profile=self.profile.get();username=self.username.get();name=self.display_name.get();password=self.password.get();source=self.source.get() or None
        self.initialize_button.configure(state='disabled');self.choose_button.configure(state='disabled')
        self.work_error=None;self.work_done=None
        def work():
            try:initialize_profile(profile,username,name,password,source,program_folder=self.program_folder);self.work_done='initialized'
            except Exception as exc:self.work_error=str(exc)
        self.worker=threading.Thread(target=work,daemon=True);self.worker.start()
    def remember(self):
        self.preferences.parent.mkdir(parents=True,exist_ok=True)
        atomic_json(self.preferences,{'profile':self.profile.get(),'program_directory':str(self.program_folder)})
    def start_server(self):
        if self.runner and not self.runner.finished.is_set():return
        try:
            ensure_output_folders(self.program_folder)
            port=int(self.port.get())
            if not 1024<=port<=65535:raise ValueError('端口需为 1024～65535，默认 8443。')
            profile=Path(self.profile.get())
            self.runner=ServerRunner(profile,port,self.local_http_test,save_settings=True,program_folder=self.program_folder);self.runner.start()
            self.status.set('正在启动服务…')
            self.start_button.configure(state='disabled');self.choose_button.configure(state='disabled');self.port_entry.configure(state='disabled')
        except Exception as exc:messagebox.showerror('无法启动',str(exc),parent=self)
    def stop_server(self):
        if self.runner:self.runner.stop();self.status.set('正在完成备份并停止服务…');self.stop_button.configure(state='disabled')
    def open_browser(self):
        if self.runner and self.runner.ready:webbrowser.open(self.runner.transport+'://localhost:'+str(self.runner.port))
    def open_instructions(self):
        folder=Path(sys.executable).parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent
        path=folder/'使用说明.txt'
        if not path.is_file():path=folder/'运行说明.txt'
        if path.is_file():os.startfile(path)
        else:messagebox.showinfo('使用说明','请查看 EXE 旁的“使用说明.txt”，其中包含运行方法。',parent=self)
    def open_exports(self):
        try:
            folder=Path(self.exports.get());folder.mkdir(parents=True,exist_ok=True);os.startfile(folder)
        except OSError as exc:messagebox.showerror('无法打开导出目录',str(exc),parent=self)
    def open_backups(self):
        try:
            folder=Path(self.backup.get());folder.mkdir(parents=True,exist_ok=True);os.startfile(folder)
        except OSError as exc:messagebox.showerror('无法打开备份目录',str(exc),parent=self)
    def open_host_data(self):
        try:
            folder=Path(self.profile.get());folder.mkdir(parents=True,exist_ok=True);os.startfile(folder)
        except OSError as exc:messagebox.showerror('无法打开主机数据目录',str(exc),parent=self)
    def prepare_output_folders(self):
        try:ensure_output_folders(self.program_folder);return True
        except ValueError as exc:
            messagebox.showerror('无法创建资料文件夹',str(exc),parent=self)
            return False
    def choose_backup(self):
        if self.worker:return
        folder=filedialog.askdirectory(parent=self,title='选择主机自动备份目录')
        if not folder:return
        try:
            if self.runner and self.runner.ready:
                service=self.runner.service
                self.work_error=None;self.work_done=None;self.backup_button.configure(state='disabled')
                def work():
                    try:
                        with service.lock:
                            service.set_backup_directory(folder)
                            if service.backup_status['error']:raise ValueError(service.backup_status['error'])
                        self.work_done='backup'
                    except Exception as exc:self.work_error=str(exc)
                self.worker=threading.Thread(target=work,daemon=True);self.worker.start()
            else:
                path=Path(self.profile.get())/'host.json';settings=json.loads(path.read_text(encoding='utf-8-sig'))
                settings=backup_settings(Path(self.profile.get()),settings,folder,self.program_folder);atomic_json(path,settings)
            self.backup.set(folder)
        except Exception as exc:messagebox.showerror('无法修改备份目录',str(exc),parent=self)
    def recover_admin(self):
        if self.runner and not self.runner.finished.is_set():messagebox.showinfo('请先停止服务','停止服务后才能重置管理员密码。',parent=self);return
        instance=ProfileLock(Path(self.profile.get()).resolve())
        try:
            instance.acquire();service=InventoryService(self.profile.get(),instance=instance,program_folder=self.program_folder)
            with service.store() as store:accounts=[r[0] for r in store.con.execute("SELECT username FROM lan_users WHERE role='admin' AND active=1")]
        except Exception as exc:messagebox.showerror('无法读取主机数据',str(exc),parent=self);return
        finally:instance.release()
        window=tk.Toplevel(self);window.title('主机管理员密码恢复');window.transient(self);window.grab_set()
        body=ttk.Frame(window,padding=22);body.pack(fill='both',expand=True)
        ttk.Label(body,text='重置后，所有用户需重新登录。',wraplength=430).pack(anchor='w',pady=(0,12))
        username=tk.StringVar(value=accounts[0] if accounts else '');password=tk.StringVar();confirm=tk.StringVar()
        ttk.Label(body,text='管理员账号').pack(anchor='w');ttk.Combobox(body,textvariable=username,values=accounts,state='readonly').pack(fill='x')
        for label,var in [('新密码（至少 6 位）',password),('再次输入新密码',confirm)]:
            ttk.Label(body,text=label).pack(anchor='w',pady=(10,3));ttk.Entry(body,textvariable=var,show='●',width=42).pack(fill='x')
        def reset():
            import inventory_lan_auth as auth
            try:
                if password.get()!=confirm.get():raise ValueError('两次密码不一致。')
                hashed=auth.HASHER.hash(auth.password_valid(password.get()))
                service.instance.acquire()
                try:
                    with service.store() as store,store.transaction():
                        row=store.con.execute("SELECT id FROM lan_users WHERE username=? AND role='admin' AND active=1",(username.get(),)).fetchone()
                        if not row:raise ValueError('找不到可用的管理员账号。')
                        store.con.execute('UPDATE lan_users SET password_hash=?,must_change=0 WHERE id=?',(hashed,row[0]))
                        store.con.execute('DELETE FROM lan_sessions');store._changed()
                        auth.audit(store.con,'主机维护人员','恢复管理员密码',username.get(),'本机')
                finally:service.instance.release()
                window.destroy();messagebox.showinfo('已重置','请启动服务后使用新密码登录。',parent=self)
            except Exception as exc:messagebox.showerror('未完成',str(exc),parent=window)
        ttk.Button(body,text='重置管理员密码',command=reset,style='Accent.TButton').pack(anchor='e',pady=(18,0))
    def remember_window_state(self,event):
        if event.widget is self:
            state=self.state()
            if state in ('normal','zoomed'):self.restore_state=state
    def on_minimize(self,event):
        if event.widget is self and self.state()=='iconic' and not self.closing:
            self.minimize_to_tray()
    def minimize_to_tray(self):
        if self.closing or self.destroyed:return
        # A modal setup/recovery dialog must stay reachable.
        if self.grab_current():return
        self.tray_pending=True
        if self.tray_ready:
            self.tray_hidden=True;self.withdraw();return
        if self.tray is None:
            self.tray=SystemTray(SERVER_NAME+' v'+APP_VERSION,self.tray_events)
            try:self.tray.start()
            except Exception as exc:self.tray_events.put(('error',self.tray,str(exc)))
    def restore_window(self):
        self.tray_pending=False;self.tray_hidden=False
        self.deiconify();self.state(self.restore_state);self.lift();self.focus_force()
    def poll_tray(self):
        while not self.tray_events.empty():
            action,tray,detail=self.tray_events.get()
            if tray is not self.tray:continue
            if action=='ready':
                self.tray_ready=True
                if self.tray_pending and not self.closing:self.tray_hidden=True;self.withdraw()
            elif action=='show':self.restore_window()
            elif action=='exit':
                if not self.closing:self.restore_window();self.on_close()
                if self.destroyed:return False
            elif action in ('error','stopped'):
                self.restore_window();self.tray=None;self.tray_ready=False
                tray.close()
                messagebox.showerror('无法使用托盘','主机窗口已恢复。'+(' '+detail if detail else ''),parent=self)
        if self.tray_ready:
            state='服务运行中' if self.runner and self.runner.ready else '服务已停止'
            if self.closing:state='正在退出'
            try:self.tray.set_title(SERVER_NAME+' v'+APP_VERSION+' · '+state)
            except Exception as exc:self.tray_events.put(('error',self.tray,str(exc)))
        return not self.destroyed
    def destroy(self):
        if self.destroyed:return
        self.destroyed=True
        if self.tray:
            try:self.tray.close()
            except Exception:logging.exception('Could not close tray icon')
            self.tray=None
        for task in self.tk.call('after','info'):self.after_cancel(task)
        super().destroy()
    def poll(self):
        if not self.poll_tray():return
        if self.worker and not self.worker.is_alive():
            self.worker.join();self.worker=None;self.initialize_button.configure(state='normal');self.choose_button.configure(state='normal')
            self.backup_button.configure(state='normal')
            if self.work_error:
                if self.tray_hidden:self.restore_window()
                messagebox.showerror('操作未完成',self.work_error,parent=self)
            elif self.work_done=='initialized':
                self.password.set('');self.confirm.set('')
                try:self.remember()
                except OSError:pass
                self.load_profile()
                if self.tray_hidden:self.restore_window()
                messagebox.showinfo('主机已准备','主机已创建，点击“启动服务”开始使用。',parent=self)
        if self.runner:
            if self.runner.ready:
                if not getattr(self.runner,'remembered',False):
                    try:self.remember()
                    except OSError:logging.exception('Could not remember selected profile')
                    self.runner.remembered=True
                self.status.set('服务运行中。')
                self.urls.set('  或  '.join(self.runner.transport+'://'+a+':'+str(self.runner.port) for a in local_addresses() if a!='127.0.0.1') or self.runner.transport+'://localhost:'+str(self.runner.port))
                self.stop_button.configure(state='normal');self.browser_button.configure(state='normal')
                service=self.runner.service;self.backup.set(service.settings['backup_directory'])
                status=service.backup_status;self.backup_status.set(status['message']+' '+(status['last_success'] or '')+(' · '+str(status['error']) if status['error'] else ''))
            if self.runner.finished.is_set():
                self.runner.thread.join();error=self.runner.error
                backup_error=self.runner.service.backup_status['error'] if self.runner.service else None
                self.runner=None;self.start_button.configure(state='normal');self.choose_button.configure(state='normal');self.port_entry.configure(state='normal')
                self.urls.set('')
                self.stop_button.configure(state='disabled');self.browser_button.configure(state='disabled');self.status.set('服务已停止。'+(error or ''))
                if (backup_error or error) and self.tray_hidden:self.restore_window()
                if backup_error:messagebox.showwarning('最新备份未完成','库存操作仍已写入主机数据文件，但最新备份未完成：'+str(backup_error),parent=self)
                if self.closing:self.destroy();return
                if error:messagebox.showerror('服务未运行',error,parent=self)
        self.after(250,self.poll)
    def on_close(self):
        if self.closing or self.destroyed:return
        if self.tray_hidden:self.restore_window()
        if self.worker:messagebox.showinfo('正在准备','请等待主机设置完成。',parent=self);return
        if self.runner and not self.runner.finished.is_set():
            if not messagebox.askyesno('停止服务并退出','停止后其他电脑将无法访问库存。是否完成备份后退出？',parent=self):return
            self.closing=True;self.stop_server()
        else:self.destroy()


def main():
    parser=argparse.ArgumentParser(description=SERVER_NAME)
    parser.add_argument('--profile',help='主机数据目录')
    parser.add_argument('--headless',action='store_true',help='后台运行服务，不显示主机窗口')
    parser.add_argument('--port',type=int,help='服务端口，默认读取主机设置')
    parser.add_argument('--local-http-test',action='store_true',help=argparse.SUPPRESS)
    parser.add_argument('--smoke-seconds',type=float,default=0,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.headless:
        if not args.profile:parser.error('--headless requires --profile')
        profile=Path(args.profile).resolve();logging.basicConfig(filename=str(profile/'server.log'),encoding='utf-8',level=logging.INFO)
        settings=json.loads((profile/'host.json').read_text(encoding='utf-8-sig'))
        runner=ServerRunner(profile,args.port if args.port is not None else int(settings.get('port',8443)),args.local_http_test,program_folder=application_folder());runner.start();started=time.monotonic()
        while not runner.finished.wait(.2):
            if args.smoke_seconds and time.monotonic()-started>args.smoke_seconds:runner.stop()
        if runner.error:raise SystemExit(runner.error)
    else:
        logdir=Path(os.environ.get('LOCALAPPDATA',Path.home()))/'InventoryManagement';logdir.mkdir(parents=True,exist_ok=True)
        logging.basicConfig(filename=str(logdir/'server.log'),encoding='utf-8',level=logging.INFO)
        window=ServerWindow(args.profile,local_http_test=args.local_http_test)
        if args.smoke_seconds:
            window.withdraw();window.after(max(1,int(args.smoke_seconds*1000)),window.destroy)
        window.mainloop()


if __name__=='__main__':main()
