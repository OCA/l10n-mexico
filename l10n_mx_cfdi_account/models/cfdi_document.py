import base64
import logging
import re

from lxml import etree

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools.binary import BinaryBytes

_logger = logging.getLogger(__name__)

PAYMENT_NAMESPACES = {"pago20": "http://www.sat.gob.mx/Pagos20"}
SAT_TAX_NAMES = {"001": "ISR", "002": "IVA", "003": "IEPS"}


class Document(models.Model):
    _inherit = "l10n_mx_cfdi.document"
    _description = "CFDI document"

    ###
    # Certificate fields
    ###

    related_invoice_id = fields.Many2one(
        "account.move", string="Factura relacionada", readonly=True
    )
    related_payment_id = fields.Many2one(
        "account.payment", string="Pago relacionado", readonly=True
    )
    # Payment complements without an account.payment (a compensation or a bank
    # statement line): the reconciliation they pay. It is cancelled with it.
    related_partial_reconcile_id = fields.Many2one(
        "account.partial.reconcile",
        string="Conciliación relacionada",
        readonly=True,
        copy=False,
        ondelete="set null",
        index="btree_not_null",
    )

    ###
    # Computed fields generation functions
    ###

    @api.depends("tracking_id")
    def _compute_download_files_if_needed(self):
        for entry in self:
            if not entry.tracking_id:
                entry.files_in_cache = False
                continue

            if not entry.pdf_file:
                report_type, report, resource_ids = entry._resolve_report()
                if report:
                    # force the report to be rendered to work around a bug
                    # in _render_qweb_pdf
                    report = report.with_context(force_report_rendering=True)
                    doc_data, _doc_format = report._render_qweb_pdf(
                        report_type, resource_ids
                    )
                    # in some scenarios, the report is not generated,
                    # so we need to check if the file is empty
                    if doc_data:
                        entry.pdf_file = BinaryBytes(doc_data)

                if not entry.pdf_file:
                    # fallback to the provider's PDF
                    try:
                        res = entry.issuer_id.service_id.sudo().get_cfdi_pdf(
                            entry.tracking_id
                        )
                        entry.pdf_file = BinaryBytes(base64.b64decode(res["Content"]))
                    except UserError:
                        _logger.debug(
                            "Could not recover PDF for CFDI %s",
                            entry.display_name,
                        )
                if entry.pdf_file:
                    entry.pdf_filename = f"{entry.name}.pdf"

            if not entry.xml_file:
                try:
                    res = entry.issuer_id.service_id.sudo().get_cfdi_xml(
                        entry.tracking_id
                    )
                    content = res.get("Content") or b""
                    if isinstance(content, str):
                        content = content.encode("utf-8")
                    if content:
                        entry.xml_file = BinaryBytes(content)
                        entry.xml_filename = f"{entry.name}.xml"
                except UserError:
                    _logger.debug(
                        "Could not recover XML for CFDI %s",
                        entry.display_name,
                    )

            entry.files_in_cache = True

    def _get_stamped_payment_lines(self):
        """Invoices paid by a payment CFDI, as stamped, to print the receipt.

        They are read from the stamped XML because recomputing them after the
        stamp would already count this payment in the balances and installments.
        """
        self.ensure_one()
        if not self.xml_file:
            return []
        currencies = self.env["res.currency"].with_context(active_test=False)
        lines = []
        for node in etree.fromstring(self.xml_file.content).iterfind(
            ".//pago20:DoctoRelacionado", PAYMENT_NAMESPACES
        ):
            lines.append(
                {
                    "folio": f"{node.get('Serie', '')}{node.get('Folio', '')}",
                    "uuid": node.get("IdDocumento"),
                    "installment": node.get("NumParcialidad"),
                    "previous_balance": float(node.get("ImpSaldoAnt") or 0.0),
                    "paid": float(node.get("ImpPagado") or 0.0),
                    "balance": float(node.get("ImpSaldoInsoluto") or 0.0),
                    "currency": currencies.search(
                        [("name", "=", node.get("MonedaDR"))], limit=1
                    )
                    or self.related_payment_id.currency_id
                    or self.env.company.currency_id,
                    "taxes": self._get_stamped_payment_taxes(node),
                }
            )
        return lines

    @api.model
    def _get_stamped_payment_taxes(self, node):
        """Taxes of one paid invoice, from its ``DoctoRelacionado`` node."""
        taxes = []
        for tag, withholding in (("TrasladoDR", False), ("RetencionDR", True)):
            for tax in node.iterfind(f".//pago20:{tag}", PAYMENT_NAMESPACES):
                code = tax.get("ImpuestoDR", "")
                rate = tax.get("TasaOCuotaDR")  # exempt taxes have no rate
                taxes.append(
                    {
                        "name": SAT_TAX_NAMES.get(code, code),
                        "rate": f"{float(rate) * 100:g}%" if rate else "",
                        "amount": float(tax.get("ImporteDR") or 0.0),
                        "withholding": withholding,
                    }
                )
        return taxes

    def _l10n_mx_cfdi_stamp_origin(self):
        """The invoice, payment or reconciliation this CFDI is stamped for."""
        self.ensure_one()
        for field_name in (
            "related_invoice_id",
            "related_payment_id",
            "related_partial_reconcile_id",
        ):
            record = self[field_name]
            if record:
                return record._name, record.id, record.display_name
        return super()._l10n_mx_cfdi_stamp_origin()

    def _l10n_mx_cfdi_after_stamp(self, record, steps):
        """Run the steps that follow the stamp of this document.

        The CFDI is already valid at the SAT: a step that fails (an addenda,
        the relations, the attachments) must not roll it back with the rest.
        The failure is logged and noted on ``record``.
        """
        self.ensure_one()
        for step in steps:
            try:
                with self.env.cr.savepoint():
                    step()
            except Exception as err:
                _logger.warning(
                    "A step after stamping the CFDI %s failed", self.uuid, exc_info=True
                )
                record.message_post(
                    body=self.env._(
                        "The CFDI %(uuid)s was stamped, but a step after it "
                        "failed: %(error)s",
                        uuid=self.uuid,
                        error=err,
                    )
                )

    def _resolve_report(self):
        """Returns the report and resource IDs for generating the PDF file."""
        report_type = None
        report = None
        resource_ids = []

        for document in self:
            if document.type in ("I", "E") and document.related_invoice_id:
                report_type = "account.account_invoices"
                report = self.env.ref(report_type)
                resource_ids = [document.related_invoice_id.id]

            if document.type == "P" and document.related_payment_id:
                report_type = "account.action_report_payment_receipt"
                report = self.env.ref(report_type)
                resource_ids = [document.related_payment_id.id]

            return report_type, report, resource_ids

    ###
    # Model methods
    ###

    def create(self, vals_list):
        # Set values to serie and folio from sequence if not provided

        # check if vals_list is a list of dictionaries
        if isinstance(vals_list, dict):
            vals_list = [vals_list]

        for vals in vals_list:
            if "serie" not in vals or "folio" not in vals:
                self._set_serie_and_folio_from_document_sequence(vals)

        # Create certificate
        return super().create(vals_list)

    def _set_serie_and_folio_from_document_sequence(self, vals):
        serie = ""
        folio = ""
        document_name = ""

        if "related_invoice_id" in vals:
            invoice = self.env["account.move"].browse(vals["related_invoice_id"])
            document_name = invoice.name

        if "related_payment_id" in vals:
            payment = self.env["account.payment"].browse(vals["related_payment_id"])
            document_name = payment.name

        if vals.get("related_partial_reconcile_id"):
            payment_move = (
                self.env["account.partial.reconcile"]
                .browse(vals["related_partial_reconcile_id"])
                .credit_move_id.move_id
            )
            if payment_move.move_type == "out_refund":
                # The credit note's name is the serie and folio of its own CFDI:
                # the CFDI series, if any, gives them (l10n_mx_cfdi).
                return
            document_name = payment_move.name

        if not document_name:
            raise UserError(self.env._("Unable to determine the origin document name."))

        # extract numeric postfix from invoice name using regex
        match = re.search(r"\d+$", document_name)
        if match:
            folio = match.group()
            serie = document_name[: -len(match.group())]
        else:
            raise UserError(
                self.env._("Invoice name does not contain a numeric postfix.")
            )

        # remove non-alphanumeric characters from serie
        serie = re.sub(r"\W+", "", serie)

        vals["serie"] = serie
        vals["folio"] = folio

    def action_check_status(self):
        self.ensure_one()

        service = self.issuer_id.service_id.sudo()
        amount_total = 0
        if self.related_invoice_id:
            amount_total = self.related_invoice_id.amount_total

        if self.related_payment_id:
            amount_total = self.related_payment_id.amount

        status = service.check_cfdi_status(
            self.uuid, self.issuer_id.vat, self.receiver_id.vat, amount_total
        )

        if self.state != status:
            self.state = status

    def download_files_if_needed(self):
        self._compute_download_files_if_needed()
