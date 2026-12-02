from odoo.tests import tagged

from .common import TestPosPaymentCurrencyCommon


@tagged("post_install", "-at_install")
class TestPosReceiptCurrency(TestPosPaymentCurrencyCommon):
    def test_receipt_currency_field_loaded_in_pos_data(self):
        self.multi_currency_config.receipt_currency_id = self.eur_currency
        rows = self.env["pos.config"]._load_pos_data_read(
            self.multi_currency_config, self.multi_currency_config
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get("receipt_currency_id"), self.eur_currency.id)

    def test_res_config_settings_reads_and_writes_receipt_currency(self):
        settings = self.env["res.config.settings"].create(
            {
                "pos_config_id": self.multi_currency_config.id,
                "pos_receipt_currency_id": self.eur_currency.id,
            }
        )
        settings.execute()
        self.assertEqual(
            self.multi_currency_config.receipt_currency_id, self.eur_currency
        )

        settings_clear = self.env["res.config.settings"].create(
            {
                "pos_config_id": self.multi_currency_config.id,
                "pos_receipt_currency_id": False,
            }
        )
        settings_clear.execute()
        self.assertFalse(self.multi_currency_config.receipt_currency_id)

    def test_pos_config_and_settings_views_compile(self):
        self.env["pos.config"].get_view(
            view_id=self.env.ref("point_of_sale.pos_config_view_form").id
        )
        self.env["res.config.settings"].get_view(
            view_id=self.env.ref("point_of_sale.res_config_settings_view_form").id
        )
