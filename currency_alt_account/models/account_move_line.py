# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL, format_list
from odoo.tools.float_utils import float_compare, float_is_zero
from odoo.tools.sql import column_exists, create_column

from odoo.addons.account.models.account_move_line import _ignore_tax_lock_date

from .account_move import (
    _ALT_INTERNAL_WRITE_TOKEN,
    _ALT_REVERSING_MOVES_TOKEN,
    _PROTECTED_LINE_ALT_DEFAULT_KEYS,
)

_SYSTEM_LINE_ALT_FIELDS = frozenset(
    {"alt_source", "debit_alt", "credit_alt", "alt_origin_line_id"}
)
_ALL_PROTECTED_LINE_ALT_FIELDS = _SYSTEM_LINE_ALT_FIELDS | frozenset(
    {"balance_alt", "alt_manual"}
)
_PRECOMMIT_TRIGGER_LINE_FIELDS = frozenset(
    {
        "balance",
        "balance_alt",
        "debit",
        "credit",
        "amount_currency",
        "account_id",
        "alt_source",
        "display_type",
        "currency_id",
        "is_storno",
        "move_id",
    }
)


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    display_type = fields.Selection(
        selection_add=[("alt_rounding", "Alternate Currency Rounding")],
        ondelete={"alt_rounding": "set rounding"},
    )
    alt_currency_id = fields.Many2one(
        comodel_name="res.currency",
        related="company_id.alt_currency_id",
        store=False,
    )
    balance_alt = fields.Monetary(
        string="Balance (Alt)",
        currency_field="alt_currency_id",
        store=True,
        default=0.0,
        copy=False,
    )
    debit_alt = fields.Monetary(
        string="Debit (Alt)",
        currency_field="alt_currency_id",
        compute="_compute_debit_credit_alt",
        store=True,
        readonly=True,
        default=0.0,
        copy=False,
    )
    credit_alt = fields.Monetary(
        string="Credit (Alt)",
        currency_field="alt_currency_id",
        compute="_compute_debit_credit_alt",
        store=True,
        readonly=True,
        default=0.0,
        copy=False,
    )
    alt_source = fields.Selection(
        selection=[
            ("manual", "Manual"),
            ("alt_only", "Alternate Currency Only"),
            ("stock", "Inventory Valuation"),
            ("reversal", "Reversal"),
            ("fx", "Exchange Difference"),
            ("amount_currency", "Document Currency"),
            ("converted", "Converted"),
        ],
        string="Alternate Source",
        store=True,
        readonly=True,
        copy=False,
    )
    alt_manual = fields.Boolean(
        string="Manual Alt Amount",
        store=True,
        default=False,
        copy=False,
        groups="account.group_account_manager",
    )
    alt_origin_line_id = fields.Many2one(
        comodel_name="account.move.line",
        string="Alternate Origin Line",
        ondelete="set null",
        store=True,
        readonly=True,
        copy=False,
        index="btree_not_null",
    )

    _alt_posted_nonzero_idx = models.Index(
        "(company_id) WHERE parent_state = 'posted' AND balance_alt != 0"
    )

    def _auto_init(self):
        for col, col_type in (
            ("balance_alt", SQL("numeric DEFAULT 0.0")),
            ("debit_alt", SQL("numeric DEFAULT 0.0")),
            ("credit_alt", SQL("numeric DEFAULT 0.0")),
            ("alt_manual", SQL("boolean DEFAULT false")),
        ):
            if not column_exists(self.env.cr, self._table, col):
                create_column(self.env.cr, self._table, col, col_type)
        return super()._auto_init()

    # -------------------------------------------------------------------------
    # COMPUTE & CONSTRAINTS
    # -------------------------------------------------------------------------

    @api.depends("balance_alt", "is_storno")
    def _compute_debit_credit_alt(self):
        for line in self:
            balance_alt = line.balance_alt or 0.0
            if not line.is_storno:
                line.debit_alt = max(0.0, balance_alt)
                line.credit_alt = -balance_alt if balance_alt < 0.0 else 0.0
            else:
                line.debit_alt = min(0.0, balance_alt)
                line.credit_alt = -balance_alt if balance_alt > 0.0 else 0.0

    @api.depends("move_id.currency_id", "display_type")
    def _compute_currency_id(self):
        res = super()._compute_currency_id()
        for line in self:
            if line.display_type == "alt_rounding":
                line.currency_id = line.company_currency_id
        return res

    @api.depends("display_type")
    def _compute_currency_rate(self):
        res = super()._compute_currency_rate()
        for line in self:
            if line.display_type == "alt_rounding":
                line.currency_rate = 1.0
        return res

    @api.constrains("alt_manual", "alt_source", "move_id", "display_type")
    def _check_alt_manual_and_alt_only_move_type(self):
        for line in self:
            move = line.move_id
            is_alt_fx_journal = bool(
                move.company_id.alt_fx_journal_id
                and move.journal_id == move.company_id.alt_fx_journal_id
            )
            # sudo: alt_manual is restricted to account.group_account_manager
            if line.sudo().alt_manual and (
                move.move_type != "entry" or is_alt_fx_journal
            ):
                raise ValidationError(
                    self.env._(
                        "Manual alternate-currency amounts are only allowed on "
                        "journal entries outside the alternate currency adjustment "
                        "journal (entry: %(move)s).",
                        move=move.display_name,
                    )
                )
            if (
                line.alt_source == "alt_only"
                and line.display_type != "alt_rounding"
                and not is_alt_fx_journal
            ):
                raise ValidationError(
                    self.env._(
                        "Alternate-currency-only lines are only allowed in the "
                        "company's alternate currency adjustment journal "
                        "(entry: %(move)s).",
                        move=move.display_name,
                    )
                )

    @api.ondelete(at_uninstall=False)
    def _unlink_except_posted_alt(self):
        if self.env.context.get("force_delete"):
            return
        nonzero_alt_lines = self.filtered(
            lambda line: (
                line.move_id.state == "posted"
                and line.company_id.alt_currency_id
                and not line.company_id.alt_currency_id.is_zero(line.balance_alt)
            )
        )
        if nonzero_alt_lines:
            raise UserError(
                self.env._(
                    "You can't delete a posted journal item with a non-zero "
                    "alternate-currency amount. Reset the journal entry to "
                    "draft before deleting it."
                )
            )

    # -------------------------------------------------------------------------
    # CONTRACTED EXTENSION HOOKS (DESIGN.md section 6.4 B)
    # -------------------------------------------------------------------------

    def _compute_lines_alt_amounts(self):
        """Batch hook returning {line_id: alt_amount} for extension-owned lines."""
        result = {}
        for line in self:
            amount = line._compute_line_alt_amount()
            if amount is not None:
                result[line.id] = amount
        return result

    def _compute_line_alt_amount(self):
        """Single-line hook returning an alternate amount or None."""
        self.ensure_one()

    def _is_alt_fx_line(self):
        """Return True if this line is a bank/statement FX counterpart line."""
        self.ensure_one()
        if not self.account_id:
            return False
        company = self.company_id
        fx_accounts = (
            company.expense_currency_exchange_account_id
            | company.income_currency_exchange_account_id
        )
        if self.account_id not in fx_accounts:
            return False
        if not (
            self.move_id.statement_line_id
            or self.move_id.journal_id.type in ("bank", "cash", "credit")
        ):
            return False
        return (
            bool(self.currency_id)
            and self.currency_id != self.company_currency_id
            and self.currency_id.is_zero(self.amount_currency)
            and not self.company_currency_id.is_zero(self.balance)
        )

    def _is_automatic_balancing_line(self):
        """Return True if this line is Odoo's automatic balancing counterpart."""
        self.ensure_one()
        auto_acc_id = self.move_id._get_automatic_balancing_account()
        return bool(
            self.move_id.is_entry()
            and auto_acc_id
            and self.account_id.id == auto_acc_id
        )

    def _is_reversal_exact_match(self):
        origin = self.alt_origin_line_id
        if not (self.move_id.reversed_entry_id and origin and origin.alt_source):
            return False
        company_currency = self.company_currency_id
        if not company_currency.is_zero(self.balance + origin.balance):
            return False
        if self.currency_id == origin.currency_id and self.currency_id.is_zero(
            self.amount_currency + origin.amount_currency
        ):
            return True
        return self.currency_id == company_currency

    def _classify_alt_amount(self, alt_rate, stock_amounts):
        """Classify single accountable line per DESIGN.md section 6.2 precedence."""
        self.ensure_one()
        company = self.company_id
        alt_currency = company.alt_currency_id
        # sudo: alt_manual is restricted to account.group_account_manager
        if self.sudo().alt_manual:
            return alt_currency.round(self.balance_alt or 0.0), "manual"
        if (
            self.alt_source == "alt_only"
            and company.alt_fx_journal_id
            and self.move_id.journal_id == company.alt_fx_journal_id
        ):
            return alt_currency.round(self.balance_alt or 0.0), "alt_only"
        stock_val = stock_amounts.get(self.id)
        if stock_val is not None:
            return alt_currency.round(stock_val), "stock"
        if self._is_reversal_exact_match():
            return alt_currency.round(-self.alt_origin_line_id.balance_alt), "reversal"
        if self.move_id._is_creating_alt_exchange_move() or self._is_alt_fx_line():
            return 0.0, "fx"
        if self.currency_id == alt_currency:
            return alt_currency.round(self.amount_currency), "amount_currency"
        return alt_currency.round(self.balance / alt_rate), "converted"

    # -------------------------------------------------------------------------
    # CORE ORM OVERRIDES & EXTERNAL WRITE GUARDS
    # -------------------------------------------------------------------------

    def copy_data(self, default=None):
        vals_list = super().copy_data(default=default)
        if self.env.context.get("alt_reversing_moves") is _ALT_REVERSING_MOVES_TOKEN:
            for line, vals in zip(self, vals_list, strict=True):
                company = line.move_id.company_id
                if not company.alt_currency_id:
                    continue
                vals["alt_origin_line_id"] = line.id
                if (
                    company.alt_fx_journal_id
                    and line.move_id.journal_id == company.alt_fx_journal_id
                    and line.alt_source == "alt_only"
                ):
                    vals["balance_alt"] = -line.balance_alt
                    vals["alt_source"] = "alt_only"
        return vals_list

    def _is_allowed_reversal_alt_create(self, vals, moves):
        if (
            self.env.context.get("alt_reversing_moves")
            is not _ALT_REVERSING_MOVES_TOKEN
        ):
            return False
        alt_keys = set(vals) & _ALL_PROTECTED_LINE_ALT_FIELDS
        if alt_keys <= {"alt_origin_line_id"}:
            return True
        return (
            alt_keys <= {"alt_origin_line_id", "balance_alt", "alt_source"}
            and vals.get("alt_source") == "alt_only"
            and bool(moves)
            and all(
                move.company_id.alt_fx_journal_id
                and move.journal_id == move.company_id.alt_fx_journal_id
                for move in moves
            )
        )

    def _detect_manual_alt_changes(self, vals, moves, is_create):
        if is_create:
            precision = max(
                (
                    move.company_id.alt_currency_id.decimal_places
                    for move in moves
                    if move.company_id.alt_currency_id
                ),
                default=2,
            )
            balance_alt_changed = "balance_alt" in vals and not float_is_zero(
                vals["balance_alt"] or 0.0, precision_digits=precision
            )
            alt_manual_changed = bool(vals.get("alt_manual"))
            return balance_alt_changed, alt_manual_changed, precision

        precision = max(
            (
                line.alt_currency_id.decimal_places
                for line in self
                if line.alt_currency_id
            ),
            default=2,
        )
        balance_alt_changed = "balance_alt" in vals and any(
            float_compare(
                vals["balance_alt"] or 0.0,
                line.balance_alt or 0.0,
                precision_digits=(
                    line.alt_currency_id.decimal_places if line.alt_currency_id else 2
                ),
            )
            != 0
            for line in self
        )
        # sudo: alt_manual is restricted to account.group_account_manager
        alt_manual_changed = "alt_manual" in vals and any(
            bool(vals["alt_manual"]) != bool(line.sudo().alt_manual) for line in self
        )
        return balance_alt_changed, alt_manual_changed, precision

    def _validate_manual_alt_moves(self, moves):
        if not (
            self.env.su or self.env.user.has_group("account.group_account_manager")
        ):
            raise AccessError(
                self.env._(
                    "Only Accounting Managers can set or modify manual "
                    "alternate-currency amounts."
                )
            )
        if not moves:
            raise UserError(
                self.env._(
                    "Manual alternate-currency amounts require a draft manual "
                    "journal entry."
                )
            )
        for move in moves:
            company = move.company_id
            if (
                not company.alt_currency_id
                or move.move_type != "entry"
                or move.state != "draft"
                or (
                    company.alt_fx_journal_id
                    and move.journal_id == company.alt_fx_journal_id
                )
            ):
                raise UserError(
                    self.env._(
                        "Manual alternate-currency amounts can only be edited on "
                        "draft journal entries outside the alternate currency "
                        "adjustment journal when an alternate currency is configured "
                        "(entry: %(move)s).",
                        move=move.display_name,
                    )
                )

    def _prepare_external_alt_vals(self, vals, moves, is_create=False):
        vals = dict(vals)
        if self.env.context.get("alt_internal_write") is _ALT_INTERNAL_WRITE_TOKEN:
            return vals
        if is_create:
            forbidden_defaults = (
                _PROTECTED_LINE_ALT_DEFAULT_KEYS & self.env.context.keys()
            )
            if forbidden_defaults:
                raise AccessError(
                    self.env._(
                        "Setting default context keys for protected alternate-"
                        "currency line fields (%(keys)s) is not allowed.",
                        keys=format_list(self.env, sorted(forbidden_defaults)),
                    )
                )
            if self._is_allowed_reversal_alt_create(vals, moves):
                return vals

        forbidden_system = _SYSTEM_LINE_ALT_FIELDS & vals.keys()
        if forbidden_system:
            raise AccessError(
                self.env._(
                    "Direct modification of system alternate-currency line fields "
                    "(%(fields)s) is not allowed.",
                    fields=format_list(self.env, sorted(forbidden_system)),
                )
            )

        balance_alt_changed, alt_manual_changed, precision = (
            self._detect_manual_alt_changes(vals, moves, is_create)
        )
        if not balance_alt_changed:
            vals.pop("balance_alt", None)
        if not alt_manual_changed:
            vals.pop("alt_manual", None)
        if not balance_alt_changed and not alt_manual_changed:
            return vals

        self._validate_manual_alt_moves(moves)
        if is_create:
            vals["alt_manual"] = True
            vals["alt_source"] = "manual"
        elif alt_manual_changed and not vals.get("alt_manual"):
            if balance_alt_changed and not float_is_zero(
                vals["balance_alt"] or 0.0, precision_digits=precision
            ):
                raise ValidationError(
                    self.env._(
                        "Cannot set a non-zero alternate-currency amount while "
                        "clearing the manual alternate-currency flag."
                    )
                )
            vals["alt_manual"] = False
            vals["alt_source"] = False
        else:
            vals["alt_manual"] = True
            vals["alt_source"] = "manual"
        return vals

    def _prepare_create_values(self, vals_list):
        result_vals_list = super()._prepare_create_values(vals_list)
        is_internal = (
            self.env.context.get("alt_internal_write") is _ALT_INTERNAL_WRITE_TOKEN
        )
        numeric_fields = {"balance_alt", "debit_alt", "credit_alt"}
        for raw_vals, merged_vals in zip(vals_list, result_vals_list, strict=True):
            injected = [
                fname
                for fname in _ALL_PROTECTED_LINE_ALT_FIELDS
                if fname not in raw_vals and merged_vals.get(fname)
            ]
            if not injected:
                continue
            if not is_internal:
                raise AccessError(
                    self.env._(
                        "Default value injection of protected alternate-currency "
                        "line fields (%(fields)s) is not allowed.",
                        fields=format_list(self.env, sorted(injected)),
                    )
                )
            for fname in injected:
                merged_vals[fname] = 0.0 if fname in numeric_fields else False
        return result_vals_list

    @api.model_create_multi
    def create(self, vals_list):
        default_move_id = self.env.context.get("default_move_id")
        move_model = self.env["account.move"]
        sanitized_vals_list = []
        for vals in vals_list:
            move_id = vals.get("move_id") or default_move_id
            moves = move_model.browse(move_id) if move_id else move_model
            sanitized_vals_list.append(
                self._prepare_external_alt_vals(vals, moves, is_create=True)
            )
        lines = super().create(sanitized_vals_list)
        posted_moves = lines.move_id.filtered(
            lambda move: move.state == "posted" and move.company_id.alt_currency_id
        )
        if posted_moves:
            posted_moves._enqueue_alt_balance_check()
        return lines

    def write(self, vals):
        old_moves = self.move_id
        affected_moves = (
            old_moves | self.env["account.move"].browse(vals["move_id"])
            if vals.get("move_id")
            else old_moves
        )
        sanitized_vals = self._prepare_external_alt_vals(
            vals, affected_moves, is_create=False
        )
        res = super().write(sanitized_vals)
        if _PRECOMMIT_TRIGGER_LINE_FIELDS & sanitized_vals.keys():
            posted_moves = (old_moves | self.move_id).filtered(
                lambda move: move.state == "posted" and move.company_id.alt_currency_id
            )
            if posted_moves:
                posted_moves._enqueue_alt_balance_check()
        return res

    def unlink(self):
        posted_moves = self.move_id.filtered(
            lambda move: move.state == "posted" and move.company_id.alt_currency_id
        )
        nonzero_alt_posted = self.filtered(
            lambda line: (
                line.move_id.state == "posted"
                and line.company_id.alt_currency_id
                and not line.company_id.alt_currency_id.is_zero(line.balance_alt)
            )
        )
        if (
            nonzero_alt_posted
            and self.env.context.get("ignore_tax_lock_date")
            is not _ignore_tax_lock_date
        ):
            nonzero_alt_posted.move_id._check_fiscal_lock_dates()
        res = super().unlink()
        if posted_moves:
            posted_moves.exists()._enqueue_alt_balance_check()
        return res
