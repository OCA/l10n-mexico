# Copyright 2026 Jarsa
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl).

from odoo.tests.common import TransactionCase
from odoo.tools.sql import index_exists, make_index_name


class TestCodigoPostal(TransactionCase):
    def test_code_is_indexed(self):
        """Postal codes are looked up by code: the column must be indexed."""
        table = self.env["l10n_mx_catalogs.c_codigo_postal"]._table
        self.assertTrue(index_exists(self.env.cr, make_index_name(table, "code")))
