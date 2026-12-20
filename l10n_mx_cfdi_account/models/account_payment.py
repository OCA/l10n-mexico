import functools
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from satcfdi.create.cfd import pago20
from satcfdi.create.compute import make_pago_totales

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import json_float_round

from odoo.addons.l10n_mx_cfdi.services import cfdi_builder

# A CFDI of type P has a single zero-amount concept plus the pagos complement.
PAYMENT_CONCEPT = {
    "ProductCode": "84111506",
    "UnitCode": "ACT",
    "Description": "Pago",
    "Quantity": 1,
    "UnitPrice": 0,
    "Subtotal": 0,
    "Total": 0,
    "TaxObject": "01",
}


class AccountPayment(models.Model):
    _inherit = "account.payment"

    cfdi_document_id = fields.Many2one(
        "l10n_mx_cfdi.document",
        string="CFDI",
        readonly=True,
        copy=False,
        compute="_compute_cfdi_document_id",
        store=True,
    )
    cfdi_document_state = fields.Selection(
        string="CFDI Status", readonly=True, related="cfdi_document_id.state"
    )

    related_cert_ids = fields.Many2many(
        "l10n_mx_cfdi.document", string="Documentos", readonly=True, copy=False
    )
    cfdi_use_id = fields.Many2one("l10n_mx_catalogs.c_uso_cfdi", string="Uso de CFDI")
    payment_form_id = fields.Many2one(
        "l10n_mx_catalogs.c_forma_pago", string="Forma de pago"
    )
    l10n_mx_cfdi_auto = fields.Boolean(
        string="CFDI Automatico", related="company_id.l10n_mx_cfdi_auto", readonly=True
    )

    l10n_mx_cfdi_enabled = fields.Boolean(
        string="CFDI Habilitado",
        related="company_id.l10n_mx_cfdi_enabled",
        readonly=True,
    )

    @api.depends("related_cert_ids")
    def _compute_cfdi_document_id(self):
        for payment in self:
            payment.cfdi_document_id = False
            payment.cfdi_document_id = payment.related_cert_ids.filtered(
                lambda x: x.type == "P" and x.state == "published"
            )

    def action_generate_cfdi(self):
        self.ensure_one()

        if self.cfdi_document_id:
            raise ValidationError(self.env._("The payment already has a related CFDI."))

        if not self.is_reconciled:
            raise ValidationError(self.env._("The payment is not fully reconciled."))

        if self.payment_type == "inbound":
            self.create_payment_cfdi()

    def create_payment_cfdi(self):
        """Create payment-type ('P') CFDI matching invoice payments if needed."""

        self.ensure_one()

        if self.payment_type != "inbound":
            raise ValidationError(self.env._("You can only create customer payments."))

        if not self.is_reconciled:
            raise ValidationError(self.env._("The payment is not fully reconciled."))

        payment_complement = self.prepare_payment_cfdi()

        issuer = self.reconciled_invoice_ids.issuer_id
        issuer.ensure_one()

        receiver = self.reconciled_invoice_ids.receiver_id
        if not receiver:
            receiver = self.reconciled_invoice_ids.related_cert_ids.filtered_domain(
                [("type", "=", "I"), ("state", "=", "published")]
            ).mapped("receiver_id")[0]

        receiver.ensure_one()

        payment_cfdi = self.env["l10n_mx_cfdi.document"].create(
            {
                "type": "P",
                "issuer_id": issuer.id,
                "receiver_id": receiver.id,
                "related_payment_id": self.id,
            }
        )

        self.cfdi_use_id = self.env.ref("l10n_mx_catalogs.c_uso_cfdi_CP01").id

        try:
            fecha = self.move_id._format_cfdi_date_str(self.date)
            cfdi = self._l10n_mx_cfdi_payment_comprobante(
                issuer,
                receiver,
                payment_complement,
                fecha,
                payment_cfdi.serie,
                payment_cfdi.folio,
            )

            payment_cfdi.publish(cfdi)
        except Exception:
            payment_cfdi.unlink()
            raise
        # Stamped: from here on nothing may drop the document.
        self.update(
            {
                "related_cert_ids": [(4, payment_cfdi.id)],
                "cfdi_document_id": payment_cfdi.id,
            }
        )
        steps = [functools.partial(self._l10n_mx_cfdi_link_to_invoices, payment_cfdi)]
        if self.move_id:
            steps.append(
                functools.partial(
                    self.move_id._l10n_mx_cfdi_post_document_attachments, payment_cfdi
                )
            )
        payment_cfdi._l10n_mx_cfdi_after_stamp(self, steps)

    def _l10n_mx_cfdi_link_to_invoices(self, payment_cfdi):
        for invoice in self.reconciled_invoice_ids:
            invoice.related_cert_ids |= payment_cfdi

    def prepare_payment_cfdi(self):
        self.ensure_one()

        related_documents = []

        for invoice in self.reconciled_invoice_ids:
            if not invoice.cfdi_document_id:
                raise ValidationError(
                    self.env._(
                        "Error al emitir CFDI tipo Comprobante de Pago. "
                        "La factura %s no tiene CFDI",
                        invoice.name,
                    )
                )

            existent_invoice_cfdi = invoice.related_cert_ids.filtered_domain(
                [("type", "=", "I"), ("state", "=", "published")]
            )
            existent_invoice_cfdi.ensure_one()

            existent_payments_cfdi = invoice.related_cert_ids.filtered_domain(
                [("type", "=", "P"), ("state", "=", "published")]
            )

            previous_balance, amount_paid = self._cfdi_docto_imp_amounts(invoice)

            objeto_imp, impuestos_dr = self._l10n_mx_cfdi_impuestos_dr(
                amount_paid, invoice, previous_balance
            )

            equivalencia = self._cfdi_docto_equivalencia_dr(invoice)

            docto = pago20.DoctoRelacionado(
                id_documento=existent_invoice_cfdi.uuid,
                moneda_dr=invoice.currency_id.name,
                num_parcialidad=len(existent_payments_cfdi) + 1,
                imp_saldo_ant=self._cfdi_amount(previous_balance, invoice.currency_id),
                imp_pagado=self._cfdi_amount(amount_paid, invoice.currency_id),
                objeto_imp_dr=objeto_imp,
                serie=existent_invoice_cfdi.serie or None,
                folio=existent_invoice_cfdi.folio or None,
                equivalencia_dr=equivalencia,
                impuestos_dr=impuestos_dr,
            )
            # Facturama Multiemisor expects MetodoDePagoDR (PUE/PPD) on each
            # related document; defaulting to PPD mismatches paid PUE invoices.
            metodo_dr = (
                invoice.payment_method_id.code if invoice.payment_method_id else None
            )
            if not metodo_dr and existent_invoice_cfdi.related_invoice_id:
                related_invoice = existent_invoice_cfdi.related_invoice_id
                if related_invoice.payment_method_id:
                    metodo_dr = related_invoice.payment_method_id.code
            if metodo_dr:
                docto["MetodoDePagoDR"] = metodo_dr
            related_documents.append(docto)

        payment_date = self.move_id._format_cfdi_date_str(self.date)
        if isinstance(payment_date, str):
            # CFDI dates are naive local times, as the SAT defines them
            payment_date = datetime.strptime(  # noqa: DTZ007
                payment_date, "%Y-%m-%dT%H:%M:%S"
            )

        forma_pago = self._cfdi_payment_form_code()
        # Monto is recomputed by satcfdi Pagos as sum(ImpPagado/EquivalenciaDR);
        # pass the payment amount as a seed for same-currency consistency.
        pago = pago20.Pago(
            fecha_pago=payment_date,
            forma_de_pago_p=forma_pago,
            moneda_p=self.currency_id.name,
            monto=self._cfdi_amount(self.amount, self.currency_id),
            # satcfdi make_pago_totales does monto * TipoCambioP; None is stored
            # when omitted incorrectly, so always pass 1 for MXN.
            tipo_cambio_p=self._cfdi_tipo_cambio_p(),
            docto_relacionado=related_documents,
        )
        pagos = pago20.Pagos(pago=[pago])
        self._cfdi_align_pago_monto(pagos)
        # satcfdi computes Totales in Pagos() (before the alignment above) and
        # multiplies by TipoCambioP without rounding: recompute them in MXN
        # with 2 decimals.
        pagos["Totales"] = self._l10n_mx_cfdi_pagos_totales(pagos)
        return pagos

    @api.model
    def _l10n_mx_cfdi_impuestos_dr(self, amount_paid, invoice, previous_balance):
        """Return ``(ObjetoImpDR, ImpuestosDR)`` of ``amount_paid`` of ``invoice``."""
        tax_data = self._compute_taxes(amount_paid, invoice, previous_balance)
        if not tax_data:
            return "01", None
        traslados = []
        retenciones = []
        for tax in tax_data:
            factor_type = tax.get("FactorType") or "Tasa"
            payload = {
                "base_dr": self._cfdi_amount(tax["Base"], invoice.currency_id),
                "impuesto_dr": cfdi_builder.tax_code_from_name(tax["Name"]),
                "tipo_factor_dr": factor_type,
            }
            # An exempt tax has neither rate nor amount.
            if factor_type != "Exento":
                payload["tasa_o_cuota_dr"] = cfdi_builder._dec_tasa(tax["Rate"])
                payload["importe_dr"] = self._cfdi_amount(
                    tax["Total"], invoice.currency_id
                )
            if tax["IsRetention"]:
                retenciones.append(pago20.RetencionDR(**payload))
            else:
                traslados.append(pago20.TrasladoDR(**payload))
        return "02", pago20.ImpuestosDR(
            traslados_dr=traslados or None,
            retenciones_dr=retenciones or None,
        )

    @api.model
    def _l10n_mx_cfdi_pagos_totales(self, pagos):
        """Totales of ``pagos``, in MXN with 2 decimals.

        satcfdi computes them in Pagos() and multiplies by TipoCambioP without
        rounding.
        """
        return {
            key: value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if isinstance(value, Decimal)
            else value
            for key, value in make_pago_totales(pagos["Pago"]).items()
        }

    @api.model
    def _l10n_mx_cfdi_payment_comprobante(
        self, issuer, receiver, pagos, fecha, serie, folio
    ):
        """Comprobante of type P with the ``pagos`` complement.

        To the generic RFC (XAXX010101000) it has no InformacionGlobal, which
        belongs to the global Ingreso CFDI: Finkok rejects it elsewhere
        (CFDI40130), and the payment complements to the generic RFC it has
        stamped have none.
        """
        receiver_data = {
            "Name": receiver.name,
            "Rfc": receiver.vat,
            "CfdiUse": self.env.ref("l10n_mx_catalogs.c_uso_cfdi_CP01").code,
            "FiscalRegime": receiver.tax_regime.code,
            "TaxZipCode": receiver.zip,
        }
        if receiver.vat == "XAXX010101000":
            receiver_data["TaxZipCode"] = issuer.zip
            receiver_data["FiscalRegime"] = "616"
        # Keep Exportacion=01 (CFDI 4.0 / Facturama Multiemisor). Stripping
        # it made Multiemisor return ASP.NET "La solicitud no es válida."
        return cfdi_builder.build_comprobante(
            issuer=issuer,
            receiver=receiver_data,
            conceptos=[dict(PAYMENT_CONCEPT)],
            tipo_de_comprobante="P",
            lugar_expedicion=issuer.zip,
            moneda="XXX",
            # Serie and Folio are optional; a document without them (e.g. a
            # compensation) must omit them: satcfdi cannot write False.
            serie=serie or None,
            folio=folio or None,
            fecha=fecha,
            complemento=pagos,
            exportacion="01",
        )

    @api.model
    def _cfdi_amount(self, amount, currency):
        """Return ``amount`` as a Decimal with the decimals of ``currency``.

        ``Decimal(str(500.0))`` keeps a single decimal ("500.0") and satcfdi
        carries that exponent into BaseP/ImporteP and Totales; PACs such as
        Finkok reject it (CRPER654: amounts must have the decimals supported
        by the currency).
        """
        return Decimal(str(amount)).quantize(
            Decimal(1).scaleb(-currency.decimal_places), rounding=ROUND_HALF_UP
        )

    def _cfdi_docto_imp_amounts(self, invoice):
        """Return ``(ImpSaldoAnt, ImpPagado)`` in invoice (MonedaDR) currency.

        ``account.partial.reconcile.amount`` is company currency; ImpPagado must
        use the debit/invoice currency amount so sum(ImpPagado/EquivalenciaDR)
        matches Monto (payment currency) within SAT/Facturama limits.
        """
        self.ensure_one()
        amount_paid = 0.0
        previous_balance = invoice.amount_residual
        for partial in invoice.line_ids.matched_credit_ids:
            if partial.credit_move_id.move_id != self.move_id:
                continue
            # Prefer invoice-currency amount; fall back to company amount.
            paid = partial.debit_amount_currency or partial.amount
            amount_paid += paid
            previous_balance += paid
        return (
            json_float_round(previous_balance, 2),
            json_float_round(amount_paid, 2),
        )

    def _cfdi_align_pago_monto(self, pagos):
        """Ensure Pago.Monto matches payment amount when currencies align.

        satcfdi overwrites Monto from ImpPagado/EquivalenciaDR. When the
        payment and all related documents share a currency, force Monto to the
        registered payment amount (2 dp) and scale the single ImpPagado if the
        reconcile residual drifted by a cent.
        """
        self.ensure_one()
        pago_nodes = pagos.get("Pago") or []
        if not pago_nodes:
            return
        pago = pago_nodes[0]
        payment_amount = self._cfdi_amount(self.amount, self.currency_id)
        doctos = list(pago.get("DoctoRelacionado") or [])
        if not doctos:
            return
        same_currency = all(
            str(d.get("MonedaDR") or self.currency_id.name) == self.currency_id.name
            for d in doctos
        )
        if not same_currency:
            return
        paid_sum = sum(Decimal(str(d.get("ImpPagado") or 0)) for d in doctos)
        if paid_sum == payment_amount:
            pago["Monto"] = payment_amount
            return
        if len(doctos) == 1 and paid_sum:
            # Absorb 1-cent reconcile drift into ImpPagado / balances.
            docto = doctos[0]
            delta = payment_amount - Decimal(str(docto.get("ImpPagado") or 0))
            docto["ImpPagado"] = payment_amount
            if docto.get("ImpSaldoAnt") is not None:
                docto["ImpSaldoAnt"] = Decimal(str(docto["ImpSaldoAnt"])) + delta
            if docto.get("ImpSaldoInsoluto") is not None:
                docto["ImpSaldoInsoluto"] = (
                    Decimal(str(docto["ImpSaldoAnt"])) - payment_amount
                )
        pago["Monto"] = payment_amount

    def _cfdi_payment_form_code(self):
        """SAT FormaDePagoP from the payment (not the journal entry).

        ``account.payment.register`` stores ``payment_form_id`` on the payment.
        The related ``move_id`` often has no Forma de pago, which previously
        sent ``PaymentForm: "False"`` to Facturama ("Forma de pago inválida").
        """
        self.ensure_one()
        form = self.payment_form_id or self.move_id.payment_form_id
        if not form:
            invoices = self.reconciled_invoice_ids
            form = invoices[:1].payment_form_id if invoices else form
        code = form.code if form else False
        if not code:
            raise ValidationError(
                self.env._(
                    "Payment form (Forma de pago) is required to generate a "
                    "payment CFDI (complemento de pago)."
                )
            )
        return code

    def _cfdi_tipo_cambio_p(self):
        """MXN pesos per 1 unit of payment currency (TipoCambioP)."""
        self.ensure_one()
        if self.currency_id.name == "MXN":
            return Decimal(1)
        return Decimal(
            str(
                self.currency_id._convert(
                    1.0,
                    self.company_id.currency_id,
                    self.company_id,
                    self.date,
                )
                or 1.0
            )
        )

    def _cfdi_docto_equivalencia_dr(self, invoice):
        """Units of document currency per 1 unit of payment currency."""
        self.ensure_one()
        if invoice.currency_id == self.currency_id:
            return Decimal(1)
        rate = (
            self.currency_id._convert(
                1.0,
                invoice.currency_id,
                self.company_id,
                self.date,
            )
            or 1.0
        )
        # SAT allows up to 10 decimal places for EquivalenciaDR.
        return Decimal(str(rate)).quantize(Decimal("0.0000000001"))

    def _compute_taxes(self, amount_paid, invoice, previous_balance=None):
        """Taxes of ``amount_paid``, in proportion to the taxes of the invoice.

        The taxes are those of the CFDI concepts of the invoice, grouped by
        tax, factor type and rate. So each rate keeps its own base when an
        invoice mixes them, and exempt taxes, which have no tax line in Odoo,
        are included. As satcfdi does for partial payments, each amount is the
        rounded share paid so far minus the rounded share paid before, so the
        payments of an invoice add up to its taxes.

        ``previous_balance`` is the balance before this payment (ImpSaldoAnt);
        by default, nothing was paid before.
        """
        currency = invoice.currency_id
        total = Decimal(str(invoice.amount_total))
        if not total:
            return []
        if previous_balance is None:
            previous_balance = invoice.amount_total
        paid_before = total - Decimal(str(previous_balance))
        share_before = paid_before / total
        share_after = (paid_before + Decimal(str(amount_paid))) / total

        groups = {}
        for item in invoice.gather_invoice_cfdi_items_data():
            for tax in item.get("Taxes", []):
                key = (tax["Name"], tax["IsRetention"], tax["FactorType"], tax["Rate"])
                group = groups.setdefault(
                    key, dict(tax, Base=Decimal(0), Total=Decimal(0))
                )
                group["Base"] += Decimal(str(tax["Base"]))
                group["Total"] += Decimal(str(tax["Total"]))

        def share(amount):
            return self._cfdi_amount(
                amount * share_after, currency
            ) - self._cfdi_amount(amount * share_before, currency)

        return [
            dict(
                group,
                Base=float(share(group["Base"])),
                Total=float(share(group["Total"])),
            )
            for group in groups.values()
        ]

    def cancel_payment_cfdi(self):
        self.ensure_one()

        for cfdi in self.related_cert_ids:
            if cfdi.state == "published":
                cfdi.cancel("02")
