"""LAN authorization and multi-user integrity tests; fictional temporary data only."""
import base64
import concurrent.futures
import hashlib
import json
import socket
import ssl
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from inventory_lan_core import InventoryService,initialize_profile,ProfileLock
from inventory_lan_api import create_app
from inventory_server import ServerRunner,ServerWindow
from inventory_version import APP_VERSION
import inventory_lan_auth as auth

PASSWORD='Fictional inventory test phrase 2026!'
SECOND='Another fictional test phrase 2026!'


class LANTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.folder=Path(self.tmp.name)/'主机';self.folder.mkdir()
        initialize_profile(self.folder,'admin','虚构管理员',PASSWORD)
        self.service=InventoryService(self.folder)
        with self.service.store() as store:
            auth.create_user(store.con,'operator','虚构操作员',PASSWORD,'operator',False)
            auth.create_user(store.con,'viewer','虚构查看员',PASSWORD,'viewer',False)
        self.client=TestClient(create_app(self.service,local_http_test=True));self.client.__enter__()
        self.login('admin')

    def tearDown(self):
        self.client.__exit__(None,None,None);self.tmp.cleanup()

    def login(self,username,password=PASSWORD):
        response=self.client.post('/api/auth/login',headers={'Origin':'http://testserver'},json={'username':username,'password':password})
        self.assertEqual(response.status_code,200,response.text)
        self.csrf=response.json()['csrf'];self.user=response.json()['user']
        return response

    def post(self,path,body=None,**headers):
        return self.client.post('/api/'+path,json=body or {},headers={'Origin':'http://testserver','X-CSRF-Token':self.csrf,**headers})

    def state(self):
        response=self.client.get('/api/state');self.assertEqual(response.status_code,200,response.text);return response.json()

    def payload(self,**values):return {'request_id':str(uuid.uuid4()),'generation':self.state()['generation'],**values}

    def product(self):
        body=self.payload(values={'sku':'LAN-001','name':'虚构测试商品','category':'产品','unit':'件','minimum':'5'})
        result=self.post('product/save',body);self.assertEqual(result.status_code,200,result.text);return result.json()['id']

    def receive(self,pid,amount='10'):
        body=self.payload(product_id=pid,location='虚构仓库',lot='LOT-A',expiry='2035-01-01',status='可用',amount=amount,reason='采购入库')
        result=self.post('stock/receipt',body);self.assertEqual(result.status_code,200,result.text)
        return self.state()['positions'][0]['id']

    def test_no_remote_setup_or_anonymous_inventory_and_no_password_plaintext(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.assertEqual(self.client.post('/api/setup',json={},headers={'Origin':'http://testserver'}).status_code,401)
        with self.service.store() as store:
            row=store.con.execute("SELECT password_hash FROM lan_users WHERE username='admin'").fetchone()
            self.assertTrue(row[0].startswith('$argon2id$'))
        self.assertNotIn(PASSWORD.encode(),(self.folder/'inventory.sqlite').read_bytes())

    def test_viewer_and_operator_permissions_are_checked_on_server(self):
        for name in ('viewer','operator'):
            self.login(name)
            for path in ('users','backups','audit','export/stock','export/movements','backup/download?name=inventory.sqlite','import/template'):
                with self.subTest(user=name,path=path):self.assertEqual(self.client.get('/api/'+path).status_code,403)
            for path in ('users/save','backup/location','backup/restore','backup/run','import/preview','import/apply','product/remove','product/restore'):
                with self.subTest(user=name,path=path):self.assertEqual(self.post(path).status_code,403)
            if name=='viewer':
                for path in ('product/save','stock/receipt','stock/issue','stock/count'):self.assertEqual(self.post(path).status_code,403)
            else:self.product()

    def test_csrf_origin_and_host_checks(self):
        self.assertEqual(self.post('backup/run',**{'X-CSRF-Token':''}).status_code,403)
        self.assertEqual(self.post('backup/run',**{'Origin':'https://attacker.invalid'}).status_code,403)
        self.assertEqual(self.client.get('/api/state',headers={'Host':'attacker.invalid'}).status_code,403)
        self.assertEqual(self.post('auth/login',{'username':'admin','password':PASSWORD},**{'Origin':'null'}).status_code,403)
        self.assertEqual(self.client.get('/').headers['x-frame-options'],'DENY')

    def test_login_attempts_are_throttled_and_survive_new_service(self):
        self.client.cookies.clear()
        codes=[self.post('auth/login',{'username':'unknown','password':'wrong'}).status_code for _ in range(7)]
        self.assertEqual(codes,[401]*6+[429])
        other=InventoryService(self.folder)
        with other.store() as store:
            with self.assertRaises(auth.AccessError) as raised:auth.login(store.con,'unknown','wrong','testclient')
            self.assertEqual(raised.exception.status,429)

    def test_operation_identity_is_login_user_and_retries_are_not_duplicated(self):
        pid=self.product();pos=self.receive(pid);self.login('operator')
        body=self.payload(position_id=pos,amount='3',reason='生产领用',operator='伪造管理员')
        first=self.post('stock/issue',body);second=self.post('stock/issue',body)
        self.assertEqual((first.status_code,second.status_code),(200,200))
        self.assertEqual(self.state()['positions'][0]['quantity'],'7')
        row=self.client.get('/api/movements').json()['rows'][0]
        self.assertEqual(row['operator'],'虚构操作员 (operator)')
        self.assertEqual(self.post('stock/issue',{**body,'amount':'4'}).status_code,400)

    def test_concurrent_issues_cannot_make_negative_inventory(self):
        pid=self.product();pos=self.receive(pid)
        bodies=[self.payload(position_id=pos,amount='8',reason='生产领用') for _ in range(2)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda body:self.post('stock/issue',body),bodies))
        self.assertEqual(sorted(r.status_code for r in responses),[200,400])
        self.assertEqual(self.state()['positions'][0]['quantity'],'2')

    def test_stale_product_and_count_updates_are_rejected(self):
        pid=self.product();old=self.state()['products'][0];pos=self.receive(pid)
        changed={k:old.get(k,'') for k in ('sku','name','model','brand','category','unit','minimum','notes')};changed['name']='已修改'
        body=self.payload(id=pid,values=changed,expected_product=old)
        self.assertEqual(self.post('product/save',body).status_code,200)
        stale=self.payload(id=pid,values={**changed,'name':'过期窗口'},expected_product=old)
        self.assertEqual(self.post('product/save',stale).status_code,400)
        self.receive(pid,'1')
        self.assertEqual(self.post('stock/count',self.payload(position_id=pos,amount='10',reason='测试',expected_amount='10000')).status_code,400)

    def test_disable_and_reset_invalidate_sessions_and_force_password_change(self):
        self.login('operator');cookie=self.client.cookies.get('inventory_session')
        self.login('admin')
        target=[u for u in self.client.get('/api/users').json()['users'] if u['username']=='operator'][0]
        self.assertEqual(self.post('users/save',{'id':target['id'],'active':0,'current_password':PASSWORD}).status_code,200)
        current=self.client.cookies.get('inventory_session');self.client.cookies.set('inventory_session',cookie,domain='testserver.local',path='/')
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.client.cookies.set('inventory_session',current,domain='testserver.local',path='/')
        self.assertEqual(self.post('users/save',{'id':target['id'],'active':1,'password':SECOND,'current_password':PASSWORD}).status_code,200)
        self.login('operator',SECOND)
        self.assertEqual(self.client.get('/api/state').status_code,428)
        self.assertEqual(self.post('auth/password',{'current_password':SECOND,'new_password':PASSWORD+' new'}).status_code,200)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.login('operator',PASSWORD+' new');self.state()

    def test_last_admin_cannot_be_disabled_and_admin_changes_require_password(self):
        uid=self.user['id']
        self.assertEqual(self.post('users/save',{'id':uid,'active':0,'current_password':PASSWORD}).status_code,400)
        self.assertEqual(self.post('users/save',{'username':'newuser','display_name':'虚构','role':'admin','password':SECOND,'current_password':'wrong'}).status_code,403)

    def test_sessions_expire_and_logout_revokes_token(self):
        token=self.client.cookies.get('inventory_session')
        with self.service.store() as store:store.con.execute('UPDATE lan_sessions SET expires=0 WHERE token_hash=?',(auth.digest(token),))
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.login('admin');token=self.client.cookies.get('inventory_session')
        self.assertEqual(self.post('auth/logout').status_code,200)
        self.client.cookies.set('inventory_session',token,domain='testserver.local',path='/')
        self.assertEqual(self.client.get('/api/state').status_code,401)

    def test_import_preview_atomic_apply_and_retry(self):
        content='商品编码,商品名称,类别,基础单位\nIMP-1,虚构导入,产品,件\n'.encode('utf-8-sig')
        preview=self.post('import/preview',{'filename':'虚构.csv','content':base64.b64encode(content).decode(),'mode':'商品资料'})
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertTrue(preview.json()['can_import'])
        body=self.payload(token=preview.json()['token'])
        result=self.post('import/apply',body);self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.post('import/apply',body).status_code,200)
        self.assertEqual(len(self.state()['products']),1)
        self.assertTrue(list((self.folder/'导入前备份').glob('*.sqlite')))
        rows=[r for r in self.client.get('/api/audit').json()['rows'] if r['action']=='批量导入']
        self.assertEqual(len(rows),1);self.assertIn('成功导入 1 行',rows[0]['detail'])
        self.assertNotIn(body['request_id'],rows[0]['detail']);self.assertNotIn(body['token'],rows[0]['detail'])

    def test_product_removal_uses_verified_backup_and_retry_receipt(self):
        pid=self.product();details=self.client.get('/api/product/detail?id='+str(pid)).json()
        body=self.payload(id=pid,reason='虚构测试',revision=details['revision'],action='delete')
        result=self.post('product/remove',body);self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.post('product/remove',body).status_code,200)
        self.assertEqual(self.state()['products'],[])
        self.assertTrue(list((self.folder/'操作前备份').glob('*.sqlite')))
        rows=self.client.get('/api/audit').json()['rows']
        created=next(r for r in rows if r['action']=='新增商品')
        deleted=[r for r in rows if r['action']=='删除商品']
        self.assertEqual(len(deleted),1)
        self.assertIn('虚构测试商品',created['detail']);self.assertIn('虚构测试商品',deleted[0]['detail']);self.assertNotIn('LAN-001',created['detail']);self.assertNotIn('LAN-001',deleted[0]['detail'])
        self.assertNotIn(body['request_id'],deleted[0]['detail'])

    def test_edited_archived_restored_product_audit_keeps_operation_names(self):
        pid=self.product();pos=self.receive(pid)
        old=self.state()['products'][0]
        values={k:old.get(k,'') for k in ('sku','name','model','brand','category','unit','minimum','notes')}
        values['name']='虚构修改后商品'
        changed=self.post('product/save',self.payload(id=pid,values=values,expected_product=old))
        self.assertEqual(changed.status_code,200,changed.text)
        issued=self.post('stock/issue',self.payload(position_id=pos,amount='10',reason='样品赠送'))
        self.assertEqual(issued.status_code,200,issued.text)
        for route,action in [('product/remove','archive'),('product/restore','restore')]:
            details=self.client.get('/api/product/detail?id='+str(pid)).json()
            result=self.post(route,self.payload(id=pid,reason='虚构验证',revision=details['revision'],action=action))
            self.assertEqual(result.status_code,200,result.text)
        rows=self.client.get('/api/audit').json()['rows']
        for action in ('修改商品','停用商品','恢复商品'):
            row=next(r for r in rows if r['action']==action)
            self.assertIn('虚构修改后商品',row['detail']);self.assertNotIn('LAN-001',row['detail'])
        created=next(r for r in rows if r['action']=='新增商品')
        self.assertIn(old['name'],created['detail']);self.assertNotIn(values['name'],created['detail'])

    def test_legacy_audit_is_readable_without_rewriting_original_evidence(self):
        request_id=str(uuid.uuid4());legacy='请求 '+request_id
        with self.service.store() as store:
            for action in ('入库','出库','盘点调整','保存商品','保存客户','仓库划转','发货开单','批量导入','product/remove','product/restore'):
                auth.audit(store.con,'虚构历史人员',action,legacy,'本机')
            auth.audit(store.con,'虚构历史人员','人工说明','请求 核对批号','本机')
            before=[tuple(r) for r in store.con.execute('SELECT * FROM lan_audit ORDER BY id')]
        rows=self.client.get('/api/audit').json()['rows']
        old_rows=[r for r in rows if r['actor']=='虚构历史人员']
        self.assertEqual(len(old_rows),11)
        for row in old_rows:
            self.assertNotIn(request_id,row['detail']);self.assertFalse(row['action'].startswith('product/'))
            if row['action']=='人工说明':self.assertEqual(row['detail'],'请求 核对批号')
            else:self.assertTrue(row['detail'].startswith('已'),row)
        with self.service.store() as store:
            self.assertEqual([tuple(r) for r in store.con.execute('SELECT * FROM lan_audit ORDER BY id')],before)
        self.login('viewer');self.assertEqual(self.client.get('/api/audit').status_code,403)

    def test_changing_backup_destination_creates_copy_without_business_changes(self):
        self.product();self.assertEqual(self.post('backup/run').status_code,200)
        old=Path(self.service.settings['backup_directory']);oldfiles=list(old.glob('*.sqlite'))
        new=self.folder/'自选位置';new.mkdir()
        self.assertEqual(self.post('backup/location',{'directory':str(new)}).status_code,200)
        self.assertTrue(list(new.glob('*.sqlite')));self.assertTrue(all(p.exists() for p in oldfiles))
        from inventory_paths import read_host_settings
        self.assertEqual(read_host_settings(self.folder)['backup_directory'],str(new))

    def test_restore_preserves_current_accounts_and_invalidates_old_requests(self):
        pid=self.product();pos=self.receive(pid);generation=self.state()['generation']
        self.assertEqual(self.post('backup/run').status_code,200)
        backup=self.client.get('/api/backups').json()['files'][0]['name']
        self.receive(pid,'5')
        target=[u for u in self.client.get('/api/users').json()['users'] if u['username']=='operator'][0]
        self.assertEqual(self.post('users/save',{'id':target['id'],'active':0,'current_password':PASSWORD}).status_code,200)
        result=self.post('backup/restore',{'name':backup,'confirmation':'恢复库存','current_password':PASSWORD})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.login('admin');self.assertEqual(self.state()['positions'][0]['quantity'],'10')
        current=[u for u in self.client.get('/api/users').json()['users'] if u['username']=='operator'][0]
        self.assertEqual(current['active'],0)
        body=self.payload(position_id=pos,amount='1',reason='生产领用');body['generation']=generation
        self.assertEqual(self.post('stock/issue',body).status_code,400)
        self.assertTrue(list((self.folder/'恢复前备份').glob('*.sqlite')))

    def test_path_traversal_and_html_values_do_not_expose_host_files(self):
        self.assertNotEqual(self.client.get('/assets/../inventory.sqlite').status_code,200)
        self.assertEqual(self.client.get('/api/backup/download?name=../inventory.sqlite').status_code,400)
        self.assertEqual(self.post('import/preview',{'filename':'../evil.csv','mode':'商品资料','content':''}).status_code,400)
        self.assertEqual(self.client.get('/api/users').status_code,200)
        self.assertNotIn('password_hash',self.client.get('/api/users').text)

    def test_second_server_cannot_use_same_profile(self):
        other=ProfileLock(self.folder)
        with self.assertRaises(ValueError):other.acquire()
        self.assertIsNone(other.stream)

    def test_background_refresh_does_not_extend_idle_session(self):
        token=self.client.cookies.get('inventory_session')
        with self.service.store() as store:
            store.con.execute('UPDATE lan_sessions SET expires=? WHERE token_hash=?',(time.time()+120,auth.digest(token)))
            before=store.con.execute('SELECT expires FROM lan_sessions WHERE token_hash=?',(auth.digest(token),)).fetchone()[0]
        self.assertEqual(self.client.get('/api/state',headers={'X-Background-Refresh':'1'}).status_code,200)
        with self.service.store() as store:
            self.assertEqual(store.con.execute('SELECT expires FROM lan_sessions WHERE token_hash=?',(auth.digest(token),)).fetchone()[0],before)
        self.state()
        with self.service.store() as store:
            self.assertGreater(store.con.execute('SELECT expires FROM lan_sessions WHERE token_hash=?',(auth.digest(token),)).fetchone()[0],before+1000)

    def test_failed_backup_is_reported_without_losing_committed_stock(self):
        pid=self.product();self.receive(pid)
        with patch.object(self.service.backup_manager,'run',side_effect=OSError('虚构：目标无法写入')):
            result=self.post('backup/run');self.assertEqual(result.status_code,400)
            self.assertIn('目标无法写入',result.json()['error'])
            self.assertEqual(self.state()['positions'][0]['quantity'],'10')
            self.assertIsNotNone(self.client.get('/api/backups').json()['status']['error'])

    def test_new_login_rotates_previous_session(self):
        token=self.client.cookies.get('inventory_session');self.login('admin')
        with self.service.store() as store:
            self.assertIsNone(store.con.execute('SELECT 1 FROM lan_sessions WHERE token_hash=?',(auth.digest(token),)).fetchone())

    def test_six_character_create_change_and_admin_reset(self):
        result=self.post('users/save',{'username':'sixuser','display_name':'虚构六位密码测试','role':'viewer','password':'123456','current_password':PASSWORD})
        self.assertEqual(result.status_code,200,result.text)
        self.login('sixuser','123456')
        self.assertEqual(self.client.get('/api/state').status_code,428)
        self.assertEqual(self.post('auth/password',{'current_password':'123456','new_password':'abc123'}).status_code,200)
        self.login('sixuser','abc123');self.state()
        result=self.post('auth/password',{'current_password':'abc123','new_password':'12345'})
        self.assertEqual(result.status_code,400)
        self.login('admin');target=next(u for u in self.client.get('/api/users').json()['users'] if u['username']=='sixuser')
        result=self.post('users/save',{'id':target['id'],'password':'abcdef','current_password':PASSWORD})
        self.assertEqual(result.status_code,200,result.text)
        self.login('sixuser','abcdef');self.assertTrue(self.user['must_change'])
        self.assertEqual(self.post('auth/password',{'current_password':'abcdef','new_password':'654321'}).status_code,200)
        self.login('sixuser','654321');self.state()

    def test_five_character_account_password_is_rejected_without_creation(self):
        result=self.post('users/save',{'username':'shortuser','display_name':'虚构五位密码测试','role':'viewer','password':'12345','current_password':PASSWORD})
        self.assertEqual(result.status_code,400)
        self.assertNotIn('shortuser',[u['username'] for u in self.client.get('/api/users').json()['users']])


class LANDefaultHTTPTests(unittest.TestCase):
    def test_real_default_http_cookie_and_single_instance_without_certificates(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name);initialize_profile(folder,'admin','虚构管理员',PASSWORD)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            runner=ServerRunner(folder,port);runner.start()
            deadline=time.monotonic()+10
            try:
                while not runner.ready and not runner.finished.is_set() and time.monotonic()<deadline:time.sleep(.05)
                self.assertTrue(runner.ready,runner.error)
                self.assertFalse((folder/'certificates').exists())
                second=ServerRunner(folder,port+1);second.start();second.thread.join(5)
                self.assertTrue(second.finished.is_set());self.assertIn('重复启动',second.error)
                self.assertFalse((folder/'certificates').exists())
                with httpx.Client(trust_env=False,base_url=f'http://127.0.0.1:{port}') as client:
                    result=client.post('/api/auth/login',headers={'Origin':f'http://127.0.0.1:{port}'},json={'username':'admin','password':PASSWORD})
                    self.assertEqual(result.status_code,200,result.text)
                    self.assertNotIn('Secure',result.headers['set-cookie']);self.assertIn('HttpOnly',result.headers['set-cookie'])
                    self.assertEqual(client.get('/api/state').status_code,200)
                    self.assertEqual(client.get('/health').json()['version'],APP_VERSION)
            finally:
                runner.stop();runner.thread.join(15);self.assertFalse(runner.thread.is_alive())
            with TestClient(create_app(InventoryService(folder))) as client:
                self.assertEqual(client.get('/api/state',headers={'Host':'localhost'}).status_code,403)


class LANLauncherTests(unittest.TestCase):
    def test_bootstrap_accepts_six_digit_password_and_rejects_five(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name)
            with self.assertRaises(ValueError):initialize_profile(folder/'rejected','admin','虚构管理员','12345')
            self.assertFalse((folder/'rejected'/'inventory.sqlite').exists())
            initialize_profile(folder/'accepted','admin','虚构管理员','123456')
            with TestClient(create_app(InventoryService(folder/'accepted'),local_http_test=True)) as client:
                response=client.post('/api/auth/login',headers={'Origin':'http://testserver'},json={'username':'admin','password':'123456'})
                self.assertEqual(response.status_code,200,response.text)

    def test_packaged_instruction_button_opens_manual_beside_executable(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name);manual=folder/'使用说明.txt';manual.write_text('虚构验证说明',encoding='utf-8')
            with patch('inventory_server.sys.frozen',True,create=True),patch('inventory_server.sys.executable',str(folder/'program.exe')),patch('inventory_server.os.startfile') as opened:
                ServerWindow.open_instructions(None)
                opened.assert_called_once_with(manual)

    def test_minimum_window_can_scroll_to_last_control_and_note(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name);profile=folder/'主机';initialize_profile(profile,'admin','虚构管理员',PASSWORD)
            app=ServerWindow(profile,preferences=folder/'isolated_preferences.json',program_folder=folder)
            try:
                app.geometry('740x560');app.update()
                self.assertTrue(app.controls.winfo_ismapped())
                app.canvas.yview_moveto(1);app.update()
                self.assertLessEqual(app.note.winfo_rooty()+app.note.winfo_height(),app.canvas.winfo_rooty()+app.canvas.winfo_height()+1)
                self.assertFalse((folder/'isolated_preferences.json').exists())
                app.profile.set(str(folder/'空目录'));app.load_profile();app.update()
                self.assertTrue(app.setup.winfo_ismapped())
                app.canvas.yview_moveto(1);app.update()
                self.assertLessEqual(app.initialize_button.winfo_rooty()+app.initialize_button.winfo_height(),app.canvas.winfo_rooty()+app.canvas.winfo_height()+1)
            finally:
                for task in app.tk.call('after','info'):app.after_cancel(task)
                app.destroy()


if __name__=='__main__':unittest.main(verbosity=2)
