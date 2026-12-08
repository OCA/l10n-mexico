# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

{
    "name": "Mexico - SAT CFDI on Purchase Orders",
    "version": "19.0.1.0.0",
    "category": "Accounting/Localizations",
    "summary": "Reconcile the CFDIs downloaded from the SAT with purchase "
    "orders and bill them",
    "author": "Jarsa, Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/l10n-mexico",
    "license": "AGPL-3",
    "depends": ["purchase", "l10n_mx", "l10n_mx_sat"],
    "data": [
        "security/l10n_mx_sat_purchase_security.xml",
        "security/ir.model.access.csv",
        "views/l10n_mx_sat_purchase_reconcile_views.xml",
        "views/l10n_mx_sat_document_views.xml",
        "views/purchase_order_views.xml",
        "views/res_partner_views.xml",
        "views/res_config_settings_views.xml",
        "wizards/l10n_mx_sat_bill_cancel_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "l10n_mx_sat_purchase/static/src/**/*",
        ],
        "web.assets_unit_tests": [
            "l10n_mx_sat_purchase/static/tests/**/*.test.js",
        ],
        "web.assets_tests": [
            "l10n_mx_sat_purchase/static/tests/tours/**/*",
        ],
    },
    "post_init_hook": "post_init_hook",
    "installable": True,
    "development_status": "Alpha",
    "maintainers": ["alan196"],
}
