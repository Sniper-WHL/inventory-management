"""Multiple contacts frozen on one fictional shipment and all delivery formats."""
import base64
import io
import json
from zipfile import ZipFile
from xml.etree import ElementTree as ET

import test_inventory_business as helpers
from inventory_contacts import delivery_contact_lines


class ShipmentContactTests(helpers.BusinessTests):
    def word_text(self,data):
        with ZipFile(io.BytesIO(data)) as archive:
            doc=ET.fromstring(archive.read('word/document.xml'))
            return '\n'.join(n.text or '' for n in doc.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t'))

    def test_all_contacts_are_paired_in_snapshot_html_word_and_customer_is_unchanged(self):
        contacts=[{'name':'  模拟甲  ','phone':'10001 '},{'name':'模拟乙 & <仓管>','phone':'20002'},{'name':'','phone':''}]
        body=self.shipbody();body['values'].update(contacts=contacts,contact='旧字段不能覆盖',phone='旧号码')
        response=self.post('shipment/create',body);self.assertEqual(response.status_code,200,response.text);sid=response.json()['id']
        doc=self.client.get('/api/shipment/detail',params={'id':sid}).json()['document']
        expected=[{'name':'模拟甲','phone':'10001'},contacts[1]]
        self.assertEqual(doc['contacts'],expected);self.assertEqual((doc['contact'],doc['phone']),('模拟甲','10001'))
        self.assertEqual(delivery_contact_lines(doc),['模拟甲 10001','模拟乙 & <仓管> 20002'])
        html=self.client.get('/api/shipment/print',params={'id':sid}).text
        self.assertIn('模拟甲 10001<br>模拟乙 &amp; &lt;仓管&gt; 20002',html)
        word=self.client.get('/api/shipment/word',params={'id':sid}).content;text=self.word_text(word)
        self.assertIn('模拟甲 10001',text);self.assertIn('模拟乙 & <仓管> 20002',text)
        self.assertLess(text.index('模拟甲 10001'),text.index('模拟乙 & <仓管> 20002'))
        with ZipFile(io.BytesIO(word)) as generated,ZipFile('assets/delivery_template.docx') as template:
            for name in template.namelist():
                if name!='word/document.xml':self.assertEqual(generated.read(name),template.read(name))
        current=self.client.get('/api/customers').json()['rows'][0]
        self.assertEqual((current['contact'],current['phone']),(self.customer['contact'],self.customer['phone']))
        self.assertEqual(self.count(),98000)

    def test_retry_and_later_customer_edits_preserve_all_issued_contact_formats(self):
        body=self.shipbody();body['values']['contacts']=[{'name':'模拟甲','phone':'10001'},{'name':'模拟乙','phone':'20002'}]
        response=self.post('shipment/create',body);self.assertEqual(response.status_code,200,response.text);sid=response.json()['id']
        before={fmt:self.client.get('/api/shipment/'+fmt,params={'id':sid}).content for fmt in ['pdf','word','print']}
        self.assertEqual(self.post('shipment/create',body).json()['id'],sid);self.assertEqual(self.count(),98000)
        updated=self.post('customer/save',self.body(id=self.customer['id'],expected_revision=self.customer['revision'],values={**self.customer,'contacts':[{'name':'新客户联系人','phone':'99999'}]}))
        self.assertEqual(updated.status_code,200,updated.text)
        for fmt,original in before.items():self.assertEqual(self.client.get('/api/shipment/'+fmt,params={'id':sid}).content,original)
        self.assertEqual(self.count(),98000)

    def test_invalid_contact_lists_do_not_deduct_stock_or_create_documents(self):
        bad=[None,{},'模拟甲',[{'name':'模拟甲','phone':123}], [{'name':'x'*301,'phone':''}], [{}]*101]
        for contacts in bad:
            with self.subTest(contacts=str(contacts)[:50]):
                body=self.shipbody();body['values']['contacts']=contacts
                response=self.post('shipment/create',body);self.assertEqual(response.status_code,400,response.text)
                self.assertEqual(self.count(),100000)
                self.assertEqual(self.client.get('/api/shipments').json()['count'],0)

    def test_legacy_single_contact_and_empty_contacts_remain_optional(self):
        first=self.post('shipment/create',self.shipbody());self.assertEqual(first.status_code,200,first.text)
        doc=self.client.get('/api/shipment/detail',params={'id':first.json()['id']}).json()['document']
        self.assertEqual(doc['contacts'],[{'name':self.customer['contact'],'phone':self.customer['phone']}])
        self.assertEqual(delivery_contact_lines({'contact':'旧联系人','phone':'10001'}),['旧联系人 10001'])
        body=self.shipbody();body['values']['contacts']=[{'name':' ','phone':' '}]
        second=self.post('shipment/create',body);self.assertEqual(second.status_code,200,second.text)
        doc=self.client.get('/api/shipment/detail',params={'id':second.json()['id']}).json()['document']
        self.assertEqual((doc['contacts'],doc['contact'],doc['phone']),([],'',''))
        self.assertEqual(self.count(),96000)

    def test_many_contacts_generate_all_formats_without_losing_the_last_contact(self):
        contacts=[{'name':f'模拟联系人{i:03d}','phone':f'100{i:03d}'} for i in range(1,101)]
        body=self.shipbody();body['values']['contacts']=contacts
        response=self.post('shipment/create',body);self.assertEqual(response.status_code,200,response.text);sid=response.json()['id']
        doc=self.client.get('/api/shipment/detail',params={'id':sid}).json()['document'];self.assertEqual(doc['contacts'],contacts)
        html=self.client.get('/api/shipment/print',params={'id':sid}).text
        word=self.word_text(self.client.get('/api/shipment/word',params={'id':sid}).content)
        for item in contacts:
            label=item['name']+' '+item['phone'];self.assertIn(label,html);self.assertIn(label,word)
        self.assertTrue(self.client.get('/api/shipment/pdf',params={'id':sid}).content.startswith(b'%PDF-'))
        self.assertEqual(self.count(),98000)


for _name in dir(helpers.BusinessTests):
    if _name.startswith('test_') and _name not in vars(ShipmentContactTests):setattr(ShipmentContactTests,_name,None)
