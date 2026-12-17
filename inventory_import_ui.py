"""Local file import preview; nothing is written until the user confirms valid rows."""
import datetime as dt
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

from inventory_import import (PRODUCTS, OPENING, MODES, TEMPLATES, read_import_file,
                              preview_import, apply_import, import_file_sheets)


class ImportWindow(tk.Toplevel):
    def __init__(self,app,make_table,replace_rows,write_csv,excel_text,error_text):
        super().__init__(app)
        self.app,self.replace_rows=app,replace_rows
        self.write_csv,self.excel_text,self.error_text=write_csv,excel_text,error_text
        self.store=app.store
        self.plan=None; self.busy=False
        self.title('导入 Excel / CSV')
        self.transient(app)
        width=min(1100,self.winfo_screenwidth()-80)
        height=min(740,self.winfo_screenheight()-130)
        x=max(0,min(app.winfo_rootx()+40,self.winfo_screenwidth()-width-20))
        y=max(0,min(app.winfo_rooty()+20,self.winfo_screenheight()-height-70))
        self.geometry(f'{width}x{height}+{x}+{y}')
        self.minsize(min(850,width),min(560,height))
        self.mode=tk.StringVar(value=PRODUCTS)
        self.path=tk.StringVar()
        self.sheet=tk.StringVar()
        self.update_existing=tk.BooleanVar(value=False)
        self.operator=tk.StringVar(value=app.last_operator)
        self.summary=tk.StringVar(value='选择类型和文件，预览后再确认导入。第一行必须是列名。')
        body=ttk.Frame(self,padding=16); body.pack(fill='both',expand=True)
        ttk.Label(body,text='批量导入',style='DialogTitle.TLabel').pack(anchor='w')
        ttk.Label(body,text='商品资料：默认跳过已有编码；期初库存：只录入新的库存明细，不覆盖已有流水。',
                  style='Muted.TLabel',wraplength=1000).pack(anchor='w',pady=(6,10))
        options=ttk.Frame(body); options.pack(fill='x',pady=(0,8))
        ttk.Label(options,text='导入类型').pack(side='left',padx=(0,8))
        ttk.Combobox(options,textvariable=self.mode,values=MODES,state='readonly',width=15).pack(side='left',padx=(0,16))
        self.update_check=ttk.Checkbutton(options,text='更新同编码商品（空白可选字段保留旧值）',variable=self.update_existing)
        self.update_check.pack(side='left')
        ttk.Button(options,text='保存本类型 CSV 模板',command=self.save_template).pack(side='right')
        filebar=ttk.Frame(body); filebar.pack(fill='x',pady=(0,8))
        ttk.Label(filebar,text='来源文件').pack(side='left',padx=(0,8))
        ttk.Entry(filebar,textvariable=self.path,state='readonly').pack(side='left',fill='x',expand=True,padx=(0,8))
        ttk.Button(filebar,text='选择 Excel / CSV',command=self.choose_file).pack(side='right')
        settings=ttk.Frame(body); settings.pack(fill='x',pady=(0,8))
        ttk.Label(settings,text='工作表').pack(side='left',padx=(0,8))
        self.sheet_picker=ttk.Combobox(settings,textvariable=self.sheet,state='readonly',width=23)
        self.sheet_picker.pack(side='left',padx=(0,16))
        ttk.Label(settings,text='操作人 *').pack(side='left',padx=(0,8))
        ttk.Entry(settings,textvariable=self.operator,width=18).pack(side='left',padx=(0,16))
        ttk.Button(settings,text='读取并预览',command=self.preview,style='Accent.TButton').pack(side='left')
        ttk.Button(settings,text='导出错误清单',command=self.export_errors).pack(side='right')
        ttk.Label(body,textvariable=self.summary,wraplength=1000,style='Muted.TLabel').pack(anchor='w',pady=(0,8))
        footer=ttk.Frame(body); footer.pack(side='bottom',fill='x',pady=(10,0))
        self.import_button=ttk.Button(footer,text='确认导入',command=self.commit,state='disabled',style='Accent.TButton')
        self.import_button.pack(side='right')
        ttk.Button(footer,text='关闭',command=self.close).pack(side='right',padx=8)
        ttk.Label(footer,text='先备份再整批写入；任意错误会阻止导入。预览只显示前 300 行。',style='Muted.TLabel').pack(side='left')
        self.tree=make_table(body,[('line','源行',65,'center'),('action','处理方式',130,'w'),('sku','商品编码',110,'w'),
            ('name','名称',140,'w'),('location','位置',120,'w'),('lot','批号',90,'w'),('qty','数量',85,'e'),('note','校验结果',320,'w')],sortable=False)
        self.tree.tag_configure('error',background='#FDE9E7')
        self.tree.tag_configure('skip',foreground='#8794A1')
        self.mode.trace_add('write',self.options_changed)
        self.update_existing.trace_add('write',self.options_changed)
        self.sheet.trace_add('write',self.options_changed)
        self.protocol('WM_DELETE_WINDOW',self.close)
        self.bind('<Escape>',lambda _:self.close())
        self.grab_set()

    def close(self):
        if not self.busy:self.destroy()

    def options_changed(self,*_):
        self.plan=None
        self.import_button.configure(state='disabled',text='确认导入')
        self.replace_rows(self.tree,[])
        self.update_check.configure(state='normal' if self.mode.get()==PRODUCTS else 'disabled')
        if self.mode.get()==OPENING and self.update_existing.get():self.update_existing.set(False)
        self.summary.set('设置已改变，请点击“读取并预览”。')

    def choose_file(self):
        path=filedialog.askopenfilename(parent=self,title='选择导入文件',filetypes=[('Excel 或 CSV','*.xlsx *.csv'),('所有文件','*.*')])
        if not path:return
        self.options_changed()
        self.path.set(path)
        try:
            sheets=import_file_sheets(path)
            self.sheet_picker.configure(values=sheets)
            self.sheet.set(self.mode.get() if self.mode.get() in sheets else sheets[0])
            self.preview()
        except Exception as exc:
            self.summary.set('所选文件无法读取，请重新选择。')
            messagebox.showerror('无法读取文件',self.error_text(exc),parent=self)

    def preview(self):
        if self.busy:return
        self.plan=None
        self.import_button.configure(state='disabled')
        try:
            if self.app.store is not self.store:raise ValueError('数据文件已切换，请重新打开导入窗口。')
            if not self.path.get():raise ValueError('请先选择 Excel 或 CSV 文件。')
            self.configure(cursor='watch'); self.summary.set('正在读取和校验，请稍候……'); self.update_idletasks()
            source=read_import_file(self.path.get(),self.sheet.get() or None)
            self.plan=preview_import(self.store,source,self.mode.get(),self.update_existing.get())
            rows=[]
            for index,row in enumerate(self.plan.rows[:300]):
                value=row.values
                rows.append((index,(row.number,row.action,value.get('sku',''),value.get('name',''),value.get('location',''),
                    value.get('lot',''),value.get('qty',''),'；'.join(row.errors) or '校验通过'),
                    ('error' if row.errors else 'skip' if row.action.startswith('跳过') else 'stripe' if index%2 else '',)))
            self.replace_rows(self.tree,rows)
            text=f'共 {len(self.plan.rows)} 行 · 待写入 {self.plan.write_count} 行 · 跳过 {self.plan.skip_count} 行 · 错误 {self.plan.error_count} 行。'
            if self.plan.problems:text+=' '+' '.join(self.plan.problems)
            elif self.plan.error_count:text+=' 请修改源文件，再重新预览；可导出完整错误清单。'
            elif not self.plan.write_count:text+=' 无需写入。'
            self.summary.set(text)
            self.import_button.configure(state='normal' if self.plan.can_import else 'disabled',text=f'确认导入 {self.plan.write_count} 行')
        except Exception as exc:
            self.replace_rows(self.tree,[])
            self.summary.set('读取或校验失败，请检查文件。')
            messagebox.showerror('无法预览',self.error_text(exc),parent=self)
        finally:self.configure(cursor='')

    def commit(self):
        if self.busy or self.plan is None:return
        self.busy=True
        self.import_button.configure(state='disabled')
        try:
            if self.app.store is not self.store:raise ValueError('数据文件已切换，请重新打开导入窗口。')
            result=apply_import(self.store,self.plan,self.operator.get())
        except Exception as exc:
            self.summary.set('导入未完成，请核对提示并重新预览。')
            messagebox.showerror('导入失败',self.error_text(exc),parent=self)
            self.plan=None; self.busy=False
            return
        self.plan=None
        self.app.last_operator=self.operator.get().strip()
        self.busy=False
        self.destroy()
        try:
            self.app.refresh()
            self.app.feedback.set(f"导入成功：{result['imported']} 行 · 已自动备份")
        except Exception as exc:
            messagebox.showwarning('数据已导入','数据已写入，但列表刷新失败。请按 F5 刷新，不要重复导入。\n'+self.error_text(exc),parent=self.app)
        messagebox.showinfo('导入完成',f"已写入 {result['imported']} 行，跳过 {result['skipped']} 行。\n\n导入前备份：\n{result['backup']}",parent=self.app)

    def save_template(self):
        path=filedialog.asksaveasfilename(parent=self,title='保存空白导入模板',defaultextension='.csv',
            initialfile=self.mode.get()+'_导入模板.csv',filetypes=[('CSV 文件','*.csv')])
        if not path:return
        try:
            self.write_csv(path,TEMPLATES[self.mode.get()],[])
            messagebox.showinfo('模板已保存','模板为空白表头，请从第二行填写。编码和批号有前导零时，请在 Excel 中按文本填写。\n\n'+path,parent=self)
        except Exception as exc:messagebox.showerror('无法保存模板',self.error_text(exc),parent=self)

    def export_errors(self):
        if self.plan is None:
            messagebox.showinfo('请先预览','请先读取并预览文件。',parent=self);return
        records=[]
        for problem in self.plan.problems:records.append(['文件','','',problem])
        records += [[row.number,row.values.get('sku',''),row.values.get('name',''),'；'.join(row.errors)]
                    for row in self.plan.rows if row.errors]
        if not records:
            messagebox.showinfo('没有错误','当前预览没有校验错误。',parent=self);return
        path=filedialog.asksaveasfilename(parent=self,title='导出完整错误清单',defaultextension='.csv',
            initialfile='导入错误_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'.csv',filetypes=[('CSV 文件','*.csv')])
        if path:
            try:
                self.write_csv(path,['源行','商品编码','商品名称','错误说明'],([self.excel_text(value) for value in row] for row in records))
                messagebox.showinfo('已导出','错误清单已保存：\n'+path,parent=self)
            except Exception as exc:messagebox.showerror('导出失败',self.error_text(exc),parent=self)
