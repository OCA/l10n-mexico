import functools
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from satcfdi.create.cfd import pago20
from satcfdi.create.compute import make_impuestos_p

from odoo import api, fields, models
from odoo.exceptions import UserError

# Partials of the reconciliation in progress, in the data of the transaction.
RECONCILING = "l10n_mx_cfdi_account.reconciling"


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    def create(self, vals_list):
        """Create Payments and Credit Note CFDI if required.

        Automatic stamping is the setting of the company of each reconciled
        move, not of the user's active company: a user working with several
        companies reconciles moves of a company other than the active one.
        """

        partials = super().create(vals_list)
        reconciling = self.env.cr.precommit.data.get(RECONCILING)
        if reconciling is None:
            partials._l10n_mx_cfdi_stamp_reconciled()
        else:
            # Stamped when the reconciliation ends, see _reconcile_plan().
            reconciling.extend(partials.ids)
        return partials

    def _l10n_mx_cfdi_stamp_reconciled(self):
        """Stamp the CFDIs these reconciliations require."""
        move_line_ids = self.debit_move_id | self.credit_move_id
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

        self._l10n_mx_cfdi_stamp_compensations()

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
                if not partial._l10n_mx_cfdi_applied_at_rate_of(
                    fields.Date.context_today(partial)
                ):
                    invoice.message_post(
                        body=self.env._(
                            "The compensation of %(refund)s was not stamped: the "
                            "credit note and the invoice are in different "
                            "currencies and it was not applied with the exchange "
                            "rate of today. Apply it from the outstanding credits "
                            "of the invoice.",
                            refund=refund.display_name,
                        )
                    )
                    continue
                invoice._l10n_mx_cfdi_create_compensation_cfdi(partial)

    def _l10n_mx_cfdi_applied(self):
        """``(paid, received)``: what this partial pays of the invoice and takes
        of the payment, each one in its own currency.

        When only one of them is in the company currency, its amount here is
        what the other one was booked at, and Odoo books the rest apart, as an
        exchange difference. E.g. in a company in MXN, an invoice of USD 116
        booked at 18 and paid with MXN 2,320, at 20: the partial has MXN 2,088
        and the exchange difference the other MXN 232, but 2,320 were received.
        """
        self.ensure_one()
        amounts = {
            "debit": Decimal(str(self.debit_amount_currency)),
            "credit": Decimal(str(self.credit_amount_currency)),
        }
        in_company_currency = [
            side
            for side in amounts
            if self[f"{side}_currency_id"] == self.company_currency_id
        ]
        if len(in_company_currency) == 1:
            side = in_company_currency[0]
            amounts[side] += self._l10n_mx_cfdi_exchange_difference(side)
        return amounts["debit"], amounts["credit"]

    def _l10n_mx_cfdi_exchange_difference(self, side):
        """What the exchange difference of this partial takes of the ``side``
        line, "debit" or "credit", which is in the company currency."""
        self.ensure_one()
        other_side = "credit" if side == "debit" else "debit"
        partials = self[f"{side}_move_id"][f"matched_{other_side}_ids"].filtered(
            lambda partial: (
                partial[f"{other_side}_move_id"].move_id == self.exchange_move_id
            )
        )
        return sum(
            (Decimal(str(partial[f"{side}_amount_currency"])) for partial in partials),
            Decimal(0),
        )

    def _l10n_mx_cfdi_applied_at_rate_of(self, date):
        """Whether the payment was applied with the exchange rate of ``date``.

        A payment complement uses the rate of the day of the payment
        (TipoCambioP: "a la fecha en que se recibió el pago") and says what
        was applied: ImpPagado = Monto x EquivalenciaDR. When the currencies
        are different, both only agree if the reconciliation used that rate.
        """
        self.ensure_one()
        invoice_currency = self.debit_currency_id
        currency = self.credit_currency_id
        if invoice_currency == currency:
            return True
        company = self.debit_move_id.move_id.company_id
        rate = self._l10n_mx_cfdi_rate(currency, invoice_currency, company, date, 10)
        paid, received = self._l10n_mx_cfdi_applied()
        # Rounding is not another rate. What is applied is rounded to cents, and
        # so were the taxes of the document in a foreign currency when it was
        # booked: 1160 / 18 is 64.44, but 64.44 x 18 is 1159.92.
        cent = Decimal(str(currency.rounding))
        invoice_cent = Decimal(str(invoice_currency.rounding))
        return abs(received * rate - paid) <= cent * rate + invoice_cent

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
        if not self._l10n_mx_cfdi_applied_at_rate_of(payment_date):
            raise UserError(
                self.env._(
                    "The payment was not applied with the exchange rate of "
                    "%(date)s, so its complement would not match what was paid.",
                    date=payment_date,
                )
            )
        Payment = self.env["account.payment"]
        currency = self.credit_currency_id
        paid, received = self._l10n_mx_cfdi_applied()
        amount, amount_paid = float(received), float(paid)
        # The balance before this payment: the earlier ones are already paid.
        partials = invoice.line_ids.matched_credit_ids
        earlier = partials.filtered(
            lambda partial: (
                partial.id < self.id
                and partial.credit_move_id.move_id not in partials.exchange_move_id
            )
        )
        previous_balance = invoice.amount_total - float(
            sum(partial._l10n_mx_cfdi_applied()[0] for partial in earlier)
        )
        objeto_imp, impuestos_dr = Payment._l10n_mx_cfdi_impuestos_dr(
            amount_paid, invoice
        )
        company = invoice.company_id
        if invoice.currency_id == currency:
            equivalencia = Decimal(1)
        else:
            # What the reconciliation applied: ImpPagado = Monto x EquivalenciaDR.
            equivalencia = (paid / received).quantize(
                Decimal("0.0000000001"), rounding=ROUND_HALF_UP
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
        mxn = self.env.ref("base.MXN")
        if currency == mxn:
            tipo_cambio = Decimal(1)
        else:
            tipo_cambio = self._l10n_mx_cfdi_rate(
                currency, mxn, company, payment_date, 6
            )
        monto = Payment._cfdi_amount(amount, currency)
        pago = pago20.Pago(
            # CFDI dates are naive local times, as the SAT defines them
            fecha_pago=datetime.strptime(fecha, "%Y-%m-%dT%H:%M:%S"),
            forma_de_pago_p=getattr(payment_form, "code", payment_form),
            moneda_p=currency.name,
            monto=monto,
            tipo_cambio_p=tipo_cambio,
            docto_relacionado=[docto],
        )
        pagos = pago20.Pagos(pago=[pago])
        if invoice.currency_id != currency:
            self._l10n_mx_cfdi_convert_impuestos_p(pagos["Pago"][0])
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

    @api.model
    def _l10n_mx_cfdi_convert_impuestos_p(self, pago):
        """ImpuestosP of ``pago`` in the payment currency.

        satcfdi adds up the ImpuestosDR, which are in the currency of each
        document, without converting them.

        BaseP and ImporteP carry 6 decimals, not those of the currency: the PAC
        divides by EquivalenciaDR again and rejects any other rounding
        (CRP20268 and CRP20274).
        """
        converted = []
        for docto in pago.get("DoctoRelacionado") or []:
            rate = docto.get("EquivalenciaDR") or Decimal(1)
            taxes = {}
            for key, nodes in (docto.get("ImpuestosDR") or {}).items():
                taxes[key] = [
                    {
                        **node,
                        **{
                            field: node[field] / rate
                            for field in ("BaseDR", "ImporteDR")
                            if node.get(field) is not None
                        },
                    }
                    for node in nodes or []
                ]
            converted.append({"ImpuestosDR": taxes})
        impuestos_p = make_impuestos_p(converted)
        for nodes in (impuestos_p or {}).values():
            for node in nodes:
                for field in ("BaseP", "ImporteP"):
                    if node.get(field) is not None:
                        node[field] = node[field].quantize(
                            Decimal("0.000001"), rounding=ROUND_HALF_UP
                        )
        pago["ImpuestosP"] = impuestos_p
