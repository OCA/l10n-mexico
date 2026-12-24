import base64
import logging
import re

from lxml import etree

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import json_float_round

from odoo.addons.l10n_mx_cfdi.services.cfdi_normalize import decode_binary_field

_logger = logging.getLogger(__name__)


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
                        entry.pdf_file = base64.b64encode(doc_data)

                if not entry.pdf_file:
                    # fallback to the provider's PDF
                    try:
                        res = entry.issuer_id.service_id.sudo().get_cfdi_pdf(
                            entry.tracking_id
                        )
                        entry.pdf_file = res["Content"]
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
                        entry.xml_file = base64.b64encode(content)
                        entry.xml_filename = f"{entry.name}.xml"
                except UserError:
                    _logger.debug(
                        "Could not recover XML for CFDI %s",
                        entry.display_name,
                    )

            entry.files_in_cache = True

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

    def _l10n_mx_cfdi_get_stamped_taxes(self):
        """Taxes of the stamped XML, or ``None`` if there is no XML to read.

        They are added up from the concepts, since the withholdings in the
        totals of the CFDI have neither base nor rate. The result has the same
        format as the ``taxes`` of ``account.move``'s
        ``_l10n_mx_cfdi_get_tax_details()``.
        """
        self.ensure_one()
        if not self.xml_file:
            return None
        try:
            root = etree.fromstring(decode_binary_field(self.xml_file))
        except etree.XMLSyntaxError:
            _logger.warning("The XML of the CFDI %s cannot be read", self.display_name)
            return None
        concepts = root.findall("./{*}Conceptos/{*}Concepto")
        if not concepts:
            return None
        names = {"001": "ISR", "002": "IVA", "003": "IEPS"}
        taxes = {}
        for concept in concepts:
            for path, is_retention in (
                ("./{*}Impuestos/{*}Traslados/{*}Traslado", False),
                ("./{*}Impuestos/{*}Retenciones/{*}Retencion", True),
            ):
                for node in concept.findall(path):
                    key = (
                        names.get(node.get("Impuesto"), node.get("Impuesto")),
                        node.get("TipoFactor"),
                        float(node.get("TasaOCuota") or 0),
                        is_retention,
                    )
                    tax = taxes.setdefault(
                        key,
                        {
                            "Name": key[0],
                            "Factor": key[1],
                            "Rate": key[2],
                            "IsRetention": is_retention,
                            "Base": 0.0,
                            "Total": 0.0,
                        },
                    )
                    for field, attribute in (("Base", "Base"), ("Total", "Importe")):
                        tax[field] = json_float_round(
                            tax[field] + float(node.get(attribute) or 0), 6
                        )
        return list(taxes.values())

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
