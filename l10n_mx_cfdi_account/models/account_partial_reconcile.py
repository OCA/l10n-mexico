import functools
from datetime import datetime
from decimal import Decimal

from satcfdi.create.cfd import pago20

from odoo import api, models
from odoo.exceptions import UserError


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

        res._l10n_mx_cfdi_stamp_compensations()
        return res

    def unlink(self):
        """Cancel related Payments CFDI if any.

        The CFDI of a credit note is not cancelled: removing where its balance
        was applied does not change the credit note. The payment complement
        stamped from this reconciliation (a compensation or a bank statement
        line) is cancelled, with reason 02.
        """

        move_line_ids = self.debit_move_id | self.credit_move_id
        reconcile_cfdis = self._l10n_mx_cfdi_payment_cfdi_documents()
        res = super().unlink()
        for cfdi in reconcile_cfdis:
            cfdi.cancel("02")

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

    def _l10n_mx_cfdi_payment_cfdi_documents(self):
        """Published payment complements stamped from these reconciliations."""
        if not self:
            return self.env["l10n_mx_cfdi.document"]
        return self.env["l10n_mx_cfdi.document"].search(
            [
                ("related_partial_reconcile_id", "in", self.ids),
                ("type", "=", "P"),
                ("state", "=", "published"),
            ]
        )

    def _l10n_mx_cfdi_stamp_compensations(self):
        """Stamp a compensation when a credit note's balance pays a PPD invoice.

        The balance of a credit note applied to another invoice is a payment
        of that invoice, with SAT payment form 17 (compensation), dated when it
        is applied. Applied to an invoice its CFDI is related to, it is not:
        the credit note already lowers that invoice, whether it reverses it or
        was related to it by hand or by the reconciliation.
        """
        for partial in self:
            invoice = partial.debit_move_id.move_id
            refund = partial.credit_move_id.move_id
            if (
                refund.move_type == "out_refund"
                and invoice.move_type == "out_invoice"
                and not refund._l10n_mx_cfdi_refund_lowers(invoice)
                and invoice.l10n_mx_cfdi_auto
                and invoice.cfdi_required
                and invoice.payment_method_id.code == "PPD"
                and invoice.cfdi_document_id
                and refund._l10n_mx_cfdi_published_refund_cfdi()
            ):
                invoice._l10n_mx_cfdi_create_compensation_cfdi(partial)

    @api.model
    def _l10n_mx_cfdi_rate(self, from_currency, to_currency, company, date, digits):
        """One unit of ``from_currency`` in ``to_currency``, with ``digits`` decimals.

        ``_convert()`` rounds to the decimals of the target currency by default:
        at 18.2345 MXN per USD, 1 MXN in USD gave 0.05 instead of 0.0548410979.
        EquivalenciaDR takes up to 10 decimals and TipoCambioP up to 6.
        """
        rate = from_currency._convert(1.0, to_currency, company, date, round=False)
        return Decimal(str(rate or 1.0)).quantize(Decimal(1).scaleb(-digits))

    def _l10n_mx_cfdi_create_payment_cfdi(self, payment_form, payment_date):
        """Stamp the payment complement of the invoice this reconciliation pays.

        For payments without an ``account.payment``: the balance of a credit
        note applied to another invoice, or a bank statement line, such as the
        cash of a point of sale. The payment is the credit side: its amount and
        currency; the invoice, a stamped PPD customer invoice, the debit side.

        :param payment_form: SAT payment form code (FormaDePagoP), e.g. "17"
        :param payment_date: date of the payment (FechaPago)
        :return: the ``l10n_mx_cfdi.document`` of type P
        """
        self.ensure_one()
        existing = self._l10n_mx_cfdi_payment_cfdi_documents()
        if existing:
            return existing
        invoice = self.debit_move_id.move_id
        invoice_cfdi = invoice.related_cert_ids.filtered_domain(
            [("type", "=", "I"), ("state", "=", "published")]
        )[:1]
        if (
            invoice.move_type != "out_invoice"
            or invoice.payment_method_id.code != "PPD"
            or not invoice_cfdi
        ):
            raise UserError(
                self.env._(
                    "A payment complement can only be stamped for a stamped PPD "
                    "customer invoice."
                )
            )
        Payment = self.env["account.payment"]
        currency = self.credit_currency_id
        amount = self.credit_amount_currency
        amount_paid = self.debit_amount_currency
        # The balance before this payment: the earlier ones are already paid.
        earlier = invoice.line_ids.matched_credit_ids.filtered(lambda p: p.id < self.id)
        previous_balance = invoice.amount_total - sum(
            earlier.mapped("debit_amount_currency")
        )
        objeto_imp, impuestos_dr = Payment._l10n_mx_cfdi_impuestos_dr(
            amount_paid, invoice
        )
        company = invoice.company_id
        if invoice.currency_id == currency:
            equivalencia = Decimal(1)
        else:
            equivalencia = self._l10n_mx_cfdi_rate(
                currency, invoice.currency_id, company, payment_date, 10
            )
        payments_cfdi = invoice.related_cert_ids.filtered_domain(
            [("type", "=", "P"), ("state", "=", "published")]
        )
        docto = pago20.DoctoRelacionado(
            id_documento=invoice_cfdi.uuid,
            moneda_dr=invoice.currency_id.name,
            num_parcialidad=len(payments_cfdi) + 1,
            imp_saldo_ant=Payment._cfdi_amount(previous_balance, invoice.currency_id),
            imp_pagado=Payment._cfdi_amount(amount_paid, invoice.currency_id),
            objeto_imp_dr=objeto_imp,
            serie=invoice_cfdi.serie or None,
            folio=invoice_cfdi.folio or None,
            equivalencia_dr=equivalencia,
            impuestos_dr=impuestos_dr,
        )
        docto["MetodoDePagoDR"] = invoice.payment_method_id.code
        fecha = invoice._format_cfdi_date_str(payment_date)
        if currency.name == "MXN":
            tipo_cambio = Decimal(1)
        else:
            tipo_cambio = self._l10n_mx_cfdi_rate(
                currency, company.currency_id, company, payment_date, 6
            )
        monto = Payment._cfdi_amount(amount, currency)
        pago = pago20.Pago(
            # CFDI dates are naive local times, as the SAT defines them
            fecha_pago=datetime.strptime(fecha, "%Y-%m-%dT%H:%M:%S"),  # noqa: DTZ007
            forma_de_pago_p=getattr(payment_form, "code", payment_form),
            moneda_p=currency.name,
            monto=monto,
            tipo_cambio_p=tipo_cambio,
            docto_relacionado=[docto],
        )
        pagos = pago20.Pagos(pago=[pago])
        if invoice.currency_id == currency:
            # satcfdi recomputes Monto from ImpPagado/EquivalenciaDR.
            pagos["Pago"][0]["Monto"] = monto
        pagos["Totales"] = Payment._l10n_mx_cfdi_pagos_totales(pagos)

        issuer = invoice.issuer_id
        receiver = invoice.receiver_id or invoice.partner_id
        document = self.env["l10n_mx_cfdi.document"].create(
            {
                "type": "P",
                "issuer_id": issuer.id,
                "receiver_id": receiver.id,
                "related_partial_reconcile_id": self.id,
            }
        )
        try:
            document.publish(
                Payment._l10n_mx_cfdi_payment_comprobante(
                    issuer, receiver, pagos, fecha, document.serie, document.folio
                )
            )
        except Exception:
            document.unlink()
            raise
        # Stamped: from here on nothing may drop the document.
        invoice.related_cert_ids |= document
        document._l10n_mx_cfdi_after_stamp(
            invoice,
            [
                functools.partial(
                    invoice._l10n_mx_cfdi_post_document_attachments, document
                )
            ],
        )
        return document
