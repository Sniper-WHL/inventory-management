"""Readable operation summaries, captured inside the successful business transaction."""
import uuid

from inventory_db import MOVEMENT_DATE_SQL,fmt_qty,status_label,effective_status


def product_text(row):
    return str(row['name'])


def movement_detail(store,action):
    row=store.con.execute(f'''SELECT m.sku_snapshot AS sku,m.name_snapshot AS name,m.unit_snapshot AS unit,
        m.delta_milli,m.balance_milli,m.reason,s.warehouse,s.lot,{MOVEMENT_DATE_SQL} AS movement_date
        FROM movements m JOIN positions s ON s.id=m.position_id ORDER BY m.id DESC LIMIT 1''').fetchone()
    if row is None:return '操作已完成'
    if action=='盘点调整':
        quantity=f"数量 {fmt_qty(row['balance_milli']-row['delta_milli'])} → {fmt_qty(row['balance_milli'])} {row['unit']}"
    else:quantity=f"{action} {fmt_qty(abs(row['delta_milli']))} {row['unit']}"
    parts=[product_text(row),row['warehouse'],quantity]
    if action=='入库':parts.append('入库日期 '+row['movement_date'])
    if row['lot']:parts.append('批号 '+row['lot'])
    if row['reason']:parts.append(row['reason'])
    return '；'.join(parts)


def describe_success(store,action,body,result):
    """Use committed values and snapshots, never passwords or complete request bodies."""
    if action in ('上传签收单','删除签收单','恢复签收单','永久删除签收单'):return action,'送货单 '+result['number']+'；文件：'+result['filename']
    if action in ('入库','出库','盘点调整'):return action,movement_detail(store,action)
    if action=='保存商品':
        row=store.product(result['id'])
        verb='修改商品' if body.get('id') else '新增商品'
        return verb,product_text(row)
    if action=='保存客户':
        row=store.con.execute('SELECT code,name,active FROM customers WHERE id=?',(result['id'],)).fetchone()
        verb='修改客户' if body.get('id') else '新增客户'
        return verb,f"{row['code']} · {row['name']}"+('；已停用' if not row['active'] else '')
    if action=='仓库划转':
        source=store.position(body['position_id']);target=store.position(result['target_id'])
        movement=store.con.execute("SELECT delta_milli FROM movements WHERE operation_no=? AND kind='划入'",(result['number'],)).fetchone()
        parts=[product_text(source),source['warehouse']+' → '+target['warehouse'],f"划转 {fmt_qty(movement['delta_milli'])} {source['unit']}"]
        if source['location']!=target['location']:parts.append('库位 '+source['location']+' → '+target['location'])
        before=status_label(effective_status(source['status'],source['expiry']))
        after=status_label(effective_status(target['status'],target['expiry']))
        if before!=after:parts.append('状态 '+before+' → '+after)
        if source['lot']:parts.append('批号 '+source['lot'])
        return action,'；'.join(parts)
    if action=='撤回出库':
        row=store.con.execute('SELECT h.number,c.reason FROM shipments h JOIN shipment_cancellations c ON c.shipment_id=h.id WHERE h.id=?',(result['id'],)).fetchone()
        return action,f"送货单 {row['number']}；整单数量已回补原批次；原因：{row['reason']}"
    if action=='撤销出库':
        row=store.con.execute('''SELECT m.name_snapshot,m.unit_snapshot,m.delta_milli,m.note,s.warehouse,s.location,s.lot
            FROM movements m JOIN positions s ON s.id=m.position_id WHERE m.id=?''',(result['reversal_id'],)).fetchone()
        amount=f"{fmt_qty(row['delta_milli'])} {row['unit_snapshot']}"
        batch=' / '.join(part for part in (row['warehouse'],row['location'],row['lot']) if part)
        return action,f"{row['name_snapshot']}；{batch}；回补 {amount}；{row['note']}"
    if action=='发货开单':
        shipment=store.con.execute('SELECT number,customer_name FROM shipments WHERE id=?',(result['id'],)).fetchone()
        items=store.con.execute('''SELECT m.name_snapshot AS name,m.unit_snapshot AS unit,i.amount_milli
            FROM shipment_items i JOIN movements m ON m.id=i.movement_id WHERE i.shipment_id=? ORDER BY i.id''',(result['id'],)).fetchall()
        detail='、'.join(f"{item['name']} {fmt_qty(item['amount_milli'])} {item['unit']}" for item in items[:3])
        if len(items)>3:detail+=f"等 {len(items)} 行商品"
        return action,f"送货单 {shipment['number']}；客户：{shipment['customer_name']}；{detail}"
    if action in ('product/remove','product/restore'):
        label='恢复商品' if action.endswith('/restore') else '停用商品' if result.get('action')=='archive' else '删除商品'
        return label,result['message']
    if action=='批量导入':
        detail=f"成功导入 {result['imported']} 行"
        if result['skipped']:detail+=f"；跳过 {result['skipped']} 行"
        return action,detail
    return action,'操作已完成'


def readable_audit(row):
    """Display legacy receipts readably while leaving the original audit record intact."""
    row=dict(row);action=row['action'];detail=row['detail']
    row['action']={'product/remove':'删除或停用商品','product/restore':'恢复商品'}.get(action,action)
    if detail.startswith('请求 '):
        try:uuid.UUID(detail[3:].strip())
        except (ValueError,AttributeError):return row
        row['detail']={
            '保存商品':'已保存商品信息','保存客户':'已保存客户信息',
            '入库':'已登记入库','出库':'已登记出库','盘点调整':'已完成库存盘点调整',
            '仓库划转':'已完成仓库划转','发货开单':'已生成送货单',
            '批量导入':'已完成批量导入','product/remove':'已完成商品删除或停用',
            'product/restore':'已恢复商品使用',
        }.get(action,'操作已完成')
    return row
