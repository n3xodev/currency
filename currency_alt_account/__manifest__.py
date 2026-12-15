# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

{
    "name": "Alternate Currency Accounting Core",
    "version": "20.0.1.0.0",
    "author": "n3xodev, Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/currency",
    "license": "AGPL-3",
    "category": "Accounting/Accounting",
    "summary": (
        "Persist historical alternate currency rates and amounts on journal entries"
    ),
    "depends": ["account", "currency_rate_update"],
    "data": [
        "views/res_config_settings_views.xml",
        "views/account_move_views.xml",
        "views/account_move_line_views.xml",
    ],
    "installable": True,
    "auto_install": False,
}
