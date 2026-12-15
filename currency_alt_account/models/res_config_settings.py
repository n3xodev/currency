# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    alt_currency_id = fields.Many2one(
        related="company_id.alt_currency_id",
        readonly=False,
        domain="[('id', '!=', currency_id)]",
    )
    alt_fx_journal_id = fields.Many2one(
        related="company_id.alt_fx_journal_id",
        readonly=False,
        check_company=True,
        domain="[('type', '=', 'general'), ('id', '!=', currency_exchange_journal_id)]",
    )
