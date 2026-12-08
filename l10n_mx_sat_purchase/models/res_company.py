# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_mx_sat_purchase_learn_vendor_code = fields.Boolean(
        string="Learn Vendor Product Codes from SAT CFDIs",
        default=True,
        help="When a CFDI is billed, keep the code of each concept in the "
        "vendor pricelist of the product of its purchase order line, so the "
        "next CFDI with that code is suggested alone.",
    )
    l10n_mx_sat_purchase_total_tolerance = fields.Float(
        string="SAT CFDI Total Tolerance",
        default=1.0,
        help="Largest difference between the total of a CFDI and: the total of "
        "an existing bill, for the bill to match it; what is pending of the "
        "purchase orders of a whole CFDI, for the CFDI to be ready to bill; the "
        "total of the bill it is linked to, for the link not to ask to confirm.",
    )
    l10n_mx_sat_purchase_price_tolerance = fields.Float(
        string="SAT CFDI Price Tolerance (%)",
        default=1.0,
        help="A concept of a CFDI is highlighted, and noted in the chatter of "
        "the bill, when its unit price differs from the one of the purchase "
        "order line by more than this percentage.",
    )
