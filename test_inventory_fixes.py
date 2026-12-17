"""Regression scenarios for the five defects found in the v1.0.0 audit."""
import csv
import gc
import sqlite3
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from inventory_app import App, Dialog
from inventory_db import Store, BackupCancelled, fmt_qty
from inventory_import import PRODUCTS, TEMPLATES, read_import_file, preview_import, apply_import
from test_helpers import close_app, pump_until, wait_for_backups


def product_values(row, **changes):
    values=dict(row)
    values['minimum']=fmt_qty(values.pop('min_milli'))
    values.update(changes)
    return values


class DataFixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.folder=Path(self.tmp.name)
        self.path=self.folder/'虚构修复测试.sqlite'
        self.store=Store.create(self.path)
        self.pid=self.store.save_product(dict(sku='FIX-001',name='原名称',brand='原品牌',
                                            category='产品',unit='件',minimum='2'),'虚构测试')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()


class DataFixTests(DataFixture):
    def malformed_csv(self, body):
        path=self.folder/'错误引号.csv'
        path.write_text(','.join(['商品编码','商品名称','型号','品牌','类别','基础单位','低库存提醒数量','备注'])+'\n'+body,encoding='utf-8-sig')
        before=self.store.revision()
        with self.assertRaisesRegex(ValueError,'CSV 结构'):
            read_import_file(path)
        self.assertEqual(self.store.revision(),before)
        self.assertEqual(len(self.store.products()),1)

    def test_unclosed_csv_quote_cannot_swallow_the_next_product(self):
        self.malformed_csv('A,甲,,,产品,件,0,"未闭合备注\nB,乙,,,产品,件,0,正常备注\n')

    def test_csv_characters_after_closing_quote_are_rejected(self):
        self.malformed_csv('A,甲,,,产品,件,0,"备注"多余字符\nB,乙,,,产品,件,0,正常备注\n')

    def test_valid_csv_multiline_escaped_quotes_and_delimiters_remain_importable(self):
        notes='第一行,含逗号\n第二行说"测试"'
        for index,delimiter in enumerate((',', ';', '\t')):
            with self.subTest(delimiter=delimiter):
                path=self.folder/f'合法多行{index}.csv'
                with path.open('w',encoding='utf-8-sig',newline='') as output:
                    writer=csv.writer(output,delimiter=delimiter)
                    writer.writerow(['商品编码','商品名称','型号','品牌','类别','基础单位','低库存提醒数量','备注'])
                    writer.writerow([f'CSV-{index}-A','甲','','','产品','件','0',notes])
                    writer.writerow([f'CSV-{index}-B','乙','','','产品','件','0','下一件商品'])
                plan=preview_import(self.store,read_import_file(path),PRODUCTS)
                self.assertTrue(plan.can_import)
                self.assertEqual(plan.write_count,2)
                result=apply_import(self.store,plan,'虚构测试')
                self.assertEqual(result['imported'],2)
                product=next(row for row in self.store.products() if row['sku']==f'CSV-{index}-A')
                self.assertEqual(product['notes'],notes)

    def test_stale_product_edit_is_rejected_without_audit_or_revision_changes(self):
        expected=dict(self.store.product(self.pid))
        other=Store(self.path).open()
        try:
            other.save_product(product_values(expected,name='另一窗口改名'),'另一用户',self.pid)
            revision=self.store.revision()
            history=self.store.con.execute('SELECT COUNT(*) FROM master_history').fetchone()[0]
            with self.assertRaisesRegex(ValueError,'已被其他窗口修改'):
                self.store.save_product(product_values(expected,brand='本窗口品牌'),'本用户',
                                        self.pid,expected_product=expected)
            current=self.store.product(self.pid)
            self.assertEqual(current['name'],'另一窗口改名')
            self.assertEqual(current['brand'],'原品牌')
            self.assertEqual(self.store.revision(),revision)
            self.assertEqual(self.store.con.execute('SELECT COUNT(*) FROM master_history').fetchone()[0],history)
        finally:
            other.close()

    def test_unrelated_stock_or_product_changes_do_not_block_a_valid_edit(self):
        expected=dict(self.store.product(self.pid))
        other=Store(self.path).open()
        try:
            other.receipt(self.pid,'虚构仓库','','','可用','3','采购入库','另一用户')
            other.save_product(dict(sku='OTHER',name='另一个商品',category='产品',unit='件'),'另一用户')
            self.store.save_product(product_values(expected,brand='本窗口品牌'),'本用户',
                                    self.pid,expected_product=expected)
            self.assertEqual(self.store.product(self.pid)['brand'],'本窗口品牌')
            self.assertEqual(self.store.positions()[0]['amount'],3000)
        finally:
            other.close()

    def test_backup_lock_times_out_removes_partial_and_can_retry(self):
        target=self.folder/'超时备份.sqlite'
        revision=self.store.revision()
        original_timeout=self.store.con.execute('PRAGMA busy_timeout').fetchone()[0]
        locker=sqlite3.connect(self.path,isolation_level=None)
        try:
            locker.execute('BEGIN EXCLUSIVE')
            started=time.monotonic()
            with self.assertRaisesRegex(TimeoutError,'备份等待超时'):
                self.store.backup(target,timeout=0.2)
            self.assertLess(time.monotonic()-started,1.5)
            self.assertFalse(target.exists())
            self.assertFalse(Path(str(target)+'-journal').exists())
            self.assertEqual(self.store.con.execute('PRAGMA busy_timeout').fetchone()[0],original_timeout)
        finally:
            locker.rollback(); locker.close()
        self.assertEqual(self.store.revision(),revision)
        self.store.backup(target)
        copy=Store(target).open()
        try:
            self.assertEqual(copy.revision(),revision)
            self.assertEqual(copy.product(self.pid)['name'],'原名称')
        finally:
            copy.close()

    def test_backup_can_be_cancelled_while_database_is_locked(self):
        target=self.folder/'取消备份.sqlite'
        cancel=threading.Event()
        locker=sqlite3.connect(self.path,isolation_level=None)
        timer=threading.Timer(0.15,cancel.set)
        try:
            locker.execute('BEGIN EXCLUSIVE')
            timer.start()
            started=time.monotonic()
            with self.assertRaises(BackupCancelled):
                self.store.backup(target,timeout=3,cancel_event=cancel)
            self.assertLess(time.monotonic()-started,1.5)
            self.assertFalse(target.exists())
        finally:
            timer.cancel(); timer.join()
            locker.rollback(); locker.close()


class UiFixture(DataFixture):
    def setUp(self):
        super().setUp()
        self.app=App()
        self.app.withdraw()
        self.app.attach(self.store)

    def tearDown(self):
        if not self.app._closed:
            self.app.auto_backup_enabled.set(False)
            self.app.toggle_auto_backup()
            close_app(self.app)
        super().tearDown()

    def edit_dialog(self):
        self.app.product_dialog(self.pid)
        return next(child for child in self.app.winfo_children() if isinstance(child,Dialog))


class UiFixTests(UiFixture):
    def test_discarded_tk_variables_are_cleaned_on_ui_thread_during_backup(self):
        started=threading.Event(); release=threading.Event()
        collected=[]
        ui_thread=threading.get_ident()
        gc_before=gc.isenabled()
        actual=self.app.auto_backup.run_path
        class TrackedVariable(tk.StringVar):
            def __del__(self):
                collected.append(threading.get_ident())
                super().__del__()
        def allocating_worker(path,**kwargs):
            started.set()
            if not release.wait(3):raise TimeoutError('test gate was not released')
            temporary_objects=[{} for _ in range(5000)]
            return actual(path,**kwargs)
        with patch.object(self.app.auto_backup,'run_path',side_effect=allocating_worker):
            try:
                self.app.flush_auto_backup()
                pump_until(self.app,started.is_set)
                value=TrackedVariable(master=self.app,value='临时输入')
                value.cycle=value
                del value
            finally:
                release.set()
                wait_for_backups(self.app)
        self.assertEqual(collected,[ui_thread])
        self.assertEqual(gc.isenabled(),gc_before)

    def test_conflicting_product_dialog_preserves_input_and_reopen_uses_latest_values(self):
        dialog=self.edit_dialog()
        dialog.variables['brand'].set('我输入的新品牌')
        dialog.variables['operator'].set('当前用户')
        other=Store(self.path).open()
        try:
            other.save_product(product_values(other.product(self.pid),name='另一窗口的新名称'),
                               '另一用户',self.pid)
        finally:
            other.close()
        with patch('inventory_app.messagebox.showerror') as error:
            dialog.on_submit()
        self.assertIn('已被其他窗口修改',error.call_args.args[1])
        self.assertTrue(dialog.winfo_exists())
        self.assertEqual(dialog.variables['brand'].get(),'我输入的新品牌')
        self.assertFalse(dialog.save_button.instate(['disabled']))
        self.assertEqual(self.store.product(self.pid)['name'],'另一窗口的新名称')
        dialog.destroy()
        self.app.refresh()
        dialog=self.edit_dialog()
        self.assertEqual(dialog.variables['name'].get(),'另一窗口的新名称')
        dialog.variables['brand'].set('我输入的新品牌')
        dialog.variables['operator'].set('当前用户')
        dialog.on_submit()
        self.assertEqual(self.store.product(self.pid)['name'],'另一窗口的新名称')
        self.assertEqual(self.store.product(self.pid)['brand'],'我输入的新品牌')

    def test_slow_backup_keeps_ui_responsive_and_exit_can_be_cancelled(self):
        started=threading.Event(); release=threading.Event()
        actual=self.app.auto_backup.run_path
        def slow(path,**kwargs):
            started.set()
            if not release.wait(3):raise TimeoutError('test gate was not released')
            return actual(path,**kwargs)
        with patch.object(self.app.auto_backup,'run_path',side_effect=slow):
            try:
                self.app.flush_auto_backup()
                pump_until(self.app,started.is_set)
                task=self.app._backup_task
                heartbeat=[]
                self.app.after(1,lambda:heartbeat.append('responsive'))
                pump_until(self.app,lambda:bool(heartbeat))
                self.assertFalse(task.done.is_set())
                self.app.on_close()
                self.assertTrue(self.app._close_window.winfo_exists())
                self.app._cancel_close()
                self.assertFalse(self.app._closing)
                self.assertFalse(self.app._closed)
                self.assertIsNotNone(self.store.con)
            finally:
                release.set()
                wait_for_backups(self.app)
        self.assertFalse(self.app._closed)
        self.assertFalse(task.thread.is_alive())

    def test_exclusive_lock_is_reported_in_background_without_ui_query_wait(self):
        locker=sqlite3.connect(self.path,isolation_level=None)
        try:
            locker.execute('BEGIN EXCLUSIVE')
            started=time.monotonic()
            self.app.flush_auto_backup()
            self.app.schedule_auto_backup()
            self.assertLess(time.monotonic()-started,0.5)
            heartbeat=[]
            self.app.after(1,lambda:heartbeat.append(True))
            pump_until(self.app,lambda:bool(heartbeat))
            wait_for_backups(self.app,timeout=2)
            self.assertIn('其他程序使用',self.app.backup_status.get())
            self.assertNotIn(self.store.path,self.app.auto_backup.saved)
        finally:
            locker.rollback(); locker.close()
        self.app.flush_auto_backup()
        wait_for_backups(self.app)
        self.assertIn(self.store.path,self.app.auto_backup.paths)
        self.assertNotIn(self.store.path,self.app._backup_errors)

    def test_busy_dashboard_and_f5_refresh_never_repeat_modal_errors(self):
        self.app.update()
        locker=sqlite3.connect(self.path,isolation_level=None)
        timeout=self.store.con.execute('PRAGMA busy_timeout').fetchone()[0]
        previous_items=self.app.product_tree.get_children()
        try:
            locker.execute('BEGIN EXCLUSIVE')
            started=time.monotonic()
            with patch('inventory_app.messagebox.showerror') as popup:
                self.app.dashboard.safe_refresh()
                self.app.dashboard.safe_refresh()
                self.app.safe_refresh()
                self.assertLess(time.monotonic()-started,1.5)
                self.app.update()
            popup.assert_not_called()
            self.assertIn('暂时被占用',self.app.dashboard.message.get())
            self.assertIn('尚未更新',self.app.feedback.get())
            self.assertEqual(self.app.product_tree.get_children(),previous_items)
            self.assertEqual(self.store.con.execute('PRAGMA busy_timeout').fetchone()[0],timeout)
        finally:
            locker.rollback(); locker.close()
        self.app.safe_refresh()
        self.assertIsNotNone(self.app.dashboard.report)
        self.assertNotIn('暂时被占用',self.app.dashboard.message.get())
        self.assertIn('已刷新',self.app.feedback.get())

    def test_failed_exit_backup_can_return_without_closing_saved_data(self):
        with patch.object(self.app.auto_backup,'run_path',side_effect=PermissionError('测试目录不可写')), \
                patch('inventory_app.messagebox.askyesno',return_value=False) as question:
            self.app.on_close()
            pump_until(self.app,lambda:not self.app._closing)
        question.assert_called_once()
        message=question.call_args.args[1]
        self.assertIn('已确认的操作已写入',message)
        self.assertIn('测试目录不可写',message)
        self.assertEqual(question.call_args.kwargs['default'],'no')
        self.assertFalse(self.app._closed)
        self.assertIsNotNone(self.store.con)
        self.assertEqual(self.store.product(self.pid)['name'],'原名称')

    def test_user_can_exit_after_backup_failure_without_losing_confirmed_operations(self):
        with patch.object(self.app.auto_backup,'run_path',side_effect=PermissionError('测试目录不可写')), \
                patch('inventory_app.messagebox.askyesno',return_value=True) as question:
            close_app(self.app)
        question.assert_called_once()
        self.assertTrue(self.app._closed)
        self.assertIsNone(self.store.con)
        reopened=Store(self.path).open()
        try:
            self.assertEqual(reopened.product(self.pid)['name'],'原名称')
        finally:
            reopened.close()

    def test_successful_exit_retry_clears_previous_backup_error(self):
        with patch.object(self.app.auto_backup,'run_path',side_effect=PermissionError('临时失败')):
            self.app.flush_auto_backup()
            wait_for_backups(self.app)
        self.assertIn(self.store.path,self.app._backup_errors)
        with patch('inventory_app.messagebox.askyesno') as question:
            close_app(self.app)
        question.assert_not_called()
        self.assertEqual(self.app._backup_errors,{})
        self.assertTrue(Path(self.app.auto_backup.paths[self.store.path]).is_file())

    def test_exit_during_backup_includes_changes_made_after_that_snapshot(self):
        copied=threading.Event(); release=threading.Event()
        actual=Store.backup
        calls=[]
        def pause_after_first_copy(store,destination,**kwargs):
            actual(store,destination,**kwargs)
            calls.append(str(destination))
            if len(calls)==1:
                copied.set()
                if not release.wait(3):raise TimeoutError('test gate was not released')
        with patch.object(Store,'backup',new=pause_after_first_copy):
            try:
                self.app.flush_auto_backup()
                pump_until(self.app,copied.is_set)
                self.store.save_product(product_values(self.store.product(self.pid),name='备份期间新名称'),
                                        '当前用户',self.pid)
                self.app.on_close()
            finally:
                release.set()
                pump_until(self.app,lambda:self.app._closed)
        self.assertEqual(len(calls),2)
        copy=Store(self.app.auto_backup.paths[self.store.path]).open()
        try:
            self.assertEqual(copy.product(self.pid)['name'],'备份期间新名称')
        finally:
            copy.close()

    def test_disabling_auto_backup_cancels_active_work_without_false_success(self):
        started=threading.Event()
        def cancellable(path,*,cancel_event,**_kwargs):
            started.set()
            if not cancel_event.wait(3):raise TimeoutError('test cancellation did not arrive')
            raise BackupCancelled()
        with patch.object(self.app.auto_backup,'run_path',side_effect=cancellable):
            self.app.flush_auto_backup()
            pump_until(self.app,started.is_set)
            task=self.app._backup_task
            self.app.auto_backup_enabled.set(False)
            self.app.toggle_auto_backup()
            wait_for_backups(self.app)
        self.assertFalse(task.thread.is_alive())
        self.assertEqual(self.app._backup_errors,{})
        self.assertIn('已关闭',self.app.backup_status.get())
        self.assertNotIn(self.store.path,self.app.auto_backup.saved)


class ChartFixTests(UiFixture):
    def test_trend_axis_labels_do_not_overlap_at_small_or_normal_window_sizes(self):
        self.app.auto_backup_enabled.set(False)
        self.app.toggle_auto_backup()
        self.app.deiconify()
        chart=self.app.dashboard.trend
        for size in ('1000x640','1260x820','1400x900'):
            self.app.geometry(size)
            self.app.update()
            for quantity,maximum in ((False,1),(False,2),(False,9),(False,1000),
                                     (True,1),(True,9),(True,12345)):
                with self.subTest(size=size,quantity=quantity,maximum=maximum):
                    data=[dict(day='2026-11-05',inbound=0,outbound=0,adjustment=0,balance=0),
                          dict(day='2026-11-06',inbound=maximum,outbound=0,adjustment=0,balance=maximum)]
                    chart.set_data('trend',data,quantity=quantity,unit='件' if quantity else '条')
                    self.app.update_idletasks()
                    ticks=[item for item in chart.find_all() if chart.type(item)=='text'
                           and chart.itemcget(item,'anchor')=='e']
                    labels=[chart.itemcget(item,'text') for item in ticks]
                    self.assertIn('0',labels)
                    self.assertIn(fmt_qty(maximum) if quantity else str(maximum),labels)
                    boxes=sorted((chart.bbox(item) for item in ticks),key=lambda box:box[1])
                    for upper,lower in zip(boxes,boxes[1:]):
                        self.assertLessEqual(upper[3]+3,lower[1])
                    if size=='1000x640':
                        self.assertGreaterEqual(chart.winfo_height(),120)
                        self.assertLessEqual(len(ticks),3)


if __name__=='__main__':
    unittest.main(verbosity=2)
