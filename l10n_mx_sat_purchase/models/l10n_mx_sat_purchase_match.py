# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare


class L10nMxSatPurchaseMatch(models.Model):
    _name = "l10n_mx_sat.purchase.match"
    _description = "Concept of a SAT CFDI matched with a purchase order line"
    _order = "document_id, concept_id, id"

    concept_id = fields.Many2one(
        comodel_name="l10n_mx_sat.document.concept",
        string="CFDI Concept",
        required=True,
        ondelete="cascade",
        index=True,
    )
    document_id = fields.Many2one(
        related="concept_id.document_id", store=True, index=True
    )
    company_id = fields.Many2one(related="concept_id.company_id", store=True)
    purchase_line_id = fields.Many2one(
        comodel_name="purchase.order.line",
        string="Purchase Order Line",
        required=True,
        ondelete="cascade",
        index=True,
    )
    purchase_order_id = fields.Many2one(
        related="purchase_line_id.order_id", string="Purchase Order"
    )
    quantity = fields.Float(
        digits="Product Unit",
        required=True,
        help="Quantity of the concept billed in the purchase order line, in the "
        "unit of the purchase order line.",
    )
    price_unit = fields.Float(
        string="CFDI Unit Price",
        digits="Product Price",
        compute="_compute_price_unit",
        store=True,
        help="Unit price of the CFDI in the unit of the purchase order line: "
        "the price of the bill line.",
    )
    price_subtotal = fields.Float(
        string="Amount",
        compute="_compute_price_subtotal",
        help="Amount of the bill line, after the discount of the CFDI.",
    )
    price_mismatch = fields.Boolean(
        compute="_compute_price_mismatch",
        help="The unit price of the CFDI differs from the one of the purchase "
        "order line by more than the price tolerance of the company.",
    )
    suggested = fields.Boolean(
        readonly=True, help="Proposed by the server, not reviewed by the user yet."
    )
    invoice_line_id = fields.Many2one(
        comodel_name="account.move.line",
        string="Bill Line",
        readonly=True,
        copy=False,
        ondelete="set null",
        index="btree_not_null",
    )
    # Not stored: deleting the bill clears ``invoice_line_id`` in the database
    state = fields.Selection(
        selection=[("draft", "Draft"), ("billed", "Billed")],
        compute="_compute_state",
    )

    @api.depends("concept_id", "purchase_line_id")
    def _compute_price_unit(self):
        # Not on the values of the concept: a billed match keeps its price
        for match in self:
            match.price_unit = (
                match.concept_id._get_invoice_quantity_and_price(
                    match.purchase_line_id
                )[1]
                if match.concept_id and match.purchase_line_id
                else 0.0
            )

    @api.depends(
        "quantity",
        "concept_id.quantity",
        "concept_id.amount",
        "concept_id.discount_amount",
        "concept_id.match_ids.quantity",
    )
    def _compute_price_subtotal(self):
        # The amount of the bill line: its share of the Importe less the
        # Descuento of the concept, as the XML (not quantity × price, which
        # may differ by 0.01 from an Importe rounded up)
        for match in self:
            concept = match.concept_id
            if not concept or not concept.quantity:
                match.price_subtotal = 0.0
                continue
            match.price_subtotal = match.purchase_line_id.currency_id.round(
                (concept.amount - concept.discount_amount)
                * concept._get_invoice_quantities()[match]
                / concept.quantity
            )

    @api.depends("price_unit", "purchase_line_id.price_unit", "company_id")
    def _compute_price_mismatch(self):
        for match in self:
            order_price = match.purchase_line_id.price_unit
            tolerance = match.company_id.l10n_mx_sat_purchase_price_tolerance / 100
            match.price_mismatch = (
                abs(match.price_unit - order_price)
                > abs(order_price) * tolerance + 1e-6
            )

    @api.depends("invoice_line_id", "document_id.vendor_bill_id")
    def _compute_state(self):
        # A match whose bill line was removed from the bill of its CFDI is
        # billed too: it no longer reserves the purchase order line
        for match in self:
            match.state = (
                "billed"
                if match.invoice_line_id or match.document_id.vendor_bill_id
                else "draft"
            )

    @api.constrains("quantity", "concept_id")
    def _check_concept_quantity(self):
        for concept in self.concept_id:
            if (
                float_compare(
                    concept.qty_matched - concept.quantity,
                    concept._get_quantity_tolerance(shortfall=False),
                    precision_digits=6,
                )
                > 0
            ):
                raise ValidationError(
                    self.env._(
                        "The quantity matched of the concept '%(concept)s' "
                        "(%(quantity)s) exceeds its quantity in the CFDI "
                        "(%(cfdi)s).",
                        concept=concept.description,
                        quantity=concept.qty_matched,
                        cfdi=concept.quantity,
                    )
                )

    @api.constrains("quantity", "purchase_line_id", "concept_id")
    def _check_purchase_line(self):
        """The line belongs to a confirmed order of the issuer of the CFDI in
        its company and currency, and its draft matches of every CFDI do not
        exceed its quantity pending to bill (billed, for a credit note)."""
        for match in self:
            line = match.purchase_line_id
            document = match.document_id
            if float_compare(
                match.quantity, 0, precision_rounding=line.product_uom_id.rounding
            ) <= 0 or (
                line.order_id.state != "purchase"
                or line.display_type
                or line.company_id != document.company_id
                or line.currency_id.name != document.currency_code
                or (line.partner_id.commercial_partner_id.vat or "").strip().upper()
                != document.issuer_rfc
            ):
                raise ValidationError(
                    self.env._(
                        "The concept '%(concept)s' cannot be matched with "
                        "'%(line)s': the quantity must be positive and the line "
                        "must belong to a confirmed purchase order of the issuer "
                        "of the CFDI, in its company and currency.",
                        concept=match.concept_id.description,
                        line=line.display_name,
                    )
                )
        for (line, voucher_type), quantity in self._get_draft_quantities(
            self.filtered(lambda m: m.state == "draft").purchase_line_id
        ).items():
            limit = line.qty_invoiced if voucher_type == "E" else line.qty_to_invoice
            if (
                float_compare(
                    quantity, limit, precision_rounding=line.product_uom_id.rounding
                )
                > 0
            ):
                values = {
                    "line": line.display_name,
                    "quantity": quantity,
                    "limit": limit,
                    "uom": line.product_uom_id.name,
                }
                if voucher_type == "E":
                    raise ValidationError(
                        self.env._(
                            "The quantity to credit of '%(line)s' (%(quantity)s "
                            "%(uom)s) exceeds its billed quantity (%(limit)s "
                            "%(uom)s).",
                            **values,
                        )
                    )
                raise ValidationError(
                    self.env._(
                        "The quantity to bill of '%(line)s' (%(quantity)s %(uom)s) "
                        "exceeds its quantity pending to bill (%(limit)s %(uom)s).",
                        **values,
                    )
                )

    @api.model_create_multi
    def create(self, vals_list):
        matches = super().create(vals_list)
        # Also when created directly: a CFDI that cannot be billed (already
        # billed, cancelled, excluded by a module) reserves no line
        for document in matches.document_id:
            document._check_purchase_reconcilable()
            document._check_purchase_by_lines(matches.concept_id)
        return matches

    def write(self, vals):
        # A match stays on its concept and its CFDI: moved, it would skip the
        # checks of its creation. Only what the reconciliation changes:
        # quantity, suggestion (see _create_purchase_matches) and bill line
        if vals.keys() - {"quantity", "suggested", "invoice_line_id"}:
            raise UserError(
                self.env._(
                    "Only the quantity of a match can be changed: remove the match "
                    "and match the concept again."
                )
            )
        # Only the bill line of a match whose bill was cancelled or removed
        # can be cleared (see l10n_mx_sat.document._release_vendor_bill)
        if vals != {"invoice_line_id": False} or not all(
            match._is_bill_released() for match in self
        ):
            self._check_not_billed()
        return super().write(vals)

    def _is_bill_released(self):
        self.ensure_one()
        line = self.invoice_line_id
        return (
            not self.document_id.vendor_bill_id
            or not line.exists()
            or line.parent_state == "cancel"
        )

    @api.ondelete(at_uninstall=False)
    def _unlink_except_billed(self):
        self._check_not_billed()

    def _check_not_billed(self):
        billed = self.filtered(lambda m: m.state == "billed")
        if billed:
            raise UserError(
                self.env._(
                    "The concepts %s are already billed: their matches cannot "
                    "be changed nor removed.",
                    ", ".join(billed.concept_id.mapped("description")),
                )
            )

    @api.model
    def _get_draft_domain(self, lines):
        """Draft matches of ``lines`` of every CFDI."""
        return [
            ("purchase_line_id", "in", lines.ids),
            ("invoice_line_id", "=", False),
            ("document_id.vendor_bill_id", "=", False),
        ]

    def _get_draft_quantities(self, lines):
        """Quantity of the draft matches of ``lines`` of every CFDI, by line
        and voucher type of the CFDI (credit notes apart from invoices)."""
        quantities = defaultdict(float)
        for match in self.search(self._get_draft_domain(lines)):
            key = (match.purchase_line_id, match.document_id.voucher_type)
            quantities[key] += match.quantity
        return quantities
