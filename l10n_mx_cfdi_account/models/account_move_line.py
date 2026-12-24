from odoo import fields, models
from odoo.tools.float_utils import json_float_round


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    # Amounts of the concept, written when the CFDI is generated so that the
    # printed invoice matches the stamped document.
    cfdi_price_unit = fields.Monetary(readonly=True, copy=False)
    cfdi_subtotal = fields.Monetary(readonly=True, copy=False)
    cfdi_discount = fields.Monetary(readonly=True, copy=False)

    def _gater_cfdi_item_data(self):
        """Return the data of the CFDI concept for this line.

        Extend this method to add data to the concept. The amounts are the ones
        computed for the whole invoice, given in the context when all of its
        lines are gathered.
        """
        self.ensure_one()
        lines_details = self.env.context.get("l10n_mx_cfdi_lines_details")
        if lines_details is None:
            lines_details = self.move_id._l10n_mx_cfdi_get_tax_details()["lines"]
        details = lines_details[self.id]
        taxes = details["Taxes"]
        total = details["Base"] + sum(
            -tax["Total"] if tax["IsRetention"] else tax["Total"] for tax in taxes
        )
        res = {
            "Quantity": self.quantity,
            "ProductCode": self.product_id.l10n_mx_cfdi_product_code_id.code,
            "Description": self.name,
            "UnitCode": self.product_id.l10n_mx_cfdi_product_measurement_unit_id.code,
            "UnitPrice": details["UnitPrice"],
            "Subtotal": details["Subtotal"],
            "Discount": details["Discount"],
            "Total": json_float_round(total, self.currency_id.decimal_places),
            "TaxObject": "02" if taxes else "01",
        }
        if taxes:
            res["Taxes"] = taxes
        if self.product_id.default_code:
            res["IdentificationNumber"] = self.product_id.default_code
        return res
