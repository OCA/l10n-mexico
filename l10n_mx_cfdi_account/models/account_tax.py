from odoo import models

# SAT taxes of the tax types of the Mexican chart of accounts (l10n_mx)
SAT_TAX_CODES = {"isr": "ISR", "iva": "IVA", "ieps": "IEPS"}


class AccountTax(models.Model):
    _inherit = "account.tax"

    def extract_l10n_mx_tax_code(self):
        """SAT tax of this tax: ISR, IEPS or IVA.

        The name decides first, as before. Otherwise the SAT tax type of the
        Mexican chart of accounts does: its ISR withholding is named "1.25% WH".
        """
        self.ensure_one()
        if "ISR" in self.name:
            return "ISR"
        elif "IEPS" in self.name:
            return "IEPS"
        return SAT_TAX_CODES.get(self.l10n_mx_tax_type, "IVA")

    def extract_is_retention(self):
        """Withholdings have a negative amount, as in the Mexican chart of
        accounts. Older setups marked them with "RET" in the name."""
        self.ensure_one()
        return self.amount < 0 or "RET" in self.name
