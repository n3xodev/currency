# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command, fields

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

RATE_WRITE_CONTEXT = {
    "l10n_ve_allow_historical_rate_write": True,
    "l10n_ve_skip_currency_rate_validation": True,
}


class CurrencyAltAccountTestCommon(AccountTestInvoicingCommon):
    """Reusable VES + USD alternate-currency fixtures for F1, F2, and F3a."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.currency_ves = cls.env.ref("base.VES")
        cls.currency_usd = cls.env.ref("base.USD")
        cls.currency_eur = cls.env.ref("base.EUR")
        (cls.currency_ves | cls.currency_usd | cls.currency_eur).write({"active": True})

        cls.ves_company_data = cls.setup_other_company(
            name="VES Alt Company",
            currency_id=cls.currency_ves.id,
        )
        cls.ves_company = cls.ves_company_data["company"]
        cls.opt_out_company = cls.company_data["company"]
        cls.opt_out_company.alt_currency_id = False
        cls.env.user.company_ids |= cls.ves_company

        cls.alt_fx_journal = cls.env["account.journal"].create(
            {
                "name": "Alt Currency Adjustments",
                "code": "ALTFX",
                "type": "general",
                "company_id": cls.ves_company.id,
            }
        )
        cls._ensure_fx_accounts(cls.ves_company, cls.ves_company_data)
        cls.ves_company.write(
            {
                "alt_currency_id": cls.currency_usd.id,
                "alt_fx_journal_id": cls.alt_fx_journal.id,
            }
        )

        cls.day_1 = fields.Date.from_string("2026-01-01")
        cls.day_2 = fields.Date.from_string("2026-01-02")
        cls.day_3 = fields.Date.from_string("2026-01-03")
        cls.day_4 = fields.Date.from_string("2026-01-04")

        # Anchor company currency rate at 1.0 for deterministic comp_raw / alt_raw.
        cls._set_currency_rate(cls.currency_ves, cls.day_1, 1.0, cls.ves_company)
        for rate_date, bs_per_usd in (
            (cls.day_1, 100.0),
            (cls.day_2, 125.0),
            (cls.day_3, 200.0),
            (cls.day_4, 300.0),
        ):
            cls._set_currency_rate(
                cls.currency_usd, rate_date, bs_per_usd, cls.ves_company
            )
        cls._set_currency_rate(cls.currency_eur, cls.day_1, 110.0, cls.ves_company)
        cls._set_currency_rate(cls.currency_eur, cls.day_2, 137.5, cls.ves_company)

        cls.ves_tax_sale_16 = cls.env["account.tax"].create(
            {
                "name": "VAT 16% Sale",
                "amount_type": "percent",
                "amount": 16.0,
                "type_tax_use": "sale",
                "company_id": cls.ves_company.id,
                "invoice_repartition_line_ids": [
                    Command.create({"repartition_type": "base"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "account_id": cls.ves_company_data[
                                "default_account_tax_sale"
                            ].id,
                        }
                    ),
                ],
                "refund_repartition_line_ids": [
                    Command.create({"repartition_type": "base"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "account_id": cls.ves_company_data[
                                "default_account_tax_sale"
                            ].id,
                        }
                    ),
                ],
            }
        )

    @classmethod
    def _ensure_fx_accounts(cls, company, company_data):
        if not company.expense_currency_exchange_account_id:
            company.expense_currency_exchange_account_id = company_data[
                "default_account_expense"
            ]
        if not company.income_currency_exchange_account_id:
            company.income_currency_exchange_account_id = company_data[
                "default_account_revenue"
            ]

    @classmethod
    def _set_currency_rate(cls, currency, rate_date, company_per_currency, company):
        """Create or update res.currency.rate without unlinking existing rates."""
        rate_model = cls.env["res.currency.rate"].with_context(**RATE_WRITE_CONTEXT)
        rate_value = 1.0 / company_per_currency
        domain = [
            ("currency_id", "=", currency.id),
            ("name", "=", rate_date),
            ("company_id", "=", company.id if company else False),
        ]
        existing = rate_model.search(domain, limit=1)
        if existing:
            existing.write({"rate": rate_value})
            return existing
        return rate_model.create(
            {
                "currency_id": currency.id,
                "name": rate_date,
                "rate": rate_value,
                "company_id": company.id if company else False,
            }
        )

    def _create_ves_invoice(
        self,
        move_type="out_invoice",
        currency=None,
        invoice_date=None,
        line_specs=None,
        post=False,
    ):
        currency = currency or self.currency_ves
        invoice_date = invoice_date or self.day_1
        journal = (
            self.ves_company_data["default_journal_sale"]
            if move_type in ("out_invoice", "out_refund", "out_receipt")
            else self.ves_company_data["default_journal_purchase"]
        )
        default_account = (
            self.ves_company_data["default_account_revenue"]
            if move_type in ("out_invoice", "out_refund", "out_receipt")
            else self.ves_company_data["default_account_expense"]
        )
        line_specs = line_specs or [{"price_unit": 100.0}]
        invoice_lines = []
        for idx, spec in enumerate(line_specs, start=1):
            vals = {
                "name": spec.get("name", f"Line {idx}"),
                "account_id": spec.get("account_id", default_account.id),
                "quantity": spec.get("quantity", 1.0),
                "price_unit": spec.get("price_unit", 100.0),
                "tax_ids": [Command.set(spec.get("tax_ids", []))],
            }
            invoice_lines.append(Command.create(vals))
        move = (
            self.env["account.move"]
            .with_company(self.ves_company)
            .create(
                {
                    "move_type": move_type,
                    "partner_id": self.partner_a.id,
                    "journal_id": journal.id,
                    "currency_id": currency.id,
                    "invoice_date": invoice_date,
                    "date": invoice_date,
                    "invoice_line_ids": invoice_lines,
                }
            )
        )
        if post:
            move.action_post()
        return move

    def _create_ves_entry(self, line_vals_list, date=None, journal=None, post=False):
        date = date or self.day_1
        journal = journal or self.ves_company_data["default_journal_misc"]
        move = (
            self.env["account.move"]
            .with_company(self.ves_company)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": journal.id,
                    "date": date,
                    "line_ids": [Command.create(vals) for vals in line_vals_list],
                }
            )
        )
        if post:
            move.action_post()
        return move
