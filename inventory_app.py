"""Offline Windows inventory prototype. All information stays in a local SQLite file."""
from __future__ import annotations

import csv
import argparse
import datetime as dt
import gc
import os
import sqlite3
import tkinter as tk
from contextlib import nullcontext
from pathlib import Path
from decimal import Decimal
from tkinter import filedialog, messagebox, ttk

from inventory_db import Store, STATUSES, fmt_qty, BackupCancelled, is_database_busy
from inventory_dashboard import InventoryDashboard
from inventory_reports import report_csv_rows, stock_summary
from inventory_import_ui import ImportWindow
from inventory_backup import AutoBackup, BackupTask
from inventory_settings import BackupSettings, default_settings_path
from inventory_version import APP_TITLE
from inventory_theme import (apply_theme,MetricCard,FONT,BG,NAVY,BLUE,BLUE_LIGHT,
                             SURFACE,TEXT,MUTED,LINE,TEAL,AMBER,RED)

PAGE_SIZE = 100
STOCK_FILTERS = ('全部状态', '可用', '待检', '损坏', '已过期', '30天内到期')


def excel_text(value):
    text = '' if value is None else str(value)
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text


def write_csv(path, headers, rows):
    """Protect existing files and remove our partial output after a failure."""
    created = False
    try:
        with open(path, 'x', encoding='utf-8-sig', newline='') as output:
            created = True
            writer = csv.writer(output)
            writer.writerow(headers)
            writer.writerows(rows)
    except Exception:
        if created:
            try:
                Path(path).unlink()
            except OSError:
                pass
        raise


def error_text(exc):
    if isinstance(exc, FileExistsError):
        return '该文件已存在，请换一个文件名，避免覆盖已有文件。'
    if isinstance(exc, sqlite3.OperationalError):
        text = str(exc).lower()
        if is_database_busy(exc):
            return '数据文件正被其他程序使用，请稍后重试。'
        if 'readonly' in text:
            return '数据文件不可写，请检查文件权限或 U 盘是否只读。'
        if 'full' in text:
            return '存储空间不足，未能保存。请释放空间后重试。'
    return str(exc)


def sort_table(tree, key, reverse=None):
    previous = tree.sort_order
    if reverse is None:
        reverse = not previous[1] if previous and previous[0] == key else False
    numeric = key in ('amount', 'available', 'minimum')
    def value(iid):
        text = tree.set(iid, key)
        return Decimal(text or '0') if numeric else text.casefold()
    for index, iid in enumerate(sorted(tree.get_children(), key=value, reverse=reverse)):
        tree.move(iid, '', index)
    tree.sort_order = (key, reverse)
    for column, title in tree.column_titles.items():
        tree.heading(column, text=title + (' ↓' if reverse else ' ↑') if column == key else title)


def replace_rows(tree, rows):
    selected, scroll = tree.selection(), tree.yview()
    children = tree.get_children()
    if children:
        tree.delete(*children)
    for iid, values, tags in rows:
        tree.insert('', 'end', iid=str(iid), values=values, tags=tags)
    if tree.sort_order:
        sort_table(tree, *tree.sort_order)
    if selected and tree.exists(selected[0]):
        tree.selection_set(selected[0])
        tree.focus(selected[0])
    if scroll:
        tree.yview_moveto(scroll[0])
    if hasattr(tree,'empty_label'):
        if tree.get_children():
            tree.empty_label.place_forget()
        else:
            tree.empty_label.place(relx=.5,rely=.55,anchor='center')


def make_table(parent, columns, sortable=True):
    holder = ttk.Frame(parent)
    holder.pack(fill='both', expand=True)
    keys = [c[0] for c in columns]
    tree = ttk.Treeview(holder, columns=keys, show='headings', selectmode='browse')
    tree.column_titles = {key: title for key, title, _, _ in columns}
    tree.sort_order = None
    for key, title, width, anchor in columns:
        tree.heading(key, text=title)
        if sortable:
            tree.heading(key, command=lambda column=key: sort_table(tree, column))
        tree.column(key, width=width, minwidth=60, anchor=anchor, stretch=(key in ('name','note')))
    for tag, color in [('expired','#FCEEF0'), ('warning','#FFF7E7'), ('pending','#F0F3F8'), ('stripe','#F8FAFD')]:
        tree.tag_configure(tag, background=color)
    tree.tag_configure('expired',foreground='#AD4956')
    tree.tag_configure('warning',foreground='#866020')
    tree.tag_configure('zero', foreground='#8794A1')
    ybar = ttk.Scrollbar(holder, orient='vertical', command=tree.yview)
    xbar = ttk.Scrollbar(holder, orient='horizontal', command=tree.xview)
    tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
    tree.grid(row=0, column=0, sticky='nsew'); ybar.grid(row=0,column=1,sticky='ns'); xbar.grid(row=1,column=0,sticky='ew')
    holder.rowconfigure(0,weight=1); holder.columnconfigure(0,weight=1)
    tree.empty_label=ttk.Label(holder,text='暂无记录',style='Muted.TLabel',padding=16)
    tree.empty_label.place(relx=.5,rely=.55,anchor='center')
    return tree


class Dialog(tk.Toplevel):
    def __init__(self, parent, title, fields, submit, help_text=''):
        super().__init__(parent)
        self.title(title); self.transient(parent); self.resizable(True, False)
        self.configure(bg=BG); self.submit=submit; self.variables={}
        self.submitting = False
        first = None
        container=ttk.Frame(self,padding=24); container.pack(fill='both',expand=True)
        ttk.Label(container,text=title,style='DialogTitle.TLabel').grid(row=0,column=0,columnspan=2,sticky='w',pady=(0,8))
        row=1
        if help_text:
            ttk.Label(container,text=help_text,wraplength=540,style='Muted.TLabel').grid(row=row,column=0,columnspan=2,sticky='w',pady=(0,12)); row+=1
        for key,label,default,options in fields:
            ttk.Label(container,text=label).grid(row=row,column=0,sticky='w',pady=5,padx=(0,18))
            var=tk.StringVar(value='' if default is None else str(default)); self.variables[key]=var
            if options is None:
                widget=ttk.Entry(container,textvariable=var,width=48)
            else:
                widget=ttk.Combobox(container,textvariable=var,values=options,state='readonly',width=46)
            widget.grid(row=row,column=1,sticky='ew',pady=5)
            first = first or widget
            row+=1
        bar=ttk.Frame(container); bar.grid(row=row,column=0,columnspan=2,sticky='e',pady=(14,0))
        ttk.Button(bar,text='取消',command=self.destroy).pack(side='right',padx=(8,0))
        self.save_button=ttk.Button(bar,text='保存',style='Accent.TButton',command=self.on_submit); self.save_button.pack(side='right')
        container.columnconfigure(1,weight=1)
        self.protocol('WM_DELETE_WINDOW',self.destroy)
        self.bind('<Escape>', lambda _: self.destroy())
        self.bind('<Control-Return>', lambda _: self.on_submit())
        self.grab_set()
        self.update_idletasks()
        x = max(0, min(parent.winfo_rootx()+60, self.winfo_screenwidth()-self.winfo_reqwidth()-30))
        y = max(0, min(parent.winfo_rooty()+35, self.winfo_screenheight()-self.winfo_reqheight()-85))
        self.geometry(f'+{x}+{y}')
        if first:
            first.focus_set()

    def on_submit(self):
        if self.submitting:
            return
        self.submitting = True
        self.save_button.configure(state='disabled')
        values = {key: var.get() for key, var in self.variables.items()}
        try:
            result=self.submit(values)
        except Exception as exc:
            messagebox.showerror(getattr(self,'error_title','无法保存'),error_text(exc),parent=self)
            self.save_button.configure(state='normal')
            self.submitting = False
        else:
            parent = self.master
            parent.last_operator = values.get('operator', '').strip()
            self.destroy()
            # COMMIT already succeeded. A refresh failure must not invite retries.
            try:
                parent.refresh()
                parent.feedback.set(result['message'] if isinstance(result,dict) and result.get('message') else
                                    '已保存 · ' + dt.datetime.now().strftime('%H:%M:%S') + ' · 操作人：' + parent.last_operator)
            except Exception as exc:
                messagebox.showwarning('记录已保存', '记录已写入，但列表刷新失败。请按 F5 刷新，不要重复登记。\n' + error_text(exc), parent=parent)
            if isinstance(result,dict) and result.get('backup'):
                messagebox.showinfo('操作完成',result['message']+'\n\n操作前备份：\n'+result['backup'],parent=parent)


class App(tk.Tk):
    def __init__(self,settings=None):
        super().__init__()
        self.title(APP_TITLE)
        width, height = min(1260, self.winfo_screenwidth()-70), min(820, self.winfo_screenheight()-100)
        self.geometry(f'{width}x{height}'); self.minsize(min(1000,width),min(640,height)); self.configure(bg=BG)
        self.store=None; self.stock_by_id={}; self.product_by_id={}
        self.stock_cache=[]; self.product_cache=[]; self.available={}
        self.archived_ids=set()
        self.stock_scope={}
        self.last_operator=''; self.log_page=0; self.jobs={}
        self.backup_settings=settings if settings is not None else BackupSettings()
        self.auto_backup=AutoBackup(directory=self.backup_settings.directory)
        self._backup_task=None; self._backup_queue=[]; self._backup_errors={}
        self._backup_gc_enabled=None
        self._last_revision=None
        self._closing=False; self._closed=False; self._close_window=None
        self._style(); self._layout(); self.protocol('WM_DELETE_WINDOW',self.on_close)
        self._compact_layout=None
        self._narrow_header=None
        self.bind('<Configure>',self.adapt_window_layout,add='+')
        self.bind('<F5>', lambda _: self.safe_refresh())
        self.bind('<Control-f>', self.focus_search)
        self.bind('<Control-s>', lambda _: (self.save_file(),'break')[1])
        self.bind('<Control-Shift-S>', lambda _: (self.save_as_file(),'break')[1])

    def _style(self):
        apply_theme(self)
        ttk.Style(self).configure('BackupPath.TEntry',padding=(6,2))

    def _layout(self):
        top=self.header=tk.Frame(self,bg=NAVY,padx=20,pady=11)
        top.pack(fill='x')
        brand=tk.Frame(top,bg=NAVY)
        brand.pack(side='left',padx=(0,18))
        if hasattr(self,'brand_icon'):
            self.header_icon=self.brand_icon.subsample(2,2)
            tk.Label(brand,image=self.header_icon,bg=NAVY).pack(side='left',padx=(0,10))
        names=tk.Frame(brand,bg=NAVY); names.pack(side='left')
        self.header_title=tk.Label(names,text='库存管理',font=(FONT,17,'bold'),fg='white',bg=NAVY)
        self.header_title.pack(anchor='w')
        tk.Label(names,text='库存管理工作台',font=(FONT,9),fg='#AFC4DE',bg=NAVY).pack(anchor='w')
        actions=tk.Frame(top,bg=NAVY); actions.pack(side='right')
        self.header_buttons=[]
        for text,command,style in [
            ('打开数据',self.open_file,'HeaderAccent.TButton'),('新建',self.new_file,'Header.TButton'),
            ('保存',self.save_file,'Header.TButton'),('另存为',self.save_as_file,'Header.TButton'),
            ('导入 Excel / CSV',self.import_file,'Header.TButton'),
            ('导出库存',self.export_stock,'Header.TButton'),('导出记录',self.export_log,'Header.TButton'),
            ('刷新 F5',self.safe_refresh,'Header.TButton')]:
            button=ttk.Button(actions,text=text,command=command,style=style)
            button.pack(side='left',padx=(6,0))
            self.header_buttons.append(button)
        body=self.body=ttk.Frame(self,style='App.TFrame',padding=(20,12,20,10))
        body.pack(fill='both',expand=True)
        self.current=tk.StringVar(value='欢迎使用。请打开已有数据文件，或新建一份库存档案。')
        self.file_label=ttk.Label(body,textvariable=self.current,style='PageMuted.TLabel',wraplength=1100)
        self.file_label.pack(fill='x',pady=(0,5))
        saving=ttk.Frame(body,style='App.TFrame'); saving.pack(fill='x',pady=(0,5))
        self.save_status=tk.StringVar(value='自动保存：已开启 · 确认操作后立即保存')
        ttk.Label(saving,textvariable=self.save_status,style='Save.TLabel').pack(side='left',padx=(0,18))
        self.auto_backup_enabled=tk.BooleanVar(value=not self.backup_settings.load_error)
        ttk.Checkbutton(saving,text='自动备份',style='Page.TCheckbutton',variable=self.auto_backup_enabled,
                        command=self.toggle_auto_backup).pack(side='left',padx=(0,12))
        self.backup_status=tk.StringVar(value='自动备份已暂停，请重新选择位置' if self.backup_settings.load_error else '打开数据文件后启用')
        ttk.Label(saving,textvariable=self.backup_status,style='PageMuted.TLabel').pack(side='left')
        backup_row=ttk.Frame(body,style='App.TFrame'); backup_row.pack(fill='x',pady=(0,5))
        ttk.Label(backup_row,text='备份位置（本机）',style='PageMuted.TLabel').pack(side='left',padx=(0,8))
        self.backup_location=tk.StringVar()
        self.backup_location_entry=ttk.Entry(backup_row,textvariable=self.backup_location,state='readonly',
                                           style='BackupPath.TEntry',font=(FONT,9),width=1)
        self.backup_location_entry.pack(side='left',fill='x',expand=True)
        self.backup_choose_button=ttk.Button(backup_row,text='选择位置…',style='Quiet.TButton',padding=(7,2),command=self.choose_backup_directory)
        self.backup_choose_button.pack(side='left',padx=(8,0))
        self.backup_open_button=ttk.Button(backup_row,text='打开目录',style='Quiet.TButton',padding=(7,2),command=self.open_backup_directory)
        self.backup_open_button.pack(side='left',padx=(6,0))
        self.backup_default_button=ttk.Button(backup_row,text='使用默认位置',style='Quiet.TButton',padding=(7,2),command=lambda:self.set_backup_directory(None))
        self.backup_default_button.pack(side='left',padx=(6,0))
        self.update_backup_location()
        cards=self.cards=ttk.Frame(body,style='App.TFrame'); cards.pack(fill='x',pady=(0,12))
        self.metrics={}; self.metric_widgets=[]
        definitions=[
            ('products','在用商品','查看商品资料与预警设置',BLUE,BLUE_LIGHT),
            ('positions','在库批次 / 库位','查看各批次和位置的库存',TEAL,'#E7F5F2'),
            ('low','库存不足','查看需要补货的商品',AMBER,'#FFF3DB'),
            ('expiry','过期 / 30天内到期','查看批次效期及待处理事项',RED,'#FCECEF')]
        for index,(key,title,hint,color,tint) in enumerate(definitions):
            self.metrics[key]=tk.StringVar(value='—')
            card=MetricCard(cards,self.metrics[key],title,hint,key,color,tint,
                            lambda target=key:self.metric_action(target))
            card.grid(row=0,column=index,sticky='nsew',padx=(0,12 if index<3 else 0))
            cards.columnconfigure(index,weight=1,uniform='cards')
            self.metric_widgets.append(card)
        self.tabs=ttk.Notebook(body); self.tabs.pack(fill='both',expand=True)
        self.stock_tab=ttk.Frame(self.tabs,padding=14)
        self.product_tab=ttk.Frame(self.tabs,padding=14)
        self.log_tab=ttk.Frame(self.tabs,padding=14)
        self.tabs.add(self.stock_tab,text='库存与操作')
        self.tabs.add(self.product_tab,text='商品资料')
        self.tabs.add(self.log_tab,text='出入库记录')
        self._stock_view(); self._product_view(); self._log_view()
        self.dashboard=InventoryDashboard(self.tabs,self,make_table,replace_rows)
        self.tabs.insert(0,self.dashboard,text='库存看板')
        self.tabs.select(self.dashboard)
        self.tabs.bind('<<NotebookTabChanged>>',self.on_tab_changed)
        self.feedback=tk.StringVar(value='本地保存 · 离线可用。切换电脑前请先关闭程序，并传递最新数据文件。')
        ttk.Label(body,textvariable=self.feedback,style='PageMuted.TLabel').pack(side='bottom',fill='x',before=self.tabs,pady=(8,0))

    def adapt_window_layout(self,event):
        if event.widget is not self:
            return
        self.file_label.configure(wraplength=max(200,event.width-48))
        narrow=event.width<1120
        if narrow != self._narrow_header:
            self._narrow_header=narrow
            for button in self.header_buttons:
                padding=6 if narrow else 12 if button.cget('style')=='HeaderAccent.TButton' else 10
                button.configure(padding=(padding,7))
                button.pack_configure(padx=(4 if narrow else 6,0))
        compact=event.height<850
        if compact==self._compact_layout:
            return
        self._compact_layout=compact
        self.header.configure(pady=6 if compact else 11)
        self.body.configure(padding=(20,8,20,8) if compact else (20,14,20,10))
        self.cards.pack_configure(pady=(0,8) if compact else (0,14))
        for card in self.metric_widgets:
            card.set_compact(compact)

    def _stock_view(self):
        bar=ttk.Frame(self.stock_tab); bar.pack(fill='x',pady=(0,10))
        ttk.Label(bar,text='库存明细',style='Heading.TLabel').pack(side='left',padx=(0,15))
        for text,cmd,style in [('入库',self.receive,'TButton'),('出库',self.issue,'TButton'),('盘点调整',self.count,'TButton')]:
            ttk.Button(bar,text=text,command=cmd,style=style).pack(side='left',padx=(0,8))
        self.stock_summary=tk.StringVar()
        ttk.Label(bar,textvariable=self.stock_summary,style='Muted.TLabel').pack(side='right')
        filters=ttk.Frame(self.stock_tab); filters.pack(fill='x',pady=(0,9))
        ttk.Label(filters,text='搜索商品 / 型号 / 批号 / 位置').pack(side='left',padx=(0,8))
        self.search=tk.StringVar()
        self.stock_search_entry=ttk.Entry(filters,textvariable=self.search,width=24)
        self.stock_search_entry.pack(side='left',padx=(0,10))
        self.stock_status=tk.StringVar(value=STOCK_FILTERS[0])
        ttk.Combobox(filters,textvariable=self.stock_status,values=STOCK_FILTERS,state='readonly',width=14).pack(side='left',padx=(0,10))
        self.show_zero=tk.BooleanVar(value=False)
        ttk.Checkbutton(filters,text='显示零库存',variable=self.show_zero,command=self.refresh_stock).pack(side='left')
        ttk.Button(filters,text='清除筛选',command=self.clear_stock_filters).pack(side='right')
        self.search.trace_add('write',lambda *_: self.debounce('stock',self.refresh_stock))
        self.stock_status.trace_add('write',lambda *_: self.refresh_stock())
        ttk.Label(self.stock_tab,text='先选中批次再出库或盘点。红色 = 已过期；浅黄 = 临期或库存不足。点击表头可排序。',style='Muted.TLabel').pack(anchor='w',pady=(0,7))
        self.stock_tree=make_table(self.stock_tab,[('sku','编码',110,'w'),('name','名称',150,'w'),('model','型号',110,'w'),('location','仓库 / 位置',120,'w'),('lot','批号',100,'w'),('expiry','有效期',100,'center'),('state','状态 / 提醒',150,'center'),('amount','数量',90,'e'),('unit','单位',65,'center')])

    def _product_view(self):
        bar=ttk.Frame(self.product_tab); bar.pack(fill='x',pady=(0,10))
        ttk.Label(bar,text='商品资料',style='Heading.TLabel').pack(side='left',padx=(0,15))
        ttk.Button(bar,text='新增商品',command=self.add_product,style='Accent.TButton').pack(side='left',padx=(0,8))
        ttk.Button(bar,text='修改所选商品',command=self.edit_product).pack(side='left',padx=(0,8))
        ttk.Button(bar,text='商品详情',command=self.selected_product_details).pack(side='left',padx=(0,8))
        ttk.Button(bar,text='删除 / 停用',command=self.delete_product,style='SoftDanger.TButton').pack(side='left',padx=(0,8))
        ttk.Button(bar,text='恢复使用',command=self.restore_product).pack(side='left')
        filters=ttk.Frame(self.product_tab); filters.pack(fill='x',pady=(0,8))
        ttk.Label(filters,text='搜索').pack(side='left',padx=(0,6))
        self.product_search=tk.StringVar()
        self.product_search_entry=ttk.Entry(filters,textvariable=self.product_search,width=24)
        self.product_search_entry.pack(side='left',padx=(0,10))
        self.only_low=tk.BooleanVar(value=False)
        ttk.Checkbutton(filters,text='仅看库存预警',variable=self.only_low,command=self.refresh_products).pack(side='left',padx=(0,14))
        self.show_archived=tk.BooleanVar(value=False)
        ttk.Checkbutton(filters,text='显示已停用商品',variable=self.show_archived,command=self.refresh_products).pack(side='left')
        self.product_search.trace_add('write',lambda *_: self.debounce('products',self.refresh_products))
        ttk.Label(self.product_tab,text='无流水可删除；有历史且库存清空后可停用。停用商品可恢复，历史记录保留。双击商品可编辑。',style='Muted.TLabel',wraplength=1100).pack(anchor='w',pady=(0,7))
        self.product_tree=make_table(self.product_tab,[('sku','编码',115,'w'),('name','名称',160,'w'),('model','型号',130,'w'),('brand','品牌 / 厂家',120,'w'),('category','类别',80,'center'),('unit','单位',70,'center'),('available','可用数量',95,'e'),('minimum','预警数量',95,'e'),('alert','提示',100,'center'),('note','备注',150,'w')])
        self.product_tree.bind('<Double-1>',lambda event: self.edit_product() if self.product_tree.identify_row(event.y) else None)

    def _log_view(self):
        bar=ttk.Frame(self.log_tab); bar.pack(fill='x',pady=(0,10))
        ttk.Label(bar,text='出入库与盘点记录',style='Heading.TLabel').pack(side='left',padx=(0,15))
        ttk.Label(bar,text='搜索').pack(side='left',padx=(0,6))
        self.log_search=tk.StringVar()
        self.log_search_entry=ttk.Entry(bar,textvariable=self.log_search,width=24)
        self.log_search_entry.pack(side='left',padx=(0,8))
        self.log_kind=tk.StringVar(value='全部类型')
        ttk.Combobox(bar,textvariable=self.log_kind,values=('全部类型','入库','出库','盘点调整'),state='readonly',width=12).pack(side='left')
        ttk.Button(bar,text='导出筛选结果',command=lambda: self.export_log(filtered=True)).pack(side='right')
        self.log_search.trace_add('write',lambda *_: self.debounce('log',self.reset_log))
        self.log_kind.trace_add('write',lambda *_: self.reset_log())
        ttk.Label(self.log_tab,text='按单号倒序，每页 100 条。新记录保留当时的商品资料；旧记录标注为“升级时资料”。',style='Muted.TLabel').pack(anchor='w',pady=(0,7))
        paging=ttk.Frame(self.log_tab); paging.pack(side='bottom',fill='x',pady=(9,0))
        self.page_label=tk.StringVar(value='暂无记录')
        ttk.Label(paging,textvariable=self.page_label,style='Muted.TLabel').pack(side='left')
        self.next_button=ttk.Button(paging,text='下一页 →',command=lambda: self.turn_page(1)); self.next_button.pack(side='right')
        self.prev_button=ttk.Button(paging,text='← 上一页',command=lambda: self.turn_page(-1)); self.prev_button.pack(side='right',padx=8)
        self.log_tree=make_table(self.log_tab,[('id','单号',65,'center'),('time','时间',150,'w'),('kind','类型',90,'center'),('reason','用途 / 原因',120,'w'),('sku','编码',100,'w'),('name','名称',150,'w'),('model','型号',110,'w'),('lot','批号',100,'w'),('location','位置',110,'w'),('delta','变动',85,'e'),('balance','变动后',85,'e'),('unit','单位',65,'center'),('person','操作人',80,'w'),('partner','对象',110,'w'),('note','备注',160,'w'),('origin','商品资料来源',150,'w')],sortable=False)

    def debounce(self,key,callback):
        if key in self.jobs:
            self.after_cancel(self.jobs.pop(key))
        def run():
            self.jobs.pop(key,None)
            try: callback()
            except Exception as exc: messagebox.showerror('刷新失败',error_text(exc),parent=self)
        self.jobs[key]=self.after(220,run)

    def focus_search(self,_event=None):
        tab=self.tabs.select()
        if tab==str(self.dashboard):
            self.dashboard.product_picker.focus_set()
            return 'break'
        entry=self.stock_search_entry if tab==str(self.stock_tab) else self.product_search_entry if tab==str(self.product_tab) else self.log_search_entry
        entry.focus_set(); entry.select_range(0,'end')
        return 'break'

    def ensure_open(self):
        if self.store is None:
            messagebox.showinfo('请先选择数据文件','请先点击“新建”或“打开数据”。',parent=self)
            return False
        return True

    def import_file(self):
        if self.ensure_open():
            return ImportWindow(self,make_table,replace_rows,write_csv,excel_text,error_text)

    def attach(self, store):
        old=self.store
        try:
            store.info(); store.positions(include_zero=True); store.products(); store.movements(limit=1)
            self.store=store
            self.log_page=0
            self.stock_scope={}
            self.dashboard.product.set('全部商品（统计记录数）')
            self.dashboard.location.set('全部位置')
            self.refresh()
        except Exception:
            self.store=old
            if store is not old: store.close()
            self.refresh()
            raise
        if old and old is not store:
            self.flush_auto_backup(old)
            old.close()
        self.feedback.set('已打开数据文件。切换电脑前请退出程序，并传递最新的完整文件。')

    def new_file(self):
        path=filedialog.asksaveasfilename(parent=self,title='新建库存数据文件',defaultextension='.sqlite',initialfile='库存数据.sqlite',filetypes=[('库存数据文件','*.sqlite'),('所有文件','*.*')])
        if not path: return
        try: store=Store.create(path); self.attach(store)
        except Exception as exc: messagebox.showerror('无法新建数据文件',error_text(exc),parent=self)

    def open_file(self):
        path=filedialog.askopenfilename(parent=self,title='打开库存数据文件',filetypes=[('库存数据文件','*.sqlite *.db'),('所有文件','*.*')])
        if not path: return
        try:
            store=Store(path).open(); self.attach(store)
            if store.migration_backup:
                messagebox.showinfo('数据文件已升级','升级前备份已保存：\n'+store.migration_backup+'\n\n现支持商品停用与删除保护，已有商品、库存和流水保留。升级后的文件请统一使用新版程序打开。',parent=self)
        except Exception as exc: messagebox.showerror('无法打开数据文件',error_text(exc),parent=self)

    def save_file(self):
        if not self.ensure_open(): return
        try:
            self.store.save()
        except Exception as exc:
            messagebox.showerror('保存未完成',error_text(exc),parent=self)
            return
        self.save_status.set('自动保存：已开启 · 手动保存：'+dt.datetime.now().strftime('%H:%M:%S'))
        self.feedback.set('已保存到当前文件：'+self.store.path)

    def save_as_file(self):
        if not self.ensure_open(): return
        current=Path(self.store.path)
        path=filedialog.asksaveasfilename(parent=self,title='另存为库存数据文件',
                defaultextension='.sqlite',initialdir=str(current.parent),
                initialfile=current.stem+'_副本.sqlite',confirmoverwrite=False,
                filetypes=[('库存数据文件','*.sqlite'),('SQLite 数据文件','*.db')])
        if not path: return
        try:
            saved_path=self.store.save_as(path)
        except Exception as exc:
            messagebox.showerror('另存为未完成',error_text(exc),parent=self)
            return
        if saved_path == self.store.path:
            self.save_status.set('自动保存：已开启 · 手动保存：'+dt.datetime.now().strftime('%H:%M:%S'))
            self.feedback.set('已保存到当前文件：'+self.store.path)
            return
        try:
            self.attach(Store(saved_path).open())
        except Exception as exc:
            self.current.set('当前数据文件：'+self.store.path)
            self.feedback.set('副本已保存，但未切换；仍在使用原文件：'+self.store.path)
            messagebox.showwarning('副本已保存，未切换文件',
                    '完整副本已保存：\n'+saved_path+'\n\n仍在使用原文件：\n'+self.store.path+
                    '\n\n未能切换的原因：'+error_text(exc),parent=self)
            return
        self.save_status.set('自动保存：已开启 · 另存为：'+dt.datetime.now().strftime('%H:%M:%S'))
        self.feedback.set('另存为完成。后续修改将保存到新文件：'+self.store.path)

    def safe_refresh(self):
        try:
            with self.store.read_timeout() if self.store else nullcontext():
                self.refresh()
        except Exception as exc:
            if is_database_busy(exc):
                self.feedback.set('数据文件暂时被占用，列表尚未更新；稍后按 F5 重试。')
            else:
                messagebox.showerror('刷新失败',error_text(exc),parent=self)
        else:
            self.feedback.set('已刷新 · '+dt.datetime.now().strftime('%H:%M:%S'))

    def refresh(self):
        self.update_backup_location()
        if self.store:
            # One ledger aggregation per refresh; typing filters these cached rows.
            self.stock_cache=self.store.positions(include_zero=True)
            self.product_cache=self.store.products()
            self.archived_ids=self.store.archived_product_ids()
            info=self.store.info()
            self._last_revision=(self.store.path,(info['file_id'],info.get('change_count','0'),info.get('change_token','')))
            self.current.set('当前数据文件：'+self.store.path)
            self.save_status.set('自动保存：已开启 · 最近保存：'+info.get('last_change','尚无修改'))
            self.schedule_auto_backup()
        else:
            self.stock_cache=[]; self.product_cache=[]; self.archived_ids=set()
        self.available={}
        today=dt.date.today().isoformat()
        soon=(dt.date.today()+dt.timedelta(days=30)).isoformat()
        expired=near=positive=0
        for row in self.stock_cache:
            if row['status']=='可用' and (not row['expiry'] or row['expiry']>=today):
                self.available[row['product_id']]=self.available.get(row['product_id'],0)+row['amount']
            if row['amount']>0:
                positive+=1
                if row['expiry']:
                    expired+=row['expiry']<today
                    near+=today<=row['expiry']<=soon
        active_products=[row for row in self.product_cache if row['id'] not in self.archived_ids]
        low=sum(self.is_low(row) for row in active_products)
        for key,value in [('products',len(active_products)),('positions',positive),('low',low),('expiry',f'{expired} / {near}')]:
            self.metrics[key].set(str(value) if self.store else '—')
        self.refresh_stock(); self.refresh_products(); self.refresh_log()
        if self.tabs.select()==str(self.dashboard):
            self.dashboard.refresh()
        else:
            self.dashboard.report=None

    def is_low(self,row):
        pid=row['product_id'] if 'product_id' in row.keys() else row['id']
        return row['min_milli']>0 and self.available.get(pid,0)<row['min_milli']

    def current_backup_directory(self):
        if self.backup_settings.load_error:return None
        if self.auto_backup.directory:return Path(self.auto_backup.directory)
        return self.auto_backup.directory_for(self.store.path) if self.store else None

    def update_backup_location(self):
        folder=self.current_backup_directory()
        self.backup_location.set(str(folder) if folder is not None else
                                 '位置设置无法读取，请重新选择' if self.backup_settings.load_error else
                                 '打开数据文件后，默认保存在该文件旁的“自动备份”文件夹')
        self.backup_open_button.configure(state='normal' if folder is not None else 'disabled')
        self.backup_default_button.configure(state='normal' if self.auto_backup.directory or self.backup_settings.load_error else 'disabled')

    def choose_backup_directory(self):
        folder=self.current_backup_directory()
        selected=filedialog.askdirectory(parent=self,title='选择自动备份保存位置',mustexist=True,
                                         initialdir=str(folder) if folder is not None else str(Path.home()))
        if selected:self.set_backup_directory(selected)

    def set_backup_directory(self,directory):
        if self._closing:return False
        resume=bool(self.backup_settings.load_error)
        try:
            if directory is not None and not Path(directory).is_dir():
                raise ValueError('请选择一个已存在的文件夹。')
            self.backup_settings.set_directory(directory)
        except Exception as exc:
            messagebox.showerror('无法保存备份位置',error_text(exc)+'\n备份位置未更改。',parent=self)
            return False
        self.auto_backup.directory=self.backup_settings.directory
        if resume:self.auto_backup_enabled.set(True)
        self.update_backup_location()
        self.feedback.set('备份位置已记住。新副本会保存在所选位置，之前的备份仍保留在原位置。')
        if self.auto_backup_enabled.get():
            if self._backup_task is not None:
                self._backup_task.cancel.set()
                if self._backup_task.path not in self._backup_queue:self._backup_queue.append(self._backup_task.path)
            for path in self._backup_errors:
                if path not in self._backup_queue:self._backup_queue.append(path)
            self.flush_auto_backup()
            self._start_backup()
            if not self.store:self.backup_status.set('位置已记住，打开数据文件后启用')
        else:
            self.backup_status.set('位置已记住；自动备份已关闭，确认操作仍立即保存')
        return True

    def open_backup_directory(self):
        folder=self.current_backup_directory()
        if folder is None:return
        try:
            if not folder.is_dir():
                raise ValueError('备份目录尚不存在或暂时无法访问，请检查位置或等待首次备份完成。')
            os.startfile(str(folder))
        except Exception as exc:
            messagebox.showerror('无法打开备份目录',error_text(exc),parent=self)

    def schedule_auto_backup(self):
        if self._closing or not self.store or not self.auto_backup_enabled.get():return
        # Refresh already read the revision. Timers must not query a locked file on the UI thread.
        if (self._last_revision and self._last_revision[0]==self.store.path and
                not self.auto_backup.matches_revision(self.store.path,self._last_revision[1])):
            self.backup_status.set('有更改，等待自动备份（最多 1 分钟）')
        if 'auto_backup' not in self.jobs:
            self.jobs['auto_backup']=self.after(3000,self.auto_backup_tick)

    def auto_backup_tick(self):
        self.jobs.pop('auto_backup',None)
        if self._closing or not self.store or not self.auto_backup_enabled.get():return
        self.flush_auto_backup()
        self.jobs['auto_backup']=self.after(60000,self.auto_backup_tick)

    def flush_auto_backup(self,store=None):
        target=store if store is not None else self.store
        if not target or not self.auto_backup_enabled.get():return
        if target.path not in self._backup_queue:self._backup_queue.append(target.path)
        self._start_backup()

    def _start_backup(self):
        if self._backup_task is None and self._backup_queue:
            path=self._backup_queue.pop(0)
            # Python's cyclic collector can run in any allocating thread. Keep
            # discarded Tk variables on the UI thread for their Tcl finalizers.
            self._backup_gc_enabled=gc.isenabled()
            gc.disable()
            try:
                self._backup_task=BackupTask(self.auto_backup,path)
            except Exception:
                self._restore_backup_gc()
                raise
            self.backup_status.set('正在自动备份…' if self.store and path==self.store.path else '正在备份上一个数据文件…')
        if self._backup_task is not None and 'backup_poll' not in self.jobs:
            self.jobs['backup_poll']=self.after(50,self._poll_backup)

    def _restore_backup_gc(self):
        enabled=self._backup_gc_enabled
        self._backup_gc_enabled=None
        if enabled:
            gc.enable()
            gc.collect()

    def _poll_backup(self):
        self.jobs.pop('backup_poll',None)
        task=self._backup_task
        if task is not None and task.done.is_set():
            task.thread.join()
            self._backup_task=None
            self._restore_backup_gc()
            if task.directory!=self.auto_backup.directory_for(task.path):
                if self.auto_backup_enabled.get() and task.path not in self._backup_queue:
                    self._backup_queue.append(task.path)
            elif isinstance(task.error,BackupCancelled):
                pass
            elif task.error is not None:
                self._backup_errors[task.path]=error_text(task.error)
                if self.auto_backup_enabled.get():
                    prefix='自动备份未完成：' if self.store and task.path==self.store.path else '旧文件自动备份未完成：'
                    self.backup_status.set(prefix+error_text(task.error))
            else:
                self._backup_errors.pop(task.path,None)
                if self.auto_backup_enabled.get() and self.store and task.path==self.store.path:
                    self.backup_status.set('自动备份成功：'+dt.datetime.now().strftime('%H:%M:%S')
                                           if task.result else '自动备份已是最新')
        self._start_backup()
        if self._closing and self._backup_task is None and not self._backup_queue:
            self._complete_close()

    def toggle_auto_backup(self):
        if self.auto_backup_enabled.get() and self.backup_settings.load_error:
            self.auto_backup_enabled.set(False)
            self.backup_status.set('自动备份已暂停，请重新选择位置')
            return
        if not self.auto_backup_enabled.get():
            if 'auto_backup' in self.jobs:self.after_cancel(self.jobs.pop('auto_backup'))
            self._backup_queue.clear()
            if self._backup_task is not None:self._backup_task.cancel.set()
            self.backup_status.set('自动备份已关闭；确认的库存操作仍会立即保存')
        else:
            self.schedule_auto_backup()

    def filtered_stock(self):
        text=self.search.get().strip().casefold()
        state=self.stock_status.get()
        today=dt.date.today().isoformat()
        soon=(dt.date.today()+dt.timedelta(days=30)).isoformat()
        result=[]
        for row in self.stock_cache:
            if self.stock_scope.get('product_id') is not None and row['product_id']!=self.stock_scope['product_id']: continue
            if self.stock_scope.get('position_id') is not None and row['id']!=self.stock_scope['position_id']: continue
            if not self.show_zero.get() and row['amount']==0: continue
            if text and text not in ' '.join(str(row[k]) for k in ('sku','name','model','location','lot')).casefold(): continue
            expired=bool(row['expiry'] and row['expiry']<today)
            if state=='可用' and (row['status']!='可用' or expired): continue
            if state in ('待检','损坏') and row['status']!=state: continue
            if state=='已过期' and not expired: continue
            if state=='30天内到期' and not (row['expiry'] and today<=row['expiry']<=soon): continue
            result.append(row)
        return result

    def refresh_stock(self):
        today=dt.date.today().isoformat()
        soon=(dt.date.today()+dt.timedelta(days=30)).isoformat()
        rows=[]; self.stock_by_id={}
        for index,row in enumerate(self.filtered_stock()):
            status=row['status']
            tag='stripe' if index%2 else ''
            if row['expiry'] and row['expiry']<today:
                status+=' / 已过期'; tag='expired'
            elif row['expiry'] and row['expiry']<=soon:
                status+=' / 即将到期'; tag='warning'
            elif row['status']!='可用': tag='pending'
            elif self.is_low(row): tag='warning'
            if row['amount']==0: tag='zero'
            self.stock_by_id[row['id']]=row
            rows.append((row['id'],(row['sku'],row['name'],row['model'],row['location'],row['lot'],row['expiry'],status,fmt_qty(row['amount']),row['unit']),(tag,)))
        replace_rows(self.stock_tree,rows)
        self.stock_summary.set(f'当前显示 {len(rows)} 条 / 全部 {len(self.stock_cache)} 条')
        if self.stock_scope:
            self.stock_summary.set(self.stock_summary.get()+' · 已定位，清除筛选可恢复全部')

    def clear_stock_filters(self):
        self.stock_scope={}
        self.search.set(''); self.stock_status.set(STOCK_FILTERS[0]); self.show_zero.set(False)
        self.refresh_stock()

    def on_tab_changed(self,_event=None):
        if self.tabs.select()==str(self.dashboard):
            self.dashboard.safe_refresh()

    def metric_action(self,key):
        if not self.ensure_open(): return
        if key=='products':
            self.product_search.set(''); self.only_low.set(False); self.show_archived.set(False)
            self.refresh_products(); self.tabs.select(self.product_tab)
        elif key=='low':
            self.product_search.set(''); self.only_low.set(True); self.show_archived.set(False)
            self.refresh_products(); self.tabs.select(self.product_tab)
        elif key=='positions':
            self.clear_stock_filters(); self.tabs.select(self.stock_tab)
        else:
            self.dashboard.product.set('全部商品（统计记录数）')
            self.dashboard.location.set('全部位置')
            self.tabs.select(self.dashboard); self.dashboard.safe_refresh()

    def selected_product_details(self):
        pid=self.selected(self.product_tree,'商品')
        if pid is not None: self.show_product_details(pid)

    def show_product_details(self,pid,position_id=None):
        if not self.ensure_open(): return
        product=self.store.product(pid)
        if product is None:
            messagebox.showinfo('商品不存在','请刷新列表后重试。',parent=self)
            return
        positions=[row for row in self.store.positions(include_zero=True) if row['product_id']==pid]
        summary=stock_summary([product],positions,pid)
        window=tk.Toplevel(self)
        window.title('商品详情 · '+product['sku'])
        window.transient(self)
        window.geometry(f'{min(960,self.winfo_screenwidth()-100)}x{min(620,self.winfo_screenheight()-140)}')
        body=ttk.Frame(window,padding=16); body.pack(fill='both',expand=True)
        state='  ·  已停用' if product['archived'] else ''
        ttk.Label(body,text=f"{product['sku']}  ·  {product['name']}"+state,style='Heading.TLabel',wraplength=840).pack(anchor='w')
        ttk.Label(body,text=f"型号：{product['model'] or '—'}    品牌：{product['brand'] or '—'}    类别：{product['category']}",wraplength=850).pack(anchor='w',pady=(7,4))
        ttk.Label(body,text=f"账面总量：{fmt_qty(summary['total'].get(pid,0))} {product['unit']}    可用未过期：{fmt_qty(summary['available'].get(pid,0))} {product['unit']}    预警线：{fmt_qty(product['min_milli'])} {product['unit']}").pack(anchor='w',pady=(0,8))
        buttons=ttk.Frame(body); buttons.pack(side='bottom',fill='x',pady=(10,0))
        def locate():
            self.clear_stock_filters()
            self.stock_scope=dict(product_id=pid,position_id=position_id)
            self.show_zero.set(True)
            self.refresh_stock(); self.tabs.select(self.stock_tab)
            window.destroy()
        ttk.Button(buttons,text='定位到库存明细',command=locate,style='Accent.TButton').pack(side='left')
        ttk.Button(buttons,text='关闭',command=window.destroy).pack(side='right')
        details=ttk.Notebook(body); details.pack(fill='both',expand=True)
        batches=ttk.Frame(details,padding=8); history=ttk.Frame(details,padding=8)
        details.add(batches,text='全部批次与位置'); details.add(history,text='最近 30 条操作')
        tree=make_table(batches,[('location','位置',125,'w'),('lot','批号',120,'w'),('expiry','有效期',110,'center'),('status','状态',140,'w'),('amount','账面数量',100,'e')])
        today=dt.date.today().isoformat()
        rows=[]
        for row in positions:
            expired=bool(row['expiry'] and row['expiry']<today)
            rows.append((row['id'],(row['location'],row['lot'],row['expiry'],row['status']+(' / 已过期' if expired else ''),fmt_qty(row['amount'])),('expired' if expired and row['amount']>0 else '',)))
        replace_rows(tree,rows)
        if position_id is not None and tree.exists(str(position_id)):
            tree.selection_set(str(position_id)); tree.see(str(position_id))
        log=make_table(history,[('id','单号',65,'center'),('time','时间',155,'w'),('kind','类型',85,'w'),('reason','用途',100,'w'),('delta','数量变动',100,'e'),('operator','操作人',90,'w'),('note','备注',150,'w')],sortable=False)
        recent=self.store.con.execute('''SELECT m.* FROM movements m JOIN positions s ON s.id=m.position_id
            WHERE s.product_id=? ORDER BY m.id DESC LIMIT 30''',(pid,)).fetchall()
        replace_rows(log,[(row['id'],(row['id'],row['created_at'],row['kind'],row['reason'],fmt_qty(row['delta_milli']),row['operator'],row['note']),()) for row in recent])
        window.bind('<Escape>',lambda _:window.destroy())
        window.grab_set()
        return window

    def export_analysis(self):
        if not self.ensure_open(): return
        try:
            self.dashboard.refresh()
            report=self.dashboard.report
            quantity=report['quantity_mode']
            headers=['日期','入库数量' if quantity else '入库记录数','出库数量' if quantity else '出库记录数',
                     '盘点净调整数量' if quantity else '盘点记录数','账面结存数量（含盘点调整）' if quantity else '结存不合计','单位']
            path=filedialog.asksaveasfilename(parent=self,title='导出当前范围的每日趋势',defaultextension='.csv',
                initialfile='库存趋势_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'.csv',filetypes=[('CSV 文件','*.csv')])
            if not path:return
            write_csv(path,headers,(row[:-1]+[excel_text(row[-1])] for row in report_csv_rows(report)))
            messagebox.showinfo('导出完成',f"已导出 {report['start']} 至 {report['end']} 的趋势数据：\n{path}",parent=self)
        except Exception as exc:
            messagebox.showerror('导出失败',error_text(exc),parent=self)

    def refresh_products(self):
        rows=[]; self.product_by_id={}
        text=self.product_search.get().strip().casefold()
        for row in self.product_cache:
            archived=row['id'] in self.archived_ids
            if archived and not self.show_archived.get(): continue
            low=not archived and self.is_low(row)
            if self.only_low.get() and not low: continue
            if text and text not in ' '.join(str(row[k]) for k in ('sku','name','model','brand','category','notes')).casefold(): continue
            self.product_by_id[row['id']]=row
            amount=self.available.get(row['id'],0)
            alert='已停用' if archived else '低于预警' if low else ''
            rows.append((row['id'],(row['sku'],row['name'],row['model'],row['brand'],row['category'],row['unit'],fmt_qty(amount),fmt_qty(row['min_milli']),alert,row['notes']),('zero' if archived else 'warning' if low else 'stripe' if len(rows)%2 else '',)))
        replace_rows(self.product_tree,rows)

    def log_filters(self):
        return self.log_search.get().strip(), '' if self.log_kind.get()=='全部类型' else self.log_kind.get()

    def refresh_log(self):
        search,kind=self.log_filters()
        total=self.store.movement_count(search,kind) if self.store else 0
        pages=max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)
        self.log_page=max(0,min(self.log_page,pages-1))
        source=self.store.movements(search,kind,PAGE_SIZE,self.log_page*PAGE_SIZE) if self.store else []
        rows=[]
        for index,row in enumerate(source):
            d=fmt_qty(row['delta_milli']); d=('+'+d if row['delta_milli']>0 else d)
            rows.append((row['id'],(row['id'],row['created_at'],row['kind'],row['reason'],row['sku'],row['name'],row['model'],row['lot'],row['location'],d,fmt_qty(row['balance_milli']),row['unit'],row['operator'],row['counterparty'],row['note'],'升级时资料' if row['snapshot_origin']=='legacy' else '发生时快照'),('stripe' if index%2 else '',)))
        replace_rows(self.log_tree,rows)
        self.page_label.set(f'共 {total} 条记录 · 第 {self.log_page+1} / {pages} 页 · 每页 {PAGE_SIZE} 条')
        self.prev_button.configure(state='normal' if self.log_page else 'disabled')
        self.next_button.configure(state='normal' if self.log_page+1<pages else 'disabled')

    def reset_log(self):
        self.log_page=0
        self.refresh_log()

    def turn_page(self,direction):
        self.log_page+=direction
        self.refresh_log()
        self.log_tree.yview_moveto(0)

    def selected(self,tree,what):
        if not self.ensure_open(): return None
        items=tree.selection()
        if not items:
            messagebox.showinfo('请选择',f'请先选中一条{what}。',parent=self); return None
        return int(items[0])

    def add_product(self):
        if not self.ensure_open(): return
        self.product_dialog(None)

    def edit_product(self):
        pid=self.selected(self.product_tree,'商品')
        if pid is not None: self.product_dialog(pid)

    def delete_product(self):
        pid=self.selected(self.product_tree,'商品')
        if pid is None:return
        store=self.store
        try:
            info=store.product_removal_info(pid)
            if info['has_stock']:
                raise ValueError('商品仍有库存，不能删除或停用。请先核对并通过正常出库、退货等流程处理库存。')
            if info['product']['archived']:
                raise ValueError('商品已经停用；如需继续使用，请点击“恢复使用”。')
        except ValueError as exc:
            messagebox.showinfo('无法删除 / 停用',str(exc),parent=self);return
        revision=store.revision(); product=info['product']
        archive=info['action']=='archive'
        title='停用商品' if archive else '删除商品'
        text=(f"{product['sku']} · {product['name']}\n\n"+
              ('此商品有历史流水，确认后停用并从默认商品列表隐藏，历史记录保留；可勾选“显示已停用商品”后恢复。'
               if archive else '此商品没有库存流水，确认后彻底删除商品档案。需要撤销时，可使用本次操作前备份。')+
              '\n操作前将自动备份当前数据文件。')
        fields=[('operator','操作人 *',self.last_operator,None),('reason','操作原因 *','商品不再使用' if archive else '录入错误',None)]
        def submit(values):
            if self.store is not store:raise ValueError('数据文件已切换，请重新确认。')
            result=store.remove_product(pid,values['operator'],values['reason'],revision,info['action'])
            if self.stock_scope.get('product_id')==pid:self.stock_scope={}
            return result
        dialog=Dialog(self,title,fields,submit,text)
        dialog.error_title='操作未完成'
        dialog.save_button.configure(text='确认停用' if archive else '确认删除',style='Danger.TButton')
        return dialog

    def restore_product(self):
        pid=self.selected(self.product_tree,'已停用商品')
        if pid is None:return
        store=self.store; product=store.product(pid)
        if product is None or not product['archived']:
            messagebox.showinfo('无需恢复','请选择已停用的商品。可先勾选“显示已停用商品”。',parent=self);return
        revision=store.revision()
        fields=[('operator','操作人 *',self.last_operator,None),('reason','恢复原因 *','恢复业务使用',None)]
        def submit(values):
            if self.store is not store:raise ValueError('数据文件已切换，请重新确认。')
            return store.restore_product(pid,values['operator'],values['reason'],revision)
        dialog=Dialog(self,'恢复商品',fields,submit,f"{product['sku']} · {product['name']}\n确认后重新显示于在用商品列表，可继续登记库存操作。操作前会自动备份。")
        dialog.error_title='无法恢复'
        dialog.save_button.configure(text='确认恢复')
        return dialog

    def product_dialog(self,pid):
        store=self.store
        row=store.product(pid) if pid is not None else None
        if pid is not None and row is None:
            messagebox.showinfo('商品不存在','请刷新商品列表后重新选择。',parent=self);return
        if row and row['archived']:
            messagebox.showinfo('商品已停用','请先点击“恢复使用”，再修改商品资料。',parent=self);return
        def get(key,default=''): return row[key] if row else default
        categories=['产品','样品','备件','其他']
        if row and row['category'] not in categories: categories.append(row['category'])
        fields=[('sku','商品编码 *',get('sku'),None),('name','商品名称 *',get('name'),None),('model','规格 / 型号',get('model'),None),('brand','品牌 / 厂家',get('brand'),None),('category','类别 *',get('category','产品'),categories),('unit','基础单位 *',get('unit','件'),None),('minimum','预警数量',fmt_qty(get('min_milli',0)),None),('notes','备注',get('notes'),None),('operator','操作人 *','',None)]
        expected=dict(row) if row is not None else None
        def save(v):
            if self.store is not store:raise ValueError('数据文件已切换，请关闭编辑窗口后重新操作。')
            store.save_product(v,v['operator'],pid,expected_product=expected)
        fields=[(key,label,self.last_operator if key=='operator' else default,options) for key,label,default,options in fields]
        Dialog(self,'新增商品' if pid is None else '修改商品',fields,save,'带 * 的项目为必填。可用数量低于预警数量时，在商品列表中显示提示。')

    def receive(self):
        if not self.ensure_open(): return
        products=self.store.products(include_archived=False)
        if not products:
            messagebox.showinfo('先添加商品','请先到“商品资料”中新增商品或恢复已停用商品。',parent=self)
            self.show_archived.set(True); self.refresh_products(); self.tabs.select(self.product_tab); return
        choices=['%s  |  %s  |  %s  [#%s]' % (p['sku'],p['name'],p['model'],p['id']) for p in products]
        ids={label:p['id'] for label,p in zip(choices,products)}
        fields=[('product','商品 *',choices[0],choices),('location','仓库 / 位置 *','主仓',None),('lot','批号（没有可留空）','',None),('expiry','有效期 YYYY-MM-DD','',None),('status','状态 *','可用',list(STATUSES)),('qty','入库数量 *','',None),('reason','入库用途 *','采购入库',['采购入库','期初盘点','客户退货','样品归还','其他入库']),('counterparty','供应商 / 来源','',None),('operator','操作人 *','',None),('note','备注','',None)]
        def save(v):
            self.store.receipt(ids[v['product']],v['location'],v['lot'],v['expiry'],v['status'],v['qty'],v['reason'],v['operator'],v['counterparty'],v['note'])
        fields=[(key,label,self.last_operator if key=='operator' else default,options) for key,label,default,options in fields]
        Dialog(self,'登记入库',fields,save,'期初数量也可以通过“期初盘点”用途录入。数量最多支持 3 位小数。')

    def issue(self):
        posid=self.selected(self.stock_tree,'库存记录')
        if posid is None: return
        p=self.store.position(posid)
        fields=[('qty','出库数量 *','',None),('reason','出库用途 *','销售发货',['销售发货','样品赠送','样品借出','备件领用','报废','其他出库']),('counterparty','客户 / 领用人','',None),('operator','操作人 *','',None),('note','备注','',None)]
        help_text='%s · %s · %s\n批号：%s   状态：%s   当前数量：%s %s' % (p['sku'],p['name'],p['location'],p['lot'] or '无',p['status'],fmt_qty(p['amount']),p['unit'])
        def save(v): self.store.issue(posid,v['qty'],v['reason'],v['operator'],v['counterparty'],v['note'])
        fields=[(key,label,self.last_operator if key=='operator' else default,options) for key,label,default,options in fields]
        Dialog(self,'登记出库',fields,save,help_text)

    def count(self):
        posid=self.selected(self.stock_tree,'库存记录')
        if posid is None: return
        p=self.store.position(posid)
        fields=[('qty','实际盘点数量 *','',None),('reason','盘点原因 *','定期盘点',None),('operator','操作人 *','',None),('note','差异说明','',None)]
        help_text='%s · %s · %s\n批号：%s   当前账面数量：%s %s' % (p['sku'],p['name'],p['location'],p['lot'] or '无',fmt_qty(p['amount']),p['unit'])
        def save(v): self.store.count(posid,v['qty'],v['reason'],v['operator'],v['note'],expected_amount=p['amount'])
        fields=[(key,label,self.last_operator if key=='operator' else default,options) for key,label,default,options in fields]
        Dialog(self,'登记盘点',fields,save,help_text)

    def export_stock(self):
        if not self.ensure_open(): return
        path=filedialog.asksaveasfilename(parent=self,title='导出全部库存（包含零库存）',defaultextension='.csv',initialfile='库存明细_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'.csv',filetypes=[('CSV 文件','*.csv')])
        if not path: return
        try:
            rows=self.store.positions(include_zero=True)
            write_csv(path,['商品编码','商品名称','规格型号','仓库位置','批号','有效期','状态','数量','单位'],
                ([excel_text(r[k]) for k in ('sku','name','model','location','lot','expiry','status')]+[fmt_qty(r['amount']),excel_text(r['unit'])] for r in rows))
            messagebox.showinfo('导出完成',f'已导出全部 {len(rows)} 条库存（含零库存）：\n'+path+'\n\nCSV 用于查看和分析，不替代数据备份。',parent=self)
        except Exception as exc: messagebox.showerror('导出失败',error_text(exc),parent=self)

    def export_log(self,filtered=False):
        if not self.ensure_open(): return
        title='导出筛选结果（所有匹配页）' if filtered else '导出全部操作记录'
        path=filedialog.asksaveasfilename(parent=self,title=title,defaultextension='.csv',initialfile='出入库记录_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'.csv',filetypes=[('CSV 文件','*.csv')])
        if not path: return
        try:
            search,kind=self.log_filters() if filtered else ('','')
            records=self.store.iter_movements(search,kind)
            try:
                rows=([r['id']]+[excel_text(r[k]) for k in ('created_at','kind','reason','sku','name','model','location','lot','expiry','status')]+[fmt_qty(r['delta_milli']),fmt_qty(r['balance_milli'])]+[excel_text(r[k]) for k in ('unit','operator','counterparty','note')]+['升级时资料' if r['snapshot_origin']=='legacy' else '发生时快照'] for r in records)
                write_csv(path,['单号','时间','类型','用途','编码','名称','规格型号','位置','批号','有效期','状态','数量变动','变动后数量','单位','操作人','对象','备注','商品资料来源'],rows)
            finally:
                records.close()
            messagebox.showinfo('导出完成',title+'已保存：\n'+path,parent=self)
        except Exception as exc: messagebox.showerror('导出失败',error_text(exc),parent=self)

    def on_close(self):
        if self._closing or self._closed:return
        self._closing=True
        for job in self.jobs.values(): self.after_cancel(job)
        self.jobs.clear()
        if self.auto_backup_enabled.get():
            self.flush_auto_backup()
        else:
            self._backup_queue.clear()
            if self._backup_task is not None:self._backup_task.cancel.set()
        if self._backup_task is not None or self._backup_queue:
            window=self._close_window=tk.Toplevel(self)
            window.title('正在完成备份'); window.transient(self); window.resizable(False,False)
            body=ttk.Frame(window,padding=24); body.pack(fill='both',expand=True)
            ttk.Label(body,text='正在完成自动备份…',style='Heading.TLabel').pack(anchor='w')
            ttk.Label(body,text='已确认的操作已写入数据文件。备份完成后将退出。',
                      style='Muted.TLabel',wraplength=430).pack(anchor='w',pady=(10,18))
            ttk.Button(body,text='返回软件',command=self._cancel_close).pack(anchor='e')
            window.protocol('WM_DELETE_WINDOW',self._cancel_close)
            window.bind('<Escape>',lambda _:self._cancel_close())
            window.grab_set()
            self._start_backup()
        else:
            self._complete_close()

    def _dismiss_close_window(self):
        if self._close_window is not None:
            self._close_window.grab_release()
            self._close_window.destroy()
            self._close_window=None

    def _cancel_close(self):
        self._dismiss_close_window()
        self._closing=False
        self.feedback.set('已返回软件。已确认的操作保存在当前文件中。')
        self.schedule_auto_backup()

    def _complete_close(self):
        self._dismiss_close_window()
        if self.auto_backup_enabled.get() and self._backup_errors:
            details='\n\n'.join(path+'\n'+reason for path,reason in self._backup_errors.items())
            leave=messagebox.askyesno('自动备份未完成',
                    '已确认的操作已写入各自的数据文件，但以下文件的最新自动备份未完成：\n\n'+details+
                    '\n\n是否仍然退出？\n选“否”返回软件，处理占用或保存位置后可重新尝试。',
                    default=messagebox.NO,parent=self)
            if not leave:
                self._cancel_close()
                return
        for job in self.jobs.values():self.after_cancel(job)
        self.jobs.clear()
        if self.store: self.store.close()
        self._closed=True
        self.destroy()


def main():
    parser=argparse.ArgumentParser(description='离线库存管理')
    parser.add_argument('--data',help='启动时打开指定库存数据文件')
    parser.add_argument('--ui-smoke',action='store_true')
    parser.add_argument('--smoke-data')
    parser.add_argument('--settings-file',help=argparse.SUPPRESS)
    parser.add_argument('--smoke-import',help=argparse.SUPPRESS)
    parser.add_argument('--smoke-import-mode',choices=('商品资料','期初库存'),default='商品资料',help=argparse.SUPPRESS)
    args=parser.parse_args()
    path=args.data or args.smoke_data
    if args.smoke_import and not (args.ui_smoke and path):
        parser.error('--smoke-import requires --ui-smoke and a test data file')
    app=App(settings=BackupSettings(args.settings_file or default_settings_path()))
    if args.ui_smoke:app.withdraw()
    if path:
        try: app.attach(Store(path).open())
        except Exception as exc:
            if args.ui_smoke:
                app.destroy()
                raise
            messagebox.showerror('无法打开数据文件',error_text(exc),parent=app)
    if args.ui_smoke:
        if path:
            if args.smoke_import:
                from inventory_import import read_import_file,preview_import,apply_import
                source=read_import_file(args.smoke_import)
                plan=preview_import(app.store,source,args.smoke_import_mode)
                apply_import(app.store,plan,'自动验证（虚构数据）')
                app.refresh()
            app.update_idletasks()
            if len(app.stock_tree.get_children()) != len(app.filtered_stock()):
                raise RuntimeError('库存表未正确加载示例数据。')
            if app.dashboard.report is None:
                raise RuntimeError('库存看板未正确加载数据。')
        app.after(500,app.on_close)
    app.mainloop()


if __name__=='__main__': main()
