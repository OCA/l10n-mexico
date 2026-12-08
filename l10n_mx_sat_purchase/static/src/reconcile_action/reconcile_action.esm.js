import {
    Component,
    onMounted,
    onWillStart,
    useEffect,
    useRef,
    useState,
} from "@odoo/owl";
import {currencies, formatCurrency} from "@web/core/currency";
import {
    deserializeDate,
    deserializeDateTime,
    formatDate,
    parseDate,
    serializeDateTime,
    today,
} from "@web/core/l10n/dates";
import {ConfirmationDialog} from "@web/core/confirmation_dialog/confirmation_dialog";
import {KeepLast} from "@web/core/utils/concurrency";
import {Layout} from "@web/search/layout";
import {RecordSelector} from "@web/core/record_selectors/record_selector";
import {_t} from "@web/core/l10n/translation";
import {formatFloat} from "@web/core/utils/numbers";
import {registry} from "@web/core/registry";
import {standardActionServiceProps} from "@web/webclient/actions/action_service";
import {useDebounced} from "@web/core/utils/timing";
import {useService} from "@web/core/utils/hooks";
import {useSetupAction} from "@web/search/action_hook";

const DOCUMENT_MODEL = "l10n_mx_sat.document";
const MATCH_MODEL = "l10n_mx_sat.purchase.match";
const PAGE_SIZE = 20;
const MATCH_FIELDS = [
    "concept_id",
    "purchase_line_id",
    "quantity",
    "price_unit",
    "price_subtotal",
    "price_mismatch",
    "suggested",
    "state",
];
const DATE_RE = /^\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}$/;
const AMOUNT_RE = /^\$?\s*[\d,]+(\.\d+)?$/;
// Series and folio, separated by a dash or a space: "A-1052", "a 1052"
const FOLIO_RE = /^([^-\s]+)\s*[-\s]\s*(\S+)$/;
const SEARCH_DELAY = 300;

/**
 * Key of the pair (concept, purchase order line) of a match: the server keeps
 * one match per pair.
 */
function getPairKey(match) {
    return `${match.concept_id[0]}_${match.purchase_line_id[0]}`;
}

/**
 * Screen to reconcile the CFDIs of a vendor downloaded from the SAT with its
 * purchase order lines, and bill them. Everything goes through the API of
 * ``l10n_mx_sat.document``; the screen only reads and edits the matches.
 */
export class SatPurchaseReconcile extends Component {
    static template = "l10n_mx_sat_purchase.Reconcile";
    static components = {Layout, RecordSelector};
    static props = {...standardActionServiceProps};
    // Same path as the action: a reload of the page passes the URL in params
    static path = "sat-purchase-reconcile";
    static displayName = _t("Reconcile SAT CFDIs");

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        // On a phone (``ui.isSmall``) the sections go in tabs
        this.ui = useState(useService("ui"));
        const context = this.props.action.context || {};
        // Breadcrumbs restore the local state; a reload of the page, the URL
        const restored = this.props.state || {};
        const params = this.props.action.params || {};
        this.state = useState({
            partnerId:
                restored.partnerId ||
                params.partner_id ||
                context.l10n_mx_sat_purchase_partner_id ||
                false,
            search: "",
            filters: {
                notBilled: true,
                invoices: false,
                creditNotes: false,
                recent: false,
            },
            documents: [],
            documentCount: 0,
            document: null,
            concepts: [],
            lines: [],
            matches: [],
            // Matches the user unchecked: shown struck through, to apply again
            undone: [],
            selectedConceptIds: [],
            selectedLineIds: [],
            hiddenOrderIds: [],
            // Whole CFDI chosen, before its purchase orders are
            fullMode: false,
            fullAmounts: null,
            // Bills to link the CFDI to, while they are shown
            bills: null,
            busy: false,
            loadingDocuments: false,
            loadingDocument: false,
            // Section shown on a phone once a CFDI is open, see ``tabs``
            tab: "concepts",
        });
        // Only the last load of the list and of the CFDI is shown
        this.documentsLoader = new KeepLast();
        this.documentLoader = new KeepLast();
        // Position of each pair of the matches table, so that a match the
        // user unchecks or checks again keeps its row
        this.rowOrder = [];
        this.loadSearch = useDebounced(() => this.loadDocuments(), SEARCH_DELAY);
        this.vendorRef = useRef("vendor");
        this.matchesRef = useRef("matches");
        // Set by showMatches: the matches are revealed once rendered
        this.revealPending = false;
        useEffect(() => {
            if (this.revealPending) {
                this.revealPending = false;
                this.revealMatches();
            }
        });
        useEffect(() => {
            // The selector has no prop to name its input
            this.vendorRef.el
                ?.querySelector("input")
                ?.setAttribute("aria-labelledby", "l10n_mx_sat_purchase_vendor_label");
        });
        useSetupAction({
            getLocalState: () => ({
                partnerId: this.state.partnerId,
                documentId: this.state.document?.id,
            }),
        });
        onWillStart(async () => {
            if (!this.state.partnerId) {
                return;
            }
            await this.loadDocuments();
            const documentId =
                restored.documentId ||
                params.document_id ||
                context.l10n_mx_sat_purchase_document_id;
            if (documentId) {
                await this.loadDocument(documentId);
            }
        });
        onMounted(() => this.updateActionState());
    }

    /**
     * Keep the vendor and the CFDI in the URL, to find them after a reload.
     */
    updateActionState() {
        this.props.updateActionState?.({
            partner_id: this.state.partnerId || undefined,
            document_id: this.state.document?.id,
        });
    }

    // ------------------------------------------------------------------
    // Loading
    // ------------------------------------------------------------------

    get documentDomain() {
        const domain = [];
        const {filters} = this.state;
        if (filters.invoices !== filters.creditNotes) {
            domain.push(["voucher_type", "=", filters.invoices ? "I" : "E"]);
        }
        if (filters.recent) {
            domain.push([
                "issue_date",
                ">=",
                serializeDateTime(today().minus({days: 90})),
            ]);
        }
        return domain.concat(this.searchDomain);
    }

    /**
     * Folio (with or without its series), UUID, issue date or total.
     */
    get searchDomain() {
        const text = this.state.search.trim();
        if (!text) {
            return [];
        }
        const terms = [
            ["uuid", "ilike", text],
            ["folio_number", "ilike", text],
        ];
        const folio = text.match(FOLIO_RE);
        if (folio) {
            terms.push([
                "&",
                ["series", "=ilike", folio[1]],
                ["folio_number", "=ilike", folio[2]],
            ]);
        }
        if (DATE_RE.test(text)) {
            let date = false;
            try {
                date = parseDate(text);
            } catch {
                // Not a date in the format of the user: the other criteria
            }
            if (date) {
                terms.push([
                    "&",
                    ["issue_date", ">=", serializeDateTime(date)],
                    ["issue_date", "<", serializeDateTime(date.plus({days: 1}))],
                ]);
            }
        }
        if (AMOUNT_RE.test(text)) {
            terms.push(["total", "=", parseFloat(text.replace(/[$,\s]/g, ""))]);
        }
        const domain = new Array(terms.length - 1).fill("|");
        for (const term of terms) {
            if (term[0] === "&") {
                domain.push(...term);
            } else {
                domain.push(term);
            }
        }
        return domain;
    }

    async loadDocuments(append = false) {
        this.state.loadingDocuments = true;
        let result = null;
        try {
            result = await this.documentsLoader.add(
                this.orm.call(
                    DOCUMENT_MODEL,
                    "get_purchase_documents",
                    [this.state.partnerId],
                    {
                        domain: this.documentDomain,
                        // Not billed: the ones that can still be billed
                        selectable: this.state.filters.notBilled,
                        limit: PAGE_SIZE,
                        offset: append ? this.state.documents.length : 0,
                    }
                )
            );
        } finally {
            // Only the last load settles
            this.state.loadingDocuments = false;
        }
        this.state.documents = append
            ? this.state.documents.concat(result.records)
            : result.records;
        this.state.documentCount = result.length;
    }

    /**
     * Load the CFDI ``documentId`` with its concepts, the purchase order
     * lines it can take and its matches.
     */
    async loadDocument(documentId) {
        this.state.loadingDocument = true;
        let data = null;
        try {
            data = await this.documentLoader.add(this.fetchDocument(documentId));
        } finally {
            // Only the last load settles
            this.state.loadingDocument = false;
        }
        this.applyDocument(data);
    }

    /**
     * Show the CFDI read by ``fetchDocument``, or warn it cannot be opened.
     */
    applyDocument(data, {warn = true} = {}) {
        if (!data) {
            this.state.document = null;
            this.updateActionState();
            if (!warn) {
                return;
            }
            this.notification.add(
                _t("The CFDI is not one of the CFDIs of this vendor to bill."),
                {type: "warning"}
            );
            return;
        }
        const {document, concepts, lines, matches, fullAmounts} = data;
        if (this.state.document?.id !== document.id) {
            this.rowOrder = [];
            Object.assign(this.state, {
                undone: [],
                selectedConceptIds: [],
                selectedLineIds: [],
                hiddenOrderIds: [],
                fullMode: false,
                bills: null,
            });
        }
        const pairs = new Set(matches.map(getPairKey));
        for (const key of pairs) {
            if (!this.rowOrder.includes(key)) {
                this.rowOrder.push(key);
            }
        }
        Object.assign(this.state, {
            document,
            concepts,
            lines,
            matches,
            fullAmounts,
            // A pair matched again, by hand or by a suggestion, is no longer undone
            undone: this.state.undone.filter((match) => !pairs.has(getPairKey(match))),
        });
        this.updateActionState();
        // Keep the state of the CFDI in the list up to date
        const index = this.state.documents.findIndex((doc) => doc.id === document.id);
        if (index >= 0) {
            this.state.documents[index] = document;
        }
        const conceptIds = concepts.map((concept) => concept.id);
        const lineIds = lines.map((line) => line.id);
        this.state.selectedConceptIds = this.state.selectedConceptIds.filter((id) =>
            conceptIds.includes(id)
        );
        this.state.selectedLineIds = this.state.selectedLineIds.filter((id) =>
            lineIds.includes(id)
        );
    }

    /**
     * Read the CFDI ``documentId`` with its concepts, the purchase order lines
     * it can take and its matches, or nothing when it is not a CFDI to bill of
     * the vendor.
     */
    async fetchDocument(documentId) {
        const {records} = await this.orm.call(
            DOCUMENT_MODEL,
            "get_purchase_documents",
            [this.state.partnerId],
            {domain: [["id", "=", documentId]], limit: 1}
        );
        if (!records.length) {
            return null;
        }
        const ids = [documentId];
        // The concepts first: the server reads them from the XML the first time
        const concepts = await this.orm.call(DOCUMENT_MODEL, "get_purchase_concepts", [
            ids,
        ]);
        const [lines, matches, fullAmounts] = await Promise.all([
            this.orm.call(DOCUMENT_MODEL, "get_purchase_lines", [ids]),
            this.orm.searchRead(
                MATCH_MODEL,
                [["document_id", "=", documentId]],
                MATCH_FIELDS
            ),
            records[0].purchase_order_ids.length
                ? this.orm.call(DOCUMENT_MODEL, "get_purchase_full_amounts", [ids])
                : null,
        ]);
        return {document: records[0], concepts, lines, matches, fullAmounts};
    }

    /**
     * Run ``callback`` once at a time, then reload the CFDI: the server may
     * have refused the change, and the screen shows what it has.
     */
    async run(callback, reloadOptions = {}) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            return await callback();
        } finally {
            try {
                await this.reloadDocument(reloadOptions);
            } finally {
                this.state.busy = false;
            }
        }
    }

    /**
     * Read the open CFDI again, out of the loads of ``loadDocument``: the
     * screen is busy meanwhile, so no other CFDI is opened, and the answer is
     * shown only if the CFDI is still open (the vendor may change).
     */
    async reloadDocument(options = {}) {
        const documentId = this.state.document?.id;
        if (!documentId) {
            return;
        }
        const data = await this.fetchDocument(documentId);
        if (this.state.document?.id === documentId) {
            this.applyDocument(data, options);
        }
    }

    /**
     * An action or a load of the CFDI is running: its values may change.
     */
    get isBusy() {
        return this.state.busy || this.state.loadingDocument;
    }

    // ------------------------------------------------------------------
    // Vendor and CFDIs
    // ------------------------------------------------------------------

    get partnerDomain() {
        return [["vat", "!=", false]];
    }

    async onPartnerChange(partnerId) {
        // Drop the loads of the CFDI of the previous vendor still running
        this.documentLoader.add(Promise.resolve());
        Object.assign(this.state, {
            partnerId,
            document: null,
            documents: [],
            documentCount: 0,
            concepts: [],
            lines: [],
            matches: [],
            undone: [],
            loadingDocument: false,
        });
        this.updateActionState();
        if (partnerId) {
            await this.loadDocuments();
        } else {
            this.documentsLoader.add(Promise.resolve());
            this.state.loadingDocuments = false;
        }
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
        this.loadSearch();
    }

    async toggleFilter(name) {
        this.state.filters[name] = !this.state.filters[name];
        await this.loadDocuments();
    }

    async selectDocument(document) {
        if (this.state.busy) {
            return;
        }
        await this.loadDocument(document.id);
        if (this.state.document) {
            this.state.tab = "concepts";
        }
    }

    // ------------------------------------------------------------------
    // Phone: one section at a time, in tabs
    // ------------------------------------------------------------------

    get isSmall() {
        return this.ui.isSmall;
    }

    get tabs() {
        const noDocument = !this.state.document;
        return [
            {name: "documents", label: _t("CFDIs"), disabled: false},
            {
                name: "concepts",
                label: noDocument
                    ? _t("Concepts")
                    : `${_t("Concepts")} ${this.conceptsCount}`,
                disabled: noDocument,
            },
            {name: "lines", label: _t("PO lines"), disabled: noDocument},
            {name: "summary", label: _t("Summary"), disabled: noDocument},
        ];
    }

    /**
     * Classes of the section of ``tab``: on a phone, only the one of the tab
     * chosen is shown (the CFDIs while none is open).
     */
    getTabClass(tab) {
        return this.isSmall && tab !== this.currentTab ? "d-none" : "";
    }

    get currentTab() {
        return this.state.document ? this.state.tab : "documents";
    }

    setTab(tab) {
        this.state.tab = tab;
    }

    /**
     * Concepts done (matched, billed or without purchase order) of the total.
     */
    get conceptsCount() {
        const concepts = this.state.concepts;
        const done = concepts.filter(
            (concept) => this.isConceptDone(concept) || concept.no_purchase
        );
        return `${done.length}/${concepts.length}`;
    }

    get selectionLabel() {
        return _t("Concepts: %(concepts)s · Lines: %(lines)s", {
            concepts: this.state.selectedConceptIds.length,
            lines: this.state.selectedLineIds.length,
        });
    }

    // ------------------------------------------------------------------
    // Values shown
    // ------------------------------------------------------------------

    get isEditable() {
        return this.canUnmatch && this.state.document.selectable;
    }

    /**
     * The matches of a CFDI not billed can be removed, even when it cannot be
     * billed: they would keep the purchase order lines.
     */
    get canUnmatch() {
        const document = this.state.document;
        return Boolean(document) && !document.vendor_bill_id;
    }

    /**
     * The CFDI is billed whole against purchase orders, not by lines.
     */
    get isFullMode() {
        const document = this.state.document;
        return (
            Boolean(document) &&
            (this.state.fullMode || document.purchase_order_ids.length > 0)
        );
    }

    /**
     * Whole and by lines exclude each other: the whole CFDI only without
     * matches nor concepts without purchase order. Not for a credit note.
     */
    get canToggleFull() {
        if (!this.isEditable || this.isBusy) {
            return false;
        }
        return (
            this.isFullMode ||
            (!this.isCreditNote &&
                !this.state.matches.length &&
                !this.state.concepts.some((concept) => concept.no_purchase))
        );
    }

    get fullLabel() {
        return this.isFullMode ? _t("Match by lines") : _t("Whole CFDI against POs");
    }

    isOrderChosen(order) {
        return this.state.document.purchase_order_ids.includes(order.id);
    }

    get fullSummary() {
        const amounts = this.state.fullAmounts;
        if (!amounts) {
            return null;
        }
        return {
            cfdi: this.formatAmount(amounts.cfdi_total),
            orders: this.formatAmount(amounts.total),
            difference: this.formatAmount(amounts.cfdi_total - amounts.total),
            withinTolerance: amounts.within_tolerance,
        };
    }

    /**
     * A concept can be billed without purchase order while it has no
     * matches, and matched again.
     */
    canToggleNoPurchase(concept) {
        return (
            this.isEditable &&
            !this.isFullMode &&
            (concept.no_purchase || concept.qty_matched <= 0)
        );
    }

    getBillDate(bill) {
        return bill.invoice_date ? formatDate(deserializeDate(bill.invoice_date)) : "";
    }

    /**
     * How ``bill`` matches the CFDI: its reference, and its total, which
     * decides whether linking it is confirmed.
     */
    getBillMatches(bill) {
        const matches = [];
        if (bill.same_ref) {
            matches.push({label: _t("Same reference"), className: "text-bg-success"});
        }
        matches.push(
            bill.within_tolerance
                ? {label: _t("Same total"), className: "text-bg-success"}
                : {label: _t("Different total"), className: "text-bg-warning"}
        );
        return matches;
    }

    get isCreditNote() {
        return this.state.document?.voucher_type === "E";
    }

    getFolio(document) {
        return (
            [document.series, document.folio_number].filter(Boolean).join("-") ||
            document.uuid.slice(0, 8)
        );
    }

    getDate(document) {
        return document.issue_date
            ? formatDate(deserializeDateTime(document.issue_date))
            : "";
    }

    /**
     * Amount with the symbol of the currency ``code``, as the monetary fields.
     */
    formatAmount(value, code = this.state.document?.currency_code, options = {}) {
        const currencyId = Object.keys(currencies).find(
            (id) => currencies[id].name === code
        );
        if (currencyId) {
            return formatCurrency(value, Number(currencyId), options);
        }
        const amount = formatFloat(value, {digits: [16, 2], ...options});
        return `${amount} ${code || ""}`.trim();
    }

    /**
     * Unit price of the CFDI with all its decimals (up to 6), at least 2.
     */
    formatPrice(value) {
        return this.formatAmount(value, undefined, {digits: [16, 6], minDigits: 2});
    }

    formatQuantity(value) {
        return formatFloat(value, {digits: [16, 6], trailingZeros: false});
    }

    get countLabel() {
        return _t("%(shown)s of %(total)s · newest first", {
            shown: this.state.documents.length,
            total: this.state.documentCount,
        });
    }

    get moreLabel() {
        const left = this.state.documentCount - this.state.documents.length;
        return _t("Show %s more", Math.min(PAGE_SIZE, left));
    }

    getDocumentDetail(document) {
        return _t("%(date)s · Type %(type)s", {
            date: this.getDate(document),
            type: document.voucher_type,
        });
    }

    get conceptsTitle() {
        return this.state.document
            ? _t("Concepts of the CFDI %s", this.getFolio(this.state.document))
            : _t("Concepts of the CFDI");
    }

    get documentSummary() {
        return _t("%(date)s · Total %(total)s", {
            date: this.getDate(this.state.document),
            total: this.formatAmount(this.state.document.total),
        });
    }

    get matchesTitle() {
        const folio = this.getFolio(this.state.document);
        return this.isCreditNote
            ? _t("Matches of %s → draft credit note", folio)
            : _t("Matches of %s → draft bill", folio);
    }

    getLinePending(line) {
        return _t("%(pending)s of %(available)s %(uom)s", {
            pending: this.formatQuantity(line.qty_pending),
            available: this.formatQuantity(line.qty_available),
            uom: line.product_uom_id[1],
        });
    }

    getStatus(document) {
        if (!document.vendor_bill_id && !document.selectable) {
            return {
                label: _t("Not billable"),
                className: "text-bg-danger",
                title: _t(
                    "This CFDI cannot be billed, e.g. its fiscal folio is already in another bill."
                ),
            };
        }
        return {
            unmatched: {label: _t("Not matched"), className: "text-bg-light"},
            partial: {label: _t("Partial"), className: "text-bg-warning"},
            ready: {label: _t("Ready"), className: "text-bg-success"},
            billed: {label: _t("Billed"), className: "text-bg-info"},
        }[document.purchase_match_state];
    }

    get createLabel() {
        const folio = this.getFolio(this.state.document);
        return this.isCreditNote
            ? _t("Create credit note of %s", folio)
            : _t("Create bill of %s", folio);
    }

    get canCreate() {
        return (
            this.isEditable &&
            this.state.document.purchase_match_state === "ready" &&
            (!this.isFullMode || Boolean(this.state.fullAmounts?.within_tolerance)) &&
            !this.isBusy
        );
    }

    get linesTitle() {
        return this.isCreditNote
            ? _t("Billed purchase order lines (credit note)")
            : _t("Purchase order lines to bill");
    }

    isConceptDone(concept) {
        return ["matched", "billed"].includes(concept.match_state);
    }

    isLineDone(line) {
        return line.qty_matched > 0 && line.qty_pending <= 0;
    }

    getConceptStatus(concept) {
        if (concept.no_purchase) {
            return {label: _t("Without PO"), className: "text-info"};
        }
        if (this.isConceptDone(concept)) {
            return {label: _t("Matched"), className: "text-success"};
        }
        if (concept.match_state === "partial") {
            return {
                label: _t("%s pending", this.formatQuantity(concept.qty_pending)),
                className: "text-warning-emphasis",
            };
        }
        return {label: _t("Pending"), className: "text-muted"};
    }

    getConceptDetail(concept) {
        return [concept.no_identificacion, concept.unit_name || concept.unit_code]
            .filter(Boolean)
            .join(" · ");
    }

    getConceptLabel(concept) {
        return this.isConceptDone(concept)
            ? _t("Undo the matches of %s", concept.description)
            : _t("Choose %s", concept.description);
    }

    getLineLabel(line) {
        return this.isLineDone(line)
            ? _t("Undo the matches of %s", line.name)
            : _t("Choose %s", line.name);
    }

    get orders() {
        const orders = new Map();
        for (const line of this.state.lines) {
            orders.set(line.order_id[0], line.order_id[1]);
        }
        return [...orders].map(([id, name]) => ({
            id,
            name,
            shown: !this.state.hiddenOrderIds.includes(id),
        }));
    }

    get visibleLines() {
        return this.state.lines.filter(
            (line) => !this.state.hiddenOrderIds.includes(line.order_id[0])
        );
    }

    toggleOrder(orderId) {
        const hidden = this.state.hiddenOrderIds;
        this.state.hiddenOrderIds = hidden.includes(orderId)
            ? hidden.filter((id) => id !== orderId)
            : hidden.concat(orderId);
        this.state.selectedLineIds = this.state.selectedLineIds.filter((id) =>
            this.visibleLines.some((line) => line.id === id)
        );
    }

    /**
     * The SAT unit of ``concept`` does not convert to the unit of ``line``.
     */
    hasUomConflict(concept, line) {
        return Boolean(line?.uom_conflict_concept_ids.includes(concept.id));
    }

    /**
     * ``line`` can take more of the CFDI and its unit does not convert to the
     * unit of one of the chosen concepts.
     */
    hasChosenUomConflict(line) {
        return (
            line.qty_pending > 0 &&
            this.state.selectedConceptIds.some((id) =>
                line.uom_conflict_concept_ids.includes(id)
            )
        );
    }

    get uomConflictLabel() {
        return _t("Its unit does not convert to the unit of the chosen concepts");
    }

    getLine(lineId) {
        return this.state.lines.find((line) => line.id === lineId);
    }

    getConcept(conceptId) {
        return this.state.concepts.find((concept) => concept.id === conceptId);
    }

    get matchRows() {
        const rows = this.state.matches.map((match) => ({...match, applied: true}));
        for (const match of this.state.undone) {
            rows.push({...match, applied: false});
        }
        const position = (row) => this.rowOrder.indexOf(getPairKey(row));
        rows.sort((a, b) => position(a) - position(b));
        return rows.map((row) => {
            const concept = this.getConcept(row.concept_id[0]);
            const line = this.getLine(row.purchase_line_id[0]);
            return {
                ...row,
                key: getPairKey(row),
                concept,
                line,
                lineLabel: line
                    ? `${line.order_id[1]} · ${line.name}`
                    : row.purchase_line_id[1],
                editable: this.isEditable && row.applied && row.state === "draft",
                review: this.getReview(row, concept, line),
            };
        });
    }

    /**
     * What to check of a match: units that do not convert and a unit price
     * of the CFDI different from the one of the purchase order line.
     */
    getReview(match, concept, line) {
        if (!concept || !line) {
            // Nothing to compare with: better nothing than "No differences"
            return {labels: [], className: ""};
        }
        const warnings = [];
        if (this.hasUomConflict(concept, line)) {
            warnings.push(
                _t("The unit %(cfdi)s does not convert to %(order)s", {
                    cfdi: concept.unit_name || concept.unit_code,
                    order: line.product_uom_id[1],
                })
            );
        }
        if (match.price_mismatch) {
            warnings.push(
                _t("Unit price of the CFDI %(cfdi)s ≠ purchase order %(order)s", {
                    cfdi: this.formatAmount(match.price_unit),
                    order: this.formatAmount(line.price_unit),
                })
            );
        }
        return warnings.length
            ? {labels: warnings, className: "text-warning-emphasis"}
            : {labels: [_t("No differences")], className: "text-success"};
    }

    get totals() {
        const cfdi = this.state.concepts.reduce(
            (total, concept) => total + concept.amount - concept.discount_amount,
            0
        );
        const matched = this.state.matches.reduce(
            (total, match) => total + match.price_subtotal,
            this.state.concepts
                .filter((concept) => concept.no_purchase)
                .reduce(
                    (total, concept) =>
                        total + concept.amount - concept.discount_amount,
                    0
                )
        );
        const difference = cfdi - matched;
        return {cfdi, matched, difference, balanced: Math.abs(difference) < 0.005};
    }

    get canMatch() {
        return (
            this.isEditable &&
            !this.isBusy &&
            !this.isFullMode &&
            this.state.selectedConceptIds.length > 0 &&
            this.state.selectedLineIds.length > 0
        );
    }

    // ------------------------------------------------------------------
    // Reconciliation
    // ------------------------------------------------------------------

    callDocument(method, args = [], kwargs = {}) {
        return this.orm.call(
            DOCUMENT_MODEL,
            method,
            [[this.state.document.id], ...args],
            kwargs
        );
    }

    /**
     * Select a concept to match, or undo the matches of a matched concept.
     */
    async toggleConcept(concept) {
        if (this.isConceptDone(concept)) {
            await this.run(() =>
                this.callDocument("action_purchase_unmatch", [], {
                    concept_ids: [concept.id],
                })
            );
            return;
        }
        const selected = this.state.selectedConceptIds;
        this.state.selectedConceptIds = selected.includes(concept.id)
            ? selected.filter((id) => id !== concept.id)
            : selected.concat(concept.id);
    }

    /**
     * Select a purchase order line to match, or undo the matches of the CFDI
     * on a line it takes entirely.
     */
    async toggleLine(line) {
        if (this.isLineDone(line)) {
            await this.run(() =>
                this.callDocument("action_purchase_unmatch", [], {
                    purchase_line_ids: [line.id],
                })
            );
            return;
        }
        const selected = this.state.selectedLineIds;
        this.state.selectedLineIds = selected.includes(line.id)
            ? selected.filter((id) => id !== line.id)
            : selected.concat(line.id);
    }

    /**
     * Ask before matching concepts with lines whose units do not convert.
     */
    confirmUomConflicts(concepts, lines) {
        const conflicts = [];
        for (const concept of concepts) {
            for (const line of lines) {
                if (this.hasUomConflict(concept, line)) {
                    conflicts.push(
                        _t("%(concept)s (%(cfdi)s) with %(line)s (%(order)s)", {
                            concept: concept.description,
                            cfdi: concept.unit_name || concept.unit_code,
                            line: line.name,
                            order: line.product_uom_id[1],
                        })
                    );
                }
            }
        }
        if (!conflicts.length) {
            return Promise.resolve(true);
        }
        return new Promise((resolve) => {
            this.dialog.add(
                ConfirmationDialog,
                {
                    title: _t("Units that do not convert"),
                    body: _t(
                        "The unit of the CFDI does not convert to the unit of the purchase order line: %s. The bill will take the quantity and the price of the CFDI in the unit of the purchase order line. Match anyway?",
                        conflicts.join("; ")
                    ),
                    confirmLabel: _t("Match"),
                    confirm: () => resolve(true),
                    cancel: () => resolve(false),
                },
                {onClose: () => resolve(false)}
            );
        });
    }

    async match() {
        if (!this.canMatch) {
            return;
        }
        const {selectedConceptIds, selectedLineIds} = this.state;
        const confirmed = await this.confirmUomConflicts(
            selectedConceptIds.map((id) => this.getConcept(id)),
            selectedLineIds.map((id) => this.getLine(id))
        );
        if (!confirmed) {
            return;
        }
        await this.run(async () => {
            await this.callDocument("action_purchase_match", [
                selectedConceptIds,
                selectedLineIds,
            ]);
            this.state.selectedConceptIds = [];
            this.state.selectedLineIds = [];
        });
        this.showMatches();
    }

    /**
     * Bring the matches into sight after adding some: on narrow screens they
     * are below the concepts and the lines. "nearest" leaves them in place
     * when they are in sight, and shows their first rows otherwise.
     */
    revealMatches() {
        this.matchesRef.el?.scrollIntoView({block: "nearest"});
    }

    /**
     * Reveal the matches once the CFDI reloaded is rendered.
     */
    showMatches() {
        this.state.tab = "summary";
        this.revealPending = true;
        this.render();
    }

    async suggest() {
        await this.run(async () => {
            const matchIds = await this.callDocument("action_purchase_suggest");
            if (!matchIds.length) {
                this.notification.add(
                    _t("No purchase order line was found for the pending concepts."),
                    {type: "info"}
                );
            }
        });
        this.showMatches();
    }

    /**
     * Unchecking a match undoes it, and checking it again applies it back.
     */
    async toggleApply(row) {
        if (row.applied) {
            await this.run(async () => {
                await this.callDocument("action_purchase_unmatch", [], {
                    match_ids: [row.id],
                });
                // Moved at once: a pair is never applied and undone together
                const {matches} = this.state;
                this.state.undone.push(matches.find((match) => match.id === row.id));
                this.state.matches = matches.filter((match) => match.id !== row.id);
            });
            return;
        }
        await this.run(async () => {
            await this.orm.create(MATCH_MODEL, [
                {
                    concept_id: row.concept_id[0],
                    purchase_line_id: row.purchase_line_id[0],
                    quantity: row.quantity,
                    suggested: row.suggested,
                },
            ]);
            this.state.undone = this.state.undone.filter(
                (match) => match.id !== row.id
            );
        });
    }

    async removeMatch(row) {
        if (!row.applied) {
            this.state.undone = this.state.undone.filter(
                (match) => match.id !== row.id
            );
            return;
        }
        await this.run(() =>
            this.callDocument("action_purchase_unmatch", [], {match_ids: [row.id]})
        );
    }

    async setQuantity(row, ev) {
        const quantity = parseFloat(ev.target.value);
        if (Number.isNaN(quantity) || quantity === row.quantity) {
            ev.target.value = row.quantity;
            return;
        }
        try {
            await this.run(() => this.orm.write(MATCH_MODEL, [row.id], {quantity}));
        } finally {
            // The server may refuse the quantity: show the one it has
            const match = this.state.matches.find((m) => m.id === row.id);
            ev.target.value = match ? match.quantity : row.quantity;
        }
    }

    async createBill() {
        if (!this.canCreate) {
            return;
        }
        await this.bill("action_purchase_create_bill");
    }

    /**
     * Bill the CFDI with ``method`` and open the bill. The server may refuse
     * to bill the CFDI and tell why (e.g. it is cancelled in the SAT): no
     * other warning, and the list is updated.
     */
    async bill(method, args = [], kwargs = {}) {
        const reload = {warn: true};
        const action = await this.run(async () => {
            const result = await this.callDocument(method, args, kwargs);
            reload.warn = result?.tag !== "display_notification";
            return result;
        }, reload);
        if (action) {
            await this.action.doAction(action);
        }
        if (!reload.warn) {
            await this.loadDocuments();
        }
    }

    // ------------------------------------------------------------------
    // Whole CFDI, concepts without purchase order and existing bills
    // ------------------------------------------------------------------

    async toggleFullMode() {
        if (!this.canToggleFull) {
            return;
        }
        if (!this.isFullMode) {
            this.state.fullMode = true;
            // The purchase orders are chosen above the lines
            this.state.tab = "lines";
            return;
        }
        this.state.fullMode = false;
        if (this.state.document.purchase_order_ids.length) {
            await this.run(() => this.callDocument("action_purchase_set_orders", [[]]));
        }
    }

    async toggleFullOrder(order) {
        const chosen = this.state.document.purchase_order_ids;
        const orderIds = chosen.includes(order.id)
            ? chosen.filter((id) => id !== order.id)
            : chosen.concat(order.id);
        await this.run(() =>
            this.callDocument("action_purchase_set_orders", [orderIds])
        );
    }

    async toggleNoPurchase(concept) {
        await this.run(() =>
            this.callDocument("action_purchase_set_no_purchase", [
                [concept.id],
                !concept.no_purchase,
            ])
        );
    }

    async toggleBills() {
        if (this.state.bills) {
            this.state.bills = null;
            return;
        }
        this.state.bills = await this.callDocument("get_purchase_bills");
        this.state.tab = "summary";
    }

    /**
     * Link the CFDI to ``bill``, after confirming it when its total differs.
     */
    async linkBill(bill) {
        const force = !bill.within_tolerance;
        if (force) {
            const confirmed = await new Promise((resolve) => {
                this.dialog.add(
                    ConfirmationDialog,
                    {
                        title: _t("Different total"),
                        body: _t(
                            "The total of %(bill)s (%(total)s) differs from the total of the CFDI (%(cfdi)s). Link it anyway?",
                            {
                                bill: bill.display_name,
                                total: this.formatAmount(bill.amount_total),
                                cfdi: this.formatAmount(this.state.document.total),
                            }
                        ),
                        confirmLabel: _t("Link"),
                        confirm: () => resolve(true),
                        cancel: () => resolve(false),
                    },
                    {onClose: () => resolve(false)}
                );
            });
            if (!confirmed) {
                return;
            }
        }
        this.state.bills = null;
        await this.bill("action_purchase_link_bill", [bill.id], {force});
    }
}

registry
    .category("actions")
    .add("l10n_mx_sat_purchase.reconcile", SatPurchaseReconcile);
