"""Account removal preserves business history and cannot recycle access."""
import base64
import unittest
from pathlib import Path
from unittest.mock import patch

import inventory_lan_auth as auth
import test_inventory_lan as lan_tests


class AccountDeletionTests(unittest.TestCase):
    setUp=lan_tests.LANTests.setUp
    tearDown=lan_tests.LANTests.tearDown
    login=lan_tests.LANTests.login
    post=lan_tests.LANTests.post
    state=lan_tests.LANTests.state
    payload=lan_tests.LANTests.payload
    product=lan_tests.LANTests.product
    receive=lan_tests.LANTests.receive

    def account(self,name):
        with self.service.store() as store:
            return auth.public_user(store.con.execute('SELECT * FROM lan_users WHERE username=?',(name,)).fetchone())

    def delete(self,target,**changes):
        body=dict(id=target['id'],username=target['username'],current_password=lan_tests.PASSWORD)
        body.update(changes)
        return self.post('users/delete',body)

    def business_rows(self):
        with self.service.store() as store:
            return {table:[tuple(row) for row in store.con.execute('SELECT * FROM '+table+' ORDER BY id')]
                    for table in ('products','positions','movements','master_history')}

    def test_delete_revokes_all_sessions_and_preserves_business_history(self):
        pid=self.product();pos=self.receive(pid)
        self.login('operator');old_cookie=self.client.cookies.get('inventory_session')
        self.assertEqual(self.post('stock/issue',self.payload(position_id=pos,amount='2',reason='生产领用')).status_code,200)
        target=self.account('operator')
        with self.service.store() as store:
            second_token,_,_=auth.login(store.con,'operator',lan_tests.PASSWORD,'fictional-second-device')
            audit_ids=[r[0] for r in store.con.execute('SELECT id FROM lan_audit')]
            self.assertGreater(store.con.execute('SELECT COUNT(*) FROM lan_requests WHERE user_id=?',(target['id'],)).fetchone()[0],0)
        before=self.business_rows()
        self.client.cookies.clear()
        self.login('admin')
        result=self.delete(target);self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.business_rows(),before)
        self.assertNotIn(target['id'],[r['id'] for r in self.client.get('/api/users').json()['users']])
        with self.service.store() as store:
            for table in ('lan_sessions','lan_requests'):
                self.assertEqual(store.con.execute('SELECT COUNT(*) FROM '+table+' WHERE user_id=?',(target['id'],)).fetchone()[0],0)
            for token in (old_cookie,second_token):
                with self.assertRaises(auth.AccessError):auth.session_user(store.con,token)
            self.assertTrue(set(audit_ids).issubset(r[0] for r in store.con.execute('SELECT id FROM lan_audit')))
            row=store.con.execute("SELECT * FROM lan_audit WHERE action='删除账号'").fetchone()
            self.assertEqual(row['actor'],'虚构管理员 (admin)')
            self.assertIn('operator',row['detail'])
        self.assertIn('虚构操作员 (operator)',self.client.get('/api/movements').text)
        self.client.cookies.clear();self.client.cookies.set('inventory_session',old_cookie)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.assertEqual(self.post('auth/login',{'username':'operator','password':lan_tests.PASSWORD}).status_code,401)

    def test_only_admin_with_current_password_and_csrf_can_delete(self):
        target=self.account('viewer')
        for name in ('viewer','operator'):
            self.login(name)
            self.assertEqual(self.delete(target).status_code,403)
        self.login('admin')
        self.assertEqual(self.delete(target,current_password='wrong-password').status_code,403)
        self.assertEqual(self.delete(target,current_password='').status_code,403)
        self.assertEqual(self.post('users/delete',dict(id=target['id'],username='viewer',current_password=lan_tests.PASSWORD),**{'X-CSRF-Token':''}).status_code,403)
        self.assertEqual(self.delete(target,username='wrong-account').status_code,400)
        self.assertEqual(self.account('viewer')['id'],target['id'])
        self.client.cookies.clear()
        self.assertEqual(self.delete(target).status_code,401)

    def test_self_deletion_is_blocked_even_with_another_admin(self):
        original=self.account('admin')
        self.assertEqual(self.delete(original).status_code,400)
        with self.service.store() as store,store.transaction():
            auth.create_user(store.con,'second.admin','另一虚构管理员',lan_tests.PASSWORD,'admin',False)
        self.assertEqual(self.delete(original).status_code,400)
        self.assertEqual(self.delete(self.account('second.admin')).status_code,200)
        self.assertEqual(self.account('admin')['active'],1)

    def test_last_active_admin_is_protected_by_auth_layer(self):
        target=self.account('admin')
        # Also exercise the invariant in case a future caller supplies a stale actor.
        actor={**target,'id':999}
        with self.service.store() as store,store.transaction():
            with self.assertRaisesRegex(ValueError,'至少一个'):
                auth.delete_user(store.con,actor,target['id'],target['username'])

    def test_old_profile_and_same_username_registration_never_reuse_deleted_id(self):
        self.login('viewer');old_cookie=self.client.cookies.get('inventory_session')
        target=self.account('viewer');self.client.cookies.clear();self.login('admin')
        with self.service.store() as store:store.con.execute('DROP TABLE lan_account_ids')
        self.assertEqual(self.delete(target).status_code,200)
        result=self.post('auth/register',dict(username='viewer',display_name='新的虚构人员',password='123456',confirm_password='123456',role='admin'))
        self.assertEqual(result.status_code,200,result.text)
        replacement=self.account('viewer')
        self.assertGreater(replacement['id'],target['id']);self.assertEqual(replacement['role'],'viewer')
        self.assertEqual(self.delete(target).status_code,400)
        self.assertEqual(self.post('users/save',dict(id=target['id'],role='admin',current_password=lan_tests.PASSWORD)).status_code,400)
        self.assertEqual(self.account('viewer')['role'],'viewer')
        self.client.cookies.clear();self.client.cookies.set('inventory_session',old_cookie)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.login('viewer','123456');self.assertEqual(self.client.get('/api/users').status_code,403)

    def test_deletion_discards_pending_imports(self):
        with self.service.store() as store,store.transaction():
            auth.create_user(store.con,'second.admin','另一虚构管理员',lan_tests.PASSWORD,'admin',False)
        self.login('second.admin');target=self.account('second.admin')
        content='商品编码,商品名称,类别,基础单位\nDEL-001,虚构待导入,产品,件\n'.encode('utf-8-sig')
        result=self.post('import/preview',dict(filename='虚构.csv',content=base64.b64encode(content).decode(),mode='商品资料'))
        self.assertEqual(result.status_code,200,result.text)
        token=result.json()['token'];uploaded=Path(self.service.uploads[token]['path'])
        self.assertTrue(uploaded.is_file())
        self.login('admin');self.assertEqual(self.delete(target).status_code,200)
        self.assertNotIn(token,self.service.uploads);self.assertFalse(uploaded.exists())
        self.assertEqual(self.state()['products'],[])

    def test_audit_failure_rolls_back_account_sessions_and_id_migration(self):
        self.login('viewer');token=self.client.cookies.get('inventory_session');target=self.account('viewer')
        self.client.cookies.clear()
        self.login('admin')
        with self.service.store() as store:
            store.con.execute('DROP TABLE lan_account_ids');revision=store.revision()
        with patch.object(auth,'audit',side_effect=ValueError('虚构写入失败')):
            self.assertEqual(self.delete(target).status_code,400)
        self.assertEqual(self.account('viewer')['id'],target['id'])
        with self.service.store() as store:
            self.assertEqual(auth.session_user(store.con,token)[0]['id'],target['id'])
            self.assertEqual(store.revision(),revision)
            self.assertIsNone(store.con.execute("SELECT name FROM sqlite_master WHERE name='lan_account_ids'").fetchone())

    def test_inventory_restore_does_not_resurrect_deleted_account(self):
        self.product();self.assertEqual(self.post('backup/run').status_code,200)
        name=self.client.get('/api/backups').json()['files'][0]['name']
        target=self.account('viewer');self.assertEqual(self.delete(target).status_code,200)
        self.assertEqual(self.post('backup/restore',dict(name=name,confirmation='恢复库存',current_password=lan_tests.PASSWORD)).status_code,200)
        self.login('admin')
        self.assertNotIn('viewer',[r['username'] for r in self.client.get('/api/users').json()['users']])
        self.assertEqual(self.post('auth/register',dict(username='viewer',display_name='虚构新用户',password='123456',confirm_password='123456')).status_code,200)
        self.assertGreater(self.account('viewer')['id'],target['id'])


if __name__=='__main__':unittest.main()
