# Copyright (C) 2023 Open Source Integrators
# (https://www.opensourceintegrators.com).
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl).

from odoo import api, fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    mabe_ref1 = fields.Char(string="Mabe Reference 1", default="NA")
    mabe_ref2 = fields.Char(string="Mabe Reference 2", default="NA")
    mabe_amount_with_letter = fields.Char(string="Amount with letter")
    mabe_flag = fields.Boolean(compute="_compute_mabe_flag", store=True)

    @api.depends("partner_id.l10n_mx_edi_addenda_name")
    def _compute_mabe_flag(self):
        for record in self:
            record.mabe_flag = (
                record.partner_id.l10n_mx_edi_addenda_name == "Addenda Mabe"
            )

    def _l10n_mx_addenda_mabe_iva(self):
        """Transferred IVA of the invoice, by rate: ``[(rate, amount), ...]``.

        Withholdings and other taxes, such as IEPS, are not included. Without
        any IVA it is a single line with the rate and the amount in 0. The
        amounts are text: QWeb leaves out an attribute with the number 0.
        """
        self.ensure_one()
        amounts = {
            tax.amount: 0.0
            for tax in self.invoice_line_ids._l10n_mx_addenda_mabe_iva_taxes()
        }
        for line in self.line_ids:
            tax = line.tax_line_id
            if tax and tax._l10n_mx_addenda_mabe_is_iva():
                amounts.setdefault(tax.amount, 0.0)
                amounts[tax.amount] += self.direction_sign * line.amount_currency
        return [
            (f"{rate:g}", f"{self.currency_id.round(amount):.2f}")
            for rate, amount in sorted(amounts.items(), reverse=True)
        ] or [("0", "0.00")]


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _l10n_mx_addenda_mabe_iva_taxes(self):
        return self.tax_ids.flatten_taxes_hierarchy().filtered(
            lambda tax: tax._l10n_mx_addenda_mabe_is_iva()
        )

    def _l10n_mx_addenda_mabe_with_iva(self, price_unit, quantity):
        """Amount of ``quantity`` at ``price_unit``, with its transferred IVA."""
        self.ensure_one()
        iva_ids = self._l10n_mx_addenda_mabe_iva_taxes().ids
        res = self.tax_ids.compute_all(
            price_unit,
            currency=self.currency_id,
            quantity=quantity,
            product=self.product_id,
            partner=self.partner_id,
        )
        iva = sum(tax["amount"] for tax in res["taxes"] if tax["id"] in iva_ids)
        return f"{self.currency_id.round(res['total_excluded'] + iva):.2f}"


class AccountTax(models.Model):
    _inherit = "account.tax"

    def _l10n_mx_addenda_mabe_is_iva(self):
        self.ensure_one()
        return (
            self.extract_l10n_mx_tax_code() == "IVA" and not self.extract_is_retention()
        )
