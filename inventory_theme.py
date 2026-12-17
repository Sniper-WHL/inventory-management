"""Shared native Tk styling and lightweight, keyboard-accessible summary cards."""
import tkinter as tk
from tkinter import ttk
from pathlib import Path

FONT = 'Microsoft YaHei UI'
BG = '#F3F6FB'
SURFACE = '#FFFFFF'
NAVY = '#142C46'
TEXT = '#263B52'
MUTED = '#718198'
LINE = '#E2E9F2'
BLUE = '#2869E8'
BLUE_LIGHT = '#EDF3FF'
TEAL = '#14857A'
AMBER = '#B67A1F'
RED = '#BE505F'


def apply_theme(root):
    style=ttk.Style(root)
    if 'clam' in style.theme_names():
        style.theme_use('clam')
    style.configure('.',font=(FONT,10),background=SURFACE,foreground=TEXT)
    style.configure('TFrame',background=SURFACE)
    style.configure('App.TFrame',background=BG)
    style.configure('TLabel',background=SURFACE,foreground=TEXT)
    style.configure('Muted.TLabel',background=SURFACE,foreground=MUTED,font=(FONT,9))
    style.configure('PageMuted.TLabel',background=BG,foreground=MUTED,font=(FONT,9))
    style.configure('Save.TLabel',background=BG,foreground=TEAL,font=(FONT,9))
    style.configure('Heading.TLabel',font=(FONT,12,'bold'),background=SURFACE,foreground=NAVY)
    style.configure('DialogTitle.TLabel',font=(FONT,16,'bold'),background=SURFACE,foreground=NAVY)
    # A solid one-pixel border replaces the old raised, double-edged buttons.
    style.layout('TButton',[('Button.border',{'sticky':'nswe','border':'1','children':[
        ('Button.padding',{'sticky':'nswe','children':[('Button.label',{'sticky':'nswe'})]})]})])
    style.configure('TButton',padding=(12,6),background=SURFACE,foreground=TEXT,
                    borderwidth=1,bordercolor=LINE,lightcolor=SURFACE,darkcolor=SURFACE,relief='flat')
    style.map('TButton',background=[('disabled','#F2F5F9'),('pressed','#E1EBFB'),('active',BLUE_LIGHT)],
              foreground=[('disabled','#A0ADBD')],
              bordercolor=[('disabled',LINE),('focus',BLUE),('active','#B8CEF6')],
              lightcolor=[('pressed','#E1EBFB'),('active',BLUE_LIGHT)],
              darkcolor=[('pressed','#E1EBFB'),('active',BLUE_LIGHT)])
    for name,color,hover in [('Accent',BLUE,'#205ACC'),('Danger',RED,'#A64251')]:
        style.configure(name+'.TButton',background=color,foreground=SURFACE,bordercolor=color,
                        lightcolor=color,darkcolor=color,padding=(14,6),font=(FONT,10,'bold'))
        style.map(name+'.TButton',background=[('disabled','#B5C3D6'),('pressed',hover),('active',hover)],
                  foreground=[('disabled','#EDF2F8'),('!disabled',SURFACE)],
                  bordercolor=[('focus','#94B6FF'),('!focus',color)],
                  lightcolor=[('active',hover),('!active',color)],darkcolor=[('active',hover),('!active',color)])
    style.configure('Header.TButton',font=(FONT,9),padding=(10,7),background=NAVY,foreground='#E0E8F5',
                    bordercolor='#39516C',lightcolor=NAVY,darkcolor=NAVY)
    style.map('Header.TButton',background=[('pressed','#264766'),('active','#203F5D')],
              foreground=[('!disabled','#FFFFFF')],bordercolor=[('focus','#9CBDFF'),('active','#6081A5')],
              lightcolor=[('active','#203F5D'),('!active',NAVY)],darkcolor=[('active','#203F5D'),('!active',NAVY)])
    style.configure('HeaderAccent.TButton',font=(FONT,9,'bold'),padding=(12,7),
                    background=BLUE,foreground=SURFACE,bordercolor=BLUE,lightcolor=BLUE,darkcolor=BLUE)
    style.map('HeaderAccent.TButton',background=[('pressed','#205ACC'),('active','#397BF4')],
              foreground=[('!disabled',SURFACE)],bordercolor=[('focus','#B0CAFF'),('!focus',BLUE)],
              lightcolor=[('active','#397BF4'),('!active',BLUE)],darkcolor=[('active','#397BF4'),('!active',BLUE)])
    style.configure('Quiet.TButton',background=SURFACE,foreground=BLUE,bordercolor=SURFACE,
                    lightcolor=SURFACE,darkcolor=SURFACE,padding=(10,5),font=(FONT,9))
    style.configure('SoftDanger.TButton',foreground=RED,background='#FCF0F2',bordercolor='#F0D5DA',
                    lightcolor='#FCF0F2',darkcolor='#FCF0F2')
    style.map('SoftDanger.TButton',background=[('active','#F8E0E5')],foreground=[('!disabled',RED)])
    style.configure('TEntry',padding=(8,5),fieldbackground=SURFACE,bordercolor=LINE,
                    lightcolor=SURFACE,darkcolor=SURFACE,insertcolor=TEXT)
    style.map('TEntry',bordercolor=[('focus',BLUE)],lightcolor=[('focus',BLUE)],darkcolor=[('focus',BLUE)])
    style.configure('TCombobox',padding=(7,4),fieldbackground=SURFACE,background=SURFACE,
                    bordercolor=LINE,lightcolor=SURFACE,darkcolor=SURFACE,arrowcolor=MUTED,arrowsize=12)
    style.map('TCombobox',fieldbackground=[('readonly',SURFACE)],background=[('readonly',SURFACE)],
              bordercolor=[('focus',BLUE),('active','#B8CEF6')],foreground=[('readonly',TEXT)],
              selectbackground=[('readonly',BLUE_LIGHT)],selectforeground=[('readonly',TEXT)])
    style.configure('TCheckbutton',background=SURFACE,font=(FONT,9),padding=(1,3),indicatorbackground=SURFACE)
    style.map('TCheckbutton',background=[('active',SURFACE)],foreground=[('active',BLUE)])
    style.configure('Page.TCheckbutton',background=BG)
    style.map('Page.TCheckbutton',background=[('active',BG),('!active',BG)])
    style.configure('TNotebook',background=BG,borderwidth=0,bordercolor=BG,lightcolor=BG,darkcolor=BG,tabmargins=(0,0,0,0))
    style.configure('TNotebook.Tab',padding=(18,7),font=(FONT,10),borderwidth=0,
                    background=BG,lightcolor=BG,darkcolor=BG,bordercolor=BG)
    style.map('TNotebook.Tab',background=[('selected',BLUE),('active','#E5EDFA'),('!selected',BG)],
              foreground=[('selected',SURFACE),('!selected','#61758D')],
              padding=[('selected',(22,9,22,9)),('!selected',(18,7,18,7))],
              lightcolor=[('selected',BLUE),('!selected',BG)],darkcolor=[('selected',BLUE),('!selected',BG)],
              bordercolor=[('selected',BLUE),('!selected',BG)],
              font=[('selected',(FONT,10,'bold')),('!selected',(FONT,10))])
    style.configure('Chart.TNotebook',background=SURFACE,bordercolor=LINE,lightcolor=LINE,darkcolor=LINE)
    style.configure('Chart.TNotebook.Tab',padding=(12,5),font=(FONT,9))
    style.map('Chart.TNotebook.Tab',background=[('selected',BLUE_LIGHT),('!selected',SURFACE)],
              foreground=[('selected',BLUE),('!selected',MUTED)],
              padding=[('selected',(14,6)),('!selected',(12,5))],
              lightcolor=[('selected',BLUE_LIGHT),('!selected',SURFACE)],
              darkcolor=[('selected',BLUE_LIGHT),('!selected',SURFACE)],
              bordercolor=[('selected',BLUE_LIGHT),('!selected',SURFACE)],
              font=[('selected',(FONT,9,'bold')),('!selected',(FONT,9))])
    style.configure('Treeview',background=SURFACE,fieldbackground=SURFACE,foreground=TEXT,
                    rowheight=32,borderwidth=0,bordercolor=LINE,lightcolor=SURFACE,darkcolor=SURFACE)
    style.configure('Treeview.Heading',font=(FONT,9,'bold'),background='#EEF3FA',foreground='#526780',
                    borderwidth=0,bordercolor='#EEF3FA',lightcolor='#EEF3FA',darkcolor='#EEF3FA',relief='flat',padding=(7,6))
    style.map('Treeview.Heading',background=[('active','#E4ECF8')])
    style.map('Treeview',background=[('selected','#DFEBFF')],foreground=[('selected','#194789')])
    for orient,sticky in [('Vertical','ns'),('Horizontal','ew')]:
        name=orient+'.TScrollbar'
        style.layout(name,[(orient+'.Scrollbar.trough',{'sticky':'nswe','children':[
            (orient+'.Scrollbar.thumb',{'expand':'1','sticky':'nswe'})]})])
        style.configure(name,background='#C9D4E3',troughcolor='#F2F5FA',bordercolor='#F2F5FA',
                        lightcolor='#C9D4E3',darkcolor='#C9D4E3',borderwidth=0,width=11,arrowsize=11)
        style.map(name,background=[('active','#9CACBF')],lightcolor=[('active','#9CACBF')],darkcolor=[('active','#9CACBF')])
    root.option_add('*TCombobox*Listbox.font',(FONT,10))
    root.option_add('*TCombobox*Listbox.background',SURFACE)
    root.option_add('*TCombobox*Listbox.selectBackground',BLUE_LIGHT)
    root.option_add('*TCombobox*Listbox.selectForeground',TEXT)
    icon=Path(__file__).resolve().parent/'assets'/'inventory_icon.png'
    if icon.is_file():
        root.brand_icon=tk.PhotoImage(master=root,file=str(icon))
        root.iconphoto(True,root.brand_icon)


def rounded_rect(canvas,x1,y1,x2,y2,radius,**kwargs):
    radius=min(radius,(x2-x1)/2,(y2-y1)/2)
    return canvas.create_polygon(x1+radius,y1,x2-radius,y1,x2,y1,x2,y1+radius,
        x2,y2-radius,x2,y2,x2-radius,y2,x1+radius,y2,x1,y2,x1,y2-radius,
        x1,y1+radius,x1,y1,smooth=True,splinesteps=16,**kwargs)


class MetricCard(tk.Canvas):
    def __init__(self,parent,variable,title,hint,kind,color,tint,command):
        super().__init__(parent,width=180,height=72,background=BG,highlightthickness=0,
                         takefocus=True,cursor='hand2')
        self.variable,self.title,self.hint=variable,title,hint
        self.kind,self.color,self.tint,self.command=kind,color,tint,command
        self.compact=True
        self.hover=False
        self.bind('<Configure>',self.draw)
        self.bind('<Enter>',lambda event:self.set_hover(True))
        self.bind('<Leave>',lambda event:self.set_hover(False))
        self.bind('<FocusIn>',self.draw); self.bind('<FocusOut>',self.draw)
        self.bind('<Button-1>',self.activate)
        self.bind('<Return>',self.activate); self.bind('<space>',self.activate)
        self._trace=variable.trace_add('write',self.draw)
        self.bind('<Destroy>',self.cleanup,add='+')

    def cleanup(self,event):
        if event.widget is self:
            self.variable.trace_remove('write',self._trace)

    def activate(self,event=None):
        self.focus_set()
        self.command()
        return 'break'

    def set_hover(self,value):
        self.hover=value; self.draw()

    def set_compact(self,compact):
        self.compact=compact
        self.configure(height=72 if compact else 98)
        self.draw()

    def draw(self,*_):
        self.delete('all')
        w,h=self.winfo_width(),self.winfo_height()
        if w<10:return
        border=BLUE if self.focus_get() is self else '#B9CEF0' if self.hover else LINE
        rounded_rect(self,1,2,w-2,h-2,12,fill=SURFACE,outline=border,width=1)
        rounded_rect(self,14,17,48,51,9,fill=self.tint,outline='')
        self.draw_icon(21,24)
        self.create_text(60,23,text=self.title,anchor='w',fill=MUTED,font=(FONT,9))
        self.create_text(60,48,text=self.variable.get(),anchor='w',fill=self.color,font=(FONT,19,'bold'))
        self.create_text(w-17,38,text='›',fill='#A0AEC0',font=(FONT,16))
        if not self.compact:
            self.create_text(16,80,text=self.hint,anchor='w',fill=MUTED,font=(FONT,9))

    def draw_icon(self,x,y):
        color=self.color
        if self.kind=='products':
            self.create_polygon(x+10,y,x+20,y+5,x+10,y+10,x,y+5,fill='',outline=color,width=1.4)
            self.create_line(x,y+5,x,y+15,x+10,y+20,x+20,y+15,x+20,y+5,fill=color,width=1.4)
            self.create_line(x+10,y+10,x+10,y+20,fill=color,width=1.4)
        elif self.kind=='positions':
            for offset in (0,7,14):
                self.create_rectangle(x,y+offset,x+4,y+offset+4,fill=color,outline='')
                self.create_line(x+8,y+offset+2,x+20,y+offset+2,fill=color,width=1.7)
        elif self.kind=='low':
            self.create_polygon(x+10,y,x+21,y+19,x-1,y+19,fill='',outline=color,width=1.5)
            self.create_line(x+10,y+6,x+10,y+12,fill=color,width=2)
            self.create_oval(x+9,y+15,x+11,y+17,fill=color,outline='')
        else:
            self.create_oval(x,y,x+20,y+20,outline=color,width=1.5)
            self.create_line(x+10,y+4,x+10,y+10,x+15,y+13,fill=color,width=1.7)
