import {Deferred, beforeEach, describe, expect, test} from "@odoo/hoot";
import {animationFrame, mockDate, mockTimeZone, runAllTimers} from "@odoo/hoot-mock";
import {click, queryAllTexts} from "@odoo/hoot-dom";
import {
    contains,
    defineModels,
    fields,
    getService,
    makeServerError,
    models,
    mountWebClient,
    onRpc,
    patchWithCleanup,
} from "@web/../tests/web_test_helpers";
import {browser} from "@web/core/browser/browser";
import {currencies} from "@web/core/currency";
import {mailModels} from "@mail/../tests/mail_test_helpers";
import {redirect} from "@web/core/utils/urls";

class ResPartner extends mailModels.ResPartner {
    _records = [
        ...this._records,
        {id: 501, name: "Aceros del Bajío", vat: "XIA190128J61"},
        {id: 502, name: "Sin RFC", vat: false},
    ];
}

class AccountMove extends models.Model {
    _name = "account.move";
    name = fields.Char();
    _records = [{id: 7, name: "BILL/2026/0001"}];
    _views = {form: `<form><field name="name"/></form>`};
}

defineModels({...mailModels, ResPartner, AccountMove});

const UNITS = [1, "Units"];
const KG = [2, "kg"];

let server = null;

/**
 * Minimal server of the reconciliation API: CFDIs of the vendor, the
 * concepts and purchase order lines of the CFDI 1, and its matches.
 */
function makeServer() {
    const documents = [];
    for (let id = 1; id <= 25; id++) {
        documents.push({
            id,
            display_name: `A-${1000 + id}`,
            uuid: `AAAAAAAA-0000-0000-0000-0000000000${String(id).padStart(2, "0")}`,
            series: "A",
            folio_number: String(1000 + id),
            issue_date: "2026-11-28 10:00:00",
            total: 116,
            currency_code: "MXN",
            voucher_type: id === 2 ? "E" : "I",
            vendor_bill_id: false,
            purchase_order_ids: [],
            purchase_match_state: "unmatched",
            selectable: true,
        });
    }
    return {
        documents,
        concepts: [
            {
                id: 11,
                description: "Varilla corrugada",
                no_identificacion: "VC-38",
                unit_code: "H87",
                unit_name: "Pieza",
                quantity: 10,
                price_unit: 5,
                amount: 50,
                discount_amount: 0,
                qty_matched: 0,
                qty_pending: 10,
                match_state: "unmatched",
                no_purchase: false,
            },
            {
                id: 12,
                description: "Alambre recocido",
                no_identificacion: "AR-16",
                unit_code: "KGM",
                unit_name: "Kilogramo",
                quantity: 5,
                price_unit: 10,
                amount: 50,
                discount_amount: 0,
                qty_matched: 0,
                qty_pending: 5,
                match_state: "unmatched",
                no_purchase: false,
            },
        ],
        lines: [
            {
                id: 21,
                order_id: [31, "P00079"],
                product_id: [41, "Varilla"],
                name: "Varilla corrugada",
                product_uom_id: UNITS,
                price_unit: 5,
                qty_available: 10,
                qty_matched: 0,
                qty_pending: 10,
                uom_conflict_concept_ids: [12],
            },
            {
                id: 22,
                order_id: [32, "P00081"],
                product_id: [42, "Alambre"],
                name: "Alambre recocido",
                product_uom_id: KG,
                price_unit: 9,
                qty_available: 5,
                qty_matched: 0,
                qty_pending: 5,
                uom_conflict_concept_ids: [11],
            },
        ],
        matches: [],
        nextMatchId: 100,
    };
}

// Quantities and states the real server computes
function recompute() {
    for (const concept of server.concepts) {
        const matches = server.matches.filter((m) => m.concept_id[0] === concept.id);
        concept.qty_matched = matches.reduce((total, m) => total + m.quantity, 0);
        concept.qty_pending = concept.quantity - concept.qty_matched;
        if (concept.no_purchase) {
            concept.match_state = "no_purchase";
        } else if (matches.length) {
            concept.match_state = concept.qty_pending <= 0 ? "matched" : "partial";
        } else {
            concept.match_state = "unmatched";
        }
    }
    for (const line of server.lines) {
        line.qty_matched = server.matches
            .filter((m) => m.purchase_line_id[0] === line.id)
            .reduce((total, m) => total + m.quantity, 0);
        line.qty_pending = line.qty_available - line.qty_matched;
    }
    const states = server.concepts.map((c) => c.match_state);
    server.documents[0].purchase_match_state = server.documents[0].purchase_order_ids
        .length
        ? "ready"
        : states.every((s) => ["matched", "no_purchase"].includes(s))
          ? "ready"
          : states.some((s) => s !== "unmatched")
            ? "partial"
            : "unmatched";
}

/**
 * Match ``conceptId`` with ``lineId`` in the fake server, updating the
 * quantities and states the real one computes: as the real one, it keeps one
 * match per pair and increases it.
 */
function addMatch(conceptId, lineId, suggested = false) {
    const concept = server.concepts.find((c) => c.id === conceptId);
    const line = server.lines.find((l) => l.id === lineId);
    const quantity = Math.min(concept.qty_pending, line.qty_pending);
    const existing = server.matches.find(
        (m) => m.concept_id[0] === conceptId && m.purchase_line_id[0] === lineId
    );
    if (existing) {
        existing.quantity += quantity;
        existing.price_subtotal = existing.quantity * existing.price_unit;
        recompute();
        return existing;
    }
    const match = {
        id: server.nextMatchId++,
        // The display names the server sends: concepts have no name
        concept_id: [concept.id, `l10n_mx_sat.document.concept,${concept.id}`],
        purchase_line_id: [line.id, line.name],
        quantity,
        price_unit: concept.price_unit,
        price_subtotal: quantity * concept.price_unit,
        price_mismatch: concept.price_unit !== line.price_unit,
        suggested,
        state: "draft",
    };
    server.matches.push(match);
    recompute();
    return match;
}

beforeEach(() => {
    server = makeServer();
    patchWithCleanup(currencies, {
        3: {name: "MXN", symbol: "$", position: "before", digits: [69, 2]},
    });
    onRpc("l10n_mx_sat.document", "get_purchase_documents", async ({args, kwargs}) => {
        const selectable = kwargs.selectable ? "selectable " : "";
        expect.step(
            `documents ${selectable}${JSON.stringify(kwargs.domain)} ${kwargs.offset || 0}`
        );
        expect(args[0]).toBe(501);
        // Lets a test hold the answer
        await server.wait?.(kwargs);
        const ids = kwargs.domain
            .filter((term) => term[0] === "id")
            .map((term) => term[2]);
        const folios = kwargs.domain
            .filter((term) => term[0] === "folio_number" && term[1] === "=ilike")
            .map((term) => term[2]);
        let records = server.documents;
        if (ids.length) {
            records = records.filter((doc) => ids.includes(doc.id));
        } else if (folios.length) {
            records = records.filter((doc) => folios.includes(doc.folio_number));
        }
        const offset = kwargs.offset || 0;
        return {
            length: records.length,
            records: records.slice(offset, offset + kwargs.limit),
        };
    });
    onRpc("l10n_mx_sat.document", "get_purchase_concepts", () => server.concepts);
    onRpc("l10n_mx_sat.document", "get_purchase_lines", () => server.lines);
    onRpc("l10n_mx_sat.purchase.match", "search_read", () => server.matches);
    onRpc("l10n_mx_sat.document", "action_purchase_match", ({args}) => {
        expect.step(`match ${JSON.stringify(args)}`);
        return args[1].flatMap((conceptId) =>
            args[2].map((lineId) => addMatch(conceptId, lineId).id)
        );
    });
    onRpc("l10n_mx_sat.document", "action_purchase_suggest", () => {
        expect.step("suggest");
        // As the real one, only for the concepts with a quantity pending
        const pairs = [
            [11, 21],
            [12, 22],
        ].filter(([conceptId]) =>
            server.concepts.some((c) => c.id === conceptId && c.qty_pending > 0)
        );
        return pairs.map(([conceptId, lineId]) => addMatch(conceptId, lineId, true).id);
    });
    onRpc("l10n_mx_sat.document", "action_purchase_unmatch", ({kwargs}) => {
        const {match_ids, concept_ids, purchase_line_ids} = kwargs;
        expect.step(
            `unmatch ${JSON.stringify({match_ids, concept_ids, purchase_line_ids})}`
        );
        server.matches = server.matches.filter(
            (m) =>
                !(kwargs.match_ids || []).includes(m.id) &&
                !(kwargs.concept_ids || []).includes(m.concept_id[0]) &&
                !(kwargs.purchase_line_ids || []).includes(m.purchase_line_id[0])
        );
        recompute();
        return true;
    });
    onRpc("l10n_mx_sat.purchase.match", "create", ({args}) => {
        const [values] = args[0];
        expect.step(`create ${JSON.stringify(values)}`);
        const match = addMatch(
            values.concept_id,
            values.purchase_line_id,
            values.suggested
        );
        return [match.id];
    });
    onRpc("l10n_mx_sat.purchase.match", "write", ({args}) => {
        expect.step(`write ${JSON.stringify(args)}`);
        const match = server.matches.find((m) => m.id === args[0][0]);
        match.quantity = args[1].quantity;
        recompute();
        return true;
    });
    onRpc("l10n_mx_sat.document", "action_purchase_set_orders", ({args}) => {
        expect.step(`set orders ${JSON.stringify(args)}`);
        server.documents[0].purchase_order_ids = args[1];
        recompute();
        return true;
    });
    onRpc("l10n_mx_sat.document", "action_purchase_set_no_purchase", ({args}) => {
        expect.step(`no purchase ${JSON.stringify(args)}`);
        for (const concept of server.concepts) {
            if (args[1].includes(concept.id)) {
                concept.no_purchase = args[2];
            }
        }
        recompute();
        return true;
    });
    onRpc("l10n_mx_sat.document", "get_purchase_full_amounts", () => ({
        untaxed: 100,
        total: 116,
        cfdi_total: 116,
        within_tolerance: true,
    }));
    onRpc("l10n_mx_sat.document", "get_purchase_bills", () => {
        expect.step("bills");
        return [
            {
                id: 7,
                display_name: "BILL/2026/0001",
                ref: false,
                invoice_date: "2026-11-28",
                amount_total: 116,
                state: "posted",
                same_ref: false,
                within_tolerance: true,
            },
            {
                // A draft has no name yet
                id: 8,
                display_name: "Draft Bill",
                ref: "A-1001",
                invoice_date: false,
                amount_total: 90,
                state: "draft",
                same_ref: true,
                within_tolerance: false,
            },
        ];
    });
    onRpc("l10n_mx_sat.document", "action_purchase_link_bill", ({args, kwargs}) => {
        expect.step(`link ${JSON.stringify(args)} force=${kwargs.force}`);
        server.documents[0].vendor_bill_id = [7, "BILL/2026/0001"];
        server.documents[0].purchase_match_state = "billed";
        return {
            type: "ir.actions.act_window",
            res_model: "account.move",
            res_id: 7,
            views: [[false, "form"]],
        };
    });
    onRpc("l10n_mx_sat.document", "action_purchase_create_bill", ({args}) => {
        expect.step(`create bill ${JSON.stringify(args)}`);
        server.documents[0].vendor_bill_id = [7, "BILL/2026/0001"];
        server.documents[0].purchase_match_state = "billed";
        return {
            type: "ir.actions.act_window",
            res_model: "account.move",
            res_id: 7,
            views: [[false, "form"]],
        };
    });
});

async function openScreen(context = {}) {
    await mountWebClient();
    await getService("action").doAction({
        type: "ir.actions.client",
        tag: "l10n_mx_sat_purchase.reconcile",
        name: "Reconcile SAT CFDIs",
        context,
    });
    await animationFrame();
}

async function openDocument(documentId = 1) {
    await openScreen({
        l10n_mx_sat_purchase_partner_id: 501,
        l10n_mx_sat_purchase_document_id: documentId,
    });
    expect.verifySteps([
        `documents selectable [] 0`,
        `documents [["id","=",${documentId}]] 0`,
    ]);
}

const CONCEPT = ".o_l10n_mx_sat_purchase_concept";
const LINE = ".o_l10n_mx_sat_purchase_line";
const MATCH = ".o_l10n_mx_sat_purchase_match_row";

describe.tags("desktop");
describe("desktop", () => {
    test("choose the vendor, page and search its CFDIs and open one", async () => {
        await openScreen();
        expect(".o_l10n_mx_sat_purchase_documents").toHaveText(/Choose a vendor/);
        expect(".o_l10n_mx_sat_purchase_create").toHaveCount(0);

        await contains(".o_l10n_mx_sat_purchase_vendor input").edit("Aceros", {
            confirm: false,
        });
        await runAllTimers();
        await contains(".o-autocomplete--dropdown-item:contains(Aceros)").click();
        await animationFrame();
        expect.verifySteps([`documents selectable [] 0`]);
        expect(".o_l10n_mx_sat_purchase_document").toHaveCount(20);
        expect(".o_l10n_mx_sat_purchase_count").toHaveText("20 of 25 · newest first");
        expect(".o_l10n_mx_sat_purchase_more").toHaveText("Show 5 more");
        expect(".o_l10n_mx_sat_purchase_vendor input").toHaveAttribute(
            "aria-labelledby",
            "l10n_mx_sat_purchase_vendor_label"
        );

        await contains(".o_l10n_mx_sat_purchase_more").click();
        expect.verifySteps([`documents selectable [] 20`]);
        expect(".o_l10n_mx_sat_purchase_document").toHaveCount(25);
        expect(".o_l10n_mx_sat_purchase_more").toHaveCount(0);

        // The search waits for the typing to stop
        await contains(".o_l10n_mx_sat_purchase_search").edit("A-1001", {
            confirm: false,
        });
        expect.verifySteps([]);
        await runAllTimers();
        expect.verifySteps([
            `documents selectable ["|","|",["uuid","ilike","A-1001"],` +
                `["folio_number","ilike","A-1001"],"&",["series","=ilike","A"],` +
                `["folio_number","=ilike","1001"]] 0`,
        ]);
        // A space separates the series and the folio too
        await contains(".o_l10n_mx_sat_purchase_search").edit("a 1001", {
            confirm: false,
        });
        await runAllTimers();
        expect.verifySteps([
            `documents selectable ["|","|",["uuid","ilike","a 1001"],` +
                `["folio_number","ilike","a 1001"],"&",["series","=ilike","a"],` +
                `["folio_number","=ilike","1001"]] 0`,
        ]);
        await contains(".o_l10n_mx_sat_purchase_search").edit("A-1001", {
            confirm: false,
        });
        await runAllTimers();
        expect.verifySteps([
            `documents selectable ["|","|",["uuid","ilike","A-1001"],` +
                `["folio_number","ilike","A-1001"],"&",["series","=ilike","A"],` +
                `["folio_number","=ilike","1001"]] 0`,
        ]);
        await contains(".o_l10n_mx_sat_purchase_filter_not_billed").click();
        await contains(".o_l10n_mx_sat_purchase_search").clear({confirm: false});
        await runAllTimers();
        expect.verifySteps([
            `documents ["|","|",["uuid","ilike","A-1001"],["folio_number","ilike","A-1001"],` +
                `"&",["series","=ilike","A"],["folio_number","=ilike","1001"]] 0`,
            `documents [] 0`,
        ]);

        await contains(".o_l10n_mx_sat_purchase_document:contains(A-1001)").click();
        expect.verifySteps([`documents [["id","=",1]] 0`]);
        expect(".o_l10n_mx_sat_purchase_document.active").toHaveText(/A-1001/);
        expect(queryAllTexts(`${CONCEPT} td:nth-child(2) .fw-bold`)).toEqual([
            "Varilla corrugada",
            "Alambre recocido",
        ]);
        expect(queryAllTexts(`${LINE} td:nth-child(2)`)).toEqual(["P00079", "P00081"]);
        expect(".o_l10n_mx_sat_purchase_create").toHaveText("Create bill of A-1001");
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();
        expect(".o_l10n_mx_sat_purchase_no_matches").toHaveCount(1);
    });

    test("a credit note takes the billed lines", async () => {
        await openDocument(2);
        expect(".o_l10n_mx_sat_purchase_create").toHaveText(
            "Create credit note of A-1002"
        );
        expect(".o_l10n_mx_sat_purchase_lines h2").toHaveText(
            "Billed purchase order lines (credit note)"
        );
    });

    test("match the chosen concepts and lines", async () => {
        await openDocument();
        expect(".o_l10n_mx_sat_purchase_match").not.toBeEnabled();
        await contains(`${CONCEPT}:eq(0) input`).check();
        expect(".o_l10n_mx_sat_purchase_match").not.toBeEnabled();
        await contains(`${LINE}:eq(0) input`).check();
        await contains(".o_l10n_mx_sat_purchase_match").click();
        expect.verifySteps([`match [[1],[11],[21]]`, `documents [["id","=",1]] 0`]);
        expect(MATCH).toHaveCount(1);
        expect(`${MATCH} td:nth-child(2)`).toHaveText("Varilla corrugada");
        expect(`${MATCH} .o_l10n_mx_sat_purchase_suggested`).toHaveCount(0);
        expect(`${MATCH} .o_l10n_mx_sat_purchase_review`).toHaveText("No differences");
        // Matched: checked, and nothing chosen any more
        expect(`${CONCEPT}:eq(0) input`).toBeChecked();
        expect(`${CONCEPT}:eq(0) .o_l10n_mx_sat_purchase_concept_status`).toHaveText(
            "Matched"
        );
        expect(`${LINE}:eq(0) input`).toBeChecked();
        expect(".o_l10n_mx_sat_purchase_match").not.toBeEnabled();
        expect(`${MATCH} td:nth-child(3)`).toHaveText("P00079 · Varilla corrugada");
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_totals > span")).toEqual([
            `CFDI subtotal $ 100.00`,
            `Matched $ 50.00`,
            `Difference $ 50.00`,
        ]);
    });

    test("suggestions come checked and unchecking undoes them", async () => {
        await openDocument();
        await contains(".o_l10n_mx_sat_purchase_suggest").click();
        expect.verifySteps(["suggest", `documents [["id","=",1]] 0`]);
        expect(`${MATCH} .o_l10n_mx_sat_purchase_suggested`).toHaveCount(2);
        expect(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).toBeChecked();
        expect(`${MATCH}:eq(1) .o_l10n_mx_sat_purchase_review`).toHaveText(
            `Unit price of the CFDI $ 10.00 ≠ purchase order $ 9.00`
        );
        expect(".o_l10n_mx_sat_purchase_create").toBeEnabled();

        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).uncheck();
        expect.verifySteps([
            `unmatch {"match_ids":[100]}`,
            `documents [["id","=",1]] 0`,
        ]);
        // Struck through in its place, to apply it back
        expect(MATCH).toHaveCount(2);
        expect(`${MATCH}:eq(0)`).toHaveClass("text-decoration-line-through");
        expect(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).not.toBeChecked();
        expect(`${CONCEPT}:eq(0) input`).not.toBeChecked();
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();

        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).check();
        expect.verifySteps([
            `create {"concept_id":11,"purchase_line_id":21,"quantity":10,"suggested":true}`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(`${MATCH}.text-decoration-line-through`).toHaveCount(0);
        expect(`${MATCH} .o_l10n_mx_sat_purchase_apply:checked`).toHaveCount(2);
        expect(queryAllTexts(`${MATCH} td:nth-child(3)`)).toEqual([
            "P00079 · Varilla corrugada",
            "P00081 · Alambre recocido",
        ]);

        // Removing an unchecked match only hides it
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).uncheck();
        expect.verifySteps([
            `unmatch {"match_ids":[102]}`,
            `documents [["id","=",1]] 0`,
        ]);
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_remove`).click();
        expect.verifySteps([]);
        expect(MATCH).toHaveCount(1);
    });

    test("undo by match, concept or line and edit the quantity", async () => {
        addMatch(11, 21);
        addMatch(12, 22);
        await openDocument();
        expect(`${CONCEPT} input:checked`).toHaveCount(2);
        expect(`${LINE} input:checked`).toHaveCount(2);

        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_quantity`).edit("4");
        expect.verifySteps([
            `write [[100],{"quantity":4}]`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(`${CONCEPT}:eq(0) .o_l10n_mx_sat_purchase_concept_status`).toHaveText(
            "6 pending"
        );
        // A partially matched concept is chosen to match more, not undone
        expect(`${CONCEPT}:eq(0) input`).not.toBeChecked();

        await contains(`${CONCEPT}:eq(1) input`).uncheck();
        expect.verifySteps([
            `unmatch {"concept_ids":[12]}`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(MATCH).toHaveCount(1);

        addMatch(12, 22);
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_remove`).click();
        expect.verifySteps([
            `unmatch {"match_ids":[100]}`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(MATCH).toHaveCount(1);

        await contains(`${LINE}:eq(1) input`).uncheck();
        expect.verifySteps([
            `unmatch {"purchase_line_ids":[22]}`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(MATCH).toHaveCount(0);
    });

    test("units that do not convert are confirmed before matching", async () => {
        await openDocument();
        await contains(`${CONCEPT}:eq(1) input`).check();
        expect(`${LINE}:eq(0) .o_l10n_mx_sat_purchase_uom_conflict`).toHaveCount(1);
        expect(`${LINE}:eq(1) .o_l10n_mx_sat_purchase_uom_conflict`).toHaveCount(0);
        await contains(`${LINE}:eq(0) input`).check();

        await contains(".o_l10n_mx_sat_purchase_match").click();
        expect(".modal").toHaveText(
            /Alambre recocido \(Kilogramo\) with Varilla corrugada \(Units\)/
        );
        await contains(".modal .btn-secondary").click();
        expect.verifySteps([]);
        expect(MATCH).toHaveCount(0);

        await contains(".o_l10n_mx_sat_purchase_match").click();
        await contains(".modal .btn-primary").click();
        expect.verifySteps([`match [[1],[12],[21]]`, `documents [["id","=",1]] 0`]);
        expect(queryAllTexts(`${MATCH} .o_l10n_mx_sat_purchase_review div`)).toEqual([
            "The unit Kilogramo does not convert to Units",
            `Unit price of the CFDI $ 10.00 ≠ purchase order $ 5.00`,
        ]);
    });

    test("the unit warning is only on the lines that can take more", async () => {
        server.lines[1].qty_pending = 0;
        await openDocument();
        await contains(`${CONCEPT}:eq(0) input`).check();
        expect(`${LINE}:eq(1) input`).not.toBeEnabled();
        expect(".o_l10n_mx_sat_purchase_uom_conflict").toHaveCount(0);
        await contains(`${CONCEPT}:eq(1) input`).check();
        expect(`${LINE}:eq(0) .o_l10n_mx_sat_purchase_uom_conflict`).toHaveAttribute(
            "title",
            "Its unit does not convert to the unit of the chosen concepts"
        );
    });

    test("filter by type and by date, and search by date and amount", async () => {
        mockTimeZone(0);
        mockDate("2026-12-07 12:00:00");
        await openDocument();
        await contains(".o_l10n_mx_sat_purchase_filter_invoices").click();
        await contains(".o_l10n_mx_sat_purchase_filter_credit_notes").click();
        await contains(".o_l10n_mx_sat_purchase_filter_invoices").click();
        await contains(".o_l10n_mx_sat_purchase_filter_recent").click();
        expect.verifySteps([
            `documents selectable [["voucher_type","=","I"]] 0`,
            `documents selectable [] 0`,
            `documents selectable [["voucher_type","=","E"]] 0`,
            `documents selectable [["voucher_type","=","E"],` +
                `["issue_date",">=","2026-09-08 00:00:00"]] 0`,
        ]);
        await contains(".o_l10n_mx_sat_purchase_filter_recent").click();
        await contains(".o_l10n_mx_sat_purchase_filter_credit_notes").click();
        await contains(".o_l10n_mx_sat_purchase_filter_not_billed").click();
        expect.verifySteps([
            `documents selectable [["voucher_type","=","E"]] 0`,
            `documents selectable [] 0`,
            `documents [] 0`,
        ]);
        await contains(".o_l10n_mx_sat_purchase_search").edit("12/01/2026");
        await runAllTimers();
        expect.verifySteps([
            `documents ["|","|",["uuid","ilike","12/01/2026"],` +
                `["folio_number","ilike","12/01/2026"],"&",` +
                `["issue_date",">=","2026-12-01 00:00:00"],` +
                `["issue_date","<","2026-12-02 00:00:00"]] 0`,
        ]);
        await contains(".o_l10n_mx_sat_purchase_search").edit("$1,160.50");
        await runAllTimers();
        expect.verifySteps([
            `documents ["|","|",["uuid","ilike","$1,160.50"],` +
                `["folio_number","ilike","$1,160.50"],["total","=",1160.5]] 0`,
        ]);
    });

    test("the bill is created once the CFDI is ready and opened", async () => {
        await openDocument();
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();
        await contains(`${CONCEPT}:eq(0) input`).check();
        await contains(`${LINE}:eq(0) input`).check();
        await contains(".o_l10n_mx_sat_purchase_match").click();
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();
        await contains(`${CONCEPT}:eq(1) input`).check();
        await contains(`${LINE}:eq(1) input`).check();
        await contains(".o_l10n_mx_sat_purchase_match").click();
        expect.verifySteps([
            `match [[1],[11],[21]]`,
            `documents [["id","=",1]] 0`,
            `match [[1],[12],[22]]`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(
            ".o_l10n_mx_sat_purchase_document.active .o_l10n_mx_sat_purchase_status"
        ).toHaveText("Ready");
        await contains(".o_l10n_mx_sat_purchase_create").click();
        expect.verifySteps([`create bill [[1]]`, `documents [["id","=",1]] 0`]);
        expect(".o_form_view .o_field_widget[name=name] input").toHaveValue(
            "BILL/2026/0001"
        );
    });

    test("a billed CFDI cannot be changed", async () => {
        addMatch(11, 21);
        server.documents[0].vendor_bill_id = [7, "BILL/2026/0001"];
        server.documents[0].purchase_match_state = "billed";
        server.matches[0].state = "billed";
        await openScreen({
            l10n_mx_sat_purchase_partner_id: 501,
            l10n_mx_sat_purchase_document_id: 1,
        });
        expect.verifySteps([`documents selectable [] 0`, `documents [["id","=",1]] 0`]);
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();
        expect(".o_l10n_mx_sat_purchase_suggest").not.toBeEnabled();
        expect(`${CONCEPT} input:disabled`).toHaveCount(2);
        expect(`${MATCH} .o_l10n_mx_sat_purchase_quantity`).not.toBeEnabled();
        expect(`${MATCH} .o_l10n_mx_sat_purchase_remove`).not.toBeEnabled();
        // The server sends the lines of the billed matches: the review is done
        expect(`${MATCH} td:nth-child(3)`).toHaveText("P00079 · Varilla corrugada");
        expect(`${MATCH} .o_l10n_mx_sat_purchase_review`).toHaveText("No differences");
    });

    test("a match without its purchase order line claims no review", async () => {
        addMatch(11, 21);
        server.lines = server.lines.slice(1);
        await openDocument();
        expect(`${MATCH} td:nth-child(3)`).toHaveText("Varilla corrugada");
        expect(`${MATCH} .o_l10n_mx_sat_purchase_review`).toHaveText("");
    });

    test("only the last load of the list is shown", async () => {
        await openScreen({l10n_mx_sat_purchase_partner_id: 501});
        expect.verifySteps([`documents selectable [] 0`]);

        // Two clicks on "Show more" before the answer load the page once
        const page = new Deferred();
        server.wait = () => page;
        await contains(".o_l10n_mx_sat_purchase_more").click();
        expect(".o_l10n_mx_sat_purchase_more").not.toBeEnabled();
        await click(".o_l10n_mx_sat_purchase_more");
        await animationFrame();
        expect.verifySteps([`documents selectable [] 20`]);
        page.resolve();
        await animationFrame();
        expect(".o_l10n_mx_sat_purchase_document").toHaveCount(25);
        expect(
            new Set(queryAllTexts(".o_l10n_mx_sat_purchase_document strong")).size
        ).toBe(25);

        // An older search answering last does not replace the newer one
        const old = new Deferred();
        server.wait = (kwargs) =>
            JSON.stringify(kwargs.domain).includes("1003") ? old : null;
        await contains(".o_l10n_mx_sat_purchase_search").edit("A-1003", {
            confirm: false,
        });
        await runAllTimers();
        await contains(".o_l10n_mx_sat_purchase_search").edit("A-1004", {
            confirm: false,
        });
        await runAllTimers();
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_document strong")).toEqual([
            "A-1004",
        ]);
        old.resolve();
        await animationFrame();
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_document strong")).toEqual([
            "A-1004",
        ]);
        expect.verifySteps([
            `documents selectable ["|","|",["uuid","ilike","A-1003"],` +
                `["folio_number","ilike","A-1003"],"&",["series","=ilike","A"],` +
                `["folio_number","=ilike","1003"]] 0`,
            `documents selectable ["|","|",["uuid","ilike","A-1004"],` +
                `["folio_number","ilike","A-1004"],"&",["series","=ilike","A"],` +
                `["folio_number","=ilike","1004"]] 0`,
        ]);
    });

    test("a match undone and matched again leaves no struck row", async () => {
        await openDocument();
        await contains(".o_l10n_mx_sat_purchase_suggest").click();
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).uncheck();
        expect(`${MATCH}.text-decoration-line-through`).toHaveCount(1);
        // Suggested again: the pair is a match again, in its place
        await contains(".o_l10n_mx_sat_purchase_suggest").click();
        expect(MATCH).toHaveCount(2);
        expect(`${MATCH}.text-decoration-line-through`).toHaveCount(0);
        expect(`${MATCH}:eq(0) td:nth-child(2)`).toHaveText(/Varilla corrugada/);

        // Matched again by hand
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).uncheck();
        await contains(`${CONCEPT}:eq(0) input`).check();
        await contains(`${LINE}:eq(0) input`).check();
        await contains(".o_l10n_mx_sat_purchase_match").click();
        expect(MATCH).toHaveCount(2);
        expect(`${MATCH}.text-decoration-line-through`).toHaveCount(0);
        expect.verifySteps([
            "suggest",
            `documents [["id","=",1]] 0`,
            `unmatch {"match_ids":[100]}`,
            `documents [["id","=",1]] 0`,
            "suggest",
            `documents [["id","=",1]] 0`,
            `unmatch {"match_ids":[102]}`,
            `documents [["id","=",1]] 0`,
            `match [[1],[11],[21]]`,
            `documents [["id","=",1]] 0`,
        ]);
    });

    test("a match refused by the server shows the error and what it has", async () => {
        await openDocument();
        onRpc("l10n_mx_sat.document", "action_purchase_match", () => {
            expect.step("match refused");
            throw makeServerError({message: "Nothing left to match"});
        });
        expect.errors(1);
        await contains(`${CONCEPT}:eq(0) input`).check();
        await contains(`${LINE}:eq(0) input`).check();
        await contains(".o_l10n_mx_sat_purchase_match").click();
        await animationFrame();
        expect.verifyErrors(["RPC_ERROR"]);
        expect(".o_error_dialog").toHaveText(/Nothing left to match/);
        expect.verifySteps(["match refused", `documents [["id","=",1]] 0`]);
        expect(MATCH).toHaveCount(0);
        expect(".o_l10n_mx_sat_purchase_match").toBeEnabled();
    });

    test("a quantity refused by the server goes back to its value", async () => {
        addMatch(11, 21);
        await openDocument();
        onRpc("l10n_mx_sat.purchase.match", "write", () => {
            expect.step("write refused");
            throw makeServerError({message: "The quantity exceeds the CFDI"});
        });
        expect.errors(1);
        await contains(`${MATCH} .o_l10n_mx_sat_purchase_quantity`).edit("99");
        await animationFrame();
        expect.verifyErrors(["RPC_ERROR"]);
        expect(".o_error_dialog").toHaveText(/The quantity exceeds the CFDI/);
        expect.verifySteps(["write refused", `documents [["id","=",1]] 0`]);
        expect(`${MATCH} .o_l10n_mx_sat_purchase_quantity`).toHaveValue(10);
        expect(`${CONCEPT}:eq(0) .o_l10n_mx_sat_purchase_concept_status`).toHaveText(
            "Matched"
        );
    });

    test("the vendor and the CFDI are kept in the URL", async () => {
        await openDocument();
        await animationFrame();
        expect(browser.location.href).toMatch(
            /\/odoo\/sat-purchase-reconcile\?partner_id=501&document_id=1$/
        );
    });

    test("the URL has no empty keys", async () => {
        await openScreen({l10n_mx_sat_purchase_partner_id: 501});
        await animationFrame();
        expect.verifySteps([`documents selectable [] 0`]);
        expect(browser.location.href).toMatch(
            /\/odoo\/sat-purchase-reconcile\?partner_id=501$/
        );
    });

    test("the matches are brought into sight after suggesting or matching", async () => {
        patchWithCleanup(Element.prototype, {
            scrollIntoView(options) {
                expect.step(
                    `scroll ${this.className.includes("matches")} ${JSON.stringify(options)}`
                );
            },
        });
        await openDocument();
        await contains(".o_l10n_mx_sat_purchase_suggest").click();
        await animationFrame();
        expect.verifySteps([
            "suggest",
            `documents [["id","=",1]] 0`,
            `scroll true {"block":"nearest"}`,
        ]);
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).uncheck();
        await contains(`${CONCEPT}:eq(0) input`).check();
        await contains(`${LINE}:eq(0) input`).check();
        await contains(".o_l10n_mx_sat_purchase_match").click();
        await animationFrame();
        expect.verifySteps([
            `unmatch {"match_ids":[100]}`,
            `documents [["id","=",1]] 0`,
            `match [[1],[11],[21]]`,
            `documents [["id","=",1]] 0`,
            `scroll true {"block":"nearest"}`,
        ]);
    });

    test("the unit price of a concept shows all its decimals", async () => {
        server.concepts[0].price_unit = 20.4567;
        await openDocument();
        expect(queryAllTexts(`${CONCEPT} td:nth-child(4)`)).toEqual([
            "$ 20.4567",
            "$ 10.00",
        ]);
    });

    test("another CFDI is not opened while the bill is created", async () => {
        addMatch(11, 21);
        addMatch(12, 22);
        await openDocument();
        const reload = new Deferred();
        server.wait = () => (server.billed ? reload : null);
        onRpc("l10n_mx_sat.document", "action_purchase_create_bill", () => {
            server.billed = true;
        });
        await contains(".o_l10n_mx_sat_purchase_create").click();
        // The CFDI reloads: another one cannot be opened meanwhile
        expect(".o_l10n_mx_sat_purchase_document:contains(A-1003)").not.toBeEnabled();
        await click(".o_l10n_mx_sat_purchase_document:contains(A-1003)");
        await animationFrame();
        expect(".o_l10n_mx_sat_purchase_document.active").toHaveText(/A-1001/);
        reload.resolve();
        await animationFrame();
        await animationFrame();
        expect.verifySteps([`create bill [[1]]`, `documents [["id","=",1]] 0`]);
        // The bill is opened
        expect(".o_form_view .o_field_widget[name=name] input").toHaveValue(
            "BILL/2026/0001"
        );
    });

    test("a CFDI the server refuses to bill is not billed and leaves the list", async () => {
        addMatch(11, 21);
        addMatch(12, 22);
        await openDocument();
        onRpc("l10n_mx_sat.document", "action_purchase_create_bill", () => {
            expect.step("refused");
            // The server keeps the status fetched: the CFDI is no longer to bill
            server.documents = server.documents.slice(1);
            return {
                type: "ir.actions.client",
                tag: "display_notification",
                params: {
                    title: "SAT CFDI",
                    message: "The CFDI is cancelled in the SAT.",
                    type: "danger",
                    sticky: true,
                },
            };
        });
        await contains(".o_l10n_mx_sat_purchase_create").click();
        await animationFrame();
        expect.verifySteps([
            "refused",
            `documents [["id","=",1]] 0`,
            `documents selectable [] 0`,
        ]);
        // Only the reason of the server, not the warning of a CFDI not to bill
        expect(".o_notification").toHaveCount(1);
        expect(".o_notification").toHaveText(/The CFDI is cancelled in the SAT./);
        expect(".o_l10n_mx_sat_purchase_document:contains(A-1001)").toHaveCount(0);
    });

    test("a CFDI that cannot be billed is marked and cannot be reconciled", async () => {
        server.documents[0].selectable = false;
        await openDocument();
        const status =
            ".o_l10n_mx_sat_purchase_document.active .o_l10n_mx_sat_purchase_status";
        expect(status).toHaveText("Not billable");
        expect(status).toHaveAttribute("title", /cannot be billed/);
        expect(".o_l10n_mx_sat_purchase_suggest").not.toBeEnabled();
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();
        expect(`${CONCEPT}:eq(0) input`).not.toBeEnabled();
    });

    test("the matches of a CFDI that cannot be billed can be removed", async () => {
        server.documents[0].selectable = false;
        addMatch(11, 21);
        await openDocument();
        expect(".o_l10n_mx_sat_purchase_suggest").not.toBeEnabled();
        expect(`${CONCEPT}:eq(1) input`).not.toBeEnabled();
        expect(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_quantity`).not.toBeEnabled();
        // The match keeps the purchase order line: it can be removed
        expect(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_apply`).toBeEnabled();
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_remove`).click();
        expect.verifySteps([
            `unmatch {"match_ids":[100]}`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(MATCH).toHaveCount(0);
    });

    test("a reload of the page opens the vendor and the CFDI again", async () => {
        redirect("/odoo/sat-purchase-reconcile?partner_id=501&document_id=1");
        await mountWebClient();
        await animationFrame();
        expect.verifySteps([`documents selectable [] 0`, `documents [["id","=",1]] 0`]);
        expect(".o_l10n_mx_sat_purchase_document.active").toHaveText(/A-1001/);
        expect(CONCEPT).toHaveCount(2);
    });

    test("the purchase orders of the lines can be hidden", async () => {
        await openDocument();
        await contains(`${LINE}:eq(1) input`).check();
        await contains(".o_l10n_mx_sat_purchase_order:contains(P00081)").click();
        expect(LINE).toHaveCount(1);
        expect(".o_l10n_mx_sat_purchase_order:contains(P00081)").toHaveAttribute(
            "aria-pressed",
            "false"
        );
        await contains(".o_l10n_mx_sat_purchase_order:contains(P00081)").click();
        expect(LINE).toHaveCount(2);
        // The hidden line is no longer chosen
        expect(`${LINE}:eq(1) input`).not.toBeChecked();
    });

    test("a CFDI of another vendor is not opened", async () => {
        await openScreen({
            l10n_mx_sat_purchase_partner_id: 501,
            l10n_mx_sat_purchase_document_id: 99,
        });
        expect.verifySteps([
            `documents selectable [] 0`,
            `documents [["id","=",99]] 0`,
        ]);
        expect(".o_notification").toHaveText(
            "The CFDI is not one of the CFDIs of this vendor to bill."
        );
        expect(".o_l10n_mx_sat_purchase_concepts").toHaveText(
            /Choose a CFDI of the list/
        );
    });

    test("the whole CFDI is billed against the chosen purchase orders", async () => {
        await openDocument();
        expect(".o_l10n_mx_sat_purchase_full").toHaveText("Whole CFDI against POs");
        expect(".o_l10n_mx_sat_purchase_full_orders").toHaveCount(0);
        await contains(".o_l10n_mx_sat_purchase_full").click();
        expect(".o_l10n_mx_sat_purchase_full").toHaveAttribute("aria-pressed", "true");
        expect(".o_l10n_mx_sat_purchase_full").toHaveText("Match by lines");
        // By lines is off: no concept, line, match nor suggestion
        expect(`${CONCEPT} input:disabled`).toHaveCount(2);
        expect(`${LINE} input:disabled`).toHaveCount(2);
        expect(".o_l10n_mx_sat_purchase_suggest").not.toBeEnabled();
        expect(".o_l10n_mx_sat_purchase_matches").toHaveCount(0);
        expect(".o_l10n_mx_sat_purchase_no_po").toHaveCount(0);
        expect(".o_l10n_mx_sat_purchase_full_summary").toHaveText(
            /Choose one or several/
        );
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();
        await contains(".o_l10n_mx_sat_purchase_full_order:eq(0)").check();
        expect.verifySteps([`set orders [[1],[31]]`, `documents [["id","=",1]] 0`]);
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_full_totals > span")).toEqual([
            "CFDI total $ 116.00",
            "Pending of the orders $ 116.00",
            "Difference $ 0.00",
        ]);
        expect(".o_l10n_mx_sat_purchase_create").toBeEnabled();
        // Back to matching by lines: the orders are dropped
        await contains(".o_l10n_mx_sat_purchase_full").click();
        expect.verifySteps([`set orders [[1],[]]`, `documents [["id","=",1]] 0`]);
        expect(".o_l10n_mx_sat_purchase_full_orders").toHaveCount(0);
        expect(".o_l10n_mx_sat_purchase_matches").toHaveCount(1);
        await contains(".o_l10n_mx_sat_purchase_full").click();
        await contains(".o_l10n_mx_sat_purchase_full_order:eq(1)").check();
        await contains(".o_l10n_mx_sat_purchase_create").click();
        expect.verifySteps([
            `set orders [[1],[32]]`,
            `documents [["id","=",1]] 0`,
            `create bill [[1]]`,
            `documents [["id","=",1]] 0`,
        ]);
    });

    test("a whole CFDI beyond the tolerance is flagged", async () => {
        server.documents[0].purchase_order_ids = [31];
        recompute();
        onRpc("l10n_mx_sat.document", "get_purchase_full_amounts", () => ({
            untaxed: 50,
            total: 58,
            cfdi_total: 116,
            within_tolerance: false,
        }));
        await openDocument();
        // Opened as it was left
        expect(".o_l10n_mx_sat_purchase_full_order:eq(0)").toBeChecked();
        expect(".o_l10n_mx_sat_purchase_full_totals").toHaveText(
            /Beyond the total tolerance/
        );
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();
    });

    test("whole and by lines exclude each other, and a credit note goes by lines", async () => {
        addMatch(11, 21);
        await openDocument();
        expect(".o_l10n_mx_sat_purchase_full").not.toBeEnabled();
        await contains(`${MATCH} .o_l10n_mx_sat_purchase_remove`).click();
        expect(".o_l10n_mx_sat_purchase_full").toBeEnabled();
        await contains(`${CONCEPT}:eq(0) .o_l10n_mx_sat_purchase_no_po`).click();
        expect(".o_l10n_mx_sat_purchase_full").not.toBeEnabled();
        await contains(".o_l10n_mx_sat_purchase_document:contains(A-1002)").click();
        expect(".o_l10n_mx_sat_purchase_full").not.toBeEnabled();
        expect.verifySteps([
            `unmatch {"match_ids":[100]}`,
            `documents [["id","=",1]] 0`,
            "no purchase [[1],[11],true]",
            `documents [["id","=",1]] 0`,
            `documents [["id","=",2]] 0`,
        ]);
    });

    test("a concept is billed without purchase order and matched again", async () => {
        await openDocument();
        const concept = `${CONCEPT}:eq(0)`;
        expect(`${concept} .o_l10n_mx_sat_purchase_no_po`).toHaveText("Add without PO");
        await contains(`${concept} .o_l10n_mx_sat_purchase_no_po`).click();
        expect.verifySteps([
            `no purchase [[1],[11],true]`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(`${concept} .o_l10n_mx_sat_purchase_concept_status`).toHaveText(
            "Without PO"
        );
        expect(`${concept} input`).not.toBeEnabled();
        expect(`${concept} .o_l10n_mx_sat_purchase_no_po`).toHaveText(
            "Match with a PO"
        );
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_totals > span")).toEqual([
            `CFDI subtotal $ 100.00`,
            `Matched $ 50.00`,
            `Difference $ 50.00`,
        ]);
        // The other one matched: ready to bill
        await contains(`${CONCEPT}:eq(1) input`).check();
        await contains(`${LINE}:eq(1) input`).check();
        await contains(".o_l10n_mx_sat_purchase_match").click();
        expect(`${CONCEPT}:eq(1) .o_l10n_mx_sat_purchase_no_po`).toHaveCount(0);
        expect(".o_l10n_mx_sat_purchase_create").toBeEnabled();
        await contains(`${concept} .o_l10n_mx_sat_purchase_no_po`).click();
        expect.verifySteps([
            `match [[1],[12],[22]]`,
            `documents [["id","=",1]] 0`,
            `no purchase [[1],[11],false]`,
            `documents [["id","=",1]] 0`,
        ]);
        expect(".o_l10n_mx_sat_purchase_create").not.toBeEnabled();
    });

    test("the CFDI is linked to an existing bill", async () => {
        await openDocument();
        expect(".o_l10n_mx_sat_purchase_bills").toHaveCount(0);
        await contains(".o_l10n_mx_sat_purchase_bills_toggle").click();
        expect.verifySteps(["bills"]);
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_bill td:nth-child(1)")).toEqual([
            "BILL/2026/0001",
            "Draft Bill",
        ]);
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_bill:eq(0) .badge")).toEqual([
            "Same total",
        ]);
        // The same reference with another total is confirmed too
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_bill:eq(1) .badge")).toEqual([
            "Same reference",
            "Different total",
        ]);
        expect(".o_l10n_mx_sat_purchase_bill:eq(0) td:nth-child(3)").toHaveText(
            "11/28/2026"
        );
        // Closed and opened again
        await contains(".o_l10n_mx_sat_purchase_bills_toggle").click();
        expect(".o_l10n_mx_sat_purchase_bills").toHaveCount(0);
        await contains(".o_l10n_mx_sat_purchase_bills_toggle").click();
        await contains(
            ".o_l10n_mx_sat_purchase_bill:eq(0) .o_l10n_mx_sat_purchase_link_bill"
        ).click();
        expect.verifySteps([
            "bills",
            "link [[1],7] force=false",
            `documents [["id","=",1]] 0`,
        ]);
        expect(".o_form_view .o_field_widget[name=name] input").toHaveValue(
            "BILL/2026/0001"
        );
    });

    test("a bill with another total is linked once confirmed", async () => {
        await openDocument();
        await contains(".o_l10n_mx_sat_purchase_bills_toggle").click();
        await contains(
            ".o_l10n_mx_sat_purchase_bill:eq(1) .o_l10n_mx_sat_purchase_link_bill"
        ).click();
        expect(".modal-body").toHaveText(
            "The total of Draft Bill ($ 90.00) differs from the total of the CFDI ($ 116.00). Link it anyway?"
        );
        await contains(".modal-footer .btn-secondary").click();
        expect.verifySteps(["bills"]);
        expect(".o_l10n_mx_sat_purchase_bills").toHaveCount(1);
        await contains(
            ".o_l10n_mx_sat_purchase_bill:eq(1) .o_l10n_mx_sat_purchase_link_bill"
        ).click();
        await contains(".modal-footer .btn-primary").click();
        expect.verifySteps(["link [[1],8] force=true", `documents [["id","=",1]] 0`]);
    });
});

describe.tags("mobile");
describe("mobile", () => {
    test("on a phone the sections go in tabs and the selection in a panel", async () => {
        await openScreen({l10n_mx_sat_purchase_partner_id: 501});
        expect.verifySteps([`documents selectable [] 0`]);
        expect(queryAllTexts(".o_l10n_mx_sat_purchase_tab")).toEqual([
            "CFDIs",
            "Concepts",
            "PO lines",
            "Summary",
        ]);
        expect(".o_l10n_mx_sat_purchase_tab:disabled").toHaveCount(3);
        expect(".o_l10n_mx_sat_purchase_documents").toBeVisible();
        expect(".o_l10n_mx_sat_purchase_panel").toHaveCount(0);
        await contains(".o_l10n_mx_sat_purchase_document:eq(0)").click();
        expect.verifySteps([`documents [["id","=",1]] 0`]);
        // The CFDI opens on its concepts, with the action of the tab, and
        // the tab counts the concepts done
        expect(".o_l10n_mx_sat_purchase_tab.active").toHaveText("Concepts 0/2");
        expect(".o_l10n_mx_sat_purchase_reconcile h1").toHaveCount(0);
        expect(".o_l10n_mx_sat_purchase_documents").not.toBeVisible();
        expect(".o_l10n_mx_sat_purchase_lines").not.toBeVisible();
        expect(".o_l10n_mx_sat_purchase_suggest").toBeVisible();
        expect(".o_l10n_mx_sat_purchase_full").not.toBeVisible();
        expect(".o_l10n_mx_sat_purchase_bills_toggle").not.toBeVisible();
        expect(".o_l10n_mx_sat_purchase_selection").toHaveText(
            "Concepts: 0 · Lines: 0"
        );
        expect(".o_l10n_mx_sat_purchase_match").not.toBeEnabled();
        await contains(`${CONCEPT}:eq(0) input`).check();
        await contains(".o_l10n_mx_sat_purchase_tab[data-tab=lines]").click();
        expect(".o_l10n_mx_sat_purchase_concepts").not.toBeVisible();
        expect(".o_l10n_mx_sat_purchase_suggest").not.toBeVisible();
        expect(".o_l10n_mx_sat_purchase_full").toBeVisible();
        await contains(`${LINE}:eq(0) input`).check();
        expect(".o_l10n_mx_sat_purchase_selection").toHaveText(
            "Concepts: 1 · Lines: 1"
        );
        await contains(
            ".o_l10n_mx_sat_purchase_panel .o_l10n_mx_sat_purchase_match"
        ).click();
        expect.verifySteps([`match [[1],[11],[21]]`, `documents [["id","=",1]] 0`]);
        // The matches are shown once made
        expect(".o_l10n_mx_sat_purchase_tab.active").toHaveText("Summary");
        expect(".o_l10n_mx_sat_purchase_tab[data-tab=concepts]").toHaveText(
            "Concepts 1/2"
        );
        expect(".o_l10n_mx_sat_purchase_bills_toggle").toBeVisible();
        expect(MATCH).toBeVisible();
        expect(".o_l10n_mx_sat_purchase_panel").toHaveCount(0);
        await contains(".o_l10n_mx_sat_purchase_tab[data-tab=documents]").click();
        expect(".o_l10n_mx_sat_purchase_documents").toBeVisible();
        expect(".o_l10n_mx_sat_purchase_toolbar").not.toBeVisible();
    });

    test("on a phone each action opens the tab it fills", async () => {
        await openDocument();
        await contains(".o_l10n_mx_sat_purchase_suggest").click();
        expect.verifySteps(["suggest", `documents [["id","=",1]] 0`]);
        expect(".o_l10n_mx_sat_purchase_tab.active").toHaveText("Summary");
        expect(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_remove`).toBeVisible();
        await contains(".o_l10n_mx_sat_purchase_bills_toggle").click();
        expect.verifySteps(["bills"]);
        expect(
            ".o_l10n_mx_sat_purchase_bill:eq(0) .o_l10n_mx_sat_purchase_link_bill"
        ).toBeVisible();
        await contains(".o_l10n_mx_sat_purchase_bills_toggle").click();
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_remove`).click();
        await contains(`${MATCH}:eq(0) .o_l10n_mx_sat_purchase_remove`).click();
        expect.verifySteps([
            `unmatch {"match_ids":[100]}`,
            `documents [["id","=",1]] 0`,
            `unmatch {"match_ids":[101]}`,
            `documents [["id","=",1]] 0`,
        ]);
        await contains(".o_l10n_mx_sat_purchase_tab[data-tab=lines]").click();
        await contains(".o_l10n_mx_sat_purchase_full").click();
        // The purchase orders are chosen above the lines, with no selection
        expect(".o_l10n_mx_sat_purchase_tab.active").toHaveText("PO lines");
        expect(".o_l10n_mx_sat_purchase_panel").toHaveCount(0);
        await contains(".o_l10n_mx_sat_purchase_full_order:eq(0)").check();
        expect.verifySteps([`set orders [[1],[31]]`, `documents [["id","=",1]] 0`]);
        await contains(".o_l10n_mx_sat_purchase_tab[data-tab=summary]").click();
        expect(".o_l10n_mx_sat_purchase_full_summary").toBeVisible();
        await contains(".o_l10n_mx_sat_purchase_create").click();
        expect.verifySteps([`create bill [[1]]`, `documents [["id","=",1]] 0`]);
    });
});
