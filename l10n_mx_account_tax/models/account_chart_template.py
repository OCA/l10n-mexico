from odoo import models

from odoo.addons.account.models.chart_template import template

MODULE = "l10n_mx_account_tax"


class AccountChartTemplate(models.AbstractModel):
    _inherit = "account.chart.template"

    @template("mx", "account.account")
    def _get_mx_additional_account_account(self):
        return self._parse_csv("mx", "account.account", module=MODULE)

    @template("mx", "account.tax.group")
    def _get_mx_additional_account_tax_group(self):
        return self._parse_csv("mx", "account.tax.group", module=MODULE)

    @template("mx", "account.tax")
    def _get_mx_additional_account_tax(self):
        return self._parse_csv("mx", "account.tax", module=MODULE)

    def _l10n_mx_account_tax_load_missing(self, company):
        """Create the records of this module that the company doesn't have.

        Taxes with the same name and use are left as they are: reloading the
        chart would rename them to ``[old]``.
        """
        accounts = self._get_mx_additional_account_account()
        to_reconcile = [
            xmlid for xmlid, values in accounts.items() if values.get("reconcile")
        ]
        # Link the accounts of the company that already use the codes
        self._pre_reload_data(
            company, self._get_mx_template_data(), {"account.account": accounts}
        )
        # It drops the value, but the transition accounts of the taxes need it
        for xmlid in to_reconcile:
            accounts[xmlid]["reconcile"] = True
        groups = self._get_mx_additional_account_tax_group()
        taxes = self._get_mx_additional_account_tax()
        existing_names = {
            (tax.name, tax.type_tax_use)
            for tax in self.env["account.tax"]
            .with_context(active_test=False, lang="en_US")
            .search(self.env["account.tax"]._check_company_domain(company))
        }
        self._load_data(
            {
                "account.account": accounts,
                "account.tax.group": {
                    xmlid: values
                    for xmlid, values in groups.items()
                    if not self.ref(xmlid, raise_if_not_found=False)
                },
                "account.tax": {
                    xmlid: values
                    for xmlid, values in taxes.items()
                    if not self.ref(xmlid, raise_if_not_found=False)
                    and (values["name"], values["type_tax_use"]) not in existing_names
                },
            }
        )
