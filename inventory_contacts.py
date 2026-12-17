"""Customer contact groups with compatibility for the former single contact."""
import json


def normalize_contacts(contacts):
    if not isinstance(contacts,list) or len(contacts)>100:raise ValueError('联系人列表无效，最多可填写 100 位。')
    result=[]
    for item in contacts:
        if not isinstance(item,dict):raise ValueError('联系人信息格式无效。')
        clean={}
        for key in ('name','phone'):
            value=item.get(key,'')
            if not isinstance(value,str) or len(value)>300:raise ValueError('联系人姓名或电话无效、过长。')
            clean[key]=value.strip()
        if clean['name'] or clean['phone']:result.append(clean)
    return result


def contacts_for_customer(row):
    row=dict(row)
    if row.get('contacts_json'):
        try:contacts=normalize_contacts(json.loads(row['contacts_json']))
        except (ValueError,TypeError) as exc:raise ValueError('客户联系人信息无法读取，请核对数据文件。') from exc
        if contacts:return contacts
    return normalize_contacts([{'name':row.get('contact',''),'phone':row.get('phone','')}])


def contacts_for_save(values,old=None):
    if 'contacts' in values:return normalize_contacts(values['contacts'])
    contacts=contacts_for_customer(old) if old is not None else []
    if 'contact' in values or 'phone' in values:
        first=dict(contacts[0]) if contacts else {'name':'','phone':''}
        for key,legacy in [('name','contact'),('phone','phone')]:
            if legacy in values:first[key]=values[legacy]
        return normalize_contacts([first]+contacts[1:])
    return contacts


def normalize_addresses(addresses):
    if not isinstance(addresses,list) or len(addresses)>100:
        raise ValueError('收货地址列表无效，最多可填写 100 个。')
    result=[]
    for address in addresses:
        if not isinstance(address,str) or len(address)>1000:
            raise ValueError('收货地址格式无效或超过 1000 字。')
        address=address.strip()
        if address:
            result.append(address)
    return result


def addresses_for_customer(row):
    row=dict(row)
    if row.get('addresses_json'):
        try:
            addresses=normalize_addresses(json.loads(row['addresses_json']))
        except (ValueError,TypeError) as exc:
            raise ValueError('客户收货地址无法读取，请核对数据文件。') from exc
        if addresses:
            return addresses
    return [row['address']] if row.get('address') else []


def addresses_for_save(values,old=None):
    if 'addresses' in values:
        return normalize_addresses(values['addresses'])
    addresses=addresses_for_customer(old) if old is not None else []
    if 'address' in values:
        return normalize_addresses([values['address']])+addresses[1:]
    return addresses


def customer_record(row):
    result=dict(row)
    result['contacts']=contacts_for_customer(result)
    result['addresses']=addresses_for_customer(result)
    result.pop('contacts_json',None)
    result.pop('addresses_json',None)
    return result


def delivery_contact_lines(document):
    """Read a frozen shipment's contacts, including former single-contact notes."""
    contacts=contacts_for_save(document)
    return [' '.join(v for v in (contact['name'],contact['phone']) if v) for contact in contacts]


def install_schema(con):
    con.execute("ALTER TABLE customers ADD COLUMN contacts_json TEXT NOT NULL DEFAULT '[]'")
    for row in con.execute('SELECT id,contact,phone FROM customers').fetchall():
        contacts=normalize_contacts([{'name':row[1],'phone':row[2]}])
        con.execute('UPDATE customers SET contacts_json=? WHERE id=?',(json.dumps(contacts,ensure_ascii=False),row[0]))
