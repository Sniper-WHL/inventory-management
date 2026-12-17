"""One Windows-safe name for browser downloads and host delivery copies."""
import re


def filename_part(value,fallback):
    text=str(value or '').strip() or fallback
    text=re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]','_',text).strip(' .') or fallback
    # Bound each part in Windows UTF-16 units without splitting an emoji.
    return text.encode('utf-16-le')[:140].decode('utf-16-le',errors='ignore').rstrip(' .') or fallback


def delivery_filename(document,extension,customer=None):
    if extension not in ('pdf','docx'):raise ValueError('送货单格式无效。')
    customer=customer or {}
    short_name=document.get('customer_short_name') or customer.get('short_name') or document.get('customer_name')
    return '送货单-'+filename_part(short_name,'未填客户')+'-'+filename_part(document.get('contract_no'),'未填合同号')+'.'+extension
