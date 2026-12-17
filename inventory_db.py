"""Local, single-writer prototype data store. No network access."""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from decimal import Decimal, DecimalException, localcontext
from pathlib import Path
from inventory_dates import validate_date,parse_warning_days,resolve_batch_dates
from inventory_backup_names import BackupNameExists,timestamped_backup

APP_ID = 0x49564E54
SCHEMA_VERSION = 13
MOVEMENT_DATE_SQL = "COALESCE(NULLIF(m.receipt_date,''), substr(m.created_at,1,10))"
SCALE = Decimal('1000')
MAX_MILLI = 9_000_000_000_000_000
STATUSES = ('可用', '待检', '损坏')
STATUS_LABELS = {'可用': '合格', '待检': '待检', '损坏': '不合格'}
BACKUP_TIMEOUT = 5.0


def status_label(value):
    return STATUS_LABELS.get(value, value)


def supplier_brand_text(supplier='',brand=''):
    return ' / '.join(str(value).strip() for value in (supplier,brand) if str(value or '').strip())


def normalize_status(value):
    # Keep existing position identities; both old and new labels use the same stored value.
    return {label: code for code, label in STATUS_LABELS.items()}.get(value, value)


def effective_status(value, expiry, today=None):
    """Current quality follows the host date without rewriting past ledger entries."""
    value=normalize_status(value)
    if value=='可用' and expiry and expiry<(today or dt.date.today()).isoformat():
        return '损坏'
    return value


class BackupCancelled(Exception):
    """An explicitly cancelled background snapshot is not a successful backup."""


def is_database_busy(exc):
    return isinstance(exc,sqlite3.OperationalError) and any(
        word in str(exc).lower() for word in ('locked','busy'))


def timestamp():
    return dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def parse_qty(value, allow_zero=False):
    text = str(value).strip()
    if len(text) > 128:
        raise ValueError('数量输入过长。')
    try:
        amount = Decimal(text)
    except (DecimalException, ValueError):
        raise ValueError('请输入有效的数量。')
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero):
        raise ValueError('数量必须大于零。' if not allow_zero else '数量不能小于零。')
    if amount > Decimal(MAX_MILLI) / SCALE:
        raise ValueError('数量过大。')
    # Validate before multiplying: the default Decimal context can silently
    # round long inputs, or overflow on an extreme scientific exponent.
    with localcontext() as context:
        context.prec = 40
        if amount != amount.quantize(Decimal('0.001')):
            raise ValueError('数量最多支持 3 位小数。')
        return int(amount * SCALE)


def fmt_qty(amount):
    number = Decimal(int(amount)) / SCALE
    return format(number, 'f').rstrip('0').rstrip('.') if number % 1 else str(int(number))


def validate_expiry(value):
    return validate_date(value,'到期日期')


def required(value, label):
    text = str(value or '').strip()
    if not text:
        raise ValueError(label + '不能为空。')
    if len(text) > 300:
        raise ValueError(label + '过长。')
    return text


def install_receipt_and_address_fields(connection):
    connection.execute("ALTER TABLE movements ADD COLUMN receipt_date TEXT NOT NULL DEFAULT ''")
    connection.execute("ALTER TABLE customers ADD COLUMN addresses_json TEXT NOT NULL DEFAULT '[]'")


class Store:
    def __init__(self, path):
        self.path = str(Path(path).resolve())
        self.con = None
        self.migration_backup = None

    @classmethod
    def create(cls, path):
        target = Path(path).resolve()
        if not target.parent.is_dir():
            raise ValueError('所选文件夹不存在。')
        try:
            with open(target, 'xb'):
                pass
        except FileExistsError:
            raise ValueError('该文件已存在。请换一个文件名，避免覆盖原有数据。')
        try:
            store = cls(target)
            con = sqlite3.connect(str(target), timeout=10, isolation_level=None)
            try:
                con.executescript('''
                    PRAGMA journal_mode=DELETE;
                    PRAGMA foreign_keys=ON;
                    PRAGMA application_id=1230392916;
                    PRAGMA user_version=4;
                    BEGIN IMMEDIATE;
                    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    CREATE TABLE products (
                        id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        name TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', brand TEXT NOT NULL DEFAULT '',
                        category TEXT NOT NULL, unit TEXT NOT NULL, min_milli INTEGER NOT NULL DEFAULT 0,
                        notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
                        expiry_warning_days INTEGER NOT NULL DEFAULT 30 CHECK(expiry_warning_days BETWEEN 0 AND 36500)
                    );
                    CREATE TABLE positions (
                        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
                        location TEXT NOT NULL, lot TEXT NOT NULL DEFAULT '', expiry TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL, production_date TEXT NOT NULL DEFAULT '',
                        shelf_life_value INTEGER NOT NULL DEFAULT 0, shelf_life_unit TEXT NOT NULL DEFAULT '',
                        UNIQUE(product_id, location, lot, expiry, status, production_date, shelf_life_value, shelf_life_unit)
                    );
                    CREATE TABLE movements (
                        id INTEGER PRIMARY KEY, position_id INTEGER NOT NULL REFERENCES positions(id),
                        kind TEXT NOT NULL, reason TEXT NOT NULL, delta_milli INTEGER NOT NULL,
                        balance_milli INTEGER NOT NULL, operator TEXT NOT NULL,
                        counterparty TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        sku_snapshot TEXT NOT NULL, name_snapshot TEXT NOT NULL,
                        model_snapshot TEXT NOT NULL, unit_snapshot TEXT NOT NULL,
                        snapshot_origin TEXT NOT NULL DEFAULT 'captured'
                    );
                    CREATE TABLE master_history (
                        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
                        operator TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL
                    );
                    CREATE INDEX idx_positions_product ON positions(product_id);
                    CREATE INDEX idx_movements_position ON movements(position_id);
                    COMMIT;
                ''')
                from inventory_business import install_schema,install_product_details,install_customer_details
                con.execute('BEGIN IMMEDIATE')
                install_schema(con)
                install_product_details(con)
                install_customer_details(con)
                from inventory_attachments import install_schema as install_attachments
                install_attachments(con)
                from inventory_contacts import install_schema as install_contacts
                from inventory_attachments import install_deletion,install_purge
                install_contacts(con);install_deletion(con);install_purge(con)
                from inventory_business import install_shipment_corrections, install_issue_cancellations
                install_shipment_corrections(con)
                install_issue_cancellations(con)
                install_receipt_and_address_fields(con)
                con.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
                con.execute('COMMIT')
                con.execute('INSERT INTO meta(key,value) VALUES (?,?)', ('file_id', str(uuid.uuid4())))
                con.execute('INSERT INTO meta(key,value) VALUES (?,?)', ('created_at', timestamp()))
                con.execute('INSERT INTO meta(key,value) VALUES (?,?)', ('change_count', '0'))
            finally:
                con.close()
            store.open()
            return store
        except Exception:
            try:
                target.unlink()
            except OSError:
                pass
            raise

    def open(self):
        if self.con is not None:
            return self
        p = Path(self.path)
        if not p.is_file():
            raise ValueError('找不到数据文件。')
        uri = p.as_uri() + '?mode=ro'
        try:
            with closing(sqlite3.connect(uri, uri=True)) as test:
                app_id = test.execute('PRAGMA application_id').fetchone()[0]
                version = test.execute('PRAGMA user_version').fetchone()[0]
                tables = {r[0] for r in test.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if app_id != APP_ID or version not in range(1,SCHEMA_VERSION+1) or not {'meta','products','positions','movements','master_history'}.issubset(tables):
                    raise ValueError('这不是受支持的库存数据文件。')
                if test.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('数据文件检查未通过，请使用备份。')
                if not test.execute("SELECT value FROM meta WHERE key='file_id'").fetchone():
                    raise ValueError('数据文件缺少必要信息。')
                if test.execute('PRAGMA foreign_key_check').fetchone():
                    raise ValueError('数据文件存在无效关联，请使用备份。')
                # Check the actual columns before accepting or migrating a file.
                test.execute('SELECT sku,name,model,unit,min_milli,category,brand,notes,created_at FROM products LIMIT 0')
                test.execute('SELECT product_id,location,lot,expiry,status FROM positions LIMIT 0')
                test.execute('SELECT position_id,kind,reason,delta_milli,balance_milli,operator,counterparty,note,created_at FROM movements LIMIT 0')
                test.execute('SELECT product_id,operator,details,created_at FROM master_history LIMIT 0')
                if version >= 2:
                    test.execute('SELECT sku_snapshot,name_snapshot,model_snapshot,unit_snapshot,snapshot_origin FROM movements LIMIT 0')
                if version >= 3:
                    test.execute('SELECT archived FROM products LIMIT 0')
                if version >= 4:
                    test.execute('SELECT expiry_warning_days FROM products LIMIT 0')
                    test.execute('SELECT production_date,shelf_life_value,shelf_life_unit FROM positions LIMIT 0')
                if version >= 5:
                    test.execute('SELECT specification FROM products LIMIT 0')
                    test.execute('SELECT warehouse,disposition,origin FROM positions LIMIT 0')
                    test.execute('SELECT specification_snapshot,operation_no FROM movements LIMIT 0')
                    test.execute('SELECT id,code,name,contact,phone,address,notes,active,revision,created_at,updated_at FROM customers LIMIT 0')
                    test.execute('SELECT id,uid,number,customer_id,customer_name,ship_date,contract_no,operator,created_at,document,pdf FROM shipments LIMIT 0')
                    test.execute('SELECT id,shipment_id,position_id,movement_id,amount_milli FROM shipment_items LIMIT 0')
                if version >= 6:
                    test.execute('SELECT supplier FROM products LIMIT 0')
                    test.execute('SELECT brand_snapshot,supplier_snapshot,contract_no FROM movements LIMIT 0')
                if version >= 7:
                    test.execute('SELECT short_name FROM customers LIMIT 0')
                if version >= 8:
                    test.execute('SELECT id,shipment_id,stored_name,original_name,media_type,byte_size,sha256,operator,created_at FROM shipment_attachments LIMIT 0')
                if version >= 9:
                    test.execute('SELECT contacts_json FROM customers LIMIT 0')
                    test.execute('SELECT deleted_at,deleted_by FROM shipment_attachments LIMIT 0')
                if version >= 10:
                    test.execute('SELECT purged_at,purged_by FROM shipment_attachments LIMIT 0')
                if version >= 11:
                    test.execute('SELECT replaces_id FROM shipments LIMIT 0')
                    test.execute('SELECT shipment_id,operator,reason,created_at FROM shipment_cancellations LIMIT 0')
                if version >= 12:
                    test.execute('SELECT movement_id,reversal_id FROM stock_issue_cancellations LIMIT 0')
                if version >= 13:
                    test.execute('SELECT receipt_date FROM movements LIMIT 0')
                    test.execute('SELECT addresses_json FROM customers LIMIT 0')
        except sqlite3.DatabaseError as e:
            raise ValueError('无法读取数据文件，文件可能损坏或格式不正确。') from e
        self.con = sqlite3.connect(p.as_uri() + '?mode=rw', uri=True, timeout=10, isolation_level=None)
        try:
            self.con.row_factory = sqlite3.Row
            self.con.execute('PRAGMA foreign_keys=ON')
            self.con.execute('PRAGMA busy_timeout=10000')
            self.con.execute('PRAGMA synchronous=FULL')
            if version < SCHEMA_VERSION:
                self._upgrade_schema()
        except Exception:
            self.close()
            raise
        return self

    def _upgrade_schema(self):
        """Keep a verified original before one transactional schema upgrade."""
        target = timestamped_backup(self.backup,Path(self.path).parent,Path(self.path).stem+'_升级前备份')
        self.migration_backup = str(target)
        self.con.execute('PRAGMA foreign_keys=OFF')
        try:
            self._begin()
            version=self.con.execute('PRAGMA user_version').fetchone()[0]
            if version == 1:
                for column in ('sku', 'name', 'model', 'unit'):
                    self.con.execute(f"ALTER TABLE movements ADD COLUMN {column}_snapshot TEXT NOT NULL DEFAULT ''")
                    self.con.execute(f'''UPDATE movements SET {column}_snapshot=(
                        SELECT p.{column} FROM positions s JOIN products p ON p.id=s.product_id
                        WHERE s.id=movements.position_id)''')
                self.con.execute("ALTER TABLE movements ADD COLUMN snapshot_origin TEXT NOT NULL DEFAULT 'captured'")
                self.con.execute("UPDATE movements SET snapshot_origin='legacy'")
            if version in (1,2):
                self.con.execute('ALTER TABLE products ADD COLUMN archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1))')
            if version<4:
                product_columns={r[1] for r in self.con.execute('PRAGMA table_info(products)')}
                if 'expiry_warning_days' not in product_columns:
                    self.con.execute('ALTER TABLE products ADD COLUMN expiry_warning_days INTEGER NOT NULL DEFAULT 30 CHECK(expiry_warning_days BETWEEN 0 AND 36500)')
                position_columns={r[1] for r in self.con.execute('PRAGMA table_info(positions)')}
                if 'production_date' not in position_columns:
                    self.con.execute('''CREATE TABLE positions_v4 (
                        id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
                        location TEXT NOT NULL, lot TEXT NOT NULL DEFAULT '', expiry TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL, production_date TEXT NOT NULL DEFAULT '',
                        shelf_life_value INTEGER NOT NULL DEFAULT 0, shelf_life_unit TEXT NOT NULL DEFAULT '',
                        UNIQUE(product_id,location,lot,expiry,status,production_date,shelf_life_value,shelf_life_unit))''')
                    self.con.execute('INSERT INTO positions_v4(id,product_id,location,lot,expiry,status) SELECT id,product_id,location,lot,expiry,status FROM positions')
                    self.con.execute('DROP TABLE positions')
                    self.con.execute('ALTER TABLE positions_v4 RENAME TO positions')
                    self.con.execute('CREATE INDEX idx_positions_product ON positions(product_id)')
            if version<5:
                from inventory_business import install_schema
                install_schema(self.con)
            if version<6:
                from inventory_business import install_product_details
                install_product_details(self.con)
            if version<7:
                from inventory_business import install_customer_details
                install_customer_details(self.con)
            if version<8:
                from inventory_attachments import install_schema as install_attachments
                install_attachments(self.con)
            if version<9:
                from inventory_contacts import install_schema as install_contacts
                from inventory_attachments import install_deletion
                install_contacts(self.con);install_deletion(self.con)
            if version<10:
                from inventory_attachments import install_purge
                install_purge(self.con)
            if version<11:
                from inventory_business import install_shipment_corrections
                install_shipment_corrections(self.con)
            if version<12:
                from inventory_business import install_issue_cancellations
                install_issue_cancellations(self.con)
            if version<13:
                install_receipt_and_address_fields(self.con)
            self.con.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
            self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('upgraded_at',?)", (timestamp(),))
            if self.con.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('升级后的关联检查未通过，已取消升级。')
            self.con.execute('COMMIT')
        except Exception:
            if self.con.in_transaction:self.con.execute('ROLLBACK')
            raise
        finally:self.con.execute('PRAGMA foreign_keys=ON')

    def close(self):
        if self.con:
            self.con.close()
            self.con = None

    @contextmanager
    def read_timeout(self,milliseconds=100):
        """Keep interactive reads short without changing transaction write policy."""
        original=self.con.execute('PRAGMA busy_timeout').fetchone()[0]
        self.con.execute('PRAGMA busy_timeout='+str(int(milliseconds)))
        try:
            yield
        finally:
            self.con.execute('PRAGMA busy_timeout='+str(original))

    def _begin(self):
        self.con.execute('BEGIN IMMEDIATE')

    @contextmanager
    def transaction(self):
        """Allow one batch to reuse normal validated operations atomically."""
        nested = self.con.in_transaction
        savepoint = 'inventory_' + uuid.uuid4().hex
        if nested:
            self.con.execute('SAVEPOINT ' + savepoint)
        else:
            self._begin()
        try:
            yield
            self.con.execute('RELEASE SAVEPOINT ' + savepoint if nested else 'COMMIT')
        except BaseException:
            if self.con.in_transaction:
                if nested:
                    self.con.execute('ROLLBACK TO SAVEPOINT ' + savepoint)
                    self.con.execute('RELEASE SAVEPOINT ' + savepoint)
                else:
                    self.con.execute('ROLLBACK')
            raise

    def _changed(self):
        self.con.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='change_count'")
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('last_change',?)", (timestamp(),))
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('change_token',?)", (str(uuid.uuid4()),))

    def info(self):
        return {r['key']: r['value'] for r in self.con.execute('SELECT key,value FROM meta')}

    def products(self,include_archived=True,*,include_has_records=False):
        where='' if include_archived else ' WHERE p.archived=0'
        usage = ''
        if include_has_records:
            usage = ''', EXISTS(SELECT 1 FROM positions s JOIN movements m ON m.position_id=s.id
                WHERE s.product_id=p.id) AS has_records'''
        return self.con.execute('SELECT p.*'+usage+' FROM products p'+where+' ORDER BY p.sku COLLATE NOCASE').fetchall()

    def product(self, product_id):
        return self.con.execute('SELECT * FROM products WHERE id=?', (product_id,)).fetchone()

    def product_has_records(self, product_id):
        return bool(self.con.execute('''SELECT 1 FROM positions s JOIN movements m ON m.position_id=s.id
            WHERE s.product_id=? LIMIT 1''',(product_id,)).fetchone())

    def archived_product_ids(self):
        return {row[0] for row in self.con.execute('SELECT id FROM products WHERE archived=1')}

    def revision(self):
        info=self.info()
        return info['file_id'],info.get('change_count','0'),info.get('change_token','')

    def product_removal_info(self,product_id):
        product=self.product(product_id)
        if product is None: raise ValueError('商品不存在，请刷新列表。')
        has_records=self.product_has_records(product_id)
        has_stock=bool(self.con.execute('''SELECT s.id FROM positions s LEFT JOIN movements m ON m.position_id=s.id
            WHERE s.product_id=? GROUP BY s.id HAVING COALESCE(SUM(m.delta_milli),0)<>0 LIMIT 1''',(product_id,)).fetchone())
        return dict(product=dict(product),has_records=has_records,has_stock=has_stock,
                    action='archive' if has_records else 'delete')

    def _product_action_backup(self):
        if self.con.in_transaction:
            raise ValueError('请先完成当前操作，再删除、停用或恢复商品。')
        folder=Path(self.path).parent/'商品操作前备份'
        path=timestamped_backup(self.backup,folder,Path(self.path).stem)
        return str(path)

    def remove_product(self,product_id,operator,reason,expected_revision=None,expected_action=None):
        operator=required(operator,'操作人'); reason=required(reason,'操作原因')
        initial=self.product_removal_info(product_id)
        if initial['has_stock']:
            raise ValueError('商品仍有库存，不能删除或停用。请先核对并通过正常出库、退货等流程处理库存。')
        if initial['product']['archived']:
            raise ValueError('商品已经停用；如需继续使用，请点击“恢复使用”。')
        revision=self.revision()
        if expected_revision is not None and revision!=expected_revision:
            raise ValueError('商品或库存数据已变化，请关闭窗口、刷新后重新确认。')
        if expected_action is not None and initial['action']!=expected_action:
            raise ValueError('商品情况已变化，请刷新后重新确认。')
        backup=self._product_action_backup()
        with self.transaction():
            if self.revision()!=revision:
                raise ValueError('商品或库存数据已变化，请关闭窗口、刷新后重新确认。')
            current=self.product_removal_info(product_id)
            if current['has_stock'] or current['action']!=initial['action'] or current['product']['archived']:
                raise ValueError('商品情况已变化，请刷新后重新确认。')
            product=current['product']
            if current['action']=='archive':
                self.con.execute('UPDATE products SET archived=1 WHERE id=?',(product_id,))
                self.con.execute('INSERT INTO master_history(product_id,operator,details,created_at) VALUES(?,?,?,?)',
                    (product_id,operator,'停用商品：'+reason,timestamp()))
            else:
                # Preserve deletion evidence outside the product's FK-dependent rows.
                history=[dict(row) for row in self.con.execute('SELECT * FROM master_history WHERE product_id=? ORDER BY id',(product_id,))]
                audit=dict(action='delete',product=product,operator=operator,reason=reason,time=timestamp(),history=history)
                self.con.execute('INSERT INTO meta(key,value) VALUES(?,?)',
                    ('product_deleted_'+uuid.uuid4().hex,json.dumps(audit,ensure_ascii=False)))
                self.con.execute('DELETE FROM positions WHERE product_id=?',(product_id,))
                self.con.execute('DELETE FROM master_history WHERE product_id=?',(product_id,))
                self.con.execute('DELETE FROM products WHERE id=?',(product_id,))
            self._changed()
        verb='停用' if current['action']=='archive' else '删除'
        return dict(action=current['action'],backup=backup,message=f"已{verb}商品 {product['name']}")

    def restore_product(self,product_id,operator,reason,expected_revision=None):
        operator=required(operator,'操作人'); reason=required(reason,'操作原因')
        product=self.product(product_id)
        if product is None: raise ValueError('商品不存在，请刷新列表。')
        if not product['archived']: raise ValueError('商品正在使用，无需恢复。')
        revision=self.revision()
        if expected_revision is not None and revision!=expected_revision:
            raise ValueError('商品或库存数据已变化，请刷新后重新确认。')
        backup=self._product_action_backup()
        with self.transaction():
            product=self.product(product_id)
            if self.revision()!=revision or product is None or not product['archived']:
                raise ValueError('商品情况已变化，请刷新后重新确认。')
            self.con.execute('UPDATE products SET archived=0 WHERE id=?',(product_id,))
            self.con.execute('INSERT INTO master_history(product_id,operator,details,created_at) VALUES(?,?,?,?)',
                (product_id,operator,'恢复商品：'+reason,timestamp()))
            self._changed()
        return dict(action='restore',backup=backup,message=f"已恢复商品 {product['name']}")

    def save_product(self, values, operator, product_id=None, expected_product=None, *, allow_unit_rename=False):
        operator = required(operator, '操作人')
        sku = str(values.get('sku') or '').strip()
        if sku:sku=required(sku,'商品编码')
        name = required(values.get('name'), '商品名称')
        category = required(values.get('category'), '商品类别')
        unit = required(values.get('unit'), '基础单位')
        model = str(values.get('model') or '').strip()
        specification = str(values.get('specification') or '').strip()
        brand = str(values.get('brand') or '').strip()
        supplier = str(values.get('supplier') or '').strip()
        if len(supplier)>300:raise ValueError('供应商过长。')
        notes = str(values.get('notes') or '').strip()
        minimum = parse_qty(values.get('minimum') or '0', allow_zero=True)
        try:
            with self.transaction():
                if product_id is None:
                    sku=sku or 'P-'+uuid.uuid4().hex
                    warning_days=parse_warning_days(values.get('expiry_warning_days'))
                    cur = self.con.execute('INSERT INTO products(sku,name,model,brand,category,unit,min_milli,notes,created_at,expiry_warning_days,specification,supplier) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (sku, name, model, brand, category, unit, minimum, notes, timestamp(),warning_days,specification,supplier))
                    product_id = cur.lastrowid
                    details = '新建商品：%s / %s / %s；供应商：%s；品牌：%s' % (name, model, unit, supplier, brand)
                else:
                    old = self.product(product_id)
                    if not old:
                        raise ValueError('商品不存在。')
                    if old['archived']:
                        raise ValueError('商品已停用，请先恢复使用后再修改资料。')
                    if 'specification' not in values:specification=old['specification']
                    if 'supplier' not in values:supplier=old['supplier']
                    sku=sku or old['sku']
                    warning_days=parse_warning_days(values.get('expiry_warning_days'),old['expiry_warning_days'])
                    if expected_product is not None and dict(old) != dict(expected_product):
                        raise ValueError('商品信息已被其他窗口修改。本次修改未保存，请关闭编辑窗口、刷新后重新编辑。')
                    restricted_change = old['sku'] != sku or (old['unit'] != unit and not allow_unit_rename)
                    if restricted_change and self.product_has_records(product_id):
                        raise ValueError('已有库存记录的商品不能更改商品编码或基础单位。')
                    details = '修改商品：' + '；'.join('%s: %s → %s' % (label, old[key], new) for key,label,new in [('name','名称',name),('model','型号',model),('brand','品牌',brand),('supplier','供应商',supplier),('category','类别',category),('unit','单位',unit),('notes','备注',notes)] if old[key] != new)
                    details += '；预警数量：%s → %s' % (fmt_qty(old['min_milli']), fmt_qty(minimum))
                    details += '；到期提醒天数：%s → %s' % (old['expiry_warning_days'],warning_days)
                    if old['specification']!=specification:details+='；规格：'+old['specification']+' → '+specification
                    self.con.execute('UPDATE products SET sku=?,name=?,model=?,brand=?,category=?,unit=?,min_milli=?,notes=?,expiry_warning_days=?,specification=?,supplier=? WHERE id=?',
                        (sku, name, model, brand, category, unit, minimum, notes,warning_days,specification,supplier,product_id))
                self.con.execute('INSERT INTO master_history(product_id,operator,details,created_at) VALUES(?,?,?,?)', (product_id,operator,details,timestamp()))
                self._changed()
            return product_id
        except sqlite3.IntegrityError as e:
            raise ValueError('商品编码已存在，请使用唯一编码。') from e

    def positions(self, include_zero=False):
        clause = '' if include_zero else 'HAVING COALESCE(SUM(m.delta_milli),0) <> 0'
        sql = '''SELECT s.id,s.product_id,p.sku,p.name,p.model,p.specification,p.brand,p.supplier,p.unit,p.category,p.min_milli,p.expiry_warning_days,
                        s.warehouse,s.disposition,s.origin,s.location,s.lot,s.expiry,s.status,s.production_date,s.shelf_life_value,s.shelf_life_unit,COALESCE(SUM(m.delta_milli),0) AS amount
                 FROM positions s JOIN products p ON p.id=s.product_id
                 LEFT JOIN movements m ON m.position_id=s.id
                 GROUP BY s.id %s ORDER BY p.sku,s.location,s.lot,s.expiry,s.status''' % clause
        return self.con.execute(sql).fetchall()

    def position(self, pos_id):
        sql = '''SELECT s.*,p.sku,p.name,p.model,p.specification,p.brand,p.supplier,p.unit,COALESCE(SUM(m.delta_milli),0) AS amount
                 FROM positions s JOIN products p ON p.id=s.product_id
                 LEFT JOIN movements m ON m.position_id=s.id WHERE s.id=? GROUP BY s.id'''
        return self.con.execute(sql,(pos_id,)).fetchone()

    def receipt_notes(self):
        """Read batch receipt notes, carrying only notes known at each transfer.

        Reconstruct from immutable movements so old batches need no migration.
        Product notes and issue/count/transfer descriptions are not receipt notes.
        """
        notes={};pending={}
        rows=self.con.execute('''SELECT position_id,kind,note,operation_no FROM movements
            WHERE kind IN ('划出','划入') OR (kind='入库' AND TRIM(note)<>'') ORDER BY id''')
        try:
            for row in rows:
                pos=row['position_id'];kind=row['kind'];operation=row['operation_no']
                if kind=='入库':
                    note=row['note'].strip()
                    if note:notes.setdefault(pos,{})[note]=None
                elif kind=='划出' and operation:
                    pending[operation]=tuple(notes.get(pos,{}))
                elif kind=='划入' and operation:
                    inherited=pending.pop(operation,())
                    if inherited:notes.setdefault(pos,{}).update(dict.fromkeys(inherited))
        finally:rows.close()
        return {pos:'\n'.join(values) for pos,values in notes.items()}

    def receipt(self, product_id, location, lot, expiry, status, amount, reason, operator, counterparty='', note='',*,production_date='',shelf_life_value='',shelf_life_unit='',warehouse='合格品仓库',disposition='',origin='',receipt_date=''):
        location=required(location,'仓库 / 位置'); reason=required(reason,'入库用途'); operator=required(operator,'操作人')
        lot=str(lot or '').strip()
        receipt_date=validate_date(receipt_date,'入库日期')
        if receipt_date and receipt_date>dt.date.today().isoformat():
            raise ValueError('入库日期不能晚于今天。')
        production_date,shelf_life_value,shelf_life_unit,expiry=resolve_batch_dates(production_date,shelf_life_value,shelf_life_unit,expiry)
        status=normalize_status(status)
        if status not in STATUSES: raise ValueError('库存状态无效。')
        qty=parse_qty(amount)
        with self.transaction():
            product=self.product(product_id)
            if not product: raise ValueError('商品不存在。')
            if product['archived']: raise ValueError('商品已停用，请先恢复使用后再入库。')
            from inventory_business import ensure_position
            pos=ensure_position(self,product_id,location,lot,expiry,status,production_date,shelf_life_value,shelf_life_unit,warehouse,disposition,origin)
            self._write_movement(pos,'入库',reason,qty,operator,counterparty,note,receipt_date=receipt_date)
            self._changed()

    def issue(self, pos_id, amount, reason, operator, counterparty='', note='',*,operation_no='',contract_no=''):
        reason=required(reason,'出库用途'); operator=required(operator,'操作人'); qty=parse_qty(amount)
        with self.transaction():
            pos=self.position(pos_id)
            if not pos: raise ValueError('该库存记录不存在。')
            if self.product(pos['product_id'])['archived']: raise ValueError('商品已停用，请先恢复使用。')
            if pos['amount'] < qty: raise ValueError('库存不足。当前数量：%s %s。' % (fmt_qty(pos['amount']),pos['unit']))
            if pos['warehouse']=='不合格品仓库' and reason not in ('报废','退回供应商'):
                raise ValueError('不合格品请使用报废处理、退回供应商或仓库划转。')
            if reason=='退回供应商' and not str(counterparty).strip():raise ValueError('请填写接收退货的供应商。')
            if pos['status'] != '可用' and reason in ('发货','销售发货','样品赠送','样品借出','备件领用'):
                raise ValueError('只有“合格”状态的库存才能用于此出库用途。')
            if pos['expiry'] and pos['expiry'] < dt.date.today().isoformat() and reason in ('发货','销售发货','样品赠送','样品借出','备件领用'):
                raise ValueError('该批次已超过到期日期，不能用于此出库用途。')
            movement=self._write_movement(pos_id,'出库',reason,-qty,operator,counterparty,note,operation_no=operation_no,contract_no=contract_no)
            self._changed()
            return movement

    def count(self,pos_id,amount,reason,operator,note='',expected_amount=None):
        reason=required(reason,'盘点原因'); operator=required(operator,'操作人'); actual=parse_qty(amount,allow_zero=True)
        with self.transaction():
            pos=self.position(pos_id)
            if not pos: raise ValueError('该库存记录不存在。')
            if self.product(pos['product_id'])['archived']: raise ValueError('商品已停用，请先恢复使用。')
            if expected_amount is not None and pos['amount'] != expected_amount:
                raise ValueError('库存已被其他操作修改，请关闭盘点窗口、刷新后重新核对。')
            self._write_movement(pos_id,'盘点调整',reason,actual-pos['amount'],operator,'',note)
            self._changed()

    def _write_movement(self,pos_id,kind,reason,delta,operator,counterparty,note,*,operation_no='',contract_no='',receipt_date=''):
        contract_no=str(contract_no or '').strip()
        if len(contract_no)>300:raise ValueError('合同号过长。')
        pos=self.position(pos_id)
        balance=pos['amount']+delta
        if balance < 0:
            raise ValueError('库存不足，不能保存负库存。')
        if balance > MAX_MILLI:
            raise ValueError('累计库存数量过大，请核对入库数量。')
        row=self.con.execute('''INSERT INTO movements(position_id,kind,reason,delta_milli,balance_milli,
            operator,counterparty,note,created_at,sku_snapshot,name_snapshot,model_snapshot,unit_snapshot,specification_snapshot,operation_no,brand_snapshot,supplier_snapshot,contract_no,receipt_date)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (pos_id,kind,reason,delta,balance,str(operator).strip(),str(counterparty or '').strip(),
             str(note or '').strip(),timestamp(),pos['sku'],pos['name'],pos['model'],pos['unit'],pos['specification'],operation_no,pos['brand'],pos['supplier'],contract_no,receipt_date))
        return row.lastrowid

    def _movement_filter(self, search='', kind=''):
        clauses, parameters = [], []
        if search.strip():
            # instr treats %, _ and quotes as literal search text.
            clauses.append("""instr(lower(m.sku_snapshot || ' ' || m.name_snapshot || ' ' ||
                m.model_snapshot || ' ' || s.location || ' ' || s.lot || ' ' || m.operator || ' ' ||
                m.counterparty || ' ' || m.reason || ' ' || m.note || ' ' || s.warehouse || ' ' || s.disposition || ' ' || m.operation_no || ' ' || m.contract_no || ' ' || m.brand_snapshot || ' ' || m.supplier_snapshot), lower(?)) > 0""")
            parameters.append(search.strip())
        if kind:
            clauses.append('m.kind=?')
            parameters.append(kind)
        return (' WHERE ' + ' AND '.join(clauses) if clauses else ''), parameters

    def iter_movements(self, search='', kind='', limit=None, offset=0):
        where, parameters = self._movement_filter(search, kind)
        sql = f'''SELECT m.*,{MOVEMENT_DATE_SQL} AS movement_date,m.sku_snapshot AS sku,m.name_snapshot AS name,
            m.model_snapshot AS model,m.specification_snapshot AS specification,m.brand_snapshot AS brand,m.supplier_snapshot AS supplier,m.unit_snapshot AS unit,s.warehouse,s.disposition,s.origin,s.location,s.lot,s.expiry,s.status,s.production_date,s.shelf_life_value,s.shelf_life_unit,
            i.shipment_id, (c.movement_id IS NOT NULL OR w.shipment_id IS NOT NULL) AS issue_cancelled
            FROM movements m JOIN positions s ON s.id=m.position_id
            LEFT JOIN shipment_items i ON i.movement_id=m.id
            LEFT JOIN shipment_cancellations w ON w.shipment_id=i.shipment_id
            LEFT JOIN stock_issue_cancellations c ON c.movement_id=m.id''' + where + ' ORDER BY m.created_at DESC,m.id DESC'
        if limit is not None:
            if not isinstance(limit, int) or limit < 1 or not isinstance(offset, int) or offset < 0:
                raise ValueError('分页参数无效。')
            sql += ' LIMIT ? OFFSET ?'
            parameters += [limit, offset]
        return self.con.execute(sql, parameters)

    def movements(self, search='', kind='', limit=None, offset=0):
        return self.iter_movements(search, kind, limit, offset).fetchall()

    def movement_count(self, search='', kind=''):
        where, parameters = self._movement_filter(search, kind)
        return self.con.execute('SELECT COUNT(*) FROM movements m JOIN positions s ON s.id=m.position_id' + where, parameters).fetchone()[0]

    def is_current_file(self, path):
        target=Path(path).resolve()
        if os.path.normcase(str(target)) == os.path.normcase(self.path):
            return True
        return target.exists() and Path(self.path).exists() and os.path.samefile(target,self.path)

    def save(self):
        """Confirmed operations already commit in place; flush WAL data if present."""
        if self.con is None:
            raise ValueError('数据文件尚未打开。')
        if self.con.in_transaction:
            raise ValueError('当前操作尚未提交，请先完成或取消操作后再保存。')
        if not Path(self.path).is_file():
            raise ValueError('当前数据文件已被移动或删除，请恢复原文件位置后再保存。')
        if self.con.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('数据文件检查未通过，请保留当前文件并检查备份。')
        checkpoint=self.con.execute('PRAGMA wal_checkpoint(FULL)').fetchone()
        if checkpoint[0] or checkpoint[1] != checkpoint[2]:
            raise ValueError('数据文件正被其他程序使用，保存检查尚未完成，请稍后重试。')
        return self.path

    def save_as(self, destination):
        """Create a verified, independent working copy without changing the source."""
        if self.is_current_file(destination):
            return self.save()
        target=Path(destination).resolve()
        if target.exists():
            raise ValueError('该文件已存在。另存为请选择新的文件名；保存当前文件请点击“保存”。')
        self.save()
        self.backup(target)
        return str(target)

    def backup(self, destination, *, timeout=BACKUP_TIMEOUT, cancel_event=None):
        if self.con is None:
            raise ValueError('数据文件尚未打开。')
        if self.con.in_transaction:
            raise ValueError('当前操作尚未提交，请先完成或取消操作后再备份。')
        target=Path(destination).resolve()
        if self.is_current_file(target):
            raise ValueError('备份文件不能与当前数据文件相同。')
        try:
            with open(target,'xb'):
                pass
        except FileExistsError as exc:
            raise BackupNameExists('备份文件已存在，请换一个文件名。') from exc
        deadline=time.monotonic()+timeout
        def check_cancelled():
            if cancel_event is not None and cancel_event.is_set():
                raise BackupCancelled('已取消本次自动备份。')
            if time.monotonic() >= deadline:
                raise TimeoutError('备份等待超时，文件可能正被其他程序占用，请稍后重试。')
        def progress(_status,_remaining,_total):
            check_cancelled()
        def verification_progress():
            return int(time.monotonic() >= deadline or
                       (cancel_event is not None and cancel_event.is_set()))
        busy_timeout=None
        try:
            check_cancelled()
            busy_timeout=self.con.execute('PRAGMA busy_timeout').fetchone()[0]
            self.con.execute('PRAGMA busy_timeout=0')
            out=sqlite3.connect(str(target))
            try:
                self.con.backup(out,pages=128,progress=progress,sleep=0.05)
                check_cancelled()
                out.set_progress_handler(verification_progress,1000)
                try:
                    valid=out.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
                except sqlite3.OperationalError:
                    check_cancelled()
                    raise
                if not valid:
                    raise ValueError('备份检查未通过。')
                check_cancelled()
            finally:
                out.close()
        except Exception:
            try: target.unlink()
            except OSError: pass
            raise
        finally:
            if busy_timeout is not None:
                self.con.execute('PRAGMA busy_timeout='+str(busy_timeout))
