import {registry} from "@web/core/registry";

registry.category("web_tour.tours").add("l10n_mx_sat_purchase_reconcile", {
    steps: () => [
        {
            content: "Choose the vendor",
            trigger: ".o_l10n_mx_sat_purchase_vendor input",
            run: "edit Soluciones Demo",
        },
        {
            trigger: ".o-autocomplete--dropdown-item:contains(Soluciones Demo)",
            run: "click",
        },
        {
            content: "Open its CFDI",
            trigger: ".o_l10n_mx_sat_purchase_document:contains(A-1)",
            run: "click",
        },
        {
            trigger: ".o_l10n_mx_sat_purchase_concept:contains(Service)",
        },
        {
            content: "Suggest the matches",
            trigger: ".o_l10n_mx_sat_purchase_suggest:enabled",
            run: "click",
        },
        {
            trigger:
                ".o_l10n_mx_sat_purchase_match_row:contains(Service) .o_l10n_mx_sat_purchase_suggested",
        },
        {
            content: "Uncheck the suggestion: it is undone",
            trigger:
                ".o_l10n_mx_sat_purchase_match_row:contains(Service) .o_l10n_mx_sat_purchase_apply:enabled",
            run: "click",
        },
        {
            trigger:
                ".o_l10n_mx_sat_purchase_match_row.text-decoration-line-through:contains(Service)",
        },
        {
            trigger: ".o_l10n_mx_sat_purchase_create:disabled",
        },
        {
            content: "Check it again: it is applied back",
            trigger:
                ".o_l10n_mx_sat_purchase_match_row:contains(Service) .o_l10n_mx_sat_purchase_apply:enabled",
            run: "click",
        },
        {
            trigger:
                ".o_l10n_mx_sat_purchase_match_row:not(.text-decoration-line-through):contains(Service)",
        },
        {
            content: "Create the bill",
            trigger: ".o_l10n_mx_sat_purchase_create:enabled",
            run: "click",
        },
        {
            content: "The draft bill is open",
            trigger: ".o_form_view .o_field_widget[name=invoice_line_ids]",
        },
    ],
});

registry.category("web_tour.tours").add("l10n_mx_sat_purchase_reconcile_full", {
    steps: () => [
        {
            trigger: ".o_l10n_mx_sat_purchase_concept:contains(Service)",
        },
        {
            content: "Bill the whole CFDI",
            trigger: ".o_l10n_mx_sat_purchase_full:enabled",
            run: "click",
        },
        {
            content: "against the purchase order",
            trigger: ".o_l10n_mx_sat_purchase_full_order:enabled",
            run: "check",
        },
        {
            content: "Its total is the one of the CFDI",
            trigger: ".o_l10n_mx_sat_purchase_full_totals .text-success",
        },
        {
            content: "Create the bill",
            trigger: ".o_l10n_mx_sat_purchase_create:enabled",
            run: "click",
        },
        {
            content: "The draft bill is open",
            trigger: ".o_form_view .o_field_widget[name=invoice_line_ids]",
        },
    ],
});
