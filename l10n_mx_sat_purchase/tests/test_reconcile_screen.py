# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from odoo.tests import HttpCase, tagged

from odoo.addons.web.tests.test_js import unit_test_error_checker

from .common import PurchaseMatchCommon


@tagged("post_install", "-at_install")
class TestReconcileScreen(PurchaseMatchCommon, HttpCase):
    def test_reconcile_tour(self):
        self.start_tour(
            "/odoo/action-l10n_mx_sat_purchase.action_purchase_reconcile",
            "l10n_mx_sat_purchase_reconcile",
            login="admin",
        )
        bill = self.document.vendor_bill_id
        self.assertEqual(bill.state, "draft")
        self.assertEqual(bill.invoice_line_ids.purchase_line_id, self.order.order_line)

    def test_reconcile_full_tour(self):
        context = self.document.action_open_purchase_reconcile()["context"]
        self.start_tour(
            "/odoo/sat-purchase-reconcile"
            f"?partner_id={context['l10n_mx_sat_purchase_partner_id']}"
            f"&document_id={self.document.id}",
            "l10n_mx_sat_purchase_reconcile_full",
            login="admin",
        )
        self.assertEqual(self.document.purchase_order_ids, self.order)
        bill = self.document.vendor_bill_id
        self.assertEqual(bill.invoice_line_ids.purchase_line_id, self.order.order_line)
        self.assertEqual(bill.amount_total, self.document.total)

    def test_unit_tests(self):
        run_unit_tests(self, "desktop")


def run_unit_tests(case, preset):
    case.browser_js(
        f"/web/tests?headless&loglevel=2&preset={preset}&timeout=15000"
        "&filter=%40l10n_mx_sat_purchase",
        "",
        "",
        login="admin",
        timeout=1800,
        success_signal="[HOOT] Test suite succeeded",
        error_checker=unit_test_error_checker,
    )


LAYOUT_JS = """
(async () => {
    const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const find = async (selector) => {
        for (let i = 0; i < 100 && !document.querySelector(selector); i++) {
            await wait(100);
        }
        return document.querySelector(selector);
    };
    const rect = (el) => el.getBoundingClientRect();
    const inWindow = (el) =>
        rect(el).top >= 0 && Math.round(rect(el).bottom) <= window.innerHeight;
    const errors = [];
    // The actions are in sight, each label in one line; a phone shows each
    // in the tab it applies to
    const checkActions = (names) => {
        for (const name of names) {
            const button = document.querySelector(`.o_l10n_mx_sat_purchase_${name}`);
            const lineHeight = parseFloat(getComputedStyle(button).lineHeight);
            if (!button.offsetParent || !inWindow(button)) {
                errors.push(`the button ${name} is out of sight`);
            } else if (
                rect(button).height >= 2 * lineHeight ||
                button.scrollWidth > button.clientWidth
            ) {
                errors.push(`the label of the button ${name} does not fit`);
            }
        }
    };
    await find(".o_l10n_mx_sat_purchase_line");
    checkActions(
        %(phone)s
            ? ["create", "suggest"]
            : ["create", "suggest", "full", "bills_toggle"]
    );
    // On a phone the header leaves room for the concepts
    const concept = document.querySelector(".o_l10n_mx_sat_purchase_concept");
    if (%(phone)s && rect(concept).top > 300) {
        errors.push(`the first concept starts at ${rect(concept).top}`);
    }
    const breadcrumb = document.querySelector(".o_breadcrumb .active");
    if (!%(phone)s && breadcrumb.scrollWidth > breadcrumb.clientWidth) {
        errors.push("the breadcrumb is cut");
    }
    const concepts = await find(".o_l10n_mx_sat_purchase_concepts");
    const lines = await find(".o_l10n_mx_sat_purchase_lines");
    if (%(side_by_side)s && rect(concepts).top !== rect(lines).top) {
        errors.push("the concepts and the lines are not side by side");
    }
    if (document.documentElement.scrollWidth > window.innerWidth) {
        errors.push("the page scrolls sideways");
    }
    // The content ends in the window: it scrolls inside, to its end; a
    // phone scrolls the page
    const content = document.querySelector(
        ".o_l10n_mx_sat_purchase_reconcile .o_content"
    );
    if (!%(phone)s && !inWindow(content)) {
        errors.push(`the content ends at ${rect(content).bottom}`);
    }
    document.querySelector(".o_l10n_mx_sat_purchase_suggest").click();
    await find(".o_l10n_mx_sat_purchase_match_row");
    await wait(500);
    if (!inWindow(document.querySelector(".o_l10n_mx_sat_purchase_create"))) {
        errors.push("the create button is out of sight after suggesting");
    }
    if (!document.querySelector(".o_l10n_mx_sat_purchase_match_row").offsetParent) {
        errors.push("the matches are out of sight after suggesting");
    }
    if (%(phone)s) {
        checkActions(["bills_toggle"]);
    }
    const removes = [...document.querySelectorAll(".o_l10n_mx_sat_purchase_remove")];
    for (const remove of removes) {
        if (rect(remove).left < 0 || rect(remove).right > window.innerWidth) {
            errors.push(`the remove button ends at ${rect(remove).right}`);
        }
    }
    // Stacked, every row ends with its remove button, aligned to the right
    const misaligned = removes.filter((remove) => {
        const row = remove.closest("tr");
        return (
            getComputedStyle(row).display === "flex" &&
            Math.round(rect(remove).right) !== Math.round(rect(row).right)
        );
    });
    if (
        misaligned.length ||
        new Set(removes.map((remove) => Math.round(rect(remove).right))).size > 1
    ) {
        errors.push("the remove buttons are not aligned");
    }
    if (errors.length) {
        console.error(`Layout: ${errors.join(", ")}`);
    } else {
        console.log("test successful");
    }
})();
"""


class ReconcileLayoutMixin(PurchaseMatchCommon):
    """The screen in Spanish, its longer texts, with a few purchase order
    lines of long names."""

    def _check_layout(self, side_by_side, phone=False):
        self.env["res.lang"]._activate_lang("es_MX")
        self.env.ref("base.user_admin").lang = "es_MX"
        products = [
            self._create_product(f"Varilla corrugada de acero 3/8 pulgada {n}")
            for n in range(3)
        ] + [self._create_product("Clavo")]
        self._create_order(lines=[(product, 100, 98.5) for product in products])
        # A long concept and a short one: two rows of matches to align
        document = self._create_document(
            "AAAAAAAA-0000-0000-0000-0000000000L1",
            concepts=[
                {"description": products[0].name, "quantity": 5, "price_unit": 98.5},
                {"description": "Clavo", "quantity": 100, "price_unit": 98.5},
            ],
            folio="L1",
        )
        action = document.action_open_purchase_reconcile()
        context = action["context"]
        self.browser_js(
            "/odoo/sat-purchase-reconcile"
            f"?partner_id={context['l10n_mx_sat_purchase_partner_id']}"
            f"&document_id={context['l10n_mx_sat_purchase_document_id']}",
            LAYOUT_JS
            % {
                "side_by_side": "true" if side_by_side else "false",
                "phone": "true" if phone else "false",
            },
            login="admin",
        )


@tagged("post_install", "-at_install")
class TestReconcileLayout1440(ReconcileLayoutMixin, HttpCase):
    browser_size = "1440x900"

    def test_layout(self):
        self._check_layout(side_by_side=True)


@tagged("post_install", "-at_install")
class TestReconcileLayout1366(ReconcileLayoutMixin, HttpCase):
    browser_size = "1366x768"

    def test_layout(self):
        self._check_layout(side_by_side=True)


@tagged("post_install", "-at_install")
class TestReconcileLayout1280(ReconcileLayoutMixin, HttpCase):
    browser_size = "1280x800"

    def test_layout(self):
        # The concepts and the lines share a row from 1200 px
        self._check_layout(side_by_side=True)


@tagged("post_install", "-at_install")
class TestReconcileLayout1024(ReconcileLayoutMixin, HttpCase):
    browser_size = "1024x768"

    def test_layout(self):
        # Stacked: suggesting scrolls the content, not the control panel
        self._check_layout(side_by_side=False)


@tagged("post_install", "-at_install")
class TestReconcileLayout375(ReconcileLayoutMixin, HttpCase):
    """A phone: the sections go in tabs."""

    browser_size = "375x667"
    touch_enabled = True

    def test_layout(self):
        self._check_layout(side_by_side=False, phone=True)

    def test_unit_tests(self):
        run_unit_tests(self, "mobile")
