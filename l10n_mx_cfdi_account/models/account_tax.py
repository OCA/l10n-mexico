from odoo import models


class AccountTax(models.Model):
    _inherit = "account.tax"

    def extract_l10n_mx_tax_code(self):
        """SAT tax (ISR, IVA or IEPS) for the CFDI.

        ``l10n_mx_tax_type`` comes from the ``l10n_mx`` chart. It is computed
        as ``iva`` for every Mexican tax, so for taxes created by hand the name
        is still checked before settling on IVA.
        """
        self.ensure_one()
        if self.l10n_mx_tax_type == "isr":
            return "ISR"
        if self.l10n_mx_tax_type == "ieps":
            return "IEPS"
        if "ISR" in self.name:
            return "ISR"
        if "IEPS" in self.name:
            return "IEPS"
        return "IVA"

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
