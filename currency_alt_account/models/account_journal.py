# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, models
from odoo.exceptions import ValidationError


class AccountJournal(models.Model):
    _inherit = "account.journal"

    @api.constrains("type", "company_id")
    def _check_alt_fx_journal_type_and_company(self):
        if not self:
            return
        # sudo: check all companies referencing these journals across multi-company ACLs
        referencing_companies = (
            self.env["res.company"]
            .sudo()
            .search_fetch(
                [("alt_fx_journal_id", "in", self.ids)],
                ["alt_fx_journal_id", "name"],
            )
        )
        for company in referencing_companies:
            journal = company.alt_fx_journal_id
            if journal.type != "general" or journal.company_id != company:
                raise ValidationError(
                    self.env._(
                        "Journal %(journal)s is configured as the alternate currency "
                        "adjustment journal for company %(company)s and must remain "
                        "a Miscellaneous (general) journal belonging to that company.",
                        journal=journal.display_name,
                        company=company.name,
                    )
                )
