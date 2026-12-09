from odoo import fields, models
from odoo.exceptions import UserError


class AccountPaymentRegister(models.TransientModel):
    _inherit = "account.payment.register"

    # Not required: payments without a CFDI (vendor bills, other countries) need
    # no Forma de pago; _create_payments requires it for PPD invoices
    payment_form_id = fields.Many2one(
        "l10n_mx_catalogs.c_forma_pago", string="Forma de Pago"
    )

    def _init_payments(self, to_process, edit_mode=False):
        """
        Add payment for id to payments creation data
        """
        for entry in to_process:
            entry["create_vals"].update(
                {
                    "payment_form_id": self.payment_form_id.id,
                }
            )

        return super()._init_payments(to_process, edit_mode)

    def _create_payments(self):
        # The payment CFDI (REP) of a PPD invoice needs the actual Forma de pago:
        # the invoice's one is 99 (Por definir), which the SAT rejects in a REP
        if not self.payment_form_id and any(
            invoice.move_type == "out_invoice"
            and invoice.cfdi_required
            and invoice.payment_method_id.code == "PPD"
            for invoice in self.line_ids.move_id
        ):
            raise UserError(
                self.env._(
                    "Set the Forma de pago: the payment of a PPD invoice "
                    "needs it for its payment CFDI."
                )
            )
        # Prevent partial payments on invoices with cfdi and payment
        # method different of 'PPD'
        if self.payment_difference > 0:
            related_invoices = self.line_ids.move_id
            if any(
                invoice.cfdi_required and invoice.payment_method_id.code != "PPD"
                for invoice in related_invoices
            ):
                raise UserError(
                    self.env._(
                        "You cannot register a partial payment against an "
                        "invoice with a CFDI and PUE as the payment method."
                    )
                )

        return super()._create_payments()
