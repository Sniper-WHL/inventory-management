"""Small native Tk charts and a read-only dashboard; no network or chart runtime."""
from __future__ import annotations

import tkinter as tk
from contextlib import nullcontext
from tkinter import ttk
from tkinter import font as tkfont

from inventory_db import fmt_qty, is_database_busy
from inventory_reports import activity_report, stock_summary
from inventory_theme import FONT,SURFACE,TEXT,MUTED,LINE,BLUE,BLUE_LIGHT,TEAL,AMBER,RED

COLORS = (BLUE, AMBER, TEAL, RED, '#8092AD', '#8D75B7')


class ReportChart(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, background=SURFACE, highlightthickness=0,height=120,width=300)
        self.mode, self.data, self.quantity, self.unit = 'bars', [], False, '条'
        self.bind('<Configure>', lambda _: self.draw())

    def set_data(self, mode, data, quantity=False, unit='条'):
        self.mode, self.data, self.quantity, self.unit = mode, data, quantity, unit
        self.draw()

    def label(self, value):
        return fmt_qty(value) if self.quantity else str(int(value))

    def draw(self):
        self.delete('all')
        width, height = self.winfo_width(), self.winfo_height()
        if width < 80 or height < 80:
            return
        font = (FONT, 9)
        text_font = tkfont.Font(self,font=font)
        measure = text_font.measure
        if not self.data:
            for offset,bar_height in ((-18,12),(0,23),(18,17)):
                self.create_line(width/2+offset,height/2-10,width/2+offset,height/2-10-bar_height,
                                 width=8,capstyle='round',fill='#DBE6F6')
            self.create_text(width/2, height/2+18, text='暂无可展示数据', fill=MUTED, font=font)
            return
        if self.mode == 'bars':
            self.create_text(10,12,text='单位：'+self.unit,anchor='w',font=font,fill='#718097')
            maximum = max((row[1] for row in self.data), default=0) or 1
            rows = self.data
            left = min(max(measure(row[0]) for row in rows)+16, width*.4)
            right = max(measure(self.label(row[1])) for row in rows)+20
            plot = max(20, width-left-right-15)
            for index, (label, value) in enumerate(rows):
                y = 28+(index+.5)*(height-42)/len(rows)
                while len(label)>1 and measure(label)>left-16:
                    label=label[:-2]+'…'
                self.create_text(10, y, text=label, anchor='w', fill='#26394B', font=font)
                self.create_line(left+4,y,left+plot-4,y,width=8,capstyle='round',fill='#F0F4FA')
                if value:
                    end=left+plot*value/maximum
                    self.create_line(left+4,y,max(left+4,end-4),y,width=8,capstyle='round',fill=COLORS[index%len(COLORS)])
                self.create_text(width-10, y, text=self.label(value), anchor='e', fill='#26394B', font=font)
            return
        keys = [('inbound','入库'),('outbound','出库'),('balance','账面结存')] if self.quantity else [('inbound','入库'),('outbound','出库'),('adjustment','盘点')]
        legend_x = 14
        for index, (_, label) in enumerate(keys):
            self.create_line(legend_x, 15, legend_x+16, 15, fill=COLORS[index], width=2)
            self.create_text(legend_x+21, 15, text=label, anchor='w', font=font, fill='#26394B')
            legend_x += 96
        self.create_text(10, 36, text=self.unit, anchor='w', font=font, fill='#718097')
        maximum = max((row[key] or 0 for row in self.data for key,_ in keys), default=0) or (1000 if self.quantity else 1)
        right, top, bottom = width-25, 52, height-28
        # Select labels by their actual pixel separation, including rounded ticks.
        gap=text_font.metrics('linespace')+6
        candidates=sorted({maximum*i//4 for i in range(5)})
        tick_values=[0]
        for value in candidates[1:-1]:
            if ((bottom-top)*(value-tick_values[-1])/maximum >= gap and
                    (bottom-top)*(maximum-value)/maximum >= gap):
                tick_values.append(value)
        if bottom-top >= gap:
            tick_values.append(maximum)
        left = max(58, max(measure(self.label(value)) for value in tick_values)+18)
        if right-left < 30 or bottom-top < 20:
            return
        for value in sorted(set(tick_values)):
            y = bottom-(bottom-top)*value/maximum
            self.create_line(left,y,right,y,fill='#E8EDF3')
            self.create_text(left-8,y,text=self.label(value),anchor='e',font=font,fill='#61758A')
        for index in sorted({0,(len(self.data)-1)//2,len(self.data)-1}):
            x=left+(right-left)*index/max(1,len(self.data)-1)
            self.create_text(x,height-12,text=self.data[index]['day'][5:],font=font,fill='#61758A')
        for series,(key,_) in enumerate(keys):
            points=[]
            for index,row in enumerate(self.data):
                x=left+(right-left)*index/max(1,len(self.data)-1)
                y=bottom-(bottom-top)*(row[key] or 0)/maximum
                points.extend((x,y))
            if len(points)>=4:
                self.create_line(*points,fill=COLORS[series],width=2.3,joinstyle='round')
                x,y=points[-2:]
                self.create_oval(x-2.6,y-2.6,x+2.6,y+2.6,fill=COLORS[series],outline=SURFACE,width=1)


class InventoryDashboard(ttk.Frame):
    def __init__(self, parent, app, make_table, replace_rows):
        super().__init__(parent, padding=12)
        self.app, self.replace_rows = app, replace_rows
        self.report = None
        self.summary = None
        self.attention_by_id = {}
        self.product_ids = {'全部商品（统计记录数）': None}
        self.product = tk.StringVar(value='全部商品（统计记录数）')
        self.location = tk.StringVar(value='全部位置')
        self.location_values={'全部位置':''}
        self.days = tk.StringVar(value='30 天')
        self.message = tk.StringVar(value='打开数据文件后，可查看趋势、用途、效期及待处理事项。')
        # Keep the table's requested height. When the window is short, scroll
        # the page instead of allowing pack to squeeze the last child to zero.
        self.rowconfigure(0,weight=1)
        self.columnconfigure(0,weight=1)
        self.viewport=tk.Canvas(self,background=SURFACE,highlightthickness=0,
                                width=1,height=1,yscrollincrement=20)
        self.viewport.grid(row=0,column=0,sticky='nsew')
        self.page_scrollbar=ttk.Scrollbar(self,orient='vertical',command=self.viewport.yview)
        self.page_scrollbar.grid(row=0,column=1,sticky='ns',padx=(5,0))
        self.viewport.configure(yscrollcommand=self.page_scrollbar.set)
        self.content=ttk.Frame(self.viewport)
        self.content.columnconfigure(0,weight=1)
        self.content.rowconfigure(2,weight=1)
        self.content.rowconfigure(4,weight=2)
        self._content_window=self.viewport.create_window(0,0,window=self.content,anchor='nw')
        self._resize_job=None
        self.viewport.bind('<Configure>',self.resize_content)
        self.content.bind('<Configure>',self.resize_content)
        controls = ttk.Frame(self.content)
        controls.grid(row=0,column=0,sticky='ew',pady=(0,6))
        ttk.Label(controls,text='商品').pack(side='left',padx=(0,5))
        self.product_picker = ttk.Combobox(controls,textvariable=self.product,state='readonly',width=31)
        self.product_picker.pack(side='left',padx=(0,10))
        ttk.Label(controls,text='位置').pack(side='left',padx=(0,5))
        self.location_picker = ttk.Combobox(controls,textvariable=self.location,state='readonly',width=16)
        self.location_picker.pack(side='left',padx=(0,10))
        ttk.Combobox(controls,textvariable=self.days,values=('7 天','30 天','90 天'),state='readonly',width=7).pack(side='left')
        ttk.Button(controls,text='刷新分析',command=self.safe_refresh).pack(side='left',padx=8)
        ttk.Button(controls,text='导出趋势 CSV',command=app.export_analysis,style='Quiet.TButton').pack(side='right')
        for widget in (self.product_picker,self.location_picker):
            widget.bind('<<ComboboxSelected>>',lambda _: self.safe_refresh())
        for widget in controls.winfo_children():
            if isinstance(widget,ttk.Combobox) and widget not in (self.product_picker,self.location_picker):
                widget.bind('<<ComboboxSelected>>',lambda _: self.safe_refresh())
        self.message_label=ttk.Label(self.content,textvariable=self.message,style='Muted.TLabel',wraplength=1100)
        self.message_label.grid(row=1,column=0,sticky='ew',pady=(0,6))
        charts=self.chart_section=ttk.Frame(self.content)
        charts.grid(row=2,column=0,sticky='nsew')
        charts.rowconfigure(0,weight=1)
        charts.columnconfigure(0,weight=3)
        charts.columnconfigure(1,weight=2)
        left=tk.Frame(charts,bg=SURFACE,highlightbackground=LINE,highlightthickness=1)
        left.grid(row=0,column=0,sticky='nsew',padx=(0,12))
        self.trend_title=tk.StringVar(value='出入库记录趋势')
        ttk.Label(left,textvariable=self.trend_title,style='Heading.TLabel').pack(anchor='w',padx=12,pady=(8,2))
        self.trend=ReportChart(left); self.trend.pack(fill='both',expand=True,padx=6,pady=(0,6))
        right=ttk.Notebook(charts,style='Chart.TNotebook'); right.grid(row=0,column=1,sticky='nsew')
        purpose=ttk.Frame(right,padding=4); expiry=ttk.Frame(right,padding=4)
        right.add(purpose,text='出库用途'); right.add(expiry,text='当前效期分布')
        self.purpose=ReportChart(purpose); self.purpose.pack(fill='both',expand=True)
        self.expiry=ReportChart(expiry); self.expiry.pack(fill='both',expand=True)
        bar=ttk.Frame(self.content); bar.grid(row=3,column=0,sticky='ew',pady=(8,5))
        ttk.Label(bar,text='待处理事项',style='Heading.TLabel').pack(side='left')
        self.charts_visible=True
        self.chart_toggle=ttk.Button(bar,text='收起图表',command=self.toggle_charts,style='Quiet.TButton')
        self.chart_toggle.pack(side='right',padx=(12,0))
        self.attention_hint=ttk.Label(bar,text='双击查看商品及批次；按当前库存提醒。',style='Muted.TLabel')
        self.attention_hint.pack(side='left',padx=12)
        table_area=ttk.Frame(self.content)
        table_area.grid(row=4,column=0,sticky='nsew')
        self.attention_tree=make_table(table_area,[('type','事项',100,'w'),('sku','商品编码',110,'w'),('name','商品名称',150,'w'),('location','位置',120,'w'),('lot','批号',100,'w'),('note','说明',350,'w')],sortable=False)
        self.attention_tree.configure(height=4)
        self.attention_tree.bind('<Double-1>',self.open_attention)
        # Scope wheel handling to this page; table/combobox wheel behavior
        # stays native and other tabs and data-entry dialogs are unaffected.
        self._wheel_tag='DashboardScroll:'+str(self)
        self.bind_class(self._wheel_tag,'<MouseWheel>',self.scroll_page)
        self.install_scroll_bindings(self)
        self.bind('<Destroy>',self.clear_scroll_bindings,add='+')
        self.message.trace_add('write',lambda *_:self.schedule_content_resize())

    def schedule_content_resize(self):
        if self._resize_job is not None:
            self.after_cancel(self._resize_job)
        def resize():
            self._resize_job=None
            self.resize_content()
        self._resize_job=self.after_idle(resize)

    def resize_content(self,event=None):
        width=max(1,self.viewport.winfo_width())
        self.viewport.itemconfigure(self._content_window,width=width)
        self.message_label.configure(wraplength=max(100,width-4))
        height=max(self.content.winfo_reqheight(),self.viewport.winfo_height())
        self.viewport.itemconfigure(self._content_window,height=height)
        self.viewport.configure(scrollregion=(0,0,width,height))
        if height<=self.viewport.winfo_height():
            self.viewport.yview_moveto(0)

    def install_scroll_bindings(self,widget):
        if widget.winfo_class() not in ('Treeview','TCombobox','TScrollbar'):
            widget.bindtags((self._wheel_tag,)+widget.bindtags())
        for child in widget.winfo_children():
            self.install_scroll_bindings(child)

    def scroll_page(self,event):
        if event.delta:
            units=-int(event.delta/120) or (-1 if event.delta>0 else 1)
            self.viewport.yview_scroll(units*3,'units')
        return 'break'

    def clear_scroll_bindings(self,event):
        if event.widget is self:
            if self._resize_job is not None:
                self.after_cancel(self._resize_job)
            self.unbind_class(self._wheel_tag,'<MouseWheel>')

    def toggle_charts(self):
        self.charts_visible=not self.charts_visible
        if self.charts_visible:
            self.chart_section.grid()
        else:
            self.chart_section.grid_remove()
        self.content.rowconfigure(2,weight=1 if self.charts_visible else 0)
        self.chart_toggle.configure(text='收起图表' if self.charts_visible else '展开图表')
        self.schedule_content_resize()

    def update_choices(self):
        selected=self.product_ids.get(self.product.get())
        self.product_ids={'全部商品（统计记录数）':None}
        for row in self.app.product_cache:
            state=' · 已停用' if row['id'] in self.app.archived_ids else ''
            self.product_ids[f"{row['sku']} | {row['name']} [#{row['id']}]"+state]=row['id']
        self.product_picker.configure(values=list(self.product_ids))
        self.product.set(next((key for key,value in self.product_ids.items() if value==selected),'全部商品（统计记录数）'))
        selected_location=self.location_values.get(self.location.get(),'')
        self.location_values={'全部位置':''}
        for location in sorted({row['location'] for row in self.app.stock_cache}):
            label=location
            while label in self.location_values:
                label+=' [库位]'
            self.location_values[label]=location
        self.location_picker.configure(values=list(self.location_values))
        self.location.set(next((key for key,value in self.location_values.items() if value==selected_location),'全部位置'))
        if self.location.get() not in self.location_values:
            self.location.set('全部位置')

    def safe_refresh(self):
        try:
            with self.app.store.read_timeout() if self.app.store else nullcontext():
                self.refresh()
        except Exception as exc:
            if is_database_busy(exc):
                self.message.set('数据文件暂时被占用，图表和待处理事项尚未更新；稍后点击“刷新分析”重试。')
            else:
                from tkinter import messagebox
                messagebox.showerror('分析刷新失败',str(exc),parent=self.app)

    def refresh(self):
        self.update_choices()
        self.report=None
        if not self.app.store:
            self.summary=None
            self.message.set('请先新建或打开库存数据文件。')
            for chart in (self.trend,self.purpose,self.expiry): chart.set_data('bars',[])
            self.replace_rows(self.attention_tree,[])
            return
        pid=self.product_ids[self.product.get()]
        location=self.location_values.get(self.location.get(),'')
        report=activity_report(self.app.store,int(self.days.get().split()[0]),pid,location)
        active=[row for row in self.app.product_cache if row['id'] not in self.app.archived_ids]
        summary=stock_summary(active,self.app.stock_cache,pid,location)
        self.report,self.summary=report,summary
        mode=f"数量（{report['unit']}）" if report['quantity_mode'] else '记录数（条），不同商品数量不混加'
        scope='所选商品' if pid is not None else '全部商品'
        self.message.set(f"{report['start']} 至 {report['end']} · {scope} · {mode} · 按录入日期统计；账面结存含盘点调整。")
        self.trend_title.set('单品出入库与账面结存' if pid is not None else '出入库记录趋势')
        self.trend.set_data('line',report['series'],report['quantity_mode'],report['unit'])
        purposes=sorted(report['purposes'],key=lambda row:row['value'],reverse=True)
        bars=[(row['reason'],row['value']) for row in purposes[:5]]
        if len(purposes)>5:
            bars.append(('其余用途合计',sum(row['value'] for row in purposes[5:])))
        self.purpose.set_data('bars',bars,report['quantity_mode'],report['unit'])
        self.expiry.set_data('bars',list(summary['expiry'].items()),False,'条库存明细')
        rows=[]; self.attention_by_id={}
        for index,item in enumerate(summary['attention']):
            self.attention_by_id[str(index)]=item
            rows.append((index,(item['type'],item['sku'],item['name'],item['location'],item['lot'],item['detail']),('expired' if item['type']=='已过期' else 'warning',)))
        self.replace_rows(self.attention_tree,rows)

    def open_attention(self,event=None):
        if event is not None and not self.attention_tree.identify_row(event.y):
            return
        selected=self.attention_tree.selection()
        if selected:
            item=self.attention_by_id.get(selected[0])
            if item:
                self.app.show_product_details(item['product_id'],item['position_id'])
