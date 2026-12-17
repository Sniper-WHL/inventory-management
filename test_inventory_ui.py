import tempfile
import unittest
import csv
import datetime as dt
from pathlib import Path
from unittest.mock import patch

from inventory_db import Store
from test_helpers import close_app
from inventory_app import App, Dialog, PAGE_SIZE, write_csv, excel_text, sort_table


class InventoryUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=App()
        self.root.withdraw()
        self.store=Store.create(Path(self.tmp.name)/'本地数据.sqlite')
        self.root.attach(self.store)

    def tearDown(self):
        close_app(self.root); self.tmp.cleanup()

    def dialog(self):
        dialogs=[w for w in self.root.winfo_children() if isinstance(w,Dialog)]
        self.assertEqual(len(dialogs),1)
        return dialogs[0]

    def test_product_inbound_outbound_count_and_save_as_through_buttons(self):
        self.root.add_product(); d=self.dialog()
        for k,v in {'sku':'P-001','name':'示例产品','model':'A1','operator':'小王'}.items(): d.variables[k].set(v)
        d.on_submit()
        self.assertEqual(len(self.root.product_tree.get_children()),1)
        self.root.receive(); d=self.dialog()
        for k,v in {'lot':'B001','qty':'10','operator':'小王'}.items(): d.variables[k].set(v)
        d.on_submit()
        row=self.root.stock_tree.get_children()[0]
        self.root.stock_tree.selection_set(row)
        self.root.issue(); d=self.dialog()
        for k,v in {'qty':'3','operator':'小李','counterparty':'客户 A'}.items(): d.variables[k].set(v)
        d.on_submit()
        self.assertEqual(self.store.position(int(row))['amount'],7000)
        self.root.stock_tree.selection_set(row); self.root.count(); d=self.dialog()
        for k,v in {'qty':'6','reason':'实物盘点','operator':'小王'}.items(): d.variables[k].set(v)
        d.on_submit()
        self.assertEqual(self.store.position(int(row))['amount'],6000)
        self.assertEqual(len(self.root.log_tree.get_children()),3)
        target=str(Path(self.tmp.name)/'另存为.sqlite')
        with patch('inventory_app.filedialog.asksaveasfilename',return_value=target), patch('inventory_app.messagebox.showinfo'):
            self.root.save_as_file()
        copy=Store(target).open()
        self.assertEqual(copy.positions()[0]['amount'],6000)
        copy.close()

    def test_insufficient_stock_keeps_dialog_open_and_quantity_intact(self):
        pid=self.store.save_product(dict(sku='X',name='物品',category='产品',unit='件'),'用户')
        self.store.receipt(pid,'仓库','','','可用','2','采购入库','用户')
        self.root.refresh()
        row=self.root.stock_tree.get_children()[0]
        self.root.stock_tree.selection_set(row); self.root.issue(); d=self.dialog()
        d.variables['qty'].set('3'); d.variables['operator'].set('用户')
        with patch('inventory_app.messagebox.showerror') as error:
            d.on_submit()
            error.assert_called_once()
        self.assertTrue(d.winfo_exists())
        self.assertEqual(self.store.position(int(row))['amount'],2000)
        d.destroy()

    def test_low_stock_alert_uses_available_unexpired_stock(self):
        pid=self.store.save_product(dict(sku='X',name='物品',category='产品',unit='件',minimum='5'),'用户')
        self.store.receipt(pid,'仓库','合格','','可用','4','采购入库','用户')
        self.store.receipt(pid,'仓库','待检','','待检','10','采购入库','用户')
        self.root.refresh()
        values=self.root.product_tree.item(str(pid),'values')
        self.assertEqual(values[6],'4')
        self.assertEqual(values[8],'低于预警')

    def seed(self,lot='正常',amount='10',expiry='',status='可用'):
        if not self.store.products():
            self.store.save_product(dict(sku='X',name='物品',category='产品',unit='件',minimum='5'),'用户')
        pid=self.store.products()[0]['id']
        self.store.receipt(pid,'仓库',lot,expiry,status,amount,'采购入库','用户')
        return pid

    def test_expiry_filters_dashboard_and_zero_inventory(self):
        today=dt.date.today()
        self.seed(lot='过期',expiry=(today-dt.timedelta(days=1)).isoformat())
        self.seed(lot='临期',expiry=(today+dt.timedelta(days=30)).isoformat(),amount='2')
        self.seed(lot='待检',status='待检')
        self.root.refresh()
        self.assertEqual(self.root.metrics['expiry'].get(),'1 / 1')
        self.assertEqual(self.root.metrics['low'].get(),'1')
        self.root.stock_status.set('可用')
        self.assertEqual(len(self.root.stock_tree.get_children()),1)
        posid=int(self.root.stock_tree.get_children()[0])
        self.store.count(posid,'0','盘点','用户')
        self.root.refresh()
        self.assertEqual(len(self.root.stock_tree.get_children()),0)
        self.root.show_zero.set(True); self.root.refresh_stock()
        self.assertEqual(len(self.root.stock_tree.get_children()),1)
        self.assertEqual(self.root.metrics['expiry'].get(),'1 / 0')

    def test_filter_does_not_rescan_ledger_and_selection_survives_refresh(self):
        self.seed()
        self.root.refresh()
        iid=self.root.stock_tree.get_children()[0]
        self.root.stock_tree.selection_set(iid)
        with patch.object(self.store,'positions',side_effect=AssertionError('unexpected ledger query')):
            self.root.search.set('物品')
            self.root.refresh_stock()
            self.root.refresh_products()
        self.assertEqual(self.root.stock_tree.selection(),(iid,))
        self.root.refresh()
        self.assertEqual(self.root.stock_tree.selection(),(iid,))

    def test_numeric_table_sort_is_not_lexicographic(self):
        self.seed(lot='A',amount='10'); self.seed(lot='B',amount='2')
        self.root.refresh()
        sort_table(self.root.stock_tree,'amount',False)
        self.assertEqual([self.root.stock_tree.set(i,'amount') for i in self.root.stock_tree.get_children()],['2','10'])

    def test_saved_receipt_is_not_reported_failed_when_refresh_fails(self):
        self.seed()
        self.root.receive(); dialog=self.dialog()
        dialog.variables['qty'].set('1'); dialog.variables['operator'].set('用户')
        before=self.store.movement_count()
        with patch.object(self.root,'refresh',side_effect=RuntimeError('刷新失败')), patch('inventory_app.messagebox.showwarning') as warning, patch('inventory_app.messagebox.showerror') as error:
            dialog.on_submit()
        warning.assert_called_once(); error.assert_not_called()
        self.assertEqual(self.store.movement_count(),before+1)
        self.assertFalse(dialog.winfo_exists())

    def test_stale_count_dialog_preserves_new_stock(self):
        self.seed(); self.root.refresh()
        iid=self.root.stock_tree.get_children()[0]
        self.root.stock_tree.selection_set(iid); self.root.count(); dialog=self.dialog()
        self.seed(amount='2')
        dialog.variables['qty'].set('9'); dialog.variables['operator'].set('用户')
        with patch('inventory_app.messagebox.showerror') as error:
            dialog.on_submit()
        error.assert_called_once()
        self.assertEqual(self.store.position(int(iid))['amount'],12000)
        self.assertTrue(dialog.winfo_exists()); dialog.destroy()

    def test_history_pagination_and_export_includes_all_matching_pages(self):
        self.seed()
        for _ in range(PAGE_SIZE+4):
            self.seed(amount='0.001')
        self.root.refresh()
        self.assertEqual(len(self.root.log_tree.get_children()),PAGE_SIZE)
        self.root.turn_page(1)
        self.assertEqual(len(self.root.log_tree.get_children()),5)
        self.root.log_kind.set('出库')
        self.assertEqual(self.root.log_page,0)
        self.assertEqual(len(self.root.log_tree.get_children()),0)
        self.root.log_kind.set('入库')
        target=Path(self.tmp.name)/'全部匹配.csv'
        with patch('inventory_app.filedialog.asksaveasfilename',return_value=str(target)), patch('inventory_app.messagebox.showinfo'):
            self.root.export_log(filtered=True)
        with target.open(encoding='utf-8-sig',newline='') as stream:
            rows=list(csv.reader(stream))
        self.assertEqual(len(rows),PAGE_SIZE+6)
        self.assertEqual(rows[-1][-1],'发生时快照')

    def test_csv_protects_existing_files_and_cleans_failed_export(self):
        target=Path(self.tmp.name)/'导出.csv'
        target.write_text('保留原文件',encoding='utf-8')
        with self.assertRaises(FileExistsError): write_csv(target,['表头'],[['内容']])
        self.assertEqual(target.read_text(encoding='utf-8'),'保留原文件')
        target2=Path(self.tmp.name)/'失败.csv'
        def rows():
            yield ['第一行']
            raise OSError('读取失败')
        with self.assertRaises(OSError): write_csv(target2,['表头'],rows())
        self.assertFalse(target2.exists())
        self.assertEqual(excel_text(' \t=SUM(A1:A2)'),"' \t=SUM(A1:A2)")
        self.assertEqual(excel_text(0),'0')

    def test_dashboard_counts_then_single_product_quantities(self):
        pid=self.seed(amount='1.25')
        self.root.refresh()
        self.assertFalse(self.root.dashboard.report['quantity_mode'])
        self.assertEqual(self.root.dashboard.report['series'][-1]['inbound'],1)
        label=next(label for label,value in self.root.dashboard.product_ids.items() if value==pid)
        self.root.dashboard.product.set(label); self.root.dashboard.refresh()
        self.assertTrue(self.root.dashboard.report['quantity_mode'])
        self.assertEqual(self.root.dashboard.report['series'][-1]['balance'],1250)

    def test_dashboard_attention_opens_exact_product_and_position(self):
        pid=self.seed(expiry='2000-01-01')
        self.root.refresh()
        dashboard=self.root.dashboard
        key=next(key for key,item in dashboard.attention_by_id.items() if item['type']=='已过期')
        position=dashboard.attention_by_id[key]['position_id']
        dashboard.attention_tree.selection_set(key)
        with patch.object(self.root,'show_product_details') as detail:
            dashboard.open_attention()
        detail.assert_called_once_with(pid,position)

    def test_detail_locates_exact_batch_and_clear_restores_full_inventory(self):
        pid=self.seed(lot='A')
        self.seed(lot='B')
        self.root.refresh()
        position=next(row['id'] for row in self.store.positions() if row['lot']=='B')
        detail=self.root.show_product_details(pid,position)
        def children(widget):
            for child in widget.winfo_children():
                yield child
                yield from children(child)
        button=next(widget for widget in children(detail) if widget.winfo_class()=='TButton' and widget.cget('text')=='定位到库存明细')
        button.invoke()
        self.assertEqual(self.root.stock_tree.get_children(),(str(position),))
        self.root.refresh()
        self.assertEqual(self.root.metrics['positions'].get(),'2')
        self.assertEqual(len(self.root.stock_tree.get_children()),1)
        self.root.clear_stock_filters()
        self.assertEqual(len(self.root.stock_tree.get_children()),2)

    def test_dashboard_export_preserves_selected_scope_and_decimal_units(self):
        pid=self.seed(amount='1.25'); self.root.refresh()
        dashboard=self.root.dashboard
        dashboard.product.set(next(key for key,value in dashboard.product_ids.items() if value==pid))
        dashboard.days.set('7 天')
        target=Path(self.tmp.name)/'趋势.csv'
        with patch('inventory_app.filedialog.asksaveasfilename',return_value=str(target)), patch('inventory_app.messagebox.showinfo'):
            self.root.export_analysis()
        with target.open(encoding='utf-8-sig',newline='') as output:
            rows=list(csv.reader(output))
        self.assertEqual(len(rows),8)
        self.assertEqual(rows[-1][1],'1.25')
        self.assertEqual(rows[-1][-2: ],['1.25','件'])

    def test_summary_shortcut_clears_stale_search_before_low_stock_filter(self):
        self.seed(amount='1'); self.root.refresh()
        self.root.product_search.set('找不到的商品')
        self.root.metric_action('low')
        self.assertEqual(self.root.product_search.get(),'')
        self.assertTrue(self.root.only_low.get())
        self.assertEqual(len(self.root.product_tree.get_children()),1)


if __name__=='__main__': unittest.main(verbosity=2)
