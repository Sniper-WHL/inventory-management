"""Authenticated LAN HTTP API and local web assets. No public setup endpoint."""
import base64
import csv
import dataclasses
import datetime as dt
import io
import ipaddress
import json
import logging
import secrets
import socket
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit,quote

from fastapi import FastAPI,Request
from fastapi.responses import FileResponse,JSONResponse,Response
from starlette.concurrency import run_in_threadpool

from inventory_db import fmt_qty,is_database_busy,status_label,effective_status,supplier_brand_text
from inventory_audit import readable_audit
from inventory_reports import activity_report,report_csv_rows
from inventory_import import TEMPLATES,read_import_file,preview_import,apply_import,import_file_sheets
from inventory_lan_core import InventoryService,local_addresses
import inventory_lan_auth as auth
from inventory_version import APP_VERSION
from inventory_dates import calculate_expiry,format_shelf_life
from inventory_business import (WAREHOUSES,DISPOSITIONS,transfer,save_customer,create_shipment,preview_shipment,
                                withdraw_shipment,withdraw_stock_issue)
from inventory_attachments import (store_attachment,active_attachment_path,change_attachment_state,rollback_moves,
    purge_attachment,rollback_removed_files,render_image_preview,ATTACHMENT_JSON_LIMIT)
from inventory_contacts import customer_record

COOKIE='inventory_session'
HTTP_COOKIE='inventory_session_http'
BODY_LIMIT=8*1024*1024
WEB=Path(__file__).resolve().parent/'lan_web'


def text(body,key,default='',maximum=2000):
    value=body.get(key,default)
    if not isinstance(value,str) or len(value)>maximum:raise ValueError('字段内容无效或过长：'+key)
    return value


def number(body,key,optional=False):
    value=body.get(key)
    if optional and value in (None,''):return None
    if isinstance(value,bool):raise ValueError('编号格式无效。')
    try:
        result=int(value)
        if str(result)!=str(value) or abs(result)>9_000_000_000_000_000:raise ValueError()
        return result
    except (TypeError,ValueError,OverflowError):raise ValueError('编号或数量格式无效：'+key)


def movement_kind_label(row):
    if row['issue_cancelled']:
        return '出库（已撤销）'
    return '出库撤销' if row['kind']=='出库撤回' else row['kind']


def shipment_status(store,shipment_id):
    cancelled=store.con.execute('SELECT operator,reason,created_at FROM shipment_cancellations WHERE shipment_id=?',(shipment_id,)).fetchone()
    replacement=store.con.execute('SELECT id,number FROM shipments WHERE replaces_id=?',(shipment_id,)).fetchone()
    return {'status':'withdrawn' if cancelled else 'issued','cancellation':dict(cancelled) if cancelled else None,
            'replacement':dict(replacement) if replacement else None}


def excel_text(value):
    value=str(value or '')
    return "'"+value if value.lstrip().startswith(('=','+','-','@')) or value.startswith(('\t','\r')) else value


def csv_response(filename,headers,rows,*,archive=None):
    buffer=io.StringIO(newline='');writer=csv.writer(buffer);writer.writerow(headers)
    writer.writerows(rows)
    data=buffer.getvalue().encode('utf-8-sig')
    response_headers={}
    if archive:
        filename=archive(filename,data).name
        response_headers['X-Export-Saved']=quote(filename)
    response_headers['Content-Disposition']="attachment; filename*=UTF-8''"+quote(filename)
    return Response(data,media_type='text/csv',headers=response_headers)


def create_app(service,*,local_http_test=False,allow_lan_http=True):
    # Secure cookies are shared across ports on a host. Keep HTTP sessions in a
    # separate cookie so a previous HTTPS login cannot block an HTTP login.
    cookie=HTTP_COOKIE if allow_lan_http and not local_http_test else COOKIE
    secure_cookie=not (local_http_test or allow_lan_http)
    @asynccontextmanager
    async def lifespan(app):
        service.start()
        try:yield
        finally:await run_in_threadpool(service.close)

    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
    allowed_hosts={a.lower() for a in local_addresses()}|{'localhost',socket.gethostname().lower(),'testserver'}
    if not local_http_test:allowed_hosts.discard('testserver')

    @app.middleware('http')
    async def guard(request,call_next):
        host=request.headers.get('host','')
        try:
            valid_host=not any(c in host for c in '/\\@ \t\r\n') and urlsplit('//'+host).hostname.lower() in allowed_hosts
        except (ValueError,AttributeError):valid_host=False
        if not valid_host:return JSONResponse({'error':'访问地址无效，请使用主机显示的地址。'},status_code=403)
        address=request.client.host if request.client else ''
        try:
            ip=ipaddress.ip_address(address)
            permitted=ip.is_private or ip.is_loopback
            if local_http_test:permitted=ip.is_loopback
        except ValueError:permitted=local_http_test and address=='testclient'
        if not permitted:return JSONResponse({'error':'此版本仅允许局域网访问。'},status_code=403)
        if request.url.scheme!='https' and not (local_http_test or allow_lan_http):
            return JSONResponse({'error':'请使用 HTTPS 加密地址访问。'},status_code=403)
        if request.method not in ('GET','HEAD'):
            origin=request.headers.get('origin','')
            if origin!=str(request.base_url).rstrip('/') or request.headers.get('sec-fetch-site')=='cross-site':
                return JSONResponse({'error':'页面来源验证失败，请从主机地址重新打开。'},status_code=403)
        response=await call_next(request)
        response.headers.update({
            'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
            'Referrer-Policy':'no-referrer','Permissions-Policy':'camera=(), microphone=(), geolocation=()',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })
        if request.url.path in ('/api/shipment/pdf','/api/shipment/print','/api/shipment/attachment/file'):
            response.headers['X-Frame-Options']='SAMEORIGIN'
            response.headers['Content-Security-Policy']="default-src 'self'; frame-ancestors 'self'; base-uri 'none'"
        return response

    @app.get('/')
    def index():return FileResponse(WEB/'index.html')

    @app.get('/assets/{name}')
    def asset(name):
        if name=='delivery_logo.jpeg':return FileResponse(WEB.parent/'assets'/name,media_type='image/jpeg')
        if name=='company-logo.png':return FileResponse(WEB/name,media_type='image/png')
        if name=='company-logo.jpg':return FileResponse(WEB/name,media_type='image/jpeg')
        if name not in ('app.js','dashboard.js','business.js','view-state.js','column-sizing.js','column-order.js','request-id.js','style.css','delivery.js','delivery.css','attachment.css'):return JSONResponse({'error':'文件不存在。'},status_code=404)
        return FileResponse(WEB/name,media_type='text/javascript' if name.endswith('.js') else 'text/css')

    @app.get('/health')
    def health():return {'ok':True,'version':APP_VERSION,'transport':'https' if secure_cookie else 'http'}

    def dispatch(request,route,body):
        method=request.method;address=request.client.host if request.client else ''
        with service.lock,service.store() as store:
            if route=='auth/register' and method=='POST':
                auth.registration_attempt(store.con,address)
                password=text(body,'password',maximum=128)
                if password!=text(body,'confirm_password',maximum=128):raise ValueError('两次输入的密码不一致。')
                with store.transaction():
                    # Self-registration never accepts a role or an existing user ID.
                    uid=auth.create_user(store.con,text(body,'username',maximum=32),text(body,'display_name',maximum=60),
                                         password,'viewer',must_change=False)
                    registered=auth.public_user(store.con.execute('SELECT * FROM lan_users WHERE id=?',(uid,)).fetchone())
                    store._changed();auth.audit(store.con,registered,'自主注册账号','初始权限：只读查看员',address)
                return {'ok':True,'username':registered['username'],'role':'viewer'}
            if route=='auth/login' and method=='POST':
                token,csrf,user=auth.login(store.con,text(body,'username',maximum=128),text(body,'password',maximum=128),address)
                previous=request.cookies.get(cookie)
                if previous and len(previous)<=200:store.con.execute('DELETE FROM lan_sessions WHERE token_hash=?',(auth.digest(previous),))
                response=JSONResponse({'user':user,'csrf':csrf,'version':APP_VERSION})
                response.set_cookie(cookie,token,max_age=auth.SESSION_SECONDS,httponly=True,secure=secure_cookie,samesite='strict',path='/')
                return response
            token=request.cookies.get(cookie)
            user,csrf=auth.session_user(store.con,token,touch=request.headers.get('x-background-refresh')!='1')
            if method=='POST':auth.require_csrf(csrf,request.headers.get('x-csrf-token',''))
            if route=='auth/me' and method=='GET':return {'user':user,'csrf':csrf,'version':APP_VERSION}
            if route=='auth/logout' and method=='POST':
                store.con.execute('DELETE FROM lan_sessions WHERE token_hash=?',(auth.digest(token),))
                response=JSONResponse({'ok':True});response.delete_cookie(cookie,path='/',secure=secure_cookie,httponly=True,samesite='strict');return response
            if route=='auth/password' and method=='POST':
                with store.transaction():
                    auth.change_password(store.con,user,text(body,'current_password',maximum=128),text(body,'new_password',maximum=128))
                    store._changed();auth.audit(store.con,user,'修改自己的密码','',address)
                response=JSONResponse({'ok':True});response.delete_cookie(cookie,path='/',secure=secure_cookie,httponly=True,samesite='strict');return response

            read_routes={'state','report','movements','product/detail','dates/expiry','customers','shipments','shipment/detail','shipment/pdf','shipment/word','shipment/print','shipment/attachments','shipment/attachment/file','shipment/attachment/view','disposals'}
            admin_read={'users':'users','audit':'users','backups':'backup','backup/download':'backup',
                        'export/stock':'export','export/movements':'export','export/trend':'export','import/template':'import'}
            write_routes={'product/save':'write','stock/receipt':'write','stock/issue':'write','stock/count':'write','stock/withdraw':'write',
                          'stock/transfer':'write','customer/save':'write','shipment/create':'write','shipment/preview':'write','shipment/withdraw':'write','shipment/attachment/upload':'write','shipment/attachment/delete':'write','shipment/attachment/restore':'write','shipment/attachment/purge':'write',
                          'product/remove':'product_actions','product/restore':'product_actions',
                          'import/preview':'import','import/apply':'import','users/save':'users','users/delete':'users',
                          'backup/run':'backup','backup/location':'backup','backup/restore':'backup'}
            if method=='GET' and route in read_routes:auth.authorize(user,'read')
            elif method=='GET' and route in admin_read:auth.authorize(user,admin_read[route])
            elif method=='POST' and route in write_routes:auth.authorize(user,write_routes[route])
            else:raise auth.AccessError('找不到该功能。',404)
            query=request.query_params
            actor=auth.operator_name(user)

            if route=='dates/expiry':return {'expiry':calculate_expiry(text(query,'production_date',maximum=10),text(query,'shelf_life_value',maximum=20),text(query,'shelf_life_unit',maximum=20))}
            if route=='state':return service.state(store)
            if route=='customers':
                q=query.get('search','')[:300]
                rows=[customer_record(r) for r in store.con.execute('SELECT * FROM customers ORDER BY active DESC,name,id')]
                needle=q.casefold()
                return {'rows':[r for r in rows if needle in ' '.join([
                    r['code'],r['name'],r['short_name'],
                    *(value for contact in r['contacts'] for value in contact.values()),
                    *r['addresses'],
                ]).casefold()]}
            if route=='customer/save':
                cid=number(body,'id',optional=True)
                return service.request(store,user,body,'保存客户',lambda:save_customer(store,body.get('values'),cid,body.get('expected_revision')),address=address)
            if route=='stock/transfer':
                return service.request(store,user,body,'仓库划转',lambda:transfer(store,number(body,'position_id'),text(body,'amount',maximum=128),
                    text(body,'warehouse',maximum=30),text(body,'location',maximum=300),text(body,'disposition',maximum=30),
                    text(body,'status',maximum=10),text(body,'reason',maximum=300),actor),address=address)
            if route=='shipment/preview':
                if body.get('generation')!=store.info().get('lan_generation'):raise ValueError('库存已恢复或切换，请刷新后重新开单。')
                return preview_shipment(store,number(body,'customer_id'),body.get('expected_customer'),body.get('values'),body.get('items'),actor,number(body,'replaces_id',optional=True))
            if route=='shipment/withdraw':
                if body.get('confirmation')!='撤回出库':raise ValueError('请确认撤回出库。')
                return service.request(store,user,body,'撤回出库',lambda:withdraw_shipment(store,number(body,'id'),text(body,'reason',maximum=1000),actor),address=address)
            if route=='stock/withdraw':
                if body.get('confirmation') != '撤销出库':
                    raise ValueError('请确认撤销出库。')
                return service.request(
                    store, user, body, '撤销出库',
                    lambda:withdraw_stock_issue(store, number(body,'id'), text(body,'reason',maximum=1000), actor),
                    address=address,
                )
            if route=='shipment/create':
                result=service.request(store,user,body,'发货开单',lambda:create_shipment(store,number(body,'customer_id'),body.get('expected_customer'),
                    body.get('values'),body.get('items'),actor,expected_preview=text(body,'preview_hash',maximum=64) if 'preview_hash' in body else None,
                    replaces_id=number(body,'replaces_id',optional=True)),address=address)
                row=store.con.execute('SELECT * FROM shipments WHERE id=?',(result['id'],)).fetchone()
                if shipment_status(store,result['id'])['status']=='withdrawn':return {**result,'warning':'此单已撤回，请查看当前单据状态。'}
                try:return {**result,'saved_file':service.save_delivery(row).name}
                except ValueError as exc:return {**result,'warning':str(exc)}
            if route=='shipments':
                page=max(1,min(1_000_000,int(query.get('page','1'))));search=query.get('search','')[:300]
                condition="instr(lower(number||' '||customer_name||' '||contract_no||' '||operator),lower(?))>0"
                rows=[dict(r) for r in store.con.execute("SELECT id,number,customer_name,ship_date,contract_no,operator,created_at,(SELECT count(*) FROM shipment_attachments a WHERE a.shipment_id=shipments.id AND a.deleted_at='' AND a.purged_at='') AS attachment_count,(SELECT count(*) FROM shipment_attachments a WHERE a.shipment_id=shipments.id AND a.deleted_at<>'' AND a.purged_at='') AS deleted_attachment_count FROM shipments WHERE "+condition+' ORDER BY id DESC LIMIT 50 OFFSET ?',(search,(page-1)*50))]
                for row in rows:row.update(shipment_status(store,row['id']))
                return {'rows':rows,'page':page,'count':store.con.execute('SELECT count(*) FROM shipments WHERE '+condition,(search,)).fetchone()[0]}
            if route=='shipment/attachment/upload':
                sid=number(body,'shipment_id');filename=text(body,'filename',maximum=200)
                try:data=base64.b64decode(text(body,'content',maximum=ATTACHMENT_JSON_LIMIT),validate=True)
                except ValueError:raise ValueError('上传文件内容无效。')
                written=[]
                try:
                    return service.request(store,user,body,'上传签收单',lambda:store_attachment(store,service.program_folder,sid,filename,data,actor,written),address=address)
                except Exception:
                    for path in written:path.unlink(missing_ok=True)
                    raise
            if route=='shipment/attachments':
                sid=number(dict(query),'id')
                if not store.con.execute('SELECT 1 FROM shipments WHERE id=?',(sid,)).fetchone():raise ValueError('发货单不存在。')
                deleted=query.get('deleted','')=='1'
                if deleted:auth.authorize(user,'write')
                condition="purged_at='' AND "+("deleted_at<>''" if deleted else "deleted_at=''")
                deleted_count=store.con.execute("SELECT count(*) FROM shipment_attachments WHERE shipment_id=? AND deleted_at<>'' AND purged_at=''",(sid,)).fetchone()[0] if user['role']!='viewer' else 0
                return {'rows':[dict(r) for r in store.con.execute('SELECT id,original_name,media_type,byte_size,operator,created_at,deleted_at,deleted_by FROM shipment_attachments WHERE shipment_id=? AND '+condition+' ORDER BY id DESC',(sid,))],'deleted_count':deleted_count}
            if route in ('shipment/attachment/delete','shipment/attachment/restore'):
                deleted=route.endswith('/delete')
                if deleted and body.get('confirmation')!='删除签收单':raise ValueError('请确认删除签收单。')
                moved=[]
                try:
                    return service.request(store,user,body,'删除签收单' if deleted else '恢复签收单',lambda:change_attachment_state(store,service.program_folder,number(body,'id'),deleted,actor,moved),address=address)
                except Exception:
                    try:rollback_moves(moved)
                    except OSError:logging.exception('Unable to undo signed-file move')
                    raise
            if route=='shipment/attachment/purge':
                if body.get('confirmation')!='永久删除签收单':raise ValueError('请确认永久删除签收单。')
                removed=[]
                try:
                    return service.request(store,user,body,'永久删除签收单',lambda:purge_attachment(store,service.program_folder,number(body,'id'),actor,removed),address=address)
                except Exception:
                    try:rollback_removed_files(removed)
                    except OSError:logging.exception('Unable to restore signed file after failed purge')
                    raise
            if route in ('shipment/attachment/file','shipment/attachment/view'):
                aid=number(dict(query),'id');row=store.con.execute('SELECT * FROM shipment_attachments WHERE id=?',(aid,)).fetchone()
                if row is None:raise ValueError('签收单不存在。')
                if row['deleted_at'] or row['purged_at']:raise auth.AccessError('签收单已删除。',404)
                path=active_attachment_path(service.program_folder,row['stored_name'])
                if not path.is_file():raise ValueError('签收文件未找到，请核对主机“上传合同”文件夹或重新上传。')
                if route=='shipment/attachment/view' and row['media_type'].startswith('image/'):
                    return Response(render_image_preview(aid,row['original_name']),media_type='text/html')
                return FileResponse(path,media_type=row['media_type'],headers={
                    'Content-Disposition':"inline; filename*=UTF-8''"+quote(row['original_name']),
                    'Content-Security-Policy':"frame-ancestors 'self'; object-src 'self'"})
            if route in ('shipment/detail','shipment/pdf','shipment/word','shipment/print'):
                sid=number(dict(query),'id');row=store.con.execute('SELECT * FROM shipments WHERE id=?',(sid,)).fetchone()
                if row is None:raise ValueError('发货单不存在。')
                document=json.loads(row['document'])
                status=shipment_status(store,sid)
                if route=='shipment/detail':
                    items=[{'position_id':r['position_id'],'amount':fmt_qty(r['amount_milli'])} for r in store.con.execute('SELECT position_id,amount_milli FROM shipment_items WHERE shipment_id=? ORDER BY id',(sid,))]
                    return {'id':sid,'customer_id':row['customer_id'],'replaces_id':row['replaces_id'],**status,
                            'items':items,'document':{k:v for k,v in document.items() if k!='_word_document'}}
                if status['cancellation']:document={**document,'_withdrawn':status['cancellation']}
                from inventory_delivery_names import delivery_filename
                customer=store.con.execute('SELECT short_name FROM customers WHERE id=?',(row['customer_id'],)).fetchone()
                customer=dict(customer) if customer else {}
                if route=='shipment/word':
                    from inventory_delivery_word import render_delivery_word
                    data=base64.b64decode(document['_word_document']) if document.get('_word_document') and not status['cancellation'] else render_delivery_word(document)
                    filename=delivery_filename(document,'docx',customer)
                    if status['cancellation']:filename=filename[:-5]+'-已撤销.docx'
                    headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename)}
                    try:headers['X-Export-Saved']=quote(service.save_delivery(row,data,'docx',filename=filename).name)
                    except ValueError:headers['X-Export-Warning']='archive-unavailable'
                    return Response(data,media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',headers=headers)
                if route=='shipment/print':
                    from inventory_delivery import render_delivery_html
                    return Response(render_delivery_html(document,sid),media_type='text/html')
                from inventory_delivery import render_delivery
                data=render_delivery(document) if document.get('_delivery_layout_version',0)<2 or status['cancellation'] else row['pdf']
                filename=delivery_filename(document,'pdf',customer)
                if status['cancellation']:filename=filename[:-4]+'-已撤销.pdf'
                headers={'Content-Disposition':"inline; filename*=UTF-8''"+quote(filename),
                         'Content-Security-Policy':"frame-ancestors 'self'; object-src 'self'"}
                try:headers['X-Export-Saved']=quote(service.save_delivery(row,data,filename=filename).name)
                except ValueError:headers['X-Export-Warning']='archive-unavailable'
                return Response(data,media_type='application/pdf',headers=headers)
            if route=='disposals':
                page=max(1,min(1_000_000,int(query.get('page','1'))))
                where="m.kind='出库' AND m.reason IN ('报废','退回供应商')"
                rows=[dict(r) for r in store.con.execute('''SELECT m.id,m.created_at,m.reason,m.operator,m.counterparty,m.note,m.sku_snapshot AS sku,m.name_snapshot AS name,
                    m.unit_snapshot AS unit,m.brand_snapshot AS brand,m.supplier_snapshot AS supplier,m.contract_no,m.delta_milli,s.warehouse,s.location,s.lot,
                    c.movement_id IS NOT NULL AS issue_cancelled
                    FROM movements m JOIN positions s ON s.id=m.position_id
                    LEFT JOIN stock_issue_cancellations c ON c.movement_id=m.id
                    WHERE '''+where+' ORDER BY m.created_at DESC,m.id DESC LIMIT 100 OFFSET ?',((page-1)*100,))]
                for row in rows:
                    row['quantity']=fmt_qty(-row['delta_milli'])
                    row['result']='已撤销' if row['issue_cancelled'] else ('已报废' if row['reason']=='报废' else '已退供应商')
                return {'rows':rows,'page':page,'count':store.con.execute('SELECT count(*) FROM movements m WHERE '+where).fetchone()[0]}
            if route in ('report','export/trend'):
                days=number(dict(query),'days') if 'days' in query else 30
                pid=number(dict(query),'product_id',optional=True)
                location=query.get('location','')[:300]
                report=activity_report(store,days,pid,location,warehouse=query.get('warehouse','')[:30])
                if route=='export/trend':
                    response=csv_response('库存趋势.csv',['日期','入库','出库','盘点调整','日结库存','单位'],report_csv_rows(report),archive=service.save_export)
                    auth.audit(store.con,user,'导出趋势','已保存到主机导出文件目录',address)
                    return response
                for item in report['series']:
                    item['display']={key:fmt_qty(item[key]) if report['quantity_mode'] else str(item[key]) for key in ('inbound','outbound','adjustment')}
                    item['balance_display']=fmt_qty(item['balance']) if item['balance'] is not None else ''
                return report
            if route=='movements':
                page=max(1,min(1_000_000,int(query.get('page','1'))))
                search=query.get('search','')[:300];kind=query.get('kind','')
                rows=[dict(r) for r in store.movements(search,kind,100,(page-1)*100)]
                for row in rows:
                    row['quantity']=fmt_qty(row['delta_milli']);row['balance']=fmt_qty(row['balance_milli'])
                    row['shelf_life']=format_shelf_life(row['shelf_life_value'],row['shelf_life_unit'])
                    row['kind_label']=movement_kind_label(row)
                return {'rows':rows,'count':store.movement_count(search,kind),'page':page}
            if route=='product/detail':
                pid=number(dict(query),'id');product=store.product(pid)
                if product is None:raise ValueError('商品不存在。')
                positions=[dict(r) for r in store.positions(True) if r['product_id']==pid]
                today=dt.date.today()
                for row in positions:
                    row['status']=effective_status(row['status'],row['expiry'],today)
                    row['quantity']=fmt_qty(row['amount']);row['shelf_life']=format_shelf_life(row['shelf_life_value'],row['shelf_life_unit'])
                history=[dict(r) for r in store.con.execute('SELECT * FROM master_history WHERE product_id=? ORDER BY id DESC LIMIT 30',(pid,))]
                return {'product':dict(product),'positions':positions,'history':history,'removal':store.product_removal_info(pid),'revision':store.revision()}

            if route=='product/save':
                pid=number(body,'id',optional=True)
                values=body.get('values')
                if not isinstance(values,dict):raise ValueError('商品信息格式无效。')
                clean={key:text(values,key,maximum=2000 if key=='notes' else 300) for key in ('name','model','brand','category','unit','minimum','notes')}
                for key in ('sku','supplier'):
                    if key in values:clean[key]=text(values,key,maximum=300)
                if 'specification' in values:clean['specification']=text(values,'specification',maximum=300)
                if 'expiry_warning_days' in values:clean['expiry_warning_days']=text(values,'expiry_warning_days',maximum=20)
                expected=body.get('expected_product')
                if pid and not isinstance(expected,dict):raise ValueError('缺少编辑时的商品信息，请重新打开编辑窗口。')
                # UI display-only fields must never participate in optimistic checks.
                if expected is not None:expected={k:v for k,v in expected.items() if k not in ('minimum','available','has_records')}
                def save_product_form():
                    is_admin = user['role'] == 'admin'
                    if pid is not None and not is_admin and store.product_has_records(pid):
                        raise auth.AccessError('已有出入库记录的商品仅管理员可编辑。')
                    return {'id':store.save_product(clean, actor, pid, expected_product=expected, allow_unit_rename=is_admin)}
                return service.request(store, user, body, '保存商品', save_product_form, address=address)
            if route.startswith('stock/'):
                amount=text(body,'amount',maximum=128);reason=text(body,'reason',maximum=300)
                note=text(body,'note');counterparty=text(body,'counterparty',maximum=300)
                if route=='stock/receipt':
                    pid=number(body,'product_id');location=text(body,'location',maximum=300)
                    lot=text(body,'lot',maximum=300);expiry=text(body,'expiry',maximum=10);status=text(body,'status',maximum=10)
                    receipt_date=text(body,'receipt_date',maximum=10)
                    production=text(body,'production_date',maximum=10);duration=text(body,'shelf_life_value',maximum=20);unit=text(body,'shelf_life_unit',maximum=20)
                    warehouse=text(body,'warehouse',WAREHOUSES[0],maximum=30);disposition=text(body,'disposition',maximum=30)
                    origin=''
                    if reason=='客户退货':
                        if warehouse!=WAREHOUSES[2]:raise ValueError('客户退货请入不合格品仓库。')
                        cid=number(body,'customer_id');customer=store.con.execute('SELECT name FROM customers WHERE id=?',(cid,)).fetchone()
                        if customer is None:raise ValueError('请选择退货客户。')
                        counterparty=customer['name'];origin='客户退货'
                    callback=lambda:store.receipt(pid,location,lot,expiry,status,amount,reason,actor,counterparty,note,production_date=production,shelf_life_value=duration,shelf_life_unit=unit,warehouse=warehouse,disposition=disposition,origin=origin,receipt_date=receipt_date)
                elif route=='stock/issue':
                    if reason in ('发货','销售发货'):raise ValueError('发货请使用“发货开单”，选择客户后生成送货单。')
                    pos=number(body,'position_id');contract_no=text(body,'contract_no',maximum=300)
                    callback=lambda:{'id':store.issue(pos,amount,reason,actor,counterparty,note,contract_no=contract_no)}
                else:
                    pos=number(body,'position_id');expected=number(body,'expected_amount')
                    callback=lambda:store.count(pos,amount,reason,actor,note,expected_amount=expected)
                return service.request(store,user,body,{'stock/receipt':'入库','stock/issue':'出库','stock/count':'盘点调整'}[route],callback,address=address)
            if route in ('product/remove','product/restore'):
                pid=number(body,'id');reason=text(body,'reason',maximum=300)
                revision=body.get('revision')
                if not isinstance(revision,list) or len(revision)!=3:raise ValueError('缺少确认时的数据版本，请刷新。')
                callback=(lambda:store.remove_product(pid,actor,reason,tuple(revision),text(body,'action',maximum=10))) if route=='product/remove' else (lambda:store.restore_product(pid,actor,reason,tuple(revision)))
                result=service.request(store,user,body,route,callback,preflight=True,address=address)
                return {'ok':True,'message':result['message']}

            if route=='users':return {'users':[auth.public_user(r) for r in store.con.execute('SELECT * FROM lan_users ORDER BY id')]}
            if route=='audit':return {'rows':[readable_audit(r) for r in store.con.execute('SELECT * FROM lan_audit ORDER BY id DESC LIMIT 300')]}
            if route=='users/save':
                admin=store.con.execute('SELECT * FROM lan_users WHERE id=?',(user['id'],)).fetchone()
                if not auth.verify_password(admin,text(body,'current_password',maximum=128)):raise auth.AccessError('管理员当前密码不正确。')
                uid=number(body,'id',optional=True)
                with store.transaction():
                    before=None
                    if uid is None:
                        uid=auth.create_user(store.con,text(body,'username',maximum=32),text(body,'display_name',maximum=60),text(body,'password',maximum=128),text(body,'role',maximum=16))
                        updated=auth.public_user(store.con.execute('SELECT * FROM lan_users WHERE id=?',(uid,)).fetchone())
                    else:
                        before=store.con.execute('SELECT * FROM lan_users WHERE id=?',(uid,)).fetchone()
                        values={k:body[k] for k in ('username','display_name','role','active','password','expected_user') if k in body}
                        updated=auth.update_user(store.con,user,uid,values)
                    detail='账号编号 '+str(uid)+'；'+(auth.operator_name(before)+' → ' if before else '')+auth.operator_name(updated)
                    store._changed();auth.audit(store.con,user,'维护账号',detail,address)
                if uid==user['id']:
                    response=JSONResponse({'ok':True,'reauthenticate':True,'username':updated['username']})
                    response.delete_cookie(cookie,path='/',secure=secure_cookie,httponly=True,samesite='strict')
                    return response
                return {'ok':True,'reauthenticate':False,'username':updated['username']}

            if route=='users/delete':
                admin=store.con.execute('SELECT * FROM lan_users WHERE id=?',(user['id'],)).fetchone()
                if not auth.verify_password(admin,text(body,'current_password',maximum=128)):raise auth.AccessError('管理员当前密码不正确。')
                uid=number(body,'id')
                with store.transaction():
                    deleted=auth.delete_user(store.con,user,uid,text(body,'username',maximum=32))
                    store._changed()
                    auth.audit(store.con,user,'删除账号',auth.operator_name(deleted)+' · '+auth.ROLES[deleted['role']],address)
                service.discard_user_uploads(uid)
                return {'ok':True}

            if route=='backups':return {'directory':service.settings['backup_directory'],'status':service.backup_status,'files':service.backups()}
            if route=='backup/download':
                path=service.backup_path(query.get('name',''))
                auth.audit(store.con,user,'下载备份',path.name,address)
                return FileResponse(path,filename=path.name,media_type='application/octet-stream')
            if route=='backup/run':
                result=service.backup_now(force=True)
                if not result:raise ValueError(service.backup_status['error'] or '备份未完成。')
                auth.audit(store.con,user,'手动备份',Path(result).name,address)
                return {'ok':True}
            if route=='backup/location':
                service.set_backup_directory(text(body,'directory',maximum=1000))
                auth.audit(store.con,user,'修改备份目录',service.settings['backup_directory'],address)
                return {'ok':True,'status':service.backup_status}
            if route=='backup/restore':
                admin=store.con.execute('SELECT * FROM lan_users WHERE id=?',(user['id'],)).fetchone()
                if not auth.verify_password(admin,text(body,'current_password',maximum=128)):raise auth.AccessError('管理员当前密码不正确。')
                if body.get('confirmation')!='恢复库存':raise ValueError('请输入“恢复库存”确认。')
                return service.restore_inventory(store,user,text(body,'name',maximum=200))

            if route=='import/template':
                mode=query.get('mode','商品资料')
                if mode not in TEMPLATES:raise ValueError('导入类型无效。')
                return csv_response(mode.replace('商品资料','产品')+'_导入模板.csv',TEMPLATES[mode],[])
            if route=='import/preview':
                mode=text(body,'mode',maximum=10)
                if mode not in TEMPLATES:raise ValueError('导入类型无效。')
                name=text(body,'filename',maximum=120)
                if not name or Path(name).name!=name or any(c in name for c in ':<>|?*\x00/\\') or Path(name).suffix.lower() not in ('.csv','.xlsx'):
                    raise ValueError('请选择 CSV 或 XLSX 文件。')
                try:content=base64.b64decode(text(body,'content',maximum=7*1024*1024),validate=True)
                except ValueError:raise ValueError('上传文件内容无效。')
                if len(content)>5*1024*1024:raise ValueError('导入文件不能超过 5 MB。')
                now=time.time()
                for key,item in list(service.uploads.items()):
                    if item['expires']<now:
                        Path(item['path']).unlink(missing_ok=True);service.uploads.pop(key)
                if len(service.uploads)>=30:raise ValueError('待确认的导入较多，请先完成现有导入，或稍后重试。')
                token=secrets.token_urlsafe(32);folder=service.profile/'uploads'/token;folder.mkdir(parents=True)
                path=folder/name;path.write_bytes(content)
                try:
                    sheets=import_file_sheets(path)
                    sheet=text(body,'sheet',maximum=300) or None
                    source=read_import_file(path,sheet)
                    update=body.get('update_existing',False)
                    if type(update) is not bool:raise ValueError('更新选项无效。')
                    plan=preview_import(store,source,mode,update)
                    service.uploads[token]={'path':str(path),'plan':plan,'user_id':user['id'],'expires':now+1800}
                    return {'token':token,'sheets':sheets,'sheet':source.sheet,'can_import':plan.can_import,'problems':plan.problems,
                            'error_count':plan.error_count,'write_count':plan.write_count,'skip_count':plan.skip_count,
                            'rows':[dataclasses.asdict(row) for row in plan.rows]}
                except Exception:
                    path.unlink(missing_ok=True);raise
            if route=='import/apply':
                token=text(body,'token',maximum=100);item=service.uploads.get(token)
                if not item or item['user_id']!=user['id'] or item['expires']<time.time():raise ValueError('导入预览已失效，请重新上传预览。')
                result=service.request(store,user,body,'批量导入',lambda:apply_import(store,item['plan'],actor),preflight=True,address=address)
                return {'ok':True,'imported':result['imported'],'skipped':result['skipped']}
            if route=='export/stock':
                today=dt.date.today()
                rows=store.positions(True)
                receipt_notes=store.receipt_notes()
                response=csv_response('库存明细.csv',['商品名称','供应商/品牌','型号','规格','数量','单位','所属仓库','库位','批号','状态','处理属性','生产日期','有效期时长','有效期单位','到期日期','备注'],
                    ([excel_text(r['name']),excel_text(supplier_brand_text(r['supplier'],r['brand']))]+[excel_text(r[k]) for k in ('model','specification')]+[fmt_qty(r['amount']),excel_text(r['unit'])]+[excel_text(r[k]) for k in ('warehouse','location','lot')]+[status_label(effective_status(r['status'],r['expiry'],today)),excel_text(r['disposition'])]+[r['production_date'],r['shelf_life_value'] or '',{'year':'年','month':'月','day':'天'}.get(r['shelf_life_unit'],''),r['expiry'],excel_text(receipt_notes.get(r['id'],''))] for r in rows),archive=service.save_export)
                auth.audit(store.con,user,'导出库存','已保存到主机导出文件目录',address)
                return response
            if route=='export/movements':
                records=store.iter_movements(query.get('search','')[:300],query.get('kind',''))
                try:
                    response=csv_response('出入库记录.csv',['商品名称','供应商/品牌','型号','规格','数量变动','变动后数量','单位','日期','类型','合同号','所属仓库','库位','批号','状态','用途','操作人','对象','备注','商品信息来源','处理属性','来源','生产日期','有效期时长','有效期单位','到期日期'],
                        ([excel_text(r['name']),excel_text(supplier_brand_text(r['supplier'],r['brand']))]+[excel_text(r[k]) for k in ('model','specification')]+[fmt_qty(r['delta_milli']),fmt_qty(r['balance_milli']),excel_text(r['unit']),r['movement_date']]+[movement_kind_label(r)]+[excel_text(r[k]) for k in ('contract_no','warehouse','location','lot')]+[status_label(r['status'])]+[excel_text(r[k]) for k in ('reason','operator','counterparty','note')]+['升级时资料' if r['snapshot_origin']=='legacy' else '发生时快照']+[excel_text(r[k]) for k in ('disposition','origin')]+[r['production_date'],r['shelf_life_value'] or '',{'year':'年','month':'月','day':'天'}.get(r['shelf_life_unit'],''),r['expiry']] for r in records),archive=service.save_export)
                finally:records.close()
                auth.audit(store.con,user,'导出记录','已保存到主机导出文件目录',address)
                return response
            raise auth.AccessError('找不到该功能。',404)

    @app.api_route('/api/{route:path}',methods=['GET','POST'])
    async def api(request:Request,route:str):
        try:
            body={}
            if request.method=='POST':
                if request.headers.get('content-type','').split(';')[0]!='application/json':raise ValueError('请求格式无效。')
                data=bytearray()
                body_limit=ATTACHMENT_JSON_LIMIT if route=='shipment/attachment/upload' else BODY_LIMIT
                async for chunk in request.stream():
                    data.extend(chunk)
                    if len(data)>body_limit:return JSONResponse({'error':'上传内容过大。'},status_code=413)
                body=json.loads(data)
                if not isinstance(body,dict):raise ValueError('请求格式无效。')
            return await run_in_threadpool(dispatch,request,route,body)
        except auth.AccessError as exc:return JSONResponse({'error':str(exc)},status_code=exc.status)
        except (ValueError,TypeError,KeyError) as exc:return JSONResponse({'error':str(exc) if isinstance(exc,ValueError) else '请求字段不完整或格式错误。'},status_code=400)
        except sqlite3.Error as exc:
            if is_database_busy(exc):return JSONResponse({'error':'主机数据正在处理其他操作，请稍后重试。'},status_code=409)
            logging.exception('Database error in %s',route)
            return JSONResponse({'error':'主机数据处理失败，请联系管理员检查运行记录。'},status_code=500)
        except Exception:
            logging.exception('Request failed in %s',route)
            return JSONResponse({'error':'操作未完成，请联系管理员检查主机运行记录。'},status_code=500)
    return app
