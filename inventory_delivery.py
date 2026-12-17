"""A4 delivery PDFs following the customer's supplied sales-outbound template."""
from io import BytesIO
from pathlib import Path
from dataclasses import dataclass
import threading
import html
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,Image,Table,TableStyle,KeepTogether
from inventory_contacts import delivery_contact_lines

ASSETS=Path(__file__).resolve().parent/'assets'
FONT='InventoryNotoSC';BOLD='InventoryNotoSCBold';FONT_LOCK=threading.Lock()
DELIVERY_LAYOUT_VERSION = 4
DELIVERY_FIELD_GAP_MM = 4


@dataclass(frozen=True)
class DeliveryField:
    key: str
    label: str
    label_mm: int
    value_mm: int
    centered: bool = False
    bold: bool = False


DELIVERY_INFO = (
    DeliveryField('ship_date', '出库日期', 19, 29, centered=True),
    DeliveryField('contract_no', '出库合同号', 23, 53, centered=True),
    DeliveryField('coa', 'COA', 12, 28),
)
DELIVERY_CONTACT = (
    DeliveryField('contact_phone', '联系方式', 19, 40),
    DeliveryField('address', '收货地址', 19, 90, bold=True),
)

class DeliveryTable(Table):
    """Prefer complete rows; split an oversized row only on a fresh page."""
    def split(self,availWidth,availHeight):
        previous=self.splitInRow
        # SimpleDocTemplate's frame also reserves six points at each edge.
        self.splitInRow=1 if availHeight>=A4[1]-30*mm-13 else 0
        try:return super().split(availWidth,availHeight)
        finally:self.splitInRow=previous


class RuledValue(Paragraph):
    """Draw a line across the field, including the space after short values."""
    def draw(self):
        super().draw()
        self.canv.saveState()
        self.canv.setStrokeColor(colors.black)
        self.canv.setLineWidth(0.5)
        self.canv.line(0, 0.8, self.width, 0.8)
        self.canv.restoreState()


def delivery_issue_text(doc):
    phone = str(doc.get('service_phone') or '').strip()
    recipient = '：' + phone if phone else '发货方'
    return 'A. 收货单位对上述产品数量及包装等有疑问，请及时联系' + recipient + '，谢谢！'


def render_delivery_html(doc,shipment_id=None):
    """A printable preview that also works without an embedded PDF viewer."""
    def e(value):return html.escape(str(value or ''),quote=True).replace('\n','<br>')
    columns=('name','model','specification','unit','quantity','note')
    rows=''.join('<tr><td>'+str(i)+'</td>'+''.join('<td>'+e(item[k])+'</td>' for k in columns)+'</tr>' for i,item in enumerate(doc['items'],1))
    when=doc['ship_date'].replace('-','年',1).replace('-','月',1)+'日'
    controls=f'<nav><button id="print-delivery" type="button">打印送货单</button><a href="/api/shipment/pdf?id={int(shipment_id)}" download>下载 PDF</a><a href="/api/shipment/word?id={int(shipment_id)}" download>下载 Word</a></nav>' if shipment_id is not None else ''
    script='<script defer src="/assets/delivery.js"></script>' if shipment_id is not None else ''
    cancelled=doc.get('_withdrawn')
    warning=f'<div class="withdrawn-banner">已撤销 · 此单不再用于发货<br>{e(cancelled["created_at"][:10])} · {e(cancelled["operator"])} · 原因：{e(cancelled["reason"])}</div>' if cancelled else ''
    contact_lines=delivery_contact_lines(doc)
    if doc.get('_delivery_layout_version',0) >= 4:
        def field_row(fields,values,row_class):
            cells=[]
            for field in fields:
                content=e(values[field.key]) or '&nbsp;'
                if field.bold:content=f'<b>{content}</b>'
                alignment=' centered' if field.centered else ''
                cells.append(f'<div class="delivery-field"><span>{field.label}：</span>'
                             f'<span class="delivery-value{alignment}">{content}</span></div>')
            return f'<div class="delivery-fields {row_class}">' + ''.join(cells) + '</div>'
        info=field_row(DELIVERY_INFO,doc,'delivery-info')
        contact=field_row(DELIVERY_CONTACT,{'contact_phone':'\n'.join(contact_lines),'address':doc['address']},'delivery-contact')
    else:
        info_class='meta meta-aligned' if doc.get('_delivery_layout_version',0) >= 3 else 'meta'
        info_cells=''.join(
            f'<span>{field.label}：<u>{e(doc[field.key]) or "&emsp;&emsp;"}</u></span>'
            for field in DELIVERY_INFO
        )
        info=f'<div class="{info_class}">{info_cells}</div>'
        phones='<br>'.join(e(line) for line in contact_lines)
        contact=f'<div class="contact"><span>联系方式：<u>{phones}</u></span><span>收货地址：<u><b>{e(doc["address"]) or "&emsp;&emsp;"}</b></u></span></div>'
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>销售出库单 {e(doc['number'])}</title><link rel="stylesheet" href="/assets/delivery.css">{script}</head>
    <body>{controls}
    <main>{warning}<img class="logo" src="/assets/delivery_logo.jpeg" alt="库存管理"><h1>{e(doc['company_name'])}</h1><h2>销售出库单</h2>
    <p class="customer">{e(doc['customer_name'])}：</p><p class="intro">我司已于{e(when)}将以下货物发出，详细信息如下：</p>
    {info}{contact}
    <table><colgroup><col class="seq"><col class="name"><col class="model"><col class="spec"><col class="unit"><col class="qty"><col class="note"></colgroup>
    <thead><tr>{''.join('<th>'+x+'</th>' for x in ('序号','产品名称','型号','规格','单位','数量','备注'))}</tr></thead><tbody>{rows}</tbody></table>
    <section class="remarks">备注：<br>{e(doc.get('note',''))+'<br>' if doc.get('note') else ''}
    {e(delivery_issue_text(doc))}<br>
    B. 本出库单一式两份，收货单位确认上述产品数量及包装无误后，请签名和日期，并给送货方回传，谢谢！</section>
    <div class="signatures"><span>出库审核人：<u>{e(doc['reviewer'])}</u></span><span>签收人：<u>　　　　　　　　</u></span><span>签收日期：<u>　　　　　　　　</u></span></div>
    </main></body></html>'''


def render_delivery(doc):
    with FONT_LOCK:
        if FONT not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(FONT,str(ASSETS/'fonts'/'NotoSansSC-Regular.ttf')))
            pdfmetrics.registerFont(TTFont(BOLD,str(ASSETS/'fonts'/'NotoSansSC-Bold.ttf')))
            pdfmetrics.registerFontFamily(FONT,normal=FONT,bold=BOLD,italic=FONT,boldItalic=BOLD)
    normal=ParagraphStyle('Delivery',fontName=FONT,fontSize=10.5,leading=14,wordWrap='CJK',spaceAfter=0)
    center=ParagraphStyle('DeliveryCenter',parent=normal,alignment=TA_CENTER)
    small=ParagraphStyle('DeliverySmall',parent=normal,fontSize=10.5,leading=15)
    title=ParagraphStyle('DeliveryTitle',parent=center,fontName=BOLD,fontSize=14,leading=24)
    company=ParagraphStyle('DeliveryCompany',parent=center,fontName=BOLD,fontSize=14,leading=24)
    bold=ParagraphStyle('DeliveryBold',parent=normal,fontName=BOLD)
    customer=ParagraphStyle('DeliveryCustomer',parent=bold,fontSize=12,leading=20)
    header=ParagraphStyle('DeliveryHeader',parent=center,fontName=BOLD)
    def p(text,style=normal):return Paragraph(escape(str(text or '')).replace('\n','<br/>'),style)
    def under(label,value,style=normal,weight=False):
        content=escape(str(value)).replace('\n','<br/>') if value and str(value).strip() else '&nbsp;'*24
        if weight:content='<b>'+content+'</b>'
        return Paragraph(escape(label)+'<u>'+content+'</u>',style)
    buffer=BytesIO();width=172*mm
    pdf=SimpleDocTemplate(buffer,pagesize=A4,rightMargin=19*mm,leftMargin=19*mm,topMargin=12*mm,bottomMargin=18*mm,
        title='销售出库单 '+doc['number'],author=doc['company_name'],pageCompression=1,invariant=1)
    logo=Image(str(ASSETS/'delivery_logo.jpeg'),width=50*mm,height=50*mm*170/463);logo.hAlign='LEFT'
    story=[logo,Spacer(1,5*mm),p(doc['company_name'],company),Spacer(1,2*mm),p('销售出库单',title),Spacer(1,5*mm),
           p(doc['customer_name']+'：',customer),Spacer(1,5*mm),
           p('　　我司已于'+doc['ship_date'].replace('-','年',1).replace('-','月',1)+'日将以下货物发出，详细信息如下：',bold),Spacer(1,4*mm)]
    if doc.get('_withdrawn'):
        c=doc['_withdrawn']
        story[:0]=[p('已撤销 · 此单不再用于发货',bold),p(c['created_at'][:10]+' · '+c['operator']+' · 原因：'+c['reason'],small),Spacer(1,4*mm)]
    contact_lines=delivery_contact_lines(doc) or ['']
    layout_version=doc.get('_delivery_layout_version',0)
    if layout_version >= 4:
        def field_table(fields,value_rows):
            widths=[]
            for index,field in enumerate(fields):
                if index:widths.append(DELIVERY_FIELD_GAP_MM*mm)
                widths.extend((field.label_mm*mm,field.value_mm*mm))
            rows=[]
            for index,values in enumerate(value_rows):
                row=[]
                for field_index,field in enumerate(fields):
                    if field_index:row.append('')
                    if field.key not in values:
                        row.extend(('', ''))
                        continue
                    value=escape(str(values[field.key] or '')).replace('\n','<br/>') or '&nbsp;'
                    style=center if field.centered else bold if field.bold else normal
                    value_type=Paragraph if field.key=='contact_phone' and index<len(value_rows)-1 else RuledValue
                    row.extend((p(field.label+'：') if index==0 else '', value_type(value,style)))
                rows.append(row)
            table=DeliveryTable(rows,colWidths=widths,splitByRow=1,splitInRow=1)
            table.setStyle(TableStyle([
                ('VALIGN',(0,0),(-1,-1),'TOP'),
                ('LEFTPADDING',(0,0),(-1,-1),0),
                ('RIGHTPADDING',(0,0),(-1,-1),0),
                ('TOPPADDING',(0,0),(-1,-1),0),
                ('BOTTOMPADDING',(0,0),(-1,-1),0),
            ]))
            return table
        meta=field_table(DELIVERY_INFO,[doc])
        contact_values=[{'contact_phone':contact_lines[0],'address':doc['address']}]
        contact_values.extend({'contact_phone':line} for line in contact_lines[1:])
        contact=field_table(DELIVERY_CONTACT,contact_values)
        story.extend([meta,Spacer(1,4*mm),contact,Spacer(1,5*mm)])
    else:
        aligned=layout_version >= 3
        metadata=[under(field.label+'：',doc[field.key],center if aligned and field.centered else normal)
                  for field in DELIVERY_INFO]
        meta=Table([metadata],colWidths=[45*mm,89*mm,38*mm])
        meta_style=[('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),5)]
        if aligned:meta_style.append(('LEFTPADDING',(0,0),(1,0),5))
        meta.setStyle(TableStyle(meta_style))
        contact_rows=[[under('联系方式：' if index==0 else '',line),under('收货地址：',doc['address'],weight=True) if index==0 else '']
                      for index,line in enumerate(contact_lines)]
        contact=DeliveryTable(contact_rows,colWidths=[65*mm,107*mm],splitByRow=1,splitInRow=1)
        contact.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),5)]))
        story.extend([meta,Spacer(1,2*mm),contact,Spacer(1,3*mm)])
    headings=['序号','产品名称','型号','规格','单位','数量','备注']
    rows=[[p(h,header) for h in headings]]
    for n,item in enumerate(doc['items'],1):
        rows.append([p(n,center),p(item['name']),p(item['model'],center),p(item['specification']),
                     p(item['unit'],center),p(item['quantity'],center),p(item['note'])])
    listing=DeliveryTable(rows,colWidths=[8*mm,37*mm,29*mm,40*mm,12*mm,16*mm,30*mm],repeatRows=1,splitByRow=1,splitInRow=1,
                  minRowHeights=[16*mm]+[18*mm]*len(doc['items']))
    listing.setStyle(TableStyle([('GRID',(0,0),(-1,-1),.55,colors.black),('VALIGN',(0,0),(-1,-1),'MIDDLE'),
        ('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),5),
        ('LEFTPADDING',(0,0),(-1,-1),5),('RIGHTPADDING',(0,0),(-1,-1),5),
        ('LEFTPADDING',(0,0),(0,-1),1),('RIGHTPADDING',(0,0),(0,-1),1)]))
    story.append(listing)
    remarks='备注：\n'+(doc['note']+'\n' if doc.get('note') else '')
    remarks+=delivery_issue_text(doc)+'\n'
    remarks+='B. 本出库单一式两份，收货单位确认上述产品数量及包装无误后，请签名和日期，并给送货方回传，谢谢！'
    notes=Table([[p(remarks,small)]],colWidths=[width],splitByRow=1,splitInRow=1)
    notes.setStyle(TableStyle([('BOX',(0,0),(-1,-1),.55,colors.black),('TOPPADDING',(0,0),(-1,-1),8),('BOTTOMPADDING',(0,0),(-1,-1),10)]))
    signatures=Table([[under('出库审核人：',doc['reviewer'],bold),under('签收人：','\u3000'*6,bold),under('签收日期：','\u3000'*6,bold)]],colWidths=[64*mm,51*mm,57*mm])
    signatures.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),0)]))
    story.extend([KeepTogether([notes,Spacer(1,8*mm),signatures])])
    def footer(canvas,document):
        canvas.saveState();canvas.setFont(FONT,8);canvas.setFillColor(colors.HexColor('#666666'))
        if doc.get('_withdrawn'):canvas.drawString(19*mm,10*mm,'已撤销 · 此单不再用于发货')
        canvas.drawRightString(191*mm,10*mm,'第 '+str(document.page)+' 页');canvas.restoreState()
    try:pdf.build(story,onFirstPage=footer,onLaterPages=footer)
    except Exception as exc:raise ValueError('送货单生成失败，请检查商品、地址及备注内容后重试。') from exc
    return buffer.getvalue()
