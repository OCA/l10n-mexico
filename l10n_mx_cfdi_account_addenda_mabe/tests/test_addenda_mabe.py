# Copyright (C) 2026 Gray Matter Logic (<https://www.graymatterlogic.com>).
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl).

from lxml import etree

from odoo.tests.common import tagged

from odoo.addons.l10n_mx_cfdi_account.tests.common import CFDIAccountTestCommon


@tagged("post_install", "-at_install")
class TestAddendaMabe(CFDIAccountTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.addenda_view = cls.env.ref(
            "l10n_mx_cfdi_account_addenda_mabe.l10n_mx_cfdi_account_addenda_mabe"
        )
        cls.customer.write(
            {
                "l10n_mx_edi_addenda": cls.addenda_view.id,
                "ref": "AMS-001",
                "street_name": "Industria",
                "street_number": "100",
                "street_number2": "B",
                "mabe_plant_code": "S001",
            }
        )

    def test_addenda_view_flag(self):
        self.assertTrue(self.addenda_view.l10n_mx_edi_addenda_flag)
        self.assertEqual(self.addenda_view.name, "Addenda Mabe")

    def test_partner_addenda_related_name(self):
        self.assertEqual(self.customer.l10n_mx_edi_addenda_name, "Addenda Mabe")

    def test_mabe_flag_compute(self):
        invoice = self._create_cfdi_invoice()
        self.assertTrue(invoice.mabe_flag)
        partner_no_addenda = self.env["res.partner"].create(
            {"name": "No Addenda", "country_id": self.env.ref("base.mx").id}
        )
        invoice.partner_id = partner_no_addenda
        self.assertFalse(invoice.mabe_flag)

    def test_render_mabe_addenda_via_framework(self):
        invoice = self._create_cfdi_invoice(
            ref="PO-77",
            mabe_ref1="R1",
            mabe_ref2="R2",
            mabe_amount_with_letter="CIEN PESOS",
            partner_shipping_id=self.customer.id,
        )
        sample = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" '
            b'Version="4.0">'
            b"</cfdi:Comprobante>"
        )
        result = invoice._l10n_mx_edi_cfdi_invoice_append_addenda(
            sample, self.addenda_view
        )
        self.assertIn(b"PO-77", result)
        self.assertIn(b"R1", result)
        self.assertIn(b"R2", result)
        self.assertIn(b"CIEN PESOS", result)
        self.assertIn(b"S001", result)
        self.assertIn(b"mabe", result)

    def _render(self, *lines):
        """Render the addenda of an invoice with ``(price, quantity, taxes, vals)``."""
        invoice = self._create_cfdi_invoice(
            partner_shipping_id=self.customer.id,
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "product_id": self.cfdi_product.id,
                        "price_unit": price,
                        "quantity": quantity,
                        "tax_ids": [(6, 0, taxes.ids)],
                        **vals,
                    },
                )
                for price, quantity, taxes, vals in lines
            ],
        )
        root = etree.fromstring(
            invoice._l10n_mx_edi_cfdi_invoice_append_addenda(
                b'<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" '
                b'Version="4.0"/>',
                self.addenda_view,
            )
        )
        details = [
            (float(node.get("precioConIva")), float(node.get("importeConIva")))
            for node in root.iterfind(".//{*}Detalle")
        ]
        transfers = [
            (node.get("tipo"), node.get("tasa"), float(node.get("importe")))
            for node in root.iterfind(".//{*}Traslado")
        ]
        return invoice, details, transfers

    def _tax(self, name, amount):
        return self._iva_tax().copy({"name": name, "amount": amount})

    def test_iva_16_keeps_the_cents(self):
        _invoice, details, transfers = self._render((10.33, 3, self._iva_tax(), {}))
        self.assertEqual(details, [(11.98, 35.95)])
        self.assertEqual(transfers, [("IVA", "16", 4.96)])

    def test_iva_by_rate(self):
        iva_8 = self._tax("IVA 8%", 8.0)
        iva_0 = self._tax("IVA 0%", 0.0)
        _invoice, details, transfers = self._render(
            (100.0, 1, self._iva_tax(), {}),
            (100.0, 2, iva_8, {}),
            (100.0, 1, iva_0, {}),
        )
        self.assertEqual(details, [(116.0, 116.0), (108.0, 216.0), (100.0, 100.0)])
        self.assertEqual(
            transfers, [("IVA", "16", 16.0), ("IVA", "8", 16.0), ("IVA", "0", 0.0)]
        )

    def test_discount(self):
        _invoice, details, transfers = self._render(
            (100.0, 2, self._iva_tax(), {"discount": 10.0})
        )
        self.assertEqual(details, [(116.0, 208.8)])
        self.assertEqual(transfers, [("IVA", "16", 28.8)])

    def test_withholding_is_not_transferred_iva(self):
        withholding = self._tax("RET IVA 4%", -4.0)
        invoice, details, transfers = self._render(
            (100.0, 1, self._iva_tax() | withholding, {})
        )
        self.assertEqual(invoice.amount_tax, 12.0)
        self.assertEqual(details, [(116.0, 116.0)])
        self.assertEqual(transfers, [("IVA", "16", 16.0)])

    def test_without_taxes(self):
        _invoice, details, transfers = self._render(
            (100.0, 1, self.env["account.tax"], {})
        )
        self.assertEqual(details, [(100.0, 100.0)])
        self.assertEqual(transfers, [("IVA", "0", 0.0)])
