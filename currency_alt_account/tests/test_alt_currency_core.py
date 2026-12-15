# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from odoo import Command
from odoo.tests import tagged

from .common import CurrencyAltAccountTestCommon


@tagged("post_install", "-at_install")
class TestAltCurrencyCore(CurrencyAltAccountTestCommon):
    def test_scenario_01_usd_invoice(self):
        """Scenario 1: 100 USD + 16% VAT invoice uses amount_currency directly."""
        invoice = self._create_ves_invoice(
            currency=self.currency_usd,
            invoice_date=self.day_1,
            line_specs=[
                {
                    "name": "USD Service",
                    "price_unit": 100.0,
                    "tax_ids": self.ves_tax_sale_16.ids,
                }
            ],
        )
        orig_invoice_line_ids = invoice.invoice_line_ids.ids
        invoice.action_post()

        self.assertAlmostEqual(invoice.alt_rate, 100.0, places=6)
        self.assertEqual(invoice.invoice_line_ids.ids, orig_invoice_line_ids)
        self.assertFalse(
            invoice.line_ids.filtered(lambda line: line.display_type == "alt_rounding")
        )
        accountable = invoice.line_ids.filtered(
            lambda line: (
                line.display_type
                not in ("line_section", "line_subsection", "line_note")
            )
        )
        for line in accountable:
            self.assertEqual(line.alt_source, "amount_currency")
            self.assertAlmostEqual(line.balance_alt, line.amount_currency, places=2)
        self.assertTrue(
            self.currency_usd.is_zero(sum(accountable.mapped("balance_alt")))
        )

    def test_scenario_02_bs_invoice_rounding(self):
        """Scenario 2: Bs invoice absorbs rounding in payment_term and falls through."""
        # At 300 Bs/USD, 3 lines of 1000 Bs each convert to -3.33 USD (-9.99 total),
        # while the 3000 Bs payment_term converts to +10.00 USD -> delta = -0.01 USD.
        invoice = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_4,
            line_specs=[
                {
                    "name": f"Bs Item {idx}",
                    "price_unit": 1000.0,
                    "tax_ids": self.ves_tax_sale_16.ids,
                }
                for idx in range(3)
            ],
            post=True,
        )
        self.assertAlmostEqual(invoice.alt_rate, 300.0, places=6)
        self.assertFalse(
            invoice.line_ids.filtered(lambda line: line.display_type == "alt_rounding")
        )
        tax_lines = invoice.line_ids.filtered("tax_line_id")
        self.assertTrue(tax_lines)
        for tax_line in tax_lines:
            self.assertEqual(tax_line.alt_source, "converted")
            self.assertAlmostEqual(
                tax_line.balance_alt,
                self.currency_usd.round(tax_line.balance / 300.0),
                places=2,
            )
        payment_term = invoice.line_ids.filtered(
            lambda line: line.display_type == "payment_term"
        )
        self.assertEqual(len(payment_term), 1)
        self.assertEqual(payment_term.alt_source, "converted")
        # 3 * (-3.33) = -9.99, VAT 480/300 = -1.60 -> payment_term 3480/300 = 11.60
        # absorbs -0.01 residual -> 11.59 USD.
        self.assertAlmostEqual(payment_term.balance_alt, 11.59, places=2)
        self.assertTrue(
            self.currency_usd.is_zero(sum(invoice.line_ids.mapped("balance_alt")))
        )

        # Tier 1 skipped when payment_term would flip sign or has zero balance,
        # falling through to Tier 2 (auto-balancing) / Tier 3 (largest converted).
        rev = self.ves_company_data["default_account_revenue"]
        exp = self.ves_company_data["default_account_expense"]
        ar = self.ves_company_data["default_account_receivable"]
        auto_bal_id = (
            self.env["account.move"]
            .with_company(self.ves_company)
            .new({"move_type": "entry"})
            ._get_automatic_balancing_account()
        )
        entry = self._create_ves_entry(
            date=self.day_4,
            line_vals_list=[
                {
                    "name": "Zero payment term",
                    "account_id": ar.id,
                    "display_type": "payment_term",
                    "balance": 0.0,
                },
                {
                    "name": "Tiny positive payment term",
                    "account_id": ar.id,
                    "display_type": "payment_term",
                    "balance": 1.0,  # 1/300 = 0.00; adding -0.01 would flip sign!
                },
                {
                    "name": "Credit A",
                    "account_id": rev.id,
                    "balance": -1000.0,
                },
                {
                    "name": "Credit B",
                    "account_id": rev.id,
                    "balance": -1000.0,
                },
                {
                    "name": "Credit C",
                    "account_id": rev.id,
                    "balance": -1000.0,
                },
                {
                    "name": "Debit main",
                    "account_id": auto_bal_id or exp.id,
                    "balance": 2999.0,  # 2999/300 = 10.00 -> delta = -0.01
                },
            ],
            post=True,
        )
        self.assertTrue(
            self.currency_usd.is_zero(sum(entry.line_ids.mapped("balance_alt")))
        )
        self.assertFalse(
            entry.line_ids.filtered(lambda line: line.display_type == "alt_rounding")
        )
        # Neither payment_term line absorbed the negative delta.
        for pt in entry.line_ids.filtered(
            lambda line: line.display_type == "payment_term"
        ):
            self.assertAlmostEqual(pt.balance_alt, 0.0, places=2)
        debit_main = entry.line_ids.filtered(lambda line: line.name == "Debit main")
        self.assertAlmostEqual(debit_main.balance_alt, 9.99, places=2)
        self.assertEqual(debit_main.alt_source, "converted")

    def test_scenario_02b_fallback_alt_rounding_line_invoice(self):
        """Fallback alt_rounding line appended when residual exceeds rounding_cap."""
        invoice = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[{"name": "Patched Stock Product", "price_unit": 10000.0}],
        )
        orig_invoice_line_ids = invoice.invoice_line_ids.ids
        product_line = invoice.invoice_line_ids

        def fake_line_alt_amount(line_self):
            if line_self.id == product_line.id:
                return -95.0  # Creates +5.00 USD gap vs +100.00 USD receivable
            return None

        aml_cls = type(self.env["account.move.line"])
        with (
            patch.object(aml_cls, "_compute_line_alt_amount", fake_line_alt_amount),
            self.assertLogs(
                "odoo.addons.currency_alt_account.models.account_move",
                level="WARNING",
            ) as log_cm,
        ):
            invoice.action_post()

        self.assertEqual(invoice.invoice_line_ids.ids, orig_invoice_line_ids)
        rounding_lines = invoice.line_ids.filtered(
            lambda line: line.display_type == "alt_rounding"
        )
        self.assertEqual(len(rounding_lines), 1)
        self.assertEqual(rounding_lines.alt_source, "alt_only")
        self.assertAlmostEqual(rounding_lines.balance, 0.0, places=2)
        self.assertAlmostEqual(rounding_lines.balance_alt, -5.0, places=2)
        self.assertEqual(
            rounding_lines.account_id,
            self.ves_company.income_currency_exchange_account_id,
        )
        self.assertTrue(
            self.currency_usd.is_zero(sum(invoice.line_ids.mapped("balance_alt")))
        )
        self.assertTrue(any("exceeds_rounding_cap" in msg for msg in log_cm.output))

    def test_scenario_03_eur_third_currency_invoice(self):
        """Scenario 3: EUR third-currency invoice converts balance / alt_rate."""
        # Day 4 (300 Bs/USD): 1 EUR = 350 Bs -> 3 lines of 10 EUR (3,500 Bs each)
        # convert to -11.67 USD (-35.01 total), while 10,500 Bs payment_term
        # converts to 35.00 USD -> +0.01 residual absorbed into payment_term (35.01).
        self._set_currency_rate(self.currency_eur, self.day_4, 350.0, self.ves_company)
        invoice = self._create_ves_invoice(
            currency=self.currency_eur,
            invoice_date=self.day_4,
            line_specs=[
                {
                    "name": f"EUR Consulting {idx}",
                    "price_unit": 10.0,
                }
                for idx in range(3)
            ],
            post=True,
        )
        self.assertAlmostEqual(invoice.alt_rate, 300.0, places=6)
        self.assertFalse(
            invoice.line_ids.filtered(lambda line: line.display_type == "alt_rounding")
        )
        accountable = invoice.line_ids.filtered(
            lambda line: (
                line.display_type
                not in ("line_section", "line_subsection", "line_note")
            )
        )
        for line in accountable:
            self.assertEqual(line.alt_source, "converted")
        payment_term = invoice.line_ids.filtered(
            lambda line: line.display_type == "payment_term"
        )
        self.assertAlmostEqual(payment_term.balance_alt, 35.01, places=2)
        self.assertTrue(
            self.currency_usd.is_zero(sum(accountable.mapped("balance_alt")))
        )

    def test_scenario_05_standalone_bs_rate_divergence_usd_invoice(self):
        """Scenario 5 (standalone): USD invoice keeps amount_currency on Bs shift."""
        invoice = self._create_ves_invoice(
            currency=self.currency_usd,
            invoice_date=self.day_1,
            line_specs=[{"name": "USD Divergent", "price_unit": 100.0}],
        )
        # Simulate a manual Bs rate override (120 Bs/USD instead of 100 Bs/USD)
        # altering Bs balances without changing USD amount_currency.
        prod_line = invoice.line_ids.filtered(lambda l: l.display_type == "product")
        rec_line = invoice.line_ids.filtered(lambda l: l.display_type == "payment_term")
        invoice.with_context(
            skip_invoice_sync=True,
            skip_account_move_synchronization=True,
        ).write(
            {
                "line_ids": [
                    Command.update(
                        prod_line.id,
                        {"balance": -12000.0, "amount_currency": -100.0},
                    ),
                    Command.update(
                        rec_line.id,
                        {"balance": 12000.0, "amount_currency": 100.0},
                    ),
                ]
            }
        )
        invoice.action_post()

        self.assertAlmostEqual(invoice.alt_rate, 100.0, places=6)
        self.assertEqual(prod_line.alt_source, "amount_currency")
        self.assertAlmostEqual(prod_line.balance_alt, -100.0, places=2)
        self.assertEqual(rec_line.alt_source, "amount_currency")
        self.assertAlmostEqual(rec_line.balance_alt, 100.0, places=2)

    def test_scenario_07_full_reversal_and_partial_edited_cn(self):
        """Scenario 7: reversals, cancel=True, partial CN, legacy, chain, alt_only."""
        invoice = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[
                {
                    "name": "Service A",
                    "price_unit": 10000.0,
                    "tax_ids": self.ves_tax_sale_16.ids,
                }
            ],
            post=True,
        )
        self.assertAlmostEqual(invoice.alt_rate, 100.0, places=6)

        # 1. Full draft reversal (cancel=False) posted on Day 2 (rate 125).
        full_cn = invoice._reverse_moves(
            default_values_list=[{"date": self.day_2, "invoice_date": self.day_2}],
            cancel=False,
        )
        self.assertEqual(full_cn.state, "draft")
        self.assertTrue(
            all(
                line.alt_origin_line_id
                for line in full_cn.line_ids.filtered(
                    lambda l: l.display_type in ("product", "tax", "payment_term")
                )
            )
        )
        full_cn.action_post()
        self.assertAlmostEqual(full_cn.alt_rate, 100.0, places=6)
        for line in full_cn.line_ids.filtered(
            lambda l: l.display_type in ("product", "tax", "payment_term")
        ):
            self.assertEqual(line.alt_source, "reversal")
            self.assertAlmostEqual(
                line.balance_alt, -line.alt_origin_line_id.balance_alt, places=2
            )

        # 2. Partial edited credit note on Day 2: inherits alt_rate=100, uses converted.
        partial_cn = invoice._reverse_moves(
            default_values_list=[{"date": self.day_2, "invoice_date": self.day_2}],
            cancel=False,
        )
        partial_cn.invoice_line_ids.write({"price_unit": 5000.0})
        partial_cn.action_post()
        self.assertAlmostEqual(partial_cn.alt_rate, 100.0, places=6)
        for line in partial_cn.line_ids.filtered(
            lambda l: l.display_type in ("product", "tax", "payment_term")
        ):
            self.assertEqual(line.alt_source, "converted")
        self.assertTrue(
            self.currency_usd.is_zero(sum(partial_cn.line_ids.mapped("balance_alt")))
        )

        # 3. Entry cancel=True reversal preserves partner_id and uses reversal source.
        rev_acc = self.ves_company_data["default_account_revenue"]
        exp_acc = self.ves_company_data["default_account_expense"]
        entry = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {
                    "name": "Debit",
                    "account_id": exp_acc.id,
                    "partner_id": self.partner_a.id,
                    "balance": 10000.0,
                },
                {
                    "name": "Credit",
                    "account_id": rev_acc.id,
                    "partner_id": self.partner_a.id,
                    "balance": -10000.0,
                },
            ],
            post=True,
        )
        entry_rev = entry._reverse_moves(
            default_values_list=[{"date": self.day_2}], cancel=True
        )
        self.assertEqual(entry_rev.state, "posted")
        self.assertAlmostEqual(entry_rev.alt_rate, 100.0, places=6)
        self.assertEqual(
            set(entry_rev.line_ids.mapped("partner_id").ids), {self.partner_a.id}
        )
        self.assertEqual(set(entry_rev.line_ids.mapped("alt_source")), {"reversal"})

        # 4. Chained reversal (M1 -> M2 -> M3) of a manual entry with balance == 0.
        m1 = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {
                    "name": "Manual Dr",
                    "account_id": exp_acc.id,
                    "balance": 0.0,
                    "balance_alt": 50.0,
                },
                {
                    "name": "Manual Cr",
                    "account_id": rev_acc.id,
                    "balance": 0.0,
                    "balance_alt": -50.0,
                },
            ],
            post=True,
        )
        self.assertEqual(set(m1.line_ids.mapped("alt_source")), {"manual"})
        m2 = m1._reverse_moves(default_values_list=[{"date": self.day_2}], cancel=True)
        self.assertEqual(set(m2.line_ids.mapped("alt_source")), {"reversal"})
        m3 = m2._reverse_moves(default_values_list=[{"date": self.day_3}], cancel=True)
        self.assertEqual(set(m3.line_ids.mapped("alt_source")), {"reversal"})
        self.assertAlmostEqual(m3.alt_rate, 100.0, places=6)

        # 5. Reversal of alt_only move in alt_fx_journal_id.
        alt_only = self.env["account.move"]._create_alt_only_move(
            {
                "journal_id": self.alt_fx_journal.id,
                "date": self.day_1,
                "line_ids": [
                    Command.create(
                        {
                            "name": "Alt Only Dr",
                            "account_id": exp_acc.id,
                            "currency_id": self.currency_ves.id,
                            "balance": 0.0,
                            "amount_currency": 0.0,
                            "balance_alt": 25.0,
                            "alt_source": "alt_only",
                        }
                    ),
                    Command.create(
                        {
                            "name": "Alt Only Cr",
                            "account_id": rev_acc.id,
                            "currency_id": self.currency_ves.id,
                            "balance": 0.0,
                            "amount_currency": 0.0,
                            "balance_alt": -25.0,
                            "alt_source": "alt_only",
                        }
                    ),
                ],
            }
        )
        alt_only.action_post()
        alt_only_rev = alt_only._reverse_moves(
            default_values_list=[{"date": self.day_2}], cancel=True
        )
        self.assertEqual(alt_only_rev.state, "posted")
        self.assertAlmostEqual(alt_only_rev.alt_rate, 100.0, places=6)
        self.assertEqual(set(alt_only_rev.line_ids.mapped("alt_source")), {"alt_only"})
        self.assertAlmostEqual(
            alt_only_rev.line_ids.filtered(
                lambda l: l.account_id == exp_acc
            ).balance_alt,
            -25.0,
            places=2,
        )

        # 6. Legacy pre-activation move reversal does not zero balance_alt.
        legacy_comp_data = self.setup_other_company(
            name="Legacy Activation Co",
            currency_id=self.currency_ves.id,
        )
        legacy_comp = legacy_comp_data["company"]
        self.env.user.company_ids |= legacy_comp
        legacy_move = (
            self.env["account.move"]
            .with_company(legacy_comp)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": legacy_comp_data["default_journal_misc"].id,
                    "date": self.day_1,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Legacy Dr",
                                "account_id": legacy_comp_data[
                                    "default_account_expense"
                                ].id,
                                "balance": 10000.0,
                            }
                        ),
                        Command.create(
                            {
                                "name": "Legacy Cr",
                                "account_id": legacy_comp_data[
                                    "default_account_revenue"
                                ].id,
                                "balance": -10000.0,
                            }
                        ),
                    ],
                }
            )
        )
        legacy_move.action_post()
        self.assertEqual(legacy_move.alt_rate, 0.0)
        self.assertFalse(any(legacy_move.line_ids.mapped("alt_source")))
        self._set_currency_rate(self.currency_ves, self.day_1, 1.0, legacy_comp)
        self._set_currency_rate(self.currency_usd, self.day_1, 100.0, legacy_comp)
        legacy_comp.alt_currency_id = self.currency_usd
        legacy_rev = legacy_move._reverse_moves(
            default_values_list=[{"date": self.day_2}], cancel=True
        )
        self.assertAlmostEqual(legacy_rev.alt_rate, 100.0, places=6)
        self.assertEqual(set(legacy_rev.line_ids.mapped("alt_source")), {"converted"})
        self.assertAlmostEqual(abs(legacy_rev.line_ids[0].balance_alt), 100.0, places=2)

        # 7. Cross-currency Bs fiscal credit note reversing a USD invoice
        #    (l10n_ve_seniat pattern): converts refund to VES with reversed_entry_id.
        usd_inv = self._create_ves_invoice(
            currency=self.currency_usd,
            invoice_date=self.day_1,
            line_specs=[{"name": "USD Fiscal Line", "price_unit": 100.0}],
            post=True,
        )
        bs_cn = usd_inv._reverse_moves(
            default_values_list=[{"date": self.day_2, "invoice_date": self.day_2}],
            cancel=False,
        )
        bs_cn.write({"currency_id": self.currency_ves.id})
        bs_cn.invoice_line_ids.write({"price_unit": 10000.0})
        bs_cn.action_post()
        self.assertAlmostEqual(bs_cn.alt_rate, 100.0, places=6)
        for line in bs_cn.line_ids.filtered(
            lambda l: l.display_type in ("product", "payment_term")
        ):
            self.assertEqual(line.alt_source, "reversal")
            self.assertTrue(line.alt_origin_line_id)
            self.assertAlmostEqual(
                line.balance_alt, -line.alt_origin_line_id.balance_alt, places=2
            )

    def test_scenario_12_tax_cash_basis_inherits_origin_rate(self):
        """Scenario 12: CABA tax entry inherits origin invoice alt_rate."""
        caba_journal = self.ves_company.tax_cash_basis_journal_id or self.env[
            "account.journal"
        ].create(
            {
                "name": "CABA Journal",
                "code": "CABA2",
                "type": "general",
                "company_id": self.ves_company.id,
            }
        )
        transition_account = self.env["account.account"].create(
            {
                "name": "VAT Cash Basis Transition",
                "code": "208999",
                "account_type": "liability_current",
                "company_ids": [Command.link(self.ves_company.id)],
            }
        )
        base_account = self.env["account.account"].create(
            {
                "name": "CABA Base Account",
                "code": "208998",
                "account_type": "liability_current",
                "company_ids": [Command.link(self.ves_company.id)],
            }
        )
        self.ves_company.write(
            {
                "tax_exigibility": True,
                "tax_cash_basis_journal_id": caba_journal.id,
                "account_cash_basis_base_account_id": base_account.id,
            }
        )
        caba_tax = self.env["account.tax"].create(
            {
                "name": "CABA VAT 16%",
                "amount_type": "percent",
                "amount": 16.0,
                "type_tax_use": "sale",
                "tax_exigibility": "on_payment",
                "cash_basis_transition_account_id": transition_account.id,
                "company_id": self.ves_company.id,
                "invoice_repartition_line_ids": [
                    Command.create({"repartition_type": "base"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "account_id": self.ves_company_data[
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
                            "account_id": self.ves_company_data[
                                "default_account_tax_sale"
                            ].id,
                        }
                    ),
                ],
            }
        )

        # Invoice on Day 1 (100 Bs/USD): 10,000 Bs + 1,600 Bs VAT = 11,600 Bs.
        invoice = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[
                {
                    "name": "CABA Service",
                    "price_unit": 10000.0,
                    "tax_ids": caba_tax.ids,
                }
            ],
            post=True,
        )
        self.assertAlmostEqual(invoice.alt_rate, 100.0, places=6)

        # Payment on Day 2 (125 Bs/USD) reconciles invoice and generates CABA entry.
        payment = (
            self.env["account.payment"]
            .with_company(self.ves_company)
            .create(
                {
                    "payment_type": "inbound",
                    "partner_type": "customer",
                    "partner_id": self.partner_a.id,
                    "amount": 11600.0,
                    "currency_id": self.currency_ves.id,
                    "journal_id": self.ves_company_data["default_journal_bank"].id,
                    "date": self.day_2,
                }
            )
        )
        payment.action_post()
        (invoice.line_ids + payment.move_id.line_ids).filtered(
            lambda line: (
                line.account_id == self.ves_company_data["default_account_receivable"]
            )
        ).reconcile()

        caba_moves = invoice.tax_cash_basis_created_move_ids
        self.assertEqual(len(caba_moves), 1)
        self.assertEqual(caba_moves.state, "posted")
        self.assertAlmostEqual(caba_moves.alt_rate, 100.0, places=6)

        transition_lines = (invoice.line_ids + caba_moves.line_ids).filtered(
            lambda line: line.account_id == transition_account
        )
        self.assertEqual(len(transition_lines), 2)
        self.assertTrue(
            self.currency_usd.is_zero(sum(transition_lines.mapped("balance_alt")))
        )
