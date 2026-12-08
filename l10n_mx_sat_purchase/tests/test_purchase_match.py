# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

from odoo.addons.l10n_mx_sat_purchase import post_init_hook

from .common import COMPANY_RFC, OTHER_RFC, VENDOR_RFC, PurchaseMatchCommon

SAT_CLIENT = (
    "odoo.addons.l10n_mx_sat.models.res_company.ResCompany.l10n_mx_sat_get_client"
)
CFDI_UNITS = ("uom.product_uom_unit", "uom.product_uom_kgm")


@tagged("post_install", "-at_install")
class TestPurchaseMatch(PurchaseMatchCommon, TransactionCase):
    def _create_bill(self, order, quantity=None, price_unit=None, ref=False):
        """Bill ``order`` with the standard flow, changing the quantity or the
        price of its line."""
        order.action_create_invoice()
        move = order.invoice_ids.sorted("id")[-1]
        line = move.invoice_line_ids
        line.write(
            {
                "quantity": quantity or line.quantity,
                "price_unit": price_unit or line.price_unit,
            }
        )
        move.ref = ref
        return move

    def _create_credit_note_document(self, uuid, quantity=1):
        return self._create_document(
            uuid,
            voucher_type="E",
            series="NC",
            concepts=[
                {"description": "Service", "quantity": quantity, "price_unit": 1422.41}
            ],
        )

    def _create_user(self, *groups):
        return self.env["res.users"].create(
            {
                "name": "Reconciler",
                "login": f"l10n_mx_sat_reconciler_{len(groups)}_{groups[-1]}",
                "company_id": self.company.id,
                "company_ids": [Command.set(self.company.ids)],
                "group_ids": [Command.set([self.env.ref(g).id for g in groups])],
            }
        )

    def _match_all(self, document, orders=None):
        """Match every concept of ``document`` with the lines of ``orders``."""
        concepts = document._get_purchase_concepts()
        lines = (orders or self.order).order_line
        return document.action_purchase_match(concepts.ids, lines.ids)

    def _get_lines(self, document):
        """Values of ``get_purchase_lines`` by line id."""
        return {values["id"]: values for values in document.get_purchase_lines()}

    def assertCfdiReceived(self, move):
        """With l10n_mx_edi, its decoder registers the XML as the received CFDI."""
        if "l10n_mx_edi_invoice_document_ids" in move._fields:
            xml = move.attachment_ids.filtered(
                lambda a: a.mimetype == "application/xml"
            )
            document = move.l10n_mx_edi_invoice_document_ids
            self.assertEqual(
                (document.state, document.attachment_id), ("invoice_received", xml)
            )

    @contextmanager
    def assertRaisesText(self, exception, text):
        """``assertRaises`` of Odoo, which rolls back what the failing call
        wrote, checking the message of the error."""
        with self.assertRaises(exception) as error:
            yield
        self.assertIn(text, str(error.exception))

    def assertChatterWarns(self, move, text):
        self.assertTrue(move.message_ids.filtered(lambda m: text in (m.body or "")))

    # ------------------------------------------------------------------
    # CFDIs of the vendor
    # ------------------------------------------------------------------

    def test_selectable_domain(self):
        Document = self.env["l10n_mx_sat.document"]
        other_vendor = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000030", OTHER_RFC, moneda="USD"
        )
        # Without partner nor currency: every pending received CFDI of the company
        self.assertEqual(
            Document.search(Document._get_selectable_domain(self.company)),
            self.document | other_vendor,
        )
        self.assertEqual(
            Document.search(
                Document._get_selectable_domain(self.company, self.vendor, self.mxn)
            ),
            self.document,
        )

    def test_search_documents(self):
        Document = self.env["l10n_mx_sat.document"]
        other_vendor = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000002", OTHER_RFC
        )
        other_currency = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000003", moneda="USD", folio="3"
        )
        billed = self._create_document("AAAAAAAA-0000-0000-0000-000000000004")
        billed._sat_write(
            {
                "vendor_bill_id": self.env["account.move"]
                .create({"move_type": "in_invoice"})
                .id
            }
        )
        cancelled = self._create_document("AAAAAAAA-0000-0000-0000-000000000005")
        cancelled._sat_write({"sat_status": "cancelled"})
        result = Document.get_purchase_documents(self.vendor.id)
        records = {values["id"]: values for values in result["records"]}
        # Other vendors and cancelled CFDIs are never offered
        self.assertEqual(result["length"], 3)
        self.assertEqual(set(records), {self.document.id, other_currency.id, billed.id})
        self.assertNotIn(other_vendor.id, records)
        self.assertNotIn(cancelled.id, records)
        values = records[self.document.id]
        self.assertEqual(
            (
                values["series"],
                values["folio_number"],
                values["total"],
                values["currency_code"],
                values["voucher_type"],
                values["purchase_match_state"],
            ),
            ("A", "1", 1650.0, "MXN", "I", "unmatched"),
        )
        self.assertEqual(records[billed.id]["purchase_match_state"], "billed")
        # The screen filters with its own domain, e.g. the CFDIs not billed
        result = Document.get_purchase_documents(
            self.vendor.id, [("vendor_bill_id", "=", False)]
        )
        self.assertEqual(result["length"], 2)
        self.assertEqual(
            {values["id"] for values in result["records"]},
            {self.document.id, other_currency.id},
        )

    def test_extension_points(self):
        # A module leaves CFDIs out of _get_selectable_domain (e.g. its fiscal
        # folio is already in another bill): they are not proposed as not
        # billed and cannot be matched nor billed
        Document = self.env.registry["l10n_mx_sat.document"]
        document = self.document
        get_selectable_domain = Document._get_selectable_domain

        def _get_selectable_domain(self, company, partner=None, currency=None):
            return get_selectable_domain(self, company, partner, currency) + [
                ("id", "!=", document.id)
            ]

        line = self.order.order_line[0]
        concept = document._get_purchase_concepts()
        with patch.object(Document, "_get_selectable_domain", _get_selectable_domain):
            Documents = self.env["l10n_mx_sat.document"]
            self.assertFalse(
                Documents.get_purchase_documents(self.vendor.id, selectable=True)[
                    "records"
                ]
            )
            # All of them are still shown, telling they cannot be billed
            result = Documents.get_purchase_documents(self.vendor.id)
            self.assertEqual(result["length"], 1)
            self.assertFalse(result["records"][0]["selectable"])
            # Not even a match created directly
            with self.assertRaisesText(UserError, "cannot be billed"):
                self.Match.create(
                    {
                        "concept_id": concept.id,
                        "purchase_line_id": line.id,
                        "quantity": 1,
                    }
                )
            for action in (
                lambda: document.action_purchase_match(concept.ids, line.ids),
                document.action_purchase_suggest,
                document.action_purchase_create_bill,
            ):
                with self.assertRaisesText(UserError, "cannot be billed"):
                    action()
        result = self.env["l10n_mx_sat.document"].get_purchase_documents(
            self.vendor.id, selectable=True
        )
        self.assertEqual(result["length"], 1)
        self.assertTrue(result["records"][0]["selectable"])
        # _check_purchase_billable is checked once, before the bill is created
        document.action_purchase_suggest()

        with patch.object(
            Document,
            "_check_purchase_billable",
            lambda self: "The CFDI is cancelled in the SAT.",
        ):
            action = document.action_purchase_create_bill()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(
            action["params"]["message"], "The CFDI is cancelled in the SAT."
        )
        self.assertFalse(document.vendor_bill_id)
        document.action_purchase_create_bill()
        self.assertTrue(document.vendor_bill_id)

    def test_match_concept_fixed(self):
        # A match cannot move to another concept (e.g. of a CFDI that cannot
        # be billed): it would skip the checks of its creation
        other = self._create_document(
            "AAAAAAAA-0000-0000-0000-0000000003A0", folio="3A0"
        )
        self._match_all(self.document)
        match = self.document.purchase_match_ids
        concept = match.concept_id
        match.write({"quantity": 1, "suggested": False})
        for vals in (
            {"concept_id": other._get_purchase_concepts().id},
            {"concept_id": concept.id},
            {"document_id": other.id},
            {"company_id": self.env["res.company"].create({"name": "Other"}).id},
            {"purchase_line_id": self._create_order().order_line.id},
        ):
            with self.assertRaisesText(UserError, "Only the quantity"):
                match.write(vals)
        self.assertEqual(
            (match.concept_id, match.document_id, match.quantity),
            (concept, self.document, 1),
        )

    def test_search_documents_queries(self):
        # Whether each CFDI can be billed takes the same queries for any number
        Documents = self.env["l10n_mx_sat.document"]

        def count_queries():
            self.env.flush_all()
            self.env.invalidate_all()
            before = self.env.cr.sql_log_count
            Documents.get_purchase_documents(self.vendor.id)
            return self.env.cr.sql_log_count - before

        # Once warm: the first call fills the caches of the registry
        count_queries()
        queries = count_queries()
        for number in range(5):
            self._create_document(
                f"AAAAAAAA-0000-0000-0000-0000000003{number:02d}",
                folio=str(300 + number),
            )
        self.assertEqual(count_queries(), queries)

    def test_search_documents_pages(self):
        Document = self.env["l10n_mx_sat.document"]
        for number in range(34):
            self._create_document(
                f"AAAAAAAA-0000-0000-0000-0000000002{number:02d}",
                folio=str(100 + number),
            )
        first = Document.get_purchase_documents(self.vendor.id, limit=30)
        second = Document.get_purchase_documents(self.vendor.id, limit=30, offset=30)
        self.assertEqual((first["length"], second["length"]), (35, 35))
        self.assertEqual((len(first["records"]), len(second["records"])), (30, 5))
        ids = [values["id"] for values in first["records"] + second["records"]]
        self.assertEqual(len(set(ids)), 35)
        # The newest first: the same date, the last created first
        self.assertEqual(ids[-1], self.document.id)

    def test_company_without_rfc(self):
        Document = self.env["l10n_mx_sat.document"]
        self.company.vat = False
        self.assertFalse(Document.search(Document._get_selectable_domain(self.company)))
        # Not even a CFDI without receiver RFC is offered
        self.document._sat_write({"receiver_rfc": False})
        self.assertFalse(Document.get_purchase_documents(self.vendor.id)["records"])
        with self.assertRaisesText(UserError, "cannot be billed"):
            self.document.action_purchase_suggest()
        with self.assertRaisesText(UserError, "cannot be billed"):
            self.document.action_purchase_create_bill()

    def test_vendor_without_rfc(self):
        Document = self.env["l10n_mx_sat.document"]
        vendor = self.env["res.partner"].create({"name": "No RFC"})
        self._create_order(vendor)
        # Not even a CFDI without issuer RFC is offered
        self.document._sat_write({"issuer_rfc": False})
        self.assertFalse(Document.get_purchase_documents(vendor.id)["records"])
        # Nor the orders of the vendors without RFC to such a CFDI
        self.assertFalse(self.document.get_purchase_lines())
        vendor.vat = VENDOR_RFC
        self.document._sat_write({"issuer_rfc": VENDOR_RFC})
        self.assertEqual(
            Document.get_purchase_documents(vendor.id)["records"][0]["id"],
            self.document.id,
        )

    def test_display_name(self):
        post_init_hook(self.env)
        self.assertEqual(
            self.document.display_name,
            f"A-1 | SOLUCIONES DEMO | 1,650.00 MXN | {self.document.uuid}",
        )

    def test_document_cannot_be_reconciled(self):
        other_vendor = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000006", OTHER_RFC
        )
        cancelled = self._create_document("AAAAAAAA-0000-0000-0000-000000000007")
        cancelled._sat_write({"sat_status": "cancelled"})
        with self.assertRaisesText(UserError, "cannot be billed"):
            cancelled.action_purchase_create_bill()
        # A CFDI of another vendor finds none of its orders, and cannot take them
        self.assertFalse(other_vendor.get_purchase_lines())
        concept = other_vendor._get_purchase_concepts()
        with self.assertRaisesText(ValidationError, "cannot be matched"):
            self.Match.create(
                {
                    "concept_id": concept.id,
                    "purchase_line_id": self.order.order_line.id,
                    "quantity": 1,
                }
            )

    # ------------------------------------------------------------------
    # Concepts
    # ------------------------------------------------------------------

    def test_concepts_parsed(self):
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000010",
            concepts=[
                {
                    "description": "Tornillo 1/4",
                    "quantity": 10,
                    "price_unit": 2.5,
                    "code": "TOR-14",
                    "unit": "H87",
                    "unit_name": "Pieza",
                    "discount": 5,
                },
                {
                    "description": "Flete",
                    "quantity": 1,
                    "price_unit": 100,
                    "tax": False,
                },
            ],
        )
        concepts = document._get_cfdi_concepts()
        self.assertEqual(len(concepts), 2)
        self.assertEqual(
            concepts[0],
            {
                "sequence": 1,
                "no_identificacion": "TOR-14",
                "description": "Tornillo 1/4",
                "product_service_code": "01010101",
                "quantity": 10.0,
                "unit_code": "H87",
                "unit_name": "Pieza",
                "price_unit": 2.5,
                "amount": 25.0,
                "discount_amount": 5.0,
                "tax_amount": 3.2,
                "tax_summary": "IVA 16%",
            },
        )
        self.assertEqual(concepts[1]["tax_amount"], 0.0)
        self.assertFalse(concepts[1]["unit_name"])
        self.assertEqual(concepts[1]["tax_summary"], "")
        self.assertFalse(concepts[1]["no_identificacion"])
        self.assertEqual(
            document._get_cfdi_amounts(),
            {"subtotal": 125.0, "discount": 5.0, "total": 123.2},
        )
        # Saved the first time they are asked for, and only then
        self.assertFalse(document.purchase_concept_ids)
        values = document.get_purchase_concepts()
        records = document.purchase_concept_ids
        self.assertEqual([v["id"] for v in values], records.ids)
        self.assertEqual(
            {
                name: values[0][name]
                for name in (
                    "description",
                    "quantity",
                    "qty_matched",
                    "qty_pending",
                    "match_state",
                    "tax_summary",
                )
            },
            {
                "description": "Tornillo 1/4",
                "quantity": 10.0,
                "qty_matched": 0.0,
                "qty_pending": 10.0,
                "match_state": "unmatched",
                "tax_summary": "IVA 16%",
            },
        )
        self.assertEqual(document.get_purchase_concepts(), values)
        self.assertEqual(document.purchase_concept_ids, records)
        self.assertEqual(records[0]._get_discount_percent(), 20.0)
        self.assertEqual(records[1]._get_discount_percent(), 0.0)

    def test_cfdi_external_entity(self):
        raw = self.document.attachment_id.raw
        with tempfile.NamedTemporaryFile(suffix=".txt") as secret:
            secret.write(b"SECRET-OF-THE-SERVER")
            secret.flush()
            doctype = (
                b"<!DOCTYPE cfdi:Comprobante "
                b'[<!ENTITY xxe SYSTEM "'
                + Path(secret.name).as_uri().encode()
                + b'">]>'
            )
            header, body = raw.split(b"\n", 1)
            # In an element the entity is kept as a reference, never loaded
            self.document.attachment_id.write(
                {
                    "raw": header
                    + doctype
                    + body.replace(
                        b"</cfdi:Comprobante>",
                        b"<cfdi:Addenda>&xxe;</cfdi:Addenda></cfdi:Comprobante>",
                    )
                }
            )
            tree = self.document._get_cfdi_tree()
            self.assertIsNotNone(tree)
            self.assertNotIn(b"SECRET-OF-THE-SERVER", etree.tostring(tree))
            self.assertEqual(self.document._get_cfdi_concepts()[0]["quantity"], 1.0)
            # In an attribute it is not well-formed XML: the CFDI is not read
            self.document.attachment_id.write(
                {
                    "raw": header
                    + doctype
                    + body.replace(b'Descripcion="Service"', b'Descripcion="&xxe;"')
                }
            )
            with mute_logger(
                "odoo.addons.l10n_mx_sat_purchase.models.l10n_mx_sat_document"
            ):
                self.assertIsNone(self.document._get_cfdi_tree())

    def test_document_without_attachment(self):
        document = self.env["l10n_mx_sat.document"]._sat_create(
            [
                {
                    "company_id": self.company.id,
                    "uuid": "AAAAAAAA-0000-0000-0000-000000000031",
                    "document_kind": "cfdi",
                    "direction": "received",
                    "voucher_type": "I",
                }
            ]
        )
        self.assertIsNone(document._get_cfdi_tree())
        self.assertEqual(document._get_cfdi_concepts(), [])

    def test_exempt_tax(self):
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000032",
            concepts=[
                {
                    "description": "Libro",
                    "quantity": 1,
                    "price_unit": 100.0,
                    "tax": "exempt",
                }
            ],
        )
        concept = document._get_cfdi_concepts()[0]
        self.assertEqual(
            (concept["tax_summary"], concept["tax_amount"]), ("IVA Exempt", 0.0)
        )

    @mute_logger("odoo.addons.l10n_mx_sat_purchase.models.l10n_mx_sat_document")
    def test_concepts_of_invalid_xml(self):
        self.document.attachment_id.write({"raw": b"<broken"})
        self.assertIsNone(self.document._get_cfdi_tree())
        self.assertEqual(self.document._get_cfdi_concepts(), [])
        self.assertEqual(self.document._get_cfdi_amounts()["total"], 1650.0)
        self.assertEqual(self.document.get_purchase_concepts(), [])
        with self.assertRaisesText(UserError, "has no concepts to bill"):
            self.document.action_purchase_create_bill()

    @mute_logger("odoo.addons.l10n_mx_sat_purchase.models.l10n_mx_sat_document")
    def test_bill_unreadable_xml(self):
        self._match_all(self.document)
        self.assertEqual(self.document.purchase_match_state, "ready")
        # Empty, not XML or removed once the concepts exist
        for change in (
            lambda a: a.write({"raw": b""}),
            lambda a: a.write({"raw": b"<broken"}),
            lambda a: a.unlink(),
        ):
            change(self.document.attachment_id)
            with self.assertRaisesText(UserError, "cannot be read"):
                self.document.action_purchase_create_bill()
            self.assertFalse(self.document.vendor_bill_id)

    def test_format_cfdi_tax_quota(self):
        for quota, label in (
            ("0.500000", "IEPS quota 0.50"),
            ("0.352100", "IEPS quota 0.3521"),
        ):
            node = etree.Element(
                "Traslado", Impuesto="003", TipoFactor="Cuota", TasaOCuota=quota
            )
            self.assertEqual(self.document._format_cfdi_tax(node), label)

    # ------------------------------------------------------------------
    # Purchase order lines
    # ------------------------------------------------------------------

    def test_purchase_lines(self):
        contact = self.env["res.partner"].create(
            {"name": "Branch", "parent_id": self.vendor.id}
        )
        contact_order = self._create_order(contact)
        draft = self._create_order(confirm=False)
        other_vendor = self._create_order(
            self.env["res.partner"].create({"name": "Other", "vat": OTHER_RFC})
        )
        billed = self._create_order()
        billed.action_create_invoice()
        usd = self.env.ref("base.USD")
        usd.active = True
        other_currency = self._create_order(confirm=False)
        other_currency.currency_id = usd
        other_currency.button_confirm()
        lines = self._get_lines(self.document)
        # Pending to bill, confirmed, of any contact of the vendor, same currency
        self.assertEqual(set(lines), set((self.order | contact_order).order_line.ids))
        self.assertFalse(
            set(lines)
            & set((draft | other_vendor | billed | other_currency).order_line.ids)
        )
        values = lines[self.order.order_line.id]
        self.assertEqual(values["order_id"][0], self.order.id)
        self.assertEqual(values["product_id"][0], self.product.id)
        self.assertEqual(
            (
                values["price_unit"],
                values["qty_available"],
                values["qty_matched"],
                values["qty_pending"],
            ),
            (1422.41, 1.0, 0.0, 1.0),
        )
        # A credit note takes the billed lines
        credit_note = self._create_credit_note_document(
            "AAAAAAAA-0000-0000-0000-000000000033"
        )
        self.assertEqual(set(self._get_lines(credit_note)), set(billed.order_line.ids))

    def test_purchase_lines_billed(self):
        self._match_all(self.document)
        self.document.action_purchase_create_bill()
        self.assertEqual(self.order.order_line.qty_to_invoice, 0.0)
        # The lines of the billed matches still come, with their order
        lines = self._get_lines(self.document)
        self.assertEqual(set(lines), set(self.order.order_line.ids))
        self.assertEqual(lines[self.order.order_line.id]["order_id"][0], self.order.id)

    def test_purchase_lines_uom_conflict(self):
        self.order.button_cancel()
        product = self._create_product("Wire")
        order = self._create_order(lines=[(product, 5, 10.0), (product, 5, 10.0)])
        order.order_line[1].product_uom_id = self.env.ref("uom.product_uom_kgm")
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000034",
            concepts=[
                {"description": "Wire", "quantity": 5, "price_unit": 10.0},
                {"description": "Wire", "quantity": 5, "price_unit": 10.0},
                {"description": "Wire", "quantity": 5, "price_unit": 10.0},
            ],
        )
        pieces, kilograms, unknown = document._get_purchase_concepts()
        with self._patch_units(document, CFDI_UNITS):
            lines = self._get_lines(document)
        # Pieces do not convert to kilograms nor kilograms to units; a concept
        # without a known unit converts to any
        units_line, kg_line = order.order_line
        self.assertEqual(
            lines[units_line.id]["uom_conflict_concept_ids"], kilograms.ids
        )
        self.assertEqual(lines[kg_line.id]["uom_conflict_concept_ids"], pieces.ids)
        self.assertNotIn(unknown.id, lines[kg_line.id]["uom_conflict_concept_ids"])

    def test_purchase_lines_queries(self):
        self.order.button_cancel()
        product = self._create_product("Wire")
        kg = self.env.ref("uom.product_uom_kgm")
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000036",
            concepts=[
                {"description": "Wire", "quantity": 5, "price_unit": 10.0},
                {"description": "Wire", "quantity": 5, "price_unit": 10.0},
            ],
        )
        document._get_purchase_concepts()
        counts = []
        for number in (2, 8):
            order = self._create_order(lines=[(product, 5, 10.0)] * number)
            order.order_line[::2].product_uom_id = kg
            with self._patch_units(document, CFDI_UNITS):
                self.env.invalidate_all()
                count = self.env.cr.sql_log_count
                lines = document.get_purchase_lines()
                counts.append(self.env.cr.sql_log_count - count)
            self.assertTrue(all(line["uom_conflict_concept_ids"] for line in lines))
            order.button_cancel()
        self.assertEqual(counts[0], counts[1])

    def test_open_reconcile_screen(self):
        self.vendor.vat = VENDOR_RFC.lower()
        self.env["res.partner"].create({"name": "Branch", "parent_id": self.vendor.id})
        action = self.document.action_open_purchase_reconcile()
        self.assertEqual(action["tag"], "l10n_mx_sat_purchase.reconcile")
        self.assertEqual(
            action["context"],
            {
                "l10n_mx_sat_purchase_partner_id": self.vendor.id,
                "l10n_mx_sat_purchase_document_id": self.document.id,
            },
        )
        other = self._create_document("AAAAAAAA-0000-0000-0000-000000000035", OTHER_RFC)
        with self.assertRaisesText(UserError, OTHER_RFC):
            other.action_open_purchase_reconcile()
        user = self._create_user(
            "purchase.group_purchase_user", "l10n_mx_sat.group_sat_user"
        )
        with self.assertRaises(AccessError):
            self.document.with_user(user).action_open_purchase_reconcile()

    def test_reconcile_screen_visibility(self):
        """The menus and the buttons opening the screen are for the users who
        reconcile CFDIs with purchases."""
        action = self.env.ref("l10n_mx_sat_purchase.action_purchase_reconcile")
        menus = self.env.ref("l10n_mx_sat_purchase.menu_purchase_reconcile") | (
            self.env.ref("l10n_mx_sat_purchase.menu_account_purchase_reconcile")
        )
        user = self._create_user(
            "purchase.group_purchase_user",
            "account.group_account_invoice",
            "l10n_mx_sat.group_sat_user",
        )
        group = self.env.ref("l10n_mx_sat_purchase.group_sat_purchase_reconcile")
        buttons = {
            "purchase.order": f'name="{action.id}"',
            "res.partner": f'name="{action.id}"',
            "l10n_mx_sat.document": 'name="action_open_purchase_reconcile"',
        }
        for reconciles in (False, True):
            user.group_ids = [
                Command.link(group.id) if reconciles else Command.unlink(group.id)
            ]
            self.env.registry.clear_cache()
            visible = self.env["ir.ui.menu"].with_user(user)._visible_menu_ids()
            self.assertEqual(bool(set(menus.ids) & visible), reconciles)
            self.assertEqual(set(menus.ids) <= visible, reconciles)
            for model, button in buttons.items():
                views = self.env[model].with_user(user).get_views([(False, "form")])
                self.assertEqual(
                    button in views["views"]["form"]["arch"], reconciles, model
                )

    def test_order_split_in_two_cfdis(self):
        self.order.order_line.product_qty = 10
        first = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000034",
            concepts=[{"description": "Service", "quantity": 6, "price_unit": 1422.41}],
        )
        second = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000035",
            folio="2",
            concepts=[{"description": "Service", "quantity": 6, "price_unit": 1422.41}],
        )
        line = self.order.order_line
        self._match_all(first)
        self.assertEqual(first.purchase_match_state, "ready")
        # The second CFDI sees what the first one left
        values = self._get_lines(second)[line.id]
        self.assertEqual(
            (values["qty_available"], values["qty_matched"], values["qty_pending"]),
            (4.0, 0.0, 4.0),
        )
        values = self._get_lines(first)[line.id]
        self.assertEqual(
            (values["qty_available"], values["qty_matched"], values["qty_pending"]),
            (10.0, 6.0, 4.0),
        )
        self._match_all(second)
        self.assertEqual(second.purchase_concept_ids.qty_pending, 2.0)
        self.assertEqual(second.purchase_match_state, "partial")
        self.assertEqual(second.purchase_concept_ids.match_state, "partial")
        # Nothing left in the line for the rest of the second CFDI
        with self.assertRaisesText(UserError, "Nothing to match"):
            self._match_all(second)
        first.action_purchase_create_bill()
        self.assertEqual(line.qty_to_invoice, 4.0)
        # Billed, the first CFDI keeps its matches out of the drafts
        values = self._get_lines(second)[line.id]
        self.assertEqual(
            (values["qty_available"], values["qty_matched"], values["qty_pending"]),
            (4.0, 4.0, 0.0),
        )

    # ------------------------------------------------------------------
    # Matching by hand
    # ------------------------------------------------------------------

    def test_match_concept_in_several_lines(self):
        bolt = self._create_product("Bolt", default_code="BLT-01")
        orders = self.env["purchase.order"]
        for _number in range(3):
            orders |= self._create_order(lines=[(bolt, 10, 3.0)])
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000026",
            concepts=[
                {
                    "description": "Bolt",
                    "quantity": 12,
                    "price_unit": 3.0,
                    "code": "BLT-01",
                    "discount": 6.0,
                },
            ],
        )
        concept = document._get_purchase_concepts()
        # The lines are filled in the order given
        lines = orders[2].order_line | orders[0].order_line
        document.action_purchase_match(concept.ids, lines.ids)
        self.assertEqual(
            concept.match_ids.mapped(lambda m: (m.purchase_line_id, m.quantity)),
            [(orders[2].order_line, 10.0), (orders[0].order_line, 2.0)],
        )
        self.assertEqual(concept.match_ids.mapped("price_subtotal"), [25.0, 5.0])
        self.assertFalse(concept.match_ids.filtered("suggested"))
        self.assertEqual(concept.match_state, "matched")
        document.action_purchase_create_bill()
        move = document.vendor_bill_id
        self.assertEqual(orders.order_line.mapped("qty_invoiced"), [2.0, 0.0, 10.0])
        self.assertEqual(move.amount_untaxed, 30.0)
        self.assertEqual(concept.match_ids.invoice_line_id, move.invoice_line_ids)
        self.assertEqual(concept.match_state, "billed")

    def test_match_concepts_in_one_line(self):
        self.order.order_line.product_qty = 5
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000036",
            concepts=[
                {"description": "Service A", "quantity": 2, "price_unit": 1422.41},
                {"description": "Service B", "quantity": 3, "price_unit": 1400.0},
            ],
        )
        self._match_all(document)
        line = self.order.order_line
        self.assertEqual(
            document.purchase_match_ids.mapped(
                lambda m: (m.purchase_line_id, m.quantity)
            ),
            [(line, 2.0), (line, 3.0)],
        )
        # Matched again, the same concept and line add up in one match
        document.action_purchase_unmatch()
        concepts = document.purchase_concept_ids
        document.action_purchase_match(concepts[0].ids, line.ids)
        document.purchase_match_ids.quantity = 1
        match = document.purchase_match_ids
        document.action_purchase_match(concepts.ids, line.ids)
        self.assertEqual(match.quantity, 2.0)
        self.assertEqual(len(document.purchase_match_ids), 2)
        document.action_purchase_create_bill()
        move = document.vendor_bill_id
        self.assertEqual(move.invoice_line_ids.purchase_line_id, line)
        self.assertEqual(move.invoice_line_ids.mapped("quantity"), [2.0, 3.0])
        # Each line keeps the price of its concept and the order is noted
        self.assertEqual(move.invoice_line_ids.mapped("price_unit"), [1422.41, 1400.0])
        self.assertChatterWarns(move, "Service B")
        self.assertEqual(line.qty_to_invoice, 0.0)

    def test_cannot_match_beyond_quantities(self):
        self.order.order_line.product_qty = 3
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000037",
            concepts=[{"description": "Service", "quantity": 2, "price_unit": 1422.41}],
        )
        concept = document._get_purchase_concepts()
        line = self.order.order_line
        # More than the concept
        with self.assertRaisesText(ValidationError, "exceeds its quantity in the CFDI"):
            self.Match.create(
                {"concept_id": concept.id, "purchase_line_id": line.id, "quantity": 3}
            )
        # More than the line, counting the drafts of the other CFDIs
        other = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000038",
            folio="2",
            concepts=[{"description": "Service", "quantity": 2, "price_unit": 1422.41}],
        )
        self._match_all(other)
        with self.assertRaisesText(
            ValidationError, "exceeds its quantity pending to bill"
        ):
            self.Match.create(
                {"concept_id": concept.id, "purchase_line_id": line.id, "quantity": 2}
            )
        match = self.Match.create(
            {"concept_id": concept.id, "purchase_line_id": line.id, "quantity": 1}
        )
        with self.assertRaisesText(
            ValidationError, "exceeds its quantity pending to bill"
        ):
            match.quantity = 1.5
        # Nor a quantity that is not positive, nor a line of a draft order
        with self.assertRaisesText(ValidationError, "must be positive"):
            match.quantity = 0
        draft = self._create_order(confirm=False)
        with self.assertRaisesText(ValidationError, "confirmed purchase order"):
            self.Match.create(
                {
                    "concept_id": concept.id,
                    "purchase_line_id": draft.order_line.id,
                    "quantity": 1,
                }
            )
        # The screen only matches what is pending
        with self.assertRaisesText(UserError, "Nothing to match"):
            document.action_purchase_match(concept.ids, line.ids)

    # ------------------------------------------------------------------
    # Suggestions
    # ------------------------------------------------------------------

    def _suggest(self, order, document):
        document.action_purchase_suggest()
        return document.purchase_concept_ids

    def test_suggest_and_undo(self):
        bolt = self._create_product("Bolt", default_code="BLT-01")
        nut = self._create_product("Nut", default_code="NUT-01")
        order = self._create_order(lines=[(bolt, 10, 3.0), (nut, 10, 1.0)])
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000011",
            concepts=[
                {
                    "description": "TUERCA",
                    "quantity": 4,
                    "price_unit": 1.0,
                    "code": "nut-01",
                },
                {
                    "description": "TORNILLO",
                    "quantity": 5,
                    "price_unit": 3.0,
                    "code": "BLT-01",
                },
            ],
        )
        nut_concept, bolt_concept = self._suggest(order, document)
        bolt_line, nut_line = order.order_line
        self.assertEqual(nut_concept.match_ids.purchase_line_id, nut_line)
        self.assertEqual(bolt_concept.match_ids.purchase_line_id, bolt_line)
        self.assertEqual(document.purchase_match_ids.mapped("quantity"), [4.0, 5.0])
        self.assertTrue(all(document.purchase_match_ids.mapped("suggested")))
        # Suggesting again adds nothing: every concept is matched
        self.assertEqual(document.action_purchase_suggest(), [])
        # Undone by match, by concept, by line, or all; then the quantity
        # is changed. An empty list removes nothing.
        matches = document.purchase_match_ids
        document.action_purchase_unmatch(concept_ids=[])
        document.action_purchase_unmatch(match_ids=[], purchase_line_ids=[])
        self.assertEqual(document.purchase_match_ids, matches)
        document.action_purchase_unmatch(match_ids=nut_concept.match_ids.ids)
        self.assertFalse(nut_concept.match_ids)
        self.assertEqual(nut_concept.match_state, "unmatched")
        self._suggest(order, document)
        document.action_purchase_unmatch(concept_ids=nut_concept.ids)
        self.assertEqual(document.purchase_match_ids, bolt_concept.match_ids)
        document.action_purchase_unmatch(purchase_line_ids=bolt_line.ids)
        self.assertFalse(document.purchase_match_ids)
        # A match of any of them goes
        self._suggest(order, document)
        document.action_purchase_unmatch(
            concept_ids=nut_concept.ids, purchase_line_ids=bolt_line.ids
        )
        self.assertFalse(document.purchase_match_ids)
        self._suggest(order, document)
        document.action_purchase_unmatch()
        self.assertFalse(document.purchase_match_ids)
        self._suggest(order, document)
        bolt_concept.match_ids.quantity = 3
        self.assertEqual(bolt_concept.qty_pending, 2.0)
        self.assertEqual(document.purchase_match_state, "partial")
        # Matched by hand, the suggestion is reviewed
        document.action_purchase_match(bolt_concept.ids, bolt_line.ids)
        self.assertFalse(bolt_concept.match_ids.suggested)
        self.assertEqual(bolt_concept.match_ids.quantity, 5.0)
        self.assertTrue(nut_concept.match_ids.suggested)

    def test_suggest_by_vendor_code(self):
        bolt = self._create_product("Bolt", vendor_code="V-BOLT")
        nut = self._create_product("Nut", vendor_code="V-NUT")
        order = self._create_order(lines=[(bolt, 10, 3.0), (nut, 10, 1.0)])
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000012",
            concepts=[
                {
                    "description": "Pieza",
                    "quantity": 4,
                    "price_unit": 1.0,
                    "code": "V-NUT",
                },
                {
                    "description": "Pieza",
                    "quantity": 5,
                    "price_unit": 3.0,
                    "code": "V-BOLT",
                },
            ],
        )
        concepts = self._suggest(order, document)
        self.assertEqual(
            concepts.mapped("match_ids.purchase_line_id.product_id"), nut | bolt
        )

    def test_suggest_by_description(self):
        gear = self._create_product("Engrane de transmisión")
        shaft = self._create_product("Eje")
        shaft.seller_ids = [
            Command.create(
                {"partner_id": self.vendor.id, "product_name": "Flecha de acero"}
            )
        ]
        order = self._create_order(lines=[(gear, 2, 500.0), (shaft, 3, 200.0)])
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000013",
            concepts=[
                {"description": "FLECHA DE  ACERO", "quantity": 1, "price_unit": 200.0},
                {
                    "description": "[X] engrane de transmision",
                    "quantity": 2,
                    "price_unit": 450.0,
                },
                {
                    "description": "Servicio no pedido",
                    "quantity": 1,
                    "price_unit": 999.0,
                },
            ],
        )
        concepts = self._suggest(order, document)
        self.assertEqual(concepts[0].match_ids.purchase_line_id.product_id, shaft)
        self.assertEqual(concepts[1].match_ids.purchase_line_id.product_id, gear)
        self.assertFalse(concepts[2].match_ids)
        self.assertEqual(document.purchase_match_state, "partial")
        # A concept without order line cannot be billed yet
        with self.assertRaisesText(UserError, "Pending: Servicio no pedido"):
            document.action_purchase_create_bill()

    def test_suggest_by_product_and_price(self):
        self.order.button_cancel()
        # Same product ordered twice at different prices: the price decides
        order = self._create_order(
            lines=[(self.product, 1, 1000.0), (self.product, 1, 1422.41)]
        )
        concept = self._suggest(order, self.document)
        self.assertEqual(concept.match_ids.purchase_line_id, order.order_line[1])
        # No line with the CFDI price: the oldest line with pending quantity
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000014",
            concepts=[{"description": "Service", "quantity": 1, "price_unit": 1200.0}],
        )
        concept = self._suggest(order, document)
        self.assertEqual(concept.match_ids.purchase_line_id, order.order_line[0])

    def test_suggest_by_unique_price(self):
        other = self._create_product("Other")
        order = self._create_order(lines=[(other, 1, 50.0), (self.product, 1, 70.0)])
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000015",
            concepts=[
                {"description": "", "quantity": 1, "price_unit": 70.0},
                {"description": "Unknown", "quantity": 1, "price_unit": 123.0},
            ],
        )
        concepts = self._suggest(order, document)
        self.assertEqual(concepts[0].match_ids.purchase_line_id, order.order_line[1])
        self.assertFalse(concepts[1].match_ids)
        # Two lines with the same price: no suggestion
        document.action_purchase_unmatch()
        order.order_line[0].price_unit = 70.0
        concepts = self._suggest(order, document)
        self.assertFalse(concepts.match_ids)

    def test_suggest_oldest_pending_order_first(self):
        old_order = self._create_order(lines=[(self.product, 2, 100.0)])
        new_order = self._create_order(lines=[(self.product, 2, 100.0)])
        old_order.date_approve = "2026-01-01 10:00:00"
        new_order.date_approve = "2026-01-02 10:00:00"
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000016",
            concepts=[
                {"description": "Service", "quantity": 3, "price_unit": 100.0},
                {"description": "Service", "quantity": 2, "price_unit": 100.0},
            ],
        )
        first, second = self._suggest(new_order | old_order, document)
        # The first concept fills the oldest order and goes on in the next one;
        # 4 units are pending: one unit of the second concept is left
        self.assertEqual(
            first.match_ids.mapped(lambda m: (m.purchase_order_id, m.quantity)),
            [(old_order, 2.0), (new_order, 1.0)],
        )
        self.assertEqual(
            second.match_ids.mapped(lambda m: (m.purchase_order_id, m.quantity)),
            [(new_order, 1.0)],
        )
        self.assertEqual(second.qty_pending, 1.0)

    def test_uom_conversion(self):
        unit = self.env.ref("uom.product_uom_unit")
        dozen = self.env.ref("uom.product_uom_dozen")
        product = self._create_product("Eggs", default_code="EGG")
        product.uom_id = unit
        order = self._create_order(lines=[(product, 24, 10.0)])
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000018",
            concepts=[
                {
                    "description": "Eggs",
                    "quantity": 1,
                    "price_unit": 120.0,
                    "code": "EGG",
                    "unit": "DZN",
                },
            ],
        )
        Concept = self.registry["l10n_mx_sat.document.concept"]
        with patch.object(Concept, "_get_uom_from_unit_code", lambda concept: dozen):
            concept = self._suggest(order, document)
            match = concept.match_ids
            self.assertEqual(match.purchase_line_id, order.order_line)
            # A dozen of the CFDI is 12 units of the order, at 10 each
            self.assertEqual((match.quantity, match.price_unit), (12.0, 10.0))
            self.assertEqual(concept.qty_matched, 1.0)
            self.assertFalse(match.price_mismatch)
            with self.assertRaisesText(ValidationError, "exceeds its quantity in"):
                match.quantity = 13
            document.action_purchase_create_bill()
            # Nothing to convert: the price of the CFDI is kept
            empty = concept.new({"quantity": 0}, origin=concept)
            self.assertEqual(
                empty._get_invoice_quantity_and_price(order.order_line), (0.0, 120.0)
            )
        # The bill keeps the dozen of the CFDI
        line = order.invoice_ids.invoice_line_ids
        self.assertEqual(
            (line.quantity, line.price_unit, line.product_uom_id), (1.0, 120.0, dozen)
        )
        self.assertBillIsCfdi(document)
        self.assertEqual(order.order_line.qty_invoiced, 12.0)
        # Without product_unspsc (or an unknown unit) the CFDI values are kept
        self.assertEqual(
            concept._get_invoice_quantity_and_price(order.order_line), (1.0, 120.0)
        )

    # ------------------------------------------------------------------
    # Bills
    # ------------------------------------------------------------------

    def test_create_bill(self):
        self.order.order_line.product_qty = 5
        self._match_all(self.document)
        match = self.document.purchase_match_ids
        self.assertEqual(self.document.purchase_match_state, "ready")
        Document = self.registry["l10n_mx_sat.document"]
        attach_cfdi = Document._attach_cfdi
        linked = []

        def _attach_cfdi(document, move, attachment):
            # The import of the attachment may commit: the CFDI is linked first
            linked.append(document.vendor_bill_id == move)
            return attach_cfdi(document, move, attachment)

        with patch.object(Document, "_attach_cfdi", _attach_cfdi):
            action = self.document.action_purchase_create_bill()
        self.assertEqual(linked, [True])
        move = self.order.invoice_ids
        self.assertEqual(len(move), 1)
        self.assertEqual(action["res_id"], move.id)
        self.assertEqual(self.document.vendor_bill_id, move)
        self.assertEqual(self.document.purchase_match_state, "billed")
        self.assertEqual(move.move_type, "in_invoice")
        self.assertEqual(move.partner_id, self.vendor)
        self.assertEqual(move.ref, "A-1")
        self.assertEqual(move.invoice_origin, self.order.name)
        self.assertEqual(str(move.invoice_date), "2026-02-10")
        line = move.invoice_line_ids
        self.assertEqual(line.product_id, self.product)
        self.assertEqual(line.purchase_line_id, self.order.order_line)
        self.assertEqual((line.quantity, line.price_unit), (1.0, 1422.41))
        self.assertEqual(line.tax_ids, self.tax)
        self.assertEqual(move.amount_total, 1650.0)
        self.assertEqual(self.order.order_line.qty_to_invoice, 4.0)
        self.assertEqual((match.state, match.invoice_line_id), ("billed", line))
        xml = move.attachment_ids.filtered(lambda a: a.mimetype == "application/xml")
        self.assertEqual(len(xml), 1)
        self.assertEqual(xml.raw, self.document.attachment_id.raw)
        self.assertCfdiReceived(move)
        # Set when l10n_mx_sat_vendor_bill is installed
        self.assertEqual(
            getattr(move, "l10n_mx_cfdi_uuid", self.document.uuid), self.document.uuid
        )
        self.assertFalse(
            move.message_ids.filtered(lambda m: "differs" in (m.body or ""))
        )
        # A billed match cannot change, nor the CFDI be billed again
        with self.assertRaisesText(UserError, "already billed"):
            match.quantity = 0.5
        with self.assertRaisesText(UserError, "already billed"):
            match.unlink()
        self.document.action_purchase_unmatch()
        self.assertTrue(match.exists())
        with self.assertRaisesText(UserError, "cannot be billed"):
            self.document.action_purchase_create_bill()
        with self.assertRaisesText(UserError, "cannot be billed"):
            self.document.action_purchase_suggest()

    def test_deleted_bill(self):
        self._match_all(self.document)
        self.document.action_purchase_create_bill()
        match = self.document.purchase_match_ids
        self.document.vendor_bill_id.unlink()
        # The CFDI and its matches can be billed again
        self.assertFalse(self.document.vendor_bill_id)
        self.assertEqual(match.state, "draft")
        self.document.action_purchase_create_bill()
        self.assertEqual(
            match.invoice_line_id, self.document.vendor_bill_id.invoice_line_ids
        )

    def assertBillIsCfdi(self, document, taxes_apart=0.0):
        """The bill of ``document`` has the amounts of its XML, but for the
        ``taxes_apart``: taxes of the XML in lines apart, without equivalent
        purchase tax."""
        move = document.vendor_bill_id
        amounts = document._get_cfdi_amounts()
        concepts = document._get_purchase_concepts()
        self.assertAlmostEqual(
            move.amount_untaxed,
            amounts["subtotal"] - amounts["discount"] + taxes_apart,
        )
        self.assertAlmostEqual(
            move.amount_tax, sum(concepts.mapped("tax_amount")) - taxes_apart
        )
        self.assertAlmostEqual(move.amount_total, amounts["total"])
        self.assertFalse(
            move.message_ids.filtered(
                lambda m: "differs from the total" in (m.body or "")
            )
        )

    def _create_uom_order(self):
        """Order of eggs in dozens and steel in tons, and the units of the
        CFDI concepts: pieces for the eggs, kilograms for the steel."""
        self.order.button_cancel()
        eggs = self._create_product("Eggs")
        eggs.uom_id = self.env.ref("uom.product_uom_dozen")
        steel = self._create_product("Steel")
        steel.uom_id = self.env.ref("uom.product_uom_ton")
        return self._create_order(
            lines=[(eggs, 1, 120.0), (eggs, 1, 120.0), (eggs, 2, 120.0)]
            + [(steel, 1, 20000.0), (steel, 1, 20000.0)]
            + [(steel, 2, 20000.0), (steel, 2, 20000.0)]
        )

    def _patch_units(
        self, document, units=("uom.product_uom_unit", "uom.product_uom_kgm")
    ):
        units = dict(
            zip(
                document._get_purchase_concepts(),
                [self.env.ref(unit) for unit in units],
                strict=False,
            )
        )
        Concept = self.registry["l10n_mx_sat.document.concept"]
        Uom = self.env["uom.uom"]
        return patch.object(
            Concept, "_get_uom_from_unit_code", lambda c: units.get(c, Uom)
        )

    def test_uom_conversion_not_exact(self):
        order = self._create_uom_order()
        __, __, egg_line, __, __, steel_line_2, steel_line_3 = order.order_line
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000048",
            concepts=[
                {"description": "Huevo", "quantity": 13, "price_unit": 10.0},
                {"description": "Acero", "quantity": 1255, "price_unit": 20.0},
            ],
        )
        eggs_concept, steel_concept = document._get_purchase_concepts()
        with self._patch_units(document):
            # 13 pieces are 1.08 dozens: the 0.04 pieces left cannot be matched
            document.action_purchase_match(eggs_concept.ids, egg_line.ids)
            self.assertEqual(eggs_concept.match_ids.quantity, 1.08)
            self.assertAlmostEqual(eggs_concept.qty_pending, 0.04)
            self.assertEqual(eggs_concept.match_state, "matched")
            with self.assertRaisesText(UserError, "Nothing to match"):
                document.action_purchase_match(eggs_concept.ids, egg_line.ids)
            with self.assertRaisesText(ValidationError, "exceeds its quantity in"):
                eggs_concept.match_ids.quantity = 1.09
            # 1255 kg are 1.26 tons, the nearest quantity of the line
            document.action_purchase_match(steel_concept.ids, steel_line_2.ids)
            self.assertEqual(steel_concept.match_ids.quantity, 1.26)
            self.assertEqual(document.purchase_match_state, "ready")
            subtotals = document.purchase_match_ids.mapped("price_subtotal")
            self.assertEqual(subtotals, [130.0, 25100.0])
            document.action_purchase_create_bill()
        # The bill keeps the units, quantities and prices of the CFDI
        lines = document.vendor_bill_id.invoice_line_ids
        self.assertEqual(lines.mapped("quantity"), [13.0, 1255.0])
        self.assertEqual(lines.mapped("price_unit"), [10.0, 20.0])
        self.assertEqual(
            lines.product_uom_id,
            self.env.ref("uom.product_uom_unit") | self.env.ref("uom.product_uom_kgm"),
        )
        self.assertBillIsCfdi(document)
        # purchase converts the bill quantities rounding up
        self.assertEqual(egg_line.qty_invoiced, 1.09)
        self.assertEqual(steel_line_2.qty_invoiced, 1.26)
        # 1254 kg are 1.25 tons, rounded down
        other = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000051",
            folio="2",
            concepts=[{"description": "Acero", "quantity": 1254, "price_unit": 20.0}],
        )
        with self._patch_units(other, ["uom.product_uom_kgm"]):
            other.action_purchase_match(
                other._get_purchase_concepts().ids, steel_line_3.ids
            )
            self.assertEqual(other.purchase_match_ids.quantity, 1.25)
            other.action_purchase_create_bill()
        self.assertEqual(other.vendor_bill_id.invoice_line_ids.quantity, 1254.0)
        self.assertBillIsCfdi(other)

    def test_uom_conversion_split(self):
        order = self._create_uom_order()
        egg_lines = order.order_line[:2]
        steel_lines = order.order_line[3:5]
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000052",
            concepts=[
                {"description": "Huevo", "quantity": 13, "price_unit": 10.0},
                {"description": "Acero", "quantity": 1255, "price_unit": 20.0},
            ],
        )
        eggs_concept, steel_concept = document._get_purchase_concepts()
        with self._patch_units(document):
            # A concept split between two lines of the order
            document.action_purchase_match(eggs_concept.ids, egg_lines.ids)
            document.action_purchase_match(steel_concept.ids, steel_lines.ids)
            self.assertEqual(eggs_concept.match_ids.mapped("quantity"), [1.0, 0.08])
            self.assertEqual(steel_concept.match_ids.mapped("quantity"), [1.0, 0.26])
            self.assertEqual(document.purchase_match_state, "ready")
            document.action_purchase_create_bill()
        # The last line of each concept takes the rest of the CFDI quantity
        lines = document.vendor_bill_id.invoice_line_ids
        self.assertEqual(lines.mapped("quantity"), [12.0, 1.0, 1000.0, 255.0])
        self.assertBillIsCfdi(document)

    def _bill_concept(self, uuid, line, quantity, price_unit, unit, discount=0.0):
        """Bill a CFDI of ``quantity`` in ``unit`` matched with ``line``."""
        document = self._create_document(
            uuid,
            folio=uuid[-3:],
            concepts=[
                {
                    "description": "Concept",
                    "quantity": quantity,
                    "price_unit": price_unit,
                    "discount": discount,
                }
            ],
        )
        with self._patch_units(document, [unit]):
            document.action_purchase_match(
                document._get_purchase_concepts().ids, line.ids
            )
            self.assertEqual(document.purchase_match_state, "ready")
            document.action_purchase_create_bill()
        self.assertBillIsCfdi(document)
        return document

    def test_uom_conversion_several_cfdis(self):
        order = self._create_uom_order()
        egg_line, __, __, steel_line, __ = order.order_line[2:]
        egg_line_2 = order.order_line[0].copy({"order_id": order.id, "product_qty": 2})
        unit, kilogram = CFDI_UNITS
        # The last CFDI of the line finds 0.01 less than it needs: purchase
        # rounds up the quantities billed in another unit
        self._bill_concept(
            "AAAAAAAA-0000-0000-0000-000000000060", egg_line, 13, 10, unit
        )
        self.assertEqual(egg_line.qty_invoiced, 1.09)
        self._bill_concept(
            "AAAAAAAA-0000-0000-0000-000000000061", egg_line, 11, 10, unit
        )
        self.assertEqual(egg_line.qty_invoiced, 2.01)
        for uuid in ("62", "63", "64"):
            self._bill_concept(
                f"AAAAAAAA-0000-0000-0000-0000000000{uuid}", egg_line_2, 8, 10, unit
            )
        self.assertEqual(egg_line_2.qty_invoiced, 2.01)
        self._bill_concept(
            "AAAAAAAA-0000-0000-0000-000000000065", steel_line, 1254, 20, kilogram
        )
        self._bill_concept(
            "AAAAAAAA-0000-0000-0000-000000000066", steel_line, 746, 20, kilogram
        )
        self.assertEqual(steel_line.qty_invoiced, 2.01)

    def test_discount_not_exact(self):
        self.order.button_cancel()
        product = self._create_product("Valve")
        order = self._create_order(lines=[(product, 10, 251.0)])
        # 10 of 2,510.00 is not an exact percentage: 0.398406...%
        document = self._bill_concept(
            "AAAAAAAA-0000-0000-0000-000000000070",
            order.order_line,
            10,
            251.0,
            "uom.product_uom_unit",
            discount=10.0,
        )
        self.assertEqual(document.vendor_bill_id.amount_untaxed, 2500.0)
        # The same with a concept in kilograms split between two lines in tons
        order = self._create_uom_order()
        steel_lines = order.order_line[3:5]
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000071",
            folio="71",
            concepts=[
                {
                    "description": "Acero",
                    "quantity": 1255,
                    "price_unit": 20.0,
                    "discount": 7.0,
                }
            ],
        )
        with self._patch_units(document, ["uom.product_uom_kgm"]):
            document.action_purchase_match(
                document._get_purchase_concepts().ids, steel_lines.ids
            )
            document.action_purchase_create_bill()
        self.assertEqual(document.vendor_bill_id.amount_untaxed, 25093.0)
        self.assertBillIsCfdi(document)

    def test_price_more_decimals(self):
        self.order.button_cancel()
        product = self._create_product("Bolt")
        line = self._create_order(lines=[(product, 300, 20.46)]).order_line
        unit = "uom.product_uom_unit"
        # 100 × 20.4567 = 2,045.67: the price of the bill goes up to 20.46 and
        # its discount takes the line back to the amount of the XML
        document = self._bill_concept(
            "AAAAAAAA-0000-0000-0000-0000000000F1", line, 100, 20.4567, unit
        )
        bill_line = document.vendor_bill_id.invoice_line_ids
        self.assertEqual(bill_line.price_unit, 20.46)
        self.assertEqual(bill_line.price_subtotal, 2045.67)
        # Up, never to the nearest: 20.4512 is billed at 20.46 too
        document = self._bill_concept(
            "AAAAAAAA-0000-0000-0000-0000000000F2", line, 100, 20.4512, unit
        )
        bill_line = document.vendor_bill_id.invoice_line_ids
        self.assertEqual(bill_line.price_unit, 20.46)
        self.assertEqual(bill_line.price_subtotal, 2045.12)
        # With the discount of the CFDI
        document = self._bill_concept(
            "AAAAAAAA-0000-0000-0000-0000000000F3",
            line,
            100,
            20.4567,
            unit,
            discount=45.67,
        )
        self.assertEqual(document.vendor_bill_id.amount_untaxed, 2000.0)

    def _bill_amount(self, uuid, quantity, price_unit, amount):
        """Bill a CFDI of ``quantity`` × ``price_unit`` with the Importe
        ``amount``, matched with a line of its own."""
        self.order.button_cancel()
        product = self._create_product("Bolt")
        line = self._create_order(lines=[(product, quantity, price_unit)]).order_line
        concept = {
            "description": "Bolt",
            "quantity": quantity,
            "price_unit": price_unit,
            "amount": amount,
        }
        document = self._create_document(uuid, folio=uuid[-3:], concepts=[concept])
        document.action_purchase_match(document._get_purchase_concepts().ids, line.ids)
        match = document.purchase_match_ids
        self.assertEqual(match.price_subtotal, amount)
        document.action_purchase_create_bill()
        self.assertBillIsCfdi(document)
        bill_line = document.vendor_bill_id.invoice_line_ids
        self.assertEqual(bill_line.price_subtotal, amount)
        self.assertGreaterEqual(bill_line.discount, 0.0)
        return bill_line

    def test_amount_not_rounded(self):
        # 12.5 × 1,748.37 = 21,854.625, with an Importe of 21,854.62
        line = self._bill_amount(
            "AAAAAAAA-0000-0000-0000-0000000000F6", 12.5, 1748.37, 21854.62
        )
        self.assertEqual(line.price_unit, 1748.37)
        # 3 × 2,463.825 = 7,391.475, with an Importe of 7,391.47: the screen
        # shows the Importe too
        line = self._bill_amount(
            "AAAAAAAA-0000-0000-0000-0000000000F7", 3, 2463.825, 7391.47
        )
        self.assertEqual(line.price_unit, 2463.83)

    def test_amount_rounded_up(self):
        # 0.3 × 1.119 = 0.3357, with an Importe of 0.34: 0.3 × 1.12 gives it,
        # the price stays without a discount
        line = self._bill_amount(
            "AAAAAAAA-0000-0000-0000-0000000000F8", 0.3, 1.119, 0.34
        )
        self.assertEqual(line.price_unit, 1.12)
        self.assertEqual(line.discount, 0.0)
        # With an Importe of 0.35 (the SAT accepts up to 0.3 × 1.1195 = 0.40
        # rounded up), 0.3 × 1.12 = 0.34 falls short: the price is the one of
        # the Importe (1.1667 up to 1.17), so the discount is not negative
        line = self._bill_amount(
            "AAAAAAAA-0000-0000-0000-0000000000F9", 0.3, 1.119, 0.35
        )
        self.assertEqual(line.price_unit, 1.17)

    def test_price_without_quantity(self):
        # A concept without quantity keeps its price, rounded up, and has no
        # amount before the discount (the discount is 0)
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-0000000000FA",
            folio="FA",
            concepts=[
                {
                    "description": "Bolt",
                    "quantity": 0,
                    "price_unit": 1.119,
                    "amount": 0.34,
                }
            ],
        )
        concept = document._get_purchase_concepts()
        self.assertEqual(concept._get_invoice_price_unit(), 1.12)
        self.assertEqual(concept._get_invoice_gross(), 0.0)
        # A currency unknown to Odoo rounds as the one of the company
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-0000000000FB", folio="FB", moneda="XXX"
        )
        concept = document._get_purchase_concepts()
        self.assertEqual(concept._get_currency(), document.company_id.currency_id)

    def test_price_more_decimals_uom(self):
        steel_line = self._create_uom_order().order_line[3]
        # 1,000 kg of a line in tons
        document = self._bill_concept(
            "AAAAAAAA-0000-0000-0000-0000000000F4",
            steel_line,
            1000,
            20.4567,
            "uom.product_uom_kgm",
        )
        line = document.vendor_bill_id.invoice_line_ids
        self.assertEqual(
            (line.quantity, line.price_unit, line.price_subtotal),
            (1000.0, 20.46, 20456.7),
        )
        self.assertEqual(line.product_uom_id, self.env.ref("uom.product_uom_kgm"))

    def _match_concept(self, uuid, line, quantity, unit, price_unit=10.0):
        """A CFDI of ``quantity`` in ``unit`` matched with ``line``."""
        document = self._create_document(
            uuid,
            folio=uuid[-3:],
            concepts=[
                {
                    "description": "Concept",
                    "quantity": quantity,
                    "price_unit": price_unit,
                }
            ],
        )
        with self._patch_units(document, [unit]):
            document.action_purchase_match(
                document._get_purchase_concepts().ids, line.ids
            )
        return document

    def test_quantity_three_decimals(self):
        self.order.button_cancel()
        product = self._create_product("Cable")
        order = self._create_order(lines=[(product, 40, 22.15)])
        document = self._bill_concept(
            "AAAAAAAA-0000-0000-0000-000000000080",
            order.order_line,
            35.427,
            22.15,
            "uom.product_uom_unit",
        )
        self.assertEqual(document.purchase_match_ids.price_subtotal, 784.71)
        move = document.vendor_bill_id
        line = move.invoice_line_ids
        self.assertEqual(line.quantity, 35.427)
        self.assertEqual(move.amount_untaxed, 784.71)
        # 35.427 × 22.15 = 784.70805 gives the Importe: price and no discount
        self.assertEqual(line.price_unit, 22.15)
        self.assertEqual(line.discount, 0.0)
        # The quantity stays when the bill is edited and posted
        line.write({"price_unit": 22.16})
        line.write({"price_unit": 22.15})
        move.action_post()
        self.assertEqual(line.quantity, 35.427)
        self.assertBillIsCfdi(document)

    def test_tolerance_without_conversion(self):
        self.order.button_cancel()
        product = self._create_product("Pipe")
        order = self._create_order(lines=[(product, 9.99, 10.0)])
        # Without conversion, the 0.01 left is pending
        document = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000081",
            order.order_line,
            10,
            "uom.product_uom_unit",
        )
        self.assertEqual(document.purchase_match_ids.quantity, 9.99)
        self.assertEqual(document.purchase_match_state, "partial")

    def _bill_document(self, document, unit="uom.product_uom_unit"):
        with self._patch_units(document, [unit]):
            self.assertEqual(document.purchase_match_state, "ready")
            document.action_purchase_create_bill()
        self.assertBillIsCfdi(document)

    def test_tolerance_other_draft(self):
        order = self._create_uom_order()
        line = order.order_line[2]
        line.product_qty = 3
        unit = "uom.product_uom_unit"
        self._bill_concept("AAAAAAAA-0000-0000-0000-000000000082", line, 12, 10, unit)
        self.assertEqual(line.qty_invoiced, 1.0)
        first = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000083", line, 12, unit
        )
        # The line has nothing free: the 0.1 pieces left of the second CFDI
        # are the rounding of the dozens, not the reservation of the first
        second = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000084", line, 12.1, unit
        )
        self.assertEqual(second.purchase_match_ids.quantity, 1.0)
        self._bill_document(second)
        self.assertEqual(line.qty_to_invoice, 0.99)
        self._bill_document(first)
        self.assertEqual(first.purchase_match_ids.quantity, 0.99)
        self.assertEqual(first.vendor_bill_id.invoice_line_ids.quantity, 12.0)

    def test_quantity_more_decimals(self):
        self.order.button_cancel()
        product = self._create_product("Wire")
        order = self._create_order(lines=[(product, 10, 1.0), (product, 10, 1.0)])
        unit = "uom.product_uom_unit"
        # Quantities with more decimals than the line, billed in both orders
        for line, quantities, uuids in (
            (order.order_line[0], (3.334, 6.666), ("90", "91")),
            (order.order_line[1], (6.665, 3.335), ("92", "93")),
        ):
            documents = [
                self._match_concept(
                    f"AAAAAAAA-0000-0000-0000-0000000000{uuid}",
                    line,
                    quantity,
                    unit,
                    # Amounts with 2 decimals: the helper rounds half to even
                    price_unit=2.0,
                )
                for quantity, uuid in zip(quantities, uuids, strict=True)
            ]
            for document in documents:
                self._bill_document(document)

    def test_concept_below_precision(self):
        self.order.button_cancel()
        product = self._create_product("Grain")
        order = self._create_order(lines=[(product, 1, 1000.0)])
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000094",
            concepts=[{"description": "Grain", "quantity": 0.004, "price_unit": 1000}],
        )
        concept = document._get_purchase_concepts()
        # Less than half the precision is not matched without a match
        self.assertEqual(concept.match_state, "unmatched")
        document.action_purchase_match(concept.ids, order.order_line.ids)
        self.assertEqual(concept.match_ids.quantity, 0.01)
        self.assertEqual(concept.match_state, "matched")
        document.action_purchase_create_bill()
        self.assertEqual(document.vendor_bill_id.invoice_line_ids.quantity, 0.004)
        self.assertBillIsCfdi(document)
        # 0.05 pieces of a line in dozens: converted, at the price of a dozen
        order = self._create_uom_order()
        line = order.order_line[2]
        document = self._match_concept(
            "AAAAAAAA-0000-0000-0000-0000000000A1", line, 0.05, "uom.product_uom_unit"
        )
        match = document.purchase_match_ids
        with self._patch_units(document, ["uom.product_uom_unit"]):
            self.assertEqual(match.quantity, 0.01)
            self.assertEqual(match.price_unit, 120.0)
            self.assertFalse(match.price_mismatch)
            self.assertEqual(document.purchase_match_state, "ready")
            document.action_purchase_create_bill()
        self.assertFalse(
            document.vendor_bill_id.message_ids.filtered(
                lambda m: "differs from the purchase order" in (m.body or "")
            )
        )
        self.assertBillIsCfdi(document)

    def test_tolerance_new_line(self):
        order = self._create_uom_order()
        line = order.order_line[0]
        # Nothing billed: 12.1 pieces over a line of a dozen is billing more,
        # not the rounding of purchase
        document = self._match_concept(
            "AAAAAAAA-0000-0000-0000-0000000000A2", line, 12.1, "uom.product_uom_unit"
        )
        self.assertEqual(document.purchase_match_ids.quantity, 1.0)
        with self._patch_units(document, ["uom.product_uom_unit"]):
            self.assertEqual(document.purchase_match_state, "partial")

    def test_fit_nothing_left(self):
        order = self._create_uom_order()
        line = order.order_line[2]
        unit = "uom.product_uom_unit"
        first = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000095", line, 13, unit
        )
        second = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000096", line, 0.1, unit
        )
        third = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000097", line, 11, unit
        )
        self.assertEqual(second.purchase_match_ids.quantity, 0.01)
        self.assertEqual(third.purchase_match_ids.quantity, 0.91)
        self._bill_document(first)
        with self._patch_units(second, [unit]):
            with self.assertRaisesText(UserError, "has nothing left to bill"):
                second.action_purchase_create_bill()

    def test_three_cfdis_one_line(self):
        order = self._create_uom_order()
        line = order.order_line[2]
        unit = "uom.product_uom_unit"
        documents = [
            self._match_concept(
                f"AAAAAAAA-0000-0000-0000-0000000000{uuid}", line, quantity, unit
            )
            for quantity, uuid in ((13, "98"), (6, "99"), (5, "A0"))
        ]
        self.assertEqual(
            [d.purchase_match_ids.quantity for d in documents], [1.08, 0.5, 0.42]
        )
        for document in documents:
            self._bill_document(document)
        self.assertEqual(line.invoice_lines.mapped("quantity"), [13.0, 6.0, 5.0])

    def test_three_drafts_any_order(self):
        order = self._create_uom_order()
        line = order.order_line[2]
        unit = self.env.ref("uom.product_uom_unit")
        documents = self.env["l10n_mx_sat.document"]
        for uuid in ("B1", "B2", "B3"):
            documents |= self._create_document(
                f"AAAAAAAA-0000-0000-0000-0000000000{uuid}",
                folio=uuid,
                concepts=[{"description": "Egg", "quantity": 8, "price_unit": 10.0}],
            )
        Concept = self.registry["l10n_mx_sat.document.concept"]
        # Every concept in pieces
        with patch.object(Concept, "_get_uom_from_unit_code", lambda c: unit):
            for document in documents:
                document.action_purchase_match(
                    document._get_purchase_concepts().ids, line.ids
                )
            self.assertEqual(
                documents.purchase_match_ids.mapped("quantity"), [0.67, 0.67, 0.66]
            )
            # The 0.08 pieces left of the last one are the rounding of the
            # dozens of the other drafts: every CFDI is ready from the start
            self.assertEqual(documents.mapped("purchase_match_state"), ["ready"] * 3)
            # Without the first draft the line has room: the last one is
            # partial, and ready again with it
            documents[0].action_purchase_unmatch()
            self.assertEqual(documents[2].purchase_match_state, "partial")
            documents[0].action_purchase_match(
                documents[0].purchase_concept_ids.ids, line.ids
            )
            self.assertEqual(documents[2].purchase_match_state, "ready")
            for document in documents[2], documents[0], documents[1]:
                document.action_purchase_create_bill()
                self.assertBillIsCfdi(document)
        self.assertEqual(line.invoice_lines.mapped("quantity"), [8.0] * 3)

    def test_state_after_other_bill(self):
        self.order.button_cancel()
        product = self._create_product("Rope")
        order = self._create_order(lines=[(product, 10, 1.0)])
        first = self._match_concept(
            "AAAAAAAA-0000-0000-0000-0000000000B4",
            order.order_line,
            5,
            "uom.product_uom_unit",
            1.0,
        )
        second = self._match_concept(
            "AAAAAAAA-0000-0000-0000-0000000000B5",
            order.order_line,
            5.006,
            "uom.product_uom_unit",
            1.0,
        )
        # Nothing billed and the other CFDI is exact: 0.006 is pending
        self.assertEqual(second.purchase_match_ids.quantity, 5.0)
        self.assertEqual(second.purchase_match_state, "partial")
        first.action_purchase_create_bill()
        # Billed in the same transaction: the state follows without
        # invalidating the cache by hand
        self.assertEqual(second.purchase_match_state, "ready")

    def test_tolerance_over_match(self):
        order = self._create_uom_order()
        line = order.order_line[2]
        unit = "uom.product_uom_unit"
        self._bill_concept("AAAAAAAA-0000-0000-0000-000000000085", line, 10.9, 10, unit)
        self.assertEqual(line.qty_to_invoice, 1.09)
        document = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000086", line, 13, unit
        )
        match = document.purchase_match_ids
        self.assertEqual(match.quantity, 1.08)
        # 1.09 dozens are 13.08 pieces: more than the CFDI
        with self._patch_units(document, [unit]):
            with self.assertRaisesText(ValidationError, "exceeds its quantity in"):
                match.quantity = 1.09

    def test_bill_after_other_cfdi(self):
        order = self._create_uom_order()
        line = order.order_line[2]
        unit = "uom.product_uom_unit"
        first = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000087", line, 11, unit
        )
        second = self._match_concept(
            "AAAAAAAA-0000-0000-0000-000000000088", line, 13, unit
        )
        self.assertEqual(first.purchase_match_ids.quantity, 0.92)
        self.assertEqual(second.purchase_match_ids.quantity, 1.08)
        with self._patch_units(second, [unit]):
            second.action_purchase_create_bill()
        self.assertEqual(line.qty_to_invoice, 0.91)
        # The match of the first one takes the 0.01 off and bills the CFDI
        with self._patch_units(first, [unit]):
            self.assertEqual(first.purchase_match_state, "ready")
            first.action_purchase_create_bill()
        self.assertEqual(first.purchase_match_ids.quantity, 0.91)
        self.assertEqual(first.vendor_bill_id.invoice_line_ids.quantity, 11.0)
        self.assertBillIsCfdi(first)
        self.assertEqual(line.qty_invoiced, 2.01)

    def test_purchase_documents_queries(self):
        self.order.button_cancel()
        product = self._create_product("Washer")
        order = self._create_order(lines=[(product, 100, 1.0)])
        Document = self.env["l10n_mx_sat.document"]
        # More CFDIs than both pages
        for number in range(40):
            Document |= self._match_concept(
                f"AAAAAAAA-0000-0000-0000-0000000001{number:02}",
                order.order_line,
                1 + number % 2,
                "uom.product_uom_unit",
                price_unit=1.0,
            )
        matches = Document.purchase_match_ids
        # Matched, half partial and all partial CFDIs
        for partial in (matches[:0], matches[::2], matches):
            partial.quantity = 0.5
            counts = []
            for limit in (10, 30):
                self.env.invalidate_all()
                count = self.env.cr.sql_log_count
                result = Document.get_purchase_documents(self.vendor.id, limit=limit)
                counts.append(self.env.cr.sql_log_count - count)
            self.assertEqual(counts[0], counts[1])
        self.assertEqual(
            {record["purchase_match_state"] for record in result["records"]},
            {"partial"},
        )

    def test_purchase_documents_queries_full(self):
        # Whole CFDIs, each with its order: whether they are ready depends on
        # their orders, computed at once
        self.order.button_cancel()
        Document = self.env["l10n_mx_sat.document"]
        counts = []
        for numbers in (range(1), range(1, 12)):
            for number in numbers:
                product = self._create_product(f"Part {number}")
                order = self._create_order(lines=[(product, 1, 1.0), (product, 2, 1.0)])
                document = self._create_document(
                    f"AAAAAAAA-0000-0000-0000-0000000003{number:02}",
                    folio=str(300 + number),
                    concepts=[
                        {
                            "description": "Part",
                            "quantity": 1,
                            "price_unit": 3.0 + number % 2,
                        }
                    ],
                )
                document.action_purchase_set_orders(order.ids)
                Document |= document
            self.env.flush_all()
            self.env.invalidate_all()
            Document.get_purchase_documents(self.vendor.id)
            self.env.invalidate_all()
            count = self.env.cr.sql_log_count
            result = Document.get_purchase_documents(self.vendor.id)
            counts.append(self.env.cr.sql_log_count - count)
        self.assertEqual(result["length"], len(Document | self.document))
        self.assertEqual(counts[0], counts[1])
        # Within the tolerance or not
        self.assertEqual(
            {
                record["purchase_match_state"]
                for record in result["records"]
                if record["id"] in Document.ids
            },
            {"ready", "partial"},
        )

    # ------------------------------------------------------------------
    # Taxes of the CFDI
    # ------------------------------------------------------------------

    def _create_purchase_tax(self, name, amount, tax_type, **vals):
        return self.env["account.tax"].create(
            dict(
                {
                    "name": name,
                    "amount": amount,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "company_id": self.company.id,
                    "l10n_mx_tax_type": tax_type,
                    "l10n_mx_factor_type": "Tasa",
                },
                **vals,
            )
        )

    def _bill_taxes(self, uuid, concepts):
        """Bill a CFDI of ``concepts``, each matched with a line of its own."""
        self.order.button_cancel()
        product = self._create_product("Goods")
        order = self._create_order(
            lines=[(product, c["quantity"], c["price_unit"]) for c in concepts]
        )
        document = self._create_document(uuid, folio=uuid[-3:], concepts=concepts)
        for concept, line in zip(
            document._get_purchase_concepts(), order.order_line, strict=True
        ):
            document.action_purchase_match(concept.ids, line.ids)
        document.action_purchase_create_bill()
        return document, document.vendor_bill_id.invoice_line_ids

    def test_tax_fuel(self):
        # The IVA of the diesel does not take the IEPS within its price
        document, lines = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000C1",
            [
                {
                    "description": "Diesel",
                    "quantity": 14,
                    "price_unit": 22.83,
                    "tax": [("Traslado", "002", "Tasa", "0.160000", 312.90, 50.06)],
                },
                {"description": "Oil", "quantity": 2, "price_unit": 100.0},
            ],
        )
        diesel, oil, apart = lines
        self.assertEqual(diesel.price_subtotal, 312.90)
        self.assertEqual(diesel.tax_ids, self.tax)
        self.assertEqual(diesel.quantity, 14)
        # A normal concept does not change
        self.assertEqual((oil.price_subtotal, oil.discount), (200.0, 0.0))
        self.assertEqual(oil.tax_ids, self.tax)
        self.assertEqual(apart.name, "Not taxed – Diesel")
        self.assertEqual(apart.price_subtotal, 6.72)
        self.assertFalse(apart.tax_ids)
        self.assertFalse(apart.purchase_line_id)
        self.assertEqual(apart.account_id, diesel.account_id)
        self.assertEqual(diesel.purchase_line_id.qty_invoiced, 14)
        self.assertBillIsCfdi(document)

    def test_tax_fuel_price_more_decimals(self):
        # 14 × 22.8345 = 319.68, of which the IVA takes 312.90
        document, lines = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000F5",
            [
                {
                    "description": "Diesel",
                    "quantity": 14,
                    "price_unit": 22.8345,
                    "tax": [("Traslado", "002", "Tasa", "0.160000", 312.90, 50.06)],
                },
            ],
        )
        diesel, apart = lines
        self.assertEqual((diesel.price_unit, diesel.price_subtotal), (22.84, 312.90))
        self.assertEqual(apart.price_subtotal, 6.78)
        self.assertBillIsCfdi(document)

    def _ieps_concept(self):
        return {
            "description": "Soda",
            "quantity": 10,
            "price_unit": 100.0,
            "tax": [
                ("Traslado", "003", "Tasa", "0.080000", 1000.0, 80.0),
                ("Traslado", "002", "Tasa", "0.160000", 1080.0, 172.80),
            ],
        }

    def test_tax_ieps_rate(self):
        ieps = self._create_purchase_tax(
            "IEPS 8% (test)", 8, "ieps", include_base_amount=True, sequence=0
        )
        document, line = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000C2", [self._ieps_concept()]
        )
        self.assertEqual(line.tax_ids, ieps | self.tax)
        self.assertBillIsCfdi(document)

    def test_tax_ieps_archived(self):
        ieps = self._create_purchase_tax(
            "IEPS 8% (test)", 8, "ieps", include_base_amount=True, sequence=0
        )
        ieps.active = False
        document, lines = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000C3", [self._ieps_concept()]
        )
        line, apart = lines
        self.assertEqual(line.tax_ids, self.tax)
        # The IEPS goes apart, with the IVA it pays in the CFDI
        self.assertEqual(apart.name, "IEPS – Soda")
        self.assertEqual((apart.price_subtotal, apart.tax_ids), (80.0, self.tax))
        self.assertBillIsCfdi(document, taxes_apart=80.0)
        # Noted in the chatter of the bill
        self.assertChatterWarns(
            document.vendor_bill_id,
            "Taxes of the CFDI without an equivalent purchase tax, billed in "
            "lines apart: Soda: IEPS 8%.",
        )

    def _bill_ieps(self, uuid, ieps_base, ieps, iva_base, iva, **tax_vals):
        """Bill a concept of 100 with an IEPS of 8% configured (``tax_vals``)
        and the IEPS and IVA of the XML."""
        self._create_purchase_tax("IEPS 8% (test)", 8, "ieps", sequence=0, **tax_vals)
        return self._bill_taxes(
            uuid,
            [
                {
                    "description": "Juice",
                    "quantity": 1,
                    "price_unit": 100.0,
                    "tax": [
                        ("Traslado", "003", "Tasa", "0.080000", ieps_base, ieps),
                        ("Traslado", "002", "Tasa", "0.160000", iva_base, iva),
                    ],
                }
            ],
        )

    def test_tax_ieps_not_in_iva_base(self):
        # The IVA of the XML takes the IEPS, the IEPS of Odoo does not
        document, lines = self._bill_ieps(
            "AAAAAAAA-0000-0000-0000-0000000000C6", 100.0, 8.0, 108.0, 17.28
        )
        line, apart = lines
        self.assertEqual(line.tax_ids, self.tax)
        self.assertEqual((apart.price_subtotal, apart.tax_ids), (8.0, self.tax))
        self.assertBillIsCfdi(document, taxes_apart=8.0)

    def test_tax_ieps_in_iva_base(self):
        # The IEPS of Odoo goes in the base of the IVA, the IVA of the XML not
        document, lines = self._bill_ieps(
            "AAAAAAAA-0000-0000-0000-0000000000C7",
            100.0,
            8.0,
            100.0,
            16.0,
            include_base_amount=True,
        )
        line, apart = lines
        self.assertEqual(line.tax_ids, self.tax)
        self.assertEqual((apart.price_subtotal, apart.tax_ids.ids), (8.0, []))
        self.assertBillIsCfdi(document, taxes_apart=8.0)

    def test_tax_ieps_other_base(self):
        # The base of the IEPS of the XML is not the amount of the concept
        document, lines = self._bill_ieps(
            "AAAAAAAA-0000-0000-0000-0000000000C8", 90.0, 7.20, 100.0, 16.0
        )
        line, apart = lines
        self.assertEqual(line.tax_ids, self.tax)
        self.assertEqual((apart.price_subtotal, apart.tax_ids.ids), (7.20, []))
        self.assertBillIsCfdi(document, taxes_apart=7.20)

    def test_tax_ieps_quota(self):
        document, lines = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000C4",
            [
                {
                    "description": "Cigarettes",
                    "quantity": 10,
                    "price_unit": 50.0,
                    "tax": [
                        ("Traslado", "003", "Cuota", "1.500000", 10.0, 15.0),
                        ("Traslado", "002", "Tasa", "0.160000", 515.0, 82.40),
                    ],
                }
            ],
        )
        line, apart = lines
        self.assertEqual(line.tax_ids, self.tax)
        self.assertEqual((apart.price_subtotal, apart.tax_ids), (15.0, self.tax))
        self.assertBillIsCfdi(document, taxes_apart=15.0)

    def test_tax_withholding(self):
        isr = self._create_purchase_tax("ISR -10% (test)", -10, "isr")
        document, lines = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000C5",
            [
                {
                    "description": "Fees",
                    "quantity": 1,
                    "price_unit": 1000.0,
                    "tax": [
                        ("Traslado", "002", "Tasa", "0.160000", 1000.0, 160.0),
                        ("Retencion", "001", "Tasa", "0.100000", 1000.0, 100.0),
                        ("Retencion", "002", "Tasa", "0.106667", 1000.0, 106.67),
                    ],
                }
            ],
        )
        line, apart = lines
        self.assertEqual(line.tax_ids, self.tax | isr)
        # No purchase tax withholds 10.6667% of IVA
        self.assertEqual(apart.name, "IVA – Fees")
        self.assertEqual((apart.price_subtotal, apart.tax_ids.ids), (-106.67, []))
        self.assertBillIsCfdi(document, taxes_apart=-106.67)

    # ------------------------------------------------------------------
    # Cancelled bills
    # ------------------------------------------------------------------

    def _patch_sat(self, estado=None):
        """Answer of the SAT to the status check: ``estado``, or no answer."""
        if estado is None:
            return patch(SAT_CLIENT, side_effect=UserError("No FIEL"))
        client = MagicMock()
        client.validate_cfdi.return_value = {"estado": estado}
        return patch(SAT_CLIENT, return_value=client)

    def _assertRebillable(self, document):
        self.assertFalse(document.vendor_bill_id)
        self.assertFalse(document.purchase_match_ids.invoice_line_id)
        self.assertEqual(document.purchase_match_ids.mapped("state"), ["draft"])
        self.assertEqual(document.purchase_match_state, "ready")
        document.action_purchase_create_bill()
        self.assertBillIsCfdi(document)

    def test_cancel_bill_valid_cfdi(self):
        self._match_all(self.document)
        self.document.action_purchase_create_bill()
        move = self.document.vendor_bill_id
        with self._patch_sat("Vigente"):
            action = move.button_cancel()
        self.assertEqual(move.state, "draft")
        wizard = self.env[action["res_model"]].browse(action["res_id"])
        self.assertIn("is still valid in the SAT", wizard.message)
        self.assertEqual(self.document.sat_status, "valid")
        wizard.action_confirm()
        self.assertEqual(move.state, "cancel")
        self._assertRebillable(self.document)

    def test_cancel_bill_cancelled_cfdi(self):
        self._match_all(self.document)
        self.document.action_purchase_create_bill()
        move = self.document.vendor_bill_id
        with self._patch_sat("Cancelado"):
            self.assertFalse(isinstance(move.button_cancel(), dict))
        self.assertEqual(move.state, "cancel")
        self.assertEqual(self.document.sat_status, "cancelled")
        # Unlinked and its matches in draft, but a cancelled CFDI is not billed
        self.assertFalse(self.document.vendor_bill_id)
        self.assertEqual(self.document.purchase_match_ids.mapped("state"), ["draft"])
        with self.assertRaisesText(UserError, "cannot be billed: it was cancelled"):
            self.document.action_purchase_create_bill()

    @mute_logger("odoo.addons.l10n_mx_sat_purchase.models.l10n_mx_sat_document")
    def test_cancel_bill_unchecked(self):
        self._match_all(self.document)
        self.document.action_purchase_create_bill()
        move = self.document.vendor_bill_id
        with self._patch_sat():
            action = move.button_cancel()
        wizard = self.env[action["res_model"]].browse(action["res_id"])
        self.assertIn("could not be checked in the SAT", wizard.message)
        # Nothing noted before the bill is cancelled
        self.assertFalse(
            move.message_ids.filtered(
                lambda m: "could not be checked" in (m.body or "")
            )
        )
        self.assertIn("Valid", wizard.message)
        wizard.action_confirm()
        self.assertEqual(move.state, "cancel")
        self._assertRebillable(self.document)
        # Cancelled the last time it was checked: cancelled, and said
        move = self.document.vendor_bill_id
        self.document._sat_write({"sat_status": "cancelled"})
        with self._patch_sat():
            move.button_cancel()
        self.assertEqual(move.state, "cancel")
        self.assertTrue(
            move.message_ids.filtered(
                lambda m: "could not be checked" in (m.body or "")
            )
        )
        self.assertFalse(self.document.vendor_bill_id)

    @mute_logger("odoo.addons.l10n_mx_sat_purchase.models.l10n_mx_sat_document")
    def test_cancel_bills_unchecked(self):
        concepts = [{"description": "Goods", "quantity": 1, "price_unit": 100.0}]
        valid, __ = self._bill_taxes("AAAAAAAA-0000-0000-0000-0000000000D1", concepts)
        cancelled, __ = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000D2", concepts
        )
        cancelled._sat_write({"sat_status": "cancelled"})
        valid_move, cancelled_move = valid.vendor_bill_id, cancelled.vendor_bill_id
        with self._patch_sat():
            action = (valid_move | cancelled_move).button_cancel()
        self.env[action["res_model"]].browse(action["res_id"]).action_confirm()
        self.assertEqual((valid_move | cancelled_move).mapped("state"), ["cancel"] * 2)
        # Only the CFDI cancelled the last time it was checked is noted
        for move, noted in ((valid_move, False), (cancelled_move, True)):
            self.assertEqual(
                bool(
                    move.message_ids.filtered(
                        lambda m: "could not be checked" in (m.body or "")
                    )
                ),
                noted,
            )

    @mute_logger("odoo.addons.l10n_mx_sat_purchase.models.l10n_mx_sat_document")
    def test_cancel_bill_status_not_found(self):
        self._match_all(self.document)
        self.document.action_purchase_create_bill()
        move = self.document.vendor_bill_id
        # Not a status: not checked, and the last known one is kept
        for estado in ("No Encontrado", ""):
            with self._patch_sat(estado):
                action = move.button_cancel()
            wizard = self.env[action["res_model"]].browse(action["res_id"])
            self.assertIn("could not be checked in the SAT", wizard.message)
            self.assertEqual(self.document.sat_status, "valid")
            self.assertEqual(move.state, "draft")

    def test_billed_match_release_only(self):
        self._match_all(self.document)
        self.document.action_purchase_create_bill()
        user = self._create_user(
            "purchase.group_purchase_user",
            "l10n_mx_sat_purchase.group_sat_purchase_reconcile",
        )
        match = self.document.purchase_match_ids.with_user(user).with_context(
            l10n_mx_sat_purchase_release=True
        )
        for vals in ({"quantity": 2}, {"invoice_line_id": False}):
            with self.assertRaisesText(UserError, "already billed"):
                match.write(vals)

    def _assertNoted(self, move, noted):
        self.assertEqual(
            bool(
                move.message_ids.filtered(
                    lambda m: "could not be checked" in (m.body or "")
                )
            ),
            noted,
        )

    @mute_logger("odoo.addons.l10n_mx_sat_purchase.models.l10n_mx_sat_document")
    def test_cancel_bill_invoicing_user(self):
        # Without access to the SAT CFDIs nor to the purchases
        user = self._create_user("account.group_account_invoice")
        concepts = [{"description": "Goods", "quantity": 1, "price_unit": 100.0}]
        for suffix, estado, last_status, wizard, noted in (
            ("E1", "Vigente", "valid", True, False),
            ("E2", None, "valid", True, False),
            ("E3", None, "cancelled", False, True),
            ("E4", "Cancelado", "valid", False, False),
        ):
            document, __ = self._bill_taxes(
                f"AAAAAAAA-0000-0000-0000-0000000000{suffix}", concepts
            )
            document._sat_write({"sat_status": last_status})
            move = document.vendor_bill_id.with_user(user)
            with self._patch_sat(estado):
                action = move.button_cancel()
            if wizard:
                cancel = self.env[action["res_model"]].with_user(user)
                cancel = cancel.browse(action["res_id"])
                self.assertIn(document.uuid, cancel.message)
                cancel.action_confirm()
            self.assertEqual(move.state, "cancel")
            self._assertNoted(move, noted)
            self.assertFalse(document.vendor_bill_id)
            self.assertEqual(document.purchase_match_ids.mapped("state"), ["draft"])
        # Removing the draft bill releases its CFDI too
        document, __ = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000E5", concepts
        )
        document.vendor_bill_id.with_user(user).unlink()
        self.assertFalse(document.vendor_bill_id)
        self.assertEqual(document.purchase_match_ids.mapped("state"), ["draft"])

    def test_cancel_bill_without_access(self):
        document, __ = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000E8",
            [{"description": "Goods", "quantity": 1, "price_unit": 100.0}],
        )
        move = document.vendor_bill_id
        other = self.env["res.company"].create({"name": "Other Company"})
        # Not a buyer: Purchase User may write bills, so it passes the check
        users = {
            "employee": self._create_user("base.group_user"),
            "other company": self.env["res.users"].create(
                {
                    "name": "Other Billing",
                    "login": "l10n_mx_sat_other_company_billing",
                    "company_id": other.id,
                    "company_ids": [Command.set(other.ids)],
                    "group_ids": [
                        Command.set([self.env.ref("account.group_account_invoice").id])
                    ],
                }
            ),
        }
        for name, user in users.items():
            with self.subTest(user=name), self._patch_sat("Vigente") as get_client:
                with self.assertRaises(AccessError):
                    move.with_user(user).button_cancel()
                get_client.assert_not_called()
        self.assertEqual(move.state, "draft")
        self.assertEqual(document.vendor_bill_id, move)

    def test_cancel_bill_other_unchecked(self):
        concepts = [{"description": "Goods", "quantity": 1, "price_unit": 100.0}]
        document, __ = self._bill_taxes(
            "AAAAAAAA-0000-0000-0000-0000000000E6", concepts
        )
        other, __ = self._bill_taxes("AAAAAAAA-0000-0000-0000-0000000000E7", concepts)
        other._sat_write({"sat_status": "cancelled"})
        # The CFDI of another bill in the context: not noted
        document.vendor_bill_id.with_context(
            l10n_mx_sat_cancel_confirmed=True, l10n_mx_sat_unchecked_ids=other.ids
        ).button_cancel()
        self.assertFalse(document.vendor_bill_id)
        self.assertEqual(other.vendor_bill_id.state, "draft")
        self._assertNoted(other.vendor_bill_id, False)

    def test_delete_bill(self):
        self._match_all(self.document)
        self.document.action_purchase_create_bill()
        self.document.vendor_bill_id.unlink()
        self._assertRebillable(self.document)

    def test_removed_bill_line(self):
        bolt = self._create_product("Bolt", default_code="BLT-01")
        nut = self._create_product("Nut", default_code="NUT-01")
        order = self._create_order(lines=[(bolt, 10, 3.0), (nut, 10, 1.0)])
        bolt_line, nut_line = order.order_line
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000049",
            concepts=[
                {"description": "Bolt", "quantity": 5, "price_unit": 3.0},
                {"description": "Nut", "quantity": 4, "price_unit": 1.0},
            ],
        )
        self._suggest(order, document)
        document.action_purchase_create_bill()
        move = document.vendor_bill_id
        nut_match = document.purchase_match_ids.filtered(
            lambda m: m.purchase_line_id == nut_line
        )
        # The user removes the nut from the draft bill
        move.invoice_line_ids = [Command.unlink(nut_match.invoice_line_id.id)]
        self.assertFalse(nut_match.invoice_line_id)
        self.assertEqual(nut_match.state, "billed")
        self.assertEqual(nut_line.qty_to_invoice, 10.0)
        # The match left in the billed CFDI reserves nothing for other CFDIs
        other = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000050",
            folio="2",
            concepts=[{"description": "Nut", "quantity": 10, "price_unit": 1.0}],
        )
        values = self._get_lines(other)
        self.assertEqual(values[nut_line.id]["qty_pending"], 10.0)
        self.assertEqual(values[bolt_line.id]["qty_pending"], 5.0)
        other.action_purchase_match(other._get_purchase_concepts().ids, nut_line.ids)
        self.assertEqual(other.purchase_match_ids.quantity, 10.0)
        with self.assertRaisesText(UserError, "already billed"):
            nut_match.unlink()

    def test_create_bill_with_pending_concepts(self):
        self.assertEqual(self.document.purchase_match_state, "unmatched")
        with self.assertRaisesText(UserError, "Match every concept"):
            self.document.action_purchase_create_bill()
        self.assertFalse(self.order.invoice_ids)

    def test_create_bill_partial_two_orders(self):
        bolt = self._create_product("Bolt", default_code="BLT-01")
        nut = self._create_product("Nut", default_code="NUT-01")
        first = self._create_order(lines=[(bolt, 10, 3.0), (nut, 10, 1.0)])
        second = self._create_order(lines=[(bolt, 20, 3.0)])
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000020",
            concepts=[
                {
                    "description": "Bolt",
                    "quantity": 10,
                    "price_unit": 3.0,
                    "code": "BLT-01",
                },
                {
                    "description": "Bolt",
                    "quantity": 5,
                    "price_unit": 3.0,
                    "code": "BLT-01",
                },
                {
                    "description": "Nut",
                    "quantity": 4,
                    "price_unit": 1.0,
                    "code": "NUT-01",
                    "discount": 1.0,
                },
            ],
        )
        concepts = self._suggest(first | second, document)
        self.assertEqual(concepts[0].match_ids.purchase_line_id, first.order_line[0])
        self.assertEqual(concepts[1].match_ids.purchase_line_id, second.order_line)
        self.assertEqual(concepts[2].match_ids.purchase_line_id, first.order_line[1])
        self.assertEqual(
            sum(document.purchase_match_ids.mapped("price_subtotal")), 48.0
        )
        document.action_purchase_create_bill()
        move = first.invoice_ids
        self.assertEqual(move, second.invoice_ids)
        self.assertEqual(move.invoice_origin, f"{first.name}, {second.name}")
        self.assertEqual(move.invoice_line_ids.mapped("quantity"), [10.0, 5.0, 4.0])
        # The decoders of the localization (l10n_mx_edi) keep the lines as they
        # are: one per match, none added
        self.assertEqual(
            move.invoice_line_ids, document.purchase_match_ids.invoice_line_id
        )
        self.assertCfdiReceived(move)
        self.assertEqual(move.invoice_line_ids[2].discount, 25.0)
        self.assertEqual(move.amount_untaxed, 48.0)
        self.assertEqual(move.amount_total, 55.68)
        self.assertEqual(first.order_line.mapped("qty_to_invoice"), [0.0, 6.0])
        self.assertEqual(second.order_line.qty_to_invoice, 15.0)
        self.assertEqual(document.vendor_bill_id, move)

    def test_contacts_of_the_same_vendor(self):
        contact = self.env["res.partner"].create(
            {"name": "Branch", "parent_id": self.vendor.id}
        )
        orders = self.order | self._create_order(contact)
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000024",
            concepts=[{"description": "Service", "quantity": 2, "price_unit": 1422.41}],
        )
        self._match_all(document, orders)
        document.action_purchase_create_bill()
        self.assertEqual(document.vendor_bill_id, orders.invoice_ids)
        self.assertEqual(orders.order_line.mapped("qty_invoiced"), [1.0, 1.0])

    def test_price_mismatch(self):
        self.order.order_line.price_unit = 1400.0
        self._match_all(self.document)
        match = self.document.purchase_match_ids
        self.assertTrue(match.price_mismatch)
        self.company.l10n_mx_sat_purchase_price_tolerance = 5
        match.invalidate_recordset(["price_mismatch"])
        self.assertFalse(match.price_mismatch)
        self.company.l10n_mx_sat_purchase_price_tolerance = 1
        match.invalidate_recordset(["price_mismatch"])
        self.document.action_purchase_create_bill()
        move = self.order.invoice_ids
        # The CFDI price prevails over the order price; the chatter tells it
        self.assertEqual(move.invoice_line_ids.price_unit, 1422.41)
        self.assertEqual(move.amount_total, 1650.0)
        self.assertChatterWarns(move, "differs from the purchase order")
        self.assertFalse(
            move.message_ids.filtered(
                lambda m: "differs from the total" in (m.body or "")
            )
        )

    def test_bill_total_differs(self):
        # The XML total does not add up its concepts
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000039", total="1700.00"
        )
        self._match_all(document)
        document.action_purchase_create_bill()
        self.assertChatterWarns(document.vendor_bill_id, "differs from the total")

    def test_quantity_billed_since_matched(self):
        self._match_all(self.document)
        # Meanwhile the order is billed with the standard flow
        self.order.action_create_invoice()
        with self.assertRaisesText(
            ValidationError, "exceeds its quantity pending to bill"
        ):
            self.document.action_purchase_create_bill()
        self.assertFalse(self.document.vendor_bill_id)

    def test_learn_vendor_code(self):
        bolt = self._create_product("Bolt", default_code="BLT-01")
        order = self._create_order(lines=[(bolt, 10, 3.0)])
        concepts = [
            {"description": "Tornillo", "quantity": 2, "price_unit": 5.0, "code": "T-9"}
        ]
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000027", concepts=concepts
        )
        self.assertFalse(self._suggest(order, document).match_ids)
        self._match_all(document, order)
        self.company.l10n_mx_sat_purchase_learn_vendor_code = False
        document.action_purchase_create_bill()
        # Confirming the order added the vendor pricelist of the product
        seller = bolt.seller_ids
        self.assertFalse(seller.product_code)
        self.company.l10n_mx_sat_purchase_learn_vendor_code = True
        second = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000028", concepts=concepts
        )
        self._match_all(second, order)
        second.action_purchase_create_bill()
        self.assertEqual(seller.product_code, "T-9")
        # The next CFDI with that code is suggested alone
        third = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000029", concepts=concepts
        )
        self.assertEqual(
            self._suggest(order, third).match_ids.purchase_line_id, order.order_line
        )
        # Without vendor pricelist, one is added for the code
        seller.unlink()
        third.action_purchase_create_bill()
        self.assertEqual(
            bolt.seller_ids.mapped(lambda s: (s.partner_id, s.product_code, s.price)),
            [(self.vendor, "T-9", 3.0)],
        )

    # ------------------------------------------------------------------
    # Credit notes (CFDI of type E)
    # ------------------------------------------------------------------

    def test_credit_note(self):
        self.order.order_line.product_qty = 5
        self._create_bill(self.order)
        document = self._create_credit_note_document(
            "AAAAAAAA-0000-0000-0000-000000000042", quantity=2
        )
        concept = self._suggest(self.order, document)
        self.assertEqual(concept.match_ids.purchase_line_id, self.order.order_line)
        document.action_purchase_create_bill()
        refund = document.vendor_bill_id
        self.assertEqual(refund.move_type, "in_refund")
        self.assertEqual(refund.ref, "NC-1")
        self.assertEqual(
            refund.invoice_line_ids.purchase_line_id, self.order.order_line
        )
        self.assertEqual(refund.amount_total, document.total)
        self.assertEqual(self.order.order_line.qty_invoiced, 3.0)
        self.assertEqual(self.order.order_line.qty_to_invoice, 2.0)

    def test_credit_note_beyond_billed(self):
        document = self._create_credit_note_document(
            "AAAAAAAA-0000-0000-0000-000000000043", quantity=2
        )
        # Nothing billed yet: nothing to credit
        self.assertFalse(document.get_purchase_lines())
        concept = document._get_purchase_concepts()
        line = self.order.order_line
        with self.assertRaisesText(ValidationError, "exceeds its billed quantity"):
            self.Match.create(
                {"concept_id": concept.id, "purchase_line_id": line.id, "quantity": 1}
            )
        # One unit billed: only one can be credited
        self.order.order_line.product_qty = 2
        self._create_bill(self.order, quantity=1)
        self._match_all(document)
        self.assertEqual(concept.match_ids.quantity, 1.0)
        with self.assertRaisesText(UserError, "Match every concept"):
            document.action_purchase_create_bill()
        self.assertFalse(document.vendor_bill_id)
        # A draft invoice match of the same line does not limit the credit note
        self.assertEqual(self._get_lines(self.document)[line.id]["qty_pending"], 1.0)

    # ------------------------------------------------------------------
    # Existing bills
    # ------------------------------------------------------------------

    def test_bill_match(self):
        self.order.order_line.product_qty = 3
        by_total = self._create_bill(self.order, quantity=1)
        by_ref = self._create_bill(self.order, quantity=1, price_unit=1000, ref="a1")
        other = self._create_bill(self.order, quantity=1, price_unit=500, ref="X")
        moves = (by_total, by_ref, other)
        self.assertEqual(
            [self.document._is_bill_ref(move) for move in moves], [False, True, False]
        )
        self.assertEqual(
            [self.document._is_within_total_tolerance(m.amount_total) for m in moves],
            [True, False, False],
        )
        bills = self.document._find_bills_to_link(
            [("id", "in", self.order.invoice_ids.ids)]
        )
        self.assertEqual(bills, by_total | by_ref | other)
        self.document._link_vendor_bill(by_ref)
        self.assertEqual(by_ref.l10n_mx_sat_document_ids, self.document)
        # A bill with a CFDI cannot take another one
        second = self._create_document("AAAAAAAA-0000-0000-0000-000000000041")
        self.assertEqual(
            second._find_bills_to_link([("id", "in", self.order.invoice_ids.ids)]),
            by_total | other,
        )
        # A CFDI of type E links credit notes only
        credit_note = self._create_credit_note_document(
            "AAAAAAAA-0000-0000-0000-000000000044"
        )
        self.assertFalse(
            credit_note._find_bills_to_link([("id", "in", self.order.invoice_ids.ids)])
        )

    # ------------------------------------------------------------------
    # Access rights
    # ------------------------------------------------------------------

    def test_access_without_group(self):
        self._match_all(self.document)
        for group in ("purchase.group_purchase_user", "l10n_mx_sat.group_sat_user"):
            user = self._create_user(group)
            document = self.document.with_user(user)
            with self.assertRaises(AccessError):
                document.get_purchase_documents(self.vendor.id)
            for method in (
                "get_purchase_concepts",
                "get_purchase_lines",
                "action_purchase_suggest",
                "action_purchase_unmatch",
                "action_purchase_create_bill",
                "get_purchase_full_amounts",
                "get_purchase_bills",
            ):
                with self.assertRaises(AccessError):
                    getattr(document, method)()
            for method, args in (
                ("action_purchase_set_orders", [self.order.ids]),
                ("action_purchase_set_no_purchase", [[]]),
                ("action_purchase_link_bill", [0]),
            ):
                with self.assertRaises(AccessError):
                    getattr(document, method)(*args)
            for model in ("l10n_mx_sat.purchase.match", "l10n_mx_sat.document.concept"):
                with self.assertRaises(AccessError):
                    self.env[model].with_user(user).search([])

    def test_access_with_group(self):
        issued = self.env["l10n_mx_sat.document"]._sat_create(
            [
                {
                    "company_id": self.company.id,
                    "uuid": "AAAAAAAA-0000-0000-0000-000000000008",
                    "document_kind": "cfdi",
                    "direction": "issued",
                    "voucher_type": "I",
                }
            ]
        )
        credit_note = self._create_credit_note_document(
            "AAAAAAAA-0000-0000-0000-000000000009"
        )
        second = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000019", folio="2"
        )
        self.order.order_line.product_qty = 2
        documents = self.document | issued | credit_note
        for document, group in (
            (self.document, "purchase.group_purchase_user"),
            (second, "account.group_account_invoice"),
        ):
            user = self._create_user(
                "l10n_mx_sat_purchase.group_sat_purchase_reconcile", group
            )
            Document = self.env["l10n_mx_sat.document"].with_user(user)
            # An issued CFDI (e.g. a customer invoice) is none of their business
            self.assertEqual(
                Document.search([("id", "in", documents.ids)]),
                self.document | credit_note,
            )
            self.assertEqual(
                Document.get_purchase_documents(self.vendor.id)["length"], 3
            )
            document = document.with_user(user)
            concepts = document.get_purchase_concepts()
            self.assertEqual(concepts[0]["description"], "Service")
            # The concepts are the ones of the XML: created and removed by the
            # server only
            Concept = self.env["l10n_mx_sat.document.concept"].with_user(user)
            with self.assertRaises(AccessError):
                Concept.create({"document_id": document.id, "description": "X"})
            with self.assertRaises(AccessError):
                Concept.browse(concepts[0]["id"]).unlink()
            self.assertEqual(len(document.get_purchase_lines()), 1)
            document.action_purchase_suggest()
            document.action_purchase_unmatch()
            document.action_purchase_match(
                [concepts[0]["id"]], self.order.order_line.ids
            )
            action = document.action_purchase_create_bill()
            self.assertEqual(action["res_id"], document.vendor_bill_id.id)
            user.group_ids = [
                Command.link(self.env.ref("l10n_mx_sat.group_sat_user").id)
            ]
            self.assertEqual(Document.search([("id", "in", documents.ids)]), documents)
        self.assertEqual(self.order.order_line.qty_invoiced, 2.0)

    def test_access_other_company(self):
        company = self.env["res.company"].create({"name": "Other", "vat": COMPANY_RFC})
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000040", company=company
        )
        concept = document._get_purchase_concepts()
        user = self._create_user(
            "l10n_mx_sat_purchase.group_sat_purchase_reconcile",
            "purchase.group_purchase_user",
        )
        Concept = self.env["l10n_mx_sat.document.concept"].with_user(user)
        self.assertFalse(Concept.search([("id", "=", concept.id)]))
        self._match_all(self.document)
        self.assertEqual(
            self.Match.with_user(user).search([]), self.document.purchase_match_ids
        )
        # The CFDIs of the current company only
        records = (
            self.env["l10n_mx_sat.document"]
            .with_company(company)
            .get_purchase_documents(self.vendor.id)["records"]
        )
        self.assertEqual([values["id"] for values in records], document.ids)

    def test_new_match(self):
        # Before its concept and line are set, a match has no price
        match = self.Match.new({})
        self.assertEqual((match.price_unit, match.price_subtotal), (0.0, 0.0))

    # ------------------------------------------------------------------
    # Whole CFDI against purchase orders
    # ------------------------------------------------------------------

    def _create_full_case(self, uuid, price_unit=280.0, concept=None, total=None):
        """An order of three lines (280.00 plus IVA) and a CFDI of one
        concept (``concept``, by default of ``price_unit`` plus IVA)."""
        rod, wire, nail = (
            self._create_product(name) for name in ("Rod", "Wire", "Nail")
        )
        order = self._create_order(
            lines=[(rod, 2, 100.0), (wire, 1, 50.0), (nail, 3, 10.0)]
        )
        document = self._create_document(
            uuid,
            total=total,
            concepts=[
                concept
                or {"description": "Material", "quantity": 1, "price_unit": price_unit}
            ],
        )
        return order, document

    def assertFullAmounts(self, document, untaxed, total, within_tolerance):
        amounts = document.get_purchase_full_amounts()
        self.assertAlmostEqual(amounts["untaxed"], untaxed)
        self.assertAlmostEqual(amounts["total"], total)
        self.assertEqual(amounts["cfdi_total"], document.total)
        self.assertEqual(amounts["within_tolerance"], within_tolerance)

    def test_full_cfdi(self):
        order, document = self._create_full_case("AAAAAAAA-0000-0000-0000-000000000200")
        self.assertTrue(document.action_purchase_set_orders(order.ids))
        self.assertEqual(document.purchase_match_state, "ready")
        self.assertFullAmounts(document, 280.0, 324.8, True)
        action = document.action_purchase_create_bill()
        move = document.vendor_bill_id
        self.assertEqual(action["res_id"], move.id)
        self.assertEqual(move.invoice_line_ids.purchase_line_id, order.order_line)
        self.assertEqual(move.invoice_line_ids.mapped("quantity"), [2.0, 1.0, 3.0])
        self.assertEqual(move.invoice_line_ids.tax_ids, self.tax)
        self.assertEqual((move.amount_total, move.ref), (324.8, "A-1"))
        self.assertEqual(move.invoice_origin, order.name)
        self.assertEqual(order.order_line.mapped("qty_to_invoice"), [0.0, 0.0, 0.0])
        self.assertEqual(document.purchase_match_state, "billed")
        self.assertFalse(document.purchase_match_ids)
        self.assertFalse(
            move.message_ids.filtered(lambda m: "differs" in (m.body or ""))
        )
        self.assertCfdiReceived(move)

    def test_full_cfdi_difference(self):
        order, document = self._create_full_case(
            "AAAAAAAA-0000-0000-0000-000000000201", price_unit=280.5
        )
        document.action_purchase_set_orders(order.ids)
        # 325.38 against 324.80: within the tolerance of 1.00
        self.assertFullAmounts(document, 280.0, 324.8, True)
        document.action_purchase_create_bill()
        move = document.vendor_bill_id
        rod_line = move.invoice_line_ids.filtered(
            lambda line: line.purchase_line_id == order.order_line[0]
        )
        difference = move.invoice_line_ids - move.invoice_line_ids.filtered(
            "purchase_line_id"
        )
        self.assertIn("Difference with the CFDI", difference.name)
        self.assertEqual(difference.price_unit, 0.5)
        self.assertEqual(difference.tax_ids, self.tax)
        self.assertEqual(difference.account_id, rod_line.account_id)
        self.assertEqual(move.amount_total, document.total)

    def _assertFullBillWithoutDifference(self, document, order):
        document.action_purchase_set_orders(order.ids)
        self.assertEqual(document.purchase_match_state, "ready")
        document.action_purchase_create_bill()
        move = document.vendor_bill_id
        # The lines of the orders only, as purchase bills them
        self.assertEqual(move.invoice_line_ids.purchase_line_id, order.order_line)
        self.assertEqual(len(move.invoice_line_ids), 3)
        self.assertEqual(move.amount_total, 324.8)
        return move

    def test_full_cfdi_ieps(self):
        # 260.00 plus IEPS 8% plus IVA: 325.73, against 324.80 of the orders.
        # The untaxed amounts differ by 20.00, beyond the tolerance: a line of
        # -20.00 with IVA would leave the bill 23.20 below
        order, document = self._create_full_case(
            "AAAAAAAA-0000-0000-0000-000000000203",
            concept={
                "description": "Material",
                "quantity": 1,
                "price_unit": 260.0,
                "tax": [
                    ("Traslado", "003", "Tasa", "0.080000", 260.0, 20.8),
                    ("Traslado", "002", "Tasa", "0.160000", 280.8, 44.93),
                ],
            },
        )
        self.assertEqual(document.total, 325.73)
        self._assertFullBillWithoutDifference(document, order)

    def test_full_cfdi_without_iva(self):
        # 324.80 without IVA: the difference of 44.80 with IVA would leave the
        # bill at 376.77
        order, document = self._create_full_case(
            "AAAAAAAA-0000-0000-0000-000000000205",
            concept={
                "description": "Material",
                "quantity": 1,
                "price_unit": 324.8,
                "tax": False,
            },
        )
        self._assertFullBillWithoutDifference(document, order)

    def test_full_cfdi_difference_moves_away(self):
        # 0.50 more untaxed, within the tolerance, but the total of the CFDI
        # is the one of the orders: with the difference the bill moves away
        order, document = self._create_full_case(
            "AAAAAAAA-0000-0000-0000-000000000207", price_unit=280.5, total="324.80"
        )
        self._assertFullBillWithoutDifference(document, order)

    def test_full_cfdi_bill_total_checked(self):
        # The total of the bill created is checked again: nothing is billed
        # when it ends beyond the tolerance
        order, document = self._create_full_case(
            "AAAAAAAA-0000-0000-0000-000000000209", price_unit=300.0
        )
        document.action_purchase_set_orders(order.ids)
        with (
            patch.object(
                type(document),
                "_get_full_purchase_amounts",
                lambda doc, pending: (300.0, doc.total),
            ),
            self.assertRaisesText(UserError, "by more than the tolerance"),
        ):
            document.action_purchase_create_bill()
        self.assertFalse(document.vendor_bill_id)
        self.assertFalse(order.invoice_ids)

    def test_full_cfdi_rejected(self):
        order, document = self._create_full_case(
            "AAAAAAAA-0000-0000-0000-000000000202", price_unit=300.0
        )
        document.action_purchase_set_orders(order.ids)
        self.assertFullAmounts(document, 280.0, 324.8, False)
        # Out of the tolerance, the CFDI is not ready to bill
        self.assertEqual(document.purchase_match_state, "partial")
        with self.assertRaisesText(UserError, "by more than the tolerance"):
            document.action_purchase_create_bill()
        self.assertFalse(document.vendor_bill_id)
        # Whole and by lines exclude each other
        concept = document._get_purchase_concepts()
        with self.assertRaisesText(UserError, "cannot be matched by lines"):
            document.action_purchase_match(concept.ids, order.order_line.ids)
        with self.assertRaisesText(ValidationError, "is matched with purchase orders"):
            document.action_purchase_set_no_purchase(concept.ids)
        document.action_purchase_set_orders([])
        self.assertEqual(document.purchase_match_state, "unmatched")
        document.action_purchase_match(concept.ids, order.order_line[:1].ids)
        with self.assertRaisesText(UserError, "Remove the matches"):
            document.action_purchase_set_orders(order.ids)
        document.action_purchase_unmatch()
        # An order billed meanwhile has nothing left to bill, nor can be chosen
        document.action_purchase_set_orders(order.ids)
        order.action_create_invoice()
        document.invalidate_recordset(["purchase_match_state"])
        self.assertEqual(document.purchase_match_state, "partial")
        self.assertFullAmounts(document, 0.0, 0.0, False)
        with self.assertRaisesText(UserError, "nothing left to bill"):
            document.action_purchase_create_bill()
        document.action_purchase_set_orders([])
        with self.assertRaisesText(UserError, "cannot be billed against"):
            document.action_purchase_set_orders(order.ids)
        # A credit note is matched by lines
        credit_note = self._create_credit_note_document(
            "AAAAAAAA-0000-0000-0000-000000000203"
        )
        with self.assertRaisesText(UserError, "matched by lines"):
            credit_note.action_purchase_set_orders(self.order.ids)

    def test_full_amounts_queries(self):
        document = self._create_document("AAAAAAAA-0000-0000-0000-000000000204")
        counts = []
        for size in (1, 4):
            order = self._create_order(
                lines=[
                    (self._create_product(f"Part {size}-{n}"), 1, 10.0)
                    for n in range(size)
                ]
            )
            document.action_purchase_set_orders(order.ids)
            self.env.flush_all()
            self.env.invalidate_all()
            document.get_purchase_full_amounts()
            self.env.invalidate_all()
            count = self.env.cr.sql_log_count
            document.get_purchase_full_amounts()
            counts.append(self.env.cr.sql_log_count - count)
        self.assertEqual(counts[0], counts[1])

    # ------------------------------------------------------------------
    # Credit notes
    # ------------------------------------------------------------------

    def test_credit_note_related_invoice(self):
        self.order.order_line.product_qty = 5
        self._create_bill(self.order)
        order = self._create_order(lines=[(self.product, 5, 1422.41)])
        invoice = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000210",
            folio="2",
            concepts=[{"description": "Service", "quantity": 5, "price_unit": 1422.41}],
        )
        self._match_all(invoice, order)
        invoice.action_purchase_create_bill()
        bill = invoice.vendor_bill_id
        credit_note = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000211",
            voucher_type="E",
            series="NC",
            concepts=[{"description": "Service", "quantity": 2, "price_unit": 1422.41}],
            related=[invoice.uuid.lower()],
        )
        self.assertEqual(credit_note._get_related_bills(), bill)
        credit_note.action_purchase_suggest()
        # The line of the bill it credits, not the one of the oldest order
        self.assertEqual(
            credit_note.purchase_match_ids.purchase_line_id, order.order_line
        )
        credit_note.action_purchase_create_bill()
        refund = credit_note.vendor_bill_id
        self.assertEqual(refund.reversed_entry_id, bill)
        self.assertEqual(order.order_line.qty_invoiced, 3.0)
        self.assertEqual(self.order.order_line.qty_invoiced, 5.0)

    def test_credit_note_related_other_issuer(self):
        # A related UUID of a CFDI of another issuer is not the invoice credited
        other = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000213", issuer_rfc=OTHER_RFC
        )
        other_vendor = self.env["res.partner"].create(
            {"name": "Other vendor", "vat": OTHER_RFC}
        )
        other._link_vendor_bill(self._create_manual_bill(1422.41, other_vendor))
        credit_note = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000214",
            voucher_type="E",
            series="NC",
            related=[other.uuid],
        )
        self.assertFalse(credit_note._get_related_bills())

    def test_credit_note_nothing_billed(self):
        credit_note = self._create_credit_note_document(
            "AAAAAAAA-0000-0000-0000-000000000212"
        )
        concept = credit_note._get_purchase_concepts()
        self.assertFalse(credit_note._get_related_bills())
        with self.assertRaisesText(UserError, "Nothing to match"):
            credit_note.action_purchase_match(concept.ids, self.order.order_line.ids)
        self.assertEqual(credit_note.action_purchase_suggest(), [])
        with self.assertRaisesText(UserError, "Match every concept"):
            credit_note.action_purchase_create_bill()

    # ------------------------------------------------------------------
    # Link to an existing bill
    # ------------------------------------------------------------------

    def _create_manual_bill(self, amount, partner=None, move_type="in_invoice"):
        return self.env["account.move"].create(
            {
                "move_type": move_type,
                "partner_id": (partner or self.vendor).id,
                "currency_id": self.mxn.id,
                "invoice_date": "2026-02-10",
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Captured by hand",
                            "price_unit": amount,
                            "tax_ids": [Command.set(self.tax.ids)],
                        }
                    )
                ],
            }
        )

    def test_link_existing_bill(self):
        far = self._create_manual_bill(1000.0)
        exact = self._create_manual_bill(1422.41)
        other_vendor = self.env["res.partner"].create(
            {"name": "Other vendor", "vat": OTHER_RFC}
        )
        self._create_manual_bill(1422.41, partner=other_vendor)
        refund = self._create_manual_bill(1422.41, move_type="in_refund")
        self._create_manual_bill(1422.41).button_cancel()
        linked = self._create_manual_bill(1422.41)
        self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000220", folio="9"
        )._link_vendor_bill(linked)
        # The closest total first; bills of the vendor, without CFDI
        bills = self.document.get_purchase_bills()
        self.assertEqual([values["id"] for values in bills], [exact.id, far.id])
        self.assertEqual(
            [(values["same_ref"], values["within_tolerance"]) for values in bills],
            [(False, True), (False, False)],
        )
        # A draft has no name: its display name instead
        self.assertEqual(bills[0]["display_name"], exact.display_name)
        credit_note = self._create_credit_note_document(
            "AAAAAAAA-0000-0000-0000-000000000221"
        )
        self.assertEqual(
            [values["id"] for values in credit_note.get_purchase_bills()], refund.ids
        )
        with self.assertRaisesText(UserError, "can only be linked"):
            self.document.action_purchase_link_bill(linked.id)
        # The draft matches of the CFDI go: the bill is the one of the CFDI
        self._match_all(self.document)
        action = self.document.action_purchase_link_bill(exact.id)
        self.assertEqual(action["res_id"], exact.id)
        self.assertEqual(self.document.vendor_bill_id, exact)
        self.assertEqual(self.document.purchase_match_state, "billed")
        self.assertFalse(self.document.purchase_match_ids)
        line = self.order.order_line
        self.assertEqual(self.document._get_purchase_line_pending(line)[line], 1.0)
        # The bill is not changed
        self.assertEqual(exact.invoice_line_ids.mapped("name"), ["Captured by hand"])
        self.assertEqual(exact.amount_total, 1650.0)
        xml = exact.attachment_ids.filtered(lambda a: a.mimetype == "application/xml")
        self.assertEqual(xml.raw, self.document.attachment_id.raw)
        self.assertChatterWarns(exact, "Bill linked to the SAT CFDI")
        self.assertFalse(
            exact.message_ids.filtered(lambda m: "differs" in (m.body or ""))
        )
        self.assertCfdiReceived(exact)
        # Set when l10n_mx_sat_vendor_bill is installed, as on a bill created
        self.assertEqual(
            getattr(exact, "l10n_mx_cfdi_uuid", self.document.uuid), self.document.uuid
        )
        # Cancelled, the CFDI is released
        with self._patch_sat("Vigente"):
            exact.with_context(l10n_mx_sat_cancel_confirmed=True).button_cancel()
        self.assertFalse(self.document.vendor_bill_id)
        self.assertFalse(getattr(exact, "l10n_mx_cfdi_uuid", False))
        self.assertEqual(self.document.get_purchase_bills()[0]["id"], far.id)
        # The UUID goes to the next bill (unique with l10n_mx_sat_vendor_bill)
        self.document.action_purchase_link_bill(far.id, force=True)
        self.assertEqual(
            getattr(far, "l10n_mx_cfdi_uuid", self.document.uuid), self.document.uuid
        )

    def test_link_existing_bill_rejected(self):
        far = self._create_manual_bill(1000.0)
        with self.assertRaisesText(UserError, "by more than the tolerance"):
            self.document.action_purchase_link_bill(far.id)
        with patch.object(
            type(self.document), "_check_purchase_billable", return_value="Nope"
        ):
            action = self.document.action_purchase_link_bill(far.id, force=True)
        self.assertEqual(action["params"]["message"], "Nope")
        self.assertFalse(self.document.vendor_bill_id)
        # Confirmed: linked, with a warning in the chatter
        self.document.action_purchase_link_bill(far.id, force=True)
        self.assertEqual(self.document.vendor_bill_id, far)
        self.assertChatterWarns(far, "differs from the total")
        with self.assertRaisesText(UserError, "cannot be billed"):
            self.document.action_purchase_link_bill(far.id, force=True)

    def test_link_bill_same_ref_other_total(self):
        # The reference of the CFDI goes first, but its total decides whether
        # it is linked without confirming
        exact = self._create_manual_bill(1422.41)
        same_ref = self._create_manual_bill(1000.0)
        same_ref.ref = "a 1"
        bills = self.document.get_purchase_bills()
        self.assertEqual([values["id"] for values in bills], [same_ref.id, exact.id])
        self.assertEqual(
            [(values["same_ref"], values["within_tolerance"]) for values in bills],
            [(True, False), (False, True)],
        )
        with self.assertRaisesText(UserError, "by more than the tolerance"):
            self.document.action_purchase_link_bill(same_ref.id)
        self.document.action_purchase_link_bill(same_ref.id, force=True)
        self.assertEqual(self.document.vendor_bill_id, same_ref)

    def test_fiscal_folio_of_bills(self):
        # l10n_mx_sat_vendor_bill keeps the UUID of the CFDI of a bill
        if not self.document._has_bill_cfdi_uuid():
            self.skipTest("Without l10n_mx_sat_vendor_bill")
        other = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000902", folio="902"
        )
        foreign = self._create_manual_bill(1422.41)
        foreign.l10n_mx_cfdi_uuid = other.uuid
        mine = self._create_manual_bill(1000.0)
        mine.l10n_mx_cfdi_uuid = self.document.uuid
        plain = self._create_manual_bill(1422.41)
        # The bill with the fiscal folio of the CFDI first, not the one of
        # another CFDI
        self.assertEqual(
            [values["id"] for values in self.document.get_purchase_bills()],
            [mine.id, plain.id],
        )
        with self.assertRaisesText(UserError, "can only be linked"):
            self.document.action_purchase_link_bill(foreign.id, force=True)
        # Neither linked to another bill nor billed apart: the folio is unique
        with self.assertRaisesText(UserError, "link the CFDI to that bill"):
            self.document.action_purchase_link_bill(plain.id, force=True)
        self._match_all(self.document)
        with self.assertRaisesText(UserError, "link the CFDI to that bill"):
            self.document.action_purchase_create_bill()
        self.document.action_purchase_link_bill(mine.id, force=True)
        self.assertEqual(self.document.vendor_bill_id, mine)
        # The CFDI is already in the bill: its XML is not attached again
        self.assertFalse(
            mine.attachment_ids.filtered(lambda a: a.mimetype == "application/xml")
        )

    def test_fiscal_folio_in_a_cancelled_bill(self):
        # Unique with l10n_mx_sat_vendor_bill, even in a cancelled bill
        if not self.document._has_bill_cfdi_uuid():
            self.skipTest("Without l10n_mx_sat_vendor_bill")
        # Posted, then reset to draft and cancelled: named by its name
        named = self._create_manual_bill(1422.41)
        named.action_post()
        named.button_draft()
        named.l10n_mx_cfdi_uuid = self.document.uuid
        named.button_cancel()
        self.assertEqual(named.state, "cancel")
        self.assertNotIn(named.name, (False, "/"))
        with self.assertRaisesText(
            UserError, f"is in the cancelled bill {named.display_name}: reset"
        ):
            self.document.action_purchase_create_bill()
        named.l10n_mx_cfdi_uuid = False
        cancelled = self._create_manual_bill(1422.41)
        cancelled.l10n_mx_cfdi_uuid = self.document.uuid
        cancelled.button_cancel()
        plain = self._create_manual_bill(1422.41)
        self.assertEqual(
            [values["id"] for values in self.document.get_purchase_bills()],
            plain.ids,
        )
        # Never posted nor with a reference: named by its vendor, date and id
        self.assertFalse(cancelled.ref)
        self.assertIn(cancelled.name, (False, "/"))
        message = (
            f"The fiscal folio {self.document.uuid} is in the cancelled bill "
            f"{self.vendor.display_name}, 02/10/2026, #{cancelled.id}: reset it to "
            "draft and link the CFDI to it."
        )
        with self.assertRaises(UserError) as error:
            self.document.action_purchase_link_bill(plain.id, force=True)
        self.assertEqual(str(error.exception), message)
        self._match_all(self.document)
        with self.assertRaisesText(UserError, message):
            self.document.action_purchase_create_bill()
        # Not named to who cannot read it
        self.env["ir.rule"].create(
            {
                "name": "Not the cancelled bill",
                "model_id": self.env["ir.model"]._get_id("account.move"),
                "domain_force": f"[('id', '!=', {cancelled.id})]",
            }
        )
        user = self._create_user(
            "l10n_mx_sat_purchase.group_sat_purchase_reconcile",
            "account.group_account_invoice",
        )
        self.assertFalse(cancelled.with_user(user).has_access("read"))
        with self.assertRaises(UserError) as error:
            self.document.with_user(user).action_purchase_create_bill()
        self.assertEqual(
            str(error.exception),
            f"The fiscal folio {self.document.uuid} is in a cancelled bill.",
        )
        # Reset to draft, the CFDI is linked to it
        cancelled.button_draft()
        self.assertEqual(self.document.get_purchase_bills()[0]["id"], cancelled.id)
        self.document.action_purchase_link_bill(cancelled.id)
        self.assertEqual(self.document.vendor_bill_id, cancelled)
        self.assertEqual(self.document.purchase_match_state, "billed")

    def test_purchase_bills_queries(self):
        counts = []
        for amounts in ((1000.0,), (1100.0, 1200.0, 1300.0, 1400.0)):
            for amount in amounts:
                self._create_manual_bill(amount)
            self.env.flush_all()
            self.env.invalidate_all()
            self.document.get_purchase_bills()
            self.env.invalidate_all()
            count = self.env.cr.sql_log_count
            bills = self.document.get_purchase_bills()
            counts.append(self.env.cr.sql_log_count - count)
        self.assertEqual(len(bills), 5)
        self.assertEqual(counts[0], counts[1])

    # ------------------------------------------------------------------
    # Concepts without purchase order
    # ------------------------------------------------------------------

    def test_no_purchase_concepts(self):
        freight = self._create_product("Freight", vendor_code="FLT")
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000230",
            concepts=[
                {"description": "Service", "quantity": 1, "price_unit": 1422.41},
                {
                    "description": "Flete",
                    "quantity": 1,
                    "price_unit": 100.0,
                    "code": "flt",
                },
                {
                    "description": "Maniobras",
                    "quantity": 2,
                    "price_unit": 25.0,
                    "tax": False,
                },
            ],
        )
        service, flete, maniobras = document._get_purchase_concepts()
        document.action_purchase_match(service.ids, self.order.order_line.ids)
        self.assertEqual(document.purchase_match_state, "partial")
        document.action_purchase_set_no_purchase((flete | maniobras).ids)
        self.assertEqual(
            (flete | maniobras).mapped("match_state"), ["no_purchase", "no_purchase"]
        )
        self.assertEqual(document.purchase_match_state, "ready")
        # Unmarked, it is pending again
        document.action_purchase_set_no_purchase(maniobras.ids, False)
        self.assertEqual(maniobras.match_state, "unmatched")
        self.assertEqual(document.purchase_match_state, "partial")
        document.action_purchase_set_no_purchase(maniobras.ids)
        with self.assertRaisesText(ValidationError, "is matched with purchase orders"):
            document.action_purchase_set_no_purchase(service.ids)
        with self.assertRaisesText(UserError, "cannot be matched by lines"):
            document.action_purchase_match(flete.ids, self.order.order_line.ids)
        with self.assertRaisesText(UserError, "Remove the matches"):
            document.action_purchase_set_orders(self.order.ids)
        self.assertEqual(document.action_purchase_suggest(), [])
        document.action_purchase_create_bill()
        move = document.vendor_bill_id
        service_line, flete_line, maniobras_line = move.invoice_line_ids.sorted(
            "sequence"
        )
        self.assertEqual(service_line.purchase_line_id, self.order.order_line)
        self.assertFalse((flete_line | maniobras_line).purchase_line_id)
        # The product of the vendor code and its account, the taxes of the XML
        self.assertEqual(flete_line.product_id, freight)
        self.assertEqual(
            flete_line.account_id,
            freight.product_tmpl_id._get_product_accounts()["expense"],
        )
        self.assertEqual(flete_line.tax_ids, self.tax)
        # Without vendor code: no product, the account of the journal
        self.assertFalse(maniobras_line.product_id)
        self.assertFalse(maniobras_line.tax_ids)
        self.assertEqual(
            (maniobras_line.name, maniobras_line.quantity, maniobras_line.price_unit),
            ("Maniobras", 2.0, 25.0),
        )
        self.assertEqual(maniobras_line.account_id, move.journal_id.default_account_id)
        self.assertEqual(move.amount_total, document.total)
        with self.assertRaisesText(UserError, "cannot be billed"):
            document.action_purchase_set_no_purchase(flete.ids, False)

    def test_vendor_product_exact_code(self):
        bolt = self._create_product("Bolt", vendor_code="B_1")
        self._create_product("Wide bolt", vendor_code="BX1")
        self._create_product("Nut", vendor_code="DUP")
        self._create_product("Washer", vendor_code="dup")
        Concept = self.env["l10n_mx_sat.document.concept"]

        def product(code):
            return Concept.new(
                {"no_identificacion": code, "document_id": self.document.id}
            )._get_vendor_product(self.vendor)

        # The exact code, ignoring case; "_" and "%" are not wildcards
        self.assertEqual(product(" b_1 "), bolt)
        self.assertFalse(product("B%"))
        self.assertFalse(product("BX_"))
        # Several products with the code: none
        self.assertFalse(product("Dup"))

    def test_concept_write(self):
        concept = self.document._get_purchase_concepts()
        concept.write({"no_purchase": True})
        self.assertEqual(concept.match_state, "no_purchase")
        # The concepts are the ones of the XML
        with self.assertRaisesText(UserError, "are the ones of its XML"):
            concept.write({"price_unit": 1.0})
        with self.assertRaisesText(UserError, "are the ones of its XML"):
            concept.write({"no_purchase": False, "quantity": 2})
        self.assertEqual(concept.price_unit, 1422.41)

    def test_no_purchase_only(self):
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-000000000231",
            concepts=[{"description": "Flete", "quantity": 1, "price_unit": 100.0}],
        )
        document.action_purchase_set_no_purchase(document._get_purchase_concepts().ids)
        action = document.action_purchase_create_bill()
        move = document.vendor_bill_id
        self.assertEqual(action["res_id"], move.id)
        self.assertEqual(move.partner_id, self.vendor)
        self.assertFalse(move.invoice_origin)
        self.assertEqual(move.amount_total, document.total)
