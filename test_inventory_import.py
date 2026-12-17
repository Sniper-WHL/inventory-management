import csv
import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from inventory_app import App
from inventory_db import Store
from test_helpers import close_app
from inventory_import import (PRODUCTS,OPENING,TEMPLATES,read_import_file,preview_import,
                              apply_import,import_file_sheets)


LEGACY_TEMPLATES = {
    PRODUCTS: ['商品编码','商品名称','型号','品牌','类别','基础单位','低库存提醒数量','备注','到期提醒天数','规格'],
    OPENING: ['商品编码','仓库位置','批号','到期日期','状态','数量','单位','备注','生产日期','有效期时长','有效期单位','所属仓库','处理属性'],
}


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.store=Store.create(self.root/'data.sqlite')

    def tearDown(self):
        self.store.close(); self.tmp.cleanup()

    def csv(self,rows,mode=PRODUCTS,name='source.csv',encoding='utf-8-sig',delimiter=',',headers=None):
        path=self.root/name
        with path.open('w',encoding=encoding,newline='') as output:
            writer=csv.writer(output,delimiter=delimiter)
            writer.writerow(headers or LEGACY_TEMPLATES[mode]); writer.writerows(rows)
        return path

    def product(self,sku='A',unit='件'):
        return self.store.save_product(dict(sku=sku,name='商品甲',category='产品',unit=unit,minimum='2',brand='原品牌',notes='原备注'),'测试')

    def plan(self,path,mode=PRODUCTS,update=False,sheet=None):
        return preview_import(self.store,read_import_file(path,sheet),mode,update)

    def test_new_products_are_previewed_without_writing_then_backed_up_and_imported(self):
        path=self.csv([['00001','商品甲','M1','品牌','产品','件','2.5','说明'],['B','商品乙','','','备件','米','0','']])
        plan=self.plan(path)
        self.assertEqual(plan.write_count,2); self.assertTrue(plan.can_import)
        self.assertEqual(self.store.products(),[])
        result=apply_import(self.store,plan,'小王')
        self.assertEqual(result['imported'],2)
        self.assertEqual(self.store.products()[0]['sku'],'00001')
        self.assertEqual(self.store.products()[0]['min_milli'],2500)
        backup=Store(result['backup']).open()
        try:self.assertEqual(backup.products(),[])
        finally:backup.close()
        self.assertIn(plan.receipt_key,self.store.info())

    def test_existing_sku_defaults_to_skip_and_updates_require_opt_in(self):
        self.product()
        path=self.csv([['a','新名称','','','','件','','']])
        plan=self.plan(path)
        self.assertEqual(plan.skip_count,1); self.assertFalse(plan.can_import)
        updated=self.plan(path,update=True)
        apply_import(self.store,updated,'编辑')
        row=self.store.products()[0]
        self.assertEqual(row['sku'],'A'); self.assertEqual(row['name'],'新名称')
        self.assertEqual(row['brand'],'原品牌'); self.assertEqual(row['notes'],'原备注')
        self.assertEqual(row['min_milli'],2000)

    def test_existing_unit_with_stock_cannot_change(self):
        pid=self.product()
        self.store.receipt(pid,'仓库','','','可用','1','采购入库','用户')
        path=self.csv([['A','商品甲','','','产品','箱','0','']])
        plan=self.plan(path,update=True)
        self.assertEqual(plan.error_count,1); self.assertFalse(plan.can_import)
        self.assertIn('不能更改基础单位',plan.rows[0].errors[0])

    def test_duplicate_rows_in_same_file_are_both_flagged(self):
        path=self.csv([['ABC','甲','','','产品','件','0',''],['abc','乙','','','产品','件','0','']])
        plan=self.plan(path)
        self.assertEqual(plan.error_count,2)
        self.assertTrue(all(row.action=='错误' for row in plan.rows))
        self.assertFalse(plan.can_import)

    def test_one_invalid_row_blocks_whole_product_batch(self):
        path=self.csv([['A','正常','','','产品','件','0',''],['B','','','','产品','件','0','']])
        plan=self.plan(path)
        with self.assertRaises(ValueError):apply_import(self.store,plan,'用户')
        self.assertEqual(self.store.products(),[])

    def test_initial_stock_reuses_standard_receipt_and_captures_source_and_operator(self):
        self.product()
        path=self.csv([['A','主仓','LOT-001','2099/12/31','待检','1.25','件','测试']],OPENING)
        plan=self.plan(path,OPENING)
        self.assertTrue(plan.can_import)
        result=apply_import(self.store,plan,'小李')
        position=self.store.positions()[0]
        self.assertEqual(position['amount'],1250)
        self.assertEqual(position['expiry'],'2099-12-31')
        movement=self.store.movements()[0]
        self.assertEqual(movement['reason'],'期初盘点')
        self.assertEqual(movement['operator'],'小李')
        self.assertIn('第 2 行',movement['note'])
        self.assertTrue(Path(result['backup']).is_file())

    def test_initial_stock_cannot_overwrite_existing_ledger_or_add_it_twice(self):
        pid=self.product()
        self.store.receipt(pid,'主仓','LOT','','可用','5','采购入库','用户')
        path=self.csv([['A','主仓','LOT','','可用','9','件','']],OPENING)
        plan=self.plan(path,OPENING)
        self.assertEqual(plan.error_count,1)
        self.assertEqual(self.store.positions()[0]['amount'],5000)

    def test_quality_labels_and_legacy_labels_import_to_existing_status_codes(self):
        self.product()
        labels=['合格','待检','不合格','可用','损坏']
        rows=[['A','主仓',f'LOT-{i}','',''+label,'2','件',''] for i,label in enumerate(labels)]
        plan=self.plan(self.csv(rows,OPENING),OPENING)
        self.assertTrue(plan.can_import,plan.problems)
        apply_import(self.store,plan,'虚构测试')
        positions=self.store.positions()
        self.assertEqual([p['status'] for p in positions],['可用','待检','损坏','可用','损坏'])
        self.assertEqual(sum(p['amount'] for p in positions),10000)

    def test_renamed_status_cannot_bypass_duplicate_opening_inventory_checks(self):
        pid=self.product()
        path=self.csv([['A','主仓','LOT','','可用','1','件',''],['A','主仓','LOT','','合格','2','件','']],OPENING)
        self.assertEqual(self.plan(path,OPENING).error_count,2)
        self.store.receipt(pid,'主仓','LOT','','可用','5','采购入库','虚构测试')
        path=self.csv([['A','主仓','LOT','','合格','9','件','']],OPENING)
        self.assertEqual(self.plan(path,OPENING).error_count,1)
        self.assertEqual(self.store.positions()[0]['amount'],5000)

    def test_expiry_status_cannot_reimport_an_existing_batch_as_new_stock(self):
        pid=self.product()
        self.store.receipt(pid,'主仓','PAST','2000-01-01','可用','5','采购入库','虚构测试')
        path=self.csv([['A','主仓','PAST','2000-01-01','不合格','5','件','']],OPENING)
        self.assertEqual(self.plan(path,OPENING).error_count,1)
        rows=[['A','主仓','PAST-NEW','2000-01-01',label,'2','件',''] for label in ('合格','不合格')]
        self.assertEqual(self.plan(self.csv(rows,OPENING),OPENING).error_count,2)
        rows=[['A','主仓','FUTURE','2999-01-01',label,'2','件',''] for label in ('合格','不合格')]
        plan=self.plan(self.csv(rows,OPENING),OPENING)
        self.assertEqual(plan.error_count,0);self.assertEqual(plan.write_count,2)
        self.assertEqual(self.store.positions()[0]['amount'],5000)

    def test_missing_product_wrong_unit_bad_expiry_negative_precision_and_status(self):
        self.product()
        rows=[['NONE','仓库','1','','可用','1','件',''],['A','仓库','2','','可用','1','箱',''],
              ['A','仓库','3','2027-02-30','可用','1','件',''],['A','仓库','4','','可用','-1','件',''],
              ['A','仓库','5','','可用','1.0001','件',''],['A','仓库','6','','未登记','1','件','']]
        plan=self.plan(self.csv(rows,OPENING),OPENING)
        self.assertEqual(plan.error_count,6); self.assertFalse(plan.can_import)
        self.assertEqual(self.store.movements(),[])

    def test_zero_stock_rows_are_skipped_and_duplicate_positions_are_rejected(self):
        self.product()
        plan=self.plan(self.csv([['A','仓库','','','可用','0','件','']],OPENING),OPENING)
        self.assertEqual(plan.skip_count,1); self.assertFalse(plan.can_import)
        path=self.csv([['A','仓库','LOT','','可用','1','件',''],['a','仓库','LOT','','可用','2','件','']],OPENING)
        plan=self.plan(path,OPENING)
        self.assertEqual(plan.error_count,2)

    def test_duplicate_file_is_recognized_even_when_renamed(self):
        path=self.csv([['A','商品','','','产品','件','0','']])
        apply_import(self.store,self.plan(path),'用户')
        renamed=self.root/'renamed.csv'; shutil.copy2(path,renamed)
        repeated=self.plan(renamed,update=True)
        self.assertFalse(repeated.can_import)
        self.assertIn('已经导入过',repeated.problems[0])

    def test_changed_source_or_database_requires_new_preview(self):
        path=self.csv([['A','商品','','','产品','件','0','']])
        plan=self.plan(path)
        with path.open('a',encoding='utf-8') as output:output.write('\n')
        with self.assertRaisesRegex(ValueError,'源文件已改变'):apply_import(self.store,plan,'用户')
        plan=self.plan(path)
        self.product('B')
        with self.assertRaisesRegex(ValueError,'数据已变化'):apply_import(self.store,plan,'用户')
        self.assertEqual([r['sku'] for r in self.store.products()],['B'])

    def test_write_failure_rolls_back_prior_rows_ledger_metadata_and_import_receipt(self):
        self.product()
        path=self.csv([['A','仓库','ONE','','可用','1','件',''],['A','仓库','TWO','','可用','2','件','']],OPENING)
        plan=self.plan(path,OPENING)
        before=self.store.info()
        original=self.store.receipt
        calls=0
        def interrupted(*args,**kwargs):
            nonlocal calls
            calls+=1
            if calls==2:raise OSError('模拟磁盘错误')
            return original(*args,**kwargs)
        with patch.object(self.store,'receipt',side_effect=interrupted):
            with self.assertRaises(OSError):apply_import(self.store,plan,'用户')
        self.assertEqual(self.store.positions(include_zero=True),[])
        self.assertEqual(self.store.movements(),[])
        self.assertEqual(self.store.info(),before)
        self.assertFalse(self.store.con.in_transaction)

    def test_backup_failure_prevents_any_writes(self):
        path=self.csv([['A','商品','','','产品','件','0','']])
        plan=self.plan(path)
        before=self.store.info()
        with patch.object(self.store,'backup',side_effect=OSError('备份失败')):
            with self.assertRaises(OSError):apply_import(self.store,plan,'用户')
        self.assertEqual(self.store.products(),[]); self.assertEqual(self.store.info(),before)

    def test_racing_database_change_during_backup_is_rechecked_under_write_lock(self):
        path=self.csv([['A','商品','','','产品','件','0','']])
        plan=self.plan(path)
        original=self.store.backup
        def backup_then_change(destination):
            original(destination)
            self.product('B')
        with patch.object(self.store,'backup',side_effect=backup_then_change):
            with self.assertRaisesRegex(ValueError,'数据已变化'):apply_import(self.store,plan,'用户')
        self.assertEqual([r['sku'] for r in self.store.products()],['B'])

    def test_csv_encodings_and_delimiters(self):
        for encoding,delimiter in [('utf-8-sig',','),('gb18030',';'),('utf-16','\t')]:
            with self.subTest(encoding=encoding):
                path=self.csv([['0001','中文商品','','','备件','件','0','']],encoding=encoding,delimiter=delimiter)
                source=read_import_file(path)
                self.assertEqual(source.rows[0].values['sku'],'0001')
                self.assertTrue(preview_import(self.store,source).can_import)

    def test_excel_sheet_selection_text_codes_numeric_formats_dates_and_formulas(self):
        workbook=Workbook(); workbook.active.title='说明'; workbook.active['A1']='请选择数据工作表'
        sheet=workbook.create_sheet('商品资料'); sheet.append(LEGACY_TEMPLATES[PRODUCTS])
        sheet.append([7,'商品','','','产品','件',2.5,''])
        sheet['A2'].number_format='00000'
        sheet.append(['B','=1+1','','','产品','件',0,''])
        path=self.root/'source.xlsx'; workbook.save(path); workbook.close()
        self.assertEqual(import_file_sheets(path),('说明','商品资料'))
        source=read_import_file(path,'商品资料')
        self.assertEqual(source.rows[0].values['sku'],'00007')
        self.assertEqual(source.rows[0].values['minimum'],'2.5')
        self.assertIn('公式',source.rows[1].errors[0])
        self.assertEqual(preview_import(self.store,source).error_count,1)

    def test_excel_date_cell_and_decimal_quantity(self):
        self.product()
        workbook=Workbook(); sheet=workbook.active; sheet.title='期初库存'
        sheet.append(LEGACY_TEMPLATES[OPENING]); sheet.append(['A','仓库','001',dt.datetime(2099,12,31),'可用',1.25,'件',''])
        path=self.root/'stock.xlsx'; workbook.save(path); workbook.close()
        plan=self.plan(path,OPENING)
        self.assertTrue(plan.can_import)
        self.assertEqual(plan.rows[0].values['expiry'],'2099-12-31')
        apply_import(self.store,plan,'用户')
        self.assertEqual(self.store.positions()[0]['amount'],1250)

    def test_missing_duplicate_headers_empty_files_and_xls_are_rejected(self):
        path=self.csv([['A','商品']],headers=['商品编码','商品名称'])
        self.assertIn('缺少列',self.plan(path).problems[0])
        path=self.csv([['A','A']],headers=['商品编码','SKU'])
        with self.assertRaisesRegex(ValueError,'表头'):read_import_file(path)
        path.write_text('',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'文件为空'):read_import_file(path)
        unsupported=self.root/'old.xls'; unsupported.write_bytes(b'not an xlsx')
        with self.assertRaisesRegex(ValueError,'另存为'):read_import_file(unsupported)

    def test_outer_transaction_can_reuse_existing_validated_operations(self):
        before=self.store.info()
        with self.assertRaisesRegex(RuntimeError,'取消批次'):
            with self.store.transaction():
                pid=self.product()
                self.store.receipt(pid,'仓库','','','可用','1','采购入库','用户')
                raise RuntimeError('取消批次')
        self.assertEqual(self.store.products(),[])
        self.assertEqual(self.store.info(),before)
        self.assertFalse(self.store.con.in_transaction)


class ImportUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.app=App(); self.app.withdraw()
        self.store=Store.create(Path(self.tmp.name)/'data.sqlite')
        self.app.attach(self.store)

    def tearDown(self):
        close_app(self.app); self.tmp.cleanup()

    def source(self,rows):
        path=Path(self.tmp.name)/'source.csv'
        with path.open('w',encoding='utf-8-sig',newline='') as output:
            writer=csv.writer(output); writer.writerow(LEGACY_TEMPLATES[PRODUCTS]); writer.writerows(rows)
        return path

    def test_preview_and_import_through_dialog(self):
        path=self.source([['A','商品','','','产品','件','2','']])
        window=self.app.import_file()
        window.path.set(str(path)); window.preview()
        self.assertEqual(self.store.products(),[])
        self.assertEqual(str(window.import_button.cget('state')),'normal')
        window.operator.set('操作人')
        with patch('inventory_import_ui.messagebox.showinfo'):window.commit()
        self.assertEqual(len(self.store.products()),1)
        self.assertEqual(len(self.app.product_tree.get_children()),1)
        self.assertFalse(window.winfo_exists())

    def test_error_blocks_button_and_options_change_invalidates_preview(self):
        path=self.source([['A','','','','产品','件','2','']])
        window=self.app.import_file(); window.path.set(str(path)); window.preview()
        self.assertEqual(str(window.import_button.cget('state')),'disabled')
        self.assertEqual(window.plan.error_count,1)
        window.mode.set(OPENING)
        self.assertIsNone(window.plan)
        self.assertEqual(str(window.import_button.cget('state')),'disabled')

    def test_refresh_failure_after_success_is_not_reported_as_failed_import(self):
        path=self.source([['A','商品','','','产品','件','0','']])
        window=self.app.import_file(); window.path.set(str(path)); window.preview(); window.operator.set('用户')
        with patch.object(self.app,'refresh',side_effect=RuntimeError('刷新失败')), patch('inventory_import_ui.messagebox.showwarning') as warning, patch('inventory_import_ui.messagebox.showinfo'), patch('inventory_import_ui.messagebox.showerror') as error:
            window.commit()
        warning.assert_called_once(); error.assert_not_called()
        self.assertEqual(len(self.store.products()),1)
        self.assertFalse(window.winfo_exists())

    def test_failed_file_selection_does_not_leave_previous_preview_enabled(self):
        path=self.source([['A','商品','','','产品','件','0','']])
        window=self.app.import_file(); window.path.set(str(path)); window.preview()
        self.assertTrue(window.plan.can_import)
        bad=Path(self.tmp.name)/'old.xls'; bad.write_bytes(b'unsupported')
        with patch('inventory_import_ui.filedialog.askopenfilename',return_value=str(bad)), patch('inventory_import_ui.messagebox.showerror'):
            window.choose_file()
        self.assertIsNone(window.plan)
        self.assertEqual(str(window.import_button.cget('state')),'disabled')


if __name__=='__main__':unittest.main(verbosity=2)
