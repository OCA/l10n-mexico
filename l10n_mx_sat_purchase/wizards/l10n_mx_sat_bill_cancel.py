# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from odoo import api, fields, models


class L10nMxSatBillCancel(models.TransientModel):
    _name = "l10n_mx_sat.bill.cancel"
    _description = "Cancel a Bill with a Valid SAT CFDI"

    move_ids = fields.Many2many(comodel_name="account.move", string="Bills")
    # Ids, not a relation: who cancels a bill may not read the SAT CFDIs
    unchecked_document_ids = fields.Json(string="Unchecked CFDIs")
    message = fields.Text(readonly=True)

    @api.model
    def _get_action(self, moves, documents, unchecked):
        """Action asking to confirm the cancellation of ``moves``, whose
        CFDIs ``documents`` are still valid in the SAT (or were, the last
        time, for the ``unchecked`` ones)."""
        statuses = dict(
            documents._fields["sat_status"]._description_selection(self.env)
        )
        lines = []
        for document in documents:
            if document in unchecked:
                lines.append(
                    self.env._(
                        "The status of the CFDI %(uuid)s could not be checked in "
                        "the SAT; its last known status is: %(status)s.",
                        uuid=document.uuid,
                        status=statuses.get(document.sat_status, "-"),
                    )
                )
            else:
                lines.append(
                    self.env._("The CFDI %s is still valid in the SAT.", document.uuid)
                )
        lines.append(
            self.env._(
                "Cancel the bill anyway? Its CFDI is unlinked and can be billed again."
            )
        )
        wizard = self.create(
            {
                "move_ids": moves.ids,
                "unchecked_document_ids": unchecked.ids,
                "message": "\n".join(lines),
            }
        )
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Cancel Bill"),
            "res_model": self._name,
            "res_id": wizard.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_confirm(self):
        self.ensure_one()
        self.move_ids.with_context(
            l10n_mx_sat_cancel_confirmed=True,
            l10n_mx_sat_unchecked_ids=self.unchecked_document_ids or [],
        ).button_cancel()
        return {"type": "ir.actions.act_window_close"}
