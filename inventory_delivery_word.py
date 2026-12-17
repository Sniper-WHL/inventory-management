"""Editable Word delivery notes using the retained original template's OOXML."""
from io import BytesIO
from pathlib import Path
import re
from xml.dom import minidom
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo
from inventory_contacts import delivery_contact_lines
from inventory_delivery import DELIVERY_INFO, DELIVERY_CONTACT, DELIVERY_FIELD_GAP_MM, delivery_issue_text

W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
TEMPLATE=Path(__file__).resolve().parent/'assets'/'delivery_template.docx'

def text_nodes(node):return list(node.getElementsByTagNameNS(W,'t'))

def replace_text(node,values):
    for t in text_nodes(node):
        content=''.join(c.data for c in t.childNodes if c.nodeType==c.TEXT_NODE)
        # Values are inserted only once, so literal {{tokens}} in user input stay literal.
        content=re.sub(r'\{\{([^{}]+)\}\}',lambda m:str(values.get(m[1],m[0]) or ''),content)
        if any((ord(c)<32 and c not in '\t\r\n') or 0xD800<=ord(c)<=0xDFFF or ord(c) in (0xFFFE,0xFFFF) for c in content):
            raise ValueError('单据包含无法写入 Word 的控制字符。')
        parent=t.parentNode
        lines=content.replace('\r\n','\n').replace('\r','\n').split('\n')
        for i,line in enumerate(lines):
            if i:parent.insertBefore(t.ownerDocument.createElementNS(W,'w:br'),t)
            new=t.cloneNode(False);new.appendChild(t.ownerDocument.createTextNode(line));parent.insertBefore(new,t)
        parent.removeChild(t)

def replace_with_table(xml,paragraph,cells,*,padding=None):
    def element(name,attrs=None):
        node=xml.createElementNS(W,'w:'+name)
        for key,value in (attrs or {}).items():node.setAttributeNS(W,'w:'+key,str(value))
        return node
    table=element('tbl');props=element('tblPr');table.appendChild(props)
    props.appendChild(element('tblW',{'w':sum(width for width,_ in cells),'type':'dxa'}))
    borders=element('tblBorders');props.appendChild(borders)
    for edge in ('top','left','bottom','right','insideH','insideV'):borders.appendChild(element(edge,{'val':'nil'}))
    props.appendChild(element('tblLayout',{'type':'fixed'}))
    margins=element('tblCellMar');props.appendChild(margins)
    for edge in ('top','left','bottom','right'):
        margins.appendChild(element(edge,{'w':(padding or {}).get(edge,0),'type':'dxa'}))
    grid=element('tblGrid');table.appendChild(grid);row=element('tr');table.appendChild(row)
    for width,content in cells:
        grid.appendChild(element('gridCol',{'w':width}));cell=element('tc');row.appendChild(cell)
        cell_props=element('tcPr');cell.appendChild(cell_props);cell_props.appendChild(element('tcW',{'w':width,'type':'dxa'}));cell.appendChild(content)
    paragraph.parentNode.replaceChild(table,paragraph)
    return table

def prepare_contact_layout(xml,doc):
    """Clone the template's contact/address runs into two expandable cells."""
    if len(delivery_contact_lines(doc))<2:return
    paragraph=next(p for p in xml.getElementsByTagNameNS(W,'p') if '{{contact_phone}}' in p.toxml())
    contact=paragraph.cloneNode(True);address=paragraph.cloneNode(True)
    for target,is_address in [(contact,False),(address,True)]:
        for run in list(target.childNodes):
            if run.nodeType!=run.ELEMENT_NODE or run.localName!='r':continue
            address_run='{{address}}' in run.toxml() or '收货地址' in run.toxml()
            if address_run!=is_address:target.removeChild(run)
        for indent in list(target.getElementsByTagNameNS(W,'ind')):indent.parentNode.removeChild(indent)
    replace_with_table(xml,paragraph,[(3685,contact),(6067,address)],padding={'right':80})

def prepare_delivery_info_layout(xml,doc):
    if doc.get('_delivery_layout_version',0)<3:return
    paragraph=next(p for p in xml.getElementsByTagNameNS(W,'p') if '{{ship_date}}' in p.toxml())
    page=xml.getElementsByTagNameNS(W,'pgSz')[0]
    margins=xml.getElementsByTagNameNS(W,'pgMar')[0]
    width=int(page.getAttributeNS(W,'w'))-int(margins.getAttributeNS(W,'left'))-int(margins.getAttributeNS(W,'right'))
    first,second=width*45//172,width*89//172
    cells=[]
    for field_layout,cell_width in zip(DELIVERY_INFO,(first,second,width-first-second)):
        key,label=field_layout.key,field_layout.label
        field=paragraph.cloneNode(False)
        if field.hasAttribute('w14:paraId'):field.removeAttribute('w14:paraId')
        props=paragraph.getElementsByTagNameNS(W,'pPr')[0].cloneNode(True)
        align=xml.createElementNS(W,'w:jc')
        align.setAttributeNS(W,'w:val','center' if field_layout.centered else 'left')
        props.insertBefore(align,props.getElementsByTagNameNS(W,'rPr')[0])
        field.appendChild(props)
        for run in paragraph.getElementsByTagNameNS(W,'r'):
            content=''.join(t.firstChild.data for t in text_nodes(run))
            if label+'：' in content or '{{'+key+'}}' in content:
                field.appendChild(run.cloneNode(True))
        text_nodes(field)[0].firstChild.data=label+'：'
        cells.append((cell_width,field))
    replace_with_table(xml,paragraph,cells,padding={'left':60,'right':60})

def prepare_ruled_fields(xml):
    """Use editable text and a paragraph border for each full-width writing line."""
    def element(name,**attrs):
        node=xml.createElementNS(W,'w:'+name)
        for key,value in attrs.items():node.setAttributeNS(W,'w:'+key,str(value))
        return node

    def paragraph(text='', *, ruled=False, centered=False, bold=False, spacer=False):
        node=element('p')
        properties=element('pPr')
        node.appendChild(properties)
        if ruled:
            borders=element('pBdr')
            borders.appendChild(element('bottom',val='single',sz=4,space=0,color='000000'))
            properties.appendChild(borders)
        properties.appendChild(element('snapToGrid',val=0))
        properties.appendChild(element('spacing',before=0,after=0,line=150 if spacer else 280,lineRule='exact'))
        properties.appendChild(element('jc',val='center' if centered else 'left'))
        if spacer or not text:return node
        run=element('r')
        run_props=element('rPr')
        run_props.appendChild(element('rFonts',ascii='微软雅黑',hAnsi='微软雅黑',eastAsia='微软雅黑',cs='微软雅黑'))
        if bold:run_props.appendChild(element('b'))
        run_props.appendChild(element('sz',val=21))
        run_props.appendChild(element('szCs',val=21))
        run.appendChild(run_props)
        contents=element('t')
        contents.setAttributeNS('http://www.w3.org/XML/1998/namespace','xml:space','preserve')
        contents.appendChild(xml.createTextNode(text))
        run.appendChild(contents)
        node.appendChild(run)
        return node

    page=xml.getElementsByTagNameNS(W,'pgSz')[0]
    margins=xml.getElementsByTagNameNS(W,'pgMar')[0]
    width=int(page.getAttributeNS(W,'w'))-int(margins.getAttributeNS(W,'left'))-int(margins.getAttributeNS(W,'right'))
    for fields in (DELIVERY_INFO, DELIVERY_CONTACT):
        first_token='{{'+fields[0].key+'}}'
        source=next(p for p in xml.getElementsByTagNameNS(W,'p') if first_token in p.toxml())
        columns=[]
        for index,field in enumerate(fields):
            if index:columns.append((DELIVERY_FIELD_GAP_MM,paragraph()))
            columns.append((field.label_mm,paragraph(field.label+'：')))
            columns.append((field.value_mm,paragraph('{{'+field.key+'}}',ruled=True,centered=field.centered,bold=field.bold)))
        total=sum(mm for mm,_ in columns)
        cells=[(round(width*mm/total),content) for mm,content in columns]
        cells[-1]=(width-sum(cell_width for cell_width,_ in cells[:-1]),cells[-1][1])
        table=replace_with_table(xml,source,cells)
        table.parentNode.insertBefore(paragraph(spacer=True),table.nextSibling)


def render_delivery_word(doc):
    """Deterministic bytes: repeat downloads never modify stock or archived files."""
    when=doc['ship_date'].replace('-','年',1).replace('-','月',1)+'日'
    remarks='备注：\n'+(doc.get('note','')+'\n' if doc.get('note') else '')
    remarks+=delivery_issue_text(doc)+'\n'
    remarks+='B. 本出库单一式两份，收货单位确认上述产品数量及包装无误后，请签名和日期，并给送货方回传，谢谢！'
    values={**doc,'intro':'我司已于'+when+'将以下货物发出，详细信息如下：',
            'contact_phone':'\n'.join(delivery_contact_lines(doc)),'remarks':remarks}
    try:
        with ZipFile(TEMPLATE) as source:
            xml=minidom.parseString(source.read('word/document.xml'))
            table=xml.getElementsByTagNameNS(W,'tbl')[0]
            prototype=next(r for r in table.getElementsByTagNameNS(W,'tr') if any('{{item.seq}}' in t.toxml() for t in text_nodes(r)))
            if doc.get('_delivery_layout_version',0)>=4:
                prepare_ruled_fields(xml)
            else:
                prepare_delivery_info_layout(xml,doc)
                prepare_contact_layout(xml,doc)
            # Replace outer slots before inserting item content, never reinterpreting user text.
            replace_text(xml,values)
            for i,item in enumerate(doc['items'],1):
                row=prototype.cloneNode(True)
                replace_text(row,{'item.'+k:v for k,v in {**item,'seq':i}.items()})
                table.insertBefore(row,prototype)
            table.removeChild(prototype)
            if doc.get('_withdrawn'):
                c=doc['_withdrawn'];body=xml.getElementsByTagNameNS(W,'body')[0]
                paragraph=xml.createElementNS(W,'w:p');run=xml.createElementNS(W,'w:r')
                props=xml.createElementNS(W,'w:rPr');props.appendChild(xml.createElementNS(W,'w:b'))
                run.appendChild(props);text=xml.createElementNS(W,'w:t')
                text.appendChild(xml.createTextNode('已撤销 · 此单不再用于发货；'+c['created_at'][:10]+'；'+c['operator']+'；原因：'+c['reason']))
                run.appendChild(text);paragraph.appendChild(run);body.insertBefore(paragraph,body.firstChild)
            buffer=BytesIO()
            with ZipFile(buffer,'w',ZIP_DEFLATED) as target:
                for info in source.infolist():
                    stable=ZipInfo(info.filename,(2026,11,10,0,0,0));stable.compress_type=ZIP_DEFLATED
                    target.writestr(stable,xml.toxml(encoding='UTF-8') if info.filename=='word/document.xml' else source.read(info.filename))
            return buffer.getvalue()
    except Exception as exc:raise ValueError('Word 送货单生成失败，请重试。') from exc
