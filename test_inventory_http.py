"""HTTP is an explicit LAN option; exercise auth, writes and launcher persistence."""
import base64
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
import inventory_lan_auth as auth
from inventory_lan_api import create_app,COOKIE,HTTP_COOKIE
from inventory_lan_core import InventoryService,initialize_profile
from inventory_server import ServerRunner,ServerWindow
from inventory_db import SCHEMA_VERSION

PASSWORD='123456'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));return sock.getsockname()[1]


def wait_ready(runner):
    deadline=time.monotonic()+10
    while not runner.ready and not runner.finished.is_set() and time.monotonic()<deadline:time.sleep(.03)
    if not runner.ready:raise AssertionError(runner.error or 'Server startup timed out')


class HTTPApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.folder=Path(self.tmp.name)
        initialize_profile(self.folder,'admin','虚构管理员',PASSWORD)
        self.service=InventoryService(self.folder)
        with self.service.store() as store:
            auth.create_user(store.con,'viewer','虚构查看员',PASSWORD,'viewer',False)
            auth.create_user(store.con,'operator','虚构操作员',PASSWORD,'operator',False)
        self.client=TestClient(create_app(self.service,allow_lan_http=True),base_url='http://localhost',client=('192.168.8.77',50001))
        self.client.__enter__();self.csrf=''

    def tearDown(self):
        self.client.__exit__(None,None,None);self.tmp.cleanup()

    def post(self,route,body=None,**headers):
        return self.client.post('/api/'+route,json=body or {},headers={'Origin':'http://localhost','X-CSRF-Token':self.csrf,**headers})

    def login(self,username='admin'):
        response=self.post('auth/login',{'username':username,'password':PASSWORD})
        self.assertEqual(response.status_code,200,response.text);self.csrf=response.json()['csrf'];return response

    def state(self):
        result=self.client.get('/api/state');self.assertEqual(result.status_code,200,result.text);return result.json()

    def payload(self,**values):return dict(request_id=str(uuid.uuid4()),generation=self.state()['generation'],**values)

    def test_http_auth_cookies_roles_and_request_guards_remain_enforced(self):
        self.assertEqual(self.client.get('/').status_code,200)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.assertEqual(self.client.get('/assets/request-id.js').status_code,200)
        self.client.cookies.set(COOKIE,'unrelated-previous-https-session',domain='localhost.local',path='/')
        response=self.login()
        header=response.headers['set-cookie']
        self.assertTrue(header.startswith(HTTP_COOKIE+'='));self.assertNotIn('Secure',header)
        self.assertIn('HttpOnly',header);self.assertIn('SameSite=strict',header)
        self.assertEqual(self.client.cookies.get(COOKIE),'unrelated-previous-https-session')
        self.state()
        self.assertEqual(self.post('backup/run',**{'X-CSRF-Token':''}).status_code,403)
        self.assertEqual(self.post('auth/login',{'username':'admin','password':PASSWORD},**{'Origin':'http://attacker.invalid'}).status_code,403)
        self.assertEqual(self.client.get('/api/state',headers={'Host':'attacker.invalid'}).status_code,403)
        self.login('viewer')
        for path in ('product/save','stock/receipt','stock/issue','stock/count','users/save','backup/restore','import/apply'):
            with self.subTest(path=path):self.assertEqual(self.post(path).status_code,403)
        self.login('operator')
        self.assertEqual(self.client.get('/api/users').status_code,403)
        self.assertEqual(self.post('backup/run').status_code,403)
        self.assertEqual(self.post('auth/logout').status_code,200)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.assertIsNone(self.client.cookies.get(HTTP_COOKIE))

    def test_http_mutations_import_and_retry_keep_inventory_correct(self):
        self.login()
        body=self.payload(values={'sku':'HTTP-001','name':'虚构免证书测试品','category':'产品','unit':'件','minimum':'0'})
        product=self.post('product/save',body);self.assertEqual(product.status_code,200,product.text);pid=product.json()['id']
        receipt=self.payload(product_id=pid,location='虚构仓',lot='HTTP-A',expiry='',status='可用',amount='10.125',reason='采购入库')
        for attempt in range(2):
            response=self.post('stock/receipt',receipt);self.assertEqual(response.status_code,200,response.text)
        state=self.state();position=state['positions'][0];self.assertEqual(position['quantity'],'10.125')
        issue=self.post('stock/issue',self.payload(position_id=position['id'],amount='2.125',reason='生产领用'))
        self.assertEqual(issue.status_code,200,issue.text);self.assertEqual(self.state()['positions'][0]['quantity'],'8')
        preview=self.post('import/preview',{'filename':'http.csv','mode':'商品资料','content':base64.b64encode('商品编码,商品名称,单位\nHTTP-CSV,虚构导入商品,件\n'.encode('utf-8-sig')).decode()})
        self.assertEqual(preview.status_code,200,preview.text);self.assertTrue(preview.json()['can_import'])
        imported=self.post('import/apply',self.payload(token=preview.json()['token']))
        self.assertEqual(imported.status_code,200,imported.text)
        self.assertIn('HTTP-CSV',[p['sku'] for p in self.state()['products']])
        self.assertEqual(self.post('auth/password',{'current_password':PASSWORD,'new_password':'654321'}).status_code,200)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        with self.service.store() as store:self.assertEqual(store.con.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)

    def test_http_dates_auto_calculate_and_export_all_batch_fields(self):
        self.login()
        result=self.client.get('/api/dates/expiry',params={'production_date':'2026-11-09','shelf_life_value':'1','shelf_life_unit':'year'})
        self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()['expiry'],'2027-11-09')
        product=self.post('product/save',self.payload(values={'sku':'DATE-HTTP','name':'虚构日期商品','category':'产品','unit':'件','minimum':'3.5','expiry_warning_days':'60'}))
        self.assertEqual(product.status_code,200,product.text)
        receipt=self.post('stock/receipt',self.payload(product_id=product.json()['id'],location='虚构仓',lot='DATE',status='可用',amount='2',reason='采购入库',production_date='2026-11-09',shelf_life_value='1',shelf_life_unit='year'))
        self.assertEqual(receipt.status_code,200,receipt.text)
        row=self.state()['positions'][0]
        self.assertEqual(row['expiry'],'2027-11-09');self.assertEqual(row['shelf_life'],'1年')
        self.assertEqual(self.state()['products'][0]['expiry_warning_days'],60)
        for endpoint in ('export/stock','export/movements'):
            exported=self.client.get('/api/'+endpoint);self.assertEqual(exported.status_code,200)
            self.assertIn('生产日期',exported.text);self.assertIn('2026-11-09',exported.text);self.assertIn('2027-11-09',exported.text)


class HTTPTransportTests(unittest.TestCase):
    def test_http_is_default_and_public_sources_remain_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name);initialize_profile(folder,'admin','虚构管理员',PASSWORD)
            cases=[({},'192.168.8.70',200),({'allow_lan_http':False},'192.168.8.70',403),
                   ({'allow_lan_http':True},'8.8.8.8',403),({'local_http_test':True},'192.168.8.70',403)]
            for options,source,expected in cases:
                with self.subTest(options=options,source=source):
                    with TestClient(create_app(InventoryService(folder),**options),base_url='http://localhost',client=(source,50001)) as client:
                        self.assertEqual(client.get('/health').status_code,expected)

    def test_real_http_without_certificates_saves_mode_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name);initialize_profile(folder,'admin','虚构管理员',PASSWORD)
            self.assertFalse((folder/'certificates').exists())
            port=free_port();runner=ServerRunner(folder,port,save_settings=True);runner.start()
            try:
                wait_ready(runner)
                settings=(folder/'host.json').read_bytes()
                self.assertEqual(json.loads(settings)['transport'],'http')
                second=ServerRunner(folder,port+1,save_settings=True);second.start();second.thread.join(5)
                self.assertTrue(second.finished.is_set());self.assertIn('重复启动',second.error)
                self.assertEqual((folder/'host.json').read_bytes(),settings)
                with httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False) as client:
                    self.assertEqual(client.get('/health').json()['transport'],'http')
                    response=client.post('/api/auth/login',headers={'Origin':f'http://127.0.0.1:{port}'},json={'username':'admin','password':PASSWORD})
                    self.assertEqual(response.status_code,200,response.text)
                    self.assertEqual(client.get('/api/state').status_code,200)
                self.assertFalse((folder/'certificates').exists())
            finally:runner.stop();runner.thread.join(15)
            self.assertFalse(runner.thread.is_alive())
            saved=json.loads((folder/'host.json').read_text())
            restarted=ServerRunner(folder,saved['port']);restarted.start()
            try:
                wait_ready(restarted)
                with httpx.Client(trust_env=False) as client:self.assertEqual(client.get(f'http://127.0.0.1:{port}/health').status_code,200)
            finally:restarted.stop();restarted.thread.join(15)
            self.assertFalse(restarted.thread.is_alive());self.assertFalse((folder/'certificates').exists())


class HTTPLauncherTests(unittest.TestCase):
    def test_http_is_automatic_for_legacy_settings_and_no_certificate_controls_remain(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name);profile=folder/'host';initialize_profile(profile,'admin','虚构管理员',PASSWORD)
            settings=json.loads((profile/'host.json').read_text());settings['transport']='https'
            (profile/'host.json').write_text(json.dumps(settings),encoding='utf-8')
            old_settings=(profile/'host.json').read_bytes();preferences=folder/'preferences.json'
            app=ServerWindow(profile,preferences=preferences,program_folder=folder)
            try:
                app.update();self.assertFalse(hasattr(app,'transport_buttons'));self.assertFalse(hasattr(app,'certificate_button'))
                self.assertEqual((profile/'host.json').read_bytes(),old_settings)
                app.port.set(str(free_port()));app.start_server();wait_ready(app.runner)
                app.poll();app.update()
                self.assertTrue(app.urls.get().startswith('http://'))
                self.assertEqual(json.loads((profile/'host.json').read_text())['transport'],'http')
                with patch('inventory_server.webbrowser.open') as opened:
                    app.open_browser();opened.assert_called_once_with(f'http://localhost:{app.runner.port}')
                runner=app.runner;app.stop_server();runner.thread.join(15);app.poll();app.update()
                self.assertEqual(app.urls.get(),'');self.assertIsNone(app.runner)
                app.load_profile();self.assertFalse((profile/'certificates').exists())
                self.assertEqual(json.loads(preferences.read_text())['profile'],str(profile))
            finally:
                if app.runner:app.runner.stop();app.runner.thread.join(15)
                for task in app.tk.call('after','info'):app.after_cancel(task)
                app.destroy()


class HTTPFrontendTests(unittest.TestCase):
    def test_request_id_works_without_secure_context_random_uuid(self):
        node=shutil.which('node')
        self.assertIsNotNone(node,'Node is required for the HTTP frontend regression check')
        result=subprocess.run([node,'test_http_request_id.js'],cwd=Path(__file__).resolve().parent,capture_output=True,text=True,encoding='utf-8')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)


if __name__=='__main__':unittest.main()
