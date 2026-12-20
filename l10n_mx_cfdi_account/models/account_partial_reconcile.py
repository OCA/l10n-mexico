from odoo import models


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    def create(self, vals_list):
        """Create Payments and Credit Note CFDI if required.

        Automatic stamping is the setting of the company of each reconciled
        move, not of the user's active company: a user working with several
        companies reconciles moves of a company other than the active one.
        """

        res = super().create(vals_list)

        move_line_ids = res.debit_move_id | res.credit_move_id
        for move in move_line_ids.move_id:
            if not move.company_id.l10n_mx_cfdi_auto:
                continue
            if move.move_type == "entry":
                # create payment CFDI if required
                for payment in move.payment_ids:
                    payment_requires_cfdi = any(
                        invoice.cfdi_required
                        and invoice.payment_method_id.code == "PPD"
                        for invoice in payment.reconciled_invoice_ids
                    )

                    if (
                        payment.payment_type == "inbound"
                        and payment.is_reconciled
                        and payment_requires_cfdi
                    ):
                        payment.create_payment_cfdi()

            # A credit note is stamped when posted. Only one without an
            # origin (no relation set by hand nor a stamped invoice it
            # reverses) takes its related CFDIs from the reconciliations.
            if (
                move.move_type == "out_refund"
                and move.amount_residual == 0
                and move.cfdi_required
                and not move._l10n_mx_cfdi_published_refund_cfdi()
                and move._l10n_mx_cfdi_refund_stamped_on_reconcile()
            ):
                move.create_refund_cfdi()

        return res

    def unlink(self):
        """Cancel related Payments CFDI if any.

        The CFDI of a credit note is not cancelled: removing where its balance
        was applied does not change the credit note.
        """

        move_line_ids = self.debit_move_id | self.credit_move_id
        res = super().unlink()

        # Removing a reconciliation deletes its cash basis entry, so some of
        # these lines may no longer exist.
        for move in move_line_ids.exists().move_id:
            if not move.company_id.l10n_mx_cfdi_auto:
                continue
            if move.move_type == "entry":
                for payment in move.payment_ids:
                    related_cfdi = payment.related_cert_ids.filtered_domain(
                        [("type", "=", "P"), ("state", "=", "published")]
                    )
                    if related_cfdi and not payment.is_reconciled:
                        payment.cancel_payment_cfdi()

        return res
