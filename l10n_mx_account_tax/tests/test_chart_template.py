from odoo import SUPERUSER_ID, fields
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from .. import post_init_hook


@tagged("post_install_l10n", "post_install", "-at_install")
class TestChartTemplate(AccountTestInvoicingCommon):
    @classmethod
    @AccountTestInvoicingCommon.setup_chart_template("mx")
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.template = cls.env["account.chart.template"].with_company(cls.company)
        cls.tax_xmlids = list(cls.template._get_mx_additional_account_tax())

    def _taxes(self):
        return self.env["account.tax"].concat(
            *(self.template.ref(xmlid) for xmlid in self.tax_xmlids)
        )

    def _invoice(self, taxes, move_type="out_invoice"):
        invoice = self.env["account.move"].create(
            {
                "move_type": move_type,
                "partner_id": self.partner_a.id,
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Service",
                            "price_unit": 1000.0,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        return invoice

    def test_taxes(self):
        """The taxes have what the CFDI needs, and only the usual are active."""
        active = {"mx_sale_isr_wh_10", "mx_sale_iva_wh_1067", "mx_sale_iva_wh_4"}
        self.assertEqual(
            {x for x in self.tax_xmlids if self.template.ref(x).active}, active
        )
        for tax in self._taxes():
            with self.subTest(tax=tax.name, use=tax.type_tax_use):
                self.assertTrue(tax.amount)
                self.assertTrue(tax.invoice_label)
                self.assertEqual(tax.amount < 0, "WH" in tax.name)
                self.assertEqual(tax.l10n_mx_factor_type, "Tasa")

    def test_post_every_tax(self):
        """The accounts of the taxes can be used in invoices and refunds."""
        for tax in self._taxes():
            types = (
                ("out_invoice", "out_refund")
                if tax.type_tax_use == "sale"
                else ("in_invoice", "in_refund")
            )
            for move_type in types:
                with self.subTest(tax=tax.name, move_type=move_type):
                    invoice = self._invoice(tax, move_type)
                    self.assertAlmostEqual(
                        invoice.amount_total, 1000 + 10 * tax.amount, places=2
                    )

    def test_fees_invoice_paid(self):
        """The VAT withheld moves to its final account with the payment."""
        taxes = (
            self.template.ref("tax12")
            | self.template.ref("mx_sale_isr_wh_10")
            | self.template.ref("mx_sale_iva_wh_1067")
        )
        invoice = self._invoice(taxes)
        self.assertEqual(invoice.amount_total, 953.33)
        receivable = invoice.line_ids.filtered(
            lambda x: x.account_id.account_type == "asset_receivable"
        )
        payment = self.env["account.move"].create(
            {
                "journal_id": self.company_data["default_journal_misc"].id,
                "line_ids": [
                    Command.create(
                        {
                            "account_id": receivable.account_id.id,
                            "partner_id": self.partner_a.id,
                            "credit": 953.33,
                        }
                    ),
                    Command.create(
                        {
                            "account_id": self.company_data[
                                "default_journal_bank"
                            ].default_account_id.id,
                            "debit": 953.33,
                        }
                    ),
                ],
            }
        )
        payment.action_post()
        (receivable | payment.line_ids).filtered(
            lambda x: x.account_id == receivable.account_id
        ).reconcile()
        lines = self.env["account.move.line"].search(
            [("company_id", "=", self.company.id), ("parent_state", "=", "posted")]
        )
        for xmlid, balance in (
            ("cuenta113_02_02", 100.0),
            ("cuenta113_01_02", 106.67),
            ("cuenta113_01_03", 0.0),
        ):
            account = self.template.ref(xmlid)
            self.assertAlmostEqual(
                sum(
                    lines.filtered(lambda x, a=account: x.account_id == a).mapped(
                        "balance"
                    )
                ),
                balance,
            )

    def test_ieps_in_vat_base(self):
        """VAT is computed on the price with IEPS."""
        taxes = self.template.ref("tax12") | self.template.ref("mx_sale_ieps_9")
        self.assertEqual(self._invoice(taxes).amount_total, 1264.4)

    def test_post_init_hook(self):
        """The missing taxes are added and the ones of the user are kept."""
        taxes = self._taxes()
        own_tax = self.template.ref("mx_sale_iva_wh_4")
        others = taxes - own_tax
        self.env["ir.model.data"].search(
            [("model", "=", "account.tax"), ("res_id", "=", own_tax.id)]
        ).unlink()
        others.unlink()
        own_tax.amount = -4.5
        account = self.template.ref("cuenta113_08_02")
        self.env["ir.model.data"].search(
            [("model", "=", "account.account"), ("res_id", "=", account.id)]
        ).unlink()
        account.name = "My account"

        post_init_hook(self.env(user=SUPERUSER_ID))

        self.assertEqual((own_tax.name, own_tax.amount), ("4% WH", -4.5))
        self.assertFalse(
            self.template.ref("mx_sale_iva_wh_4", raise_if_not_found=False)
        )
        self.assertEqual(self.template.ref("cuenta113_08_02"), account)
        self.assertEqual(account.name, "My account")
        for xmlid in set(self.tax_xmlids) - {"mx_sale_iva_wh_4"}:
            self.assertTrue(self.template.ref(xmlid, raise_if_not_found=False), xmlid)

        count = self.env["account.tax"].with_context(active_test=False).search_count([])
        post_init_hook(self.env(user=SUPERUSER_ID))
        self.assertEqual(
            self.env["account.tax"].with_context(active_test=False).search_count([]),
            count,
        )
