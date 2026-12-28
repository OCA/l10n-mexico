from . import models


def post_init_hook(env):
    """Add the taxes to the companies that already have the Mexican chart."""
    companies = env["res.company"].search(
        [("chart_template", "=", "mx"), ("parent_id", "=", False)]
    )
    for company in companies:
        env["account.chart.template"].with_company(
            company
        )._l10n_mx_account_tax_load_missing(company)
