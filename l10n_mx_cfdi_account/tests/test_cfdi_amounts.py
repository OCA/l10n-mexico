from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

from odoo.tests import tagged

from .common import CFDIAccountTestCommon

CENT = Decimal("0.01")

# (quantity, price_unit, discount): odd prices, fractional quantities and
# discounts that leave more than 2 decimals in the unit price.
LINES = (
    (3, 33.33, 7.5),
    (1.5, 10.01, 0.0),
    (7, 19.99, 12.5),
    (2, 1234.567, 3.0),
    (11, 0.99, 0.0),
    (4.25, 87.65, 15.0),
    # 1.5 x 372.11 = 558.165: satcfdi rounds it half to even, Odoo half up
    (1.5, 372.11, 0.0),
)


@tagged("post_install", "-at_install")
class TestCfdiAmounts(CFDIAccountTestCommon):
    """The CFDI adds up to the invoice and its taxes pass the SAT checks."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.issuer.fiscal_name = "ESCUELA KEMPER URGATE"

        def create_tax(name, amount, tax_type, **vals):
            return cls.env["account.tax"].create(
                {
                    "name": name,
                    "amount": amount,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "tax_group_id": cls.tax_sale_a.tax_group_id.id,
                    "company_id": cls.company.id,
                    "l10n_mx_tax_type": tax_type,
                    **vals,
                }
            )

        cls.iva = create_tax("16%", 16.0, "iva")
        cls.iva_included = create_tax(
            "16% included", 16.0, "iva", price_include_override="tax_included"
        )
        # Name and rate of the Mexican chart of accounts
        cls.isr_withholding = create_tax("1.25% WH", -1.25, "isr")
        cls.exempt = create_tax("Exento", 0.0, "iva", l10n_mx_factor_type="Exento")

    def _create_invoice(self, taxes, lines=LINES, rounding="round_globally"):
        self.company.tax_calculation_rounding_method = rounding
        return self._create_cfdi_invoice(
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "product_id": self.cfdi_product.id,
                        "quantity": quantity,
                        "price_unit": price_unit,
                        "discount": discount,
                        "tax_ids": [(6, 0, taxes.ids)],
                    },
                )
                for quantity, price_unit, discount in lines
            ]
        )

    def _assert_cfdi_matches_invoice(self, invoice):
        cfdi = invoice._gather_invoice_cfdi_data()
        untaxed = cfdi["SubTotal"] - (cfdi.get("Descuento") or 0)
        currency = invoice.currency_id
        self.assertFalse(
            currency.compare_amounts(float(untaxed), invoice.amount_untaxed),
            f"untaxed: CFDI {untaxed}, invoice {invoice.amount_untaxed}",
        )
        self.assertFalse(
            currency.compare_amounts(float(cfdi["Total"]), invoice.amount_total),
            f"total: CFDI {cfdi['Total']}, invoice {invoice.amount_total}",
        )
        self._assert_sat_tax_limits(cfdi)
        return cfdi

    def _assert_sat_tax_limits(self, cfdi):
        """Each tax amount is within the limits the SAT computes from its base."""
        for concepto in cfdi["Conceptos"]:
            impuestos = concepto.get("Impuestos") or {}
            for tax in impuestos.get("Traslados", []) + impuestos.get(
                "Retenciones", []
            ):
                if tax["TipoFactor"] != "Tasa":
                    continue
                base, rate = tax["Base"], tax["TasaOCuota"]
                low = ((base - CENT / 2) * rate).quantize(CENT, rounding=ROUND_DOWN)
                high = ((base + CENT / 2) * rate).quantize(CENT, rounding=ROUND_CEILING)
                self.assertTrue(
                    low <= tax["Importe"] <= high,
                    f"{tax['Importe']} is outside [{low}, {high}] for {base} x {rate}",
                )

    def test_discounts_round_globally(self):
        self._assert_cfdi_matches_invoice(self._create_invoice(self.iva))

    def test_discounts_round_per_line(self):
        invoice = self._create_invoice(self.iva, rounding="round_per_line")
        self._assert_cfdi_matches_invoice(invoice)

    def test_price_included_tax(self):
        for rounding in ("round_globally", "round_per_line"):
            with self.subTest(rounding=rounding):
                invoice = self._create_invoice(self.iva_included, rounding=rounding)
                self._assert_cfdi_matches_invoice(invoice)

    def test_unit_price_keeps_six_decimals(self):
        invoice = self._create_invoice(self.iva, lines=[(3, 10.0, 0.0)])
        invoice.invoice_line_ids.price_unit = 33.3333
        cfdi = self._assert_cfdi_matches_invoice(invoice)
        self.assertEqual(cfdi["Conceptos"][0]["ValorUnitario"], Decimal("33.333300"))

    def test_isr_withholding_is_a_retention(self):
        invoice = self._create_invoice(
            self.iva | self.isr_withholding, lines=[(1, 1000.0, 0.0)]
        )
        cfdi = self._assert_cfdi_matches_invoice(invoice)
        impuestos = cfdi["Conceptos"][0]["Impuestos"]
        self.assertEqual(
            [
                (t["Impuesto"], t["TasaOCuota"], t["Importe"])
                for t in impuestos["Retenciones"]
            ],
            [("001", Decimal("0.012500"), Decimal("12.50"))],
        )
        self.assertEqual([t["Impuesto"] for t in impuestos["Traslados"]], ["002"])

    def test_exempt_tax(self):
        invoice = self._create_invoice(self.exempt, lines=[(2, 50.0, 0.0)])
        invoice.invoice_line_ids = [
            (
                0,
                0,
                {
                    "product_id": self.cfdi_product.id,
                    "quantity": 1,
                    "price_unit": 100.0,
                    "tax_ids": [(6, 0, self.iva.ids)],
                },
            )
        ]
        cfdi = self._assert_cfdi_matches_invoice(invoice)
        exempt, taxed = (c["Impuestos"]["Traslados"][0] for c in cfdi["Conceptos"])
        self.assertEqual(
            (exempt["TipoFactor"], exempt.get("TasaOCuota"), exempt.get("Importe")),
            ("Exento", None, None),
        )
        self.assertEqual(exempt["Base"], Decimal("100.0"))
        self.assertEqual(taxed["TipoFactor"], "Tasa")
        # Only the 16% transfer has an amount
        self.assertEqual(
            cfdi["Impuestos"]["TotalImpuestosTrasladados"], Decimal("16.0")
        )

    def test_payment_taxes_with_withholding(self):
        invoice = self._post_cfdi_invoice(
            self._create_invoice(
                self.iva | self.isr_withholding, lines=[(1, 1000.0, 0.0)]
            )
        )
        payment = self._register_invoice_payment(invoice)
        taxes = payment._compute_taxes(invoice.amount_total, invoice)
        self.assertEqual(
            sorted(
                (t["Name"], t["IsRetention"], t["Rate"], t["Base"], t["Total"])
                for t in taxes
            ),
            [("ISR", True, 0.0125, 1000.0, 12.5), ("IVA", False, 0.16, 1000.0, 160.0)],
        )

    def test_tax_amounts_stay_in_the_sat_range(self):
        # Odoo put the cent of the global rounding on a line already rounded up:
        # 625.04 x 0.16 = 100.0064, so the SAT accepts 100.00 or 100.01.
        entries = [
            {"base": 625.04, "amount": 100.02},
            {"base": 0.03, "amount": 0.0},
            {"base": 0.02, "amount": 0.0},
            {"base": 0.01, "amount": 0.0},
        ]
        self.env["account.move"]._l10n_mx_cfdi_fit_tax_amounts(
            entries, 0.16, self.env.ref("base.MXN")
        )
        self.assertEqual([e["amount"] for e in entries], [100.01, 0.01, 0.0, 0.0])
