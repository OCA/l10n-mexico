# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from .common import CFDIAccountTestCommon


class TestReportInvoice(CFDIAccountTestCommon):
    def test_invoice_report_prints_cfdi_and_qr(self):
        invoice = self._post_cfdi_invoice(self._create_cfdi_invoice())
        self.company.account_fiscal_country_id = self.env.ref("base.mx")
        document = self._create_published_invoice_cfdi(invoice)
        document.verification_qr_code = document._generate_qr_code(
            b"https://verificacfdi.facturaelectronica.sat.gob.mx/"
        )
        self.assertEqual(
            invoice._get_name_invoice_report(),
            "l10n_mx_cfdi_account.report_invoice_document",
        )

        html = (
            self.env["ir.actions.report"]
            ._render_qweb_html("account.report_invoice", invoice.ids)[0]
            .decode()
        )

        self.assertIn(document.uuid, html)
        self.assertIn("Clave Prod. Serv.", html)
        self.assertIn("data:image/png;base64,iVBOR", html)
        self.assertIn("representación impresa de un CFDI", html)
