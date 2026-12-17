"""Preview and atomically import local XLSX/CSV files using existing stock rules."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import re
import string
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from inventory_db import STATUSES, fmt_qty, parse_qty, required, validate_expiry, normalize_status, effective_status, supplier_brand_text
from inventory_dates import resolve_batch_dates,parse_warning_days,validate_date
from inventory_backup_names import timestamped_backup

PRODUCTS = '商品资料'
OPENING = '期初库存'
MODES = (PRODUCTS, OPENING)
MAX_ROWS = 10000
MAX_BYTES = 20 * 1024 * 1024
ALIASES = {
    'sku': ('商品编码','编码','货号','sku','SKU'),
    'name': ('商品名称','名称'),
    'model': ('规格型号','规格 / 型号','规格/型号','型号'),
    'specification': ('规格','产品规格'),
    'warehouse': ('所属仓库','仓库类型'),
    'disposition': ('处理属性','不合格品属性'),
    'brand': ('品牌','品牌 / 厂家','品牌/厂家','厂家'),
    'supplier': ('供应商','供应商名称'),
    'supplier_brand': ('供应商/品牌','供应商 / 品牌'),
    'category': ('类别','商品类别','分类'),
    'unit': ('单位','基础单位'),
    'minimum': ('低库存提醒数量','预警数量','最低库存','安全库存'),
    'expiry_warning_days': ('到期提醒天数','提前提醒天数'),
    'notes': ('备注','说明'),
    'location': ('仓库位置','仓库 / 位置','仓库/位置','仓库','位置','库位'),
    'lot': ('批号','批次','批次号'),
    'expiry': ('到期日期','到期日','EXPIRE DATE','expiry','有效期','有效期 YYYY-MM-DD'),
    'production_date': ('生产日期','production_date','manufacture date'),
    'shelf_life_value': ('有效期时长','保质期时长'),
    'shelf_life_unit': ('有效期单位','保质期单位'),
    'status': ('状态','库存状态'),
    'qty': ('数量','期初数量','库存数量','入库数量'),
}
HEADER_KEYS = {name.casefold(): key for key,names in ALIASES.items() for name in names}
TEMPLATES = {
    PRODUCTS: ['商品名称','型号','规格','供应商','品牌','类别','基础单位','低库存提醒数量','备注','到期提醒天数'],
    OPENING: ['商品名称','型号','规格','供应商','品牌','库位','批号','到期日期','状态','数量','单位','备注','生产日期','有效期时长','有效期单位','所属仓库','处理属性'],
}
ASCII_LOWER = str.maketrans(string.ascii_uppercase,string.ascii_lowercase)


@dataclass(frozen=True)
class SourceRow:
    number: int
    values: dict
    errors: tuple = ()


@dataclass(frozen=True)
class ImportSource:
    path: str
    digest: str
    sheet: str
    sheets: tuple
    headers: tuple
    rows: tuple


@dataclass
class PreviewRow:
    number: int
    values: dict
    action: str = ''
    errors: list = field(default_factory=list)
    product_id: int | None = None


@dataclass
class ImportPlan:
    source: ImportSource
    mode: str
    update_existing: bool
    file_id: str
    revision: tuple
    rows: list
    problems: list = field(default_factory=list)

    @property
    def error_count(self):
        return sum(bool(row.errors) for row in self.rows)

    @property
    def write_count(self):
        return sum(not row.errors and row.action in ('新增商品','更新商品','新增期初') for row in self.rows)

    @property
    def skip_count(self):
        return sum(not row.errors and row.action.startswith('跳过') for row in self.rows)

    @property
    def can_import(self):
        return not self.problems and not self.error_count and self.write_count > 0

    @property
    def receipt_key(self):
        identity=f'{self.mode}\0{self.source.sheet}\0{self.source.digest}'
        return 'import_batch_' + hashlib.sha256(identity.encode('utf-8')).hexdigest()


def _headers(values):
    result=[]
    for value in values:
        text=str(value or '').lstrip('\ufeff').strip()
        key=HEADER_KEYS.get(text.casefold())
        if key and key in result:
            raise ValueError(f'表头“{text}”重复或与其他列含义重复，请只保留一列。')
        result.append(key)
    if not any(result):
        raise ValueError('第一行未找到支持的表头，请使用导入模板，第一行填写列名。')
    return result


def _cell_value(cell,key):
    value=cell.value
    if value is None: return ''
    if cell.data_type=='f': raise ValueError('含公式，请复制后粘贴为值再导入')
    if cell.data_type=='e': raise ValueError('含 Excel 错误值')
    if isinstance(value,bool): raise ValueError('不能填写布尔值')
    if isinstance(value,(dt.datetime,dt.date)):
        if key not in ('expiry','production_date'): raise ValueError('日期值位于非日期列，请核对单元格格式')
        return value.strftime('%Y-%m-%d')
    if key in ('sku','lot') and isinstance(value,(int,float)):
        if not float(value).is_integer(): raise ValueError('编码或批号请使用文本格式')
        text=str(int(value))
        if len(text.lstrip('-'))>15: raise ValueError('长编码或批号请使用文本，避免 Excel 丢失精度')
        if re.fullmatch(r'0{2,30}',cell.number_format or ''):
            text=text.zfill(len(cell.number_format))
        return text
    return str(value).strip()


def import_file_sheets(path):
    path=Path(path)
    if path.suffix.lower()=='.csv': return ('CSV',)
    if path.suffix.lower()!='.xlsx':
        raise ValueError('支持 .xlsx 和 .csv；旧版 .xls 请先另存为 .xlsx。')
    if path.stat().st_size>MAX_BYTES: raise ValueError('文件超过 20 MB，请拆分后导入。')
    try:
        from openpyxl import load_workbook
        with zipfile.ZipFile(path) as archive:
            if sum(item.file_size for item in archive.infolist())>100*1024*1024:
                raise ValueError('Excel 解压后过大，请拆分文件。')
        workbook=load_workbook(path,read_only=True,data_only=False,keep_links=False)
        try: return tuple(workbook.sheetnames)
        finally: workbook.close()
    except ValueError: raise
    except Exception as exc: raise ValueError('无法读取 Excel 工作表，请确认文件格式正确且未加密。') from exc


def read_import_file(path,sheet=None):
    path=Path(path).resolve()
    if not path.is_file(): raise ValueError('找不到导入文件。')
    if path.stat().st_size>MAX_BYTES: raise ValueError('文件超过 20 MB，请拆分后导入。')
    data=path.read_bytes()
    digest=hashlib.sha256(data).hexdigest()
    records=[]
    if path.suffix.lower()=='.csv':
        text=None
        encodings=('utf-16',) if data.startswith((b'\xff\xfe',b'\xfe\xff')) else ('utf-8-sig','gb18030')
        for encoding in encodings:
            try: text=data.decode(encoding); break
            except UnicodeError: continue
        if text is None: raise ValueError('CSV 编码无法识别，请另存为 UTF-8 CSV。')
        try:
            dialect=csv.Sniffer().sniff(text[:8192],delimiters=',;\t')
        except csv.Error:
            # Optional trailing columns may be absent from older CSV rows.
            try:dialect=csv.Sniffer().sniff(text.splitlines()[0],delimiters=',;\t')
            except (csv.Error,IndexError):dialect=csv.excel
        try:
            reader=csv.reader(io.StringIO(text,newline=''),dialect,strict=True,doublequote=True)
            raw_header=next(reader,None)
            if raw_header is None: raise ValueError('文件为空。')
            keys=_headers(raw_header)
            for index,values in enumerate(reader,start=2):
                if index>MAX_ROWS+1: raise ValueError('每批最多 10,000 行，请拆分文件。')
                if not any(str(value).strip() for value in values): continue
                errors=[]
                if len(values)>len(keys) and any(value.strip() for value in values[len(keys):]):
                    errors.append('数据列多于表头，请检查 CSV 分隔符或带逗号的文本')
                record={key:str(values[column]).strip() if column<len(values) else ''
                        for column,key in enumerate(keys) if key}
                records.append(SourceRow(index,record,tuple(errors)))
        except csv.Error as exc:
            raise ValueError('CSV 结构无法读取，请检查引号和分隔符。') from exc
        sheets=('CSV',); selected='CSV'
    elif path.suffix.lower()=='.xlsx':
        try:
            import defusedxml.ElementTree  # Ensure the hardened parser is bundled.
            from openpyxl import load_workbook
        except ImportError as exc:
            raise ValueError('缺少 Excel 读取组件，请安装 requirements-runtime.txt，或使用 CSV。') from exc
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if sum(item.file_size for item in archive.infolist())>100*1024*1024:
                    raise ValueError('Excel 解压后过大，请保留需要导入的工作表并拆分文件。')
            workbook=load_workbook(io.BytesIO(data),read_only=True,data_only=False,keep_links=False)
            try:
                sheets=tuple(workbook.sheetnames)
                if not sheets: raise ValueError('Excel 中没有工作表。')
                selected=sheet or sheets[0]
                if selected not in sheets: raise ValueError('所选工作表不存在。')
                worksheet=workbook[selected]
                if (worksheet.max_row or 0)>MAX_ROWS+1 or (worksheet.max_column or 0)>64:
                    raise ValueError('工作表最多支持 10,000 行数据、64 列，请删除多余区域或拆分文件。')
                iterator=worksheet.iter_rows()
                header=next(iterator,None)
                if header is None: raise ValueError('工作表为空。')
                keys=_headers([cell.value for cell in header])
                for index,cells in enumerate(iterator,start=2):
                    if index>MAX_ROWS+1: raise ValueError('每批最多 10,000 行，请拆分文件。')
                    if not any(cell.value is not None and str(cell.value).strip() for cell in cells): continue
                    values={}; errors=[]
                    for column,key in enumerate(keys):
                        if key:
                            try: values[key]=_cell_value(cells[column],key)
                            except ValueError as exc:
                                errors.append(f'{header[column].value}：{exc}')
                                values[key]=''
                    records.append(SourceRow(index,values,tuple(errors)))
            finally:
                workbook.close()
        except ValueError: raise
        except Exception as exc:
            raise ValueError('Excel 文件无法读取，请确认是有效的 .xlsx 文件且未加密。') from exc
    else:
        raise ValueError('支持 .xlsx 和 .csv；旧版 .xls 请先另存为 .xlsx。')
    if not records: raise ValueError('文件只有表头或没有可导入的数据行。')
    return ImportSource(str(path),digest,selected,sheets,tuple(key for key in keys if key),tuple(records))


def _revision(info):
    return info.get('change_count','0'),info.get('change_token','')


def _date_text(value,label='到期日期'):
    value=str(value or '').strip()
    for pattern in ('%Y-%m-%d','%Y/%m/%d','%Y.%m.%d'):
        try: return dt.datetime.strptime(value,pattern).date().isoformat()
        except ValueError: pass
    return validate_date(value,label)


def preview_import(store,source,mode=PRODUCTS,update_existing=False):
    if mode not in MODES: raise ValueError('导入类型无效。')
    info=store.info()
    plan=ImportPlan(source,mode,update_existing,info['file_id'],_revision(info),[])
    needed={'name','unit'} if mode==PRODUCTS else {'location','qty'}
    if mode==OPENING and 'sku' not in source.headers:needed.add('name')
    missing=needed-set(source.headers)
    if missing:
        plan.problems.append('缺少列：'+'、'.join(ALIASES[key][0] for key in sorted(missing)))
    if plan.receipt_key in info:
        plan.problems.append('这个文件的此工作表已经导入过，请勿重复导入。')
    products={row['sku'].translate(ASCII_LOWER):dict(row) for row in store.products()}
    recorded={row[0] for row in store.con.execute('SELECT DISTINCT s.product_id FROM positions s JOIN movements m ON m.position_id=s.id')}
    today=dt.date.today()
    def position_identity(values):
        values=tuple(values)
        # A current export can show expired qualified stock as unqualified.
        # Treat that as the existing batch when checking opening-stock duplicates.
        return values[:4]+(effective_status(values[4],values[3],today),)+values[5:]
    used_positions={position_identity(row) for row in store.con.execute('''SELECT s.product_id,s.location,s.lot,s.expiry,s.status,s.production_date,s.shelf_life_value,s.shelf_life_unit,s.warehouse,s.disposition,s.origin
        FROM positions s WHERE EXISTS(SELECT 1 FROM movements m WHERE m.position_id=s.id)''')}
    seen={}
    def combined_identity(value):
        return '/'.join(part.strip() for part in str(value or '').split('/')).casefold()
    for raw in source.rows:
        row=PreviewRow(raw.number,dict(raw.values),errors=list(raw.errors))
        plan.rows.append(row)
        try:
            values=row.values
            combined=combined_identity(values.get('supplier_brand'))
            sku=str(values.get('sku') or '').strip()
            if sku:
                sku=required(sku,'商品编码');key=sku.translate(ASCII_LOWER);old=products.get(key)
                if old and combined and combined!=combined_identity(supplier_brand_text(old['supplier'],old['brand'])):
                    raise ValueError('供应商/品牌与匹配到的商品不一致，请核对。')
            else:
                name=required(values.get('name'),'商品名称')
                identity_fields=('name','model','specification','supplier','brand','unit')
                supplied={field:str(values.get(field) or '').strip() for field in identity_fields}
                candidates=[p for p in products.values() if all(not value or str(p[field]).casefold()==value.casefold() for field,value in supplied.items())]
                if combined:
                    candidates=[p for p in candidates if combined_identity(supplier_brand_text(p['supplier'],p['brand']))==combined]
                if len(candidates)>1:
                    raise ValueError('匹配到多个同名商品，请补齐型号、规格、供应商、品牌和单位，确保唯一匹配。')
                old=candidates[0] if candidates else None
                key=('id',old['id']) if old else tuple(supplied[field].casefold() for field in identity_fields)
            if old:key=('id',old['id'])
            row.product_id=old['id'] if old else None
            archived=bool(old and old['archived'])
            if mode==PRODUCTS:
                if combined and not old and not (values.get('supplier') or values.get('brand')):
                    raise ValueError('新增商品请在导入模板中分别填写供应商和品牌。')
                if combined and (values.get('supplier') or values.get('brand')):
                    if combined_identity(supplier_brand_text(values.get('supplier'),values.get('brand')))!=combined:
                        raise ValueError('供应商/品牌与分别填写的内容不一致，请核对。')
                if archived and update_existing:
                    raise ValueError('商品已停用，请先恢复使用后再更新资料。')
                if sku or old:values['sku']=old['sku'] if old else sku
                values['name']=required(values.get('name'),'商品名称')
                values['unit']=required(values.get('unit'),'基础单位')
                for field in ('model','specification','brand','supplier','category','notes'):
                    text=str(values.get(field) or '').strip()
                    if old and not text: text=old[field]
                    if field=='category' and not text: text='产品'
                    if len(text)>(2000 if field=='notes' else 300): raise ValueError(ALIASES[field][0]+'过长。')
                    values[field]=text
                minimum=values.get('minimum') or (fmt_qty(old['min_milli']) if old else '0')
                values['minimum']=fmt_qty(parse_qty(minimum,allow_zero=True))
                values['expiry_warning_days']=parse_warning_days(values.get('expiry_warning_days'),old['expiry_warning_days'] if old else 30)
                if old and update_existing and old['unit']!=values['unit'] and old['id'] in recorded:
                    raise ValueError('已有库存记录的商品不能更改基础单位。')
                row.action='跳过已停用商品' if archived else '更新商品' if old and update_existing else '跳过已存在商品' if old else '新增商品'
                identity=key
            else:
                if old is None: raise ValueError('未找到对应商品，请先导入商品信息并核对名称、型号、规格、供应商和品牌。')
                if archived:raise ValueError('商品已停用，请先恢复使用后再导入库存。')
                values['sku']=old['sku']; values['name']=old['name']
                values['location']=required(values.get('location'),'仓库 / 位置')
                values['lot']=str(values.get('lot') or '').strip()
                if len(values['lot'])>300: raise ValueError('批号过长。')
                production,life,unit,expiry=resolve_batch_dates(_date_text(values.get('production_date'),'生产日期'),values.get('shelf_life_value',''),values.get('shelf_life_unit',''),_date_text(values.get('expiry')))
                values.update(production_date=production,shelf_life_value=life,shelf_life_unit=unit,expiry=expiry)
                values['status']=normalize_status(values.get('status') or '合格')
                if values['status'] not in STATUSES: raise ValueError('状态必须为合格、待检或不合格。')
                if values.get('unit') and values['unit']!=old['unit']: raise ValueError('单位与商品档案不一致。')
                values['unit']=old['unit']
                amount=parse_qty(values.get('qty',''),allow_zero=True)
                values['qty']=fmt_qty(amount)
                if len(values.get('notes',''))>2000: raise ValueError('备注过长。')
                from inventory_business import warehouse_fields
                warehouse,disposition,_=warehouse_fields(values.get('warehouse') or '合格品仓库',values.get('disposition') or '')
                values.update(warehouse=warehouse,disposition=disposition)
                identity=position_identity((old['id'],values['location'],values['lot'],values['expiry'],values['status'],production,life,unit,warehouse,disposition,''))
                if amount and identity in used_positions:
                    raise ValueError('此库存明细已有操作记录，不能重复录期初；日常增加数量请使用入库。')
                row.action='新增期初' if amount else '跳过零数量'
            if identity in seen:
                previous=seen[identity]
                message=f'与第 {previous.number} 行重复，请合并或删除重复行。'
                row.errors.append(message)
                previous.errors.append(f'与第 {row.number} 行重复。')
                previous.action='错误'
            else:
                seen[identity]=row
        except (ValueError,TypeError) as exc:
            row.errors.append(str(exc))
        if row.errors: row.action='错误'
    return plan


def apply_import(store,plan,operator):
    operator=required(operator,'操作人')
    if not plan.can_import: raise ValueError('请先修正全部错误，并确认至少有一行需要导入。')
    if hashlib.sha256(Path(plan.source.path).read_bytes()).hexdigest()!=plan.source.digest:
        raise ValueError('源文件已改变，请重新读取并预览。')
    info=store.info()
    if info['file_id']!=plan.file_id or _revision(info)!=plan.revision:
        raise ValueError('当前数据已变化，请重新预览后导入。')
    folder=Path(store.path).parent/'导入前备份'
    backup=timestamped_backup(store.backup,folder,Path(store.path).stem)
    with store.transaction():
        info=store.info()
        if info['file_id']!=plan.file_id or _revision(info)!=plan.revision:
            raise ValueError('当前数据已变化，请重新预览后导入。')
        fresh=preview_import(store,plan.source,plan.mode,plan.update_existing)
        if not fresh.can_import: raise ValueError('导入条件已改变，请重新预览并核对。')
        for row in fresh.rows:
            if row.action.startswith('跳过'): continue
            values=row.values
            origin=f"[导入 {Path(plan.source.path).name} · {plan.source.sheet} · 第 {row.number} 行]"
            if plan.mode==PRODUCTS:
                pid=store.save_product(values,operator,row.product_id if row.action=='更新商品' else None)
                store.con.execute('''UPDATE master_history SET details=details || ? WHERE id=(
                    SELECT MAX(id) FROM master_history WHERE product_id=?)''',('；'+origin,pid))
            else:
                note=(values.get('notes','')+' '+origin).strip()
                store.receipt(row.product_id,values['location'],values['lot'],values['expiry'],values['status'],
                              values['qty'],'期初盘点',operator,note=note,production_date=values['production_date'],shelf_life_value=values['shelf_life_value'] or '',shelf_life_unit=values['shelf_life_unit'],warehouse=values['warehouse'],disposition=values['disposition'])
        receipt=dict(source=Path(plan.source.path).name,sheet=plan.source.sheet,mode=plan.mode,
                     rows=fresh.write_count,operator=operator,time=dt.datetime.now().isoformat(timespec='seconds'))
        store.con.execute('INSERT INTO meta(key,value) VALUES(?,?)',(plan.receipt_key,json.dumps(receipt,ensure_ascii=False)))
    return dict(imported=fresh.write_count,skipped=fresh.skip_count,backup=str(backup))
