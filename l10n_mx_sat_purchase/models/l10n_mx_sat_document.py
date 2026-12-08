# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

import itertools
import logging
import re
from collections import defaultdict

from lxml import etree

from odoo import Command, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.tools import SQL, float_compare, float_round, format_date

from odoo.addons.l10n_mx_sat.services.sat_helpers import SAFE_XML_PARSER
from odoo.addons.l10n_mx_sat.services.sat_metadata import normalize_sat_status

_logger = logging.getLogger(__name__)

CFDI_TAX_CODE_TO_NAME = {"001": "ISR", "002": "IVA", "003": "IEPS"}
# Impuesto of the CFDI to l10n_mx_tax_type of the taxes
CFDI_TAX_CODE_TO_TYPE = {"001": "isr", "002": "iva", "003": "ieps"}

# Fields of the CFDIs, concepts and purchase order lines sent to the
# reconciliation screen
DOCUMENT_FIELDS = [
    "display_name",
    "uuid",
    "series",
    "folio_number",
    "issue_date",
    "total",
    "currency_code",
    "voucher_type",
    "vendor_bill_id",
    "purchase_order_ids",
    "purchase_match_state",
]
CONCEPT_FIELDS = [
    "sequence",
    "no_identificacion",
    "description",
    "product_service_code",
    "quantity",
    "unit_code",
    "unit_name",
    "price_unit",
    "amount",
    "discount_amount",
    "tax_amount",
    "tax_summary",
    "qty_matched",
    "qty_pending",
    "match_state",
    "no_purchase",
]
BILL_FIELDS = ["display_name", "ref", "invoice_date", "amount_total", "state"]
PURCHASE_LINE_FIELDS = [
    "order_id",
    "product_id",
    "name",
    "product_uom_id",
    "price_unit",
    "qty_invoiced",
    "qty_to_invoice",
]


def _normalize_ref(value):
    """Upper-case letters and digits of a bill reference, so ``MA-32197``,
    ``ma 32197`` and ``MA32197`` are the same reference."""
    return re.sub(r"[^0-9A-Z]", "", (value or "").upper())


def _to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class L10nMxSatDocument(models.Model):
    _inherit = "l10n_mx_sat.document"

    # Same definition as in l10n_mx_sat_vendor_bill so both modules share the column.
    vendor_bill_id = fields.Many2one(
        comodel_name="account.move",
        string="Vendor bill",
        readonly=True,
        copy=False,
    )
    purchase_concept_ids = fields.One2many(
        comodel_name="l10n_mx_sat.document.concept",
        inverse_name="document_id",
        string="Concepts",
    )
    purchase_match_ids = fields.One2many(
        comodel_name="l10n_mx_sat.purchase.match",
        inverse_name="document_id",
        string="Purchase Matches",
    )
    # Whole CFDI: the bill takes what is pending of these orders (see
    # ``_create_full_purchase_bill``) instead of the matches of the concepts
    purchase_order_ids = fields.Many2many(
        comodel_name="purchase.order",
        relation="l10n_mx_sat_document_purchase_order_rel",
        column1="document_id",
        column2="order_id",
        string="Purchase Orders of the Whole CFDI",
        readonly=True,
        copy=False,
    )
    purchase_match_state = fields.Selection(
        selection=[
            ("unmatched", "Not matched"),
            ("partial", "Partially matched"),
            ("ready", "Ready to bill"),
            ("billed", "Billed"),
        ],
        string="Purchase Reconciliation",
        compute="_compute_purchase_match_state",
    )

    @api.depends("series", "folio_number", "issuer_name", "total", "currency_code")
    def _compute_display_name(self):
        res = super()._compute_display_name()
        # Folio, issuer and total tell more than the UUID when picking a CFDI.
        for document in self.filtered(
            lambda d: d.document_kind == "cfdi" and d.has_xml
        ):
            folio = "-".join(filter(None, [document.series, document.folio_number]))
            amount = f"{document.total:,.2f} {document.currency_code or ''}".strip()
            document.display_name = " | ".join(
                filter(None, [folio, document.issuer_name, amount, document.uuid])
            )
        return res

    @api.depends(
        "vendor_bill_id",
        "purchase_order_ids",
        "purchase_concept_ids.quantity",
        "purchase_concept_ids.no_purchase",
        "purchase_concept_ids.match_ids.quantity",
        "purchase_concept_ids.match_state",
    )
    def _compute_purchase_match_state(self):
        # See ``_invalidate_purchase_states`` for what the depends miss
        full_ready = self.filtered(
            lambda d: d.purchase_order_ids and not d.vendor_bill_id
        )._get_full_purchase_ready()
        for document in self:
            concepts = document.purchase_concept_ids
            if document.vendor_bill_id:
                document.purchase_match_state = "billed"
            elif document.purchase_order_ids:
                document.purchase_match_state = (
                    "ready" if document in full_ready else "partial"
                )
            elif not concepts.match_ids and not any(concepts.mapped("no_purchase")):
                document.purchase_match_state = "unmatched"
            elif all(
                concept.match_state in ("matched", "billed", "no_purchase")
                for concept in concepts
            ):
                document.purchase_match_state = "ready"
            else:
                document.purchase_match_state = "partial"

    @api.model
    def _get_purchase_domain(self, company, partner=None, currency=None):
        """Domain of the received invoices and credit notes of ``company``
        that are not cancelled, optionally of ``partner`` in ``currency``.
        Nothing matches when the company or the partner has no RFC."""
        company_rfc = (company.vat or "").strip().upper()
        issuer_rfc = (
            partner and (partner.commercial_partner_id.vat or "").strip().upper()
        )
        if not company_rfc or (partner and not issuer_rfc):
            # The receiver or the issuer of the CFDI cannot be checked without RFC
            return [("id", "in", [])]
        domain = [
            ("company_id", "=", company.id),
            ("receiver_rfc", "=", company_rfc),
            ("document_kind", "=", "cfdi"),
            ("direction", "=", "received"),
            # Invoices (I) and credit notes (E)
            ("voucher_type", "in", ["I", "E"]),
            ("has_xml", "=", True),
            ("sat_status", "!=", "cancelled"),
        ]
        if partner:
            domain.append(("issuer_rfc", "=", issuer_rfc))
        if currency:
            domain.append(("currency_code", "=", currency.name))
        return domain

    @api.model
    def _get_selectable_domain(self, company, partner=None, currency=None):
        """Domain of the CFDIs of ``_get_purchase_domain`` that can still be
        linked to a vendor bill. Extension point: the CFDIs left out are not
        proposed as not billed in the reconciliation screen and cannot be
        matched nor billed (see ``_check_purchase_reconcilable``)."""
        return self._get_purchase_domain(company, partner, currency) + [
            ("vendor_bill_id", "=", False)
        ]

    # ------------------------------------------------------------------
    # Reconciliation with purchase orders: API of the reconciliation screen
    # ------------------------------------------------------------------

    @api.model
    def get_purchase_documents(
        self, partner_id, domain=None, limit=20, offset=0, selectable=False
    ):
        """Page of the CFDIs of the vendor ``partner_id`` received by the
        current company, newest first, filtered by ``domain``, with their
        reconciliation state, and the number of CFDIs of the search. With
        ``selectable``, only the ones that can still be billed (see
        ``_get_selectable_domain``); each one tells whether it can, in
        ``selectable``."""
        self._check_purchase_access()
        partner = self.env["res.partner"].browse(partner_id)
        get_domain = (
            self._get_selectable_domain if selectable else self._get_purchase_domain
        )
        search_domain = Domain(get_domain(self.env.company, partner)) & Domain(
            domain or []
        )
        documents = self.search(
            search_domain, limit=limit, offset=offset, order="issue_date desc, id desc"
        )
        selectable_ids = set(
            self.search(
                Domain(self._get_selectable_domain(self.env.company, partner))
                & Domain("id", "in", documents.ids)
            ).ids
        )
        records = documents.read(DOCUMENT_FIELDS)
        for values in records:
            values["selectable"] = values["id"] in selectable_ids
        return {"length": self.search_count(search_domain), "records": records}

    def get_purchase_concepts(self):
        """Concepts of the CFDI with their matched and pending quantities,
        read from its XML the first time."""
        self._check_purchase_access()
        return self._get_purchase_concepts().read(CONCEPT_FIELDS)

    def get_purchase_lines(self):
        """Purchase order lines of the issuer the CFDI can be matched with,
        oldest order first: lines pending to bill for an invoice, billed for a
        credit note, plus the ones of every match of the CFDI, billed ones
        included, so the screen can show the order and the prices of all of
        them.

        ``qty_available`` is what the CFDI can take, without the draft matches
        of other CFDIs; ``qty_matched`` the quantity matched with this CFDI,
        ``qty_pending`` what is left to match and ``uom_conflict_concept_ids``
        the concepts whose SAT unit does not convert to the unit of the line."""
        self._check_purchase_access()
        lines = self._get_purchase_lines()
        lines |= self.purchase_match_ids.purchase_line_id
        pending = self._get_purchase_line_pending(lines)
        matched = defaultdict(float)
        for match in self.purchase_match_ids.filtered(lambda m: m.state == "draft"):
            matched[match.purchase_line_id] += match.quantity
        concepts = self.purchase_concept_ids
        result = []
        for line, values in zip(lines, lines.read(PURCHASE_LINE_FIELDS), strict=True):
            values.update(
                qty_available=pending[line] + matched[line],
                qty_matched=matched[line],
                qty_pending=pending[line],
                uom_conflict_concept_ids=[
                    concept.id
                    for concept in concepts
                    if concept._has_uom_conflict(line)
                ],
            )
            result.append(values)
        return result

    def action_purchase_match(self, concept_ids, purchase_line_ids):
        """Match the concepts ``concept_ids`` of the CFDI with the purchase
        order lines ``purchase_line_ids``: each concept, in order, fills the
        lines, in order, with its pending quantity up to what they have
        pending. Return the ids of the matches created or increased."""
        self._check_purchase_reconcilable()
        concepts = self.purchase_concept_ids.filtered(
            lambda c: c.id in concept_ids
        ).sorted(lambda c: concept_ids.index(c.id))
        self._check_purchase_by_lines(concepts)
        lines = self._get_purchase_lines().filtered(
            lambda line: line.id in purchase_line_ids
        )
        lines = lines.sorted(lambda line: purchase_line_ids.index(line.id))
        matches = self._create_purchase_matches(concepts, lines)
        if not matches:
            raise UserError(
                self.env._(
                    "Nothing to match: the concepts have no quantity pending to "
                    "match or the purchase order lines have nothing pending."
                )
            )
        return matches.ids

    def action_purchase_suggest(self):
        """Match the pending concepts of the CFDI with the purchase order
        lines found by vendor code, description or price, as suggestions. A
        credit note looks first in the lines of the bills it relates to (see
        ``_get_related_bills``). Return the ids of the matches created or
        increased."""
        self._check_purchase_reconcilable()
        concepts = self._get_purchase_concepts().filtered(
            lambda c: not c.no_purchase and not c._is_matched()
        )
        lines = self._get_purchase_lines()
        pending = self._get_purchase_line_pending(lines)
        lines = lines.filtered(
            lambda line: float_compare(
                pending[line], 0, precision_rounding=line.product_uom_id.rounding
            )
            > 0
        )
        related = lines & self._get_related_bills().invoice_line_ids.purchase_line_id
        matches = self.env["l10n_mx_sat.purchase.match"]
        for concept in concepts:
            candidates = concept._find_candidate_lines(related)
            matches |= self._create_purchase_matches(
                concept,
                candidates or concept._find_candidate_lines(lines),
                suggested=True,
            )
        return matches.ids

    def action_purchase_unmatch(
        self, match_ids=None, concept_ids=None, purchase_line_ids=None
    ):
        """Remove draft matches of the CFDI: the matches ``match_ids``, every
        match of the concepts ``concept_ids`` and every match of the purchase
        order lines ``purchase_line_ids`` (a match in any of them goes). An
        empty list removes nothing; with no argument at all, every draft match
        of the CFDI goes."""
        self._check_purchase_access()
        self.ensure_one()
        matches = self.purchase_match_ids.filtered(lambda m: m.state == "draft")
        if any(ids is not None for ids in (match_ids, concept_ids, purchase_line_ids)):
            matches = matches.filtered(
                lambda m: m.id in (match_ids or [])
                or m.concept_id.id in (concept_ids or [])
                or m.purchase_line_id.id in (purchase_line_ids or [])
            )
        lines = matches.purchase_line_id
        matches.unlink()
        self._invalidate_purchase_states(lines)
        return True

    def action_purchase_create_bill(self):
        """Create the vendor bill (a credit note for a CFDI of type E) of the
        CFDI, with the prices of the CFDI and its XML attached, and return the
        action showing it (or a notification of why it cannot be billed, see
        ``_check_purchase_billable``): from its matches and its concepts
        without purchase order or, for a whole CFDI, from what is pending of
        its purchase orders (see ``_create_full_purchase_bill``)."""
        self._check_purchase_reconcilable()
        self._check_fiscal_folio_bills()
        if self.purchase_order_ids:
            pending = self._get_full_purchase_pending()
            matches = self.env["l10n_mx_sat.purchase.match"]
        else:
            matches = self._get_purchase_bill_matches()
        # Last check, the slow one; before learning the vendor codes, which a
        # rejection would keep
        rejection = self._check_purchase_billable()
        if rejection:
            return self._get_purchase_rejection_action(rejection)
        if self.purchase_order_ids:
            move = self._create_full_purchase_bill(pending)
            lines = self.purchase_order_ids.order_line
        else:
            if self.company_id.l10n_mx_sat_purchase_learn_vendor_code:
                self._learn_purchase_vendor_codes(matches)
            move = self._create_purchase_bill(matches)
            lines = matches.purchase_line_id
        self._link_vendor_bill(move)
        self._post_price_mismatch(move, matches)
        self._check_bill_total(move)
        self._invalidate_purchase_states(lines)
        # Last: the import of the attachment may commit, and everything else
        # must be done by then
        attachment = self.env["ir.attachment"].create(
            self._prepare_vendor_bill_attachment_vals()
        )
        self._attach_cfdi(move, attachment)
        return lines.order_id.action_view_invoice(move)

    def action_purchase_set_orders(self, order_ids):
        """Bill the CFDI whole against the purchase orders ``order_ids``
        instead of matching its concepts; no order goes back to matching them.
        Not for a credit note: it credits the lines it names."""
        self._check_purchase_reconcilable()
        orders = self.env["purchase.order"].browse(order_ids)
        if orders:
            if self.voucher_type == "E":
                raise UserError(
                    self.env._(
                        "A credit note is matched by lines: it credits the lines "
                        "it returns, not whole purchase orders."
                    )
                )
            if self.purchase_concept_ids.match_ids or any(
                self.purchase_concept_ids.mapped("no_purchase")
            ):
                raise UserError(
                    self.env._(
                        "Remove the matches and the concepts without purchase "
                        "order of the CFDI %s before billing it whole against "
                        "purchase orders.",
                        self.uuid,
                    )
                )
            if orders - self._get_purchase_lines().order_id:
                raise UserError(
                    self.env._(
                        "The CFDI %(uuid)s cannot be billed against %(orders)s: "
                        "they must be confirmed purchase orders of its issuer, in "
                        "its currency, with something pending to bill.",
                        uuid=self.uuid,
                        orders=", ".join(
                            (orders - self._get_purchase_lines().order_id).mapped(
                                "name"
                            )
                        ),
                    )
                )
        self._sat_write({"purchase_order_ids": [Command.set(orders.ids)]})
        return True

    def action_purchase_set_no_purchase(self, concept_ids, no_purchase=True):
        """Bill the concepts ``concept_ids`` of the CFDI without purchase
        order (see ``_prepare_no_purchase_line_vals``), or match them again."""
        self._check_purchase_reconcilable()
        self.purchase_concept_ids.filtered(lambda c: c.id in concept_ids).write(
            {"no_purchase": no_purchase}
        )
        return True

    def get_purchase_full_amounts(self):
        """Amounts of the whole CFDI: the total of the CFDI, the untaxed
        amount and the total of what is pending of its purchase orders, and
        whether something is pending within the total tolerance of the
        company: only then it can be billed."""
        self._check_purchase_access()
        self.ensure_one()
        pending = self._get_full_purchase_quantities()
        untaxed, total = self._get_full_purchase_amounts(pending)
        return {
            "untaxed": untaxed,
            "total": total,
            "cfdi_total": self.total,
            "within_tolerance": bool(pending)
            and self._is_within_total_tolerance(total),
        }

    def get_purchase_bills(self, limit=20):
        """Bills of the issuer without SAT CFDI the CFDI can be linked to (see
        ``_get_bills_to_link_domain``), in the order of
        ``_get_bills_to_link_order``, telling whether their reference is the
        one of the CFDI (``same_ref``) and whether their total is within the
        tolerance (``within_tolerance``): only then they are linked without
        confirming."""
        self._check_purchase_access()
        Move = self.env["account.move"]
        query = Move._search(self._get_bills_to_link_domain())
        query.order = SQL(", ").join(self._get_bills_to_link_order(query))
        query.limit = limit
        moves = Move.browse(query.get_result_ids())
        records = moves.read(BILL_FIELDS)
        currency = self._get_purchase_currency()
        for move, values in zip(moves, records, strict=True):
            values["same_ref"] = self._is_bill_ref(move)
            values["within_tolerance"] = self._is_within_total_tolerance(
                move.amount_total, currency
            )
        return records

    def _get_bills_to_link_order(self, query):
        """SQL terms ordering the bills to link of ``query``: the one with the
        fiscal folio of the CFDI (see ``_get_fiscal_folio_fields``) first,
        then the ones with its reference, then the closest by total, then by
        date. Extension point."""
        Move = self.env["account.move"]

        def field(name):
            return Move._field_to_sql(query.table, name, query)

        return [
            *(
                SQL(
                    "UPPER(COALESCE(%s, '')) != %s",
                    field(name),
                    (self.uuid or "").upper(),
                )
                for name in self._get_fiscal_folio_fields()
            ),
            SQL(
                "REGEXP_REPLACE(UPPER(COALESCE(%s, '')), '[^0-9A-Z]', '', 'g') "
                "NOT IN %s",
                field("ref"),
                tuple(self._get_bill_refs()),
            ),
            SQL("ABS(%s - %s)", field("amount_total"), self.total),
            SQL(
                "ABS(COALESCE(%s, %s) - %s)",
                field("invoice_date"),
                field("date"),
                self.issue_date and self.issue_date.date(),
            ),
            SQL("%s DESC", field("id")),
        ]

    def action_purchase_link_bill(self, move_id, force=False):
        """Link the CFDI to the bill ``move_id`` of its issuer, captured
        without CFDI, and attach its XML; the bill is not changed. Its total
        must be within the tolerance of the company, unless ``force``. The
        draft reconciliation of the CFDI (matches, concepts without purchase
        order, orders of the whole CFDI) is dropped: the bill is the one of
        the CFDI. Return the action showing the bill, or a notification of
        why the CFDI cannot be billed (see ``_check_purchase_billable``)."""
        self._check_purchase_reconcilable()
        move = self.env["account.move"].search(
            self._get_bills_to_link_domain() + [("id", "=", move_id)]
        )
        if not move:
            raise UserError(
                self.env._(
                    "The CFDI %s can only be linked to a bill (a credit note for "
                    "a CFDI of type E) of its issuer, in its currency, not "
                    "cancelled and without SAT CFDI.",
                    self.uuid,
                )
            )
        move.check_access("write")
        self._check_fiscal_folio_bills(move)
        if not force and not self._is_within_total_tolerance(move.amount_total):
            raise UserError(
                self.env._(
                    "The total of %(move)s (%(bill)s) differs from the total of "
                    "the CFDI %(uuid)s (%(cfdi)s) by more than the tolerance.",
                    move=move.display_name,
                    bill=move.currency_id.format(move.amount_total),
                    uuid=self.uuid,
                    cfdi=move.currency_id.format(self.total),
                )
            )
        rejection = self._check_purchase_billable()
        if rejection:
            return self._get_purchase_rejection_action(rejection)
        drafts = self.purchase_match_ids.filtered(lambda m: m.state == "draft")
        lines = drafts.purchase_line_id
        drafts.unlink()
        self.purchase_concept_ids.filtered("no_purchase").no_purchase = False
        self._sat_write({"purchase_order_ids": [Command.clear()]})
        # Before linking it, which may set the fiscal folio of the bill
        cfdi_in_bill = self._is_cfdi_in_bill(move)
        self._link_vendor_bill(move)
        move.message_post(body=self.env._("Bill linked to the SAT CFDI %s.", self.uuid))
        self._check_bill_total(move)
        self._invalidate_purchase_states(lines)
        action = self.env["purchase.order"].action_view_invoice(move)
        if cfdi_in_bill:
            return action
        attachment = self.env["ir.attachment"].create(
            self._prepare_vendor_bill_attachment_vals()
        )
        # Not a new bill: the decoders keep its lines
        self._attach_cfdi(move, attachment, new=False)
        return action

    def _is_cfdi_in_bill(self, move):
        """The CFDI is already in the bill ``move``: a field of
        ``_get_fiscal_folio_fields`` has its UUID (e.g. its XML uploaded by
        hand). Linking it does not attach the XML again."""
        self.ensure_one()
        uuid = (self.uuid or "").upper()
        return any(
            (move[name] or "").upper() == uuid
            for name in self._get_fiscal_folio_fields()
        )

    def action_open_purchase_reconcile(self):
        """Open the reconciliation screen on the CFDI and its vendor."""
        self._check_purchase_access()
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "l10n_mx_sat_purchase.action_purchase_reconcile"
        )
        action["context"] = {
            "l10n_mx_sat_purchase_partner_id": self._get_purchase_vendor().id,
            "l10n_mx_sat_purchase_document_id": self.id,
        }
        return action

    def _get_purchase_vendor(self):
        """Vendor of the RFC of the issuer of the CFDI."""
        self.ensure_one()
        partner = self.issuer_rfc and self.env["res.partner"].search(
            [("vat", "=ilike", self.issuer_rfc)], limit=1
        )
        if not partner:
            raise UserError(
                self.env._(
                    "There is no vendor with the RFC %s: create it to reconcile "
                    "its CFDIs with purchase orders.",
                    self.issuer_rfc,
                )
            )
        return partner.commercial_partner_id

    def _get_purchase_rejection_action(self, rejection):
        """Notification of why the CFDI cannot be billed."""
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("SAT CFDI"),
                "message": rejection,
                "type": "danger",
                "sticky": True,
            },
        }

    def _get_purchase_bill_matches(self):
        """Matches to bill: every concept of the CFDI is matched or billed
        without purchase order, and the lines can still take them."""
        concepts = self._get_purchase_concepts()
        if not concepts:
            raise UserError(
                self.env._("The CFDI %s has no concepts to bill.", self.uuid)
            )
        self._fit_purchase_matches(concepts.match_ids)
        pending = concepts.filtered(lambda c: not c.no_purchase and not c._is_matched())
        if pending:
            raise UserError(
                self.env._(
                    "Match every concept of the CFDI %(uuid)s before billing it. "
                    "Pending: %(concepts)s.",
                    uuid=self.uuid,
                    concepts=", ".join(pending.mapped("description")),
                )
            )
        matches = concepts.match_ids
        # The orders may have been billed since the concepts were matched
        matches._check_purchase_line()
        return matches

    def _get_full_purchase_lines(self):
        """Lines of the purchase orders of the whole CFDI."""
        return self.purchase_order_ids.order_line.filtered(
            lambda line: not line.display_type
        )

    def _get_full_purchase_quantities(self, drafts=None, lines=None):
        """Quantity to bill of each line of the purchase orders of the whole
        CFDI (``lines``, by default ``_get_full_purchase_lines``): what is
        pending to bill, less the draft matches of other CFDIs (``drafts``,
        see ``_get_draft_quantities``), when positive."""
        self.ensure_one()
        if lines is None:
            lines = self._get_full_purchase_lines()
        return {
            line: quantity
            for line, quantity in self._get_purchase_line_pending(lines, drafts).items()
            if float_compare(
                quantity, 0, precision_rounding=line.product_uom_id.rounding
            )
            > 0
        }

    def _get_full_purchase_ready(self):
        """The whole CFDIs with something pending of their purchase orders
        within the tolerance of their total: the ones to bill. At once: the
        lines of every order, their taxes and their drafts are read once."""
        lines = self._get_full_purchase_lines()
        lines.order_id.fetch()
        lines.tax_ids.fetch()
        # What compute_all reads of the products
        lines.product_id.product_tmpl_id.account_tag_ids.fetch(["id"])
        lines_by_order = defaultdict(lambda: lines.browse())
        for line in lines:
            lines_by_order[line.order_id] |= line
        drafts = self.env["l10n_mx_sat.purchase.match"]._get_draft_quantities(lines)
        currencies = {
            currency.name: currency
            for currency in self.env["res.currency"]
            .with_context(active_test=False)
            .search([("name", "in", list(set(self.mapped("currency_code"))))])
        }
        ready = self.browse()
        for document in self:
            pending = document._get_full_purchase_quantities(
                drafts,
                lines.browse().union(
                    *(lines_by_order[order] for order in document.purchase_order_ids)
                ),
            )
            if pending and document._is_within_total_tolerance(
                document._get_full_purchase_amounts(pending)[1],
                currencies.get(document.currency_code),
            ):
                ready |= document
        return ready

    def _get_full_purchase_pending(self):
        """Quantity to bill of each line of the purchase orders of the whole
        CFDI (see ``_get_full_purchase_quantities``). Raise when there is
        nothing, or when its total is not within the tolerance of the
        company of the total of the CFDI."""
        pending = self._get_full_purchase_quantities()
        orders = ", ".join(self.purchase_order_ids.mapped("name"))
        if not pending:
            raise UserError(
                self.env._("The purchase orders %s have nothing left to bill.", orders)
            )
        self._check_full_purchase_total(self._get_full_purchase_amounts(pending)[1])
        return pending

    def _check_full_purchase_total(self, total):
        """Raise unless ``total``, of what is pending of the purchase orders
        of the whole CFDI, is within the tolerance of the total of the CFDI."""
        if self._is_within_total_tolerance(total):
            return
        currency = self._get_purchase_currency()
        raise UserError(
            self.env._(
                "What is pending to bill of %(orders)s (%(amount)s) differs "
                "from the total of the CFDI %(uuid)s (%(cfdi)s) by more than "
                "the tolerance of %(tolerance)s: choose other purchase orders "
                "or match the CFDI by lines.",
                orders=", ".join(self.purchase_order_ids.mapped("name")),
                amount=currency.format(total),
                uuid=self.uuid,
                cfdi=currency.format(self.total),
                tolerance=currency.format(
                    self.company_id.l10n_mx_sat_purchase_total_tolerance
                ),
            )
        )

    def _get_full_purchase_amounts(self, pending):
        """Untaxed amount and total of the quantities ``pending`` (by
        purchase order line) at the prices and taxes of the orders."""
        untaxed = total = 0.0
        for line, quantity in pending.items():
            amounts = line.tax_ids.compute_all(
                line.price_unit * (1 - (line.discount or 0.0) / 100),
                currency=line.currency_id,
                quantity=quantity,
                product=line.product_id,
                partner=line.partner_id,
            )
            untaxed += amounts["total_excluded"]
            total += amounts["total_included"]
        return untaxed, total

    def _is_within_total_tolerance(self, total, currency=None):
        """Whether ``total``, in ``currency`` (the one of the CFDI by
        default), differs from the total of the CFDI by the total tolerance
        of its company at most: an existing bill matches the CFDI, a whole
        CFDI is ready to bill and it is linked to a bill without confirming."""
        currency = currency or self._get_purchase_currency()
        return (
            float_compare(
                abs(total - self.total),
                self.company_id.l10n_mx_sat_purchase_total_tolerance,
                precision_rounding=currency.rounding,
            )
            <= 0
        )

    def _get_purchase_currency(self):
        """Currency of the CFDI, or of its company when it is unknown."""
        self.ensure_one()
        return (
            self.env["res.currency"]
            .with_context(active_test=False)
            .search([("name", "=", self.currency_code)], limit=1)
            or self.company_id.currency_id
        )

    def _check_purchase_access(self):
        """Only the users who reconcile CFDIs with purchases use the API."""
        self.env["l10n_mx_sat.purchase.match"].check_access("create")

    def _check_purchase_reconcilable(self):
        """Raise unless the CFDI can still be reconciled and billed: it is in
        ``_get_selectable_domain``. Extension point, checked on every match,
        suggestion and bill: keep it fast (no request to the SAT, see
        ``_check_purchase_billable``)."""
        self._check_purchase_access()
        self.ensure_one()
        if not self.search_count(
            self._get_selectable_domain(self.company_id) + [("id", "=", self.id)],
            limit=1,
        ):
            raise UserError(
                self.env._(
                    "The CFDI %(uuid)s cannot be billed: it was cancelled, it is "
                    "already billed or it was not received by %(company)s.",
                    uuid=self.uuid,
                    company=self.company_id.name,
                )
            )

    def _check_purchase_by_lines(self, concepts):
        """Raise unless ``concepts`` can be matched by lines: not when billed
        without purchase order, nor for a CFDI billed whole."""
        if self.purchase_order_ids or concepts.filtered("no_purchase"):
            raise UserError(
                self.env._(
                    "A concept without purchase order, or of a CFDI billed whole "
                    "against purchase orders, cannot be matched by lines."
                )
            )

    def _check_purchase_billable(self):
        """Extension point: return why the CFDI must not be billed, or False.
        Checked once, before the bill is created, after
        ``_check_purchase_reconcilable``: the place for slow checks, like the
        status of the CFDI in the SAT. The reason is returned, not raised, so
        what the check stores (the status fetched) is kept."""
        self.ensure_one()
        return False

    def _get_purchase_concepts(self):
        """Concepts of the CFDI, created from its XML the first time."""
        self.ensure_one()
        if not self.purchase_concept_ids:
            # sudo: the concepts are the ones of the XML, never of the user
            self.env["l10n_mx_sat.document.concept"].sudo().create(
                [
                    dict(values, document_id=self.id)
                    for values in self._get_cfdi_concepts()
                ]
            )
        return self.purchase_concept_ids

    def _get_purchase_line_quantity(self, line):
        """Quantity of ``line`` the CFDI can take: the quantity pending to
        bill or, for a credit note, the quantity billed."""
        self.ensure_one()
        return line.qty_invoiced if self.voucher_type == "E" else line.qty_to_invoice

    def _get_purchase_lines(self):
        """Purchase order lines of the issuer the CFDI can be matched with,
        and the ones already matched with it, oldest order first."""
        self.ensure_one()
        quantity = "qty_invoiced" if self.voucher_type == "E" else "qty_to_invoice"
        lines = self.env["purchase.order.line"].search(
            [
                ("company_id", "=", self.company_id.id),
                ("order_id.state", "=", "purchase"),
                ("display_type", "=", False),
                ("currency_id.name", "=", self.currency_code),
                ("partner_id.commercial_partner_id.vat", "=", self.issuer_rfc),
                ("partner_id.commercial_partner_id.vat", "!=", False),
                (quantity, ">", 0),
            ]
        )
        lines |= self.purchase_match_ids.filtered(
            lambda m: m.state == "draft"
        ).purchase_line_id
        return lines.sorted(
            key=lambda line: (
                line.order_id.date_approve or line.order_id.date_order,
                line.order_id.id,
                line.sequence,
                line.id,
            )
        )

    def _get_purchase_line_pending(self, lines, drafts=None):
        """Quantity of each of ``lines`` the CFDI can still take: its quantity
        minus the draft matches of every CFDI of the same type (``drafts``,
        see ``_get_draft_quantities``)."""
        self.ensure_one()
        if drafts is None:
            drafts = self.env["l10n_mx_sat.purchase.match"]._get_draft_quantities(lines)
        return {
            line: self._get_purchase_line_quantity(line)
            - drafts[line, self.voucher_type]
            for line in lines
        }

    def _create_purchase_matches(self, concepts, lines, suggested=False):
        """Fill ``lines``, in order, with the pending quantity of each of
        ``concepts``, in order. A concept already matched with a line adds the
        quantity to that match."""
        self.ensure_one()
        Match = self.env["l10n_mx_sat.purchase.match"]
        digits = self.env["decimal.precision"].precision_get("Product Unit")
        pending = self._get_purchase_line_pending(lines)
        drafts = {
            (match.concept_id, match.purchase_line_id): match
            for match in self.purchase_match_ids
            if match.state == "draft"
        }
        matches = Match
        vals_list = []
        for concept in concepts:
            concept_pending = concept.qty_pending
            for line in lines:
                factor = concept._get_line_factor(line)
                needed = concept_pending * factor
                if float_compare(needed, pending[line], precision_digits=digits) <= 0:
                    # The rest of the concept fits: the nearest quantity the
                    # line can take, so a conversion leaves nothing pending
                    quantity = float_round(needed, precision_digits=digits)
                else:
                    quantity = float_round(
                        pending[line], precision_digits=digits, rounding_method="DOWN"
                    )
                if (
                    float_compare(quantity, 0, precision_digits=digits) <= 0
                    and float_compare(needed, 0, precision_digits=6) > 0
                    and not concept.match_ids
                    and float_compare(concept_pending, concept.quantity, 6) == 0
                    and float_compare(pending[line], 10**-digits, digits) >= 0
                ):
                    # A concept smaller than what the line can take: the
                    # smallest quantity; the bill keeps the one of the CFDI
                    quantity = 10**-digits
                if float_compare(quantity, 0, precision_digits=digits) <= 0:
                    continue
                pending[line] -= quantity
                concept_pending -= quantity / factor
                match = drafts.get((concept, line))
                if match:
                    match.write(
                        {
                            "quantity": match.quantity + quantity,
                            "suggested": suggested and match.suggested,
                        }
                    )
                    matches |= match
                    continue
                vals_list.append(
                    {
                        "concept_id": concept.id,
                        "purchase_line_id": line.id,
                        "quantity": quantity,
                        "suggested": suggested,
                    }
                )
        matches |= Match.create(vals_list)
        self._invalidate_purchase_states(matches.purchase_line_id)
        return matches

    def _fit_purchase_matches(self, matches):
        """``purchase`` rounds the quantities it bills: when other CFDI of the
        line is billed first, the draft ``matches`` can exceed by one unit of
        precision what is left to bill of it. Take it off them when the
        rounding cannot be avoided (see ``_rounds_on_full_line``)."""
        self.ensure_one()
        digits = self.env["decimal.precision"].precision_get("Product Unit")
        step = 10**-digits
        states = self.env["l10n_mx_sat.document.concept"]._get_line_states(
            matches.purchase_line_id, {self.voucher_type}
        )
        pending = {line: state[0] for (line, __), state in states.items()}
        for match in matches.filtered(lambda m: m.state == "draft"):
            line = match.purchase_line_id
            excess = -pending[line]
            if (
                float_compare(excess, 0, precision_digits=digits) <= 0
                or float_compare(excess, step, precision_digits=digits) > 0
                or not match.concept_id._rounds_on_full_line(
                    line, pending[line], states[line, self.voucher_type][1]
                )
            ):
                continue
            quantity = float_round(match.quantity - excess, precision_digits=digits)
            if float_compare(quantity, 0, precision_digits=digits) <= 0:
                raise UserError(
                    self.env._(
                        "The purchase order line %(line)s has nothing left to "
                        "bill for the CFDI %(uuid)s.",
                        line=line.display_name,
                        uuid=self.uuid,
                    )
                )
            match.quantity = quantity
            pending[line] += excess

    def _invalidate_purchase_states(self, lines):
        """The states of the concepts and CFDIs matched with ``lines`` depend
        on what is billed and on the drafts of other CFDIs, out of their
        ``depends``: forget them once those change."""
        others = self.env["l10n_mx_sat.purchase.match"].search(
            [("purchase_line_id", "in", lines.ids)]
        )
        others.concept_id.invalidate_recordset(["match_state"])
        others.document_id.invalidate_recordset(["purchase_match_state"])

    def _release_vendor_bill(self):
        """Unlink the CFDIs from their cancelled or removed bill and leave
        their matches in draft, so the CFDIs can be billed again."""
        # sudo: who cancels or removes the bill may not write the CFDIs nor
        # their matches
        documents = self.sudo()
        matches = documents.purchase_match_ids
        if self._has_bill_cfdi_uuid():
            # Unique by company: the CFDI can go in another bill. Flushed, as
            # the next bill is inserted before the pending updates
            bills = documents.vendor_bill_id.filtered(
                lambda move: move.l10n_mx_cfdi_uuid in documents.mapped("uuid")
            )
            bills.l10n_mx_cfdi_uuid = False
            bills.flush_recordset(["l10n_mx_cfdi_uuid"])
        documents._sat_write({"vendor_bill_id": False})
        matches.filtered("invoice_line_id").write({"invoice_line_id": False})
        self._invalidate_purchase_states(matches.purchase_line_id)

    def _check_sat_status(self):
        """Check the status of the CFDIs in the public service of the SAT
        and keep it. Return the CFDIs whose status could not be checked:
        without FIEL, without answer of the SAT or with an answer that is not
        a status (an empty one, "No Encontrado"); they keep the last known
        status."""
        statuses = self._fields["sat_status"].get_values(self.env)
        unchecked = self.browse()
        for document in self:
            try:
                client = document.company_id.l10n_mx_sat_get_client()
                result = client.validate_cfdi(
                    document.issuer_rfc,
                    document.receiver_rfc,
                    f"{document.total:017.6f}",
                    document.uuid,
                )
                status = normalize_sat_status(result.get("estado"))
                if status not in statuses:
                    raise ValueError(f"Unknown status: {result.get('estado')!r}")
                document._sat_write({"sat_status": status})
            except Exception as error:  # pylint: disable=broad-except
                _logger.warning(
                    "The status of the CFDI %s could not be checked in the SAT: %s",
                    document.uuid,
                    error,
                )
                unchecked |= document
        return unchecked

    def _learn_purchase_vendor_codes(self, matches):
        """Keep the code the vendor gives to the products of ``matches``, so
        the next CFDI with that code is suggested alone."""
        for match in matches.filtered("concept_id.no_identificacion"):
            line = match.purchase_line_id
            vendor = line.partner_id.commercial_partner_id
            code = match.concept_id.no_identificacion.strip()
            if not line.product_id or code.upper() in (
                line._l10n_mx_sat_get_vendor_codes(vendor)
                | {(line.product_id.default_code or "").strip().upper()}
            ):
                continue
            # Buyers only read vendor pricelists; here they just add the code
            seller = (
                line._l10n_mx_sat_get_vendor_infos(vendor)
                .filtered(lambda seller: not seller.product_code)[:1]
                .sudo()
            )
            if seller:
                seller.product_code = code
            else:
                self.env["product.supplierinfo"].sudo().create(
                    {
                        "partner_id": vendor.id,
                        "product_tmpl_id": line.product_id.product_tmpl_id.id,
                        "product_id": line.product_id.id,
                        "product_code": code,
                        "price": line.price_unit,
                        "currency_id": line.currency_id.id,
                        "company_id": self.company_id.id,
                    }
                )

    def _prepare_purchase_bill_vals(self, orders, line_vals):
        """Values of the bill of the CFDI with the lines ``line_vals``: the
        header of the first of ``orders`` (of the vendor without them), the
        type, reference and date of the CFDI. A credit note reverses the bill
        of the CFDI it relates to, when it is only one (see
        ``_get_related_bills``)."""
        self.ensure_one()
        if orders:
            vals = orders[:1].with_company(self.company_id)._prepare_invoice()
        else:
            vals = {
                "partner_id": self._get_purchase_vendor().id,
                "currency_id": self._get_purchase_currency().id,
                "company_id": self.company_id.id,
            }
        related = self._get_related_bills() if self.voucher_type == "E" else None
        vals.update(
            {
                # The type of the CFDI decides: a credit note only for type E
                "move_type": "in_refund" if self.voucher_type == "E" else "in_invoice",
                "invoice_origin": ", ".join(orders.mapped("name")) or False,
                "ref": self._get_vendor_bill_ref(),
                "invoice_date": self.issue_date and self.issue_date.date(),
                "invoice_line_ids": [
                    Command.create(dict(values, sequence=sequence))
                    for sequence, values in enumerate(line_vals, start=1)
                ],
            }
        )
        if related and len(related) == 1:
            vals["reversed_entry_id"] = related.id
        if self._has_bill_cfdi_uuid():
            vals["l10n_mx_cfdi_uuid"] = self.uuid
        return vals

    @api.model
    def _has_bill_cfdi_uuid(self):
        """The bills keep the UUID of their CFDI in ``l10n_mx_cfdi_uuid``, the
        plain field of l10n_mx_sat_vendor_bill (unique by company);
        l10n_mx_edi computes its own fiscal folio."""
        field = self.env["account.move"]._fields.get("l10n_mx_cfdi_uuid")
        return bool(field and not field.compute)

    def _create_purchase_move(self, orders, line_vals):
        """Create the bill of ``_prepare_purchase_bill_vals``; its lines in
        the order of ``line_vals``."""
        vals = self._prepare_purchase_bill_vals(orders, line_vals)
        Move = self.env["account.move"]
        # The discount of the CFDI is an amount: its percentage is not rounded,
        # as in the EDI imports, so the subtotal is the one of the XML
        with Move._disable_discount_precision():
            move = (
                Move.with_context(default_move_type=vals["move_type"])
                .with_company(self.company_id)
                .create(vals)
            )
        return move, move.invoice_line_ids.sorted("sequence")

    def _add_purchase_lines_apart(self, move, lines_apart):
        """Add to ``move`` the lines (label, amount, taxes, line) apart of the
        bill, each in the account and analytic of its line."""
        if not lines_apart:
            return
        start = len(move.invoice_line_ids) + 1
        move.write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {
                            "sequence": sequence,
                            "name": name,
                            "quantity": 1,
                            "price_unit": amount,
                            "tax_ids": [Command.set(taxes.ids)],
                            "account_id": line.account_id.id,
                            "analytic_distribution": line.analytic_distribution,
                        }
                    )
                    for sequence, (name, amount, taxes, line) in enumerate(
                        lines_apart, start=start
                    )
                ]
            }
        )

    def _create_purchase_bill(self, matches):
        """Create the bill of ``matches``, one line each, and of the concepts
        of the CFDI without purchase order, and mark the matches as billed
        with their bill line."""
        self.ensure_one()
        no_purchase = self.purchase_concept_ids.filtered("no_purchase")
        tax_plans = self._get_purchase_tax_plans(matches.concept_id | no_purchase)
        quantities = {}
        for concept in matches.concept_id:
            quantities.update(concept._get_invoice_quantities())
        rows = [
            (
                match.concept_id,
                dict(
                    match.purchase_line_id._prepare_account_move_line(),
                    # The quantity, unit and price of the CFDI prevail over the
                    # order: the bill is the one of the XML
                    quantity=quantities[match],
                    product_uom_id=match.concept_id._get_invoice_uom(
                        match.purchase_line_id
                    ).id,
                    price_unit=match.concept_id._get_invoice_price_unit(),
                ),
            )
            for match in matches
        ]
        vendor = no_purchase and self._get_purchase_vendor()
        rows += [
            (concept, concept._prepare_no_purchase_line_vals(vendor))
            for concept in no_purchase
        ]
        for concept, values in rows:
            values.update(
                tax_ids=[Command.set(tax_plans[concept]["taxes"].ids)],
                discount=tax_plans[concept]["discount"],
            )
        move, lines = self._create_purchase_move(
            matches.purchase_order_id, [values for __, values in rows]
        )
        for match, line in zip(matches, lines, strict=False):
            match.invoice_line_id = line
        concept_lines = {}
        for (concept, __), line in zip(rows, lines, strict=True):
            concept_lines.setdefault(concept, line)
        self._add_purchase_lines_apart(
            move,
            [
                (name, amount, taxes, concept_lines[concept])
                for concept in concept_lines
                for name, amount, taxes in tax_plans[concept]["apart"]
            ],
        )
        self._post_taxes_apart(move, tax_plans)
        return move

    def _create_full_purchase_bill(self, pending):
        """Create the bill of the whole CFDI: the quantities ``pending`` of
        the lines of its purchase orders, at their prices and taxes, as
        ``purchase`` bills them. Their untaxed amount may differ from the one
        of the CFDI: when the difference is within the total tolerance and
        brings the total of the bill closer to the one of the CFDI, it goes
        in a line apart, in the account and with the taxes of the line of
        largest amount (not when the taxes differ: an IEPS or a CFDI without
        IVA). The total of the bill must end within the tolerance of the
        total of the CFDI, or nothing is billed."""
        self.ensure_one()
        move, lines = self._create_purchase_move(
            self.purchase_order_ids,
            [
                dict(line._prepare_account_move_line(), quantity=quantity)
                for line, quantity in pending.items()
            ],
        )
        cfdi = self._get_cfdi_amounts()
        currency = move.currency_id
        difference = currency.round(
            cfdi["subtotal"] - cfdi["discount"] - move.amount_untaxed
        )
        if not currency.is_zero(difference) and (
            float_compare(
                abs(difference),
                self.company_id.l10n_mx_sat_purchase_total_tolerance,
                precision_rounding=currency.rounding,
            )
            <= 0
        ):
            before = abs(move.amount_total - self.total)
            largest = max(lines, key=lambda line: abs(line.price_subtotal))
            self._add_purchase_lines_apart(
                move,
                [
                    (
                        self.env._("Difference with the CFDI %s", self.uuid),
                        difference,
                        largest.tax_ids,
                        largest,
                    )
                ],
            )
            if (
                currency.compare_amounts(abs(move.amount_total - self.total), before)
                >= 0
            ):
                move.write(
                    {
                        "invoice_line_ids": [
                            Command.delete(line.id)
                            for line in move.invoice_line_ids - lines
                        ]
                    }
                )
        self._check_full_purchase_total(move.amount_total)
        return move

    def _get_purchase_tax_plans(self, concepts):
        """How the bill takes the taxes of the CFDI, by concept of
        ``concepts``: the XML decides, so the bill is the one of the CFDI.

        - ``taxes``: the purchase taxes equivalent to the taxes of the
          concept (see ``_find_purchase_tax``), the ones of its purchase
          order lines first, that reproduce their amounts in the XML (see
          ``_choose_purchase_taxes``). A concept without taxes in the CFDI
          goes without taxes.
        - ``discount``: the percentage that leaves the subtotal of its lines,
          at the price of the bill (see ``_get_invoice_price_unit``), at the
          base of its IVA (its amount, when the IVA takes it whole).
        - ``apart``: (label, amount, taxes) of the lines apart, in the
          account of the product, of the taxes left out (an IEPS by quota;
          with the IVA when the IVA base takes it) and of the part of the
          amount the IVA does not take (the IEPS within the price of the
          fuel), without taxes.
        - ``missing``: the taxes of the CFDI left out, to note them."""
        self.ensure_one()
        cfdi_taxes = self._get_cfdi_concept_taxes()
        Tax = self.env["account.tax"]
        company_taxes = Tax.search(
            [
                *Tax._check_company_domain(self.company_id),
                ("type_tax_use", "=", "purchase"),
                ("amount_type", "=", "percent"),
            ]
        )
        currency = self._get_purchase_currency()
        plans = {}
        for concept in concepts:
            concept_taxes = cfdi_taxes.get(concept.sequence, [])
            amount = concept.amount - concept.discount_amount
            iva_base = sum(
                tax["base"]
                for tax in concept_taxes
                if tax["code"] == "002" and not tax["withheld"]
            )
            base = min(amount, iva_base) if iva_base else amount
            # The lines take the price of the CFDI (rounded up when it has more
            # decimals than the bill): the discount leaves them at ``base``
            gross = concept._get_invoice_gross()
            untaxed = []
            if currency.compare_amounts(amount, base) > 0:
                untaxed.append(
                    (
                        self.env._("Not taxed – %s", concept.description),
                        amount - base,
                        Tax,
                    )
                )
            line_taxes = concept.match_ids.purchase_line_id.tax_ids
            candidates = []
            for cfdi_tax in concept_taxes:
                tax = self._find_purchase_tax(cfdi_tax, company_taxes, line_taxes)
                if tax:
                    candidates.append((cfdi_tax, tax))
            chosen, apart = self._choose_purchase_taxes(
                concept, concept_taxes, candidates, base, currency
            )
            plans[concept] = {
                "taxes": Tax.union(*(tax for __, tax in chosen)),
                "discount": (1 - base / gross) * 100 if gross else 0,
                "apart": untaxed + apart,
                "missing": [
                    cfdi_tax["label"]
                    for cfdi_tax in concept_taxes
                    if cfdi_tax["amount"]
                    and all(cfdi_tax is not taken for taken, __ in chosen)
                ],
            }
        return plans

    def _choose_purchase_taxes(
        self, concept, concept_taxes, candidates, base, currency
    ):
        """The most of the ``candidates`` (tax of the CFDI, purchase tax) the
        bill can take, the ones with IVA first, and the lines apart of the
        rest. The purchase taxes must reproduce the amounts of the XML (one
        cent off at most), computed over ``base`` and the lines apart: that
        covers a tax in the base of the next ones, an IVA over the IEPS and a
        base other than the amount of the concept."""
        Tax = self.env["account.tax"]
        amount = concept.amount - concept.discount_amount
        iva_base = sum(
            tax["base"]
            for tax in concept_taxes
            if tax["code"] == "002" and not tax["withheld"]
        )
        subsets = sorted(
            (
                subset
                for size in range(len(candidates), -1, -1)
                for subset in itertools.combinations(candidates, size)
            ),
            key=lambda subset: (
                -len(subset),
                -sum(cfdi_tax["code"] == "002" for cfdi_tax, __ in subset),
            ),
        )
        for subset in subsets:
            taxes = Tax.union(*(tax for __, tax in subset))
            iva_taxes = taxes.filtered(
                lambda tax: tax.l10n_mx_tax_type == "iva" and tax.amount >= 0
            )
            apart = [
                (
                    self.env._(
                        "%(tax)s – %(concept)s",
                        tax=CFDI_TAX_CODE_TO_NAME.get(
                            cfdi_tax["code"], cfdi_tax["code"]
                        ),
                        concept=concept.description,
                    ),
                    -cfdi_tax["amount"] if cfdi_tax["withheld"] else cfdi_tax["amount"],
                    # An IVA base over the amount takes the other transferred
                    # taxes (an IEPS): their lines apart take the IVA too
                    iva_taxes
                    if not cfdi_tax["withheld"]
                    and cfdi_tax["code"] != "002"
                    and currency.compare_amounts(iva_base, amount) > 0
                    else Tax,
                )
                for cfdi_tax in concept_taxes
                if cfdi_tax["amount"]
                and all(cfdi_tax is not taken for taken, __ in subset)
            ]
            computed = defaultdict(float)
            for price, price_taxes in [(base, taxes)] + [
                (line_amount, line_taxes) for __, line_amount, line_taxes in apart
            ]:
                for values in price_taxes.compute_all(price, currency=currency)[
                    "taxes"
                ]:
                    computed[values["id"]] += values["amount"]
            expected = defaultdict(float)
            for cfdi_tax, tax in subset:
                expected[tax.id] += (
                    -cfdi_tax["amount"] if cfdi_tax["withheld"] else cfdi_tax["amount"]
                )
            if all(
                abs(computed[tax_id] - value) <= 0.01 + 1e-6
                for tax_id, value in expected.items()
            ):
                return subset, apart

    @api.model
    def _find_purchase_tax(self, cfdi_tax, company_taxes, line_taxes):
        """The purchase tax among ``company_taxes`` equivalent to the tax
        ``cfdi_tax`` of the CFDI (same SAT tax, factor type and rate): one of
        ``line_taxes`` first, then the one of lowest sequence. A tax by quota
        has none: its amount changes every week."""
        if cfdi_tax["factor"] not in ("Tasa", "Exento"):
            return self.env["account.tax"]
        rate = 0.0 if cfdi_tax["factor"] == "Exento" else cfdi_tax["rate"] * 100
        if cfdi_tax["withheld"]:
            rate = -rate
        taxes = company_taxes.filtered(
            lambda tax: tax.l10n_mx_tax_type
            == CFDI_TAX_CODE_TO_TYPE.get(cfdi_tax["code"])
            and tax.l10n_mx_factor_type == cfdi_tax["factor"]
            and not tax.price_include
            and float_compare(tax.amount, rate, precision_digits=4) == 0
        )
        return (taxes & line_taxes)[:1] or taxes[:1]

    def _get_cfdi_concept_taxes(self):
        """Taxes of each concept of the CFDI, by sequence: dicts with the
        ``code`` (Impuesto), ``factor`` (TipoFactor), ``rate`` (TasaOCuota),
        ``base``, ``amount`` (Importe) and whether it is ``withheld``."""
        tree = self._get_cfdi_tree()
        if tree is None:
            raise UserError(
                self.env._(
                    "The XML of the CFDI %s cannot be read: attach it again "
                    "before billing.",
                    self.uuid,
                )
            )
        return {
            sequence: [
                {
                    "label": self._format_cfdi_tax(tax_node, withheld),
                    "code": tax_node.get("Impuesto"),
                    "factor": tax_node.get("TipoFactor"),
                    "rate": _to_float(tax_node.get("TasaOCuota")),
                    "base": _to_float(tax_node.get("Base")),
                    "amount": _to_float(tax_node.get("Importe")),
                    "withheld": withheld,
                }
                for withheld, path in (
                    (False, "{*}Impuestos/{*}Traslados/{*}Traslado"),
                    (True, "{*}Impuestos/{*}Retenciones/{*}Retencion"),
                )
                for tax_node in node.findall(path)
            ]
            for sequence, node in enumerate(
                tree.findall("{*}Conceptos/{*}Concepto"), start=1
            )
        }

    def _attach_cfdi(self, move, attachment, new=True):
        """Link the XML to the bill the same way ``purchase`` does on upload,
        so the CFDI decoders of the localization process it; ``new`` is False
        for a bill captured before (see ``action_purchase_link_bill``). The
        last step of the bill: extend it to act on what the decoders set."""
        move.with_context(skip_is_manually_modified=True)._extend_with_attachments(
            move._to_files_data(attachment), new=new
        )
        move.message_post(attachment_ids=attachment.ids)
        attachment.write({"res_model": "account.move", "res_id": move.id})

    def _post_price_mismatch(self, move, matches):
        """Note in the chatter of the bill the concepts whose price differs
        from the one of the purchase order: the bill takes the CFDI price."""
        mismatches = matches.filtered("price_mismatch")
        if not mismatches:
            return False
        move.message_post(
            body=self.env._(
                "The unit price of the CFDI differs from the purchase order: "
                "%s. The bill takes the price of the CFDI.",
                "; ".join(
                    self.env._(
                        "%(concept)s: %(cfdi)s instead of %(order)s",
                        concept=match.concept_id.description,
                        cfdi=move.currency_id.format(match.price_unit),
                        order=move.currency_id.format(
                            match.purchase_line_id.price_unit
                        ),
                    )
                    for match in mismatches
                ),
            )
        )
        return True

    def _post_taxes_apart(self, move, tax_plans):
        """Note in the chatter of the bill the taxes of the CFDI without an
        equivalent purchase tax, billed in lines apart."""
        missing = [
            self.env._(
                "%(concept)s: %(taxes)s",
                concept=concept.description,
                taxes=", ".join(plan["missing"]),
            )
            for concept, plan in tax_plans.items()
            if plan["missing"]
        ]
        if not missing:
            return False
        move.message_post(
            body=self.env._(
                "Taxes of the CFDI without an equivalent purchase tax, billed "
                "in lines apart: %s.",
                "; ".join(missing),
            )
        )
        return True

    def _check_bill_total(self, move):
        """Warn in the chatter when the bill total differs from the CFDI total."""
        if not move.currency_id.compare_amounts(move.amount_total, self.total):
            return False
        move.message_post(
            body=self.env._(
                "The total of the bill (%(bill)s) differs from the total of the "
                "CFDI %(uuid)s (%(cfdi)s). Review the quantities and taxes before "
                "posting it.",
                bill=move.currency_id.format(move.amount_total),
                uuid=self.uuid,
                cfdi=move.currency_id.format(self.total),
            )
        )
        return True

    def _find_bills_to_link(self, domain):
        """Bills without SAT CFDI within ``domain`` the CFDI can be linked to
        (see ``_get_bills_to_link_domain``)."""
        self.ensure_one()
        return self.env["account.move"].search(
            self._get_bills_to_link_domain() + domain
        )

    def _get_bills_to_link_domain(self):
        """Bills of the issuer of the CFDI in its company and currency,
        without SAT CFDI and not cancelled: vendor bills for a CFDI of type I,
        credit notes for one of type E."""
        self.ensure_one()
        move_type = "in_refund" if self.voucher_type == "E" else "in_invoice"
        domain = self.env["account.move"]._l10n_mx_sat_get_to_link_domain(move_type) + [
            ("company_id", "=", self.company_id.id),
            ("currency_id.name", "=", self.currency_code),
            ("commercial_partner_id.vat", "=ilike", self.issuer_rfc or "-"),
        ]
        # Not a bill with the fiscal folio of another CFDI
        for name in self._get_fiscal_folio_fields():
            domain += ["|", (name, "=", False), (name, "=ilike", self.uuid)]
        return domain

    @api.model
    def _get_fiscal_folio_fields(self):
        """Fields of the bills with the UUID of their CFDI: the plain one of
        l10n_mx_sat_vendor_bill (see ``_has_bill_cfdi_uuid``). Extension
        point."""
        return ["l10n_mx_cfdi_uuid"] if self._has_bill_cfdi_uuid() else []

    def _get_fiscal_folio_bills(self):
        """Bills of the company, not cancelled, with the UUID of the CFDI in a
        field of ``_get_fiscal_folio_fields``, but its own bill, whether the
        user can read them or not."""
        self.ensure_one()
        Move = self.env["account.move"].sudo()
        names = self._get_fiscal_folio_fields()
        if not names:
            return Move
        return Move.search(
            Domain("company_id", "=", self.company_id.id)
            & Domain("state", "!=", "cancel")
            & Domain("id", "!=", self.vendor_bill_id.id)
            & Domain.OR(Domain(name, "=ilike", self.uuid) for name in names)
        )

    def _check_fiscal_folio_bills(self, move=None):
        """Raise when a bill but ``move`` already has the fiscal folio of the
        CFDI: the CFDI is not billed twice. Linking the CFDI to that bill is
        suggested when it can be: a single bill, not linked to a SAT CFDI."""
        bills = self._get_fiscal_folio_bills().filtered(
            lambda bill: not move or bill.id != move.id
        )
        if not bills:
            self._check_cancelled_fiscal_folio_bill(move)
            return
        bill = bills[:1].with_env(self.env)
        if not bill.has_access("read"):
            raise UserError(
                self.env._(
                    "The fiscal folio %s is already registered in another bill.",
                    self.uuid,
                )
            )
        if len(bills) > 1 or bills.l10n_mx_sat_document_ids:
            raise UserError(
                self.env._(
                    "The fiscal folio %(uuid)s is already registered in %(move)s.",
                    uuid=self.uuid,
                    move=bill.display_name,
                )
            )
        raise UserError(
            self.env._(
                "The fiscal folio %(uuid)s is already registered in %(move)s: "
                "link the CFDI to that bill.",
                uuid=self.uuid,
                move=bill.display_name,
            )
        )

    def _check_cancelled_fiscal_folio_bill(self, move=None):
        """``l10n_mx_cfdi_uuid`` of l10n_mx_sat_vendor_bill is unique by
        company, cancelled bills included: raise, naming it, when a cancelled
        bill but ``move`` has the one of the CFDI, rather than failing on the
        constraint. Reset to draft, the CFDI can be linked to it."""
        if not self._has_bill_cfdi_uuid():
            return
        bill = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.company_id.id),
                    ("state", "=", "cancel"),
                    ("l10n_mx_cfdi_uuid", "=ilike", self.uuid),
                    ("id", "!=", move.id if move else False),
                ],
                limit=1,
            )
            .with_env(self.env)
        )
        if not bill:
            return
        if not bill.has_access("read"):
            raise UserError(
                self.env._("The fiscal folio %s is in a cancelled bill.", self.uuid)
            )
        raise UserError(
            self.env._(
                "The fiscal folio %(uuid)s is in the cancelled bill %(move)s: "
                "reset it to draft and link the CFDI to it.",
                uuid=self.uuid,
                move=self._get_bill_label(bill),
            )
        )

    @api.model
    def _get_bill_label(self, bill):
        """How to name ``bill``: its name or, when it never had one (e.g.
        cancelled without being posted), its vendor, date, reference and id."""
        if bill.name and bill.name != "/":
            return bill.display_name
        return ", ".join(
            filter(
                None,
                [
                    bill.partner_id.display_name,
                    bill.invoice_date and format_date(self.env, bill.invoice_date),
                    bill.ref,
                    f"#{bill.id}",
                ],
            )
        )

    def _get_related_bills(self):
        """Vendor bills, not cancelled, of the CFDIs of the same issuer the
        CFDI relates to (``CfdiRelacionados``): the invoices a credit note
        credits."""
        self.ensure_one()
        tree = self._get_cfdi_tree()
        uuids = [
            node.get("UUID")
            for node in (
                tree.findall("{*}CfdiRelacionados/{*}CfdiRelacionado")
                if tree is not None
                else []
            )
            if node.get("UUID")
        ]
        if not uuids:
            return self.env["account.move"]
        documents = self.search(
            Domain("company_id", "=", self.company_id.id)
            & Domain("issuer_rfc", "=", self.issuer_rfc)
            & Domain.OR(Domain("uuid", "=ilike", uuid) for uuid in uuids)
        )
        return documents.vendor_bill_id.filtered(
            lambda move: move.move_type == "in_invoice" and move.state != "cancel"
        )

    def _get_bill_refs(self):
        """References of a bill of the CFDI, normalized (see
        ``_normalize_ref``): its series and folio, and its UUID."""
        self.ensure_one()
        return {_normalize_ref(self._get_vendor_bill_ref()), _normalize_ref(self.uuid)}

    def _is_bill_ref(self, move):
        """The reference of ``move`` is the one of the CFDI."""
        return _normalize_ref(move.ref) in self._get_bill_refs()

    def _get_vendor_bill_ref(self):
        """Reference of the vendor bill of the CFDI: its series and folio."""
        self.ensure_one()
        return "-".join(filter(None, [self.series, self.folio_number])) or self.uuid

    def _link_vendor_bill(self, move):
        """Mark the document as billed in ``move``. The XML is attached later,
        by ``_attach_cfdi``."""
        self.ensure_one()
        self._sat_write({"vendor_bill_id": move.id})
        if self._has_bill_cfdi_uuid() and not move.l10n_mx_cfdi_uuid:
            # As on a bill created from the CFDI
            move.l10n_mx_cfdi_uuid = self.uuid

    def _prepare_vendor_bill_attachment_vals(self):
        """Values of a pending attachment that ``mail.thread.message_post``
        links to the vendor bill once it exists."""
        self.ensure_one()
        return {
            "name": self.attachment_id.name or f"{self.uuid}.xml",
            "raw": self.attachment_id.raw,
            "mimetype": "application/xml",
            "res_model": "mail.compose.message",
        }

    def _get_cfdi_tree(self):
        """Root element of the CFDI XML stored in ``attachment_id``, or None."""
        self.ensure_one()
        raw = self.attachment_id.with_context(bin_size=False).raw
        if not raw:
            return None
        try:
            return etree.fromstring(raw, SAFE_XML_PARSER)
        except etree.XMLSyntaxError:
            _logger.warning(
                "The XML of the SAT document %s cannot be parsed", self.uuid
            )
            return None

    def _get_cfdi_amounts(self):
        """Header amounts of the CFDI: ``subtotal``, ``discount`` and ``total``."""
        tree = self._get_cfdi_tree()
        if tree is None:
            return {"subtotal": 0.0, "discount": 0.0, "total": self.total}
        return {
            "subtotal": _to_float(tree.get("SubTotal")),
            "discount": _to_float(tree.get("Descuento")),
            "total": _to_float(tree.get("Total"), self.total),
        }

    def _get_cfdi_concepts(self):
        """Concepts of the CFDI as a list of dicts, in the order of the XML.

        Each dict has the attributes of ``cfdi:Concepto`` (``no_identificacion``,
        ``description``, ``product_service_code``, ``quantity``, ``unit_code``,
        ``unit_name``, ``price_unit``, ``amount``, ``discount_amount``) plus the
        taxes of the concept: ``tax_amount`` (transferred minus withheld) and
        ``tax_summary`` (human readable rates).
        """
        tree = self._get_cfdi_tree()
        if tree is None:
            return []
        concepts = []
        for sequence, node in enumerate(
            tree.findall("{*}Conceptos/{*}Concepto"), start=1
        ):
            tax_amount = 0.0
            summary = []
            for kind, path in (
                ("transferred", "{*}Impuestos/{*}Traslados/{*}Traslado"),
                ("withheld", "{*}Impuestos/{*}Retenciones/{*}Retencion"),
            ):
                for tax_node in node.findall(path):
                    amount = _to_float(tax_node.get("Importe"))
                    tax_amount += amount if kind == "transferred" else -amount
                    summary.append(self._format_cfdi_tax(tax_node, kind == "withheld"))
            concepts.append(
                {
                    "sequence": sequence,
                    "no_identificacion": node.get("NoIdentificacion") or False,
                    "description": node.get("Descripcion") or False,
                    "product_service_code": node.get("ClaveProdServ") or False,
                    "quantity": _to_float(node.get("Cantidad"), 1.0),
                    "unit_code": node.get("ClaveUnidad") or False,
                    "unit_name": node.get("Unidad") or False,
                    "price_unit": _to_float(node.get("ValorUnitario")),
                    "amount": _to_float(node.get("Importe")),
                    "discount_amount": _to_float(node.get("Descuento")),
                    "tax_amount": tax_amount,
                    "tax_summary": ", ".join(summary),
                }
            )
        return concepts

    @api.model
    def _format_cfdi_tax(self, tax_node, withheld=False):
        name = CFDI_TAX_CODE_TO_NAME.get(
            tax_node.get("Impuesto"), tax_node.get("Impuesto")
        )
        factor = tax_node.get("TipoFactor")
        if factor == "Exento":
            rate = self.env._("Exempt")
        elif factor == "Cuota":
            quota = _to_float(tax_node.get("TasaOCuota"))
            rate = self.env._(
                "quota %s",
                f"{quota:.2f}"
                if round(quota, 2) == quota
                else f"{quota:.6f}".rstrip("0"),
            )
        else:
            rate = f"{_to_float(tax_node.get('TasaOCuota')) * 100:g}%"
        return f"{self.env._('Ret.') + ' ' if withheld else ''}{name} {rate}"
