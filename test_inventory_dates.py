"""Confirmed anniversary dates, optional batch fields and safe legacy migration."""
import csv
from contextlib import closing
import datetime as dt
import hashlib
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from openpyxl import Workbook
from inventory_db import Store,SCHEMA_VERSION
from inventory_dates import calculate_expiry,resolve_batch_dates,parse_warning_days
from inventory_import import read_import_file,preview_import,apply_import,PRODUCTS,OPENING
from inventory_lan_core import InventoryService,initialize_profile
from inventory_reports import stock_summary

_fixture_dir = tempfile.TemporaryDirectory(prefix='inventory_fixture_v3_')
FIXTURE = Path(_fixture_dir.name) / 'inventory_v3.sqlite'
with closing(sqlite3.connect(FIXTURE)) as _fixture:
    _fixture.executescript((Path(__file__).parent / 'testdata' / 'inventory_v3.sql').read_text(encoding='utf-8'))
def tearDownModule(): _fixture_dir.cleanup()


class DateCalculationTests(unittest.TestCase):
    def test_confirmed_anniversary_rule_and_calendar_boundaries(self):
        for production,value,unit,expected in [
            ('2026-11-09','1','year','2027-11-09'),('2026-11-09','2','year','2028-11-09'),
            ('2024-02-29','1','year','2025-02-28'),('2024-02-29','4','year','2028-02-29'),
            ('2026-01-31','1','month','2026-02-28'),('2024-02-28','1','day','2024-02-29'),
            ('2026-11-09','12个月','','2027-11-09')]:
            with self.subTest(production=production,value=value,unit=unit):self.assertEqual(calculate_expiry(production,value,unit),expected)

    def test_dates_are_optional_and_package_expiry_can_be_entered_directly(self):
        self.assertEqual(resolve_batch_dates(),('',0,'',''))
        self.assertEqual(resolve_batch_dates('2026-11-09'),('2026-11-09',0,'',''))
        self.assertEqual(resolve_batch_dates('',2,'year'),('',2,'year',''))
        self.assertEqual(resolve_batch_dates(expiry='2028-01-01'),('',0,'','2028-01-01'))
        self.assertEqual(resolve_batch_dates('2026-11-09',1,'year','2027-10-31')[-1],'2027-10-31')

    def test_invalid_dates_periods_and_warning_thresholds_are_rejected(self):
        for args in [('2026-02-30',1,'year'),('9999-11-09',1,'year'),('2026-11-09',0,'year'),
                     ('2026-11-09','1.5','year'),('2026-11-09',-1,'month'),('2026-11-09',1,'unsupported')]:
            with self.subTest(args=args),self.assertRaises(ValueError):calculate_expiry(*args)
        with self.assertRaises(ValueError):resolve_batch_dates('2026-11-09',1,'year','2026-11-08')
        for value in ('-1','1.5',True,'inf','999999'):
            with self.subTest(value=value),self.assertRaises(ValueError):parse_warning_days(value)


class DateStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.folder=Path(self.tmp.name);self.store=Store.create(self.folder/'data.sqlite')

    def tearDown(self):self.store.close();self.tmp.cleanup()

    def product(self,sku='DATE-A',days=30,minimum='0'):
        return self.store.save_product(dict(sku=sku,name='虚构日期商品',unit='件',category='产品',minimum=minimum,expiry_warning_days=days),'测试')

    def receive(self,pid,production='',period='',unit='',expiry='',amount='1'):
        self.store.receipt(pid,'虚构仓','SAME-LOT',expiry,'可用',amount,'采购入库','测试',production_date=production,shelf_life_value=period,shelf_life_unit=unit)

    def test_different_production_dates_stay_separate_and_identical_dates_merge(self):
        pid=self.product();self.receive(pid,'2026-11-09');self.receive(pid,'2026-11-10')
        self.receive(pid,'2026-11-09',amount='2')
        rows=self.store.positions();self.assertEqual(len(rows),2)
        self.assertEqual({r['production_date']:r['amount'] for r in rows},{'2026-11-09':3000,'2026-11-10':1000})
        self.receive(pid,'2026-11-09',1,'year')
        row=self.store.movements()[0];self.assertEqual(row['expiry'],'2027-11-09');self.assertEqual(row['production_date'],'2026-11-09')

    def test_custom_warning_days_and_low_stock_use_each_product_settings(self):
        today=dt.date(2026,11,9)
        p30=self.product('D30',30,'5');p60=self.product('D60',60);p0=self.product('D0',0)
        for pid in (p30,p60):self.receive(pid,expiry=(today+dt.timedelta(days=45)).isoformat(),amount='2')
        self.receive(p0,expiry=today.isoformat())
        report=stock_summary(self.store.products(),self.store.positions(),today=today)
        self.assertEqual({r['product_id'] for r in report['attention'] if r['type']=='临期'},{p60,p0})
        self.assertEqual(report['expiry_status']['临期'],2)
        self.assertEqual(report['shortages'][0]['detail'],'可用 2 件')
        old=dict(self.store.product(p60));values={**old,'minimum':'1'};values.pop('expiry_warning_days')
        self.store.save_product(values,'测试',p60)
        self.assertEqual(self.store.product(p60)['expiry_warning_days'],60)

    def test_excel_dates_periods_and_legacy_csv_dates_import_without_reinterpretation(self):
        self.product()
        workbook=Workbook();sheet=workbook.active
        sheet.append(['商品编码','仓库位置','批号','生产日期','有效期时长','有效期单位','数量'])
        sheet.append(['DATE-A','虚构仓','A',dt.datetime(2026,11,9),1,'年',3])
        sheet.append(['DATE-A','虚构仓','A',dt.datetime(2026,11,10),2,'年',4])
        path=self.folder/'dates.xlsx';workbook.save(path);workbook.close()
        plan=preview_import(self.store,read_import_file(path),OPENING)
        self.assertTrue(plan.can_import,[(r.errors) for r in plan.rows]);apply_import(self.store,plan,'测试')
        self.assertEqual({r['expiry'] for r in self.store.positions()},{'2027-11-09','2028-11-10'})
        old=self.folder/'old.csv';old.write_text('商品编码,仓库位置,批号,有效期,数量\nDATE-A,旧虚构仓,OLD,2028-12-31,1\n',encoding='utf-8-sig')
        apply_import(self.store,preview_import(self.store,read_import_file(old),OPENING),'测试')
        row=next(r for r in self.store.positions() if r['lot']=='OLD')
        self.assertEqual(row['expiry'],'2028-12-31');self.assertEqual(row['production_date'],'')
        product_file=self.folder/'product.csv';product_file.write_text('商品编码,商品名称,基础单位,到期提醒天数,低库存提醒数量\nDATE-A,虚构日期商品,件,60,2.5\n',encoding='utf-8-sig')
        apply_import(self.store,preview_import(self.store,read_import_file(product_file),PRODUCTS,True),'测试')
        self.assertEqual(self.store.products()[0]['expiry_warning_days'],60)
        self.assertEqual(self.store.products()[0]['min_milli'],2500)


class LegacyDateMigrationTests(unittest.TestCase):
    def test_v3_migration_preserves_position_ids_expiry_ledger_and_verified_original(self):
        before=hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as name:
            path=Path(name)/'copy.sqlite';shutil.copy2(FIXTURE,path)
            with closing(sqlite3.connect(path)) as original:
                rows=original.execute('SELECT * FROM positions ORDER BY id').fetchall()
                movements=original.execute('SELECT * FROM movements ORDER BY id').fetchall()
                movement_columns=','.join(r[1] for r in original.execute('PRAGMA table_info(movements)'))
            store=Store(path).open()
            try:
                self.assertEqual(store.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
                self.assertEqual([tuple(r) for r in store.con.execute('SELECT id,product_id,location,lot,expiry,status FROM positions ORDER BY id')],rows)
                self.assertEqual([tuple(r) for r in store.con.execute('SELECT '+movement_columns+' FROM movements ORDER BY id')],movements)
                self.assertFalse(store.con.execute("SELECT 1 FROM positions WHERE production_date<>'' OR shelf_life_value<>0").fetchone())
                self.assertEqual(store.con.execute('PRAGMA foreign_keys').fetchone()[0],1)
                self.assertEqual(store.con.execute('PRAGMA foreign_key_check').fetchall(),[])
                with closing(sqlite3.connect(store.migration_backup)) as backup:self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0],3)
            finally:store.close()
        self.assertEqual(hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),before)

    def test_interrupted_positions_rebuild_rolls_back_and_restores_foreign_keys(self):
        with tempfile.TemporaryDirectory() as name:
            path=Path(name)/'copy.sqlite';shutil.copy2(FIXTURE,path)
            store=Store(path);store.con=sqlite3.connect(path,isolation_level=None);store.con.row_factory=sqlite3.Row
            store.con.execute('PRAGMA foreign_keys=ON')
            store.con.set_authorizer(lambda action,arg1,*args:sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_DROP_TABLE and arg1=='positions' else sqlite3.SQLITE_OK)
            try:
                with self.assertRaises(sqlite3.DatabaseError):store._upgrade_schema()
                store.con.set_authorizer(None)
                self.assertEqual(store.con.execute('PRAGMA user_version').fetchone()[0],3)
                self.assertNotIn('production_date',[r[1] for r in store.con.execute('PRAGMA table_info(positions)')])
                self.assertEqual(store.con.execute('PRAGMA foreign_keys').fetchone()[0],1)
                self.assertEqual(store.con.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            finally:store.close()

    def test_restore_v3_backup_keeps_current_accounts_and_original_backup_untouched(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name);initialize_profile(folder,'newadmin','虚构新管理员','123456',FIXTURE)
            service=InventoryService(folder);backup_folder=Path(service.settings['backup_directory'])
            old=backup_folder/'inventory_v3.sqlite';shutil.copy2(FIXTURE,old);before=hashlib.sha256(old.read_bytes()).hexdigest()
            with service.store() as store:
                current_user=dict(store.con.execute('SELECT * FROM lan_users').fetchone())
                store.save_product(dict(sku='LATER',name='虚构后增',unit='件',category='产品'),'测试')
                service.restore_inventory(store,current_user,old.name)
                self.assertEqual(store.con.execute('SELECT username FROM lan_users').fetchone()[0],'newadmin')
                self.assertIsNone(store.con.execute("SELECT 1 FROM products WHERE sku='LATER'").fetchone())
                self.assertEqual(store.con.execute('PRAGMA foreign_key_check').fetchall(),[])
                self.assertEqual(store.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertEqual(hashlib.sha256(old.read_bytes()).hexdigest(),before)


if __name__=='__main__':unittest.main()
