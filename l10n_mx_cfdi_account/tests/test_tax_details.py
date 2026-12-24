from odoo.fields import Command

from .common import CFDIAccountTestCommon


class TestTaxDetails(CFDIAccountTestCommon):
    """CFDI amounts taken from the tax engine Odoo uses to post the invoice."""

    def _tax(self, name, amount, **vals):
        return self.env["account.tax"].create(
            {
                "name": name,
                "l10n_mx_tax_type": "ieps" if "IEPS" in name else "iva",
                "amount": amount,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": self.tax_sale_a.tax_group_id.id,
                **vals,
            }
        )

    def _line(self, price_unit, taxes, quantity=1, discount=0.0):
        return Command.create(
            {
                "product_id": self.cfdi_product.id,
                "quantity": quantity,
                "price_unit": price_unit,
                "discount": discount,
                "tax_ids": [Command.set(taxes.ids if taxes else [])],
            }
        )

    def _get_details(self, *lines, **vals):
        """Return the invoice, its concepts and its taxes by SAT identity."""
        invoice = self._create_cfdi_invoice(invoice_line_ids=list(lines), **vals)
        details = invoice._l10n_mx_cfdi_get_tax_details()
        concepts = [details["lines"][line.id] for line in invoice.invoice_line_ids]
        taxes = {
            (tax["Name"], tax["Factor"], tax["Rate"], tax["IsRetention"]): (
                tax["Base"],
                tax["Total"],
            )
            for tax in details["taxes"]
        }
        self.assertEqual(len(taxes), len(details["taxes"]))
        for concept in concepts:
            self.assertAlmostEqual(
                concept["Subtotal"] - concept["Discount"], concept["Base"]
            )
            self.assertGreaterEqual(concept["Discount"], 0.0)
        total = sum(concept["Base"] for concept in concepts)
        for (_name, _factor, _rate, is_retention), (_base, amount) in taxes.items():
            total += -amount if is_retention else amount
        self.assertAlmostEqual(total, invoice.amount_total)
        return invoice, concepts, taxes

    def test_simple_line(self):
        iva = self._tax("IVA 16%", 16.0)
        _invoice, concepts, taxes = self._get_details(self._line(100.0, iva))
        self.assertEqual(
            concepts,
            [
                {
                    "UnitPrice": 100.0,
                    "Subtotal": 100.0,
                    "Discount": 0.0,
                    "Base": 100.0,
                    "Taxes": [
                        {
                            "Name": "IVA",
                            "Factor": "Tasa",
                            "Rate": 0.16,
                            "IsRetention": False,
                            "Base": 100.0,
                            "Total": 16.0,
                        }
                    ],
                }
            ],
        )
        self.assertEqual(taxes, {("IVA", "Tasa", 0.16, False): (100.0, 16.0)})

    def test_without_taxes(self):
        _invoice, concepts, taxes = self._get_details(self._line(100.0, None))
        self.assertEqual(concepts[0]["Base"], 100.0)
        self.assertEqual(concepts[0]["Taxes"], [])
        self.assertFalse(taxes)

    def test_global_rounding(self):
        """The cents of the global rounding are in one of the concepts."""
        self.company.tax_calculation_rounding_method = "round_globally"
        iva = self._tax("IVA 16%", 16.0)
        invoice, _concepts, taxes = self._get_details(
            *[self._line(10.33, iva) for _i in range(3)]
        )
        self.assertEqual(invoice.amount_total, 35.95)
        self.assertEqual(taxes, {("IVA", "Tasa", 0.16, False): (30.99, 4.96)})

    def test_global_rounding_price_included(self):
        """The base can also carry cents of the global rounding."""
        self.company.tax_calculation_rounding_method = "round_globally"
        iva = self._tax("IVA 16%", 16.0, price_include_override="tax_included")
        invoice, _concepts, _taxes = self._get_details(
            *[self._line(price, iva) for price in (9.99, 9.99, 9.99, 0.55, 3.33)]
        )
        self.assertEqual(invoice.amount_total, 33.85)

    def test_price_included_with_discount(self):
        iva = self._tax("IVA 16%", 16.0, price_include_override="tax_included")
        invoice, concepts, taxes = self._get_details(
            self._line(99.99, iva, quantity=7, discount=12.5)
        )
        self.assertEqual(invoice.amount_total, 612.44)
        self.assertEqual(concepts[0]["Subtotal"], 603.39)
        self.assertEqual(concepts[0]["Discount"], 75.42)
        self.assertEqual(taxes, {("IVA", "Tasa", 0.16, False): (527.97, 84.47)})

    def test_full_discount(self):
        iva = self._tax("IVA 16%", 16.0)
        _invoice, concepts, _taxes = self._get_details(
            self._line(100.0, iva, quantity=2, discount=100.0)
        )
        self.assertEqual(concepts[0]["UnitPrice"], 100.0)
        self.assertEqual(concepts[0]["Subtotal"], 200.0)
        self.assertEqual(concepts[0]["Discount"], 200.0)

    def test_subtotal_half_cent(self):
        """Odoo rounds half up and satcfdi half to even: Importe must match."""
        iva = self._tax("IVA 16%", 16.0)
        _invoice, concepts, _taxes = self._get_details(
            self._line(0.25, iva, quantity=0.5)
        )
        self.assertEqual(concepts[0]["Base"], 0.13)
        self.assertEqual(concepts[0]["Subtotal"], 0.13)

    def test_large_quantity(self):
        iva = self._tax("IVA 16%", 16.0, price_include_override="tax_included")
        self._get_details(self._line(1.17, iva, quantity=123457))

    def test_taxes_are_not_merged(self):
        """Rates, withholdings and IEPS are separate, each with its base."""
        iva = self._tax("IVA 16%", 16.0, sequence=2)
        iva_0 = self._tax("IVA 0%", 0.0)
        withholding = self._tax("IVA WH", -10.6667)
        ieps = self._tax("IEPS 8%", 8.0, include_base_amount=True, sequence=1)
        _invoice, _concepts, taxes = self._get_details(
            self._line(1000.0, iva | withholding),
            self._line(1000.0, iva_0),
            self._line(100.0, ieps | iva),
        )
        self.assertEqual(
            taxes,
            {
                ("IVA", "Tasa", 0.16, False): (1108.0, 177.28),
                ("IVA", "Tasa", 0.106667, True): (1000.0, 106.67),
                ("IVA", "Tasa", 0.0, False): (1000.0, 0.0),
                ("IEPS", "Tasa", 0.08, False): (100.0, 8.0),
            },
        )

    def test_exempt(self):
        iva_0 = self._tax("IVA 0%", 0.0)
        exempt = self._tax("IVA Exento", 0.0, l10n_mx_factor_type="Exento")
        _invoice, _concepts, taxes = self._get_details(
            self._line(100.0, iva_0), self._line(50.0, exempt)
        )
        self.assertEqual(
            taxes,
            {
                ("IVA", "Tasa", 0.0, False): (100.0, 0.0),
                ("IVA", "Exento", 0.0, False): (50.0, 0.0),
            },
        )

    def test_fixed_amount(self):
        """The base of a tax per unit (Cuota) is the quantity."""
        ieps = self._tax(
            "IEPS 1.5",
            1.5,
            amount_type="fixed",
            l10n_mx_factor_type="Cuota",
        )
        _invoice, _concepts, taxes = self._get_details(
            self._line(20.0, ieps, quantity=3)
        )
        self.assertEqual(taxes, {("IEPS", "Cuota", 1.5, False): (3.0, 4.5)})

    def test_foreign_currency(self):
        """Amounts are in the currency of the invoice."""
        eur = self.setup_other_currency("EUR", rates=[("1900-01-01", 0.05)])
        iva = self._tax("IVA 16%", 16.0)
        _invoice, concepts, taxes = self._get_details(
            self._line(33.33, iva, quantity=3), currency_id=eur.id
        )
        self.assertEqual(concepts[0]["Subtotal"], 99.99)
        self.assertEqual(taxes, {("IVA", "Tasa", 0.16, False): (99.99, 16.0)})

    def test_refund_amounts_are_positive(self):
        iva = self._tax("IVA 16%", 16.0)
        withholding = self._tax("IVA WH", -10.6667)
        _invoice, concepts, taxes = self._get_details(
            self._line(100.0, iva | withholding), move_type="out_refund"
        )
        self.assertEqual(concepts[0]["Base"], 100.0)
        self.assertEqual(
            taxes,
            {
                ("IVA", "Tasa", 0.16, False): (100.0, 16.0),
                ("IVA", "Tasa", 0.106667, True): (100.0, 10.67),
            },
        )
