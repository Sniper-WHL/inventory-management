"""Run Tk regression tests off screen without modal prompts or keyboard grabs."""
import argparse
import gc
import re
import sys
import time
import tkinter as tk
from contextlib import ExitStack
from tkinter import commondialog, messagebox
import unittest
from unittest.mock import patch


def main():
    parser=argparse.ArgumentParser(description='运行库存测试；默认不显示测试窗口，不抢键盘焦点。')
    parser.add_argument('tests',nargs='*',help='可选的测试模块或用例名称，留空执行全部')
    parser.add_argument('--visible',action='store_true',help='在专门的人工测试时显示窗口')
    args=parser.parse_args()
    unexpected=[]
    original_geometry=tk.Wm.wm_geometry

    def offscreen_geometry(self,geometry=None):
        if geometry is None:return original_geometry(self)
        size=re.match(r'^\d+x\d+',str(geometry))
        return original_geometry(self,(size.group() if size else '')+'+30000+30000')

    def offscreen_init(original):
        def initialize(self,*values,**options):
            original(self,*values,**options)
            original_geometry(self,'+30000+30000')
            self.wm_attributes('-toolwindow',True)
        return initialize

    def record_dialog(title=None,message=None,_icon=None,_type=None,**options):
        if _icon!='info' or _type!='ok':
            unexpected.append(f'未预期的提示框：{title}: {message}')
        return {'yesno':'no','yesnocancel':'cancel','okcancel':'cancel',
                'retrycancel':'cancel'}.get(_type,'ok')

    def record_callback_exception(self,exc_type,value,tb):
        import traceback
        unexpected.append('Tk 回调异常：'+''.join(traceback.format_exception(exc_type,value,tb)))

    def record_unraisable(error):
        unexpected.append('对象清理异常：'+str(error.exc_value))

    class TimedResult(unittest.TextTestResult):
        def startTest(self,test):
            self.started=time.monotonic()
            super().startTest(test)

        def stopTest(self,test):
            gc.collect()
            super().stopTest(test)
            if self.showAll:self.stream.writeln(f'  耗时 {time.monotonic()-self.started:.3f}s')

    with ExitStack() as stack:
        if not args.visible:
            stack.enter_context(patch.object(tk.Tk,'__init__',offscreen_init(tk.Tk.__init__)))
            stack.enter_context(patch.object(tk.Toplevel,'__init__',offscreen_init(tk.Toplevel.__init__)))
            for name in ('wm_geometry','geometry'):
                stack.enter_context(patch.object(tk.Wm,name,offscreen_geometry))
            for name in ('grab_set','grab_set_global','focus_set','focus_force'):
                stack.enter_context(patch.object(tk.Misc,name,lambda self:None))
            stack.enter_context(patch.object(messagebox,'_show',record_dialog))
            stack.enter_context(patch.object(commondialog.Dialog,'show',
                               side_effect=AssertionError('测试遗漏了文件对话框的模拟，已阻止弹窗。')))
            stack.enter_context(patch.object(tk.Tk,'report_callback_exception',record_callback_exception))
            stack.enter_context(patch.object(sys,'unraisablehook',record_unraisable))
        suite=(unittest.defaultTestLoader.loadTestsFromNames(args.tests) if args.tests else
               unittest.defaultTestLoader.discover('.',pattern='test_*.py'))
        result=unittest.TextTestRunner(verbosity=2,resultclass=TimedResult).run(suite)
    for issue in unexpected:print(issue,file=sys.stderr)
    if unexpected:print(f'检查失败：发现 {len(unexpected)} 个未处理的提示或界面异常。',file=sys.stderr)
    return 0 if result.wasSuccessful() and not unexpected else 1


if __name__=='__main__':
    raise SystemExit(main())
