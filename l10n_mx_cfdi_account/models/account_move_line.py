from odoo import api, fields, models
from odoo.tools.float_utils import json_float_round


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    cfdi_price_unit = fields.Monetary(
        compute="_compute_cfdi_fields",
        store=True,
    )

    cfdi_subtotal = fields.Monetary(
        compute="_compute_cfdi_fields",
        store=True,
    )

    cfdi_discount = fields.Monetary(
        compute="_compute_cfdi_fields",
        store=True,
    )

    @api.depends(
        "product_id",
        "price_unit",
        "quantity",
        "discount",
        "tax_ids",
    )
    def _compute_cfdi_fields(self):
        lines_amounts = {}
        for move in self.move_id:
            lines_amounts.update(move._l10n_mx_cfdi_lines_amounts())
        for line in self:
            amounts = lines_amounts.get(line.id)
            if not amounts:
                line.cfdi_subtotal = line.cfdi_discount = line.cfdi_price_unit = 0.0
                continue
            line.cfdi_subtotal = amounts["gross"]
            line.cfdi_discount = amounts["gross"] - amounts["net"]
            line.cfdi_price_unit = amounts["unit_price"]

    def _l10n_mx_cfdi_description(self):
        """Description of the line for the CFDI, which the SAT requires.

        The line label only holds the extra description, so the product name is
        added unless the label already starts with it (lines created in older
        versions or typed by the user).
        """
        self.ensure_one()
        label = (self.name or "").strip()
        product_name = self.product_id.display_name or ""
        if not label or label.startswith(product_name):
            return label or product_name
        return f"{product_name}\n{label}"

    def _gater_cfdi_item_data(self):
        """CFDI concept of this line, with the amounts Odoo accounts for it."""
        self.ensure_one()
        lines_amounts = self.env.context.get("l10n_mx_cfdi_lines_amounts")
        if lines_amounts is None:
            lines_amounts = self.move_id._l10n_mx_cfdi_lines_amounts()
        amounts = lines_amounts.get(self.id) or {
            "unit_price": self.price_subtotal / (self.quantity or 1.0),
            "gross": self.price_subtotal,
            "net": self.price_subtotal,
            "taxes": [],
        }
        decimals = self.currency_id.decimal_places
        gross, net = amounts["gross"], amounts["net"]

        cfdi_taxes = []
        total = net
        for tax_amounts in amounts["taxes"]:
            tax = tax_amounts["tax"]
            is_retention = tax.extract_is_retention()
            rate = abs(tax.amount / 100 if tax.amount_type == "percent" else tax.amount)
            amount = abs(tax_amounts["amount"])
            total += -amount if is_retention else amount
            cfdi_taxes.append(
                {
                    "Name": tax.extract_l10n_mx_tax_code(),
                    "FactorType": tax.l10n_mx_factor_type or "Tasa",
                    "Rate": json_float_round(rate, 6),
                    "IsRetention": is_retention,
                    "Base": json_float_round(abs(tax_amounts["base"]), decimals),
                    "Total": json_float_round(amount, decimals),
                }
            )

        res = {
            "Quantity": self.quantity,
            "ProductCode": self.product_id.l10n_mx_cfdi_product_code_id.code,
            "Description": self._l10n_mx_cfdi_description(),
            "UnitCode": self.product_id.l10n_mx_cfdi_product_measurement_unit_id.code,
            "UnitPrice": amounts["unit_price"],
            "Subtotal": json_float_round(gross, decimals),
            "Discount": json_float_round(gross - net, decimals),
            "Total": json_float_round(total, decimals),
            "TaxObject": "02" if cfdi_taxes else "01",  # 02: 'Si objeto de impuesto'
        }
        if cfdi_taxes:
            res["Taxes"] = cfdi_taxes
        if self.product_id.default_code:
            res["IdentificationNumber"] = self.product_id.default_code
        return res

    def _round_values_to_currency_precision(self, res, skip=None):
        currency_decimal_places = self.currency_id.decimal_places

        # Round all values to the currency precision
        for k, v in res.items():
            if skip and k in skip:
                continue

            if isinstance(v, float):
                res[k] = json_float_round(v, precision_digits=currency_decimal_places)
            else:
                res[k] = v
