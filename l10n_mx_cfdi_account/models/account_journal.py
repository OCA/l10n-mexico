from odoo import fields, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    l10n_mx_cfdi_zip_id = fields.Many2one(
        "l10n_mx_catalogs.c_codigo_postal",
        "CFDI place of issue",
        help="Postal code of the branch that issues the CFDIs of this journal "
        "(LugarExpedicion). Empty: the one of the issuer.",
    )
