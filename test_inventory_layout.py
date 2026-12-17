"""Regression checks for reachable dashboard content in restored windows."""
import tempfile
import unittest
from pathlib import Path

from inventory_app import App
from inventory_db import Store
from test_helpers import close_app


class InventoryWindowLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store.create(Path(self.tmp.name)/'虚构窗口测试.sqlite')
        for index in range(6):
            pid=self.store.save_product(dict(sku=f'LAYOUT-{index}',name=f'虚构测试商品{index}',
                                            category='产品',unit='件',minimum='5'),'界面测试')
            self.store.receipt(pid,'测试位置',f'虚构批次{index}','2000-01-01','可用','1','采购入库','界面测试')
        self.app=App()
        self.app.title('库存管理 · 窗口回归测试（虚构数据）')
        self.app.attach(self.store)
        self.dashboard=self.app.dashboard
        self.resize('1260x820')

    def tearDown(self):
        close_app(self.app)
        self.tmp.cleanup()

    def resize(self,size):
        self.app.geometry(size)
        self.app.update()

    def assert_inside_viewport(self,widget):
        viewport=self.dashboard.viewport
        self.assertGreaterEqual(widget.winfo_rooty(),viewport.winfo_rooty())
        self.assertLessEqual(widget.winfo_rooty()+widget.winfo_height(),
                             viewport.winfo_rooty()+viewport.winfo_height())

    def test_default_restored_window_shows_charts_and_multiple_attention_rows(self):
        tree=self.dashboard.attention_tree
        self.assertGreaterEqual(tree.winfo_height(),3*32+30)
        self.assertGreaterEqual(self.dashboard.trend.winfo_height(),120)
        self.assert_inside_viewport(tree)
        self.assertEqual(self.dashboard.viewport.yview(),(0.0,1.0))
        self.assertTrue(tree.bbox(tree.get_children()[2]))

    def test_save_and_save_as_buttons_are_reachable_in_small_window(self):
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        buttons=[widget for widget in descendants(self.app.header) if widget.winfo_class()=='TButton']
        self.assertIn('保存',[button.cget('text') for button in buttons])
        self.assertIn('另存为',[button.cget('text') for button in buttons])
        for size in ('1000x640','1260x820'):
            self.resize(size)
            for button in buttons:
                with self.subTest(size=size,button=button.cget('text')):
                    self.assertTrue(button.winfo_ismapped())
                    self.assertGreaterEqual(button.winfo_rootx(),self.app.winfo_rootx())
                    self.assertGreaterEqual(button.winfo_width(),button.winfo_reqwidth())
                    self.assertLessEqual(button.winfo_rootx()+button.winfo_width(),
                                         self.app.winfo_rootx()+self.app.winfo_width())

    def test_small_window_can_scroll_to_whole_table_and_its_last_item(self):
        self.resize('1000x640')
        page=self.dashboard.viewport
        tree=self.dashboard.attention_tree
        self.assertLess(page.yview()[1],1.0)
        self.assertGreaterEqual(tree.winfo_height(),3*32+30)
        page.yview_moveto(1)
        self.app.update()
        self.assert_inside_viewport(tree)
        tree.yview_moveto(1)
        self.app.update()
        last=tree.bbox(tree.get_children()[-1])
        self.assertTrue(last)
        self.assertLessEqual(last[1]+last[3],tree.winfo_height())

    def test_collapse_charts_gives_small_window_more_table_space(self):
        self.resize('1000x640')
        before=self.dashboard.attention_tree.winfo_height()
        self.dashboard.chart_toggle.invoke()
        self.app.update()
        self.assertFalse(self.dashboard.trend.winfo_ismapped())
        self.assertGreater(self.dashboard.attention_tree.winfo_height(),before)
        self.assert_inside_viewport(self.dashboard.attention_tree)
        self.assertEqual(self.dashboard.viewport.yview(),(0.0,1.0))
        self.dashboard.chart_toggle.invoke()
        self.app.update()
        self.assertTrue(self.dashboard.trend.winfo_ismapped())
        self.assertEqual(len(self.dashboard.attention_tree.get_children()),12)

    def test_page_wheel_scroll_does_not_capture_table_or_other_tabs(self):
        self.resize('1000x640')
        page=self.dashboard.viewport
        self.dashboard.trend.event_generate('<MouseWheel>',delta=-120)
        self.app.update()
        self.assertGreater(page.yview()[0],0)
        before=page.yview()
        tree=self.dashboard.attention_tree
        tree.event_generate('<MouseWheel>',delta=-120)
        self.app.update()
        self.assertGreater(tree.yview()[0],0)
        self.assertEqual(page.yview(),before)
        self.app.tabs.select(self.app.product_tab)
        self.app.update()
        self.app.product_tree.event_generate('<MouseWheel>',delta=-120)
        self.app.update()
        self.assertEqual(page.yview(),before)

    def test_resize_and_tab_switch_preserve_data_and_remove_obsolete_scroll(self):
        original=self.dashboard.attention_tree.get_children()
        self.resize('1000x640')
        self.dashboard.viewport.yview_moveto(1)
        self.app.tabs.select(self.app.stock_tab)
        self.app.update()
        self.assertGreaterEqual(self.app.stock_tree.winfo_height(),3*32+30)
        self.resize('1400x900')
        self.app.tabs.select(self.dashboard)
        self.app.update()
        self.assertEqual(self.dashboard.viewport.yview(),(0.0,1.0))
        self.assert_inside_viewport(self.dashboard.attention_tree)
        self.resize('1260x820')
        self.assertEqual(self.dashboard.attention_tree.get_children(),original)
        self.assertEqual(self.app.metrics['products'].get(),'6')


if __name__=='__main__':
    unittest.main(verbosity=2)
