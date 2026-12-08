# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, float_is_zero, float_round

from .purchase_order_line import normalize_text, strip_code_prefix


class L10nMxSatDocumentConcept(models.Model):
    _name = "l10n_mx_sat.document.concept"
    _description = "Concept of a SAT CFDI"
    _order = "document_id, sequence, id"

    document_id = fields.Many2one(
        comodel_name="l10n_mx_sat.document",
        string="SAT CFDI",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="document_id.company_id", store=True)
    sequence = fields.Integer(default=1)
    no_identificacion = fields.Char(string="Vendor Code")
    description = fields.Char()
    product_service_code = fields.Char(string="SAT Product Code")
    # The precision of the XML, so the bill keeps its amounts
    quantity = fields.Float(digits=(16, 6))
    unit_code = fields.Char(string="SAT Unit")
    unit_name = fields.Char(string="Unit")
    uom_id = fields.Many2one(
        comodel_name="uom.uom",
        string="Unit of Measure",
        compute="_compute_uom_id",
        help="Unit of measure of the SAT unit of the concept.",
    )
    # The 6 decimals of ValorUnitario: the bill rounds it up (see
    # _get_invoice_price_unit) and keeps the amount of the XML
    price_unit = fields.Float(string="Unit Price", digits=(16, 6))
    amount = fields.Float()
    discount_amount = fields.Float(string="Discount")
    tax_amount = fields.Float(string="Taxes Amount")
    tax_summary = fields.Char(string="Taxes")
    no_purchase = fields.Boolean(
        string="Without Purchase Order",
        help="Billed without purchase order line: with the product of its vendor "
        "code, if any, and the taxes of the CFDI.",
    )
    match_ids = fields.One2many(
        comodel_name="l10n_mx_sat.purchase.match",
        inverse_name="concept_id",
        string="Purchase Matches",
    )
    qty_matched = fields.Float(
        string="Matched Quantity",
        digits=(16, 6),
        compute="_compute_qty_matched",
        help="Quantity of the CFDI matched with purchase order lines, in the "
        "unit of the CFDI.",
    )
    qty_pending = fields.Float(
        string="Pending Quantity",
        digits=(16, 6),
        compute="_compute_qty_matched",
        help="Quantity of the CFDI still to match, in the unit of the CFDI.",
    )
    match_state = fields.Selection(
        selection=[
            ("unmatched", "Not matched"),
            ("partial", "Partially matched"),
            ("matched", "Matched"),
            ("no_purchase", "Without purchase order"),
            ("billed", "Billed"),
        ],
        compute="_compute_qty_matched",
    )

    _document_sequence_uniq = models.Constraint(
        "UNIQUE(document_id, sequence)",
        "A concept of the CFDI already has this sequence.",
    )

    @api.depends(
        "quantity",
        "unit_code",
        "no_purchase",
        "match_ids.quantity",
        "match_ids.invoice_line_id",
        "match_ids.purchase_line_id.product_uom_id",
    )
    def _compute_qty_matched(self):
        # The state also depends on what is billed and on the drafts of other
        # CFDIs: see ``l10n_mx_sat.document._invalidate_purchase_states``
        for concept in self:
            concept.qty_matched = sum(
                match.quantity / concept._get_line_factor(match.purchase_line_id)
                for match in concept.match_ids
            )
            concept.qty_pending = concept.quantity - concept.qty_matched
        pendings = self._get_shortfall_pendings()
        for concept in self:
            if concept.no_purchase:
                concept.match_state = "no_purchase"
            elif concept.match_ids and all(
                match.state == "billed" for match in concept.match_ids
            ):
                concept.match_state = "billed"
            elif concept._is_matched(pendings):
                concept.match_state = "matched"
            elif concept.match_ids:
                concept.match_state = "partial"
            else:
                concept.match_state = "unmatched"

    @api.constrains("no_purchase")
    def _check_no_purchase(self):
        for concept in self.filtered("no_purchase"):
            if concept.match_ids or concept.document_id.purchase_order_ids:
                raise ValidationError(
                    self.env._(
                        "The concept '%s' is matched with purchase orders: remove "
                        "its matches (or the orders of the whole CFDI) before "
                        "billing it without purchase order.",
                        concept.description,
                    )
                )

    def write(self, vals):
        # The concepts are the ones of the XML: only whether they are billed
        # without purchase order changes, while the CFDI can be billed
        if vals.keys() - {"no_purchase"}:
            raise UserError(
                self.env._(
                    "The concepts of a CFDI are the ones of its XML: only "
                    "whether they are billed without purchase order can change."
                )
            )
        for document in self.document_id:
            document._check_purchase_reconcilable()
        return super().write(vals)

    def _get_vendor_product(self, vendor):
        """Product of the vendor code of the concept for ``vendor``, the one
        learned when billing (see ``_learn_purchase_vendor_codes``): the exact
        code, ignoring case, of a single product."""
        self.ensure_one()
        code = (self.no_identificacion or "").strip().upper()
        Product = self.env["product.product"]
        if not code:
            return Product
        escaped = code.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sellers = self.env["product.supplierinfo"].search(
            [
                ("partner_id.commercial_partner_id", "=", vendor.id),
                ("product_code", "=ilike", escaped),
                ("company_id", "in", [False, self.company_id.id]),
            ]
        )
        products = Product.union(
            *(
                seller.product_id or seller.product_tmpl_id.product_variant_id
                for seller in sellers
                if (seller.product_code or "").strip().upper() == code
            )
        )
        # Several products with the code: none, rather than a wrong one
        return products if len(products) == 1 else Product

    def _prepare_no_purchase_line_vals(self, vendor):
        """Bill line of a concept without purchase order: the product of its
        vendor code, if any, with the quantity and the price of the CFDI. Its
        account is the one of the product, or of the journal, as any line."""
        self.ensure_one()
        product = self._get_vendor_product(vendor)
        uom = self.uom_id
        if product and not (uom and uom._has_common_reference(product.uom_id)):
            uom = product.uom_id
        vals = {
            "name": self.description,
            "quantity": self.quantity,
            "price_unit": self._get_invoice_price_unit(),
            "product_uom_id": uom.id,
        }
        if product:
            vals["product_id"] = product.id
        return vals

    def _get_shortfall_pendings(self):
        """State of the purchase order lines of the concepts that need the
        shortfall tolerance (see ``_get_line_states``), at once."""
        concepts = self.filtered(
            lambda c: c.match_ids
            and float_compare(
                c.qty_pending, c._get_quantity_tolerance(), precision_digits=6
            )
            > 0
        )
        return self._get_line_states(
            concepts.match_ids.purchase_line_id,
            set(concepts.document_id.mapped("voucher_type")),
        )

    @api.model
    def _get_line_states(self, lines, voucher_types):
        """By purchase order line and voucher type: its quantity pending (what
        is left to bill, billed for a credit note, minus the draft matches of
        every CFDI) and the CFDIs with draft matches on it whose quantity is
        not exact in its unit. One search for all the lines."""
        if not lines:
            return {}
        quantities = defaultdict(float)
        inexact = defaultdict(set)
        Match = self.env["l10n_mx_sat.purchase.match"]
        for match in Match.search(Match._get_draft_domain(lines)):
            line = match.purchase_line_id
            key = (line, match.document_id.voucher_type)
            quantities[key] += match.quantity
            if match.concept_id._is_inexact_on(line):
                inexact[key].add(match.document_id)
        return {
            (line, voucher_type): (
                (line.qty_invoiced if voucher_type == "E" else line.qty_to_invoice)
                - quantities[line, voucher_type],
                inexact[line, voucher_type],
            )
            for line in lines
            for voucher_type in voucher_types
        }

    def _get_quantity_tolerance(self, shortfall=False, pendings=None):
        """Half the smallest quantity the purchase order lines of the concept
        can take, in the unit of the concept: 13 pieces matched with a line in
        dozens are 1.08 dozens, 12.96 pieces, and the 0.04 pieces left cannot
        be matched. A whole one over the quantity of a concept smaller than
        it, matched with that smallest quantity.

        For what is left to match (``shortfall``), a whole one for the lines
        that cannot take the quantity of the concept and have nothing free
        (see ``_rounds_on_full_line``), with their states from ``pendings``
        (see ``_get_line_states``) when given."""
        self.ensure_one()
        digits = self.env["decimal.precision"].precision_get("Product Unit")
        step = 10**-digits
        lines = self.match_ids.purchase_line_id
        voucher_type = self.document_id.voucher_type
        if (
            shortfall
            and lines
            and any((line, voucher_type) not in (pendings or {}) for line in lines)
        ):
            pendings = self._get_line_states(lines, {voucher_type})
        tolerances = [step / 2]
        for line in lines:
            factor = self._get_line_factor(line)
            if shortfall:
                whole = self._rounds_on_full_line(line, *pendings[line, voucher_type])
            else:
                whole = float_compare(self.quantity * factor, step, digits) < 0
            tolerances.append((step if whole else step / 2) / factor)
        return max(tolerances)

    def _is_inexact_on(self, line):
        """The quantity of the concept cannot be told exactly in the unit and
        precision of ``line``: a conversion of units, or more decimals than
        the precision."""
        self.ensure_one()
        digits = self.env["decimal.precision"].precision_get("Product Unit")
        return self._get_invoice_uom(line) != line.product_uom_id or (
            float_compare(
                float_round(self.quantity, precision_digits=digits),
                self.quantity,
                precision_digits=6,
            )
            != 0
        )

    def _rounds_on_full_line(self, line, pending, inexact_documents):
        """The quantity of the concept is not exact in ``line`` (see
        ``_is_inexact_on``) and the line has nothing free (``pending``: billed
        and draft matches of every CFDI take its quantity). ``purchase``
        rounds the quantities billed, so the last CFDI of the line can find
        one unit of precision less than it needs: it is the rounding, not the
        quantity of other CFDI. That rounding comes from what is already
        billed (credited, for a credit note) or from the draft matches of
        other CFDIs not exact in the line (``inexact_documents``): a line
        without them cannot take more than its quantity."""
        self.ensure_one()
        digits = self.env["decimal.precision"].precision_get("Product Unit")
        if float_compare(pending, 0, precision_digits=digits) > 0:
            return False
        if self.document_id.voucher_type == "E":
            billed = line.invoice_lines.filtered(
                lambda aml: aml.move_id.move_type == "in_refund"
                and aml.parent_state != "cancel"
            )
        else:
            billed = not float_is_zero(line.qty_invoiced, precision_digits=digits)
        others = set(inexact_documents) - {self.document_id}
        return bool(billed or others) and self._is_inexact_on(line)

    def _is_matched(self, pendings=None):
        """Nothing of the concept is pending to match, within what its
        purchase order lines can take (``pendings``: see
        ``_get_quantity_tolerance``)."""
        self.ensure_one()
        # The shortfall tolerance only when needed: it searches the drafts
        return bool(self.match_ids) and any(
            float_compare(
                self.qty_pending,
                self._get_quantity_tolerance(shortfall=shortfall, pendings=pendings),
                precision_digits=6,
            )
            <= 0
            for shortfall in (False, True)
        )

    @api.depends("unit_code")
    def _compute_uom_id(self):
        # One search for the SAT units of every concept read at once
        Uom = self.env["uom.uom"]
        uoms = {}
        codes = list(set(self.filtered("unit_code").mapped("unit_code")))
        if codes and "unspsc_code_id" in Uom._fields:
            for uom in Uom.search([("unspsc_code_id.code", "in", codes)]):
                uoms.setdefault(uom.unspsc_code_id.code, uom)
        for concept in self:
            concept.uom_id = uoms.get(concept.unit_code, Uom)

    def _get_uom_from_unit_code(self):
        """Unit of measure matching the SAT ``ClaveUnidad`` of the concept, if
        the UNSPSC codes of ``product_unspsc`` are installed."""
        self.ensure_one()
        return self.uom_id

    def _get_invoice_uom(self, line):
        """Unit of measure of the bill line of the concept matched with the
        purchase order ``line``: the unit of the CFDI when it converts to the
        unit of the line, so the bill keeps the quantities and prices of the
        CFDI; else the unit of the line."""
        self.ensure_one()
        uom = self._get_uom_from_unit_code()
        line_uom = line.product_uom_id
        if uom and line_uom and uom != line_uom and uom._has_common_reference(line_uom):
            return uom
        return line_uom

    def _has_uom_conflict(self, line):
        """The SAT unit of the concept does not convert to the unit of the
        purchase order ``line``: the bill takes the quantity and the price of
        the CFDI in the unit of the line."""
        self.ensure_one()
        uom = self._get_uom_from_unit_code()
        line_uom = line.product_uom_id
        return bool(uom and line_uom and not uom._has_common_reference(line_uom))

    def _get_invoice_quantity_and_price(self, line):
        """Quantity and unit price of the concept in the unit of the purchase
        order ``line``. The CFDI values are kept when the SAT unit is unknown
        or not convertible."""
        self.ensure_one()
        quantity, price_unit = self.quantity, self.price_unit
        uom = self._get_invoice_uom(line)
        line_uom = line.product_uom_id
        if uom != line_uom:
            converted = uom._compute_quantity(quantity, line_uom, round=False)
            if converted:
                price_unit = price_unit * quantity / converted
                quantity = converted
        return quantity, price_unit

    def _get_line_factor(self, line):
        """Units of the purchase order ``line`` in one unit of the concept."""
        self.ensure_one()
        quantity = self._get_invoice_quantity_and_price(line)[0]
        return quantity / self.quantity if self.quantity and quantity else 1.0

    def _get_invoice_quantities(self):
        """Quantity of the CFDI each match of the concept bills, in the unit
        of the CFDI. Once the concept is matched, the last match takes the
        rest, so its bill lines add up to the quantity and the amount of the
        CFDI whatever the rounding of the purchase order units."""
        self.ensure_one()
        digits = self.env["decimal.precision"].precision_get("Product Unit")
        quantities = {
            match: float_round(
                match.quantity / self._get_line_factor(match.purchase_line_id),
                precision_digits=digits,
            )
            for match in self.match_ids
        }
        if self.match_ids and self._is_matched():
            last = self.match_ids[-1]
            quantities[last] = self.quantity - sum(
                quantity for match, quantity in quantities.items() if match != last
            )
        return quantities

    def _get_currency(self):
        self.ensure_one()
        return self.document_id._get_purchase_currency()

    def _get_invoice_price_unit(self):
        """Unit price of the bill lines of the concept: the ``ValorUnitario``
        of the CFDI, rounded up to the precision of "Product Price" when it
        has more decimals. Only when its quantity at that price, rounded to
        the currency, is below the ``Importe`` (the SAT accepts an ``Importe``
        rounded up), the price is the ``Importe`` by unit rounded up: the
        discount of the lines (see ``_get_invoice_gross``) is never
        negative."""
        self.ensure_one()
        digits = self.env["decimal.precision"].precision_get("Product Price")
        price_unit = float_round(
            self.price_unit, precision_digits=digits, rounding_method="UP"
        )
        if (
            self.quantity
            and self._get_currency().compare_amounts(
                self.quantity * price_unit, self.amount
            )
            < 0
        ):
            price_unit = float_round(
                self.amount / self.quantity,
                precision_digits=digits,
                rounding_method="UP",
            )
        return price_unit

    def _get_invoice_gross(self):
        """Amount of the bill lines of the concept before their discount: its
        ``Importe`` when its quantity at the price of the bill gives it, or
        that quantity at that price otherwise. The discount of the lines
        takes it to the ``Importe`` less the ``Descuento`` of the XML,
        whatever the rounding of the price and of the ``Importe``."""
        self.ensure_one()
        gross = self.quantity * self._get_invoice_price_unit()
        if self._get_currency().compare_amounts(gross, self.amount):
            return gross
        return self.amount

    def _get_discount_percent(self):
        self.ensure_one()
        if not self.amount or not self.discount_amount:
            return 0.0
        return self.discount_amount / self.amount * 100

    def _find_candidate_lines(self, lines):
        """Purchase lines matching the concept, best criterion first.

        1. ``NoIdentificacion`` equal to the internal reference of the product
           or to the vendor code of the product for the vendor of the line.
        2. Description equal (normalized) to the line description, the product
           name or the vendor product name.
        3. A single line with the same unit price.

        When several lines match by code or description (same product ordered
        several times), the ones with the same unit price are preferred.
        """
        self.ensure_one()
        price_matches = lines.filtered(
            lambda line: not line.currency_id.compare_amounts(
                line.price_unit, self.price_unit
            )
        )
        code = (self.no_identificacion or "").strip().upper()
        if code:
            matches = lines.filtered(
                lambda line: (line.product_id.default_code or "").strip().upper()
                == code
                or code
                in line._l10n_mx_sat_get_vendor_codes(
                    line.partner_id.commercial_partner_id
                )
            )
            if matches:
                return (matches & price_matches) or matches
        description = normalize_text(strip_code_prefix(self.description))
        if description:
            matches = lines.filtered(
                lambda line: description
                in line._l10n_mx_sat_get_descriptions(
                    line.partner_id.commercial_partner_id
                )
            )
            if matches:
                return (matches & price_matches) or matches
        if len(price_matches) == 1:
            return price_matches
        return lines.browse()
