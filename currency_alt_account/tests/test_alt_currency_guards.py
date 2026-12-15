# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger

from .common import CurrencyAltAccountTestCommon


@tagged("post_install", "-at_install")
class TestAltCurrencyGuards(CurrencyAltAccountTestCommon):
    def test_noop_without_alt_currency(self):
        """Opt-out company stays a strict no-op, including in mixed-company batches."""
        self.assertFalse(self.opt_out_company.alt_currency_id)
        opt_out_move = (
            self.env["account.move"]
            .with_company(self.opt_out_company)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": self.company_data["default_journal_misc"].id,
                    "date": self.day_1,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Opt-out Dr",
                                "account_id": self.company_data[
                                    "default_account_expense"
                                ].id,
                                "balance": 500.0,
                            }
                        ),
                        Command.create(
                            {
                                "name": "Opt-out Cr",
                                "account_id": self.company_data[
                                    "default_account_revenue"
                                ].id,
                                "balance": -500.0,
                            }
                        ),
                    ],
                }
            )
        )
        ves_move = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {
                    "name": "VES Dr",
                    "account_id": self.ves_company_data["default_account_expense"].id,
                    "balance": 10000.0,
                },
                {
                    "name": "VES Cr",
                    "account_id": self.ves_company_data["default_account_revenue"].id,
                    "balance": -10000.0,
                },
            ],
        )
        (opt_out_move | ves_move).action_post()

        self.assertEqual(opt_out_move.alt_rate, 0.0)
        self.assertFalse(any(opt_out_move.line_ids.mapped("alt_source")))
        self.assertEqual(sum(opt_out_move.line_ids.mapped("balance_alt")), 0.0)

        self.assertAlmostEqual(ves_move.alt_rate, 100.0, places=6)
        self.assertEqual(set(ves_move.line_ids.mapped("alt_source")), {"converted"})

        rev_opt_out = opt_out_move._reverse_moves(cancel=True)
        self.assertEqual(rev_opt_out.alt_rate, 0.0)
        self.assertFalse(any(rev_opt_out.line_ids.mapped("alt_origin_line_id")))

    def test_non_manager_invoicing_user_can_post_invoice(self):
        """Non-manager invoicing user posts standard invoices without AccessError."""
        invoicing_user = new_test_user(
            self.env,
            login="alt_invoicing_user",
            groups="account.group_account_invoice",
            company_id=self.ves_company.id,
            company_ids=[Command.set([self.ves_company.id])],
        )
        self.env.invalidate_all()
        invoice = (
            self.env["account.move"]
            .with_user(invoicing_user)
            .with_company(self.ves_company)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.partner_a.id,
                    "journal_id": self.ves_company_data["default_journal_sale"].id,
                    "currency_id": self.currency_ves.id,
                    "invoice_date": self.day_1,
                    "date": self.day_1,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Standard line",
                                "account_id": self.ves_company_data[
                                    "default_account_revenue"
                                ].id,
                                "price_unit": 10000.0,
                            }
                        )
                    ],
                }
            )
        )
        invoice.action_post()
        self.assertEqual(invoice.state, "posted")
        self.assertAlmostEqual(invoice.alt_rate, 100.0, places=6)

    def test_missing_rate_raises_user_error_and_respects_root_global_and_postdated_warning(  # noqa: E501
        self,
    ):
        """Missing rate raises UserError; global/root work; post-dated warns."""
        zero_rate_cur = self.env["res.currency"].create(
            {
                "name": "XTS",
                "symbol": "XTS",
                "rounding": 0.01,
                "active": True,
            }
        )
        co_data = self.setup_other_company(
            name="Missing Rate Co", currency_id=self.currency_ves.id
        )
        co = co_data["company"]
        self.env.user.company_ids |= co
        co.alt_currency_id = zero_rate_cur

        move = (
            self.env["account.move"]
            .with_company(co)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": co_data["default_journal_misc"].id,
                    "date": self.day_1,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Dr",
                                "account_id": co_data["default_account_expense"].id,
                                "balance": 1000.0,
                            }
                        ),
                        Command.create(
                            {
                                "name": "Cr",
                                "account_id": co_data["default_account_revenue"].id,
                                "balance": -1000.0,
                            }
                        ),
                    ],
                }
            )
        )
        with self.assertRaises(UserError):
            move.action_post()

        # Global rate (company_id=False) satisfies lookup.
        self._set_currency_rate(self.currency_ves, self.day_1, 1.0, co)
        self._set_currency_rate(zero_rate_cur, self.day_2, 50.0, None)

        # Backdated move before earliest rate logs warning and uses earliest rate.
        with self.assertLogs(
            "odoo.addons.currency_alt_account.models.res_company", level="WARNING"
        ) as log_cm:
            move.action_post()
        self.assertAlmostEqual(move.alt_rate, 50.0, places=6)
        self.assertTrue(any("Post-dated" in msg for msg in log_cm.output))

        # Branch company inherits root company's rate.
        branch_cur = self.env["res.currency"].create(
            {
                "name": "XBR",
                "symbol": "XBR",
                "rounding": 0.01,
                "active": True,
            }
        )
        branch = self.env["res.company"].create(
            {
                "name": "VES Branch",
                "parent_id": self.ves_company.id,
                "currency_id": self.currency_ves.id,
                "alt_currency_id": branch_cur.id,
            }
        )
        self._set_currency_rate(branch_cur, self.day_1, 40.0, self.ves_company)
        self.assertAlmostEqual(branch._get_alt_rate(self.day_1), 40.0, places=6)

    def test_alt_currency_change_lock(self):
        """Changing or clearing alt_currency_id blocks after posted balance_alt != 0."""
        co_data = self.setup_other_company(
            name="Lock Test Co", currency_id=self.currency_ves.id
        )
        co = co_data["company"]
        self.env.user.company_ids |= co
        self._set_currency_rate(self.currency_ves, self.day_1, 1.0, co)
        self._set_currency_rate(self.currency_usd, self.day_1, 100.0, co)

        # Before any posted balance_alt != 0, switching alt_currency_id is allowed.
        co.alt_currency_id = self.currency_usd
        co.alt_currency_id = self.currency_eur
        co.alt_currency_id = self.currency_usd

        # Cannot set alt_currency_id == currency_id.
        with self.assertRaises(ValidationError):
            co.alt_currency_id = self.currency_ves

        move = (
            self.env["account.move"]
            .with_company(co)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": co_data["default_journal_misc"].id,
                    "date": self.day_1,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Dr",
                                "account_id": co_data["default_account_expense"].id,
                                "balance": 10000.0,
                            }
                        ),
                        Command.create(
                            {
                                "name": "Cr",
                                "account_id": co_data["default_account_revenue"].id,
                                "balance": -10000.0,
                            }
                        ),
                    ],
                }
            )
        )
        move.action_post()

        with self.assertRaises(UserError):
            co.alt_currency_id = self.currency_eur
        with self.assertRaises(UserError):
            co.alt_currency_id = False

    def test_alt_fx_journal_constraints_and_zero_balance_guard(self):
        """Non-fiscal alt_fx_journal_id enforces bidirectional and balance==0 guards."""
        exp_acc = self.ves_company_data["default_account_expense"]
        rev_acc = self.ves_company_data["default_account_revenue"]

        # 1. Non-general journal rejected.
        with self.assertRaises(ValidationError):
            self.ves_company.alt_fx_journal_id = self.ves_company_data[
                "default_journal_sale"
            ]

        # 2. Equal to currency_exchange_journal_id rejected from both sides.
        exch_journal = self.ves_company.currency_exchange_journal_id
        with self.assertRaises(ValidationError):
            self.ves_company.alt_fx_journal_id = exch_journal
        with self.assertRaises(ValidationError):
            self.ves_company.currency_exchange_journal_id = self.alt_fx_journal

        # 3. Cross-company journal rejected.
        with self.assertRaises(ValidationError):
            self.ves_company.alt_fx_journal_id = self.company_data[
                "default_journal_misc"
            ]

        # 4. Existing journal with posted non-zero Bs lines rejected.
        dirty_journal = self.env["account.journal"].create(
            {
                "name": "Dirty Misc",
                "code": "DRTY",
                "type": "general",
                "company_id": self.ves_company.id,
            }
        )
        self._create_ves_entry(
            journal=dirty_journal,
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 1000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -1000.0},
            ],
            post=True,
        )
        with self.assertRaises(ValidationError):
            self.ves_company.alt_fx_journal_id = dirty_journal

        # 5. Existing journal with alt_manual lines rejected.
        manual_journal = self.env["account.journal"].create(
            {
                "name": "Manual Misc",
                "code": "MANJ",
                "type": "general",
                "company_id": self.ves_company.id,
            }
        )
        self._create_ves_entry(
            journal=manual_journal,
            date=self.day_1,
            line_vals_list=[
                {
                    "name": "Dr",
                    "account_id": exp_acc.id,
                    "balance": 0.0,
                    "balance_alt": 10.0,
                },
                {
                    "name": "Cr",
                    "account_id": rev_acc.id,
                    "balance": 0.0,
                    "balance_alt": -10.0,
                },
            ],
            post=False,
        )
        with self.assertRaises(ValidationError):
            self.ves_company.alt_fx_journal_id = manual_journal

        # 6. Mutating journal type or company_id rejected.
        with self.assertRaises(ValidationError):
            self.alt_fx_journal.type = "sale"
        with self.assertRaises(ValidationError):
            self.alt_fx_journal.company_id = self.opt_out_company

        # 7. Manual edits inside alt_fx_journal_id rejected.
        with self.assertRaises(UserError):
            self._create_ves_entry(
                journal=self.alt_fx_journal,
                date=self.day_1,
                line_vals_list=[
                    {
                        "name": "Dr",
                        "account_id": exp_acc.id,
                        "balance": 0.0,
                        "balance_alt": 10.0,
                    },
                    {
                        "name": "Cr",
                        "account_id": rev_acc.id,
                        "balance": 0.0,
                        "balance_alt": -10.0,
                    },
                ],
            )

        # 8. Moving draft alt_manual entry into alt_fx_journal_id rejected.
        draft_manual = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {
                    "name": "Dr",
                    "account_id": exp_acc.id,
                    "balance": 0.0,
                    "balance_alt": 10.0,
                },
                {
                    "name": "Cr",
                    "account_id": rev_acc.id,
                    "balance": 0.0,
                    "balance_alt": -10.0,
                },
            ],
        )
        with self.assertRaises(ValidationError):
            draft_manual.journal_id = self.alt_fx_journal

        # 9. Moving draft alt_only entry out of alt_fx_journal_id rejected.
        draft_alt_only = self.env["account.move"]._create_alt_only_move(
            {
                "journal_id": self.alt_fx_journal.id,
                "date": self.day_1,
                "line_ids": [
                    Command.create(
                        {
                            "name": "Dr",
                            "account_id": exp_acc.id,
                            "currency_id": self.currency_ves.id,
                            "balance": 0.0,
                            "amount_currency": 0.0,
                            "balance_alt": 10.0,
                            "alt_source": "alt_only",
                        }
                    ),
                    Command.create(
                        {
                            "name": "Cr",
                            "account_id": rev_acc.id,
                            "currency_id": self.currency_ves.id,
                            "balance": 0.0,
                            "amount_currency": 0.0,
                            "balance_alt": -10.0,
                            "alt_source": "alt_only",
                        }
                    ),
                ],
            }
        )
        with self.assertRaises(ValidationError):
            draft_alt_only.journal_id = self.ves_company_data["default_journal_misc"]

        # 10. Posting any move in alt_fx_journal_id with balance != 0 rejected.
        nonzero_move = self._create_ves_entry(
            journal=self.alt_fx_journal,
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 100.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -100.0},
            ],
        )
        with self.assertRaises(UserError):
            nonzero_move.action_post()

        # 11. Unbalanced alt_only move in alt_fx_journal_id raises ValidationError.
        unbalanced_alt_only = self.env["account.move"]._create_alt_only_move(
            {
                "journal_id": self.alt_fx_journal.id,
                "date": self.day_1,
                "line_ids": [
                    Command.create(
                        {
                            "name": "Dr",
                            "account_id": exp_acc.id,
                            "currency_id": self.currency_ves.id,
                            "balance": 0.0,
                            "amount_currency": 0.0,
                            "balance_alt": 10.0,
                            "alt_source": "alt_only",
                        }
                    ),
                    Command.create(
                        {
                            "name": "Cr",
                            "account_id": rev_acc.id,
                            "currency_id": self.currency_ves.id,
                            "balance": 0.0,
                            "amount_currency": 0.0,
                            "balance_alt": -9.0,
                            "alt_source": "alt_only",
                        }
                    ),
                ],
            }
        )
        with self.assertRaises(ValidationError):
            unbalanced_alt_only.action_post()

        # 12. Balanced alt_only move posts cleanly.
        draft_alt_only.action_post()
        self.assertEqual(draft_alt_only.state, "posted")
        self.assertAlmostEqual(draft_alt_only.alt_rate, 100.0, places=6)
        self.assertEqual(
            set(draft_alt_only.line_ids.mapped("alt_source")), {"alt_only"}
        )

    def test_alt_manual_permissions_validation_and_draft_repost(self):
        """Manual alt amounts enforce RBAC, RPC tokens, balance, and copy rules."""
        exp_acc = self.ves_company_data["default_account_expense"]
        rev_acc = self.ves_company_data["default_account_revenue"]
        non_manager = new_test_user(
            self.env,
            login="alt_non_mgr",
            groups="account.group_account_user",
            company_id=self.ves_company.id,
            company_ids=[Command.set([self.ves_company.id])],
        )

        # 1. Non-manager cannot write non-zero balance_alt or alt_manual.
        draft_entry = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -10000.0},
            ],
        )
        non_mgr_line = (
            self.env["account.move.line"]
            .with_user(non_manager)
            .with_company(self.ves_company)
            .browse(draft_entry.line_ids[0].id)
        )
        with self.assertRaises(AccessError):
            non_mgr_line.write({"balance_alt": 50.0})
        with self.assertRaises(AccessError):
            non_mgr_line.write({"alt_manual": True})

        # 2. RPC context spoofing & system-field tampering rejected.
        with self.assertRaises(AccessError):
            draft_entry.with_context(alt_internal_write=True).write({"alt_rate": 99.0})
        with self.assertRaises(AccessError):
            draft_entry.line_ids[0].with_context(alt_internal_write=True).write(
                {"alt_source": "alt_only"}
            )
        with self.assertRaises(AccessError):
            self.env["account.move.line"].with_context(
                default_alt_source="alt_only", default_balance_alt=50.0
            ).create(
                {
                    "move_id": draft_entry.id,
                    "name": "Spoof",
                    "account_id": exp_acc.id,
                    "balance": 0.0,
                }
            )
        with self.assertRaises(AccessError):
            self.env["account.move"].with_context(
                default_alt_rate_origin_move_id=draft_entry.id
            ).create(
                {
                    "move_type": "entry",
                    "journal_id": self.ves_company_data["default_journal_misc"].id,
                    "date": self.day_1,
                }
            )

        # 3. No-op balance_alt=0.0 form save does not error or set alt_manual.
        self.env.invalidate_all()
        non_mgr_line.write({"balance_alt": 0.0})
        self.assertFalse(draft_entry.line_ids[0].sudo().alt_manual)

        # 4. OWL serialization sending alt_manual=False alongside non-zero balance_alt
        #    on create sets alt_manual=True, alt_source='manual'.
        owl_entry = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {
                    "name": "OWL Dr",
                    "account_id": exp_acc.id,
                    "balance": 10000.0,
                    "balance_alt": 80.0,
                    "alt_manual": False,
                },
                {
                    "name": "OWL Cr",
                    "account_id": rev_acc.id,
                    "balance": -10000.0,
                    "balance_alt": -80.0,
                    "alt_manual": False,
                },
            ],
        )
        self.assertTrue(all(owl_entry.line_ids.mapped("alt_manual")))
        self.assertEqual(set(owl_entry.line_ids.mapped("alt_source")), {"manual"})

        # 5. Balanced manual entry posts and survives button_draft + re-post.
        owl_entry.action_post()
        self.assertAlmostEqual(owl_entry.line_ids[0].balance_alt, 80.0, places=2)
        owl_entry.button_draft()
        owl_entry.date = self.day_2
        owl_entry.action_post()
        self.assertAlmostEqual(owl_entry.alt_rate, 125.0, places=6)
        self.assertAlmostEqual(owl_entry.line_ids[0].balance_alt, 80.0, places=2)
        self.assertEqual(set(owl_entry.line_ids.mapped("alt_source")), {"manual"})

        # 6. default_move_id pointing to posted move & move_id reassignment rejected.
        with self.assertRaises(UserError):
            self.env["account.move.line"].with_context(
                default_move_id=owl_entry.id
            ).create(
                {
                    "name": "Sneaky",
                    "account_id": exp_acc.id,
                    "balance": 0.0,
                    "balance_alt": 50.0,
                }
            )
        with self.assertRaises(UserError):
            draft_entry.line_ids[0].write(
                {"move_id": owl_entry.id, "balance_alt": 50.0}
            )

        # 7. Non-entry move and opt-out move reject manual balance_alt.
        draft_inv = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[{"price_unit": 1000.0}],
        )
        with self.assertRaises(UserError):
            draft_inv.invoice_line_ids.write({"balance_alt": 10.0})
        opt_out_draft = (
            self.env["account.move"]
            .with_company(self.opt_out_company)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": self.company_data["default_journal_misc"].id,
                    "date": self.day_1,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Dr",
                                "account_id": self.company_data[
                                    "default_account_expense"
                                ].id,
                                "balance": 100.0,
                            }
                        ),
                        Command.create(
                            {
                                "name": "Cr",
                                "account_id": self.company_data[
                                    "default_account_revenue"
                                ].id,
                                "balance": -100.0,
                            }
                        ),
                    ],
                }
            )
        )
        with self.assertRaises(UserError):
            opt_out_draft.line_ids[0].write({"balance_alt": 10.0})

        # 8. Unbalanced alt_manual raises ValidationError.
        owl_entry.button_draft()
        owl_entry.line_ids[0].write({"balance_alt": 90.0})
        with self.assertRaises(ValidationError):
            owl_entry.action_post()

        # 9. Non-zero balance_alt while clearing alt_manual raises ValidationError.
        with self.assertRaises(ValidationError):
            owl_entry.line_ids[0].write({"alt_manual": False, "balance_alt": 75.0})

        # 10. Unchecking alt_manual restores automatic computation on re-post.
        owl_entry.line_ids.write({"alt_manual": False})
        owl_entry.action_post()
        self.assertEqual(set(owl_entry.line_ids.mapped("alt_source")), {"converted"})
        self.assertAlmostEqual(
            abs(owl_entry.line_ids[0].balance_alt), 80.0, places=2
        )  # 10,000 / 125

        # 11. copy() resets alt_* fields and strips alt_rounding lines.
        invoice = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[{"price_unit": 10000.0}],
        )
        prod_line = invoice.invoice_line_ids
        aml_cls = type(self.env["account.move.line"])
        with (
            patch.object(
                aml_cls,
                "_compute_line_alt_amount",
                lambda line_self: -90.0 if line_self.id == prod_line.id else None,
            ),
            mute_logger("odoo.addons.currency_alt_account.models.account_move"),
        ):
            invoice.action_post()
        self.assertTrue(
            invoice.line_ids.filtered(lambda l: l.display_type == "alt_rounding")
        )
        copied = invoice.copy()
        self.assertEqual(copied.alt_rate, 0.0)
        self.assertFalse(copied.alt_rate_origin_move_id)
        self.assertFalse(
            copied.line_ids.filtered(lambda l: l.display_type == "alt_rounding")
        )
        self.assertFalse(any(copied.line_ids.mapped("alt_manual")))
        self.assertFalse(any(copied.line_ids.mapped("alt_origin_line_id")))

    def test_alt_rate_from_move_id_persisted_and_non_leaking(self):
        """alt_rate_from_move_id persists, validates, and strips on cascade."""
        origin = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[{"price_unit": 10000.0}],
            post=True,
        )
        exp_acc = self.ves_company_data["default_account_expense"]
        rev_acc = self.ves_company_data["default_account_revenue"]

        # Persisted on create().
        created = (
            self.env["account.move"]
            .with_company(self.ves_company)
            .with_context(alt_rate_from_move_id=origin.id)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": self.ves_company_data["default_journal_misc"].id,
                    "date": self.day_2,
                    "line_ids": [
                        Command.create(
                            {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0}
                        ),
                        Command.create(
                            {
                                "name": "Cr",
                                "account_id": rev_acc.id,
                                "balance": -10000.0,
                            }
                        ),
                    ],
                }
            )
        )
        self.assertEqual(created.alt_rate_origin_move_id, origin)
        created.action_post()
        self.assertAlmostEqual(created.alt_rate, 100.0, places=6)

        # Survives button_draft + re-post without context.
        created.button_draft()
        created.action_post()
        self.assertAlmostEqual(created.alt_rate, 100.0, places=6)

        # Persisted on _post() when not provided at create().
        posted_via_ctx = self._create_ves_entry(
            date=self.day_2,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -10000.0},
            ],
        )
        posted_via_ctx.with_context(alt_rate_from_move_id=origin.id).action_post()
        self.assertEqual(posted_via_ctx.alt_rate_origin_move_id, origin)
        self.assertAlmostEqual(posted_via_ctx.alt_rate, 100.0, places=6)

        # Invalid IDs: 0, nonexistent, self-ID, cross-company ID (same VES/USD).
        bad_move = self._create_ves_entry(
            date=self.day_2,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 1000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -1000.0},
            ],
        )
        for bad_id in (0, 999999999, bad_move.id):
            with self.assertRaises(ValidationError):
                bad_move.with_context(alt_rate_from_move_id=bad_id).action_post()

        other_ves_data = self.setup_other_company(
            name="Other VES USD Co", currency_id=self.currency_ves.id
        )
        other_ves = other_ves_data["company"]
        self.env.user.company_ids |= other_ves
        self._set_currency_rate(self.currency_ves, self.day_1, 1.0, other_ves)
        self._set_currency_rate(self.currency_usd, self.day_1, 100.0, other_ves)
        other_ves.alt_currency_id = self.currency_usd
        other_move = (
            self.env["account.move"]
            .with_company(other_ves)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": other_ves_data["default_journal_misc"].id,
                    "date": self.day_1,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Dr",
                                "account_id": other_ves_data[
                                    "default_account_expense"
                                ].id,
                                "balance": 1000.0,
                            }
                        ),
                        Command.create(
                            {
                                "name": "Cr",
                                "account_id": other_ves_data[
                                    "default_account_revenue"
                                ].id,
                                "balance": -1000.0,
                            }
                        ),
                    ],
                }
            )
        )
        other_move.action_post()
        with self.assertRaises(ValidationError):
            bad_move.with_context(alt_rate_from_move_id=other_move.id).action_post()

        # Non-leakage: alt_rate_from_move_id is stripped before cascading _post()
        # calls and ignored on non-entry moves.
        cascading_move = self._create_ves_entry(
            date=self.day_3,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 20000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -20000.0},
            ],
        )
        parent_entry = self._create_ves_entry(
            date=self.day_2,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -10000.0},
            ],
        )
        observed_ctx = []
        am_cls = type(self.env["account.move"])
        orig_create_cogs = am_cls._create_cogs_lines

        def spy_create_cogs(move_self):
            observed_ctx.append(move_self.env.context.get("alt_rate_from_move_id"))
            if move_self == parent_entry and cascading_move.state == "draft":
                cascading_move.with_env(move_self.env)._post(soft=False)
            return orig_create_cogs(move_self)

        with patch.object(am_cls, "_create_cogs_lines", spy_create_cogs):
            parent_entry.with_context(alt_rate_from_move_id=origin.id).action_post()

        self.assertEqual(parent_entry.alt_rate_origin_move_id, origin)
        self.assertAlmostEqual(parent_entry.alt_rate, 100.0, places=6)
        self.assertTrue(observed_ctx and all(val is False for val in observed_ctx))
        self.assertFalse(cascading_move.alt_rate_origin_move_id)
        self.assertAlmostEqual(cascading_move.alt_rate, 200.0, places=6)

        # Non-entry moves ignore alt_rate_from_move_id even if passed in context.
        inv_with_ctx = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_2,
            line_specs=[{"price_unit": 12500.0}],
        )
        inv_with_ctx.with_context(alt_rate_from_move_id=origin.id).action_post()
        self.assertFalse(inv_with_ctx.alt_rate_origin_move_id)
        self.assertAlmostEqual(inv_with_ctx.alt_rate, 125.0, places=6)

    def test_f1_to_f2_internal_contracts_and_context_sanitization(self):
        """Locked F1->F2 helpers enforce sentinels, sanitization, and input guards."""
        exp_acc = self.ves_company_data["default_account_expense"]
        rev_acc = self.ves_company_data["default_account_revenue"]
        origin = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[{"price_unit": 10000.0}],
            post=True,
        )

        # 1. _with_alt_exchange_move_context initializes entry lines to fx / 0.0.
        exch_entry = self._create_ves_entry(
            date=self.day_2,
            line_vals_list=[
                {"name": "Exch Dr", "account_id": exp_acc.id, "balance": 2500.0},
                {"name": "Exch Cr", "account_id": rev_acc.id, "balance": -2500.0},
            ],
        )
        scoped = self.env["account.move"]._with_alt_exchange_move_context(exch_entry)
        scoped._post(soft=False)
        self.assertEqual(set(exch_entry.line_ids.mapped("alt_source")), {"fx"})
        self.assertEqual(set(exch_entry.line_ids.mapped("balance_alt")), {0.0})

        # 2. Spoofed boolean alt_creating_exchange_move=True is ignored -> converted.
        spoofed_entry = self._create_ves_entry(
            date=self.day_2,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 2500.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -2500.0},
            ],
        )
        spoofed_entry.with_context(alt_creating_exchange_move=True).action_post()
        self.assertEqual(
            set(spoofed_entry.line_ids.mapped("alt_source")), {"converted"}
        )
        self.assertAlmostEqual(
            abs(spoofed_entry.line_ids[0].balance_alt), 20.0, places=2
        )

        # 3. _with_alt_exchange_move_context does not apply to invoices or reversals.
        inv = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_2,
            line_specs=[{"price_unit": 12500.0}],
        )
        self.env["account.move"]._with_alt_exchange_move_context(inv)._post(soft=False)
        self.assertEqual(
            set(
                inv.line_ids.filtered(
                    lambda l: l.display_type in ("product", "payment_term")
                ).mapped("alt_source")
            ),
            {"converted"},
        )
        rev_entry = spoofed_entry._reverse_moves(
            default_values_list=[{"date": self.day_3}], cancel=False
        )
        self.env["account.move"]._with_alt_exchange_move_context(rev_entry)._post(
            soft=False
        )
        self.assertEqual(set(rev_entry.line_ids.mapped("alt_source")), {"reversal"})

        # 4. _create_alt_only_move strips hostile default_alt_* / alt_rate_from_move_id
        #    and rejects invalid move_type, state, or journal.
        hostile_ctx = {
            "default_move_type": "out_invoice",
            "default_state": "posted",
            "default_alt_rate_origin_move_id": origin.id,
            "default_alt_manual": True,
            "alt_rate_from_move_id": origin.id,
        }
        alt_only = (
            self.env["account.move"]
            .with_context(**hostile_ctx)
            ._create_alt_only_move(
                {
                    "journal_id": self.alt_fx_journal.id,
                    "date": self.day_2,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Alt Dr",
                                "account_id": exp_acc.id,
                                "currency_id": self.currency_ves.id,
                                "balance": 0.0,
                                "amount_currency": 0.0,
                                "balance_alt": 15.0,
                                "alt_source": "alt_only",
                            }
                        ),
                        Command.create(
                            {
                                "name": "Alt Cr",
                                "account_id": rev_acc.id,
                                "currency_id": self.currency_ves.id,
                                "balance": 0.0,
                                "amount_currency": 0.0,
                                "balance_alt": -15.0,
                                "alt_source": "alt_only",
                            }
                        ),
                    ],
                }
            )
        )
        self.assertEqual(alt_only.move_type, "entry")
        self.assertEqual(alt_only.state, "draft")
        self.assertFalse(alt_only.alt_rate_origin_move_id)
        self.assertFalse(any(alt_only.line_ids.sudo().mapped("alt_manual")))
        # Post on clean env (hostile_ctx was only passed to _create_alt_only_move).
        alt_only.with_env(self.env).action_post()
        self.assertAlmostEqual(alt_only.alt_rate, 125.0, places=6)

        with self.assertRaises(UserError):
            self.env["account.move"]._create_alt_only_move(
                {
                    "move_type": "out_invoice",
                    "journal_id": self.alt_fx_journal.id,
                }
            )
        with self.assertRaises(UserError):
            self.env["account.move"]._create_alt_only_move(
                {
                    "state": "posted",
                    "journal_id": self.alt_fx_journal.id,
                }
            )
        with self.assertRaises(UserError):
            self.env["account.move"]._create_alt_only_move(
                {
                    "journal_id": self.ves_company_data["default_journal_misc"].id,
                }
            )

        # 5. _write_alt_amounts rejects unknown keys and foreign line IDs.
        with self.assertRaises(ValueError):
            exch_entry._write_alt_amounts(
                {exch_entry.line_ids[0].id: {"alt_manual": True}}
            )
        with self.assertRaises(ValueError):
            exch_entry._write_alt_amounts(
                {spoofed_entry.line_ids[0].id: {"balance_alt": 1.0}}
            )

        # 6. Returned recordsets never leak internal sentinel tokens into env.context.
        sentinel_keys = (
            "alt_internal_write",
            "alt_reversing_moves",
            "alt_skip_check_balanced_recompute",
        )
        for key in sentinel_keys:
            self.assertNotIn(key, alt_only.env.context)
            self.assertNotIn(key, rev_entry.env.context)
            self.assertNotIn(key, exch_entry.env.context)

        # 7. _reverse_moves strips alt_rate_from_move_id so reversed_entry_id wins.
        day3_entry = self._create_ves_entry(
            date=self.day_3,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 20000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -20000.0},
            ],
            post=True,
        )
        self.assertAlmostEqual(day3_entry.alt_rate, 200.0, places=6)
        rev_with_ctx = day3_entry.with_context(
            alt_rate_from_move_id=origin.id
        )._reverse_moves(default_values_list=[{"date": self.day_4}], cancel=True)
        self.assertFalse(rev_with_ctx.alt_rate_origin_move_id)
        self.assertAlmostEqual(rev_with_ctx.alt_rate, 200.0, places=6)
        for key in sentinel_keys:
            self.assertNotIn(key, rev_with_ctx.env.context)

    def test_ir_default_injection_blocked_and_neutralized(self):
        """Personal ir.default records cannot bypass create() guards."""
        exp_acc = self.ves_company_data["default_account_expense"]
        rev_acc = self.ves_company_data["default_account_revenue"]
        origin = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[{"price_unit": 10000.0}],
            post=True,
        )
        non_manager = new_test_user(
            self.env,
            login="alt_ir_default_user",
            groups="account.group_account_user",
            company_id=self.ves_company.id,
            company_ids=[Command.set([self.ves_company.id])],
        )
        ir_default = (
            self.env["ir.default"].with_user(non_manager).with_company(self.ves_company)
        )
        move_model = (
            self.env["account.move"]
            .with_user(non_manager)
            .with_company(self.ves_company)
        )
        line_model = (
            self.env["account.move.line"]
            .with_user(non_manager)
            .with_company(self.ves_company)
        )

        # 1. Personal ir.default on account.move.alt_rate_origin_move_id blocked.
        ir_default.set(
            "account.move",
            "alt_rate_origin_move_id",
            origin.id,
            user_id=True,
        )
        try:
            self.env.invalidate_all()
            with self.assertRaises(AccessError):
                move_model.create(
                    {
                        "move_type": "entry",
                        "journal_id": self.ves_company_data["default_journal_misc"].id,
                        "date": self.day_2,
                    }
                )
            # _create_alt_only_move neutralizes personal ir.default on account.move.
            alt_only = (
                self.env["account.move"]
                .with_user(non_manager)
                .with_company(self.ves_company)
                ._create_alt_only_move(
                    {
                        "journal_id": self.alt_fx_journal.id,
                        "date": self.day_2,
                        "line_ids": [
                            Command.create(
                                {
                                    "name": "Alt Dr",
                                    "account_id": exp_acc.id,
                                    "currency_id": self.currency_ves.id,
                                    "balance": 0.0,
                                    "amount_currency": 0.0,
                                    "balance_alt": 10.0,
                                    "alt_source": "alt_only",
                                }
                            ),
                            Command.create(
                                {
                                    "name": "Alt Cr",
                                    "account_id": rev_acc.id,
                                    "currency_id": self.currency_ves.id,
                                    "balance": 0.0,
                                    "amount_currency": 0.0,
                                    "balance_alt": -10.0,
                                    "alt_source": "alt_only",
                                }
                            ),
                        ],
                    }
                )
            )
            self.assertFalse(alt_only.alt_rate_origin_move_id)
            self.assertEqual(alt_only.alt_rate, 0.0)
        finally:
            self.env["ir.default"].sudo().search(
                [("user_id", "=", non_manager.id)]
            ).unlink()

        # 2. Personal ir.default on account.move.line.alt_source / balance_alt blocked.
        draft_move = self._create_ves_entry(
            date=self.day_2,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 1000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -1000.0},
            ],
        )
        ir_default.set("account.move.line", "alt_source", "alt_only", user_id=True)
        try:
            self.env.invalidate_all()
            with self.assertRaises(AccessError):
                line_model.create(
                    {
                        "move_id": draft_move.id,
                        "name": "Injected source",
                        "account_id": exp_acc.id,
                        "balance": 0.0,
                    }
                )
        finally:
            self.env["ir.default"].sudo().search(
                [("user_id", "=", non_manager.id)]
            ).unlink()

        ir_default.set("account.move.line", "balance_alt", 50.0, user_id=True)
        try:
            self.env.invalidate_all()
            with self.assertRaises(AccessError):
                line_model.create(
                    {
                        "move_id": draft_move.id,
                        "name": "Injected balance_alt",
                        "account_id": exp_acc.id,
                        "balance": 0.0,
                    }
                )
        finally:
            self.env["ir.default"].sudo().search(
                [("user_id", "=", non_manager.id)]
            ).unlink()

        # 3. _append_alt_rounding_line neutralizes hostile context defaults and
        #    personal ir.default on alt_origin_line_id.
        inv_fallback = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[{"price_unit": 10000.0}],
        )
        prod_line = inv_fallback.invoice_line_ids
        aml_cls = type(self.env["account.move.line"])
        ir_default.set(
            "account.move.line",
            "alt_origin_line_id",
            origin.line_ids[0].id,
            user_id=True,
        )
        try:
            self.env.invalidate_all()
            with (
                patch.object(
                    aml_cls,
                    "_compute_line_alt_amount",
                    lambda line_self: -95.0 if line_self.id == prod_line.id else None,
                ),
                mute_logger("odoo.addons.currency_alt_account.models.account_move"),
            ):
                move_model.browse(inv_fallback.id).with_context(
                    default_alt_manual=True,
                    default_alt_origin_line_id=origin.line_ids[0].id,
                ).action_post()
            rounding_line = inv_fallback.line_ids.filtered(
                lambda l: l.display_type == "alt_rounding"
            )
            self.assertEqual(len(rounding_line), 1)
            self.assertFalse(rounding_line.sudo().alt_manual)
            self.assertFalse(rounding_line.alt_origin_line_id)
            self.assertEqual(rounding_line.alt_source, "alt_only")
        finally:
            self.env["ir.default"].sudo().search(
                [("user_id", "=", non_manager.id)]
            ).unlink()

        # 4. Non-manager _create_alt_only_move neutralizes global ir.default on
        #    alt_manual=True and personal ir.default on omitted-key note lines.
        self.env["ir.default"].sudo().set(
            "account.move.line", "alt_manual", True, user_id=False
        )
        ir_default.set("account.move.line", "balance_alt", 77.0, user_id=True)
        ir_default.set("account.move.line", "alt_source", "manual", user_id=True)
        try:
            self.env.invalidate_all()
            alt_only_with_note = (
                self.env["account.move"]
                .with_user(non_manager)
                .with_company(self.ves_company)
                ._create_alt_only_move(
                    {
                        "journal_id": self.alt_fx_journal.id,
                        "date": self.day_2,
                        "line_ids": [
                            Command.create(
                                {
                                    "name": "Note line",
                                    "display_type": "line_note",
                                }
                            ),
                            Command.create(
                                {
                                    "name": "Alt Dr",
                                    "account_id": exp_acc.id,
                                    "currency_id": self.currency_ves.id,
                                    "balance": 0.0,
                                    "amount_currency": 0.0,
                                    "balance_alt": 10.0,
                                    "alt_source": "alt_only",
                                }
                            ),
                            Command.create(
                                {
                                    "name": "Alt Cr",
                                    "account_id": rev_acc.id,
                                    "currency_id": self.currency_ves.id,
                                    "balance": 0.0,
                                    "amount_currency": 0.0,
                                    "balance_alt": -10.0,
                                    "alt_source": "alt_only",
                                }
                            ),
                        ],
                    }
                )
            )
            note_line = alt_only_with_note.line_ids.filtered(
                lambda l: l.display_type == "line_note"
            )
            self.assertFalse(
                any(alt_only_with_note.line_ids.sudo().mapped("alt_manual"))
            )
            self.assertEqual(note_line.balance_alt, 0.0)
            self.assertFalse(note_line.alt_source)
            alt_only_with_note.with_env(self.env).action_post()
            self.assertEqual(alt_only_with_note.state, "posted")
        finally:
            self.env["ir.default"].sudo().search(
                [
                    "|",
                    ("user_id", "=", non_manager.id),
                    ("field_id.name", "=", "alt_manual"),
                ]
            ).unlink()

    def test_posted_zero_bs_alt_lines_unlink_and_edge_branches(self):
        """Cover posted zero-Bs unlink, direct write post, topo sort, FX, hashed."""
        exp_acc = self.ves_company_data["default_account_expense"]
        rev_acc = self.ves_company_data["default_account_revenue"]

        # 1. Posted alt_only lines (balance == 0, balance_alt != 0) cannot be unlinked
        #    without force_delete, and respect fiscal lock dates even with force_delete.
        alt_only = self.env["account.move"]._create_alt_only_move(
            {
                "journal_id": self.alt_fx_journal.id,
                "date": self.day_1,
                "line_ids": [
                    Command.create(
                        {
                            "name": "Alt Dr",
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
                            "name": "Alt Cr",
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
        with self.assertRaises(UserError):
            alt_only.line_ids.unlink()
        self.ves_company.fiscalyear_lock_date = self.day_2
        try:
            with self.assertRaises(UserError):
                alt_only.line_ids.with_context(force_delete=True).unlink()
        finally:
            self.ves_company.fiscalyear_lock_date = False

        # 2. Direct write({"state": "posted", ...}): rejects unmodifiable posted fields
        #    and succeeds with allowed pre_vals.
        direct_move = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -10000.0},
            ],
        )
        with self.assertRaises(UserError):
            direct_move.write({"state": "posted", "date": self.day_2})
        direct_move.write({"state": "posted", "ref": "DIRECT-POST"})
        self.assertEqual(direct_move.ref, "DIRECT-POST")
        self.assertAlmostEqual(direct_move.alt_rate, 100.0, places=6)
        self.assertEqual(set(direct_move.line_ids.mapped("alt_source")), {"converted"})

        # 3. Topological batch ordering when dependent precedes origin in recordset.
        batch_origin = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -10000.0},
            ],
        )
        batch_dep = (
            self.env["account.move"]
            .with_company(self.ves_company)
            .with_context(alt_rate_from_move_id=batch_origin.id)
            .create(
                {
                    "move_type": "entry",
                    "journal_id": self.ves_company_data["default_journal_misc"].id,
                    "date": self.day_3,
                    "line_ids": [
                        Command.create(
                            {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0}
                        ),
                        Command.create(
                            {
                                "name": "Cr",
                                "account_id": rev_acc.id,
                                "balance": -10000.0,
                            }
                        ),
                    ],
                }
            )
        )
        (batch_dep.with_env(self.env) | batch_origin).action_post()
        self.assertAlmostEqual(batch_origin.alt_rate, 100.0, places=6)
        self.assertAlmostEqual(batch_dep.alt_rate, 100.0, places=6)

        # 4. Missing FX exchange account raises UserError when fallback line is needed.
        inv_missing_fx = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_1,
            line_specs=[{"price_unit": 10000.0}],
        )
        prod_line = inv_missing_fx.invoice_line_ids
        aml_cls = type(self.env["account.move.line"])
        orig_income_fx = self.ves_company.income_currency_exchange_account_id
        self.ves_company.income_currency_exchange_account_id = False
        try:
            with (
                patch.object(
                    aml_cls,
                    "_compute_line_alt_amount",
                    lambda line_self: -95.0 if line_self.id == prod_line.id else None,
                ),
                self.assertRaises(UserError),
            ):
                inv_missing_fx.action_post()
        finally:
            self.ves_company.income_currency_exchange_account_id = orig_income_fx

        # 5. Hashed move mutated in _check_balanced with unabsorbable delta raises
        #    ValidationError (allow_rounding_line=False).
        hashed_journal = self.env["account.journal"].create(
            {
                "name": "Hashed Misc",
                "code": "HASHM",
                "type": "general",
                "company_id": self.ves_company.id,
                "restrict_mode_hash_table": True,
            }
        )
        hashed_move = self._create_ves_entry(
            journal=hashed_journal,
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -10000.0},
            ],
            post=True,
        )
        self.assertTrue(hashed_move.inalterable_hash)
        with (
            patch.object(
                aml_cls,
                "_compute_line_alt_amount",
                lambda line_self: (
                    50.0
                    if line_self.move_id == hashed_move and line_self.balance > 0
                    else None
                ),
            ),
            self.assertRaises(ValidationError),
        ):
            self.env["account.move.line"].with_context(skip_readonly_check=True).create(
                [
                    {
                        "move_id": hashed_move.id,
                        "name": "Extra Dr",
                        "account_id": exp_acc.id,
                        "balance": 1000.0,
                    },
                    {
                        "move_id": hashed_move.id,
                        "name": "Extra Cr",
                        "account_id": rev_acc.id,
                        "balance": -1000.0,
                    },
                ]
            )

    def test_precommit_balance_and_sign_invariant_guards(self):
        """cr.precommit catches unbalanced, moved, uncomputed, and sign writes."""
        exp_acc = self.ves_company_data["default_account_expense"]
        rev_acc = self.ves_company_data["default_account_revenue"]

        # 1. Unbalanced balance_alt via _write_alt_amounts fails at precommit.
        m_unbal = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr", "account_id": rev_acc.id, "balance": -10000.0},
            ],
            post=True,
        )
        with (
            mute_logger("odoo.addons.currency_alt_account.models.account_move"),
            self.assertRaisesRegex(ValidationError, "unbalanced"),
        ):
            m_unbal._write_alt_amounts({m_unbal.line_ids[0].id: {"balance_alt": 99.0}})
            self.env.cr.precommit.run()
        self.env.cr.precommit.clear()

        # 2. Reassigning a posted line's move_id under check_move_validity=False.
        m_a = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr A", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr A", "account_id": rev_acc.id, "balance": -10000.0},
            ],
            post=True,
        )
        m_b = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {"name": "Dr B", "account_id": exp_acc.id, "balance": 10000.0},
                {"name": "Cr B", "account_id": rev_acc.id, "balance": -10000.0},
            ],
            post=True,
        )
        with (
            mute_logger("odoo.addons.currency_alt_account.models.account_move"),
            self.assertRaisesRegex(ValidationError, "unbalanced"),
        ):
            m_a.line_ids[0].with_context(
                check_move_validity=False,
                skip_readonly_check=True,
                skip_account_move_synchronization=True,
            ).write({"move_id": m_b.id})
            self.env.cr.precommit.run()
        self.env.cr.precommit.clear()

        # 3. Uncomputed line (alt_source=NULL) on posted move with alt_rate != 0.
        with self.assertRaisesRegex(ValidationError, "uncomputed"):
            self.env["account.move.line"].with_context(
                check_move_validity=False,
                skip_readonly_check=True,
                skip_account_move_synchronization=True,
            ).create(
                {
                    "move_id": m_a.id,
                    "name": "Uncomputed",
                    "account_id": exp_acc.id,
                    "balance": 0.0,
                }
            )
            self.env.cr.precommit.run()
        self.env.cr.precommit.clear()

        # 4. Sign-violating write (opposite sign to legal balance on 'converted' lines).
        with self.assertRaisesRegex(ValidationError, "sign invariant"):
            m_a._write_alt_amounts(
                {
                    m_a.line_ids[0].id: {
                        "balance_alt": -100.0,
                        "alt_source": "converted",
                    },
                    m_a.line_ids[1].id: {
                        "balance_alt": 100.0,
                        "alt_source": "converted",
                    },
                }
            )
            self.env.cr.precommit.run()
        self.env.cr.precommit.clear()

        # 5. account.move.line.create() adding balanced lines onto posted move
        #    triggers synchronous _check_balanced recomputation.
        added = (
            self.env["account.move.line"]
            .with_context(skip_readonly_check=True)
            .create(
                [
                    {
                        "move_id": m_b.id,
                        "name": "Added Dr",
                        "account_id": exp_acc.id,
                        "balance": 5000.0,
                    },
                    {
                        "move_id": m_b.id,
                        "name": "Added Cr",
                        "account_id": rev_acc.id,
                        "balance": -5000.0,
                    },
                ]
            )
        )
        self.assertEqual(set(added.mapped("alt_source")), {"converted"})
        self.assertAlmostEqual(added[0].balance_alt, 50.0, places=2)
        self.assertAlmostEqual(added[1].balance_alt, -50.0, places=2)

    def test_hash_table_compatibility_and_cogs_and_storno(self):
        """Hash-table journal + COGS (converted & stock hook + rounding) + storno."""
        self.ves_company.account_storno = True
        sale_journal = self.ves_company_data["default_journal_sale"]
        sale_journal.restrict_mode_hash_table = True
        exp_acc = self.ves_company_data["default_account_expense"]
        rev_acc = self.ves_company_data["default_account_revenue"]

        # 1. Invoice with 3-line COGS converted + rounding at 300 Bs/USD.
        invoice_conv = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_4,
            line_specs=[{"name": "COGS Converted", "price_unit": 6000.0}],
        )

        def fake_cogs_vals_conv(move_self):
            return [
                {
                    "move_id": move_self.id,
                    "name": "COGS Dr 1",
                    "account_id": exp_acc.id,
                    "display_type": "cogs",
                    "balance": 1000.0,
                },
                {
                    "move_id": move_self.id,
                    "name": "COGS Dr 2",
                    "account_id": exp_acc.id,
                    "display_type": "cogs",
                    "balance": 1000.0,
                },
                {
                    "move_id": move_self.id,
                    "name": "COGS Dr 3",
                    "account_id": exp_acc.id,
                    "display_type": "cogs",
                    "balance": 1000.0,
                },
                {
                    "move_id": move_self.id,
                    "name": "Stock Cr",
                    "account_id": rev_acc.id,
                    "display_type": "cogs",
                    "balance": -3000.0,
                },
            ]

        am_cls = type(self.env["account.move"])
        with patch.object(am_cls, "_get_cogs_lines_vals", fake_cogs_vals_conv):
            invoice_conv.action_post()

        self.assertTrue(invoice_conv.inalterable_hash)
        cogs_lines = invoice_conv.line_ids.filtered(lambda l: l.display_type == "cogs")
        self.assertEqual(len(cogs_lines), 4)
        self.assertEqual(set(cogs_lines.mapped("alt_source")), {"converted"})
        self.assertTrue(
            self.currency_usd.is_zero(sum(cogs_lines.mapped("balance_alt")))
        )

        # 2. Invoice with COGS supplied via _compute_lines_alt_amounts() -> 'stock'.
        invoice_stock = self._create_ves_invoice(
            currency=self.currency_ves,
            invoice_date=self.day_2,
            line_specs=[{"name": "COGS Stock", "price_unit": 12500.0}],
        )

        def fake_cogs_vals_stock(move_self):
            return [
                {
                    "move_id": move_self.id,
                    "name": "COGS Stock Dr",
                    "account_id": exp_acc.id,
                    "display_type": "cogs",
                    "balance": 5000.0,
                },
                {
                    "move_id": move_self.id,
                    "name": "COGS Stock Cr",
                    "account_id": rev_acc.id,
                    "display_type": "cogs",
                    "balance": -5000.0,
                },
            ]

        aml_cls = type(self.env["account.move.line"])

        def fake_batch_stock(lines_self):
            res = {}
            for line in lines_self:
                if line.display_type == "cogs":
                    res[line.id] = 45.0 if line.balance > 0 else -45.0
            return res

        with (
            patch.object(am_cls, "_get_cogs_lines_vals", fake_cogs_vals_stock),
            patch.object(aml_cls, "_compute_lines_alt_amounts", fake_batch_stock),
        ):
            invoice_stock.action_post()

        stock_cogs = invoice_stock.line_ids.filtered(lambda l: l.display_type == "cogs")
        self.assertEqual(set(stock_cogs.mapped("alt_source")), {"stock"})
        self.assertAlmostEqual(
            stock_cogs.filtered(lambda l: l.balance > 0).balance_alt, 45.0, places=2
        )

        # 3. Storno signs on debit_alt / credit_alt.
        storno_entry = self._create_ves_entry(
            date=self.day_1,
            line_vals_list=[
                {
                    "name": "Storno Dr",
                    "account_id": exp_acc.id,
                    "balance": -10000.0,
                    "is_storno": True,
                },
                {
                    "name": "Storno Cr",
                    "account_id": rev_acc.id,
                    "balance": 10000.0,
                    "is_storno": True,
                },
            ],
            post=True,
        )
        neg_line = storno_entry.line_ids.filtered(lambda l: l.name == "Storno Dr")
        pos_line = storno_entry.line_ids.filtered(lambda l: l.name == "Storno Cr")
        self.assertAlmostEqual(neg_line.debit_alt, -100.0, places=2)
        self.assertAlmostEqual(neg_line.credit_alt, 0.0, places=2)
        self.assertAlmostEqual(pos_line.debit_alt, 0.0, places=2)
        self.assertAlmostEqual(pos_line.credit_alt, -100.0, places=2)

    def test_posted_move_check_balanced_oca_edit_and_keep_fx(self):
        """OCA edit-mode nested _check_balanced and keep-mode FX absorption."""
        bank_journal = self.ves_company_data["default_journal_bank"]
        bank_acc = bank_journal.default_account_id
        suspense_acc = self.ves_company.account_journal_suspense_account_id
        ar_acc = self.ves_company_data["default_account_receivable"]
        fx_expense_acc = self.ves_company.expense_currency_exchange_account_id

        # 1. OCA edit mode: already-posted bank move mutated in two steps inside
        #    outer `with move._check_balanced(container):`.
        bank_move = self._create_ves_entry(
            journal=bank_journal,
            date=self.day_2,
            line_vals_list=[
                {
                    "name": "Bank USD leg",
                    "account_id": bank_acc.id,
                    "currency_id": self.currency_usd.id,
                    "amount_currency": 100.0,
                    "balance": 12500.0,
                },
                {
                    "name": "Suspense",
                    "account_id": suspense_acc.id,
                    "currency_id": self.currency_usd.id,
                    "amount_currency": -100.0,
                    "balance": -12500.0,
                },
            ],
            post=True,
        )
        suspense_line = bank_move.line_ids.filtered(
            lambda l: l.account_id == suspense_acc
        )
        container = {"records": bank_move}
        with bank_move._check_balanced(container):
            bank_move.with_context(
                skip_readonly_check=True,
                force_delete=True,
            ).write({"line_ids": [Command.delete(suspense_line.id)]})
            self.env["account.move.line"].with_context(skip_readonly_check=True).create(
                [
                    {
                        "move_id": bank_move.id,
                        "name": "AR Replacement",
                        "account_id": ar_acc.id,
                        "partner_id": self.partner_a.id,
                        "currency_id": self.currency_usd.id,
                        "amount_currency": -95.0,
                        "balance": -11875.0,
                    },
                    {
                        "move_id": bank_move.id,
                        "name": "OCA FX Line",
                        "account_id": fx_expense_acc.id,
                        "currency_id": self.currency_usd.id,
                        "amount_currency": 0.0,
                        "balance": -625.0,
                    },
                ]
            )

        fx_line = bank_move.line_ids.filtered(lambda l: l.account_id == fx_expense_acc)
        self.assertEqual(fx_line.alt_source, "fx")
        self.assertAlmostEqual(fx_line.balance_alt, -5.0, places=2)
        self.assertTrue(
            self.currency_usd.is_zero(sum(bank_move.line_ids.mapped("balance_alt")))
        )

        # 2. OCA keep mode: separate bank-journal move with statement_line_id = False.
        keep_move = self._create_ves_entry(
            journal=bank_journal,
            date=self.day_2,
            line_vals_list=[
                {
                    "name": "Bank USD leg",
                    "account_id": bank_acc.id,
                    "currency_id": self.currency_usd.id,
                    "amount_currency": 100.0,
                    "balance": 12500.0,
                },
                {
                    "name": "AR leg",
                    "account_id": ar_acc.id,
                    "partner_id": self.partner_a.id,
                    "currency_id": self.currency_usd.id,
                    "amount_currency": -95.0,
                    "balance": -11875.0,
                },
                {
                    "name": "Keep FX Line",
                    "account_id": fx_expense_acc.id,
                    "currency_id": self.currency_usd.id,
                    "amount_currency": 0.0,
                    "balance": -625.0,
                },
            ],
            post=True,
        )
        self.assertFalse(keep_move.statement_line_id)
        keep_fx = keep_move.line_ids.filtered(lambda l: l.account_id == fx_expense_acc)
        self.assertEqual(keep_fx.alt_source, "fx")
        self.assertAlmostEqual(keep_fx.balance_alt, -5.0, places=2)
        self.assertTrue(
            self.currency_usd.is_zero(sum(keep_move.line_ids.mapped("balance_alt")))
        )
