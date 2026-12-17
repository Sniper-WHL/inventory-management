"""Read-only inventory reports. Keep quantities scoped to a single product."""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

from inventory_db import MOVEMENT_DATE_SQL,fmt_qty,status_label,effective_status
from inventory_dates import expiry_state

EXPIRY_LABELS = ('已过期', '30天内到期', '31～60天', '61～90天', '90天以上', '未填有效期')


def stock_summary(products, positions, product_id=None, location='', today=None):
    """Current stock and actionable shortages; count stock records, not unique lots."""
    today = today or dt.date.today()
    today_text = today.isoformat()
    products = [dict(row) for row in products if product_id is None or row['id'] == product_id]
    positions = [dict(row) for row in positions
                 if (product_id is None or row['product_id'] == product_id)
                 and (not location or row['location'] == location)]
    available, total = defaultdict(int), defaultdict(int)
    expiry = dict.fromkeys(EXPIRY_LABELS, 0)
    expiry_status=dict.fromkeys(('已过期','临期','未临期','未填到期日期'),0)
    warning_days={p['id']:p.get('expiry_warning_days',30) for p in products}
    attention = []
    for row in positions:
        row['status']=effective_status(row['status'],row['expiry'],today)
        pid = row['product_id']
        total[pid] += row['amount']
        expired = bool(row['expiry'] and row['expiry'] < today_text)
        if row['status'] == '可用' and not expired and row.get('warehouse')!='不合格品仓库':
            available[pid] += row['amount']
        if row['amount'] <= 0:
            continue
        if not row['expiry']:
            bucket = '未填有效期'
        else:
            days = (dt.date.fromisoformat(row['expiry'])-today).days
            bucket = ('已过期' if days < 0 else '30天内到期' if days <= 30
                      else '31～60天' if days <= 60 else '61～90天' if days <= 90 else '90天以上')
        expiry[bucket] += 1
        status=expiry_state(row['expiry'],warning_days.get(pid,row.get('expiry_warning_days',30)),row['amount'],today)
        label='已过期' if status['is_expired'] else '临期' if status['is_near'] else '未临期' if row['expiry'] else '未填到期日期'
        expiry_status[label]+=1
        reasons=[label] if status['is_expired'] or status['is_near'] else []
        warehouse=row.get('warehouse','合格品仓库')
        if warehouse=='不合格品仓库':
            reasons.append(row.get('disposition') or '待处理')
        if reasons:
            # One outstanding stock record can have both an expiry and a disposal reminder.
            detail=[part for part in (row.get('origin'),row['expiry'],f"{fmt_qty(row['amount'])} {row['unit']}",status_label(row['status'])) if part]
            attention.append(dict(type=reasons[0], reasons=reasons,product_id=pid,position_id=row['id'],sku=row['sku'],
                                  name=row['name'],brand=row.get('brand',''),supplier=row.get('supplier',''),warehouse=warehouse,location=row['location'],lot=row['lot'],
                                  disposition=row.get('disposition',''),origin=row.get('origin',''),
                                  detail=' · '.join(detail)))
    shortages = []
    for row in products:
        pid = row['id']
        if row['min_milli'] > 0 and available[pid] < row['min_milli']:
            shortages.append(dict(type='库存不足',reasons=['库存不足'],warehouse='',product_id=pid, position_id=None, sku=row['sku'],
                                  name=row['name'],brand=row.get('brand',''),supplier=row.get('supplier',''), location=location, lot='', available=available[pid],
                                  unit=row['unit'],
                                  detail=f"可用 {fmt_qty(available[pid])} {row['unit']}"))
    # Minimum thresholds belong to products, not individual warehouse locations.
    if location:
        shortages = []
    rank = {'已过期':0,'待报废':1,'待退供应商':2,'待处理':3,'临期':4,'库存不足':5}
    attention += shortages
    attention.sort(key=lambda row: (rank.get(row['type'],6),row['sku'].casefold(),row['warehouse'],row['location'],row['lot']))
    return dict(positions=positions, available=dict(available), total=dict(total), expiry=expiry,
                shortages=shortages, attention=attention,expiry_status=expiry_status)


def activity_report(store, days=30, product_id=None, location='', today=None,warehouse=''):
    """Aggregate movements without loading the whole ledger into Python.

    All products: movement counts, because quantities have different units.
    One product: quantity by kind, plus physical day-end stock including adjustments.
    A single read transaction makes opening balance and period totals consistent.
    """
    if days not in (7, 30, 90):
        raise ValueError('统计期间只支持 7、30 或 90 天。')
    if warehouse not in ('','合格品仓库','样品仓库','不合格品仓库'):
        raise ValueError('请选择有效的仓库。')
    today = today or dt.date.today()
    start = today-dt.timedelta(days=days-1)
    end = today+dt.timedelta(days=1)
    clauses, args = [], []
    if product_id is not None:
        clauses.append('s.product_id=?')
        args.append(product_id)
    if location:
        clauses.append('s.location=?')
        args.append(location)
    if warehouse:
        clauses.append('s.warehouse=?')
        args.append(warehouse)
    scope = ' AND '.join(clauses) or '1=1'
    period = f'{scope} AND {MOVEMENT_DATE_SQL}>=? AND {MOVEMENT_DATE_SQL}<?'
    period_args = args+[start.isoformat(), end.isoformat()]
    own_transaction = not store.con.in_transaction
    if own_transaction:
        store.con.execute('BEGIN')
    try:
        product = store.product(product_id) if product_id is not None else None
        if product_id is not None and product is None:
            raise ValueError('所选商品不存在。')
        daily = defaultdict(lambda: dict(records=0,amount=0))
        reasons = defaultdict(lambda: dict(records=0,amount=0))
        records = store.con.execute(f'''SELECT {MOVEMENT_DATE_SQL} AS day, m.kind,
            m.reason,m.delta_milli
            FROM movements m JOIN positions s ON s.id=m.position_id
            WHERE {period}''', period_args)
        try:
            # Stream exact integers. SQL SUM of large totals can overflow even
            # when every individual stock position is within its valid limit.
            for row in records:
                group=daily[(row['day'],row['kind'])]
                group['records']+=1
                if product_id is not None:
                    group['amount']+=row['delta_milli']
                if row['kind']=='出库':
                    reasons[row['reason']]['records']+=1
                    if product_id is not None:
                        reasons[row['reason']]['amount']-=row['delta_milli']
        finally:
            records.close()
        opening = 0
        if product_id is not None:
            # Include every earlier movement, not just stock arriving inside the window.
            # Sum Python integers to avoid cross-position SQLite integer SUM overflow.
            opening = sum(row[0] for row in store.con.execute(f'''SELECT SUM(m.delta_milli)
                FROM movements m JOIN positions s ON s.id=m.position_id
                WHERE {scope} AND {MOVEMENT_DATE_SQL}<? GROUP BY s.id''', args+[start.isoformat()]))
        if own_transaction:
            store.con.execute('COMMIT')
    except Exception:
        if own_transaction:
            store.con.execute('ROLLBACK')
        raise
    balance, series = opening, []
    for offset in range(days):
        day = (start+dt.timedelta(days=offset)).isoformat()
        entry = dict(day=day, inbound=0, outbound=0, adjustment=0, balance=None)
        for kind, key in [('入库','inbound'),('出库','outbound'),('盘点调整','adjustment')]:
            row = daily.get((day,kind))
            if row:
                if product_id is None:
                    entry[key] = row['records']
                else:
                    delta = row['amount']
                    entry[key] = -delta if kind=='出库' else delta
                    balance += delta
        if product_id is not None:
            balance+=sum(daily.get((day,kind),{}).get('amount',0) for kind in ('划出','划入','出库撤回'))
            entry['balance'] = balance
        series.append(entry)
    record_totals={key:sum(values['records'] for (day,kind),values in daily.items() if kind==label)
                   for label,key in [('入库','inbound'),('出库','outbound'),('盘点调整','adjustment')]}
    return dict(days=days,start=start.isoformat(),end=today.isoformat(),series=series,record_totals=record_totals,warehouse=warehouse,
                product_id=product_id, location=location, opening=opening,
                quantity_mode=product_id is not None, unit=product['unit'] if product else '条',
                purposes=[dict(reason=reason, value=values['amount'] if product else values['records'])
                          for reason,values in sorted(reasons.items())])


def report_csv_rows(report):
    quantity = report['quantity_mode']
    unit = report['unit']
    for row in report['series']:
        def display(value):
            return fmt_qty(value) if quantity else str(value)
        yield [row['day'], display(row['inbound']), display(row['outbound']),
               display(row['adjustment']), display(row['balance']) if quantity else '', unit]
