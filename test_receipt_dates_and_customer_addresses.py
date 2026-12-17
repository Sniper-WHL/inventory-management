"""Regression checks for backdated receipts and customer address selection."""
import csv
import datetime as dt
import io
import sqlite3
import unittest
from contextlib import closing

import test_inventory_business as helpers
from inventory_contacts import customer_record
from inventory_db import SCHEMA_VERSION,Store
from test_helpers import remove_receipt_and_address_fields


class ReceiptDatesAndCustomerAddressesTests(unittest.TestCase):
    setUp=helpers.BusinessTests.setUp
    tearDown=helpers.BusinessTests.tearDown
    login=helpers.BusinessTests.login
    post=helpers.BusinessTests.post
    body=helpers.BusinessTests.body
    shipbody=helpers.BusinessTests.shipbody
    count=helpers.BusinessTests.count

    def receipt_payload(self,amount,**values):
        return self.body(product_id=self.pid,location='A-01',lot='LOT-A',expiry='2035-01-01',
            production_date='2026-01-01',status='合格',amount=amount,reason='采购入库',**values)

    def current_customer(self):
        return next(row for row in self.client.get('/api/customers').json()['rows']
                    if row['id']==self.customer['id'])

    def save_addresses(self,current,addresses):
        return self.post('customer/save',self.body(id=current['id'],expected_revision=current['revision'],
            values={**current,'addresses':addresses}))

    def test_backdated_receipt_is_applied_once_and_uses_business_date_in_reports(self):
        today=dt.date.today()
        recent=(today-dt.timedelta(days=3)).isoformat()
        earlier=(today-dt.timedelta(days=40)).isoformat()
        self.assertEqual(self.client.get('/api/state').json()['today'],today.isoformat())
        self.assertEqual(self.post('stock/receipt',self.receipt_payload('4',receipt_date=earlier)).status_code,200)
        body=self.receipt_payload('2.5',receipt_date=recent)
        first=self.post('stock/receipt',body)
        self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(self.post('stock/receipt',body).json(),first.json())
        self.assertEqual(self.count(),106500)
        rows=self.client.get('/api/movements').json()['rows']
        self.assertEqual([row['movement_date'] for row in rows],[recent,earlier,today.isoformat()])
        self.assertEqual(rows[0]['created_at'][:10],today.isoformat())
        self.assertEqual({row['position_id'] for row in rows},{self.pos})
        report=self.client.get('/api/report',params={'days':30,'product_id':self.pid}).json()
        self.assertEqual(report['opening'],4000)
        days={row['day']:row for row in report['series']}
        self.assertEqual(days[recent]['inbound'],2500)
        self.assertEqual(days[today.isoformat()]['inbound'],100000)
        self.assertEqual(report['series'][-1]['balance'],106500)
        self.login('admin')
        exported=self.client.get('/api/export/movements')
        records=list(csv.DictReader(io.StringIO(exported.content.decode('utf-8-sig'))))
        self.assertEqual([row['日期'] for row in records],[recent,earlier,today.isoformat()])
        audit=next(row for row in self.client.get('/api/audit').json()['rows'] if row['action']=='入库')
        self.assertIn('入库日期 '+recent,audit['detail'])
        self.assertEqual(audit['time'][:10],today.isoformat())

    def test_invalid_or_future_receipt_date_leaves_inventory_unchanged(self):
        tomorrow=(dt.date.today()+dt.timedelta(days=1)).isoformat()
        for date in ('2026-02-30','2026-11-3',tomorrow):
            with self.subTest(date=date):
                response=self.post('stock/receipt',self.receipt_payload('1',receipt_date=date))
                self.assertEqual(response.status_code,400,response.text)
                self.assertIn('入库日期',response.json()['error'])
        self.assertEqual(self.count(),100000)
        self.assertEqual(self.client.get('/api/movements').json()['count'],1)

    def test_customer_addresses_support_add_remove_search_and_legacy_edit(self):
        current=self.current_customer()
        self.assertEqual(current['addresses'],[current['address']])
        saved=self.save_addresses(current,['  虚构一号仓  ','','虚构二号仓\n二楼'])
        self.assertEqual(saved.status_code,200,saved.text)
        current=self.current_customer()
        self.assertEqual(current['addresses'],['虚构一号仓','虚构二号仓\n二楼'])
        self.assertEqual(current['address'],'虚构一号仓')
        self.assertNotIn('addresses_json',current)
        search=self.client.get('/api/customers',params={'search':'虚构二号仓'}).json()['rows']
        self.assertEqual([row['id'] for row in search],[current['id']])
        legacy={key:value for key,value in current.items() if key!='addresses'}
        legacy['address']='旧页面更新第一地址'
        result=self.post('customer/save',self.body(id=current['id'],expected_revision=current['revision'],values=legacy))
        self.assertEqual(result.status_code,200,result.text)
        current=self.current_customer()
        self.assertEqual(current['addresses'],[legacy['address'],'虚构二号仓\n二楼'])
        self.assertEqual(self.save_addresses(current,[123]).status_code,400)
        self.assertEqual(self.current_customer()['revision'],current['revision'])
        self.assertEqual(self.save_addresses(current,[]).status_code,200)
        self.assertEqual(self.current_customer()['addresses'],[])
        self.assertEqual(self.current_customer()['address'],'')

    def test_selected_shipping_address_survives_later_customer_changes(self):
        original=self.current_customer()
        self.assertEqual(self.save_addresses(original,['虚构甲仓','虚构乙仓']).status_code,200)
        current=self.current_customer()
        body=self.shipbody()
        body['expected_customer']=current['revision']
        body['values']['address']=current['addresses'][1]
        preview=self.post('shipment/preview',body)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertIn('虚构乙仓',preview.json()['html'])
        self.assertNotIn('虚构甲仓',preview.json()['html'])
        body['preview_hash']=preview.json()['preview_hash']
        issued=self.post('shipment/create',body)
        self.assertEqual(issued.status_code,200,issued.text)
        sid=issued.json()['id']
        orig_pdf=self.client.get('/api/shipment/pdf',params={'id':sid}).content
        self.assertEqual(self.save_addresses(current,['虚构新仓']).status_code,200)
        doc=self.client.get('/api/shipment/detail',params={'id':sid}).json()['document']
        self.assertEqual(doc['address'],'虚构乙仓')
        self.assertEqual(self.client.get('/api/shipment/pdf',params={'id':sid}).content,orig_pdf)

    def test_v12_upgrade_preserves_existing_address_and_recorded_dates(self):
        legacy=self.root/'v12-copy.sqlite'
        with self.service.store() as store:
            store.backup(legacy)
        with closing(sqlite3.connect(legacy)) as original:
            remove_receipt_and_address_fields(original)
            original.execute('PRAGMA user_version=12')
            original.commit()
        upgraded=Store(legacy).open()
        try:
            self.assertEqual(upgraded.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            customer=customer_record(upgraded.con.execute('SELECT * FROM customers').fetchone())
            self.assertEqual(customer['addresses'],[self.customer['address']])
            row=upgraded.movements()[0]
            self.assertEqual(row['movement_date'],row['created_at'][:10])
            self.assertEqual(upgraded.position(self.pos)['amount'],100000)
            with closing(sqlite3.connect(upgraded.migration_backup)) as saved:
                self.assertEqual(saved.execute('PRAGMA user_version').fetchone()[0],12)
        finally:
            upgraded.close()
