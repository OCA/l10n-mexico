import base64
import hashlib
import json
import logging
from datetime import timedelta

from satcfdi.pacs import Document as PacDocument

from odoo import api, fields, models, modules
from odoo.exceptions import UserError

from ..services import cfdi_normalize

_logger = logging.getLogger(__name__)

# A stamp without a CFDI document this long after it was logged is an orphan.
ORPHAN_DELAY = timedelta(minutes=15)

# What a new attempt to stamp the same CFDI changes: its date, and the seal
# and certificate that come with it.
RETRY_FIELDS = ("Fecha", "Sello", "Certificado", "NoCertificado")


class StampLog(models.Model):
    """Every CFDI stamped by the PAC, written as soon as the PAC returns it.

    Stamping runs inside the transaction that posts the invoice (or the
    payment). When anything fails afterwards, the transaction is rolled back
    and the CFDI stays valid at the SAT with no record in Odoo. The log is
    written in a transaction of its own, so it survives: an orphan stamp can
    be reused when the same document is stamped again, or cancelled.

    It has no relational fields on purpose: its own transaction cannot see the
    records of the transaction that stamped (they may never be committed).
    """

    _name = "l10n_mx_cfdi.stamp_log"
    _description = "CFDI stamp log"
    _order = "id desc"
    _rec_name = "uuid"

    uuid = fields.Char(string="UUID", required=True, index=True, readonly=True)
    state = fields.Selection(
        [
            ("pending", "Por revisar"),
            ("linked", "Registrado"),
            ("orphan", "Huérfano"),
            ("pending_cancel", "Cancelación pendiente"),
            ("canceled", "Cancelado"),
        ],
        string="Estado",
        default="pending",
        required=True,
        index=True,
        readonly=True,
    )
    document_type = fields.Char(string="Tipo", readonly=True)
    serie = fields.Char(readonly=True)
    folio = fields.Char(readonly=True)
    total = fields.Char(readonly=True)
    cfdi_hash = fields.Char(
        readonly=True,
        index=True,
        help="Hash of the CFDI sent to the PAC, without its date: a stamp is "
        "reused only for the same CFDI.",
    )
    issuer_vat = fields.Char(string="RFC emisor", readonly=True)
    issuer_res_id = fields.Integer(string="ID del emisor", readonly=True)
    receiver_vat = fields.Char(string="RFC receptor", readonly=True)
    origin_model = fields.Char(string="Modelo de origen", readonly=True, index=True)
    origin_res_id = fields.Integer(string="ID de origen", readonly=True, index=True)
    origin_name = fields.Char(string="Origen", readonly=True)
    document_res_id = fields.Integer(string="ID del documento", readonly=True)
    xml_file = fields.Binary(string="XML", attachment=True, readonly=True)
    xml_filename = fields.Char(readonly=True)
    cancel_message = fields.Char(string="Respuesta de la cancelación", readonly=True)
    document_id = fields.Many2one(
        "l10n_mx_cfdi.document",
        string="Documento",
        compute="_compute_document_id",
    )

    def _compute_document_id(self):
        documents = self.env["l10n_mx_cfdi.document"].sudo()
        for log in self:
            log.document_id = documents.search([("uuid", "=", log.uuid)], limit=1)

    @api.model
    def _log_stamp(self, document, res, cfdi):
        """Log the stamp ``res`` of ``document`` in a transaction of its own.

        It is committed right away, so it survives a rollback of the
        transaction that stamped. Never raises: failing to log must not lose
        the stamp. During tests it is written in the current transaction.
        """
        try:
            vals = self._stamp_vals(document, res, cfdi)
            if modules.module.current_test:
                return self.sudo().create(vals)
            with self.env.registry.cursor() as cr:
                self.env(cr=cr, su=True)[self._name].create(vals)
        except Exception:
            _logger.exception("Could not log the CFDI stamp %s", res.get("uuid"))
        return self.browse()

    @api.model
    def _stamp_vals(self, document, res, cfdi):
        """Values to log the stamp ``res`` of ``document`` (CFDI ``cfdi``)."""
        receiver = (cfdi.get("Receptor") if hasattr(cfdi, "get") else None) or {}
        origin_model, origin_res_id, origin_name = document._l10n_mx_cfdi_stamp_origin()
        xml = res.get("xml") or b""
        if isinstance(xml, str):
            xml = xml.encode("utf-8")
        return {
            "uuid": res.get("uuid"),
            "document_type": (
                cfdi.get("TipoDeComprobante") if hasattr(cfdi, "get") else None
            )
            or document.type,
            "serie": document.serie or False,
            "folio": document.folio or False,
            "total": self._cfdi_total(cfdi),
            "cfdi_hash": self._cfdi_hash(cfdi),
            "issuer_vat": document.issuer_id.vat,
            "issuer_res_id": document.issuer_id.id,
            "receiver_vat": receiver.get("Rfc") or document.receiver_id.vat,
            "origin_model": origin_model,
            "origin_res_id": origin_res_id,
            "origin_name": origin_name,
            "document_res_id": document.id,
            "xml_file": base64.b64encode(xml) if xml else False,
            "xml_filename": f"{res.get('uuid')}.xml",
        }

    @api.model
    def _cfdi_total(self, cfdi):
        total = cfdi.get("Total") if hasattr(cfdi, "get") else None
        return str(total) if total is not None else False

    @api.model
    def _cfdi_hash(self, cfdi):
        """Hash of the CFDI sent to the PAC, without what changes on a retry.

        Comparing the total is not enough: a payment complement has a Total of
        0, and the taxes, the product codes or the use of CFDI of an invoice
        can change while its total doesn't. Any change but the date is another
        CFDI, so its stamp is not reused.
        """
        if not hasattr(cfdi, "items"):
            return False

        def clean(value):
            if hasattr(value, "items"):
                return {str(key): clean(item) for key, item in value.items()}
            if isinstance(value, list | tuple):
                return [clean(item) for item in value]
            return str(value)

        data = {
            key: value for key, value in clean(cfdi).items() if key not in RETRY_FIELDS
        }
        payload = json.dumps(data, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @api.model
    def _find_reusable(self, document, cfdi):
        """An orphan stamp of the same CFDI, to use instead of stamping again.

        Same origin record, issuer, serie, folio, total and receiver, the same
        CFDI but for its date (``cfdi_hash``), and no CFDI document holds it:
        the transaction that stamped it was rolled back. An orphan of a CFDI
        that changed is not reused: it stays to be cancelled from the log.
        Returns the stamp as the PAC would (see ``normalize_pac_document``).
        """
        origin_model, origin_res_id, _origin_name = (
            document._l10n_mx_cfdi_stamp_origin()
        )
        if origin_model == document._name:
            # A document is a new record on every attempt: nothing to match.
            return None
        receiver = cfdi.get("Receptor") if hasattr(cfdi, "get") else None
        logs = self.sudo().search(
            [
                ("origin_model", "=", origin_model),
                ("origin_res_id", "=", origin_res_id),
                ("state", "in", ("pending", "orphan")),
                ("issuer_vat", "=", document.issuer_id.vat),
                ("serie", "=", document.serie or False),
                ("folio", "=", document.folio or False),
                ("total", "=", self._cfdi_total(cfdi)),
                ("cfdi_hash", "=", self._cfdi_hash(cfdi)),
            ]
        )
        for log in logs:
            if receiver and log.receiver_vat != receiver.get("Rfc"):
                continue
            if log.document_id:
                continue
            xml = cfdi_normalize.decode_binary_field(log.xml_file)
            if not xml:
                continue
            _logger.info("Reusing the orphan CFDI stamp %s", log.uuid)
            return cfdi_normalize.normalize_pac_document(
                PacDocument(document_id=log.uuid, xml=xml)
            )
        return None

    @api.model
    def _cron_check(self):
        """Mark the logged stamps as registered (a document holds them) or
        orphan, and ask the SAT how the cancellations in process ended."""
        limit = fields.Datetime.now() - ORPHAN_DELAY
        for log in self.sudo().search([("state", "in", ("pending", "orphan"))]):
            if log.document_id:
                log.state = "linked"
            elif log.state == "pending" and log.create_date <= limit:
                log.state = "orphan"
                _logger.warning(
                    "Orphan CFDI stamp %s (%s): valid at the SAT with no document",
                    log.uuid,
                    log.origin_name,
                )
        self.sudo().search([("state", "=", "pending_cancel")])._check_sat_status()

    def action_check_sat_status(self):
        """Ask the SAT how the cancellation of these stamps ended."""
        self._check_sat_status()

    def _check_sat_status(self):
        """Follow a cancellation the receiver has to accept.

        Accepted, the stamp is cancelled. Rejected, it is still valid at the
        SAT: an orphan again, which can be sent to cancel again. In process,
        or when the status cannot be known, it stays as it is.
        """
        for log in self.filtered(lambda log: log.state == "pending_cancel"):
            issuer = (
                self.env["l10n_mx_cfdi.issuer"]
                .sudo()
                .browse(log.issuer_res_id)
                .exists()
            )
            if not issuer:
                continue
            status = issuer.service_id.sudo().check_cfdi_status(
                log.uuid, log.issuer_vat, log.receiver_vat, log.total or 0
            )
            if status == "canceled":
                log.write(
                    {
                        "state": "canceled",
                        "cancel_message": self.env._("Cancelled at the SAT."),
                    }
                )
            elif status == "published":
                log.write(
                    {
                        "state": "orphan",
                        "cancel_message": self.env._(
                            "The receiver rejected the cancellation: the stamp "
                            "is still valid at the SAT."
                        ),
                    }
                )

    def action_cancel_at_sat(self):
        """Cancel an orphan stamp at the SAT (reason 02)."""
        for log in self:
            if log.state != "orphan" or log.document_id:
                raise UserError(
                    self.env._(
                        "Only an orphan stamp, with no document, can be cancelled."
                    )
                )
            issuer = (
                self.env["l10n_mx_cfdi.issuer"]
                .sudo()
                .browse(log.issuer_res_id)
                .exists()
            )
            xml = cfdi_normalize.decode_binary_field(log.xml_file)
            if not issuer or not xml:
                raise UserError(
                    self.env._(
                        "The issuer or the XML of stamp %s is missing.", log.uuid
                    )
                )
            res = issuer.service_id.sudo().cancel_cfdi(xml, "02", issuer=issuer)
            status = res.get("Status")
            if status == "pending":
                # The receiver has to accept: the CFDI is still valid.
                log.write(
                    {
                        "state": "pending_cancel",
                        "cancel_message": res.get("Message") or status,
                    }
                )
                continue
            if status in ("rejected", "active"):
                raise UserError(
                    self.env._(
                        "The SAT did not cancel %(uuid)s: %(message)s",
                        uuid=log.uuid,
                        message=res.get("Message") or status,
                    )
                )
            log.write(
                {"state": "canceled", "cancel_message": res.get("Message") or status}
            )
