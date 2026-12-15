# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from .common import CurrencyAltAccountTestCommon


@tagged("post_install", "-at_install", "-standard", "currency_account_compat")
class TestCurrencyAccountCompat(CurrencyAltAccountTestCommon):
    def test_scenario_05_coinstalled_currency_account_manual_line_rate(self):
        """Scenario 5 (co-installed): manual line rate leaves USD balance_alt intact."""
        self.assertIn(
            "manually_price_subtotal_currency",
            self.env["account.move.line"]._fields,
        )
        invoice = self._create_ves_invoice(
            currency=self.currency_usd,
            invoice_date=self.day_1,
            line_specs=[{"name": "Manual Rate USD Product", "price_unit": 100.0}],
        )
        product_line = invoice.invoice_line_ids
        product_line.write(
            {
                "price_subtotal_currency": 12000.0,
                "manually_price_subtotal_currency": True,
            }
        )
        invoice.action_post()

        self.assertAlmostEqual(invoice.alt_rate, 100.0, places=6)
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
