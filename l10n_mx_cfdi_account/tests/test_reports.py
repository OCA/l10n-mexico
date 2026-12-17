import json

from lxml import html as lxml_html

from odoo.tests import tagged
from odoo.tools.binary import BinaryBytes

from .common import ACTIVE_CFDI_RESPONSE, CFDIAccountTestCommon

CFDI_NOTE = "Este documento es una representación impresa de un CFDI"
INVOICE_UUID = "22222222-2222-2222-2222-222222222222"
PAYMENT_XML = f"""<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
    xmlns:pago20="http://www.sat.gob.mx/Pagos20" TipoDeComprobante="P" Total="0">
  <cfdi:Complemento><pago20:Pagos Version="2.0">
    <pago20:Pago FechaPago="2026-12-16T12:00:00" FormaDePagoP="03" MonedaP="MXN">
      <pago20:DoctoRelacionado IdDocumento="{INVOICE_UUID}" Serie="INV" Folio="7"
          MonedaDR="MXN" NumParcialidad="2" ImpSaldoAnt="1116.00"
          ImpPagado="58.00" ImpSaldoInsoluto="1058.00">
        <pago20:ImpuestosDR>
          <pago20:RetencionesDR><pago20:RetencionDR ImpuestoDR="001"
              TasaOCuotaDR="0.012500" ImporteDR="0.63"/></pago20:RetencionesDR>
          <pago20:TrasladosDR><pago20:TrasladoDR ImpuestoDR="002"
              TasaOCuotaDR="0.160000" ImporteDR="8.00"/></pago20:TrasladosDR>
        </pago20:ImpuestosDR>
      </pago20:DoctoRelacionado>
    </pago20:Pago>
  </pago20:Pagos></cfdi:Complemento>
</cfdi:Comprobante>"""


@tagged("post_install", "-at_install")
class TestReports(CFDIAccountTestCommon):
    @classmethod
    @CFDIAccountTestCommon.setup_country("mx")
    def setUpClass(cls):
        super().setUpClass()

    def _render(self, report, record):
        html, _type = self.env["ir.actions.report"]._render_qweb_html(
            report, record.ids
        )
        return html.decode()

    def _create_stamped_invoice(self):
        invoice = self._create_cfdi_invoice()
        self._create_published_invoice_cfdi(invoice).cert_data_json = json.dumps(
            ACTIVE_CFDI_RESPONSE["stamp_meta"]
        )
        return invoice

    def _create_payment(self, xml):
        document = self._create_document(
            type="P",
            state="published",
            uuid=ACTIVE_CFDI_RESPONSE["uuid"],
            cert_data_json=json.dumps(ACTIVE_CFDI_RESPONSE["stamp_meta"]),
            xml_file=xml and BinaryBytes(xml.encode()),
        )
        return self.env["account.payment"].create(
            {
                "payment_type": "inbound",
                "partner_type": "customer",
                "partner_id": self.customer.id,
                "amount": 58.0,
                "related_cert_ids": [(6, 0, document.ids)],
            }
        )

    def _payment_rows(self, payment):
        html = self._render("account.action_report_payment_receipt", payment)
        self._assert_cfdi_header(html)
        return [
            [" ".join(cell.text_content().split()) for cell in row.xpath("./td")]
            for row in lxml_html.fromstring(html).xpath(
                "//div[@class='page']//tbody/tr"
            )
        ]

    def _assert_cfdi_header(self, html):
        self.assertEqual(html.count("<h6>Emisor</h6>"), 1)
        self.assertEqual(html.count("<h6>Receptor</h6>"), 1)
        self.assertIn(self.issuer.vat, html)
        self.assertIn(self.customer.vat, html)
        self.assertIn(CFDI_NOTE, html)

    def test_invoice_cfdi_header_in_every_layout(self):
        invoice = self._create_stamped_invoice()
        layouts = self.env["report.layout"].search([])
        self.assertTrue(layouts)
        for layout in layouts:
            with self.subTest(layout=layout.name):
                self.company.external_report_layout_id = layout.view_id
                html = self._render("account.account_invoices", invoice)
                self._assert_cfdi_header(html)
                # printed once, with its SAT seals and QR code
                self.assertEqual(html.count('name="cfdi_signature_data"'), 1)
                self.assertIn("data:image/png;base64", html)

    def test_invoice_without_cfdi_keeps_the_company_header(self):
        invoice = self._create_cfdi_invoice()
        html = self._render("account.account_invoices", invoice)
        self.assertIn('name="company_address_list"', html)
        self.assertNotIn("<h6>Emisor</h6>", html)
        self.assertNotIn(CFDI_NOTE, html)

    def test_invoice_with_cfdi_without_stamp_data(self):
        invoice = self._create_cfdi_invoice()
        self._create_published_invoice_cfdi(invoice)
        self._assert_cfdi_header(self._render("account.account_invoices", invoice))

    def test_payment_receipt_prints_stamped_values(self):
        rows = self._payment_rows(self._create_payment(PAYMENT_XML))
        self.assertEqual(len(rows), 1)
        folio, uuid, installment, previous, paid, balance, taxes = rows[0]
        self.assertEqual((folio, uuid, installment), ("INV7", INVOICE_UUID, "2"))
        self.assertIn("1,116.00", previous)
        self.assertIn("58.00", paid)
        self.assertIn("1,058.00", balance)
        self.assertIn("IVA 16%", taxes)
        self.assertIn("ISR 1.25% (ret.)", taxes)

    def test_payment_receipt_without_xml(self):
        self.assertEqual(self._payment_rows(self._create_payment(False)), [])
