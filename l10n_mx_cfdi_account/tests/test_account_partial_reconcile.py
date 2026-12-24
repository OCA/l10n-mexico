from unittest.mock import patch

from .common import CFDIAccountTestCommon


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

    def test_unlink_cancels_refund_cfdi(self):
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
        mocked.assert_called()
