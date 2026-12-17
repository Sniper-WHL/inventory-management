"""Warehouse transfers, customer records and immutable delivery documents."""
import datetime as dt
import base64
import hashlib
import json
import sqlite3
import uuid

from inventory_db import fmt_qty,parse_qty,required,timestamp,STATUSES,normalize_status
from inventory_contacts import contacts_for_save,addresses_for_save

WAREHOUSES=('合格品仓库','样品仓库','不合格品仓库')
DISPOSITIONS=('待处理','待退供应商','待报废')
BUSINESS_TABLES=('customers','shipments','shipment_items','shipment_attachments','shipment_cancellations','stock_issue_cancellations')


def install_issue_cancellations(con):
    con.execute('''CREATE TABLE stock_issue_cancellations (
        movement_id INTEGER PRIMARY KEY REFERENCES movements(id),
        reversal_id INTEGER NOT NULL UNIQUE REFERENCES movements(id),
        CHECK(movement_id <> reversal_id))''')


def install_shipment_corrections(con):
    con.execute('ALTER TABLE shipments ADD COLUMN replaces_id INTEGER REFERENCES shipments(id)')
    con.execute('CREATE UNIQUE INDEX idx_shipment_replaces ON shipments(replaces_id)')
    con.execute('''CREATE TABLE shipment_cancellations (
        shipment_id INTEGER PRIMARY KEY REFERENCES shipments(id),
        operator TEXT NOT NULL,reason TEXT NOT NULL,created_at TEXT NOT NULL)''')


def install_customer_details(con):
    con.execute("ALTER TABLE customers ADD COLUMN short_name TEXT NOT NULL DEFAULT ''")


def install_product_details(con):
    """Add commercial details without changing existing product or batch identities."""
    con.execute("ALTER TABLE products ADD COLUMN supplier TEXT NOT NULL DEFAULT ''")
    for column in ('brand_snapshot','supplier_snapshot','contract_no'):
        con.execute(f"ALTER TABLE movements ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    con.execute('''UPDATE movements SET brand_snapshot=COALESCE((
        SELECT p.brand FROM positions s JOIN products p ON p.id=s.product_id
        WHERE s.id=movements.position_id),'')''')
    con.execute('''UPDATE movements SET contract_no=COALESCE((
        SELECT h.contract_no FROM shipment_items i JOIN shipments h ON h.id=i.shipment_id
        WHERE i.movement_id=movements.id),'')''')


def install_schema(con):
    """Called within the store's create/upgrade transaction, with no executescript."""
    con.execute("ALTER TABLE products ADD COLUMN specification TEXT NOT NULL DEFAULT ''")
    con.execute("ALTER TABLE movements ADD COLUMN specification_snapshot TEXT NOT NULL DEFAULT ''")
    con.execute("ALTER TABLE movements ADD COLUMN operation_no TEXT NOT NULL DEFAULT ''")
    con.execute('''CREATE TABLE positions_v5 (
        id INTEGER PRIMARY KEY,product_id INTEGER NOT NULL REFERENCES products(id),
        location TEXT NOT NULL,lot TEXT NOT NULL DEFAULT '',expiry TEXT NOT NULL DEFAULT '',status TEXT NOT NULL,
        production_date TEXT NOT NULL DEFAULT '',shelf_life_value INTEGER NOT NULL DEFAULT 0,shelf_life_unit TEXT NOT NULL DEFAULT '',
        warehouse TEXT NOT NULL DEFAULT '合格品仓库' CHECK(warehouse IN ('合格品仓库','样品仓库','不合格品仓库')),
        disposition TEXT NOT NULL DEFAULT '',origin TEXT NOT NULL DEFAULT '',
        UNIQUE(product_id,location,lot,expiry,status,production_date,shelf_life_value,shelf_life_unit,warehouse,disposition,origin))''')
    con.execute('''INSERT INTO positions_v5(id,product_id,location,lot,expiry,status,production_date,shelf_life_value,shelf_life_unit)
        SELECT id,product_id,location,lot,expiry,status,production_date,shelf_life_value,shelf_life_unit FROM positions''')
    con.execute('DROP TABLE positions');con.execute('ALTER TABLE positions_v5 RENAME TO positions')
    con.execute('CREATE INDEX idx_positions_product ON positions(product_id)')
    con.execute('''CREATE TABLE customers (
        id INTEGER PRIMARY KEY,code TEXT NOT NULL UNIQUE COLLATE NOCASE,name TEXT NOT NULL,contact TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',address TEXT NOT NULL DEFAULT '',notes TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),revision TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')
    con.execute('''CREATE TABLE shipments (
        id INTEGER PRIMARY KEY,uid TEXT NOT NULL UNIQUE,number TEXT NOT NULL UNIQUE,customer_id INTEGER NOT NULL REFERENCES customers(id),
        customer_name TEXT NOT NULL,ship_date TEXT NOT NULL,contract_no TEXT NOT NULL,operator TEXT NOT NULL,created_at TEXT NOT NULL,
        document TEXT NOT NULL,pdf BLOB NOT NULL)''')
    con.execute('''CREATE TABLE shipment_items (
        id INTEGER PRIMARY KEY,shipment_id INTEGER NOT NULL REFERENCES shipments(id),position_id INTEGER NOT NULL REFERENCES positions(id),
        movement_id INTEGER NOT NULL UNIQUE REFERENCES movements(id),amount_milli INTEGER NOT NULL CHECK(amount_milli>0))''')
    con.execute('CREATE INDEX idx_shipment_customer ON shipments(customer_id)')


def warehouse_fields(warehouse,disposition='',origin=''):
    if warehouse not in WAREHOUSES:raise ValueError('请选择有效的仓库。')
    if origin not in ('','客户退货'):raise ValueError('库存来源无效。')
    if warehouse==WAREHOUSES[2]:
        disposition=disposition or '待处理'
        if disposition not in DISPOSITIONS:raise ValueError('请选择待处理、待退供应商或待报废。')
    elif disposition:raise ValueError('只有不合格品仓库可以填写处理属性。')
    return warehouse,disposition,origin


def ensure_position(store,product_id,location,lot,expiry,status,production_date,shelf_life_value,shelf_life_unit,
                    warehouse=WAREHOUSES[0],disposition='',origin=''):
    warehouse,disposition,origin=warehouse_fields(warehouse,disposition,origin)
    keys=('product_id','location','lot','expiry','status','production_date','shelf_life_value','shelf_life_unit','warehouse','disposition','origin')
    values=(product_id,location,lot,expiry,status,production_date,shelf_life_value,shelf_life_unit,warehouse,disposition,origin)
    store.con.execute('INSERT OR IGNORE INTO positions('+','.join(keys)+') VALUES('+','.join('?' for _ in keys)+')',values)
    return store.con.execute('SELECT id FROM positions WHERE '+' AND '.join(k+'=?' for k in keys),values).fetchone()[0]


def transfer(store,pos_id,amount,target_warehouse,location,disposition,status,reason,operator):
    qty=parse_qty(amount);reason=required(reason,'划转原因');operator=required(operator,'操作人')
    status=normalize_status(status)
    if status not in STATUSES:raise ValueError('目标库存状态无效。')
    with store.transaction():
        source=store.position(pos_id)
        if source is None:raise ValueError('来源库存不存在。')
        if store.product(source['product_id'])['archived']:raise ValueError('商品已停用。')
        if source['amount']<qty:raise ValueError('来源库存不足，请刷新后核对。')
        location=required(location or source['location'],'目标位置')
        target=ensure_position(store,source['product_id'],location,source['lot'],source['expiry'],status,
            source['production_date'],source['shelf_life_value'],source['shelf_life_unit'],target_warehouse,disposition,source['origin'])
        if target==pos_id:raise ValueError('目标与来源完全相同，无需划转。')
        number='HZ'+dt.datetime.now().strftime('%Y%m%d%H%M%S')+'-'+uuid.uuid4().hex[:8].upper()
        detail=f"{source['warehouse']} / {source['location']} → {target_warehouse} / {location}"
        store._write_movement(pos_id,'划出',reason,-qty,operator,'',detail,operation_no=number)
        store._write_movement(target,'划入',reason,qty,operator,'',detail,operation_no=number)
        store._changed()
        return {'ok':True,'number':number,'target_id':target}


def value(data,key,maximum=300,mandatory=False):
    result=data.get(key,'')
    if not isinstance(result,str) or len(result)>maximum:raise ValueError('字段内容无效或过长：'+key)
    result=result.strip()
    if mandatory and not result:raise ValueError({'name':'客户名称','contact':'联系人','address':'收货地址','reviewer':'出库审核人'}.get(key,key)+'不能为空。')
    return result


def save_customer(store,values,customer_id=None,expected_revision=None):
    if not isinstance(values,dict):raise ValueError('客户信息格式无效。')
    fields={key:value(values,key,1000 if key=='notes' else 300,key=='name')
            for key in ('name','short_name','contact','phone','notes')}
    code=value(values,'code',60)
    active=values.get('active',1)
    if active not in (0,1) or isinstance(active,str):raise ValueError('客户状态无效。')
    with store.transaction():
        old=None
        if customer_id is not None:
            old=store.con.execute('SELECT * FROM customers WHERE id=?',(customer_id,)).fetchone()
            if old is None:raise ValueError('客户不存在。')
            if expected_revision!=old['revision']:raise ValueError('客户信息已变化，请刷新后重新编辑。')
        contacts=contacts_for_save(values,old)
        first=contacts[0] if contacts else {'name':'','phone':''}
        fields['contact']=first['name'];fields['phone']=first['phone']
        contacts_json=json.dumps(contacts,ensure_ascii=False)
        addresses=addresses_for_save(values,old)
        fields['address']=addresses[0] if addresses else ''
        addresses_json=json.dumps(addresses,ensure_ascii=False)
        if customer_id is None:
            if not code:code='KH-'+uuid.uuid4().hex[:8].upper()
            try:
                row=store.con.execute('INSERT INTO customers(code,name,short_name,contact,phone,address,notes,active,revision,created_at,updated_at,contacts_json,addresses_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (code,*(fields[k] for k in ('name','short_name','contact','phone','address','notes')),active,str(uuid.uuid4()),timestamp(),timestamp(),contacts_json,addresses_json))
            except sqlite3.IntegrityError as exc:raise ValueError('客户编码已存在。') from exc
            customer_id=row.lastrowid
        else:
            if 'short_name' not in values:fields['short_name']=old['short_name']
            try:
                store.con.execute('UPDATE customers SET code=?,name=?,short_name=?,contact=?,phone=?,address=?,notes=?,active=?,revision=?,updated_at=?,contacts_json=?,addresses_json=? WHERE id=?',
                    (code or old['code'],*(fields[k] for k in ('name','short_name','contact','phone','address','notes')),active,str(uuid.uuid4()),timestamp(),contacts_json,addresses_json,customer_id))
            except sqlite3.IntegrityError as exc:raise ValueError('客户编码已存在。') from exc
        store._changed();return {'ok':True,'id':customer_id}


def prepare_shipment(store,customer_id,expected_customer,values,items,operator,replaces_id=None):
    """Build the same validated document for preview and commit, without writes."""
    from inventory_dates import validate_date
    from inventory_delivery import DELIVERY_LAYOUT_VERSION
    if not isinstance(values,dict) or not isinstance(items,list) or not 1<=len(items)<=100:
        raise ValueError('每张发货单需要 1～100 条商品明细。')
    ship_date=validate_date(value(values,'ship_date',10),'出库日期')
    if not ship_date:raise ValueError('请填写出库日期。')
    customer=store.con.execute('SELECT * FROM customers WHERE id=?',(customer_id,)).fetchone()
    if customer is None or not customer['active']:raise ValueError('客户不存在或已停用。')
    if expected_customer!=customer['revision']:raise ValueError('客户信息已变化，请重新选择客户。')
    contacts=contacts_for_save(values)
    first=contacts[0] if contacts else {'name':'','phone':''}
    doc={'customer_name':customer['name'],'customer_short_name':customer['short_name'],'_delivery_layout_version':DELIVERY_LAYOUT_VERSION,'ship_date':ship_date,
         'contacts':contacts,'contact':first['name'],'phone':first['phone'],
         'address':value(values,'address',1000),'contract_no':value(values,'contract_no'),
         'coa':value(values,'coa'),'reviewer':value(values,'reviewer',300,True),
         'note':value(values,'note',2000),'operator':required(operator,'操作人'),
         'company_name':'发货单位','service_phone':'','items':[]}
    if replaces_id is not None:
        parent=store.con.execute('''SELECT h.number,c.shipment_id FROM shipments h
            LEFT JOIN shipment_cancellations c ON c.shipment_id=h.id WHERE h.id=?''',(replaces_id,)).fetchone()
        if parent is None or parent['shipment_id'] is None:raise ValueError('只能从已撤回的发货单重新开单。')
        if store.con.execute('SELECT 1 FROM shipments WHERE replaces_id=?',(replaces_id,)).fetchone():
            raise ValueError('该单已经重新开单，请刷新后查看新单。')
        doc['replaces_number']=parent['number']
    seen=set();lines=[]
    for item in items:
        if not isinstance(item,dict) or not isinstance(item.get('position_id'),int) or isinstance(item['position_id'],bool):raise ValueError('批次编号无效。')
        pos_id=item['position_id']
        if pos_id in seen:raise ValueError('同一库存批次请合并数量后填写。')
        seen.add(pos_id);pos=store.position(pos_id)
        if pos is None:raise ValueError('所选批次不存在。')
        if pos['warehouse']==WAREHOUSES[2]:raise ValueError('不合格品不能发货，请先按实际情况划转。')
        if store.product(pos['product_id'])['archived']:raise ValueError('商品已停用，请先恢复使用。')
        if pos['status']!='可用':raise ValueError('只有“合格”状态的库存才能发货。')
        if pos['expiry'] and pos['expiry']<dt.date.today().isoformat():raise ValueError('该批次已超过到期日期，不能发货。')
        qty=parse_qty(item.get('amount'));note=value(item,'note',500)
        if pos['amount']<qty:raise ValueError('库存不足。当前数量：%s %s。'%(fmt_qty(pos['amount']),pos['unit']))
        doc['items'].append({k:pos[k] for k in ('sku','name','model','specification','unit','lot','production_date','expiry','warehouse','location')}
                            |{'quantity':fmt_qty(qty),'note':note})
        lines.append((pos_id,qty,note))
    fingerprint=hashlib.sha256(json.dumps(doc,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return doc,lines,fingerprint


def preview_shipment(store,customer_id,expected_customer,values,items,operator,replaces_id=None):
    from inventory_delivery import render_delivery_html
    own=not store.con.in_transaction
    if own:store.con.execute('BEGIN')
    try:
        doc,_,fingerprint=prepare_shipment(store,customer_id,expected_customer,values,items,operator,replaces_id)
        return {'html':render_delivery_html({**doc,'number':'待确认'},None), 'preview_hash':fingerprint}
    finally:
        if own:store.con.execute('ROLLBACK')


def create_shipment(store,customer_id,expected_customer,values,items,operator,*,expected_preview=None,replaces_id=None):
    from inventory_delivery import render_delivery
    from inventory_delivery_word import render_delivery_word
    with store.transaction():
        doc,lines,fingerprint=prepare_shipment(store,customer_id,expected_customer,values,items,operator,replaces_id)
        if expected_preview is not None and expected_preview!=fingerprint:
            raise ValueError('单据信息已变化，请返回修改并重新预览后确认出库。')
        day=dt.date.today().strftime('%Y%m%d');key='shipment_sequence_'+day
        old=store.con.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone();seq=int(old[0])+1 if old else 1
        store.con.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',(key,str(seq)))
        number=f'FH{day}-{seq:04d}';uid=str(uuid.uuid4());doc.update(number=number,uid=uid)
        links=[]
        for pos_id,qty,note in lines:
            movement=store.issue(pos_id,fmt_qty(qty),'发货',operator,doc['customer_name'],note,operation_no=number,contract_no=doc['contract_no'])
            links.append((pos_id,movement,qty))
        # PDF generation is part of the same transaction as the deduction.
        pdf=render_delivery(doc)
        # Freeze the editable format as well; later master-data edits cannot change it.
        doc['_word_document']=base64.b64encode(render_delivery_word(doc)).decode('ascii')
        row=store.con.execute('''INSERT INTO shipments(uid,number,customer_id,customer_name,ship_date,contract_no,operator,created_at,document,pdf,replaces_id)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)''',(uid,number,customer_id,doc['customer_name'],doc['ship_date'],doc['contract_no'],operator,timestamp(),json.dumps(doc,ensure_ascii=False),pdf,replaces_id))
        sid=row.lastrowid
        store.con.executemany('INSERT INTO shipment_items(shipment_id,position_id,movement_id,amount_milli) VALUES(?,?,?,?)',[(sid,*link) for link in links])
        store._changed();return {'ok':True,'id':sid,'number':number}


def _return_outbound_movement(store, movement, operator, reason, note):
    position = store.position(movement['position_id'])
    if position is None or store.product(position['product_id'])['archived']:
        raise ValueError('原批次的产品已停用，请先恢复产品使用。')
    mid = store._write_movement(
        movement['position_id'], '出库撤回', reason, -movement['delta_milli'],
        operator, movement['counterparty'], note,
        operation_no=movement['operation_no'], contract_no=movement['contract_no'],
    )
    snapshots = ('sku_snapshot','name_snapshot','model_snapshot','unit_snapshot','specification_snapshot',
                 'brand_snapshot','supplier_snapshot','snapshot_origin')
    store.con.execute('UPDATE movements SET '+','.join(key+'=?' for key in snapshots)+' WHERE id=?',
                      tuple(movement[key] for key in snapshots)+(mid,))
    return mid


def withdraw_stock_issue(store, movement_id, reason, operator):
    reason = required(reason, '撤销原因')
    operator = required(operator, '操作人')
    if len(reason) > 1000:
        raise ValueError('撤销原因不能超过 1000 字。')
    with store.transaction():
        movement = store.con.execute('SELECT * FROM movements WHERE id=?', (movement_id,)).fetchone()
        if movement is None or movement['kind'] != '出库' or movement['delta_milli'] >= 0:
            raise ValueError('请选择一条出库记录。')
        if store.con.execute('SELECT 1 FROM shipment_items WHERE movement_id=?', (movement_id,)).fetchone():
            raise ValueError('请从对应发货单撤销整单出库。')
        if store.con.execute('SELECT 1 FROM stock_issue_cancellations WHERE movement_id=?', (movement_id,)).fetchone():
            raise ValueError('该笔出库已撤销。')
        reversal_id = _return_outbound_movement(
            store, movement, operator, '撤销出库', f'撤销记录 #{movement_id}：{reason}',
        )
        store.con.execute('INSERT INTO stock_issue_cancellations VALUES(?,?)', (movement_id, reversal_id))
        store._changed()
        return {'ok': True, 'id': movement_id, 'reversal_id': reversal_id}


def withdraw_shipment(store,shipment_id,reason,operator):
    reason=required(reason,'撤回原因');operator=required(operator,'操作人')
    if len(reason)>1000:raise ValueError('撤回原因不能超过 1000 字。')
    with store.transaction():
        shipment=store.con.execute('SELECT * FROM shipments WHERE id=?',(shipment_id,)).fetchone()
        if shipment is None:raise ValueError('发货单不存在。')
        if store.con.execute('SELECT 1 FROM shipment_cancellations WHERE shipment_id=?',(shipment_id,)).fetchone():
            raise ValueError('该发货单已撤销。')
        lines=store.con.execute('''SELECT i.position_id AS original_position_id,i.amount_milli,m.* FROM shipment_items i
            JOIN movements m ON m.id=i.movement_id WHERE i.shipment_id=? ORDER BY i.id''',(shipment_id,)).fetchall()
        if not lines:raise ValueError('该单缺少库存关联，无法自动撤回，请联系管理员。')
        for line in lines:
            if (line['kind'] != '出库' or line['delta_milli'] != -line['amount_milli']
                    or line['position_id'] != line['original_position_id']):
                raise ValueError('原单库存关联不一致，无法撤销。')
            _return_outbound_movement(store, line, operator, '发货撤回', f"撤回 {shipment['number']}：{reason}")
        store.con.execute('INSERT INTO shipment_cancellations VALUES(?,?,?,?)',(shipment_id,operator,reason,timestamp()))
        store._changed()
        return {'ok':True,'id':shipment_id,'number':shipment['number']}
