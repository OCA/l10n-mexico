# Copyright (C) 2023 Open Source Integrators
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
import base64
import io
import re
from functools import partial

from pdfminer.high_level import extract_text
from pdfminer.psparser import PSException

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import remove_accents

RFC = re.compile(r"\b[A-ZÑ&]{3,4}\d{6}[A-Z\d]{3}\b")


class ResPartner(models.Model):
    _inherit = "res.partner"

    l10n_mx_csf_file = fields.Binary(
        string="Tax Status Certificate", attachment=True, copy=False
    )
    l10n_mx_csf_filename = fields.Char(
        string="Tax Status Certificate Filename", copy=False
    )

    @api.onchange("l10n_mx_csf_file")
    def _onchange_l10n_mx_csf_file(self):
        """Fill the partner with its CSF when it is uploaded, before saving it. The
        address is replaced by the one of the CSF; the other fields only take the
        values found in it."""
        if not self.l10n_mx_csf_file:
            return
        error = self.env._(
            "The CSF could not be read, upload the PDF issued by the SAT."
        )
        try:
            text = extract_text(io.BytesIO(base64.b64decode(self.l10n_mx_csf_file)))
        except PSException as err:
            raise UserError(error) from err
        vals = self._l10n_mx_csf_prepare_values(text)
        if not vals["vat"]:
            raise UserError(error)
        address_fields = self._l10n_mx_csf_address_fields()
        self.update(
            {
                key: value
                for key, value in vals.items()
                if value or key in address_fields
            }
        )

    @api.model
    def _l10n_mx_csf_address_fields(self):
        """Fields of the CSF written also when empty, to replace the address."""
        return self._address_fields()

    @api.model
    def _l10n_mx_csf_normalize(self, text):
        """Text without accents, case and repeated spaces, to compare it."""
        return " ".join(remove_accents(text or "").lower().split())

    @api.model
    def _l10n_mx_csf_value(self, text, label):
        """Value of the first "label:" of the CSF that has one, ignoring accents, case
        and spaces. It is the text after the label, or the next line when the label
        ends its line and that line is not another label."""
        # Same length as the line, to take the value from the original text.
        pattern = re.compile(
            r"(?<!\w)"
            + r"\s+".join(map(re.escape, self._l10n_mx_csf_normalize(label).split()))
            + r"\s*:"
        )
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for index, line in enumerate(lines):
            normalized = "".join(remove_accents(char)[:1] or char for char in line)
            for match in pattern.finditer(normalized.lower()):
                # A next label in the same line ("Lada: 871 Número: 1234567") starts
                # with a capital followed by a lowercase letter; values are uppercase.
                value = re.split(
                    r"\s+(?=[A-ZÁÉÍÓÚÑ][a-záéíóúñ][^:]*:)", line[match.end() :]
                )[0].strip()
                if value:
                    return value
                following = lines[index + 1] if index + 1 < len(lines) else ""
                if match.end() == len(line) and ":" not in following:
                    return following
        return ""

    @api.model
    def _l10n_mx_csf_prepare_values(self, text):
        """Values of the partner from the text of its CSF; extend it to fill more
        fields. Empty values are not written on the partner, except the address."""
        value = partial(self._l10n_mx_csf_value, text)
        vat = value("RFC")
        if not RFC.fullmatch(vat):
            # The RFC is also in the heading of the CSF.
            vat = next(iter(RFC.findall(text)), "")
        name = value("Denominación/Razón Social") or " ".join(
            filter(
                None,
                [
                    value("Nombre (s)"),
                    value("Primer Apellido"),
                    value("Segundo Apellido"),
                ],
            )
        )
        mexico = self.env.ref("base.mx")
        state = self._l10n_mx_csf_normalize(value("Nombre de la Entidad Federativa"))
        # The CSF has the long name of the state ("VERACRUZ DE IGNACIO DE LA
        # LLAVE"): take the longest state name it contains.
        states = mexico.state_ids.filtered(
            lambda rec: state and self._l10n_mx_csf_normalize(rec.name) in state
        )
        # Old CSFs have the contact: "Tel. Fijo Lada: 871 Número: 1234567".
        lada = value("Tel. Fijo Lada") or value("Tel. Movil Lada")
        number = value("Número")
        email = value("Correo Electrónico")
        return {
            "vat": vat,
            "name": name,
            "company_type": {12: "company", 13: "person"}.get(len(vat)),
            "zip": value("Código Postal"),
            "street": " ".join(
                filter(
                    None,
                    [
                        value("Tipo de Vialidad"),
                        value("Nombre de Vialidad"),
                        value("Número Exterior"),
                        value("Número Interior"),
                    ],
                )
            ),
            "street2": value("Nombre de la Colonia"),
            "city": value("Nombre del Municipio o Demarcación Territorial"),
            "state_id": max(states, key=lambda rec: len(rec.name), default=states).id,
            "country_id": mexico.id,
            # Only a phone or email, not a phrase of the next line.
            "phone": f"{lada} {number}".strip() if re.search(r"\d", number) else "",
            "email": email if "@" in email else "",
        }
