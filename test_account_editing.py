"""Admin identity editing without losing access, stock history or permissions."""
import unittest
from unittest.mock import patch

import inventory_lan_auth as auth
import test_inventory_lan as lan_tests


class AccountEditingTests(unittest.TestCase):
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
            return dict(store.con.execute('SELECT * FROM lan_users WHERE username=?',(name,)).fetchone())

    def edit(self,target,**changes):
        return self.post('users/save',dict(id=target['id'],expected_user=auth.public_user(target),current_password=lan_tests.PASSWORD,**changes))

    def test_admin_can_rename_self_and_login_with_original_password(self):
        product=self.product();self.receive(product)
        before=self.account('admin');history=self.client.get('/api/movements').json()['rows']
        with self.service.store() as store:
            other_token,_,_=auth.login(store.con,'admin',lan_tests.PASSWORD,'fictional-device')
        result=self.edit(before,username=' New.Admin ',display_name='新姓名')
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json(),dict(ok=True,reauthenticate=True,username='new.admin'))
        self.assertIn('Max-Age=0',result.headers['set-cookie'])
        self.assertEqual(self.client.get('/api/state').status_code,401)
        after=self.account('new.admin')
        for key in ('id','password_hash','role','active','must_change','created_at'):
            self.assertEqual(after[key],before[key],key)
        with self.service.store() as store:
            with self.assertRaises(auth.AccessError):auth.session_user(store.con,other_token)
        old=self.post('auth/login',dict(username='admin',password=lan_tests.PASSWORD))
        self.assertEqual(old.status_code,401)
        self.login('new.admin');self.assertEqual(self.user['display_name'],'新姓名')
        self.assertEqual(self.client.get('/api/movements').json()['rows'],history)
        self.assertEqual(self.state()['positions'][0]['quantity'],'10')
        audit=self.client.get('/api/audit').json()['rows']
        change=next(row for row in audit if row['action']=='维护账号')
        self.assertEqual(change['actor'],'虚构管理员 (admin)')
        self.assertIn('虚构管理员 (admin) → 新姓名 (new.admin)',change['detail'])
        self.receive(product,'1')
        self.assertEqual(self.client.get('/api/movements').json()['rows'][0]['operator'],'新姓名 (new.admin)')

    def test_admin_can_edit_only_own_display_name(self):
        before=self.account('admin')
        result=self.edit(before,display_name='新的管理员姓名')
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()['reauthenticate']);self.assertEqual(result.json()['username'],'admin')
        self.login('admin');self.assertEqual(self.user['display_name'],'新的管理员姓名')
        self.assertEqual(self.user['must_change'],0)

    def test_other_account_rename_revokes_target_but_not_acting_admin(self):
        before=self.account('operator')
        with self.service.store() as store:
            old_token,_,_=auth.login(store.con,'operator',lan_tests.PASSWORD,'fictional-operator-device')
        result=self.edit(before,username='new.operator',display_name='新的操作员')
        self.assertEqual(result.status_code,200,result.text);self.assertFalse(result.json()['reauthenticate'])
        self.assertEqual(self.client.get('/api/auth/me').json()['user']['username'],'admin')
        with self.service.store() as store:
            with self.assertRaises(auth.AccessError):auth.session_user(store.con,old_token)
        self.assertEqual(self.account('new.operator')['id'],before['id'])
        self.login('new.operator');self.assertEqual(self.user['role'],'operator')

    def test_duplicate_account_rolls_back_other_changes_and_keeps_session(self):
        before=self.account('admin')
        with self.service.store() as store:revision=store.revision()
        response=self.edit(before,username=' VIEWER ',display_name='不能保存的姓名')
        self.assertEqual(response.status_code,400,response.text);self.assertIn('已存在',response.json()['error'])
        self.assertEqual(self.account('admin'),before)
        self.assertEqual(self.client.get('/api/auth/me').status_code,200)
        with self.service.store() as store:self.assertEqual(store.revision(),revision)

    def test_invalid_accounts_and_names_leave_original_unchanged(self):
        before=self.account('admin')
        for values in (dict(username=''),dict(username='ab'),dict(username='admin bad'),dict(username='a'*33),
                       dict(username='管理员'),dict(display_name=' '),dict(display_name='名'*61)):
            with self.subTest(values=values):
                self.assertEqual(self.edit(before,**values).status_code,400)
                self.assertEqual(self.account('admin'),before)
        self.assertEqual(self.client.get('/api/auth/me').status_code,200)

    def test_rename_still_requires_admin_password_and_server_permission(self):
        before=self.account('admin')
        self.assertEqual(self.post('users/save',dict(id=before['id'],username='hacked',display_name='错误',current_password='wrong-password')).status_code,403)
        for name in ('operator','viewer'):
            self.login(name)
            self.assertEqual(self.edit(before,username='hacked').status_code,403)
        self.assertEqual(self.account('admin'),before)

    def test_stale_form_cannot_overwrite_another_admins_update(self):
        before=self.account('operator')
        self.assertEqual(self.edit(before,username='changed.operator',display_name='已更改').status_code,200)
        response=self.edit(before,username='operator',display_name='过期页面')
        self.assertEqual(response.status_code,400);self.assertIn('已变化',response.json()['error'])
        self.assertEqual(self.account('changed.operator')['display_name'],'已更改')

    def test_self_protection_and_password_change_entry_are_preserved(self):
        before=self.account('admin')
        for values in (dict(role='viewer'),dict(active=0),dict(password='newpassword')):
            with self.subTest(values=list(values)):
                self.assertEqual(self.edit(before,username='cannot.change',**values).status_code,400)
                self.assertEqual(self.account('admin'),before)
        self.assertEqual(self.client.get('/api/auth/me').status_code,200)

    def test_audit_failure_rolls_back_identity_and_sessions(self):
        before=self.account('admin')
        with patch.object(auth,'audit',side_effect=ValueError('虚构审计失败')):
            self.assertEqual(self.edit(before,username='new.admin',display_name='不会保存').status_code,400)
        self.assertEqual(self.account('admin'),before)
        self.assertEqual(self.client.get('/api/auth/me').status_code,200)


if __name__=='__main__':unittest.main()
