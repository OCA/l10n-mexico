from odoo import models
from odoo.exceptions import UserError


class AccountTax(models.Model):
    _inherit = "account.tax"

    def _compute_l10n_mx_tax_type(self):
        """Propose ISR or IEPS for the new Mexican taxes named after them."""
        res = super()._compute_l10n_mx_tax_type()
        for tax in self:
            if tax.l10n_mx_tax_type == "iva":
                tax.l10n_mx_tax_type = tax._l10n_mx_tax_type_from_name(tax.name)
        return res

    def _l10n_mx_tax_type_from_name(self, name):
        for code in ("ISR", "IEPS"):
            if code in (name or ""):
                return code.lower()
        return "iva"

    def extract_l10n_mx_tax_code(self):
        """SAT tax (ISR, IVA or IEPS) for the CFDI, from ``l10n_mx_tax_type``."""
        self.ensure_one()
        if self.l10n_mx_tax_type not in ("isr", "iva", "ieps"):
            raise UserError(
                self.env._(
                    "Set the SAT Tax Type (ISR, IVA or IEPS) of the tax %s to "
                    "generate the CFDI.",
                    self.display_name,
                )
            )
        return self.l10n_mx_tax_type.upper()

    def extract_is_retention(self):
        """Withholdings have a negative amount, as in the ``l10n_mx`` chart.

        Taxes named with ``RET`` are still taken as withholdings.
        """
        self.ensure_one()
        return self.amount < 0 or "RET" in self.name

    def extract_l10n_mx_factor_type(self):
        """SAT TipoFactor for the CFDI: Tasa, Cuota or Exento."""
        self.ensure_one()
        if self.l10n_mx_factor_type:
            return self.l10n_mx_factor_type
        return "Cuota" if self.amount_type == "fixed" else "Tasa"
