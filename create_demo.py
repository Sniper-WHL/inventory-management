"""Create a separate, clearly fictional demo covering warnings and stock states."""
import argparse
import datetime as dt
from pathlib import Path

from inventory_db import Store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    store = Store.create(args.destination)  # Refuses to overwrite an existing file.
    today = dt.date.today()
    try:
        products = [
            ('DEMO-001', '示例过滤器', 'F-100', '产品', '件', '10', '36', '', '可用'),
            ('DEMO-002', '示例设备备件', 'P-200', '备件', '件', '8', '3', '', '可用'),
            ('DEMO-003', '示例硅胶软管', 'T-12', '产品', '米', '20', '58.5', '', '可用'),
            ('DEMO-004', '示例密封圈', 'O-25', '备件', '个', '10', '24', (today+dt.timedelta(days=18)).isoformat(), '可用'),
            ('DEMO-005', '示例一次性组件', 'S-300', '样品', '套', '5', '4', (today-dt.timedelta(days=5)).isoformat(), '可用'),
            ('DEMO-006', '示例检测接头', 'C-06', '产品', '个', '0', '12', '', '待检'),
            ('DEMO-007', '示例维修工具', 'R-01', '其他', '套', '0', '2', '', '损坏'),
            ('DEMO-008', '示例取样瓶', 'B-500', '样品', '个', '10', '60', '', '可用'),
        ]
        for index, (sku,name,model,category,unit,minimum,amount,expiry,status) in enumerate(products):
            pid = store.save_product(dict(sku=sku,name=name,model=model,brand='虚构演示品牌',
                                         category=category,unit=unit,minimum=minimum,notes='虚构示例，勿用于真实库存'), '演示人员')
            store.receipt(pid, f'示例仓 {chr(65+index//3)}-{index+1:02}', f'DEMO-LOT-{index+1:03}',
                          expiry, status, amount, '期初盘点', '演示人员', note='虚构示例')
        position = store.positions()[0]
        store.issue(position['id'], '3', '销售发货', '演示人员', '虚构客户甲', '演示出库')
        store.count(position['id'], '32', '演示盘点', '演示人员', '虚构差异')
    finally:
        store.close()


if __name__ == '__main__':
    main()
