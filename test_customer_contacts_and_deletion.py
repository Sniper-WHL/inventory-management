"""Fictional checks for multiple contacts and recoverable signed-file deletion."""
import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_inventory_business as business_helpers
from inventory_db import Store,SCHEMA_VERSION


class ContactAndDeletionTests(business_helpers.BusinessTests):
    # Reuse the fictional host helpers, without rerunning the inherited suite.
    __unittest_skip__=False

    def create_signed_file(self):
        sid=self.post('shipment/create',self.shipbody()).json()['id']
        data=self.client.get('/api/shipment/pdf',params={'id':sid}).content
        payload=self.body(shipment_id=sid,filename='模拟签收.pdf',content=base64.b64encode(data).decode())
        response=self.post('shipment/attachment/upload',payload);self.assertEqual(response.status_code,200,response.text)
        aid=response.json()['id']
        with self.service.store() as s:name=s.con.execute('SELECT stored_name FROM shipment_attachments WHERE id=?',(aid,)).fetchone()[0]
        return sid,aid,data,name

    def test_multiple_contacts_edit_search_and_legacy_edit_preserve_others(self):
        contacts=[{'name':'模拟联系人甲','phone':'10001'},{'name':'模拟联系人乙','phone':'20002'}]
        result=self.post('customer/save',self.body(id=self.customer['id'],expected_revision=self.customer['revision'],values={**self.customer,'contacts':contacts}))
        self.assertEqual(result.status_code,200,result.text)
        current=self.client.get('/api/customers?search=20002').json()['rows'][0]
        self.assertEqual(current['contacts'],contacts);self.assertEqual(current['contact'],'模拟联系人甲')
        self.assertNotIn('contacts_json',current)
        legacy={k:v for k,v in current.items() if k!='contacts'};legacy.update(contact='旧页面改甲',phone='30003')
        self.assertEqual(self.post('customer/save',self.body(id=current['id'],expected_revision=current['revision'],values=legacy)).status_code,200)
        current=self.client.get('/api/customers?search=30003').json()['rows'][0]
        self.assertEqual(current['contacts'],[{'name':'旧页面改甲','phone':'30003'},contacts[1]])
        bad=self.post('customer/save',self.body(id=current['id'],expected_revision=current['revision'],values={**current,'contacts':[{'name':'无效','phone':123}]}))
        self.assertEqual(bad.status_code,400)
        self.assertEqual(self.post('customer/save',self.body(id=current['id'],expected_revision=current['revision'],values={**current,'contacts':[]})).status_code,200)
        empty=next(r for r in self.client.get('/api/customers').json()['rows'] if r['id']==current['id'])
        self.assertEqual(empty['contacts'],[]);self.assertEqual(empty['contact'],'');self.assertEqual(empty['phone'],'')

    def test_selected_contact_freezes_on_delivery_without_changing_previous_documents(self):
        first=self.post('shipment/create',self.shipbody()).json()['id']
        old_pdf=self.client.get('/api/shipment/pdf',params={'id':first}).content
        contacts=[{'name':'模拟甲','phone':'10001'},{'name':'模拟乙','phone':'20002'}]
        r=self.post('customer/save',self.body(id=self.customer['id'],expected_revision=self.customer['revision'],values={**self.customer,'contacts':contacts}))
        self.assertEqual(r.status_code,200)
        current=next(r for r in self.client.get('/api/customers').json()['rows'] if r['id']==self.customer['id'])
        self.customer=current
        body=self.shipbody();body['values'].update(contact='模拟乙',phone='20002',address=current['address'])
        second=self.post('shipment/create',body);self.assertEqual(second.status_code,200,second.text)
        doc=self.client.get('/api/shipment/detail',params={'id':second.json()['id']}).json()['document']
        self.assertEqual((doc['contact'],doc['phone'],doc['address']),('模拟乙','20002',current['address']))
        self.assertEqual(self.client.get('/api/shipment/pdf',params={'id':first}).content,old_pdf)

    def test_operator_delete_restore_are_idempotent_and_viewer_cannot_access_deleted(self):
        sid,aid,data,name=self.create_signed_file();original=self.root/'上传合同'/name;trash=original.parent/'已删除'/name
        self.assertEqual(self.post('shipment/attachment/delete',self.body(id=aid)).status_code,400)
        payload=self.body(id=aid,confirmation='删除签收单')
        deleted=self.post('shipment/attachment/delete',payload);self.assertEqual(deleted.status_code,200,deleted.text)
        self.assertEqual(self.post('shipment/attachment/delete',payload).json(),deleted.json())
        self.assertFalse(original.exists());self.assertEqual(trash.read_bytes(),data)
        self.assertEqual(self.client.get('/api/shipment/attachments',params={'id':sid}).json()['rows'],[])
        trash_rows=self.client.get('/api/shipment/attachments',params={'id':sid,'deleted':'1'}).json()['rows']
        self.assertEqual(trash_rows[0]['id'],aid);self.assertTrue(trash_rows[0]['deleted_at'])
        listing=self.client.get('/api/shipments').json()['rows'][0]
        self.assertEqual(listing['attachment_count'],0);self.assertEqual(listing['deleted_attachment_count'],1)
        self.login('viewer')
        self.assertEqual(self.client.get('/api/shipment/attachment/file',params={'id':aid}).status_code,404)
        self.assertEqual(self.client.get('/api/shipment/attachments',params={'id':sid,'deleted':'1'}).status_code,403)
        for route in ['delete','restore']:
            self.assertEqual(self.post('shipment/attachment/'+route,self.body(id=aid,confirmation='删除签收单')).status_code,403)
        self.login('operator');restore=self.body(id=aid)
        done=self.post('shipment/attachment/restore',restore);self.assertEqual(done.status_code,200,done.text)
        self.assertEqual(self.post('shipment/attachment/restore',restore).json(),done.json())
        self.assertEqual(original.read_bytes(),data);self.assertFalse(trash.exists())
        self.assertEqual(self.client.get('/api/shipment/attachment/file',params={'id':aid}).content,data)
        self.assertEqual(self.count(),98000)

    def test_failed_delete_rolls_back_database_and_file_move(self):
        sid,aid,data,name=self.create_signed_file();original=self.root/'上传合同'/name
        with patch('inventory_lan_core.describe_success',side_effect=RuntimeError('虚构失败')):
            response=self.post('shipment/attachment/delete',self.body(id=aid,confirmation='删除签收单'))
            self.assertEqual(response.status_code,500)
        self.assertEqual(original.read_bytes(),data)
        self.assertEqual(self.client.get('/api/shipment/attachment/file',params={'id':aid}).content,data)
        with self.service.store() as s:self.assertEqual(s.con.execute('SELECT deleted_at FROM shipment_attachments WHERE id=?',(aid,)).fetchone()[0],'')

    def test_new_upload_does_not_reuse_deleted_file_and_backup_restores_file_access(self):
        self.login('admin');sid,aid,data,name=self.create_signed_file()
        self.assertEqual(self.post('backup/run',{}).status_code,200);backup=self.client.get('/api/backups').json()['files'][0]['name']
        self.assertEqual(self.post('shipment/attachment/delete',self.body(id=aid,confirmation='删除签收单')).status_code,200)
        new=self.post('shipment/attachment/upload',self.body(shipment_id=sid,filename='第二份.pdf',content=base64.b64encode(data).decode()))
        self.assertEqual(new.status_code,200,new.text)
        self.assertEqual((self.root/'上传合同'/'已删除'/name).read_bytes(),data)
        with self.service.store() as s:
            user=dict(s.con.execute("SELECT * FROM lan_users WHERE username='admin'").fetchone())
            self.service.restore_inventory(s,user,backup)
        self.login('viewer')
        self.assertEqual(self.client.get('/api/shipment/attachment/file',params={'id':aid}).content,data)
        self.assertEqual(self.count(),98000)

    def test_v8_upgrade_preserves_contacts_files_and_signed_documents(self):
        sid,aid,data,name=self.create_signed_file();target=self.root/'虚构v8.sqlite'
        with self.service.store() as s:s.backup(target)
        with closing(sqlite3.connect(target)) as con:
            from test_helpers import remove_shipment_corrections
            remove_shipment_corrections(con)
            con.execute('ALTER TABLE customers DROP COLUMN contacts_json')
            for key in ['deleted_at','deleted_by','purged_at','purged_by']:con.execute('ALTER TABLE shipment_attachments DROP COLUMN '+key)
            con.execute('PRAGMA user_version=8');con.commit()
            originals={t:con.execute('SELECT * FROM '+t+' ORDER BY id').fetchall() for t in ['customers','shipment_attachments','shipments','movements','lan_users']}
            columns={t:','.join(r[1] for r in con.execute('PRAGMA table_info('+t+')')) for t in originals}
        upgraded=Store(target).open()
        try:
            self.assertEqual(upgraded.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            for table,rows in originals.items():self.assertEqual([tuple(r) for r in upgraded.con.execute('SELECT '+columns[table]+' FROM '+table+' ORDER BY id')],rows)
            contacts=json.loads(upgraded.con.execute('SELECT contacts_json FROM customers').fetchone()[0])
            self.assertEqual(contacts,[{'name':self.customer['contact'],'phone':self.customer['phone']}])
            self.assertEqual(upgraded.con.execute('SELECT deleted_at FROM shipment_attachments').fetchone()[0],'')
            with closing(sqlite3.connect(upgraded.migration_backup)) as old:self.assertEqual(old.execute('PRAGMA user_version').fetchone()[0],8)
        finally:upgraded.close()


# Inheritance supplies setup/helpers; explicitly hide the inherited test methods.
for _name in list(vars(business_helpers.BusinessTests)):
    if _name.startswith('test_') and _name not in vars(ContactAndDeletionTests):setattr(ContactAndDeletionTests,_name,None)
