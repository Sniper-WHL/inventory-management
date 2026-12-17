"""Self-registration and administrator grants using isolated fictional profiles."""
import concurrent.futures
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from inventory_lan_api import create_app
from inventory_lan_core import InventoryService,initialize_profile
import inventory_lan_auth as auth

ADMIN_PASSWORD='fictional-admin-2026'
PASSWORD='135790'


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.profile=Path(self.tmp.name)/'虚构注册主机'
        initialize_profile(self.profile,'admin','虚构管理员',ADMIN_PASSWORD)
        self.service=InventoryService(self.profile)
        self.client=TestClient(create_app(self.service,local_http_test=True))
        self.client.__enter__();self.csrf=''

    def tearDown(self):
        self.client.__exit__(None,None,None);self.tmp.cleanup()

    def post(self,path,body):
        return self.client.post('/api/'+path,json=body,headers={'Origin':'http://testserver','X-CSRF-Token':self.csrf})

    def register(self,**changes):
        return self.post('auth/register',dict(username='new.viewer',display_name='虚构同事',password=PASSWORD,confirm_password=PASSWORD,**changes))

    def login(self,name='admin',password=ADMIN_PASSWORD):
        result=self.post('auth/login',dict(username=name,password=password))
        self.assertEqual(result.status_code,200,result.text)
        self.csrf=result.json()['csrf'];return result.json()['user']

    def users(self):
        with self.service.store() as store:
            return [dict(r) for r in store.con.execute('SELECT * FROM lan_users ORDER BY id')]

    def test_registration_is_viewer_with_own_password_and_no_automatic_login(self):
        result=self.register()
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json(),{'ok':True,'username':'new.viewer','role':'viewer'})
        self.assertNotIn('set-cookie',result.headers)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        row=self.users()[1]
        self.assertEqual((row['role'],row['active'],row['must_change']),('viewer',1,0))
        self.assertTrue(auth.verify_password(row,PASSWORD))
        self.assertNotIn(PASSWORD,result.text)
        self.assertNotEqual(row['password_hash'],PASSWORD)
        with self.service.store() as store:
            audit=store.con.execute("SELECT * FROM lan_audit WHERE action='自主注册账号'").fetchone()
            self.assertIn('new.viewer',audit['actor']);self.assertEqual(audit['detail'],'初始权限：只读查看员')
        self.login('new.viewer',PASSWORD)
        self.assertEqual(self.client.get('/api/state').status_code,200)

    def test_spoofed_privileges_cannot_change_default_role_or_overwrite_admin(self):
        result=self.register(role='admin',id=1,permissions=['users','write'],active=0,must_change=0)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.users()[0]['username'],'admin')
        self.assertEqual(self.users()[1]['role'],'viewer')
        self.login('new.viewer',PASSWORD)
        for path in ('users','audit','backups','export/stock'):
            self.assertEqual(self.client.get('/api/'+path).status_code,403,path)
        for path in ('product/save','stock/receipt','users/save','import/apply','backup/restore'):
            self.assertEqual(self.post(path,{}).status_code,403,path)

    def test_admin_can_grant_roles_and_old_sessions_are_revoked(self):
        self.assertEqual(self.register().status_code,200)
        viewer=self.login('new.viewer',PASSWORD)
        cookie=self.client.cookies.get('inventory_session');viewer_csrf=self.csrf
        self.assertEqual(self.post('users/save',dict(id=viewer['id'],role='admin',current_password=PASSWORD)).status_code,403)
        self.login()
        listing=self.client.get('/api/users').json()['users']
        self.assertTrue(any(u['username']=='new.viewer' and u['role']=='viewer' for u in listing))
        for u in listing:self.assertNotIn('password_hash',u)
        body=dict(id=viewer['id'],role='operator',active=1,display_name='虚构同事',current_password='wrong-password')
        self.assertEqual(self.post('users/save',body).status_code,403)
        body['current_password']=ADMIN_PASSWORD
        self.assertEqual(self.post('users/save',body).status_code,200)
        self.client.cookies.clear();self.client.cookies.set('inventory_session',cookie)
        self.csrf=viewer_csrf
        self.assertEqual(self.client.get('/api/state').status_code,401)
        user=self.login('new.viewer',PASSWORD)
        self.assertEqual(user['role'],'operator');self.assertEqual(user['must_change'],0)
        state=self.client.get('/api/state').json()
        result=self.post('product/save',dict(request_id=str(uuid.uuid4()),generation=state['generation'],
            values=dict(sku='REG-001',name='虚构授权商品',category='产品',unit='件',minimum='0')))
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.client.get('/api/users').status_code,403)
        self.login();body['role']='admin'
        self.assertEqual(self.post('users/save',body).status_code,200)
        self.login('new.viewer',PASSWORD)
        self.assertEqual(self.client.get('/api/users').status_code,200)

    def test_duplicate_names_are_normalized_and_never_overwrite(self):
        data=dict(username=' New.Viewer ',display_name='虚构同事',password=PASSWORD,confirm_password=PASSWORD)
        first=self.post('auth/register',data)
        self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(first.json()['username'],'new.viewer')
        result=self.register()
        self.assertEqual(result.status_code,400);self.assertIn('已存在',result.json()['error'])
        self.assertEqual(len(self.users()),2)

    def test_concurrent_duplicate_registration_creates_exactly_one_account(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda _:self.register(),range(2)))
        self.assertEqual(sorted(r.status_code for r in responses),[200,400])
        self.assertEqual(len(self.users()),2)

    def test_invalid_fields_and_mismatched_password_leave_no_account(self):
        base=dict(username='invalid.user',display_name='虚构同事',password=PASSWORD,confirm_password=PASSWORD)
        for changes in (dict(password='12345',confirm_password='12345'),dict(confirm_password='654321'),
                        dict(display_name=' '),dict(username='ab'),dict(username='bad name'),
                        dict(password='      ',confirm_password='      ')):
            with self.subTest(changes=list(changes)):
                result=self.post('auth/register',{**base,**changes})
                self.assertEqual(result.status_code,400,result.text)
        self.assertEqual(len(self.users()),1)

    def test_registration_obeys_origin_host_and_lan_guards(self):
        body=dict(username='outside',display_name='虚构同事',password=PASSWORD,confirm_password=PASSWORD)
        for headers in ({'Origin':'https://attacker.invalid'}, {'Origin':'http://testserver','Host':'attacker.invalid'},
                        {'Origin':'http://testserver','Sec-Fetch-Site':'cross-site'}):
            response=self.client.post('/api/auth/register',json=body,headers=headers)
            self.assertEqual(response.status_code,403)
        remote=TestClient(create_app(self.service),base_url='http://localhost',client=('8.8.8.8',50000))
        try:
            self.assertEqual(remote.post('/api/auth/register',json=body,headers={'Origin':'http://localhost'}).status_code,403)
        finally:remote.close()
        self.assertEqual(len(self.users()),1)

    def test_registration_limit_persists_and_expires(self):
        with self.service.store() as store:
            store.con.execute('INSERT INTO lan_attempts VALUES(?,?,?)',('register-ip:testclient',60,time.time()+60))
        other=InventoryService(self.profile)
        with other.store() as store:
            with self.assertRaises(auth.AccessError) as error:auth.registration_attempt(store.con,'testclient')
            self.assertEqual(error.exception.status,429)
        self.assertEqual(self.register().status_code,429)
        with self.service.store() as store:
            store.con.execute("UPDATE lan_attempts SET expires=? WHERE key='register-ip:testclient'",(time.time()-1,))
        self.assertEqual(self.register().status_code,200)

    def test_registration_survives_restart_and_keeps_initial_admin(self):
        self.assertEqual(self.register().status_code,200)
        self.client.__exit__(None,None,None)
        self.service=InventoryService(self.profile)
        self.client=TestClient(create_app(self.service,local_http_test=True));self.client.__enter__()
        self.assertEqual(self.login('new.viewer',PASSWORD)['role'],'viewer')
        self.assertEqual(self.login()['role'],'admin')


if __name__=='__main__':unittest.main()
