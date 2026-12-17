"""Windows tray loop. Send events to Tk; never call Tk from a tray thread."""
import logging
from pathlib import Path
import threading


class SystemTray:
    def __init__(self,title,events):
        self.title=title;self.events=events;self.icon=None
        self.closed=threading.Event()
        self.thread=threading.Thread(target=self._run,name='InventoryTray',daemon=True)

    def start(self):self.thread.start()

    def _run(self):
        failed=False
        try:
            import pystray
            from PIL import Image
            with Image.open(Path(__file__).resolve().parent/'assets'/'inventory_icon.png') as original:
                picture=original.convert('RGBA')
            def send(action):
                def handle(icon,item):
                    if not self.closed.is_set():self.events.put((action,self,''))
                return handle
            self.icon=pystray.Icon('InventoryManagement',picture,self.title,pystray.Menu(
                pystray.MenuItem('显示主机窗口',send('show'),default=True),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem('退出程序',send('exit'))))
            def setup(icon):
                try:
                    if self.closed.is_set():icon.stop();return
                    icon.visible=True
                    self.events.put(('ready',self,''))
                except Exception as exc:
                    logging.exception('Could not create tray icon')
                    self.events.put(('error',self,str(exc)));icon.stop()
            self.icon.run(setup=setup)
        except Exception as exc:
            failed=True;logging.exception('System tray failed')
            if not self.closed.is_set():self.events.put(('error',self,str(exc)))
        finally:
            if not self.closed.is_set() and not failed:self.events.put(('stopped',self,''))

    def set_title(self,title):
        if self.icon and self.title!=title:
            self.icon.title=title;self.title=title

    def close(self):
        self.closed.set()
        if self.icon:self.icon.stop()
        if self.thread.is_alive() and threading.current_thread() is not self.thread:self.thread.join(timeout=2)
