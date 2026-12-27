from decimal import ROUND_HALF_UP, Decimal
from unittest.mock import patch

from odoo import fields

from .common import ACTIVE_CFDI_RESPONSE, CFDIAccountTestCommon


class TestAccountPartialReconcile(CFDIAccountTestCommon):
    def test_create_triggers_payment_cfdi(self):
        invoice = self._post_cfdi_invoice(
            self._create_cfdi_invoice(
                payment_method_id=self.env.ref("l10n_mx_catalogs.c_metodo_pago_PPD").id
            )
        )
        self._create_published_invoice_cfdi(invoice)
        self.company.l10n_mx_cfdi_auto = True
        with self._mock_cfdi_publish():
            self._register_invoice_payment(invoice)
        payment = self.env["account.payment"].search(
            [("reconciled_invoice_ids", "in", invoice.ids)], limit=1
        )
        self.assertTrue(payment.related_cert_ids)

    def test_create_triggers_refund_cfdi(self):
        invoice = self._post_cfdi_invoice(self._create_cfdi_invoice())
        self._create_published_invoice_cfdi(invoice)
        # Do not set reversed_entry_id: posting would auto-reconcile and skip
        # the partial.reconcile create() hook under test.
        refund = self._create_cfdi_invoice(move_type="out_refund")
        refund.action_post()
        self.company.l10n_mx_cfdi_auto = True
        with self._mock_cfdi_publish():
            (
                invoice.line_ids.filtered(
                    lambda line: line.account_id.account_type == "asset_receivable"
                )
                + refund.line_ids.filtered(
                    lambda line: line.account_id.account_type == "asset_receivable"
                )
            ).reconcile()
        self.assertTrue(
            refund.related_cert_ids.filtered_domain(
                [("type", "=", "E"), ("state", "=", "published")]
            )
        )

    def _other_company_context(self, auto):
        """Context with another company active, with automatic stamping ``auto``."""
        other = self.env["res.company"].create(
            {"name": "Otra empresa", "l10n_mx_cfdi_auto": auto}
        )
        self.env.user.company_ids |= other
        return {"allowed_company_ids": [other.id, self.company.id]}

    def _register_payment_in(self, invoice, context):
        return (
            self.env["account.payment.register"]
            .with_context(
                **context, active_model="account.move", active_ids=invoice.ids
            )
            .create(
                {
                    "amount": invoice.amount_residual,
                    "payment_form_id": self.env.ref(
                        "l10n_mx_catalogs.c_forma_pago_03"
                    ).id,
                }
            )
            ._create_payments()
        )

    def test_payment_cfdi_follows_the_payment_company(self):
        """The payment's company decides, not the user's active company."""
        invoice = self._post_cfdi_invoice(
            self._create_cfdi_invoice(
                payment_method_id=self.env.ref("l10n_mx_catalogs.c_metodo_pago_PPD").id
            )
        )
        self._create_published_invoice_cfdi(invoice)
        self.company.l10n_mx_cfdi_auto = True
        with self._mock_cfdi_publish():
            payment = self._register_payment_in(
                invoice, self._other_company_context(auto=False)
            )
        self.assertTrue(payment.related_cert_ids)

    def test_no_payment_cfdi_when_the_payment_company_does_not_stamp(self):
        invoice = self._post_cfdi_invoice(
            self._create_cfdi_invoice(
                payment_method_id=self.env.ref("l10n_mx_catalogs.c_metodo_pago_PPD").id
            )
        )
        self._create_published_invoice_cfdi(invoice)
        self.company.l10n_mx_cfdi_auto = False
        with patch.object(
            type(self.service), "create_cfdi", return_value=ACTIVE_CFDI_RESPONSE
        ) as mocked:
            payment = self._register_payment_in(
                invoice, self._other_company_context(auto=True)
            )
        mocked.assert_not_called()
        self.assertFalse(payment.related_cert_ids)

    def test_unlink_cancels_payment_cfdi_with_another_company_active(self):
        invoice = self._post_cfdi_invoice(
            self._create_cfdi_invoice(
                payment_method_id=self.env.ref("l10n_mx_catalogs.c_metodo_pago_PPD").id
            )
        )
        self._create_published_invoice_cfdi(invoice)
        payment = self._register_invoice_payment(invoice)
        document = self._create_document(
            type="P",
            state="published",
            related_payment_id=payment.id,
            receiver_id=self.customer.id,
        )
        payment.related_cert_ids = [(4, document.id)]
        self.company.l10n_mx_cfdi_auto = True
        context = self._other_company_context(auto=False)
        with patch.object(type(document), "cancel", return_value=None) as mocked:
            payment.move_id.line_ids.with_context(**context).remove_move_reconcile()
        mocked.assert_called()

    def test_unlink_cancels_payment_cfdi(self):
        invoice = self._post_cfdi_invoice(
            self._create_cfdi_invoice(
                payment_method_id=self.env.ref("l10n_mx_catalogs.c_metodo_pago_PPD").id
            )
        )
        self._create_published_invoice_cfdi(invoice)
        payment = self._register_invoice_payment(invoice)
        document = self._create_document(
            type="P",
            state="published",
            related_payment_id=payment.id,
            receiver_id=self.customer.id,
        )
        payment.related_cert_ids = [(4, document.id)]
        self.company.l10n_mx_cfdi_auto = True
        with patch.object(type(document), "cancel", return_value=None) as mocked:
            payment.move_id.line_ids.remove_move_reconcile()
        mocked.assert_called()

    def test_unlink_with_cash_basis_entry(self):
        """Unreconciling an invoice with a cash basis tax.

        Removing the reconciliation deletes its cash basis entry, whose lines
        were read afterwards and raised MissingError.
        """
        self.company.tax_exigibility = True
        if not self.company.tax_cash_basis_journal_id:
            self.company.tax_cash_basis_journal_id = self.company_data[
                "default_journal_misc"
            ]
        transition = self.env["account.account"].create(
            {
                "name": "Cash basis transition",
                "code": "209991",
                "account_type": "liability_current",
                "reconcile": True,
            }
        )
        tax = self.tax_sale_a.copy(
            {
                "name": "Cash basis tax",
                "tax_exigibility": "on_payment",
                "cash_basis_transition_account_id": transition.id,
            }
        )
        invoice = self._create_cfdi_invoice()
        invoice.invoice_line_ids.tax_ids = tax
        self._post_cfdi_invoice(invoice)
        self._register_invoice_payment(invoice)
        self.assertTrue(
            self.env["account.move"].search(
                [("tax_cash_basis_origin_move_id", "=", invoice.id)]
            )
        )
        self.company.l10n_mx_cfdi_auto = True
        invoice.line_ids.remove_move_reconcile()
        self.assertEqual(invoice.payment_state, "not_paid")

    def test_unlink_keeps_refund_cfdi(self):
        """Removing where its balance was applied does not cancel its CFDI."""
        refund = self._create_cfdi_invoice(move_type="out_refund")
        refund.action_post()
        document = self._create_document(
            type="E",
            state="published",
            related_invoice_id=refund.id,
            receiver_id=self.customer.id,
        )
        refund.related_cert_ids = [(4, document.id)]
        invoice = self._post_cfdi_invoice(self._create_cfdi_invoice())
        self._create_published_invoice_cfdi(invoice)
        payment = self._register_invoice_payment(refund)
        self.company.l10n_mx_cfdi_auto = True
        with patch.object(type(document), "cancel", return_value=None) as mocked:
            payment.move_id.line_ids.remove_move_reconcile()
        mocked.assert_not_called()
        self.assertEqual(document.state, "published")


class TestReconcilePaymentCFDI(CFDIAccountTestCommon):
    """Payment complements without an account.payment (NC-3 and POS-4)."""

    def _ppd(self):
        return {
            "payment_method_id": self.env.ref("l10n_mx_catalogs.c_metodo_pago_PPD").id
        }

    def _stamped(self, uuid, **vals):
        invoice = self._post_cfdi_invoice(self._create_cfdi_invoice(**vals))
        document = self._create_document(
            type="I",
            state="published",
            uuid=uuid,
            related_invoice_id=invoice.id,
            receiver_id=invoice.receiver_id.id,
        )
        invoice.related_cert_ids = [(4, document.id)]
        return invoice

    def _stamped_refund(self, uuid, origin=None, **vals):
        refund = self._post_cfdi_invoice(
            self._create_cfdi_invoice(move_type="out_refund", **vals)
        )
        document = self._create_document(
            type="E",
            state="published",
            uuid=uuid,
            related_invoice_id=refund.id,
            receiver_id=refund.receiver_id.id,
        )
        refund.related_cert_ids = [(4, document.id)]
        if origin:
            # As when it is stamped: its CFDI is related to the one it reverses.
            refund.reversed_entry_id = origin
            self._relate(refund, origin)
        return refund

    def _relate(self, refund, invoice):
        self.env["l10n_mx_cfdi.document_relation"].create(
            {
                "source_id": refund._l10n_mx_cfdi_published_refund_cfdi().id,
                "target_id": invoice.cfdi_document_id.id,
                "relation_type_id": self.env.ref(
                    "l10n_mx_catalogs.c_tipo_relacion_1"
                ).id,
            }
        )

    def _receivable(self, move):
        return move.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable"
        )

    def _capture(self):
        captured = []

        def _create_cfdi(cfdi, issuer=None):
            captured.append(cfdi)
            return ACTIVE_CFDI_RESPONSE

        return captured, patch.object(
            type(self.service), "create_cfdi", side_effect=_create_cfdi
        )

    def test_rate_is_not_rounded(self):
        """EquivalenciaDR and TipoCambioP keep their decimals."""
        mxn = self.env.ref("base.MXN")
        usd = self.env.ref("base.USD")

        def convert(amount, to_currency, company, date, round=True):  # noqa: A002
            return 0.05 if round else 0.0548410979

        with patch.object(type(mxn), "_convert", side_effect=convert):
            rate = self.env["account.partial.reconcile"]._l10n_mx_cfdi_rate(
                mxn, usd, self.company, fields.Date.today(), 10
            )
        self.assertEqual(rate, Decimal("0.0548410979"))

    def test_refund_balance_on_other_ppd_invoice_is_a_compensation(self):
        origin = self._stamped("aaaaaaaa-0000-0000-0000-000000000001")
        refund = self._stamped_refund("aaaaaaaa-0000-0000-0000-000000000002", origin)
        invoice = self._stamped("aaaaaaaa-0000-0000-0000-000000000003", **self._ppd())
        # Without a CFDI series, as when none is set up (the demo data has
        # some): the credit note's name is taken by its own CFDI.
        self.env["l10n_mx_cfdi.series"].sudo().search([]).active = False
        self.company.l10n_mx_cfdi_auto = True
        captured, mocked = self._capture()
        with mocked:
            (self._receivable(invoice) + self._receivable(refund)).reconcile()
        partial = self._receivable(invoice).matched_credit_ids
        complement = partial._l10n_mx_cfdi_payment_cfdi_documents()
        self.assertEqual(len(complement), 1)
        self.assertIn(complement, invoice.related_cert_ids)
        self.assertEqual(captured[-1]["TipoDeComprobante"], "P")
        # No Serie nor Folio, and the XML can be written (the PAC receives it
        # serialized).
        self.assertFalse(captured[-1].get("Serie"))
        self.assertFalse(captured[-1].get("Folio"))
        self.assertIn(b'FormaDePagoP="17"', captured[-1].xml_bytes())
        pago = captured[-1]["Complemento"]["Pago"][0]
        self.assertEqual(pago["FormaDePagoP"], "17")
        self.assertEqual(pago["MonedaP"], refund.currency_id.name)
        self.assertEqual(pago["FechaPago"].date(), fields.Date.context_today(invoice))
        docto = pago["DoctoRelacionado"][0]
        self.assertEqual(docto["IdDocumento"], "aaaaaaaa-0000-0000-0000-000000000003")
        self.assertEqual(docto["ImpPagado"], Decimal(str(invoice.amount_total)))
        self.assertEqual(docto["ImpSaldoAnt"], Decimal(str(invoice.amount_total)))
        self.assertEqual(docto["NumParcialidad"], 1)

    def test_discount_without_origin_has_no_compensation(self):
        """A discount stamped on reconciliation is already related to the invoice."""
        invoice = self._stamped("dddddddd-0000-0000-0000-000000000001", **self._ppd())
        refund = self._post_cfdi_invoice(
            self._create_cfdi_invoice(move_type="out_refund")
        )
        self.company.l10n_mx_cfdi_auto = True
        captured, mocked = self._capture()
        with mocked:
            (self._receivable(invoice) + self._receivable(refund)).reconcile()
        self.assertEqual([cfdi["TipoDeComprobante"] for cfdi in captured], ["E"])
        self.assertFalse(
            self._receivable(
                invoice
            ).matched_credit_ids._l10n_mx_cfdi_payment_cfdi_documents()
        )

    def test_refund_related_by_hand_has_no_compensation(self):
        """A credit note whose CFDI is related to the invoice is no payment of it."""
        invoice = self._stamped("dddddddd-0000-0000-0000-000000000002", **self._ppd())
        refund = self._stamped_refund("dddddddd-0000-0000-0000-000000000003")
        self.env["l10n_mx_cfdi.document_relation"].create(
            {
                "source_id": refund._l10n_mx_cfdi_published_refund_cfdi().id,
                "target_id": invoice.cfdi_document_id.id,
                "relation_type_id": self.env.ref(
                    "l10n_mx_catalogs.c_tipo_relacion_1"
                ).id,
            }
        )
        self.company.l10n_mx_cfdi_auto = True
        captured, mocked = self._capture()
        with mocked:
            (self._receivable(invoice) + self._receivable(refund)).reconcile()
        self.assertFalse(captured)

    def test_refund_on_its_origin_has_no_compensation(self):
        origin = self._stamped("bbbbbbbb-0000-0000-0000-000000000001", **self._ppd())
        refund = self._stamped_refund("bbbbbbbb-0000-0000-0000-000000000002", origin)
        self.company.l10n_mx_cfdi_auto = True
        captured, mocked = self._capture()
        with mocked:
            (self._receivable(origin) + self._receivable(refund)).reconcile()
        self.assertFalse(captured)
        self.assertFalse(
            self._receivable(
                origin
            ).matched_credit_ids._l10n_mx_cfdi_payment_cfdi_documents()
        )

    def test_refund_balance_on_pue_invoice_has_no_compensation(self):
        refund = self._stamped_refund("cccccccc-0000-0000-0000-000000000001")
        invoice = self._stamped("cccccccc-0000-0000-0000-000000000002")
        self.company.l10n_mx_cfdi_auto = True
        captured, mocked = self._capture()
        with mocked:
            (self._receivable(invoice) + self._receivable(refund)).reconcile()
        self.assertFalse(captured)

    def test_refund_of_an_invoice_related_to_another_one_is_a_compensation(self):
        """Only the relations of its CFDI say which invoice a credit note lowers."""
        reversed_invoice = self._stamped(
            "eeeeeeee-0000-0000-0000-000000000001", **self._ppd()
        )
        other = self._stamped("eeeeeeee-0000-0000-0000-000000000002")
        refund = self._stamped_refund("eeeeeeee-0000-0000-0000-000000000003")
        refund.reversed_entry_id = reversed_invoice
        self._relate(refund, other)
        self.company.l10n_mx_cfdi_auto = True
        captured, mocked = self._capture()
        with mocked:
            (self._receivable(reversed_invoice) + self._receivable(refund)).reconcile()
        self.assertEqual([cfdi["TipoDeComprobante"] for cfdi in captured], ["P"])

    def _two_currencies(self):
        """A credit note in another currency, 20 days old, for a PPD invoice.

        18 units of the other currency per unit of the company currency on the
        date of both documents, 20 today.
        """
        today = fields.Date.context_today(self.env.user)
        old = fields.Date.subtract(today, days=20)
        other = self.setup_other_currency(
            "MXN",
            rates=[
                (fields.Date.subtract(today, days=30), 18.0),
                (fields.Date.subtract(today, days=1), 20.0),
            ],
        )
        taxes = [(6, 0, self._iva_tax().ids)]
        invoice = self._stamped(
            "ffffffff-0000-0000-0000-000000000001",
            invoice_date=old,
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "product_id": self.cfdi_product.id,
                        "price_unit": 100.0,
                        "tax_ids": taxes,
                    },
                )
            ],
            **self._ppd(),
        )
        refund = self._stamped_refund(
            "ffffffff-0000-0000-0000-000000000002",
            currency_id=other.id,
            invoice_date=old,
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "product_id": self.cfdi_product.id,
                        "price_unit": 900.0,
                        "tax_ids": taxes,
                    },
                )
            ],
        )
        self.company.l10n_mx_cfdi_auto = True
        return invoice, refund

    def test_compensation_in_two_currencies_uses_the_rate_of_the_day(self):
        invoice, refund = self._two_currencies()
        # The example of the review of #198: 1,044 for an invoice of 116.
        self.assertEqual(refund.amount_total, 1044.0)
        self.assertEqual(invoice.amount_total, 116.0)
        captured, mocked = self._capture()
        with mocked:
            invoice.js_assign_outstanding_line(self._receivable(refund).id)
        partial = self._receivable(invoice).matched_credit_ids
        # 1044 at 20 per unit, not at 18, the rate of the credit note's date.
        self.assertAlmostEqual(partial.debit_amount_currency, 52.20)
        self.assertAlmostEqual(partial.credit_amount_currency, 1044.0)
        self.assertEqual(captured[-1]["TipoDeComprobante"], "P")
        pago = captured[-1]["Complemento"]["Pago"][0]
        self.assertEqual(pago["MonedaP"], refund.currency_id.name)
        self.assertEqual(pago["TipoCambioP"], Decimal(1))
        self.assertEqual(pago["Monto"], Decimal("1044.00"))
        docto = pago["DoctoRelacionado"][0]
        self.assertEqual(docto["EquivalenciaDR"], Decimal("0.05"))
        self.assertEqual(docto["ImpPagado"], Decimal("52.20"))
        # The taxes of the complement are in the payment currency.
        taxes_p = [node for nodes in pago["ImpuestosP"].values() for node in nodes]
        self.assertEqual(len(taxes_p), 1)
        self.assertEqual(taxes_p[0]["BaseP"], Decimal("900.00"))
        self.assertEqual(taxes_p[0]["ImporteP"], Decimal("144.00"))
        self.assertIn(b'EquivalenciaDR="0.0500000000"', captured[-1].xml_bytes())

    def _booked_and_today(self, booked, today_rate):
        """Units of MXN per unit of the company currency: ``booked`` on the date
        of the documents, 20 days ago, and ``today_rate`` today."""
        today = fields.Date.context_today(self.env.user)
        mxn = self.setup_other_currency(
            "MXN",
            rates=[
                (fields.Date.subtract(today, days=30), booked),
                (fields.Date.subtract(today, days=1), today_rate),
            ],
        )
        return mxn, fields.Date.subtract(today, days=20)

    def _lines(self, price):
        vals = {
            "product_id": self.cfdi_product.id,
            "price_unit": price,
            "tax_ids": [(6, 0, self._iva_tax().ids)],
        }
        return [(0, 0, vals)]

    def _assert_payment(self, cfdi, monto, equivalencia, paid, base, tax):
        self.assertEqual(cfdi["TipoDeComprobante"], "P")
        pago = cfdi["Complemento"]["Pago"][0]
        docto = pago["DoctoRelacionado"][0]
        self.assertEqual(pago["Monto"], Decimal(monto))
        self.assertEqual(docto["EquivalenciaDR"], Decimal(equivalencia))
        self.assertEqual(docto["ImpPagado"], Decimal(paid))
        taxes = [node for nodes in pago["ImpuestosP"].values() for node in nodes]
        tax_dr = docto["ImpuestosDR"]["TrasladosDR"][0]
        for name, expected in (("Base", base), ("Importe", tax)):
            amount = taxes[0][f"{name}P"]
            self.assertEqual(amount.quantize(Decimal("0.01")), Decimal(expected))
            # What the PAC checks: with 6 decimals, not with those of the currency.
            converted = tax_dr[f"{name}DR"] / docto["EquivalenciaDR"]
            self.assertEqual(
                amount, converted.quantize(Decimal("0.000001"), ROUND_HALF_UP)
            )

    def test_compensation_of_an_invoice_booked_at_another_rate(self):
        """The credit note is in the company currency, the invoice is not.

        Odoo reconciles the credit note with what the invoice was booked at,
        and books the rest as an exchange difference.
        """
        mxn, old = self._booked_and_today(20.0, 16.0)
        invoice = self._stamped(
            "ffffffff-0000-0000-0000-000000000003",
            currency_id=mxn.id,
            invoice_date=old,
            invoice_line_ids=self._lines(10000.0),
            **self._ppd(),
        )
        refund = self._stamped_refund(
            "ffffffff-0000-0000-0000-000000000004",
            invoice_date=old,
            invoice_line_ids=self._lines(100.0),
        )
        self.company.l10n_mx_cfdi_auto = True
        captured, mocked = self._capture()
        with mocked:
            invoice.js_assign_outstanding_line(self._receivable(refund).id)
        self._assert_payment(captured[-1], "116.00", "16", "1856.00", "100.00", "16.00")
        partial = self._receivable(invoice).matched_credit_ids
        self.assertTrue(partial.exchange_move_id)
        self.assertNotEqual(partial.credit_amount_currency, 116.0)
        # Once the exchange difference is booked, the same amounts.
        self.assertEqual(partial._l10n_mx_cfdi_applied(), (Decimal(1856), Decimal(116)))

    def test_compensation_of_a_credit_note_booked_at_another_rate(self):
        """The invoice is in the company currency, the credit note is not."""
        mxn, old = self._booked_and_today(20.0, 16.0)
        invoice = self._stamped(
            "ffffffff-0000-0000-0000-000000000005",
            invoice_date=old,
            invoice_line_ids=self._lines(1000.0),
            **self._ppd(),
        )
        refund = self._stamped_refund(
            "ffffffff-0000-0000-0000-000000000006",
            currency_id=mxn.id,
            invoice_date=old,
            invoice_line_ids=self._lines(1600.0),
        )
        self.company.l10n_mx_cfdi_auto = True
        captured, mocked = self._capture()
        with mocked:
            invoice.js_assign_outstanding_line(self._receivable(refund).id)
        self._assert_payment(
            captured[-1], "1856.00", "0.0625", "116.00", "1600.00", "256.00"
        )
        self.assertEqual(invoice.amount_residual, 1044.0)

    def test_compensation_is_stamped_with_any_rate_of_the_day(self):
        """What is applied is rounded to cents, and part of it may be an
        exchange difference: neither keeps the compensation from being stamped.
        """
        company_currency = self.company.currency_id
        mxn, old = self._booked_and_today(18.0, 18.0)
        rate_booked, rate_today = mxn.rate_ids.sorted("name")[-2:]
        # Currency of the invoice, its price, the one of the credit note, and
        # MXN per unit of the company currency when booked and today; then
        # Monto, EquivalenciaDR, ImpPagado, BaseP and ImporteP.
        cases = [
            (mxn, 1800, 50, 18.0, 20.0) + ("58.00", "20", "1160.00", "50.00", "8.00"),
            (mxn, 1800, 50, 18.0, 17.3271)
            + ("58.00", "17.3270689655", "1004.97", "50.00", "8.00"),
            (company_currency, 100, 900, 18.0, 17.3271)
            + ("1044.00", "0.0577107280", "60.25", "900.01", "143.99"),
            # The invoice is the smaller one: 1160 / 18 is 64.44, but 64.44 x 18
            # is 1159.92.
            (mxn, 1000, 100, 18.0, 18.0)
            + ("64.44", "18.0012414649", "1160.00", "55.55", "8.89"),
            # The credit note was booked at 390.90 + 62.54, not at 25.71 / 0.05669
            (company_currency, 413.82, 22.16, 0.05669, 0.05669)
            + ("25.71", "17.6367172306", "453.44", "22.16", "3.55"),
        ]
        for number, case in enumerate(cases):
            currency, price, refund_price, booked, today, *expected = case
            with self.subTest(currency=currency.name, price=price, today=today):
                self.company.l10n_mx_cfdi_auto = False
                rate_booked.rate, rate_today.rate = booked, today
                invoice = self._stamped(
                    f"ffffffff-0000-0000-0001-{number:012d}",
                    currency_id=currency.id,
                    invoice_date=old,
                    invoice_line_ids=self._lines(price),
                    **self._ppd(),
                )
                other = company_currency if currency == mxn else mxn
                refund = self._stamped_refund(
                    f"ffffffff-0000-0000-0002-{number:012d}",
                    currency_id=other.id,
                    invoice_date=old,
                    invoice_line_ids=self._lines(refund_price),
                )
                self.company.l10n_mx_cfdi_auto = True
                captured, mocked = self._capture()
                with mocked:
                    invoice.js_assign_outstanding_line(self._receivable(refund).id)
                self.assertEqual(len(captured), 1)
                self._assert_payment(captured[0], *expected)
                docto = captured[0]["Complemento"]["Pago"][0]["DoctoRelacionado"][0]
                self.assertEqual(
                    float(docto["ImpSaldoInsoluto"]), invoice.amount_residual
                )

    def test_compensation_not_applied_at_the_rate_of_the_day_is_not_stamped(self):
        invoice, refund = self._two_currencies()
        captured, mocked = self._capture()
        with mocked:
            # Reconciled out of the invoice: Odoo uses the rate of the credit
            # note's date, so the complement would not match what was paid.
            (self._receivable(invoice) + self._receivable(refund)).reconcile()
        self.assertFalse(captured)
        self.assertIn("was not stamped", " ".join(invoice.message_ids.mapped("body")))

    def test_unreconcile_cancels_the_compensation_not_the_credit_note(self):
        refund = self._stamped_refund("dddddddd-0000-0000-0000-000000000001")
        invoice = self._stamped("dddddddd-0000-0000-0000-000000000002", **self._ppd())
        self.company.l10n_mx_cfdi_auto = True
        _captured, mocked = self._capture()
        with mocked:
            (self._receivable(invoice) + self._receivable(refund)).reconcile()
        complement = self._receivable(
            invoice
        ).matched_credit_ids._l10n_mx_cfdi_payment_cfdi_documents()
        self.assertTrue(complement)
        document_class = type(complement)
        with patch.object(document_class, "cancel", autospec=True) as cancel:
            self._receivable(invoice).remove_move_reconcile()
        cancel.assert_called_once_with(complement, "02")

    def test_statement_line_payment_complement(self):
        """The cash of a point of sale is a statement line, not a payment."""
        invoice = self._stamped("eeeeeeee-0000-0000-0000-000000000001", **self._ppd())
        journal = self.env["account.journal"].search(
            [("type", "in", ("cash", "bank")), ("company_id", "=", self.company.id)],
            limit=1,
        ) or self.env["account.journal"].create(
            {"name": "Caja de prueba", "type": "cash", "code": "CJPR"}
        )
        line = self.env["account.bank.statement.line"].create(
            {
                "journal_id": journal.id,
                "date": fields.Date.today(),
                "payment_ref": "Efectivo",
                "partner_id": invoice.partner_id.id,
                "amount": invoice.amount_total,
                "counterpart_account_id": self._receivable(invoice).account_id.id,
            }
        )
        (self._receivable(invoice) + self._receivable(line.move_id)).reconcile()
        captured, mocked = self._capture()
        with mocked:
            documents = line._l10n_mx_cfdi_create_payment_cfdi("01")
        self.assertEqual(len(documents), 1)
        self.assertIn(documents, invoice.related_cert_ids)
        # Serie and Folio come from the statement line's entry.
        self.assertTrue(captured[-1].get("Folio"))
        self.assertIn(b'FormaDePagoP="01"', captured[-1].xml_bytes())
        pago = captured[-1]["Complemento"]["Pago"][0]
        self.assertEqual(pago["FormaDePagoP"], "01")
        self.assertEqual(pago["Monto"], Decimal(str(invoice.amount_total)))
        # Calling it again does not stamp it twice.
        with mocked:
            self.assertEqual(line._l10n_mx_cfdi_create_payment_cfdi("01"), documents)
        self.assertEqual(len(captured), 1)
        with patch.object(type(documents), "cancel", autospec=True) as cancel:
            self._receivable(invoice).remove_move_reconcile()
        cancel.assert_called_once_with(documents, "02")
