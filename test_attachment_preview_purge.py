"""Fictional signed-image preview, irreversible file removal and rollback checks."""
import base64
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import shutil
import sqlite3
from unittest.mock import patch

from PIL import Image
import test_customer_contacts_and_deletion as helpers
from inventory_db import Store,SCHEMA_VERSION
from inventory_attachments import render_image_preview


class AttachmentPreviewPurgeTests(helpers.ContactAndDeletionTests):
    def deleted_file(self):
        sid,aid,data,name=self.create_signed_file()
        response=self.post('shipment/attachment/delete',self.body(id=aid,confirmation='删除签收单'))
        self.assertEqual(response.status_code,200,response.text)
        return sid,aid,data,name

    def purge(self,aid,**values):
        return self.post('shipment/attachment/purge',self.body(id=aid,confirmation='永久删除签收单',**values))

    def test_image_preview_is_authenticated_with_escaped_filename_and_pdf_stays_native(self):
        sid,aid,pdf,_=self.create_signed_file()
        self.assertEqual(self.client.get('/api/shipment/attachment/view',params={'id':aid}).content,pdf)
        for extension,kind in [('png','PNG'),('jpg','JPEG')]:
            content=io.BytesIO();Image.new('RGB',(80,180),'#557799').save(content,format=kind)
            filename='模拟图片 & 姓名.'+extension
            response=self.post('shipment/attachment/upload',self.body(shipment_id=sid,filename=filename,content=base64.b64encode(content.getvalue()).decode()))
            self.assertEqual(response.status_code,200,response.text);image_id=response.json()['id']
            self.login('viewer')
            preview=self.client.get('/api/shipment/attachment/view',params={'id':image_id})
            self.assertEqual(preview.status_code,200);self.assertIn('text/html',preview.headers['content-type'])
            self.assertIn('/assets/attachment.css',preview.text)
            self.assertIn('src="/api/shipment/attachment/file?id='+str(image_id)+'"',preview.text)
            self.assertIn('模拟图片 &amp; 姓名',preview.text)
            self.assertEqual(self.client.get('/api/shipment/attachment/file',params={'id':image_id}).content,content.getvalue())
            self.login('operator')
        self.assertEqual(self.client.get('/assets/attachment.css').status_code,200)
        malicious=render_image_preview(1,'<script>alert("x")</script>.png')
        self.assertNotIn('<script>',malicious);self.assertIn('&lt;script&gt;',malicious)
        self.client.cookies.clear()
        self.assertEqual(self.client.get('/api/shipment/attachment/view',params={'id':image_id}).status_code,401)

    def test_operator_purge_requires_deleted_state_and_confirmation_and_is_retry_safe(self):
        sid,aid,data,name=self.create_signed_file();before=self.client.get('/api/shipment/pdf',params={'id':sid}).content
        original=self.root/'上传合同'/name;trash=original.parent/'已删除'/name
        self.assertEqual(self.purge(aid).status_code,400);self.assertEqual(original.read_bytes(),data)
        self.assertEqual(self.post('shipment/attachment/delete',self.body(id=aid,confirmation='删除签收单')).status_code,200)
        self.assertEqual(self.post('shipment/attachment/purge',self.body(id=aid)).status_code,400)
        payload=self.body(id=aid,confirmation='永久删除签收单')
        response=self.post('shipment/attachment/purge',payload);self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.post('shipment/attachment/purge',payload).json(),response.json())
        self.assertEqual(self.purge(aid).status_code,200)
        self.assertFalse(original.exists());self.assertFalse(trash.exists())
        rows=self.client.get('/api/shipment/attachments',params={'id':sid,'deleted':'1'}).json()
        self.assertEqual(rows,{'rows':[],'deleted_count':0})
        shipment=self.client.get('/api/shipments').json()['rows'][0]
        self.assertEqual((shipment['attachment_count'],shipment['deleted_attachment_count']),(0,0))
        self.assertEqual(self.post('shipment/attachment/restore',self.body(id=aid)).status_code,400)
        for endpoint in ['file','view']:
            self.assertEqual(self.client.get('/api/shipment/attachment/'+endpoint,params={'id':aid}).status_code,404)
        self.assertEqual(self.count(),98000)
        self.assertEqual(self.client.get('/api/shipment/pdf',params={'id':sid}).content,before)
        self.login('admin');audit=self.client.get('/api/audit').json()['rows']
        self.assertTrue(any(r['action']=='永久删除签收单' and '模拟签收.pdf' in r['detail'] for r in audit))

    def test_viewer_cannot_purge_and_admin_can(self):
        sid,aid,data,name=self.deleted_file();path=self.root/'上传合同'/'已删除'/name
        self.login('viewer');self.assertEqual(self.purge(aid).status_code,403)
        self.assertEqual(path.read_bytes(),data)
        self.login('admin');self.assertEqual(self.purge(aid).status_code,200)
        self.assertFalse(path.exists())

    def test_failed_audit_restores_file_and_keeps_it_recoverable(self):
        sid,aid,data,name=self.deleted_file();path=self.root/'上传合同'/'已删除'/name
        payload=self.body(id=aid,confirmation='永久删除签收单')
        with patch('inventory_lan_core.describe_success',side_effect=RuntimeError('模拟失败')):
            response=self.post('shipment/attachment/purge',payload);self.assertEqual(response.status_code,500)
        self.assertEqual(path.read_bytes(),data)
        with self.service.store() as s:self.assertEqual(s.con.execute('SELECT purged_at FROM shipment_attachments WHERE id=?',(aid,)).fetchone()[0],'')
        self.assertEqual(self.post('shipment/attachment/purge',payload).status_code,200)
        self.assertFalse(path.exists())

    def test_partial_file_failure_rolls_back_prior_unlink_and_database(self):
        sid,aid,data,name=self.deleted_file();original=self.root/'上传合同'/name;trash=original.parent/'已删除'/name
        shutil.copy2(trash,original);unlink=Path.unlink
        def fail_one(path,*args,**kwargs):
            if path==trash:raise PermissionError('模拟文件被占用')
            return unlink(path,*args,**kwargs)
        with patch.object(Path,'unlink',fail_one):
            response=self.purge(aid);self.assertEqual(response.status_code,400,response.text)
        self.assertEqual(original.read_bytes(),data);self.assertEqual(trash.read_bytes(),data)
        with self.service.store() as s:self.assertEqual(s.con.execute('SELECT purged_at FROM shipment_attachments WHERE id=?',(aid,)).fetchone()[0],'')
        self.assertEqual(self.purge(aid).status_code,200)
        self.assertFalse(original.exists());self.assertFalse(trash.exists())

    def test_reupload_never_reuses_purged_id_or_filename(self):
        sid,aid,data,name=self.deleted_file();self.assertEqual(self.purge(aid).status_code,200)
        response=self.post('shipment/attachment/upload',self.body(shipment_id=sid,filename='新版签收.pdf',content=base64.b64encode(data).decode()))
        self.assertEqual(response.status_code,200,response.text);new_id=response.json()['id']
        self.assertGreater(new_id,aid)
        with self.service.store() as s:new_name=s.con.execute('SELECT stored_name FROM shipment_attachments WHERE id=?',(new_id,)).fetchone()[0]
        self.assertNotEqual(new_name,name)
        self.assertEqual(self.client.get('/api/shipment/attachment/file',params={'id':aid}).status_code,404)
        self.assertEqual(self.client.get('/api/shipment/attachment/file',params={'id':new_id}).content,data)
        self.assertEqual(self.count(),98000)

    def test_purge_checks_changed_files_and_allows_cleaning_missing_files(self):
        sid,aid,data,name=self.deleted_file();path=self.root/'上传合同'/'已删除'/name
        path.write_bytes(b'changed outside software')
        self.assertEqual(self.purge(aid).status_code,400)
        self.assertEqual(path.read_bytes(),b'changed outside software')
        path.unlink();self.assertEqual(self.purge(aid).status_code,200)
        self.assertEqual(self.client.get('/api/shipment/attachments',params={'id':sid,'deleted':'1'}).json()['rows'],[])

    def test_v9_upgrade_preserves_attachments_and_contacts_with_original_backup(self):
        sid,aid,data,name=self.deleted_file();target=self.root/'虚构v9.sqlite'
        with self.service.store() as s:s.backup(target)
        with closing(sqlite3.connect(target)) as con:
            for key in ['purged_at','purged_by']:con.execute('ALTER TABLE shipment_attachments DROP COLUMN '+key)
            from test_helpers import remove_shipment_corrections
            remove_shipment_corrections(con)
            con.execute('PRAGMA user_version=9');con.commit()
            originals={t:con.execute('SELECT * FROM '+t+' ORDER BY id').fetchall() for t in ['customers','shipment_attachments','shipments','movements','lan_users']}
            columns={t:','.join(r[1] for r in con.execute('PRAGMA table_info('+t+')')) for t in originals}
        upgraded=Store(target).open()
        try:
            self.assertEqual(upgraded.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            for table,rows in originals.items():self.assertEqual([tuple(r) for r in upgraded.con.execute('SELECT '+columns[table]+' FROM '+table+' ORDER BY id')],rows)
            self.assertEqual(tuple(upgraded.con.execute('SELECT purged_at,purged_by FROM shipment_attachments').fetchone()),('',''))
            with closing(sqlite3.connect(upgraded.migration_backup)) as old:self.assertEqual(old.execute('PRAGMA user_version').fetchone()[0],9)
        finally:upgraded.close()
        self.assertEqual((self.root/'上传合同'/'已删除'/name).read_bytes(),data)


for _name in dir(helpers.ContactAndDeletionTests):
    if _name.startswith('test_') and _name not in vars(AttachmentPreviewPurgeTests):setattr(AttachmentPreviewPurgeTests,_name,None)
