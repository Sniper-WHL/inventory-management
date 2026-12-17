import datetime as dt
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from inventory_db import Store
from inventory_reports import activity_report, stock_summary, report_csv_rows

TODAY = dt.date(2026,11,2)


class InventoryReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'reports.sqlite'
        self.store=Store.create(self.path)
        self.pid=self.store.save_product(dict(sku='A',name='商品甲',category='产品',unit='件',minimum='5'),'测试')

    def tearDown(self):
        self.store.close(); self.tmp.cleanup()

    def test_attention_preserves_distinct_locations_for_same_product_and_lot(self):
        for location,amount in [('仓1','3'),('仓2','4')]:
            self.store.receipt(self.pid,location,'SAME-LOT','2026-11-05','可用',amount,'采购入库','模拟验证')
        self.store.receipt(self.pid,'自定义待检区','SAME-LOT','','待检','1','采购入库','模拟验证',warehouse='不合格品仓库',disposition='待处理')
        summary=stock_summary(self.store.products(),self.store.positions(True),today=TODAY)
        rows=summary['attention']
        self.assertEqual({row['location'] for row in rows},{'仓1','仓2','自定义待检区'})
        self.assertEqual(len({row['position_id'] for row in rows}),3)
        self.assertTrue(all(row['lot']=='SAME-LOT' for row in rows))
        self.assertEqual(next(row['warehouse'] for row in rows if row['location']=='自定义待检区'),'不合格品仓库')
        self.assertEqual(summary['shortages'],[])

    def receipt(self,quantity='10',day='2026-09-01',location='A',lot='',expiry='',status='可用',pid=None):
        with patch('inventory_db.timestamp',return_value=day+' 12:00:00'):
            self.store.receipt(pid or self.pid,location,lot,expiry,status,quantity,'采购入库','测试')

    def test_history_includes_opening_balance_adjustment_and_days_without_movements(self):
        self.receipt()
        pos=self.store.positions()[0]['id']
        with patch('inventory_db.timestamp',return_value='2026-10-28 12:00:00'):
            self.store.issue(pos,'3','销售发货','测试')
        with patch('inventory_db.timestamp',return_value='2026-10-29 12:00:00'):
            self.store.count(pos,'5','盘点','测试')
        self.receipt('2',day='2026-11-01',location='B')
        self.receipt('4',day='2026-11-03',location='B')
        report=activity_report(self.store,7,self.pid,today=TODAY)
        self.assertEqual(report['opening'],10000)
        self.assertEqual([r['balance'] for r in report['series']],[10000,7000,5000,5000,5000,7000,7000])
        self.assertEqual(report['series'][2]['adjustment'],-2000)
        self.assertEqual(report['purposes'],[dict(reason='销售发货',value=3000)])
        self.assertEqual(list(report_csv_rows(report))[-1],['2026-11-02','0','0','0','7','件'])

    def test_mixed_products_use_counts_and_never_add_incompatible_units(self):
        pid2=self.store.save_product(dict(sku='B',name='商品乙',category='产品',unit='米'),'测试')
        self.receipt('1',day='2026-11-02')
        self.receipt('100',day='2026-11-02',pid=pid2)
        report=activity_report(self.store,7,today=TODAY)
        self.assertFalse(report['quantity_mode'])
        self.assertEqual(report['series'][-1]['inbound'],2)
        self.assertIsNone(report['series'][-1]['balance'])
        self.assertEqual(list(report_csv_rows(report))[-1][-2: ],['','条'])

    def test_location_scopes_opening_and_period_without_sql_wildcards(self):
        self.receipt('10',location="A'%_")
        self.receipt('3',location='B',day='2026-11-02')
        report=activity_report(self.store,7,self.pid,location="A'%_",today=TODAY)
        self.assertEqual(report['opening'],10000)
        self.assertEqual(report['series'][-1]['balance'],10000)
        self.assertEqual(activity_report(self.store,7,self.pid,location="' OR 1=1 --",today=TODAY)['opening'],0)

    def test_day_boundaries_are_inclusive_to_last_second(self):
        self.receipt('1')
        self.store.con.execute("UPDATE movements SET created_at='2026-10-27 00:00:00'")
        self.receipt('2',day='2026-11-02',location='B')
        self.store.con.execute("UPDATE movements SET created_at='2026-11-02 23:59:59' WHERE id=2")
        report=activity_report(self.store,7,self.pid,today=TODAY)
        self.assertEqual(report['series'][0]['inbound'],1000)
        self.assertEqual(report['series'][-1]['inbound'],2000)

    def test_all_expiry_buckets_are_exclusive_and_zero_stock_is_ignored(self):
        for offset in (-1,0,30,31,60,61,90,91):
            self.receipt('1',lot=str(offset),expiry=(TODAY+dt.timedelta(days=offset)).isoformat())
        self.receipt('1',lot='none')
        self.receipt('1',lot='zero',expiry='2000-01-01')
        zero=next(row for row in self.store.positions() if row['lot']=='zero')
        self.store.count(zero['id'],'0','盘点','测试')
        summary=stock_summary(self.store.products(),self.store.positions(include_zero=True),today=TODAY)
        self.assertEqual(list(summary['expiry'].values()),[1,2,2,2,1,1])
        self.assertEqual(sum(summary['expiry'].values()),9)
        self.assertEqual(summary['available'][self.pid],8000)

    def test_shortage_uses_only_available_unexpired_stock_and_not_location_threshold(self):
        self.receipt('2')
        self.receipt('10',lot='pending',status='待检')
        self.receipt('20',lot='old',expiry='2000-01-01')
        summary=stock_summary(self.store.products(),self.store.positions(),today=TODAY)
        self.assertEqual(summary['shortages'][0]['available'],2000)
        self.assertEqual(len(summary['shortages']),1)
        self.assertEqual(summary['total'][self.pid],32000)
        scoped=stock_summary(self.store.products(),self.store.positions(),location='A',today=TODAY)
        self.assertEqual(scoped['shortages'],[])

    def test_product_without_stock_still_appears_as_shortage(self):
        summary=stock_summary(self.store.products(),[],today=TODAY)
        self.assertEqual(summary['shortages'][0]['available'],0)
        self.assertEqual(summary['shortages'][0]['product_id'],self.pid)

    def test_unqualified_stock_all_dispositions_are_pending_without_duplicate_expiry_rows(self):
        for i,disposition in enumerate(['待处理','待退供应商','待报废']):
            self.store.receipt(self.pid,'不合格区',str(i),'','待检','2','采购入库','测试',warehouse='不合格品仓库',disposition=disposition)
        self.store.receipt(self.pid,'不合格区','EXPIRED','2000-01-01','可用','1','采购入库','测试',warehouse='不合格品仓库',disposition='待报废',origin='客户退货')
        self.store.receipt(self.pid,'不合格区','DONE','','损坏','1','采购入库','测试',warehouse='不合格品仓库',disposition='待退供应商')
        zero=next(p for p in self.store.positions() if p['lot']=='DONE')
        self.store.issue(zero['id'],'1','退回供应商','测试',counterparty='虚构供应商')
        self.receipt('10',expiry='2035-01-01')
        before=self.store.revision(),self.store.movement_count()
        summary=stock_summary(self.store.products(),self.store.positions(True),today=TODAY)
        rows=[r for r in summary['attention'] if r['warehouse']=='不合格品仓库']
        self.assertEqual(len(rows),4);self.assertEqual(len({r['position_id'] for r in rows}),4)
        self.assertEqual({r['disposition'] for r in rows},{'待处理','待退供应商','待报废'})
        expired=next(r for r in rows if r['lot']=='EXPIRED')
        self.assertEqual(expired['reasons'],['已过期','待报废']);self.assertEqual(expired['origin'],'客户退货')
        self.assertIn('1 件',expired['detail']);self.assertNotIn('DONE',{r['lot'] for r in rows})
        self.assertEqual(summary['available'][self.pid],10000)
        self.assertEqual((self.store.revision(),self.store.movement_count()),before)

    def test_pending_reminder_disappears_after_transfer_out_of_unqualified_warehouse(self):
        from inventory_business import transfer
        self.store.receipt(self.pid,'不合格区','MOVE','','待检','3','采购入库','测试',warehouse='不合格品仓库',disposition='待处理')
        pos=self.store.positions()[0]
        transfer(self.store,pos['id'],'3','样品仓库','样品区','','合格','复核完成','测试')
        summary=stock_summary(self.store.products(),self.store.positions(True),today=TODAY)
        self.assertFalse(any(r['warehouse']=='不合格品仓库' for r in summary['attention']))

    def test_warehouse_report_counts_quantities_and_negative_count_adjustment(self):
        self.receipt('10',day='2026-11-02')
        good=self.store.positions()[0]
        with patch('inventory_db.timestamp',return_value='2026-11-02 12:00:00'):
            self.store.receipt(self.pid,'不合格区','BAD','','损坏','5','采购入库','测试',warehouse='不合格品仓库',disposition='待报废')
            bad=next(p for p in self.store.positions() if p['lot']=='BAD')
            self.store.issue(bad['id'],'1','报废','测试')
            self.store.count(bad['id'],'2','盘亏','测试')
        report=activity_report(self.store,7,self.pid,today=TODAY,warehouse='不合格品仓库')
        self.assertEqual(report['series'][-1]['inbound'],5000)
        self.assertEqual(report['series'][-1]['outbound'],1000)
        self.assertEqual(report['series'][-1]['adjustment'],-2000)
        self.assertEqual(report['series'][-1]['balance'],2000)
        self.assertEqual(report['record_totals'],{'inbound':1,'outbound':1,'adjustment':1})
        counts=activity_report(self.store,7,today=TODAY,warehouse='不合格品仓库')
        self.assertEqual(counts['series'][-1]['adjustment'],1)
        self.assertEqual(counts['series'][-1]['inbound'],1)
        self.assertEqual(activity_report(self.store,7,today=TODAY)['record_totals']['inbound'],2)
        self.assertEqual(list(report_csv_rows(report))[-1],['2026-11-02','5','1','-2','2','件'])
        with self.assertRaises(ValueError):activity_report(self.store,7,today=TODAY,warehouse="' OR 1=1 --")

    def test_reports_do_not_modify_file_metadata_or_keep_transaction_open(self):
        self.receipt('1',day='2026-11-02')
        before=hashlib.sha256(self.path.read_bytes()).hexdigest(),self.store.info()
        activity_report(self.store,30,self.pid,today=TODAY)
        stock_summary(self.store.products(),self.store.positions(),today=TODAY)
        after=hashlib.sha256(self.path.read_bytes()).hexdigest(),self.store.info()
        self.assertEqual(before,after)
        self.assertFalse(self.store.con.in_transaction)
        with self.assertRaises(ValueError):activity_report(self.store,30,999,today=TODAY)
        self.assertFalse(self.store.con.in_transaction)
        with self.assertRaises(ValueError):activity_report(self.store,8,today=TODAY)


if __name__=='__main__': unittest.main(verbosity=2)
