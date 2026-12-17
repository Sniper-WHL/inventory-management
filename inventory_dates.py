"""Date, shelf-life and reminder validation shared by forms and imports."""
import calendar
import datetime as dt
import re

SHELF_UNITS={'year':'年','month':'个月','day':'天'}
UNIT_ALIASES={'year':'year','years':'year','年':'year','month':'month','months':'month',
              '个月':'month','月':'month','day':'day','days':'day','天':'day','日':'day'}


def validate_date(value,label='到期日期'):
    if value is None:return ''
    if not isinstance(value,str):raise ValueError(label+'请填写为 YYYY-MM-DD。')
    value=value.strip()
    if not value:return ''
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):raise ValueError()
        parsed=dt.date.fromisoformat(value)
        if parsed.isoformat()!=value:raise ValueError()
    except ValueError:raise ValueError(label+'请填写为 YYYY-MM-DD，例如 2027-03-31。')
    return value


def parse_shelf_life(value='',unit=''):
    if value is None or str(value).strip()=='':return 0,''
    if isinstance(value,bool):raise ValueError('有效期时长请输入正整数。')
    text=str(value).strip()
    match=re.fullmatch(r'([1-9]\d{0,5})\s*(年|个月|月|天|日|years?|months?|days?)?',text,re.IGNORECASE)
    if not match:raise ValueError('有效期时长请输入正整数，例如 1 年、18 个月或 90 天。')
    amount=int(match[1])
    if amount>100000:raise ValueError('有效期时长过大。')
    explicit=str(unit or '').strip().casefold()
    if explicit and explicit not in UNIT_ALIASES:raise ValueError('有效期单位请选择年、月或天。')
    embedded=UNIT_ALIASES[match[2].casefold()] if match[2] else ''
    normalized=UNIT_ALIASES.get(explicit,'')
    if embedded and normalized and embedded!=normalized:raise ValueError('有效期时长中的单位与所选单位不一致。')
    return amount,embedded or normalized or 'year'


def format_shelf_life(value,unit):
    return str(value)+SHELF_UNITS[unit] if value and unit in SHELF_UNITS else ''


def calculate_expiry(production_date,shelf_life_value='',shelf_life_unit=''):
    production=validate_date(production_date,'生产日期')
    value,unit=parse_shelf_life(shelf_life_value,shelf_life_unit)
    if not production or not value:return ''
    start=dt.date.fromisoformat(production)
    try:
        if unit=='day':result=start+dt.timedelta(days=value)
        else:
            months=value*(12 if unit=='year' else 1)
            year,month=divmod(start.year*12+start.month-1+months,12);month+=1
            result=dt.date(year,month,min(start.day,calendar.monthrange(year,month)[1]))
        return result.isoformat()
    except (ValueError,OverflowError):raise ValueError('计算的到期日期超出支持范围，请核对生产日期和有效期。')


def resolve_batch_dates(production_date='',shelf_life_value='',shelf_life_unit='',expiry=''):
    production=validate_date(production_date,'生产日期')
    value,unit=parse_shelf_life(shelf_life_value,shelf_life_unit)
    expiry=validate_date(expiry,'到期日期')
    if not expiry:expiry=calculate_expiry(production,value or '',unit)
    if production and expiry and expiry<production:raise ValueError('到期日期不能早于生产日期。')
    return production,value,unit,expiry


def parse_warning_days(value,default=30):
    if value is None or str(value).strip()=='':return default
    if isinstance(value,bool) or not re.fullmatch(r'\d{1,5}',str(value).strip()):
        raise ValueError('到期提醒天数请输入 0～36500 的整数。')
    days=int(value)
    if not 0<=days<=36500:raise ValueError('到期提醒天数请输入 0～36500 的整数。')
    return days


def expiry_state(expiry,warning_days,amount,today=None):
    today=today or dt.date.today()
    days=(dt.date.fromisoformat(expiry)-today).days if expiry else None
    return dict(days_remaining=days,is_expired=amount>0 and days is not None and days<0,
                is_near=amount>0 and days is not None and 0<=days<=warning_days)
