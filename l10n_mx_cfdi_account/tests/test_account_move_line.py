from unittest.mock import patch

from .common import CFDIAccountTestCommon


class TestAccountMoveLine(CFDIAccountTestCommon):
    def test_compute_cfdi_fields(self):
        invoice = self._create_cfdi_invoice()
        line = invoice.invoice_line_ids[0]
        self.assertEqual(line.cfdi_subtotal, 100.0)
        self.assertEqual(line.cfdi_price_unit, 100.0)
        self.assertEqual(line.cfdi_discount, 0.0)

    def test_compute_cfdi_fields_with_discount(self):
        invoice = self._create_cfdi_invoice(
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "product_id": self.cfdi_product.id,
                        "quantity": 1,
                        "price_unit": 100.0,
                        "discount": 10.0,
                    },
                )
            ]
        )
        line = invoice.invoice_line_ids[0]
        self.assertGreater(line.cfdi_discount, 0)

    def test_compute_cfdi_fields_with_default_code(self):
        self.cfdi_product.default_code = "SKU-001"
        invoice = self._create_cfdi_invoice()
        item = invoice.invoice_line_ids[0]._gater_cfdi_item_data()
        self.assertEqual(item["IdentificationNumber"], "SKU-001")

    def test_compute_cfdi_fields_with_retention_tax(self):
        retention_tax = self.env["account.tax"].create(
            {
                "name": "IVA RET 4%",
                "amount": 4.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "tax_group_id": self.tax_sale_a.tax_group_id.id,
            }
        )
        product = self.env["product.product"].create(
            {
                "name": "Retention Product",
                "list_price": 100.0,
                "l10n_mx_cfdi_product_code_id": self.env.ref(
                    "l10n_mx_catalogs.c_clave_prod_serv_01010101"
                ).id,
                "l10n_mx_cfdi_product_measurement_unit_id": self.env.ref(
                    "l10n_mx_catalogs.c_clave_unidad_H87"
                ).id,
                "taxes_id": [(6, 0, retention_tax.ids)],
            }
        )
        invoice = self._create_cfdi_invoice(
            invoice_line_ids=[
                (0, 0, {"product_id": product.id, "quantity": 1, "price_unit": 100.0})
            ]
        )
        item = invoice.invoice_line_ids[0]._gater_cfdi_item_data()
        self.assertEqual(item["TaxObject"], "02")
        self.assertTrue(item["Taxes"][0]["IsRetention"])

    def test_compute_cfdi_fields_with_price_include_tax(self):
        included_tax = self.env["account.tax"].create(
            {
                "name": "IVA 16% Included",
                "amount": 16.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": True,
                "tax_group_id": self.tax_sale_a.tax_group_id.id,
                "company_id": self.company.id,
            }
        )
        product = self.env["product.product"].create(
            {
                "name": "Included Tax Product",
                "list_price": 116.0,
                "l10n_mx_cfdi_product_code_id": self.env.ref(
                    "l10n_mx_catalogs.c_clave_prod_serv_01010101"
                ).id,
                "l10n_mx_cfdi_product_measurement_unit_id": self.env.ref(
                    "l10n_mx_catalogs.c_clave_unidad_H87"
                ).id,
                "taxes_id": [(6, 0, included_tax.ids)],
            }
        )
        invoice = self._create_cfdi_invoice(
            invoice_line_ids=[
                (0, 0, {"product_id": product.id, "quantity": 1, "price_unit": 116.0})
            ]
        )
        line = invoice.invoice_line_ids[0]
        item = line._gater_cfdi_item_data()
        self.assertEqual(item["TaxObject"], "02")
        self.assertGreater(line.cfdi_subtotal, 0)

    def test_gater_cfdi_item_discount_fixed_and_skip_round(self):
        invoice = self._create_cfdi_invoice()
        line = invoice.invoice_line_ids[0]
        # UnitPrice is recomputed from Subtotal; fixed discount lands in Discount
        with patch.object(type(line), "discount_fixed", 5.0, create=True):
            item = line._gater_cfdi_item_data()
            self.assertGreater(item["Discount"], 0.0)

        payload = {"UnitPrice": 1.234, "Description": "x"}
        line._round_values_to_currency_precision(payload, skip={"Description"})
        self.assertEqual(payload["Description"], "x")
        self.assertNotEqual(payload["UnitPrice"], 1.234)

    def test_gater_cfdi_item_price_include_tax_branch(self):
        invoice = self._create_cfdi_invoice()
        line = invoice.invoice_line_ids[0]
        tax = line.tax_ids[:1]
        with patch.object(type(tax), "price_include", True, create=True):
            item = line._gater_cfdi_item_data()
        self.assertEqual(item["TaxObject"], "02")

    def test_cfdi_description_always_has_the_product(self):
        line = self._create_cfdi_invoice().invoice_line_ids[0]
        product_name = self.cfdi_product.display_name
        line.name = False
        self.assertEqual(line._l10n_mx_cfdi_description(), product_name)
        line.name = "Extra detail"
        self.assertEqual(
            line._l10n_mx_cfdi_description(), f"{product_name}\nExtra detail"
        )
        line.name = f"{product_name} - blue"
        self.assertEqual(line._l10n_mx_cfdi_description(), f"{product_name} - blue")
