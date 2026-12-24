import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Set the SAT tax type of the taxes that were identified by their name.

    ``l10n_mx_tax_type`` is ``iva`` by default for every Mexican tax. ISR and
    IEPS taxes without their own type were recognized by name when stamping.
    Write that type once in the tax, so that they are sent as before.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    langs = [code for code, _name in env["res.lang"].get_installed()]
    taxes = env["account.tax"].search(
        [
            ("country_id.code", "=", "MX"),
            ("l10n_mx_tax_type", "in", (False, "iva")),
        ]
    )
    for tax in taxes:
        names = " / ".join(tax.with_context(lang=lang).name or "" for lang in langs)
        tax_type = tax._l10n_mx_tax_type_from_name(names)
        if tax.l10n_mx_tax_type != tax_type:
            _logger.info(
                "Tax %s (id %s): SAT tax type changed from %s to %s",
                tax.name,
                tax.id,
                tax.l10n_mx_tax_type,
                tax_type,
            )
            tax.l10n_mx_tax_type = tax_type
