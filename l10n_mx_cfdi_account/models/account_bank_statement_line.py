from odoo import models


class AccountBankStatementLine(models.Model):
    _inherit = "account.bank.statement.line"

    def _l10n_mx_cfdi_create_payment_cfdi(self, payment_form):
        """Stamp the payment complements of the PPD invoices these lines pay.

        For payments registered as a bank statement line instead of an
        ``account.payment``, such as the cash of a point of sale: one complement
        per invoice paid, with the date and amount of the line and the given SAT
        payment form (e.g. "01" for cash). Removing the reconciliation cancels
        it.

        :param payment_form: SAT payment form code or ``l10n_mx_catalogs.c_forma_pago``
        :return: the ``l10n_mx_cfdi.document`` records stamped
        """
        documents = self.env["l10n_mx_cfdi.document"]
        for line in self:
            partials = line.move_id.line_ids.matched_debit_ids.filtered(
                lambda p: (
                    p.debit_move_id.move_id.move_type == "out_invoice"
                    and p.debit_move_id.move_id.payment_method_id.code == "PPD"
                    and p.debit_move_id.move_id.cfdi_document_id
                )
            )
            for partial in partials:
                documents |= partial._l10n_mx_cfdi_create_payment_cfdi(
                    payment_form, line.date
                )
        return documents
