"""Pump real Tk callbacks while asynchronous backup/close completes in tests."""
import time


def pump_until(app,condition,timeout=10):
    deadline=time.monotonic()+timeout
    while not condition():
        if time.monotonic()>=deadline:
            raise AssertionError('Tk operation did not complete before the test deadline')
        app.update()
        time.sleep(0.005)


def wait_for_backups(app,timeout=10):
    pump_until(app,lambda:app._backup_task is None and not app._backup_queue,timeout)


def close_app(app):
    if not app._closed:
        app.on_close()
        pump_until(app,lambda:app._closed)


def remove_receipt_and_address_fields(connection):
    for table,column in (('movements','receipt_date'),('customers','addresses_json')):
        if column in {row[1] for row in connection.execute('PRAGMA table_info('+table+')')}:
            connection.execute('ALTER TABLE '+table+' DROP COLUMN '+column)


def remove_shipment_corrections(connection):
    """Remove the cancellation schema when constructing a pre-v11 fixture."""
    remove_receipt_and_address_fields(connection)
    connection.execute('DROP TABLE IF EXISTS stock_issue_cancellations')
    connection.execute('DROP TABLE IF EXISTS shipment_cancellations')
    connection.execute('DROP INDEX IF EXISTS idx_shipment_replaces')
    if 'replaces_id' in {r[1] for r in connection.execute('PRAGMA table_info(shipments)')}:
        connection.execute('ALTER TABLE shipments DROP COLUMN replaces_id')


def legacy_fixture_schema(connection,version=4):
    """Rebuild a fictional fixture with the actual historical schema, not just its version flag."""
    if version not in (2,4):raise ValueError('fixture version')
    if connection.execute('SELECT count(*) FROM shipments').fetchone()[0]:
        raise ValueError('Cannot downgrade a fixture containing deliveries')
    connection.execute('PRAGMA foreign_keys=OFF')
    remove_shipment_corrections(connection)
    connection.execute('DROP TABLE IF EXISTS shipment_attachments')
    if 'supplier' in {row[1] for row in connection.execute('PRAGMA table_info(products)')}:
        connection.execute('ALTER TABLE products DROP COLUMN supplier')
        for column in ('brand_snapshot','supplier_snapshot','contract_no'):
            connection.execute('ALTER TABLE movements DROP COLUMN '+column)
    for table in ('shipment_items','shipments','customers'):connection.execute('DROP TABLE '+table)
    connection.execute('ALTER TABLE products DROP COLUMN specification')
    for column in ('specification_snapshot','operation_no'):
        connection.execute('ALTER TABLE movements DROP COLUMN '+column)
    dated=version==4
    columns='id,product_id,location,lot,expiry,status'+(',production_date,shelf_life_value,shelf_life_unit' if dated else '')
    date_sql=",production_date TEXT NOT NULL DEFAULT '',shelf_life_value INTEGER NOT NULL DEFAULT 0,shelf_life_unit TEXT NOT NULL DEFAULT ''" if dated else ''
    unique='product_id,location,lot,expiry,status'+(',production_date,shelf_life_value,shelf_life_unit' if dated else '')
    connection.execute('''CREATE TABLE old_positions (
        id INTEGER PRIMARY KEY,product_id INTEGER NOT NULL REFERENCES products(id),location TEXT NOT NULL,
        lot TEXT NOT NULL DEFAULT '',expiry TEXT NOT NULL DEFAULT '',status TEXT NOT NULL'''+date_sql+',UNIQUE('+unique+'))')
    connection.execute('INSERT INTO old_positions('+columns+') SELECT '+columns+' FROM positions')
    connection.execute('DROP TABLE positions')
    connection.execute('ALTER TABLE old_positions RENAME TO positions')
    connection.execute('CREATE INDEX idx_positions_product ON positions(product_id)')
    if version==2:
        connection.execute('ALTER TABLE products DROP COLUMN archived')
        connection.execute('ALTER TABLE products DROP COLUMN expiry_warning_days')
    connection.execute('PRAGMA user_version='+str(version));connection.commit()
    connection.execute('PRAGMA foreign_keys=ON')
