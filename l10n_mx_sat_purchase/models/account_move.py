# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from odoo import api, fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    # Searched to know whether a bill has a SAT CFDI: the search bypasses the
    # record rules, a buyer may not read every CFDI linked to a bill.
    l10n_mx_sat_document_ids = fields.One2many(
        comodel_name="l10n_mx_sat.document",
        inverse_name="vendor_bill_id",
        string="SAT CFDIs",
        bypass_search_access=True,
    )

    @api.model
    def _l10n_mx_sat_get_to_link_domain(self, move_type):
        """Domain of the vendor bills (or credit notes) of ``move_type`` that a
        SAT CFDI can still be linked to."""
        return [
            ("move_type", "=", move_type),
            ("state", "!=", "cancel"),
            ("l10n_mx_sat_document_ids", "=", False),
        ]

    def _l10n_mx_sat_get_linked_documents(self):
        # sudo: who cancels or removes a bill may not read the SAT CFDIs; the
        # cancellation checks, releases and notes them
        return (
            self.env["l10n_mx_sat.document"]
            .sudo()
            .search([("vendor_bill_id", "in", self.ids)])
        )

    def button_cancel(self):
        """Ask before cancelling a bill whose SAT CFDI is still valid, then
        unlink the CFDI so it can be billed again."""
        # Before checking the SAT with the FIEL of the company
        self.check_access("write")
        documents = self._l10n_mx_sat_get_linked_documents()
        # Confirmed in the wizard: the CFDIs of these bills it could not check
        unchecked = documents & documents.browse(
            self.env.context.get("l10n_mx_sat_unchecked_ids", [])
        )
        if documents and not self.env.context.get("l10n_mx_sat_cancel_confirmed"):
            unchecked = documents._check_sat_status()
            valid = documents.filtered(lambda d: d.sat_status != "cancelled")
            if valid:
                return self.env["l10n_mx_sat.bill.cancel"]._get_action(
                    self, valid, unchecked
                )
        result = super().button_cancel()
        for document in unchecked.filtered(lambda d: d.sat_status == "cancelled"):
            self.browse(document.vendor_bill_id.id).message_post(
                body=self.env._(
                    "The status of the CFDI %s could not be checked in the "
                    "SAT; it was cancelled the last time it was checked.",
                    document.uuid,
                )
            )
        documents._release_vendor_bill()
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_l10n_mx_sat_release_documents(self):
        self._l10n_mx_sat_get_linked_documents()._release_vendor_bill()
