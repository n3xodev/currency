# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import api, fields, models, modules, tools
from odoo.exceptions import UserError, ValidationError
from odoo.tools import SQL

_logger = logging.getLogger(__name__)


class ResCompany(models.Model):
    _inherit = "res.company"

    alt_currency_id = fields.Many2one(
        comodel_name="res.currency",
        string="Alternate Currency",
        domain="[('id', '!=', currency_id)]",
        help="Optional reporting currency persisted historically on journal items.",
    )
    alt_fx_journal_id = fields.Many2one(
        comodel_name="account.journal",
        string="Alternate Currency Adjustment Journal",
        check_company=True,
        domain="[('type', '=', 'general'), ('id', '!=', currency_exchange_journal_id)]",
        help=(
            "Dedicated non-fiscal miscellaneous journal for alternate-currency-only "
            "adjustments (balance = 0 in company currency)."
        ),
    )

    def _exists_on_cr_or_fresh(self, sql_query):
        """Return True if sql_query returns a row on current or fresh cursor.

        Under Odoo 20's REPEATABLE READ cursors, executing the read-only probe
        on a fresh cursor after acquiring FOR UPDATE on res_company guarantees
        visibility of any posting transaction that committed just before the
        lock was granted. Skipped in test mode so TransactionCase savepoints
        never open a second connection.
        """
        self.env.cr.execute(sql_query)
        if self.env.cr.fetchone():
            return True
        if not (tools.config["test_enable"] or modules.module.current_test):
            with self.env.registry.cursor() as fresh_cr:
                fresh_cr.execute(sql_query)
                if fresh_cr.fetchone():
                    return True
        return False

    @api.constrains("alt_currency_id", "currency_id")
    def _check_alt_currency_id(self):
        for company in self:
            if (
                company.alt_currency_id
                and company.alt_currency_id == company.currency_id
            ):
                raise ValidationError(
                    self.env._(
                        "The alternate currency (%(currency)s) for company "
                        "%(company)s must be different from the company currency.",
                        currency=company.alt_currency_id.name,
                        company=company.name,
                    )
                )

    @api.constrains("alt_fx_journal_id", "currency_exchange_journal_id")
    def _check_alt_fx_journal_id(self):
        journals_to_check = self.filtered("alt_fx_journal_id")
        if not journals_to_check:
            return
        self.env["account.move.line"].flush_model(
            ["journal_id", "parent_state", "balance", "alt_manual"]
        )
        for company in journals_to_check:
            journal = company.alt_fx_journal_id
            if journal.company_id != company:
                raise ValidationError(
                    self.env._(
                        "The alternate currency adjustment journal %(journal)s must "
                        "belong to company %(company)s.",
                        journal=journal.display_name,
                        company=company.name,
                    )
                )
            if journal.type != "general":
                raise ValidationError(
                    self.env._(
                        "The alternate currency adjustment journal %(journal)s for "
                        "company %(company)s must be of type Miscellaneous (general).",
                        journal=journal.display_name,
                        company=company.name,
                    )
                )
            if journal == company.currency_exchange_journal_id:
                raise ValidationError(
                    self.env._(
                        "The alternate currency adjustment journal %(journal)s for "
                        "company %(company)s must be distinct from the company "
                        "exchange difference journal.",
                        journal=journal.display_name,
                        company=company.name,
                    )
                )
            if self._exists_on_cr_or_fresh(
                SQL(
                    """
                    SELECT 1
                      FROM account_move_line
                     WHERE journal_id = %s
                       AND parent_state = 'posted'
                       AND balance != 0
                     LIMIT 1
                    """,
                    journal.id,
                )
            ):
                raise ValidationError(
                    self.env._(
                        "Journal %(journal)s cannot be used as the alternate "
                        "currency adjustment journal for company %(company)s because "
                        "it already contains posted lines with non-zero company-"
                        "currency balance.",
                        journal=journal.display_name,
                        company=company.name,
                    )
                )
            if self._exists_on_cr_or_fresh(
                SQL(
                    """
                    SELECT 1
                      FROM account_move_line
                     WHERE journal_id = %s
                       AND alt_manual IS TRUE
                     LIMIT 1
                    """,
                    journal.id,
                )
            ):
                raise ValidationError(
                    self.env._(
                        "Journal %(journal)s cannot be used as the alternate "
                        "currency adjustment journal for company %(company)s because "
                        "it already contains lines with manual alternate amounts.",
                        journal=journal.display_name,
                        company=company.name,
                    )
                )

    def _get_alt_rate(self, rate_date, move=None):
        """Return company currency units per 1 unit of alternate currency."""
        self.ensure_one()
        if not self.alt_currency_id:
            return 0.0
        rate_date = fields.Date.to_date(rate_date) or fields.Date.context_today(self)
        rates = self.env["res.currency"]._get_rates(self, rate_date)
        alt_raw, alt_rate_date = rates.get(self.alt_currency_id.id, (0.0, None))
        comp_raw, _comp_rate_date = rates.get(self.currency_id.id, (1.0, None))
        if alt_rate_date is None or alt_raw <= 0 or comp_raw <= 0:
            if move:
                raise UserError(
                    self.env._(
                        "No valid exchange rate found for alternate currency "
                        "%(currency)s on %(date)s for company %(company)s "
                        "(root company: %(root_company)s) while processing "
                        "%(move)s.",
                        currency=self.alt_currency_id.name,
                        date=rate_date,
                        company=self.name,
                        root_company=self.root_id.name,
                        move=move.display_name,
                    )
                )
            raise UserError(
                self.env._(
                    "No valid exchange rate found for alternate currency "
                    "%(currency)s on %(date)s for company %(company)s "
                    "(root company: %(root_company)s).",
                    currency=self.alt_currency_id.name,
                    date=rate_date,
                    company=self.name,
                    root_company=self.root_id.name,
                )
            )
        alt_rate = comp_raw / alt_raw
        if alt_rate_date > rate_date:
            _logger.warning(
                "Post-dated alternate currency rate fallback applied: "
                "company=%s (id=%s), move=%s, currency=%s, rate_date=%s, "
                "alt_rate_date=%s, alt_rate=%.8f",
                self.name,
                self.id,
                move.display_name if move else None,
                self.alt_currency_id.name,
                rate_date,
                alt_rate_date,
                alt_rate,
            )
        return alt_rate

    def write(self, vals):
        track_changes = bool(
            self and ("alt_currency_id" in vals or "alt_fx_journal_id" in vals)
        )
        old_config = {}
        if track_changes:
            sorted_companies = self.sorted("id")
            self.env.cr.execute(
                SQL(
                    "SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR UPDATE",
                    tuple(sorted_companies.ids),
                )
            )
            old_config = {
                c.id: (c.alt_currency_id.id, c.alt_fx_journal_id.id)
                for c in sorted_companies
            }
            if "alt_currency_id" in vals:
                new_alt_cur_id = vals["alt_currency_id"] or False
                changing = sorted_companies.filtered(
                    lambda c: (
                        c.alt_currency_id and c.alt_currency_id.id != new_alt_cur_id
                    )
                )
                if changing:
                    self.env["account.move.line"].flush_model(
                        ["company_id", "parent_state", "balance_alt"]
                    )
                    for company in changing:
                        if self._exists_on_cr_or_fresh(
                            SQL(
                                """
                                SELECT 1
                                  FROM account_move_line
                                 WHERE company_id = %s
                                   AND parent_state = 'posted'
                                   AND balance_alt != 0
                                 LIMIT 1
                                """,
                                company.id,
                            )
                        ):
                            raise UserError(
                                self.env._(
                                    "Cannot change or clear the alternate currency "
                                    "(%(currency)s) on company %(company)s because "
                                    "posted journal items with non-zero alternate "
                                    "currency amounts already exist.",
                                    currency=company.alt_currency_id.name,
                                    company=company.name,
                                )
                            )
        res = super().write(vals)
        if track_changes:
            for company in self:
                old_cur_id, old_journal_id = old_config[company.id]
                new_cur_id = company.alt_currency_id.id
                new_journal_id = company.alt_fx_journal_id.id
                if old_cur_id != new_cur_id or old_journal_id != new_journal_id:
                    _logger.info(
                        "Alternate currency configuration updated for company=%s "
                        "(id=%s): alt_currency_id %s -> %s, "
                        "alt_fx_journal_id %s -> %s",
                        company.name,
                        company.id,
                        old_cur_id,
                        new_cur_id,
                        old_journal_id,
                        new_journal_id,
                    )
        return res
