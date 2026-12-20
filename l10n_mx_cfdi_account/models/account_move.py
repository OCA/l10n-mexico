import base64
import functools
import logging
from collections import defaultdict
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

from lxml import etree
from satcfdi.create.cfd import cfdi40

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.binary import BinaryBytes
from odoo.tools.float_utils import json_float_round

from odoo.addons.l10n_mx_cfdi.services import cfdi_builder

_logger = logging.getLogger(__name__)

SAT_69B_GENERIC_RFCS = frozenset({"XAXX010101000", "XEXX010101000"})
SAT_69B_BLOCKED_STATUSES = frozenset({"Presunto", "Definitivo"})


class AccountMove(models.Model):
    """
    Integration with the Mexican CFDI 4.0 system for electronic invoices
    """

    _inherit = "account.move"

    cfdi_document_id = fields.Many2one(
        "l10n_mx_cfdi.document",
        string="CFDI",
        readonly=True,
        copy=False,
        compute="_compute_cfdi_document_id",
        store=True,
    )

    cfdi_document_name = fields.Char(
        string="Folio CFDI", readonly=True, related="cfdi_document_id.name", store=True
    )
    cfdi_document_state = fields.Selection(
        string="CFDI Status", readonly=True, related="cfdi_document_id.state"
    )
    cfdi_document_relations = fields.Many2many(
        "l10n_mx_cfdi.document",
        relation="account_move_cfdi_document_relations",
        column1="move_id",
        column2="cfdi_document_id",
        string="Related CFDIs",
        copy=False,
        help="Existing CFDIs to relate when issuing this invoice CFDI "
        "(e.g. substitution after cancellation).",
    )
    cfdi_document_relation_type = fields.Many2one(
        "l10n_mx_catalogs.c_tipo_relacion",
        string="Relation Type",
        copy=False,
        help="SAT catalog c_TipoRelacion for CfdiRelacionados.",
    )

    related_cert_ids = fields.Many2many(
        "l10n_mx_cfdi.document", string="Documentos", readonly=True, copy=False
    )

    # Invoice CFDI required fields
    cfdi_required = fields.Boolean(string="Requiere CFDI", default=False)

    issuer_id = fields.Many2one(
        "l10n_mx_cfdi.issuer",
        string="Emisor",
        domain="[('registered', '=', True), '|', ('company_id', '=', False), "
        "('company_id', '=', company_id)]",
    )
    receiver_id = fields.Many2one("res.partner", string="Receptor", readonly=True)

    cfdi_use_id = fields.Many2one("l10n_mx_catalogs.c_uso_cfdi", string="Uso de CFDI")
    payment_method_id = fields.Many2one(
        "l10n_mx_catalogs.c_metodo_pago", string="Método de pago"
    )
    payment_form_id = fields.Many2one(
        "l10n_mx_catalogs.c_forma_pago", string="Forma de pago"
    )

    cfdi_posted = fields.Boolean(
        string="CFDI Posted", compute="_compute_cfdi_posted", store=True
    )
    cfdi_data_in_attachments = fields.Boolean(
        string="CFDI data in attachments", compute="_compute_cfdi_data_in_attachments"
    )

    l10n_mx_cfdi_auto = fields.Boolean(
        string="CFDI Automatico", related="company_id.l10n_mx_cfdi_auto", readonly=True
    )
    l10n_mx_cfdi_enabled = fields.Boolean(
        string="CFDI Habilitado",
        related="company_id.l10n_mx_cfdi_enabled",
        readonly=True,
    )

    @api.depends("cfdi_document_id")
    def _compute_cfdi_data_in_attachments(self):
        # remove 'bin_size' from the context to allow data to be read
        for move in self.with_context(bin_size=False):
            move.cfdi_data_in_attachments = False

            # get xml attachments
            xml_attachments = self.env["ir.attachment"].search(
                [
                    ("res_model", "=", "account.move"),
                    ("res_id", "=", move.id),
                    ("mimetype", "=", "application/xml"),
                ]
            )

            for attachment in xml_attachments:
                xml = attachment.raw.content
                if b"cfdi:Comprobante" in xml:
                    move.cfdi_data_in_attachments = True

    @api.model
    def default_get(self, field_names):
        defaults_dict = super().default_get(field_names)
        defaults_dict["receiver_id"] = defaults_dict.get("partner_id")

        # Prefer the only registered issuer of the move's company: a user with
        # several companies sees several issuers. Fall back to the only one.
        company = (
            self.env["res.company"].browse(defaults_dict.get("company_id"))
            or self.env.company
        )
        issuer = self._l10n_mx_cfdi_company_issuer(company)
        if not issuer:
            issuers = self.env["l10n_mx_cfdi.issuer"].search(
                [("registered", "=", True)]
            )
            issuer = issuers if len(issuers) == 1 else issuer
        if issuer:
            defaults_dict["issuer_id"] = issuer.id

        return defaults_dict

    @api.model
    def _l10n_mx_cfdi_company_issuer(self, company):
        """Return the registered issuer of ``company`` when it is the only one."""
        issuers = self.env["l10n_mx_cfdi.issuer"].search(
            [("registered", "=", True), ("company_id", "=", company.id)]
        )
        return issuers if len(issuers) == 1 else issuers.browse()

    @api.model_create_multi
    def create(self, vals_list):
        """Give customer documents the issuer of their own company.

        ``default_get`` only knows the environment company; an invoice created
        by code for another company (e.g. from a sale order) would get no
        issuer, or the issuer of the user's current company and its RFC.
        """
        for vals in vals_list:
            self._l10n_mx_cfdi_prepare_receiver_vals(vals)
        moves = super().create(vals_list)
        for move in moves.filtered(
            lambda m: (
                m.move_type in ("out_invoice", "out_refund")
                and m._l10n_mx_cfdi_issuer_of_other_company()
            )
        ):
            move.issuer_id = self._l10n_mx_cfdi_company_issuer(move.company_id)
        return moves

    def _l10n_mx_cfdi_issuer_of_other_company(self):
        """Whether the move has no issuer or the issuer of another company.

        An issuer without a company is valid for any company.
        """
        self.ensure_one()
        issuer_company = self.issuer_id.company_id
        return not self.issuer_id or bool(
            issuer_company and issuer_company != self.company_id
        )

    @api.model
    def _l10n_mx_cfdi_prepare_receiver_vals(self, vals):
        """Give a customer document created by code its receiver and CFDI data.

        In the form, the partner onchange sets the receiver and copies its use
        of CFDI, payment method and payment form. A document created by code
        (e.g. from a sale order) gets no onchange, and ``default_get`` cannot
        read the partner of a record that does not exist yet. Values given,
        even empty, are kept.
        """
        move_type = vals.get("move_type") or self.env.context.get("default_move_type")
        if move_type not in ("out_invoice", "out_refund") or not vals.get("partner_id"):
            return vals
        vals.setdefault("receiver_id", vals["partner_id"])
        receiver = self.env["res.partner"].browse(vals["receiver_id"])
        for field_name in ("cfdi_use_id", "payment_method_id", "payment_form_id"):
            if field_name not in vals and receiver[field_name]:
                vals[field_name] = receiver[field_name].id
        return vals

    @api.onchange("company_id")
    def _onchange_company_id_l10n_mx_cfdi_issuer(self):
        for move in self:
            if move._l10n_mx_cfdi_issuer_of_other_company():
                move.issuer_id = self._l10n_mx_cfdi_company_issuer(move.company_id)

    @api.onchange("partner_id")
    def _update_receiver(self):
        """
        Update the receiver_id field
        """
        for move in self:
            move.receiver_id = move.partner_id
            move._update_cfdi_data()

    @api.onchange("receiver_id")
    def _update_cfdi_data(self):
        """
        Update the CFDI data when the receiver_id changes
        """
        for move in self:
            if move.receiver_id:
                move.cfdi_use_id = move.receiver_id.cfdi_use_id
                move.payment_method_id = move.receiver_id.payment_method_id
                move.payment_form_id = move.receiver_id.payment_form_id

    @api.depends("related_cert_ids")
    def _compute_cfdi_document_id(self):
        for move in self:
            # remove current reference
            move.cfdi_document_id = False

            # get the last CFDI
            if move.move_type in ("in_invoice", "out_invoice"):
                move.cfdi_document_id = move.related_cert_ids.filtered(
                    lambda x: x.type == "I" and x.state == "published"
                )

            if move.move_type == "out_refund":
                move.cfdi_document_id = move.related_cert_ids.filtered(
                    lambda x: x.type == "E" and x.state == "published"
                )

            if move.move_type == "in_payment":
                move.cfdi_document_id = move.related_cert_ids.filtered(
                    lambda x: x.type == "P" and x.state == "published"
                )

    @api.depends("related_cert_ids")
    def _compute_cfdi_posted(self):
        for move in self:
            if move.cfdi_document_id and move.cfdi_document_id.state == "published":
                move.cfdi_posted = True
            else:
                move.cfdi_posted = False

    def action_post(self):
        """
        Override the action_post method to create the CFDI
        """

        res = super().action_post()

        for move in self:
            # Create the CFDIs if required
            if (
                move.l10n_mx_cfdi_auto
                and move.move_type == "out_invoice"
                and move.cfdi_required
                and move.cfdi_document_id.state != "published"
            ):
                move.create_invoice_cfdi()

        return res

    def _post(self, soft=True):
        """Stamp customer credit notes when they are posted.

        ``action_post`` is not the only way to post them: "Reverse" with a full
        refund posts the credit note with ``_post(soft=False)`` and reconciles
        it right away.
        """
        self._l10n_mx_cfdi_check_issuer_company()
        posted = super()._post(soft=soft)
        posted._l10n_mx_cfdi_stamp_posted_refunds()
        return posted

    def _l10n_mx_cfdi_check_issuer_company(self):
        """Refuse to post a customer document with the issuer of another company.

        Its CFDI would carry the RFC of the other company. An issuer without a
        company is valid for any company.
        """
        for move in self.filtered(
            lambda m: (
                m.move_type in ("out_invoice", "out_refund")
                and m.cfdi_required
                and m.issuer_id.company_id
                and m.issuer_id.company_id != m.company_id
            )
        ):
            raise UserError(
                self.env._(
                    "The issuer %(issuer)s belongs to %(issuer_company)s, not to "
                    "%(company)s, the company of %(move)s.",
                    issuer=move.issuer_id.display_name,
                    issuer_company=move.issuer_id.company_id.display_name,
                    company=move.company_id.display_name,
                    move=move.display_name,
                )
            )

    def write(self, vals):
        """Changing the company of a draft customer document changes its issuer."""
        res = super().write(vals)
        if "company_id" in vals:
            for move in self.filtered(
                lambda m: (
                    m.move_type in ("out_invoice", "out_refund")
                    and m.state == "draft"
                    and m._l10n_mx_cfdi_issuer_of_other_company()
                )
            ):
                move.issuer_id = self._l10n_mx_cfdi_company_issuer(move.company_id)
        return res

    def _l10n_mx_cfdi_stamp_posted_refunds(self):
        """Stamp the credit notes in ``self`` that require a CFDI, with or
        without a balance left.

        The credit note is related to the CFDI of the invoice it reverses
        (``reversed_entry_id``) or to the relation set by hand. One without any
        of them, such as a discount, is stamped when it is fully reconciled.
        """
        for refund in self.filtered(
            lambda m: (
                m.move_type == "out_refund"
                and m.state == "posted"
                and m.l10n_mx_cfdi_auto
                and m.cfdi_required
                and not m._l10n_mx_cfdi_published_refund_cfdi()
                and not m._l10n_mx_cfdi_refund_stamped_on_reconcile()
            )
        ):
            refund.create_refund_cfdi()

    def _l10n_mx_cfdi_create_compensation_cfdi(self, partial):
        """Stamp the compensation of this invoice paid by a credit note balance.

        A hook: a module that stamps later than the reconciliation (e.g. a
        point of sale) can skip it here and call
        ``partial._l10n_mx_cfdi_create_payment_cfdi("17", date)`` then.
        """
        self.ensure_one()
        return partial._l10n_mx_cfdi_create_payment_cfdi(
            "17", fields.Date.context_today(self)
        )

    def _l10n_mx_cfdi_published_refund_cfdi(self):
        self.ensure_one()
        return self.related_cert_ids.filtered_domain(
            [("type", "=", "E"), ("state", "=", "published")]
        )

    def _l10n_mx_cfdi_refund_stamped_on_reconcile(self):
        """Whether the credit note has no origin to relate its CFDI to.

        Without a relation set by hand nor a stamped invoice it reverses, the
        income CFDIs come from the reconciliations, so it is stamped then.
        """
        self.ensure_one()
        return (
            not self.cfdi_document_relation_type
            and not self._l10n_mx_cfdi_refund_origin_cfdis()
        )

    @api.model
    def _l10n_mx_cfdi_income_cfdi_domain(self):
        return [("state", "=", "published"), ("type", "=", "I"), ("uuid", "!=", False)]

    def _l10n_mx_cfdi_refund_origin_cfdis(self):
        """Income CFDIs of the invoice this credit note reverses."""
        self.ensure_one()
        return self.reversed_entry_id.related_cert_ids.filtered_domain(
            self._l10n_mx_cfdi_income_cfdi_domain()
        )

    def _l10n_mx_cfdi_refund_reconciled_cfdis(self):
        """Income CFDIs of the invoices this credit note is reconciled with."""
        self.ensure_one()
        receivables = self.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable"
        )
        partial_reconcile = self.env["account.partial.reconcile"].search(
            [("debit_move_id", "in", receivables.ids)]
        )
        partial_reconcile |= (
            receivables.matched_debit_ids + receivables.matched_credit_ids
        )
        move_lines = partial_reconcile.credit_move_id + partial_reconcile.debit_move_id
        return move_lines.move_id.related_cert_ids.filtered_domain(
            self._l10n_mx_cfdi_income_cfdi_domain()
        )

    def _l10n_mx_edi_cfdi_invoice_append_addenda(self, cfdi, addenda):
        """Append an addenda block to a signed CFDI (Enterprise-compatible).

        :param cfdi: The stamped CFDI as bytes or str.
        :param addenda: ``ir.ui.view`` QWeb template marked as addenda.
        :return: CFDI bytes including the addenda.
        """
        self.ensure_one()
        if isinstance(cfdi, str):
            cfdi = cfdi.encode("utf-8")

        addenda_values = {"record": self, "cfdi": cfdi}
        rendered = (
            self.env["ir.qweb"]._render(addenda.id, values=addenda_values).strip()
        )
        if not rendered:
            return cfdi

        cfdi_node = etree.fromstring(cfdi)
        addenda_node = etree.fromstring(rendered)
        version = cfdi_node.get("Version") or "4.0"
        ns = f"http://www.sat.gob.mx/cfd/{version[0]}"

        # Add a root node Addenda if not specified explicitly by the user.
        if addenda_node.tag != f"{{{ns}}}Addenda":
            node = etree.Element(etree.QName(ns, "Addenda"))
            node.append(addenda_node)
            addenda_node = node

        cfdi_node.append(addenda_node)
        return etree.tostring(
            cfdi_node, pretty_print=True, xml_declaration=True, encoding="UTF-8"
        )

    def _l10n_mx_edi_cfdi_apply_partner_addenda(self, document):
        """Rewrite document XML with partner addenda after a successful stamp."""
        self.ensure_one()
        addenda = (
            self.partner_id.l10n_mx_edi_addenda
            or self.commercial_partner_id.l10n_mx_edi_addenda
        )
        if not addenda or not document.xml_file:
            return
        cfdi_bytes = document.xml_file.content
        new_cfdi = self._l10n_mx_edi_cfdi_invoice_append_addenda(cfdi_bytes, addenda)
        if new_cfdi:
            document.xml_file = BinaryBytes(new_cfdi)

    def _l10n_mx_cfdi_post_document_attachments(self, document):
        """Post stamped XML/PDF on this record's chatter.

        Prefer files already stored on the document. If the PAC returned XML but
        no PDF, try PAC recover only (skip QWeb report rendering here — that is
        handled by ``_compute_download_files_if_needed`` on demand).
        """
        self.ensure_one()
        if not document.pdf_file and document.tracking_id:
            try:
                res = document.issuer_id.service_id.sudo().get_cfdi_pdf(
                    document.tracking_id
                )
                if res.get("Content"):
                    document.pdf_file = BinaryBytes(base64.b64decode(res["Content"]))
                    document.pdf_filename = (
                        document.pdf_filename
                        or f"{document.name or document.uuid or document.id}.pdf"
                    )
            except Exception:
                _logger.debug(
                    "Could not recover PDF for chatter on %s",
                    document.display_name,
                    exc_info=True,
                )
        if not document.xml_file and document.tracking_id:
            try:
                res = document.issuer_id.service_id.sudo().get_cfdi_xml(
                    document.tracking_id
                )
                content = res.get("Content") or b""
                if content:
                    if isinstance(content, str):
                        content = content.encode("utf-8")
                    document.xml_file = BinaryBytes(content)
                    document.xml_filename = (
                        document.xml_filename
                        or f"{document.name or document.uuid or document.id}.xml"
                    )
            except Exception:
                _logger.debug(
                    "Could not recover XML for chatter on %s",
                    document.display_name,
                    exc_info=True,
                )

        attachment_vals = []
        if document.xml_file:
            attachment_vals.append(
                {
                    "name": document.xml_filename
                    or f"{document.uuid or document.id}.xml",
                    "raw": document.xml_file,
                    "res_model": self._name,
                    "res_id": self.id,
                    "type": "binary",
                    "mimetype": "application/xml",
                }
            )
        if document.pdf_file:
            attachment_vals.append(
                {
                    "name": document.pdf_filename
                    or f"{document.uuid or document.id}.pdf",
                    "raw": document.pdf_file,
                    "res_model": self._name,
                    "res_id": self.id,
                    "type": "binary",
                    "mimetype": "application/pdf",
                }
            )
        if not attachment_vals:
            return
        attachments = self.env["ir.attachment"].create(attachment_vals)
        self.message_post(
            body=self.env._("CFDI published"),
            attachment_ids=attachments.ids,
        )

    def create_invoice_cfdi(self):
        """
        Create the CFDI
        """
        self.ensure_one()

        self._validate_invoice_cfdi_required_fields()
        self._validate_cfdi_relation_fields()
        self._l10n_mx_cfdi_check_receiver_not_on_sat_blacklist()

        cert = self.env["l10n_mx_cfdi.document"].create(
            {
                "type": "I",
                "issuer_id": self.issuer_id.id,
                "receiver_id": self.receiver_id.id,
                "related_invoice_id": self.id,
            }
        )

        try:
            cert.publish(self._gather_invoice_cfdi_data())
        except Exception:
            cert.unlink()
            raise
        # Stamped: from here on nothing may drop the document.
        self.update({"related_cert_ids": [(4, cert.id)]})
        cert._l10n_mx_cfdi_after_stamp(
            self,
            [
                lambda: self._l10n_mx_edi_cfdi_apply_partner_addenda(cert),
                lambda: self._register_cfdi_document_relations(
                    cert,
                    self.cfdi_document_relations,
                    self.cfdi_document_relation_type,
                ),
                lambda: self._l10n_mx_cfdi_post_document_attachments(cert),
            ],
        )

    def _validate_invoice_cfdi_required_fields(self):
        """
        Validate the CFDI required fields
        """
        self.ensure_one()
        err_msg = ""

        # validate issuer
        if not self.issuer_id:
            err_msg += "- No se ha definido el emisor\n"

        # validate partner data
        if not self.receiver_id.vat:
            err_msg += "- No se ha definido el RFC del receptor\n"

        if not self.receiver_id.tax_regime:
            err_msg += "- No se ha definido el régimen fiscal del receptor\n"

        if not self.receiver_id.zip and self.receiver_id.vat != "XAXX010101000":
            err_msg += "- No se ha definido el código postal del receptor\n"

        if not self.cfdi_use_id:
            err_msg += "- No se ha definido el uso del CFDI\n"

        if not self.payment_method_id:
            err_msg += "- No se ha definido el método de pago\n"

        if not self.payment_form_id:
            err_msg += "- No se ha definido la forma de pago\n"

        err_msg += self.validate_invoice_items_for_cfdi_generation()

        if err_msg:
            raise ValidationError(self.env._("Cannot generate the CFDI:\n") + err_msg)

    def _l10n_mx_cfdi_receiver_rfc(self):
        self.ensure_one()
        partner = self.receiver_id or self.partner_id
        return (partner.vat or "").replace(" ", "").replace("-", "").upper()

    def _l10n_mx_cfdi_sat_69b_status(self, rfc):
        """Return the SAT 69-B status for ``rfc``, or None if not listed."""
        return self.env["l10n_mx_cfdi_account.sat_69b"]._status(rfc)

    def _l10n_mx_cfdi_check_receiver_not_on_sat_blacklist(self):
        """Block signing when the customer RFC is on SAT list 69-B."""
        self.ensure_one()
        if not self.company_id.l10n_mx_cfdi_sat_69b_check:
            return
        rfc = self._l10n_mx_cfdi_receiver_rfc()
        if not rfc or rfc in SAT_69B_GENERIC_RFCS:
            return
        try:
            status = self._l10n_mx_cfdi_sat_69b_status(rfc)
        except Exception as err:
            _logger.exception("Could not verify SAT list 69-B for RFC %s", rfc)
            raise UserError(
                self.env._(
                    "Could not verify SAT list 69-B for customer RFC %(rfc)s.",
                    rfc=rfc,
                )
            ) from err
        if status is None:
            return
        status_name = status.value if hasattr(status, "value") else str(status)
        if status_name in SAT_69B_BLOCKED_STATUSES:
            raise UserError(
                self.env._(
                    "Cannot sign the CFDI: customer RFC %(rfc)s is on SAT "
                    "list 69-B (%(status)s).",
                    rfc=rfc,
                    status=status_name,
                )
            )

    def _l10n_mx_cfdi_invoice_exportacion_complemento(self):
        """Return ``(exportacion, complemento)`` for the invoice CFDI.

        Extensions (e.g. Comercio Exterior) may override this hook.
        """
        return "01", None

    def _gather_invoice_cfdi_data(self):
        receiver = {
            "Name": self.receiver_id.name,
            "Rfc": self.receiver_id.vat,
            "CfdiUse": self.cfdi_use_id.code,
            "FiscalRegime": self.receiver_id.tax_regime.code,
            "TaxZipCode": self.receiver_id.zip,
        }
        fecha = self._format_cfdi_date_str(self.invoice_date)
        global_information = None
        if self.receiver_id.vat == "XAXX010101000":
            global_information = self._l10n_mx_cfdi_global_information(fecha)
            receiver["TaxZipCode"] = self.issuer_id.zip
            receiver["FiscalRegime"] = "616"

        exportacion, complemento = self._l10n_mx_cfdi_invoice_exportacion_complemento()
        moneda, tipo_cambio = self._l10n_mx_cfdi_currency_data()
        return cfdi_builder.build_comprobante(
            issuer=self.issuer_id,
            receiver=receiver,
            conceptos=self.gather_invoice_cfdi_items_data(),
            tipo_de_comprobante="I",
            lugar_expedicion=self.issuer_id.zip,
            moneda=moneda,
            tipo_cambio=tipo_cambio,
            forma_pago=self.payment_form_id.code,
            metodo_pago=self.payment_method_id.code,
            fecha=fecha,
            informacion_global=global_information,
            cfdi_relacionados=self._get_cfdi_relacionados(),
            exportacion=exportacion,
            complemento=complemento,
        )

    def _validate_cfdi_relation_fields(self):
        """Ensure relation type and related CFDIs are set together."""
        self.ensure_one()
        if self.cfdi_document_relations and not self.cfdi_document_relation_type:
            raise ValidationError(
                self.env._(
                    "You must set a relation type when related CFDIs are selected."
                )
            )
        if self.cfdi_document_relation_type and not self.cfdi_document_relations:
            raise ValidationError(
                self.env._(
                    "You must add at least one related CFDI when a relation "
                    "type is set."
                )
            )

    def _get_cfdi_relacionados(self):
        """Build satcfdi CfdiRelacionados from manual invoice relation fields."""
        self.ensure_one()
        if not self.cfdi_document_relation_type:
            return None
        if not self.cfdi_document_relations:
            raise ValidationError(
                self.env._(
                    "You must add at least one related CFDI when a relation "
                    "type is set."
                )
            )
        missing_uuid = self.cfdi_document_relations.filtered(lambda d: not d.uuid)
        if missing_uuid:
            raise ValidationError(
                self.env._(
                    "Related CFDIs must be published and have a UUID: %s",
                    ", ".join(missing_uuid.mapped("display_name")),
                )
            )
        return cfdi40.CfdiRelacionados(
            tipo_relacion=self.cfdi_document_relation_type.code,
            cfdi_relacionado=list(self.cfdi_document_relations.mapped("uuid")),
        )

    def _register_cfdi_document_relations(self, cert, related_docs, relation_type):
        """Persist Odoo CFDI document relations after a successful stamp."""
        if not related_docs or not relation_type:
            return
        cert.write(
            {
                "related_document_ids": [
                    (
                        0,
                        0,
                        {
                            "source_id": cert.id,
                            "target_id": related_cfdi.id,
                            "relation_type_id": relation_type.id,
                        },
                    )
                    for related_cfdi in related_docs
                ]
            }
        )

    def _add_related_cfdis_data_if_needed(self, cfdi_data):
        """Compatibility helper used by tests; mutates a dict payload."""
        related = self._get_cfdi_relacionados()
        if related is None:
            return
        cfdi_data["Relations"] = {
            "Type": self.cfdi_document_relation_type.code,
            "Cfdis": [
                {"Uuid": related_cfdi.uuid}
                for related_cfdi in self.cfdi_document_relations
            ],
        }

    def _l10n_mx_cfdi_currency_data(self):
        """Return ``(Moneda, TipoCambio)`` for the invoice or refund CFDI.

        The CFDI is issued in the document currency. For foreign currencies,
        TipoCambio is the MXN amount per unit of that currency (Anexo 20, up
        to 6 decimals). For MXN companies it is taken from the document's own
        rate, so that the CFDI and the journal entry use the same exchange
        rate; otherwise from the rate table to MXN at the invoice date.
        """
        self.ensure_one()
        currency = self.currency_id or self.company_currency_id
        mxn = self.env.ref("base.MXN")
        if currency == mxn:
            return currency.name, None
        if self.company_currency_id == mxn and self.invoice_currency_rate:
            rate = 1 / self.invoice_currency_rate
        else:
            rate = currency._get_conversion_rate(
                currency,
                mxn,
                self.company_id,
                self.invoice_date or fields.Date.context_today(self),
            )
        if not rate or rate <= 0:
            raise UserError(
                self.env._(
                    "Missing exchange rate from %(currency)s to MXN.",
                    currency=currency.name,
                )
            )
        tipo_cambio = Decimal(str(rate)).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )
        return currency.name, tipo_cambio

    def _format_cfdi_date_str(self, document_date):
        """
        Format the date to be used in the CFDI

        This method will add the time to the document_date to make it
        compatible with the CFDI format. Then will format the date to
        ISO 8601 format.

        SAT/PAC reject Fecha older than 72 hours at stamp time, so when the
        document date is more than two days in the past we use "now" in the
        user timezone instead of keeping the stale calendar day.
        """
        fixed_tz_recordset = self.with_context(tz=self.env.user.tz)
        now_utc = fields.Datetime.now()
        now_utc_tz = fields.Datetime.context_timestamp(fixed_tz_recordset, now_utc)

        if document_date and (now_utc_tz.date() - document_date).days > 2:
            # Outside the 72h stamp window — use current stamp time.
            document_dt = now_utc_tz.replace(tzinfo=None)
        else:
            document_dt = datetime.combine(document_date, now_utc_tz.time())

        return document_dt.strftime("%Y-%m-%dT%H:%M:%S")

    @api.model
    def _l10n_mx_cfdi_global_information(self, fecha):
        """InformacionGlobal of a CFDI to PUBLICO EN GENERAL, for its own date.

        The period is daily (``01``) and the month and year are those of the
        CFDI date, ``fecha`` (``YYYY-MM-DDTHH:MM:SS`` in the user's timezone,
        as ``_format_cfdi_date_str`` builds it). The server clock is in UTC:
        taking them from it put the next month on CFDIs issued in Mexico in the
        last hours of a month, and the next year on the 31st of December.
        """
        return {"Periodicity": "01", "Months": fecha[5:7], "Year": int(fecha[:4])}

    def gather_invoice_cfdi_items_data(self):
        """
        Gather the data for the CFDI items
        """
        self.ensure_one()

        lines_amounts = self._l10n_mx_cfdi_lines_amounts()
        cfdi_items_data = []
        for line in self.invoice_line_ids:
            if line.display_type != "product" or not line.product_id:
                continue

            cfdi_item_data = line.with_context(
                l10n_mx_cfdi_lines_amounts=lines_amounts
            )._gater_cfdi_item_data()
            cfdi_items_data.append(cfdi_item_data)

        return cfdi_items_data

    def _l10n_mx_cfdi_lines_amounts(self):
        """Amounts of each product line for its CFDI concept, as Odoo accounts them.

        Recomputing them from a unit price rounded to 2 decimals made the CFDI
        differ from the invoice by a few cents with discounts or price-included
        taxes. They come from Odoo's tax engine instead, so the concepts add up
        to the invoice, and each tax amount stays in the range the SAT accepts.

        :return: ``{line id: {"unit_price", "gross", "net", "taxes"}}``, in the
            invoice currency and without taxes: the unit price before the
            discount (6 decimals), the amounts before and after it, and
            ``taxes``, a list of ``{"tax", "base", "amount"}``.
        """
        self.ensure_one()
        AccountTax = self.env["account.tax"]
        company = self.company_id
        currency = self.currency_id
        lines = self.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        base_lines = [
            self._prepare_product_base_line_for_taxes_computation(line)
            for line in lines
        ]
        AccountTax._add_tax_details_in_base_lines(base_lines, company)
        AccountTax._round_base_lines_tax_details(base_lines, company)

        # The same lines without their discount give the amount before it.
        undiscounted_lines = []
        for line in lines:
            base_line = self._prepare_product_base_line_for_taxes_computation(line)
            base_line["discount"] = 0.0
            undiscounted_lines.append(base_line)
        AccountTax._add_tax_details_in_base_lines(undiscounted_lines, company)
        raw_gross_amounts = {
            base_line["record"].id: base_line["tax_details"][
                "raw_total_excluded_currency"
            ]
            for base_line in undiscounted_lines
        }

        lines_amounts = {}
        entries_per_tax = defaultdict(list)
        for base_line in base_lines:
            line = base_line["record"]
            tax_details = base_line["tax_details"]
            net = currency.round(
                tax_details["total_excluded_currency"]
                + tax_details["delta_total_excluded_currency"]
            )
            taxes = []
            for tax_data in tax_details["taxes_data"]:
                entry = {
                    "tax": tax_data["tax"],
                    "base": tax_data["base_amount_currency"],
                    "amount": tax_data["tax_amount_currency"],
                }
                taxes.append(entry)
                entries_per_tax[tax_data["tax"]].append(entry)
            raw_gross = raw_gross_amounts[line.id]
            gross = max(currency.round(raw_gross), net) if line.discount else net
            quantity = line.quantity or 1.0
            # The concept amount is quantity x unit price, rounded half to even
            # by satcfdi: keep the unit price of the line when it gives back the
            # same amount.
            unit_price = json_float_round(raw_gross / quantity, 6)
            amount = (Decimal(str(quantity)) * Decimal(str(unit_price))).quantize(
                Decimal(10) ** -currency.decimal_places, rounding=ROUND_HALF_EVEN
            )
            if currency.compare_amounts(float(amount), gross):
                unit_price = json_float_round(gross / quantity, 6)
            lines_amounts[line.id] = {
                "unit_price": unit_price,
                "gross": gross,
                "net": net,
                "taxes": taxes,
            }

        for tax, entries in entries_per_tax.items():
            if tax.amount_type == "percent":
                self._l10n_mx_cfdi_fit_tax_amounts(entries, tax.amount / 100, currency)
        return lines_amounts

    @api.model
    def _l10n_mx_cfdi_fit_tax_amounts(self, entries, rate, currency):
        """Keep each tax amount within the limits the SAT computes from its base.

        The SAT accepts from (base - half a cent) x rate, truncated, to
        (base + half a cent) x rate, rounded up. With 'round_globally', Odoo can
        move the cent of the global rounding past them, so that cent goes to
        another line of the same tax with room for it: the total does not change.

        :param entries: the amounts of one tax in the lines of an invoice, as
            dicts with its ``base`` and rounded ``amount``; ``amount`` is updated.
        :param rate: the rate of the tax, as a fraction (0.16).
        """
        unit = Decimal(str(currency.rounding))
        rate = abs(Decimal(str(rate)))
        total = sum(entry["amount"] for entry in entries)
        sign = -1 if total < 0 else 1
        exact, low, high, cents = [], [], [], []
        for entry in entries:
            base = abs(Decimal(str(entry["base"])))
            exact.append(base * rate / unit)
            low.append(int(((base - unit / 2) * rate / unit).to_integral(ROUND_FLOOR)))
            high.append(
                int(((base + unit / 2) * rate / unit).to_integral(ROUND_CEILING))
            )
            amount = round(abs(entry["amount"]) / currency.rounding)
            cents.append(min(max(amount, low[-1]), high[-1]))

        delta = round(abs(total) / currency.rounding) - sum(cents)
        if delta:
            step = 1 if delta > 0 else -1
            candidates = [
                index
                for index in range(len(entries))
                if (
                    cents[index] < high[index]
                    if step > 0
                    else cents[index] > low[index]
                )
            ]
            # The lines closest to the next cent take it first.
            candidates.sort(key=lambda index: (exact[index] - cents[index]) * step)
            for index in candidates[::-1][: abs(delta)]:
                cents[index] += step
        for entry, value in zip(entries, cents, strict=True):
            entry["amount"] = sign * currency.round(value * currency.rounding)

    def gater_invoice_cfdi_item_data(self, line):
        """Gather the data for a CFDI item.
        :param line: The invoice line
        :return: The CFDI item data
        """

        cfdi_item_data = line._gater_cfdi_item_data()

        return cfdi_item_data

    def validate_invoice_items_for_cfdi_generation(self):
        err_msg = ""
        # validate invoice items
        for line in self.line_ids:
            if not line.product_id:
                continue

            if not line.product_id.l10n_mx_cfdi_product_code_id:
                err_msg += self.env._(
                    "- The product code has not been defined for the product %s\n",
                    line.product_id.name,
                )

            if not line.product_id.l10n_mx_cfdi_product_measurement_unit_id:
                err_msg += self.env._(
                    "- The unit of measure has not been defined for the product %s\n",
                    line.product_id.name,
                )

        return err_msg

    @api.model
    def _gather_invoice_cfdi_item_taxes_data(self, line, discount):
        """Gather the taxes data for a CFDI item."""

        price_unit_wo_discount = line.price_unit - discount

        taxes = []
        for tax_id in line.tax_ids:
            computed_tax = tax_id.compute_all(
                price_unit_wo_discount,
                quantity=line.quantity,
                currency=line.currency_id,
            )
            tax_rate = (
                tax_id.amount / 100
                if tax_id.amount_type == "percent"
                else tax_id.amount
            )
            tax_total = (
                computed_tax["taxes"][0]["amount"] if computed_tax["taxes"] else 0
            )
            taxes.append(
                {
                    "Name": tax_id.extract_l10n_mx_tax_code(),
                    "Rate": tax_rate,
                    "IsRetention": tax_id.extract_is_retention(),
                    "Base": computed_tax["total_excluded"],
                    "Total": tax_total,
                }
            )
        return taxes

    def prepare_invoice_cfdi_total_taxes(self):
        self.ensure_one()

        total_taxes = {}
        for line in self.line_ids:
            if line.tax_line_id:
                tax_id = line.tax_line_id
                tax_code = tax_id.extract_l10n_mx_tax_code()
                if not tax_code:
                    raise UserError(
                        self.env._(
                            "The tax code for tax %s is not defined.",
                            tax_id.name,
                        )
                    )

                tax_rate = abs(
                    tax_id.amount / 100
                    if tax_id.amount_type == "percent"
                    else tax_id.amount
                )
                is_retention = tax_id.extract_is_retention()
                factor_type = tax_id.l10n_mx_factor_type or "Tasa"
                key = (tax_code, is_retention, factor_type)

                if key in total_taxes:
                    total_taxes[key]["Base"] += line.tax_base_amount
                    total_taxes[key]["Total"] += line.price_total
                else:
                    total_taxes[key] = {
                        "Name": tax_code,
                        "FactorType": factor_type,
                        "Rate": tax_rate,
                        "IsRetention": is_retention,
                        "Base": line.tax_base_amount,
                        "Total": line.price_total,
                    }

        # prepare float values to be serialized as JSON
        for v in total_taxes.values():
            v["Base"] = json_float_round(v["Base"], 2)
            v["Total"] = json_float_round(v["Total"], 2)

        return list(total_taxes.values())

    def button_draft(self):
        for rec in self:
            if rec.l10n_mx_cfdi_auto:
                published_related_cfdi = rec.related_cert_ids.filtered_domain(
                    [("state", "=", "published")]
                )
                if len(published_related_cfdi) > 0 and rec.move_type != "in_invoice":
                    # show CFDI cancel dialog
                    return (
                        rec.env.ref("l10n_mx_cfdi_account.document_cancel_action")
                        .sudo()
                        .read()[0]
                    )

        return super().button_draft()

    def create_refund_cfdi(self):
        """
        Create CFDI of type 'E' (Egreso).

        Manual CFDI relations on the refund (PR #77 style) take precedence.
        Otherwise it is related, with TipoRelacion 01 (credit note), to the
        income CFDIs of the invoice it reverses (``reversed_entry_id``), and
        only without one, to those of the invoices it is reconciled with. Its
        balance may be applied to another invoice: that is a payment of that
        invoice, not the origin of the credit note.
        """
        for refund in self:
            refund._validate_cfdi_relation_fields()
            refund._l10n_mx_cfdi_check_receiver_not_on_sat_blacklist()
            items_data = refund.gather_invoice_cfdi_items_data()

            relation_type = refund.cfdi_document_relation_type
            related_cfdis = refund.cfdi_document_relations
            cfdi_relacionados = refund._get_cfdi_relacionados()

            if cfdi_relacionados is None:
                related_cfdis = (
                    refund._l10n_mx_cfdi_refund_origin_cfdis()
                    or refund._l10n_mx_cfdi_refund_reconciled_cfdis()
                )
                relation_type = self.env.ref("l10n_mx_catalogs.c_tipo_relacion_1")
                if related_cfdis:
                    cfdi_relacionados = cfdi40.CfdiRelacionados(
                        tipo_relacion=relation_type.code,
                        cfdi_relacionado=list(related_cfdis.mapped("uuid")),
                    )

            if not cfdi_relacionados:
                raise UserError(
                    self.env._(
                        "Cannot generate a credit note CFDI without related "
                        "income CFDIs. Reconcile the credit note with the "
                        "original invoice, or set Relation Type and Related "
                        "CFDIs on the CFDI tab."
                    )
                )

            receiver_partner = refund.receiver_id or refund.partner_id
            receiver = {
                "Name": receiver_partner.name,
                "Rfc": receiver_partner.vat,
                "CfdiUse": refund.cfdi_use_id.code,
                "FiscalRegime": receiver_partner.tax_regime.code,
                "TaxZipCode": receiver_partner.zip,
            }
            fecha = refund._format_cfdi_date_str(refund.invoice_date)
            if receiver_partner.vat == "XAXX010101000":
                # No InformacionGlobal: it belongs to the global Ingreso CFDI,
                # and Finkok rejects a credit note that carries it (CFDI40130).
                # The credit note is related to its invoice, which has it.
                receiver["TaxZipCode"] = refund.issuer_id.zip
                receiver["FiscalRegime"] = "616"

            moneda, tipo_cambio = refund._l10n_mx_cfdi_currency_data()
            cfdi = cfdi_builder.build_comprobante(
                issuer=refund.issuer_id,
                receiver=receiver,
                conceptos=items_data,
                tipo_de_comprobante="E",
                lugar_expedicion=refund.issuer_id.zip,
                moneda=moneda,
                tipo_cambio=tipo_cambio,
                forma_pago=refund.payment_form_id.code,
                metodo_pago=refund.payment_method_id.code,
                fecha=fecha,
                cfdi_relacionados=cfdi_relacionados,
            )

            refund_cfdi = self.env["l10n_mx_cfdi.document"].create(
                {
                    "type": "E",
                    "issuer_id": refund.issuer_id.id,
                    "receiver_id": refund.receiver_id.id,
                    "related_invoice_id": refund.id,
                }
            )

            try:
                refund_cfdi.publish(cfdi)
            except Exception:
                refund_cfdi.unlink()
                raise
            # Stamped: from here on nothing may drop the document.
            refund.update({"related_cert_ids": [(4, refund_cfdi.id)]})
            refund_cfdi._l10n_mx_cfdi_after_stamp(
                refund,
                [
                    functools.partial(
                        refund._l10n_mx_edi_cfdi_apply_partner_addenda, refund_cfdi
                    ),
                    functools.partial(
                        refund._register_cfdi_document_relations,
                        refund_cfdi,
                        related_cfdis,
                        relation_type,
                    ),
                    functools.partial(
                        refund._l10n_mx_cfdi_post_document_attachments, refund_cfdi
                    ),
                    functools.partial(
                        refund._l10n_mx_cfdi_link_to_related_invoices,
                        refund_cfdi,
                        related_cfdis,
                    ),
                ],
            )

    @api.model
    def _l10n_mx_cfdi_link_to_related_invoices(self, refund_cfdi, related_cfdis):
        for cfdi_doc in related_cfdis:
            if cfdi_doc.related_invoice_id:
                cfdi_doc.related_invoice_id.related_cert_ids |= refund_cfdi

    def _add_global_information_to_cfdi_if_required(self, cfdi_data):
        """Legacy helper kept for callers that still edit dict payloads."""
        if self.receiver_id.vat == "XAXX010101000":
            fecha = cfdi_data.get("Date") or self._format_cfdi_date_str(
                self.invoice_date
            )
            cfdi_data["GlobalInformation"] = self._l10n_mx_cfdi_global_information(
                fecha
            )

            cfdi_data["Receiver"]["TaxZipCode"] = self.issuer_id.zip
            cfdi_data["Receiver"]["FiscalRegime"] = "616"

    def _get_name_invoice_report(self):
        self.ensure_one()
        if self.company_id.account_fiscal_country_id.code == "MX":
            return "l10n_mx_cfdi_account.report_invoice_document"

        return super()._get_name_invoice_report()

    def action_load_from_attachment(self):
        self.ensure_one()

        # find xml attachment
        xml_attachment = self.env["ir.attachment"].search(
            [
                ("res_model", "=", "account.move"),
                ("res_id", "=", self.id),
                ("mimetype", "=", "application/xml"),
            ],
            limit=1,
        )

        if not xml_attachment:
            raise UserError(self.env._("No XML attachment found for this invoice."))

        # decode attachment
        xml = xml_attachment.raw.content

        cfdi = self._parse_cfdi_xml(xml)
        cfdi.xml_file = BinaryBytes(xml)

        self.related_cert_ids |= cfdi

    def _parse_cfdi_xml(self, xml):
        # parse CFDI XML
        root = etree.fromstring(xml)
        namespaces = root.nsmap

        # add tfd namespace
        namespaces["tfd"] = "http://www.sat.gob.mx/TimbreFiscalDigital"

        cfdi_data = {
            "type": root.attrib["TipoDeComprobante"],
            "serie": root.attrib.get("Serie", ""),
            "folio": root.attrib.get("Folio", ""),
            "state": "published",
            "related_invoice_id": self.id,
        }

        # get uuid
        timbre_fiscal = root.find(
            "./cfdi:Complemento/tfd:TimbreFiscalDigital", namespaces
        )
        cfdi_data["uuid"] = timbre_fiscal.attrib["UUID"]

        issuer_id = self._resolve_issuer_from_xml(namespaces, root)
        cfdi_data["issuer_id"] = issuer_id.id
        self.issuer_id = issuer_id

        receiver_id, cfdi_use = self._resolve_receiver_data_from_xml(namespaces, root)
        cfdi_data["receiver_id"] = receiver_id.id
        cfdi_use_model = self.env["l10n_mx_catalogs.c_uso_cfdi"]
        cfdi_use = cfdi_use_model.search([("code", "=", cfdi_use)], limit=1)

        self.receiver_id = receiver_id
        self.cfdi_use_id = cfdi_use

        # create or update cfdi document
        cfdi_document_model = self.env["l10n_mx_cfdi.document"]
        document = cfdi_document_model.search(
            [("uuid", "=", cfdi_data["uuid"])], limit=1
        )
        if document:
            document.write(cfdi_data)
        else:
            document = cfdi_document_model.create(cfdi_data)

        self.cfdi_document_id = document
        self.cfdi_required = True

        # resolve payment form
        payment_form_model = self.env["l10n_mx_catalogs.c_forma_pago"]
        payment_form_code = root.attrib["FormaPago"]
        self.payment_form_id = payment_form_model.search(
            [("code", "=", payment_form_code)], limit=1
        )

        # resolve payment method
        payment_method_model = self.env["l10n_mx_catalogs.c_metodo_pago"]
        payment_method_code = root.attrib["MetodoPago"]
        self.payment_method_id = payment_method_model.search(
            [("code", "=", payment_method_code)], limit=1
        )

        return document

    def _resolve_receiver_data_from_xml(self, namespaces, root):
        # get receiver
        receiver = root.find("cfdi:Receptor", namespaces)
        receiver_id = self.env["res.partner"].search(
            [("vat", "=", receiver.attrib["Rfc"])], limit=1
        )
        if not receiver_id:
            raise UserError(
                self.env._(
                    "Cannot find the receptor of the certificate. RFC: %s",
                    receiver.attrib["Rfc"],
                )
            )

        cfdi_use = receiver.attrib["UsoCFDI"]
        return receiver_id, cfdi_use

    def _resolve_issuer_from_xml(self, namespaces, root):
        # get issuer
        issuer = root.find("cfdi:Emisor", namespaces)
        issuer_id = self.env["l10n_mx_cfdi.issuer"].search(
            [("vat", "=", issuer.attrib["Rfc"])],
            limit=1,
        )
        if not issuer_id:
            # find partner
            partner_id = self.env["res.partner"].search(
                [("vat", "=", issuer.attrib["Rfc"])],
                limit=1,
            )
            if not partner_id:
                raise UserError(
                    self.env._(
                        "Cannot find the partner who emitted the certificate. RFC: %s",
                        issuer.attrib["Rfc"],
                    )
                )

            # create issuer
            issuer_id = self.env["l10n_mx_cfdi.issuer"].create(
                {
                    "partner_id": partner_id.id,
                }
            )
        return issuer_id

    def action_generate_cfdi(self):
        self.ensure_one()

        if self.cfdi_document_id.state == "published":
            raise UserError(self.env._("The CFDI has been published."))

        if self.move_type == "out_invoice":
            self.create_invoice_cfdi()

        if self.move_type == "out_refund":
            if self.state != "posted":
                raise UserError(
                    self.env._("Confirm the credit note before generating its CFDI.")
                )
            # Its balance may be applied later or paid back: it does not
            # change the credit note CFDI.
            self.create_refund_cfdi()
