import base64
from decimal import Decimal
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, mute_logger

from .common import ACTIVE_CFDI_RESPONSE, CFDITestMixin

LOG_MODULE = "odoo.addons.l10n_mx_cfdi.models.cfdi_stamp_log"


class TestCFDIStampLog(CFDITestMixin, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.service = cls._create_cfdi_service()
        cls.issuer = cls._create_cfdi_issuer(cls.service)
        cls.partner = cls._create_cfdi_partner()
        cls.Log = cls.env["l10n_mx_cfdi.stamp_log"]

    def _cfdi(self):
        return {
            "TipoDeComprobante": "I",
            "Total": Decimal("100.00"),
            "Receptor": {"Rfc": self.partner.vat},
        }

    def _publish(self, document, **res):
        with patch.object(
            type(self.service),
            "create_cfdi",
            return_value=dict(ACTIVE_CFDI_RESPONSE, **res),
        ):
            document.publish(self._cfdi())

    def _orphan(self):
        log = self.Log.create(
            {
                "uuid": "22222222-2222-2222-2222-222222222222",
                "issuer_res_id": self.issuer.id,
                "issuer_vat": self.issuer.vat,
                "xml_file": base64.b64encode(ACTIVE_CFDI_RESPONSE["xml"]),
            }
        )
        self.env.cr.execute(
            "UPDATE l10n_mx_cfdi_stamp_log SET create_date = now() - interval "
            "'1 hour' WHERE id = %s",
            [log.id],
        )
        log.invalidate_recordset()
        return log

    def test_publish_logs_the_stamp(self):
        document = self._create_document()
        # A UUID of its own: the demo document has the one of
        # ACTIVE_CFDI_RESPONSE, and the log finds its document by UUID.
        uuid = "44444444-4444-4444-4444-444444444444"
        self._publish(document, uuid=uuid)
        log = self.Log.search([("document_res_id", "=", document.id)])
        self.assertEqual(len(log), 1)
        self.assertEqual(log.uuid, uuid)
        self.assertEqual(log.state, "pending")
        self.assertEqual(log.document_type, "I")
        self.assertEqual(log.total, "100.00")
        self.assertEqual(log.issuer_vat, self.issuer.vat)
        self.assertEqual(log.receiver_vat, self.partner.vat)
        self.assertEqual(log.origin_model, "l10n_mx_cfdi.document")
        self.assertTrue(log.xml_file)
        self.assertEqual(log.document_id, document)

    @mute_logger(LOG_MODULE)
    def test_failing_log_does_not_lose_the_stamp(self):
        document = self._create_document()
        with patch.object(type(self.Log), "_stamp_vals", side_effect=ValueError("x")):
            self._publish(document)
        self.assertEqual(document.state, "published")

    @mute_logger(LOG_MODULE)
    def test_cron_marks_linked_and_orphan_stamps(self):
        document = self._create_document()
        self._publish(document)
        linked = self.Log.search([("document_res_id", "=", document.id)])
        orphan = self._orphan()
        recent = self.Log.create({"uuid": "33333333-3333-3333-3333-333333333333"})
        self.Log._cron_check()
        self.assertEqual(linked.state, "linked")
        self.assertEqual(orphan.state, "orphan")
        # Too recent: its transaction may still be running.
        self.assertEqual(recent.state, "pending")

    def test_cfdi_hash_ignores_only_the_date(self):
        cfdi = {
            "Fecha": "2026-12-24T10:00:00",
            "Total": Decimal(0),
            "Complemento": {"Pagos": {"Pago": [{"Monto": Decimal("100.00")}]}},
        }
        retry = dict(cfdi, Fecha="2026-12-24T10:05:00")
        other = dict(
            cfdi, Complemento={"Pagos": {"Pago": [{"Monto": Decimal("50.00")}]}}
        )
        self.assertEqual(self.Log._cfdi_hash(cfdi), self.Log._cfdi_hash(retry))
        self.assertNotEqual(self.Log._cfdi_hash(cfdi), self.Log._cfdi_hash(other))

    @mute_logger(LOG_MODULE)
    def test_pending_cancellation_stays_pending(self):
        """A cancellation the receiver has to accept leaves the CFDI valid."""
        orphan = self._orphan()
        self.Log._cron_check()
        with patch.object(
            type(self.service),
            "cancel_cfdi",
            return_value={"Status": "pending", "Message": "En proceso"},
        ):
            orphan.action_cancel_at_sat()
        self.assertEqual(orphan.state, "pending_cancel")
        self.assertEqual(orphan.cancel_message, "En proceso")

    def _pending_cancel(self):
        orphan = self._orphan()
        self.Log._cron_check()
        with patch.object(
            type(self.service),
            "cancel_cfdi",
            return_value={"Status": "pending", "Message": "En proceso"},
        ):
            orphan.action_cancel_at_sat()
        return orphan

    def _sat_status(self, status):
        return patch.object(
            type(self.service), "check_cfdi_status", return_value=status
        )

    @mute_logger(LOG_MODULE)
    def test_accepted_cancellation_is_cancelled(self):
        log = self._pending_cancel()
        with self._sat_status("canceled") as status:
            self.Log._cron_check()
        status.assert_called_once()
        self.assertEqual(log.state, "canceled")

    @mute_logger(LOG_MODULE)
    def test_rejected_cancellation_is_an_orphan_again(self):
        log = self._pending_cancel()
        with self._sat_status("published"):
            log.action_check_sat_status()
        self.assertEqual(log.state, "orphan")
        # It can be sent to cancel again.
        with patch.object(
            type(self.service),
            "cancel_cfdi",
            return_value={"Status": "canceled", "Message": "201"},
        ):
            log.action_cancel_at_sat()
        self.assertEqual(log.state, "canceled")

    @mute_logger(LOG_MODULE)
    def test_cancellation_in_process_stays_pending(self):
        log = self._pending_cancel()
        for status in ("pending_cancel", "unknown"):
            with self._sat_status(status):
                self.Log._cron_check()
            self.assertEqual(log.state, "pending_cancel")

    @mute_logger(LOG_MODULE)
    def test_cancel_an_orphan_stamp(self):
        orphan = self._orphan()
        self.Log._cron_check()
        with patch.object(
            type(self.service),
            "cancel_cfdi",
            return_value={"Status": "canceled", "Message": "201"},
        ) as cancel:
            orphan.action_cancel_at_sat()
        cancel.assert_called_once()
        self.assertEqual(cancel.call_args.args[1], "02")
        self.assertEqual(orphan.state, "canceled")
        with self.assertRaises(UserError):
            orphan.action_cancel_at_sat()
