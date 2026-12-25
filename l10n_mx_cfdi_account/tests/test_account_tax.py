from odoo.exceptions import UserError
from odoo.modules import get_module_path
from odoo.modules.migration import load_script
from odoo.tests import TransactionCase


class TestAccountTax(TransactionCase):
    def setUp(self):
        super().setUp()
        self.tax_group = self.env["account.tax.group"].create(
            {
                "name": "IVA",
                "sequence": 1,
            }
        )

        self.tax_isr = self.env["account.tax"].create(
            {
                "name": "ISR Tax",
                "amount": 10.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": self.tax_group.id,
            }
        )
        self.tax_iva = self.env["account.tax"].create(
            {
                "name": "IVA Tax",
                "amount": 16.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": self.tax_group.id,
            }
        )
        self.tax_ieps = self.env["account.tax"].create(
            {
                "name": "IEPS Tax",
                "amount": 8.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": self.tax_group.id,
            }
        )

    def test_extract_l10n_mx_tax_code(self):
        for tax_type in ("isr", "iva", "ieps"):
            self.tax_iva.l10n_mx_tax_type = tax_type
            self.assertEqual(self.tax_iva.extract_l10n_mx_tax_code(), tax_type.upper())
        for tax_type in ("local", False):
            self.tax_iva.l10n_mx_tax_type = tax_type
            with self.assertRaises(UserError):
                self.tax_iva.extract_l10n_mx_tax_code()

    def test_extract_is_retention(self):
        self.assertFalse(self.tax_isr.extract_is_retention())
        self.assertFalse(self.tax_iva.extract_is_retention())
        self.assertFalse(self.tax_ieps.extract_is_retention())
        retention_tax = self.env["account.tax"].create(
            {
                "name": "IVA RET Tax",
                "amount": 4.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": self.tax_group.id,
            }
        )
        self.assertTrue(retention_tax.extract_is_retention())

    def _create_l10n_mx_tax(self, name, amount, tax_type, factor_type="Tasa"):
        """Tax set up like the ones of the ``l10n_mx`` chart."""
        return self.env["account.tax"].create(
            {
                "name": name,
                "amount": amount,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": self.tax_group.id,
                "l10n_mx_tax_type": tax_type,
                "l10n_mx_factor_type": factor_type,
            }
        )

    def test_l10n_mx_chart_withholdings(self):
        """The stock withholdings are not named ISR or RET."""
        isr_wh = self._create_l10n_mx_tax("10% WH I S", -10.0, "isr")
        iva_wh = self._create_l10n_mx_tax("10.67% WH", -10.666666666667, "iva")
        self.assertEqual(isr_wh.extract_l10n_mx_tax_code(), "ISR")
        self.assertTrue(isr_wh.extract_is_retention())
        self.assertEqual(iva_wh.extract_l10n_mx_tax_code(), "IVA")
        self.assertTrue(iva_wh.extract_is_retention())

    def test_l10n_mx_chart_ieps(self):
        ieps = self._create_l10n_mx_tax("8% IEPS", 8.0, "ieps")
        self.assertEqual(ieps.extract_l10n_mx_tax_code(), "IEPS")
        self.assertFalse(ieps.extract_is_retention())

    def test_tax_type_wins_over_the_name(self):
        tax = self._create_l10n_mx_tax("ISR 1.25%", -1.25, "iva")
        self.assertEqual(tax.extract_l10n_mx_tax_code(), "IVA")

    def test_new_tax_type_from_name(self):
        """The type of a new Mexican tax is proposed from its name."""
        mexico = self.env.ref("base.mx")
        self.tax_group = self.tax_group.copy({"country_id": mexico.id})
        types = {}
        for name in ("ISR 1.25%", "IEPS 8%", "16%"):
            tax = self.env["account.tax"].create(
                {
                    "name": name,
                    "amount": 1.0,
                    "tax_group_id": self.tax_group.id,
                    "country_id": mexico.id,
                }
            )
            types[name] = tax.l10n_mx_tax_type
        self.assertEqual(types, {"ISR 1.25%": "isr", "IEPS 8%": "ieps", "16%": "iva"})

    def test_migrate_tax_type_from_name(self):
        """Taxes recognized by name get their type; the others don't change."""
        mexico = self.env.ref("base.mx")
        self.tax_group = self.tax_group.copy({"country_id": mexico.id})
        taxes = self.env["account.tax"]
        for name, tax_type in (
            ("ISR 1.25%", "iva"),
            ("IEPS 8%", False),
            ("16%", False),
            ("IVA 16%", "iva"),
            ("ISN IEPS", "local"),
        ):
            tax = self.env["account.tax"].create(
                {
                    "name": name,
                    "amount": 1.0,
                    "tax_group_id": self.tax_group.id,
                    "country_id": mexico.id,
                    "l10n_mx_tax_type": tax_type,
                }
            )
            taxes |= tax
        path = get_module_path("l10n_mx_cfdi_account")
        script = load_script(
            f"{path}/migrations/19.0.2.0.0/post-migrate.py", "post_migrate"
        )
        self.env.flush_all()
        script.migrate(self.env.cr, "19.0.1.6.0")
        taxes.invalidate_recordset()
        self.assertEqual(
            taxes.mapped(lambda tax: tax.l10n_mx_tax_type),
            ["isr", "ieps", "iva", "iva", "local"],
        )

    def test_extract_l10n_mx_factor_type(self):
        self.assertEqual(self.tax_iva.extract_l10n_mx_factor_type(), "Tasa")
        exempt = self._create_l10n_mx_tax("Exento", 0.0, "iva", "Exento")
        self.assertEqual(exempt.extract_l10n_mx_factor_type(), "Exento")
        fixed = self.env["account.tax"].create(
            {
                "name": "IEPS cuota",
                "amount": 1.5,
                "amount_type": "fixed",
                "type_tax_use": "sale",
                "tax_group_id": self.tax_group.id,
                "l10n_mx_factor_type": False,
            }
        )
        self.assertEqual(fixed.extract_l10n_mx_factor_type(), "Cuota")
