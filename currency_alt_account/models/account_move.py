# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging
from collections import Counter, defaultdict
from contextlib import contextmanager

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL, format_list
from odoo.tools.float_utils import float_compare

_logger = logging.getLogger(__name__)

# Unforgeable RPC-safe sentinel tokens checked strictly by object identity (`is`).
_ALT_INTERNAL_WRITE_TOKEN = object()
_ALT_CREATING_EXCHANGE_MOVE_TOKEN = object()
_ALT_REVERSING_MOVES_TOKEN = object()
_ALT_SKIP_CHECK_BALANCED_TOKEN = object()

_UNMODIFIABLE_POSTED_FIELDS = (
    "line_ids",
    "invoice_line_ids",
    "date",
    "invoice_date",
    "partner_id",
    "fiscal_position_id",
    "invoice_payment_term_id",
    "currency_id",
    "invoice_cash_rounding_id",
)
_NON_ACCOUNTABLE_DISPLAY_TYPES = frozenset(
    {"line_section", "line_subsection", "line_note"}
)
_REVERSAL_EXCLUDED_DISPLAY_TYPES = frozenset(
    {"line_section", "line_subsection", "line_note", "alt_rounding", "cogs"}
)
_PROTECTED_MOVE_ALT_FIELDS = frozenset({"alt_rate", "alt_rate_origin_move_id"})
_PROTECTED_MOVE_ALT_DEFAULT_KEYS = frozenset(
    {"default_alt_rate", "default_alt_rate_origin_move_id"}
)
_PROTECTED_LINE_ALT_DEFAULT_KEYS = frozenset(
    {
        "default_alt_source",
        "default_debit_alt",
        "default_credit_alt",
        "default_alt_origin_line_id",
        "default_balance_alt",
        "default_alt_manual",
    }
)
_ALT_ONLY_STRIP_CONTEXT_KEYS = (
    _PROTECTED_MOVE_ALT_DEFAULT_KEYS
    | _PROTECTED_LINE_ALT_DEFAULT_KEYS
    | frozenset({"alt_rate_from_move_id"})
)
_ALLOWED_ALT_LINE_WRITE_KEYS = frozenset({"balance_alt", "alt_source"})
_PRECOMMIT_DATA_KEY = "currency_alt_account.check_balanced_move_ids"


def _alt_flips_sign(balance, new_alt, alt_currency):
    """Return True if non-zero new_alt has opposite sign to legal balance."""
    return not alt_currency.is_zero(new_alt) and ((new_alt > 0) != (balance > 0))


class AccountMove(models.Model):
    _inherit = "account.move"

    alt_currency_id = fields.Many2one(
        comodel_name="res.currency",
        related="company_id.alt_currency_id",
        store=False,
    )
    alt_rate = fields.Float(
        string="Alternate Rate",
        digits=(16, 8),
        readonly=True,
        copy=False,
        tracking=True,
        help=(
            "Company currency units per 1 unit of alternate currency at document date."
        ),
    )
    alt_rate_origin_move_id = fields.Many2one(
        comodel_name="account.move",
        string="Alternate Rate Origin Entry",
        ondelete="set null",
        copy=False,
        index="btree_not_null",
        readonly=True,
    )

    # -------------------------------------------------------------------------
    # INTERNAL CONTRACT HELPERS (F1 -> F2 / F3a)
    # -------------------------------------------------------------------------

    @api.model
    def _with_alt_exchange_move_context(self, records):
        """Return records scoped with the unforgeable exchange-move sentinel."""
        return records.with_context(
            alt_creating_exchange_move=_ALT_CREATING_EXCHANGE_MOVE_TOKEN
        )

    @api.model
    def _create_alt_only_move(self, vals):
        """Create a draft alt_only entry inside company.alt_fx_journal_id."""
        if vals.get("move_type", "entry") != "entry":
            raise UserError(
                self.env._(
                    "Alternate-currency-only adjustments must have move_type='entry'."
                )
            )
        if vals.get("state", "draft") != "draft":
            raise UserError(
                self.env._(
                    "Alternate-currency-only adjustments must be created in draft "
                    "state and posted separately."
                )
            )
        journal = (
            self.env["account.journal"].browse(vals["journal_id"])
            if vals.get("journal_id")
            else self.env["account.journal"]
        )
        company = (
            self.env["res.company"].browse(vals["company_id"])
            if vals.get("company_id")
            else (journal.company_id or self.env.company)
        )
        if (
            not company.alt_currency_id
            or not company.alt_fx_journal_id
            or not journal
            or journal != company.alt_fx_journal_id
        ):
            raise UserError(
                self.env._(
                    "Alternate-currency-only adjustments for company %(company)s "
                    "require an alternate currency and must target the configured "
                    "alternate currency adjustment journal.",
                    company=company.name,
                )
            )
        can_write_alt_manual = self.env.su or self.env.user.has_group(
            "account.group_account_manager"
        )
        sanitized_lines = []
        for cmd in vals.get("line_ids") or ():
            if (
                isinstance(cmd, (list, tuple))
                and len(cmd) == 3
                and cmd[0] == Command.CREATE
                and isinstance(cmd[2], dict)
            ):
                line_vals = {
                    "debit_alt": 0.0,
                    "credit_alt": 0.0,
                    **cmd[2],
                    "alt_origin_line_id": False,
                    **({"alt_manual": False} if can_write_alt_manual else {}),
                }
                sanitized_lines.append(Command.create(line_vals))
            else:
                sanitized_lines.append(cmd)
        sanitized_vals = {
            **vals,
            "move_type": "entry",
            "state": "draft",
            "alt_rate": 0.0,
            "alt_rate_origin_move_id": False,
        }
        if "line_ids" in vals:
            sanitized_vals["line_ids"] = sanitized_lines
        clean_ctx = {
            k: v
            for k, v in self.env.context.items()
            if k not in _ALT_ONLY_STRIP_CONTEXT_KEYS
        }
        clean_ctx.update(
            {
                "alt_internal_write": _ALT_INTERNAL_WRITE_TOKEN,
                "default_move_type": "entry",
                "default_state": "draft",
            }
        )
        move = self.with_env(self.env(context=clean_ctx)).create(sanitized_vals)
        return move.with_env(self.env)

    def _write_alt_amounts(self, line_vals_by_id):
        """Internal write intermediary for persisted alternate-currency line amounts."""
        if not line_vals_by_id:
            return
        lines_by_id = {line.id: line for line in self.line_ids}
        grouped = defaultdict(list)
        for line_id, vals in line_vals_by_id.items():
            if line_id not in lines_by_id:
                raise ValueError(f"Line {line_id} does not belong to {self}")
            unknown_keys = set(vals) - _ALLOWED_ALT_LINE_WRITE_KEYS
            if unknown_keys:
                raise ValueError(
                    f"Unsupported keys in _write_alt_amounts: {sorted(unknown_keys)}"
                )
            line = lines_by_id[line_id]
            sanitized = dict(vals)
            if "balance_alt" in sanitized and line.company_id.alt_currency_id:
                sanitized["balance_alt"] = line.company_id.alt_currency_id.round(
                    sanitized["balance_alt"]
                )
            grouped[tuple(sorted(sanitized.items()))].append(line_id)

        line_model = self.env["account.move.line"]
        for items_key, line_ids in grouped.items():
            line_model.browse(line_ids).with_context(
                alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN,
                skip_invoice_sync=True,
                check_move_validity=False,
                skip_account_move_synchronization=True,
            ).write(dict(items_key))

    # -------------------------------------------------------------------------
    # CONSTRAINTS
    # -------------------------------------------------------------------------

    @api.constrains("journal_id", "move_type")
    def _check_alt_manual_and_alt_only_lines_on_move(self):
        for move in self:
            is_alt_fx_journal = bool(
                move.company_id.alt_fx_journal_id
                and move.journal_id == move.company_id.alt_fx_journal_id
            )
            # sudo: alt_manual is restricted to account.group_account_manager
            if move.line_ids.sudo().filtered("alt_manual") and (
                move.move_type != "entry" or is_alt_fx_journal
            ):
                raise ValidationError(
                    self.env._(
                        "Entry %(move)s contains manual alternate-currency amounts "
                        "and must remain a journal entry outside the alternate "
                        "currency adjustment journal.",
                        move=move.display_name,
                    )
                )
            if not is_alt_fx_journal and move.line_ids.filtered(
                lambda line: (
                    line.alt_source == "alt_only"
                    and line.display_type != "alt_rounding"
                )
            ):
                raise ValidationError(
                    self.env._(
                        "Entry %(move)s contains alternate-currency-only lines and "
                        "must remain in the company's alternate currency adjustment "
                        "journal.",
                        move=move.display_name,
                    )
                )

    # -------------------------------------------------------------------------
    # RATE RESOLUTION & INHERITANCE
    # -------------------------------------------------------------------------

    def _alt_rate_date(self):
        self.ensure_one()
        if self.is_invoice(include_receipts=True):
            return self.invoice_date or self.date
        return self.date

    def _get_company_per_alt_rate(self, rate_date):
        self.ensure_one()
        return self.company_id._get_alt_rate(rate_date, move=self)

    def _is_creating_alt_exchange_move(self):
        self.ensure_one()
        return (
            self.env.context.get("alt_creating_exchange_move")
            is _ALT_CREATING_EXCHANGE_MOVE_TOKEN
            and self.move_type == "entry"
            and not self.tax_cash_basis_origin_move_id
            and not self.reversed_entry_id
        )

    def _resolve_alt_rate_origin(self):
        self.ensure_one()
        if (
            self.move_type != "entry"
            or self.tax_cash_basis_origin_move_id
            or self._is_creating_alt_exchange_move()
        ):
            return self.env["account.move"]
        raw_id = self.env.context.get("alt_rate_from_move_id")
        if raw_id is not None and raw_id is not False:
            if not (
                isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0
            ):
                raise ValidationError(
                    self.env._(
                        "Invalid alt_rate_from_move_id context value %(value)s on "
                        "move %(move)s.",
                        value=raw_id,
                        move=self.display_name,
                    )
                )
            origin = self.env["account.move"].browse(raw_id)
            if (
                not origin.exists()
                or origin == self
                or origin.company_id != self.company_id
            ):
                raise ValidationError(
                    self.env._(
                        "Invalid alternate rate origin move (ID %(origin_id)s) for "
                        "move %(move)s in company %(company)s.",
                        origin_id=raw_id,
                        move=self.display_name,
                        company=self.company_id.name,
                    )
                )
            return origin
        if self.alt_rate_origin_move_id:
            if (
                self.alt_rate_origin_move_id == self
                or self.alt_rate_origin_move_id.company_id != self.company_id
            ):
                raise ValidationError(
                    self.env._(
                        "Invalid persisted alternate rate origin %(origin)s for "
                        "move %(move)s in company %(company)s.",
                        origin=self.alt_rate_origin_move_id.display_name,
                        move=self.display_name,
                        company=self.company_id.name,
                    )
                )
            return self.alt_rate_origin_move_id
        return self.env["account.move"]

    def _compute_alt_rate(self):
        self.ensure_one()
        if not self.company_id.alt_currency_id:
            return 0.0
        origin = (
            self._resolve_alt_rate_origin()
            or self.reversed_entry_id
            or self.tax_cash_basis_origin_move_id
        )
        if origin:
            return origin.alt_rate or self._get_company_per_alt_rate(
                origin._alt_rate_date()
            )
        return self._get_company_per_alt_rate(self._alt_rate_date())

    # -------------------------------------------------------------------------
    # ALGORITHM HELPERS (DESIGN.md section 6.2)
    # -------------------------------------------------------------------------

    def _sort_moves_for_alt_computation(self):
        """Topologically sort moves in batch so origins compute before dependents."""
        batch_ids = set(self.ids)
        deps_by_id = {}
        for move in self:
            deps = []
            for origin in (
                move._resolve_alt_rate_origin(),
                move.reversed_entry_id,
                move.tax_cash_basis_origin_move_id,
            ):
                if origin and origin.id in batch_ids and origin.id != move.id:
                    deps.append(origin.id)
            deps_by_id[move.id] = deps

        ordered_ids = []
        visited = set()
        visiting = set()

        def visit(move_id):
            if move_id in visited or move_id in visiting:
                return
            visiting.add(move_id)
            for dep_id in deps_by_id.get(move_id, ()):
                visit(dep_id)
            visiting.remove(move_id)
            visited.add(move_id)
            ordered_ids.append(move_id)

        for move in self:
            visit(move.id)
        return self.browse(ordered_ids)

    def _cleanup_alt_rounding_lines(self):
        stale = self.line_ids.filtered(
            lambda line: (
                line.display_type == "alt_rounding"
                and line.alt_source == "alt_only"
                and line.company_currency_id.is_zero(line.balance)
                and not (
                    line.company_id.alt_fx_journal_id
                    and line.move_id.journal_id == line.company_id.alt_fx_journal_id
                )
            )
        )
        if stale:
            stale.with_context(
                dynamic_unlink=True,
                force_delete=True,
                skip_invoice_sync=True,
                check_move_validity=False,
                skip_account_move_synchronization=True,
                skip_readonly_check=True,
                alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN,
            ).unlink()

    @staticmethod
    def _reversal_line_prefix(line):
        return (
            line.display_type,
            line.account_id.id,
            line.tax_line_id.id,
            line.group_tax_id.id,
            line.tax_repartition_line_id.factor_percent or 0.0,
            line.partner_id.id,
        )

    def _build_reversal_origin_queues(self, orig_lines, company_currency):
        same_cur_mat = defaultdict(list)
        same_cur = defaultdict(list)
        cross_cur_mat = defaultdict(list)
        cross_cur = defaultdict(list)
        for orig in orig_lines:
            prefix = self._reversal_line_prefix(orig)
            bal = company_currency.round(orig.balance)
            amt_cur = orig.currency_id.round(orig.amount_currency)
            key_same = (*prefix, orig.currency_id.id, bal, amt_cur)
            same_cur[key_same].append(orig.id)
            if orig.display_type == "payment_term":
                same_cur_mat[(*key_same, orig.date_maturity)].append(orig.id)
            if orig.currency_id != company_currency:
                key_cross = (*prefix, bal)
                cross_cur[key_cross].append(orig.id)
                if orig.display_type == "payment_term":
                    cross_cur_mat[(*key_cross, orig.date_maturity)].append(orig.id)
        return same_cur_mat, same_cur, cross_cur_mat, cross_cur

    @staticmethod
    def _pop_unused_origin(queue, used_origin_ids):
        while queue:
            candidate_id = queue.pop(0)
            if candidate_id not in used_origin_ids:
                used_origin_ids.add(candidate_id)
                return candidate_id
        return False

    def _match_reversal_origin_line(self, line, company_currency, queues, used_ids):
        same_cur_mat, same_cur, cross_cur_mat, cross_cur = queues
        prefix = self._reversal_line_prefix(line)
        neg_bal = company_currency.round(-line.balance)
        neg_amt_cur = line.currency_id.round(-line.amount_currency)
        key_same = (*prefix, line.currency_id.id, neg_bal, neg_amt_cur)
        if line.display_type == "payment_term":
            matched = self._pop_unused_origin(
                same_cur_mat.get((*key_same, line.date_maturity), []), used_ids
            )
            if matched:
                return matched
        matched = self._pop_unused_origin(same_cur.get(key_same, []), used_ids)
        if matched:
            return matched
        if line.currency_id == company_currency:
            key_cross = (*prefix, neg_bal)
            if line.display_type == "payment_term":
                matched = self._pop_unused_origin(
                    cross_cur_mat.get((*key_cross, line.date_maturity), []), used_ids
                )
                if matched:
                    return matched
            return self._pop_unused_origin(cross_cur.get(key_cross, []), used_ids)
        return False

    def _bind_reversal_origin_lines(self):
        """Deterministically bind 1-to-1 alt_origin_line_id on reversal moves."""
        ctx = {
            "alt_internal_write": _ALT_INTERNAL_WRITE_TOKEN,
            "skip_invoice_sync": True,
            "check_move_validity": False,
            "skip_account_move_synchronization": True,
        }
        for move in self.filtered("reversed_entry_id"):
            origin_move = move.reversed_entry_id
            company_currency = move.company_currency_id
            rev_lines = move.line_ids.filtered(
                lambda line: line.display_type not in _REVERSAL_EXCLUDED_DISPLAY_TYPES
            ).sorted("id")
            orig_lines = origin_move.line_ids.filtered(
                lambda line: line.display_type not in _REVERSAL_EXCLUDED_DISPLAY_TYPES
            ).sorted("id")
            valid_orig_ids = set(orig_lines.ids)
            used_origin_ids = set()
            lines_to_bind = []
            for line in rev_lines:
                is_dynamic = line.display_type in ("payment_term", "tax")
                if (
                    not is_dynamic
                    and line.alt_origin_line_id.id in valid_orig_ids
                    and line.alt_origin_line_id.id not in used_origin_ids
                ):
                    used_origin_ids.add(line.alt_origin_line_id.id)
                else:
                    lines_to_bind.append(line)

            if not lines_to_bind:
                continue
            remaining_orig = orig_lines.filtered(
                lambda orig, used=used_origin_ids: orig.id not in used
            )
            queues = self._build_reversal_origin_queues(
                remaining_orig, company_currency
            )
            to_clear = self.env["account.move.line"]
            for line in lines_to_bind:
                matched_id = self._match_reversal_origin_line(
                    line, company_currency, queues, used_origin_ids
                )
                if matched_id:
                    if line.alt_origin_line_id.id != matched_id:
                        line.with_context(**ctx).write(
                            {"alt_origin_line_id": matched_id}
                        )
                elif line.alt_origin_line_id:
                    to_clear |= line
            if to_clear:
                to_clear.with_context(**ctx).write({"alt_origin_line_id": False})

    def _select_rounding_target(self, converted_eligible, alt_map, delta):
        company_currency = self.company_currency_id
        alt_currency = self.company_id.alt_currency_id
        tiers = (
            [
                line
                for line in converted_eligible
                if line.display_type == "payment_term"
            ],
            [
                line
                for line in converted_eligible
                if line._is_automatic_balancing_line()
            ],
            converted_eligible,
        )
        for tier in tiers:
            valid = [
                line
                for line in tier
                if not company_currency.is_zero(line.balance)
                and not _alt_flips_sign(
                    line.balance, alt_map[line.id] + delta, alt_currency
                )
            ]
            if valid:
                return max(valid, key=lambda line: (abs(line.balance), line.id))
        return None

    def _resolve_alt_delta(
        self, accountable_lines, alt_map, src_map, delta, allow_rounding_line
    ):
        alt_currency = self.company_id.alt_currency_id
        company_currency = self.company_currency_id
        # sudo: alt_manual is restricted to account.group_account_manager
        if any(line.sudo().alt_manual for line in accountable_lines):
            raise ValidationError(
                self.env._(
                    "Entry %(move)s contains manual alternate-currency amounts and "
                    "is unbalanced by %(delta)s %(currency)s.",
                    move=self.display_name,
                    delta=delta,
                    currency=alt_currency.name,
                )
            )
        if not self._is_creating_alt_exchange_move():
            fx_lines = [
                line
                for line in accountable_lines
                if src_map[line.id] == "fx" and line._is_alt_fx_line()
            ]
            if fx_lines:
                target = max(fx_lines, key=lambda line: (abs(line.balance), line.id))
                alt_map[target.id] = alt_currency.round(alt_map[target.id] + delta)
                return

        converted_eligible = [
            line
            for line in accountable_lines
            if src_map[line.id] == "converted" and not line.tax_line_id
        ]
        rounding_cap = max(2, len(converted_eligible)) * alt_currency.rounding
        within_cap = (
            float_compare(
                abs(delta), rounding_cap, precision_rounding=alt_currency.rounding
            )
            <= 0
        )
        target = self._select_rounding_target(converted_eligible, alt_map, delta)
        if target and within_cap:
            alt_map[target.id] = alt_currency.round(alt_map[target.id] + delta)
            return

        if not within_cap:
            reason = "exceeds_rounding_cap"
            reason_label = self.env._("residual exceeds the rounding threshold")
        elif not any(
            not company_currency.is_zero(line.balance) for line in converted_eligible
        ):
            reason = "no_eligible_target"
            reason_label = self.env._("no eligible converted line can absorb rounding")
        else:
            reason = "flips_sign"
            reason_label = self.env._(
                "absorbing the residual would invert a line's sign"
            )

        if allow_rounding_line:
            self._append_alt_rounding_line(delta, rounding_cap, reason, src_map)
            return

        raise ValidationError(
            self.env._(
                "Entry %(move)s is unbalanced in alternate currency %(currency)s "
                "by %(delta)s (%(reason)s) and cannot append a rounding line.",
                move=self.display_name,
                currency=alt_currency.name,
                delta=delta,
                reason=reason_label,
            )
        )

    def _append_alt_rounding_line(self, delta, rounding_cap, reason, src_map):
        company = self.company_id
        alt_currency = company.alt_currency_id
        if delta > 0:
            fx_account = company.expense_currency_exchange_account_id
            account_role = self.env._("Loss Exchange Rate Account")
        else:
            fx_account = company.income_currency_exchange_account_id
            account_role = self.env._("Gain Exchange Rate Account")
        if not fx_account:
            raise UserError(
                self.env._(
                    "Cannot create alternate-currency rounding line on %(move)s: "
                    "company %(company)s has no %(account_role)s configured.",
                    move=self.display_name,
                    company=company.name,
                    account_role=account_role,
                )
            )
        src_counts = dict(sorted(Counter(src_map.values()).items()))
        _logger.warning(
            "Appending fallback alt_rounding line: move=%s (id=%s), "
            "company_id=%s, alt_currency=%s, alt_rate=%.8f, delta=%.4f, "
            "rounding_cap=%.4f, reason=%s, alt_source_counts=%s",
            self.name,
            self.id,
            company.id,
            alt_currency.name,
            self.alt_rate,
            delta,
            rounding_cap,
            reason,
            src_counts,
        )
        clean_ctx = {
            k: v
            for k, v in self.env.context.items()
            if k not in _PROTECTED_LINE_ALT_DEFAULT_KEYS
        }
        clean_ctx.update(
            {
                "skip_invoice_sync": True,
                "check_move_validity": False,
                "skip_account_move_synchronization": True,
                "skip_readonly_check": True,
                "alt_internal_write": _ALT_INTERNAL_WRITE_TOKEN,
            }
        )
        self.env["account.move.line"].with_env(self.env(context=clean_ctx)).create(
            {
                "move_id": self.id,
                "name": self.env._("Alternate Currency Rounding"),
                "account_id": fx_account.id,
                "display_type": "alt_rounding",
                "currency_id": company.currency_id.id,
                "partner_id": False,
                "balance": 0.0,
                "amount_currency": 0.0,
                "balance_alt": alt_currency.round(delta),
                "alt_source": "alt_only",
                "alt_origin_line_id": False,
            }
        )

    def _compute_move_alt_amounts(self, allow_rounding_line=True):
        self.ensure_one()
        alt_currency = self.company_id.alt_currency_id
        if not alt_currency:
            return
        if allow_rounding_line:
            self._cleanup_alt_rounding_lines()
        self._bind_reversal_origin_lines()

        new_rate = self._compute_alt_rate()
        move_vals = {}
        if float_compare(self.alt_rate, new_rate, precision_digits=8) != 0:
            if self.alt_rate:
                _logger.info(
                    "Alternate rate recalculated on move %s (id=%s): %.8f -> %.8f",
                    self.display_name,
                    self.id,
                    self.alt_rate,
                    new_rate,
                )
            move_vals["alt_rate"] = new_rate
        raw_origin_id = self.env.context.get("alt_rate_from_move_id")
        if raw_origin_id is not None and raw_origin_id is not False:
            origin = self._resolve_alt_rate_origin()
            if origin and self.alt_rate_origin_move_id != origin:
                move_vals["alt_rate_origin_move_id"] = origin.id
        if move_vals:
            self.with_context(
                alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN,
                skip_is_manually_modified=True,
                skip_invoice_sync=True,
                check_move_validity=False,
                skip_account_move_synchronization=True,
            ).write(move_vals)

        non_accountable = self.line_ids.filtered(
            lambda line: line.display_type in _NON_ACCOUNTABLE_DISPLAY_TYPES
        )
        accountable = self.line_ids - non_accountable
        stock_amounts = accountable._compute_lines_alt_amounts()
        alt_map = {}
        src_map = {}
        for line in accountable:
            alt_val, src = line._classify_alt_amount(new_rate, stock_amounts)
            alt_map[line.id] = alt_val
            src_map[line.id] = src

        delta = alt_currency.round(-sum(alt_map.values()))
        if not alt_currency.is_zero(delta):
            self._resolve_alt_delta(
                accountable, alt_map, src_map, delta, allow_rounding_line
            )

        line_vals_by_id = {
            line.id: {"balance_alt": 0.0, "alt_source": False}
            for line in non_accountable
        }
        for line in accountable:
            line_vals_by_id[line.id] = {
                "balance_alt": alt_map[line.id],
                "alt_source": src_map[line.id],
            }
        self._write_alt_amounts(line_vals_by_id)

    # -------------------------------------------------------------------------
    # VALIDATION & CR.PRECOMMIT INVARIANTS
    # -------------------------------------------------------------------------

    def _check_alt_fx_journal_zero_balance(self):
        for move in self:
            company = move.company_id
            if not (
                company.alt_currency_id
                and company.alt_fx_journal_id
                and move.journal_id == company.alt_fx_journal_id
            ):
                continue
            accountable = move.line_ids.filtered(
                lambda line: line.display_type not in _NON_ACCOUNTABLE_DISPLAY_TYPES
            )
            company_currency = move.company_currency_id
            nonzero_lines = accountable.filtered(
                lambda line, cur=company_currency: not cur.is_zero(line.balance)
            )
            if nonzero_lines:
                accounts = format_list(
                    self.env,
                    sorted(
                        {
                            line.account_id.display_name
                            for line in nonzero_lines
                            if line.account_id
                        }
                    ),
                )
                raise UserError(
                    self.env._(
                        "Entry %(move)s in alternate currency adjustment journal "
                        "%(journal)s cannot contain lines with non-zero company-"
                        "currency balance (accounts: %(accounts)s).",
                        move=move.display_name,
                        journal=move.journal_id.display_name,
                        accounts=accounts,
                    )
                )
            # sudo: alt_manual is restricted to account.group_account_manager
            if accountable.sudo().filtered("alt_manual"):
                raise ValidationError(
                    self.env._(
                        "Entry %(move)s in alternate currency adjustment journal "
                        "%(journal)s cannot contain manual alternate-currency lines.",
                        move=move.display_name,
                        journal=move.journal_id.display_name,
                    )
                )

    def _get_unbalanced_alt_moves(self):
        if not self:
            return []
        self.env["account.move.line"].flush_model(
            ["balance_alt", "debit_alt", "credit_alt", "move_id"]
        )
        self.env["account.move"].flush_model(["state", "company_id"])
        self.env["res.company"].flush_model(["alt_currency_id"])
        return self.env.execute_query(
            SQL(
                """
                SELECT line.move_id,
                       ROUND(
                           SUM(COALESCE(line.debit_alt, 0.0))::numeric,
                           alt_cur.decimal_places
                       ) AS debit_alt,
                       ROUND(
                           SUM(COALESCE(line.credit_alt, 0.0))::numeric,
                           alt_cur.decimal_places
                       ) AS credit_alt
                  FROM account_move_line line
                  JOIN account_move move ON move.id = line.move_id
                  JOIN res_company company ON company.id = move.company_id
                  JOIN res_currency alt_cur ON alt_cur.id = company.alt_currency_id
                 WHERE move.id IN %s
                   AND move.state = 'posted'
                   AND company.alt_currency_id IS NOT NULL
              GROUP BY line.move_id, alt_cur.decimal_places
                HAVING ROUND(
                           SUM(COALESCE(line.balance_alt, 0.0))::numeric,
                           alt_cur.decimal_places
                       ) != 0
                """,
                tuple(self.ids),
            )
        )

    def _check_alt_sign_invariant(self):
        if not self:
            return
        self.env["account.move.line"].flush_model(
            [
                "balance",
                "balance_alt",
                "alt_source",
                "alt_origin_line_id",
                "display_type",
                "move_id",
            ]
        )
        self.env["account.move"].flush_model(["state", "company_id", "alt_rate"])
        self.env["res.company"].flush_model(["alt_currency_id"])
        move_ids = tuple(self.ids)

        uncomputed = self.env.execute_query(
            SQL(
                """
                SELECT move.id, move.name, aml.id
                  FROM account_move_line aml
                  JOIN account_move move ON move.id = aml.move_id
                  JOIN res_company company ON company.id = move.company_id
                 WHERE move.id IN %s
                   AND move.state = 'posted'
                   AND company.alt_currency_id IS NOT NULL
                   AND COALESCE(aml.display_type, '') NOT IN (
                       'line_section', 'line_subsection', 'line_note'
                   )
                   AND COALESCE(move.alt_rate, 0.0) != 0.0
                   AND aml.alt_source IS NULL
                 LIMIT 10
                """,
                move_ids,
            )
        )
        if uncomputed:
            details = format_list(
                self.env,
                [
                    f"{name or move_id} (line {line_id})"
                    for move_id, name, line_id in uncomputed
                ],
            )
            raise ValidationError(
                self.env._(
                    "Posted journal entries contain uncomputed alternate-currency "
                    "lines (alt_source is empty): %(details)s.",
                    details=details,
                )
            )

        sign_violations = self.env.execute_query(
            SQL(
                """
                WITH RECURSIVE rev_root(
                    start_line_id, cur_line_id, alt_source, alt_origin_line_id, depth
                ) AS (
                    SELECT aml.id, aml.id, aml.alt_source, aml.alt_origin_line_id, 0
                      FROM account_move_line aml
                      JOIN account_move move ON move.id = aml.move_id
                      JOIN res_company company ON company.id = move.company_id
                     WHERE move.id IN %s
                       AND move.state = 'posted'
                       AND company.alt_currency_id IS NOT NULL
                       AND aml.alt_source = 'reversal'
                       AND aml.alt_origin_line_id IS NOT NULL
                    UNION ALL
                    SELECT r.start_line_id,
                           orig.id,
                           orig.alt_source,
                           orig.alt_origin_line_id,
                           r.depth + 1
                      FROM rev_root r
                      JOIN account_move_line orig ON orig.id = r.alt_origin_line_id
                     WHERE r.alt_source = 'reversal'
                       AND r.alt_origin_line_id IS NOT NULL
                       AND r.depth < 32
                ),
                terminal_root AS (
                    SELECT start_line_id, alt_source
                      FROM rev_root
                     WHERE COALESCE(alt_source, '') != 'reversal'
                        OR alt_origin_line_id IS NULL
                        OR depth = 32
                )
                SELECT move.id, move.name, aml.id, aml.balance, aml.balance_alt
                  FROM account_move_line aml
                  JOIN account_move move ON move.id = aml.move_id
                  JOIN res_company company ON company.id = move.company_id
                  JOIN res_currency comp_cur ON comp_cur.id = company.currency_id
                  JOIN res_currency alt_cur ON alt_cur.id = company.alt_currency_id
             LEFT JOIN terminal_root root ON root.start_line_id = aml.id
                 WHERE move.id IN %s
                   AND move.state = 'posted'
                   AND company.alt_currency_id IS NOT NULL
                   AND COALESCE(aml.display_type, '') NOT IN (
                       'line_section', 'line_subsection', 'line_note'
                   )
                   AND COALESCE(aml.alt_source, '') NOT IN (
                       'fx', 'alt_only', 'manual', 'stock'
                   )
                   AND NOT (
                       COALESCE(aml.alt_source, '') = 'amount_currency'
                       AND ABS(COALESCE(aml.balance, 0.0)) < comp_cur.rounding / 2.0
                   )
                   AND NOT (
                       COALESCE(aml.alt_source, '') = 'reversal'
                       AND (
                           COALESCE(root.alt_source, '') IN (
                               'fx', 'alt_only', 'manual', 'stock'
                           )
                           OR (
                               COALESCE(root.alt_source, '') = 'amount_currency'
                               AND ABS(COALESCE(aml.balance, 0.0))
                                   < comp_cur.rounding / 2.0
                           )
                       )
                   )
                   AND ABS(COALESCE(aml.balance_alt, 0.0)) >= alt_cur.rounding / 2.0
                   AND (
                       ABS(COALESCE(aml.balance, 0.0)) < comp_cur.rounding / 2.0
                       OR (COALESCE(aml.balance_alt, 0.0) > 0)
                          != (COALESCE(aml.balance, 0.0) > 0)
                   )
                 LIMIT 10
                """,
                move_ids,
                move_ids,
            )
        )
        if sign_violations:
            details = format_list(
                self.env,
                [
                    f"{name or move_id} (line {line_id}: balance={bal}, "
                    f"balance_alt={bal_alt})"
                    for move_id, name, line_id, bal, bal_alt in sign_violations
                ],
            )
            raise ValidationError(
                self.env._(
                    "Posted journal entries violate the alternate-currency sign "
                    "invariant: %(details)s.",
                    details=details,
                )
            )

    def _check_alt_balanced(self):
        posted = self.filtered(
            lambda move: move.state == "posted" and move.company_id.alt_currency_id
        )
        if not posted:
            return
        posted._check_alt_fx_journal_zero_balance()
        unbalanced = posted._get_unbalanced_alt_moves()
        if unbalanced:
            sample = unbalanced[:10]
            moves_by_id = {
                move.id: move.display_name
                for move in self.browse([row[0] for row in sample])
            }
            detail_items = [
                f"{moves_by_id.get(move_id, move_id)} (id={move_id}, "
                f"delta={debit_alt - credit_alt})"
                for move_id, debit_alt, credit_alt in sample
            ]
            _logger.error(
                "Unbalanced alternate-currency journal entries: %s",
                ", ".join(detail_items),
            )
            raise ValidationError(
                self.env._(
                    "The following posted journal entries are unbalanced in the "
                    "alternate currency: %(details)s.",
                    details=format_list(self.env, detail_items),
                )
            )
        posted._check_alt_sign_invariant()
        pending = self.env.cr.precommit.data.get(_PRECOMMIT_DATA_KEY)
        if pending:
            pending.difference_update(posted.ids)

    def _enqueue_alt_balance_check(self):
        move_ids = self.ids
        if not move_ids:
            return
        pending = self.env.cr.precommit.data.setdefault(_PRECOMMIT_DATA_KEY, set())
        pending.update(move_ids)
        # sudo: precommit SQL balance check must validate moves across companies
        self.env.cr.precommit.add(
            self.env["account.move"].sudo()._precommit_check_alt_balanced
        )

    @api.model
    def _precommit_check_alt_balanced(self):
        pending = self.env.cr.precommit.data.pop(_PRECOMMIT_DATA_KEY, None)
        if not pending:
            return
        moves = (
            self.browse(sorted(pending))
            .exists()
            .filtered(
                lambda move: move.state == "posted" and move.company_id.alt_currency_id
            )
        )
        if moves:
            moves._check_alt_balanced()

    # -------------------------------------------------------------------------
    # CORE ORM OVERRIDES
    # -------------------------------------------------------------------------

    def _check_external_move_alt_write(self, vals, is_create=False):
        if self.env.context.get("alt_internal_write") is _ALT_INTERNAL_WRITE_TOKEN:
            return
        forbidden_vals = _PROTECTED_MOVE_ALT_FIELDS & vals.keys()
        if forbidden_vals:
            raise AccessError(
                self.env._(
                    "Direct modification of system alternate-currency fields "
                    "(%(fields)s) on journal entries is not allowed.",
                    fields=format_list(self.env, sorted(forbidden_vals)),
                )
            )
        if is_create:
            forbidden_defaults = (
                _PROTECTED_MOVE_ALT_DEFAULT_KEYS & self.env.context.keys()
            )
            if forbidden_defaults:
                raise AccessError(
                    self.env._(
                        "Setting default context keys for system alternate-currency "
                        "fields (%(keys)s) is not allowed.",
                        keys=format_list(self.env, sorted(forbidden_defaults)),
                    )
                )

    def _prepare_create_values(self, vals_list):
        result_vals_list = super()._prepare_create_values(vals_list)
        is_internal = (
            self.env.context.get("alt_internal_write") is _ALT_INTERNAL_WRITE_TOKEN
        )
        for raw_vals, merged_vals in zip(vals_list, result_vals_list, strict=True):
            injected = [
                fname
                for fname in _PROTECTED_MOVE_ALT_FIELDS
                if fname not in raw_vals and merged_vals.get(fname)
            ]
            if not injected:
                continue
            if not is_internal:
                raise AccessError(
                    self.env._(
                        "Default value injection of system alternate-currency "
                        "fields (%(fields)s) on journal entries is not allowed.",
                        fields=format_list(self.env, sorted(injected)),
                    )
                )
            for fname in injected:
                merged_vals[fname] = 0.0 if fname == "alt_rate" else False
        return result_vals_list

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_external_move_alt_write(vals, is_create=True)
        moves = super().create(vals_list)
        raw_id = self.env.context.get("alt_rate_from_move_id")
        if raw_id is not None and raw_id is not False:
            by_origin = defaultdict(lambda: self.env["account.move"])
            for move in moves.filtered(
                lambda m: m.move_type == "entry" and m.company_id.alt_currency_id
            ):
                origin = move._resolve_alt_rate_origin()
                if origin:
                    by_origin[origin.id] |= move
            for origin_id, origin_moves in by_origin.items():
                origin_moves.with_context(
                    alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN,
                    skip_is_manually_modified=True,
                ).write({"alt_rate_origin_move_id": origin_id})
        return moves

    def _lock_candidate_alt_companies(self, draft_moves, pre_vals):
        company_ids = set(draft_moves.company_id.ids)
        if pre_vals.get("company_id"):
            company_ids.add(pre_vals["company_id"])
        if pre_vals.get("journal_id"):
            j_comp_id = (
                self.env["account.journal"].browse(pre_vals["journal_id"]).company_id.id
            )
            if j_comp_id:
                company_ids.add(j_comp_id)
        if not company_ids:
            return False
        sorted_cids = tuple(sorted(company_ids))
        self.env.cr.execute(
            SQL(
                "SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR KEY SHARE",
                sorted_cids,
            )
        )
        return any(
            self.env["res.company"].browse(sorted_cids).mapped("alt_currency_id")
        )

    def _check_unmodifiable_posted_pre_vals(self, draft_moves, pre_vals):
        if self.env.context.get("skip_readonly_check"):
            return
        for move in draft_moves:
            modified = self._field_will_change_list(
                move, pre_vals, _UNMODIFIABLE_POSTED_FIELDS
            )
            if modified:
                raise UserError(
                    self.env._(
                        "You cannot modify the following readonly fields on the "
                        "posted move %(move)s: %(fields)s",
                        move=move.name or move.ref or move.id,
                        fields=", ".join(
                            self._fields[fname]._description_string(self.env)
                            for fname in modified
                        ),
                    )
                )

    def write(self, vals):
        self._check_external_move_alt_write(vals)
        if vals.get("state") != "posted":
            return super().write(vals)

        draft_moves = self.filtered(lambda move: move.state == "draft")
        if not draft_moves:
            return super().write(vals)

        posting_keys = {"state", "posted_before"}
        pre_vals = {k: v for k, v in vals.items() if k not in posting_keys}
        posting_vals = {k: v for k, v in vals.items() if k in posting_keys}
        if not self._lock_candidate_alt_companies(draft_moves, pre_vals):
            return super().write(vals)

        if pre_vals:
            self._check_unmodifiable_posted_pre_vals(draft_moves, pre_vals)
            super(AccountMove, draft_moves).write(pre_vals)
            draft_moves.invalidate_recordset(["alt_currency_id"])
            draft_moves.line_ids.invalidate_recordset(["alt_currency_id"])

        draft_to_post = draft_moves.filtered(
            lambda move: move.company_id.alt_currency_id
        )
        if draft_to_post:
            draft_to_post._check_alt_fx_journal_zero_balance()
            for move in draft_to_post._sort_moves_for_alt_computation():
                allow_rounding = not (
                    move.company_id.alt_fx_journal_id
                    and move.journal_id == move.company_id.alt_fx_journal_id
                )
                move._compute_move_alt_amounts(allow_rounding_line=allow_rounding)

        res = super(AccountMove, draft_moves).write(posting_vals)
        non_draft = self - draft_moves
        if non_draft:
            super(AccountMove, non_draft).write(vals)
        if draft_to_post:
            draft_to_post._enqueue_alt_balance_check()
        return res

    def _post(self, soft=True):
        raw_id = self.env.context.get("alt_rate_from_move_id")
        if raw_id is not None and raw_id is not False:
            by_origin = defaultdict(lambda: self.env["account.move"])
            for move in self.filtered(
                lambda m: m.state == "draft" and m.company_id.alt_currency_id
            ):
                origin = move._resolve_alt_rate_origin()
                if origin and move.alt_rate_origin_move_id != origin:
                    by_origin[origin.id] |= move
            for origin_id, origin_moves in by_origin.items():
                origin_moves.with_context(
                    alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN,
                    skip_is_manually_modified=True,
                ).write({"alt_rate_origin_move_id": origin_id})
        posted = super(
            AccountMove,
            self.with_context(alt_rate_from_move_id=False, alt_reversing_moves=False),
        )._post(soft=soft)
        posted = posted.with_env(self.env)
        posted._check_alt_balanced()
        return posted

    def _compute_cogs_move_alt_amounts(self, move, move_lines, stock_amounts):
        alt_currency = move.company_id.alt_currency_id
        company_currency = move.company_currency_id
        if not move.alt_rate:
            raise UserError(
                self.env._(
                    "Cannot compute alternate-currency COGS lines for %(move)s "
                    "because its alternate rate is not set.",
                    move=move.display_name,
                )
            )
        move_cogs_alt = {}
        move_cogs_src = {}
        for line in move_lines:
            stock_val = stock_amounts.get(line.id)
            if stock_val is not None:
                move_cogs_alt[line.id] = alt_currency.round(stock_val)
                move_cogs_src[line.id] = "stock"
            else:
                move_cogs_alt[line.id] = alt_currency.round(
                    line.balance / move.alt_rate
                )
                move_cogs_src[line.id] = "converted"

        cogs_delta = alt_currency.round(-sum(move_cogs_alt.values()))
        if not alt_currency.is_zero(cogs_delta):
            converted_cogs = [
                line for line in move_lines if move_cogs_src[line.id] == "converted"
            ]
            cogs_rounding_cap = max(2, len(converted_cogs)) * alt_currency.rounding
            if (
                float_compare(
                    abs(cogs_delta),
                    cogs_rounding_cap,
                    precision_rounding=alt_currency.rounding,
                )
                <= 0
            ):
                eligible = [
                    line
                    for line in converted_cogs
                    if not company_currency.is_zero(line.balance)
                    and not _alt_flips_sign(
                        line.balance, move_cogs_alt[line.id] + cogs_delta, alt_currency
                    )
                ]
                if eligible:
                    target = max(
                        eligible, key=lambda line: (abs(line.balance), line.id)
                    )
                    move_cogs_alt[target.id] = alt_currency.round(
                        move_cogs_alt[target.id] + cogs_delta
                    )

        move._write_alt_amounts(
            {
                line_id: {
                    "balance_alt": move_cogs_alt[line_id],
                    "alt_source": move_cogs_src[line_id],
                }
                for line_id in move_cogs_alt
            }
        )

    def _create_cogs_lines(self):
        cogs_lines = super(
            AccountMove,
            self.with_context(
                alt_skip_check_balanced_recompute=_ALT_SKIP_CHECK_BALANCED_TOKEN
            ),
        )._create_cogs_lines()
        cogs_lines = cogs_lines.with_env(self.env)
        alt_cogs = cogs_lines.filtered(
            lambda line: (
                line.company_id.alt_currency_id and line.move_id.state == "posted"
            )
        )
        if alt_cogs:
            stock_amounts = alt_cogs._compute_lines_alt_amounts()
            lines_by_move = defaultdict(list)
            for line in alt_cogs:
                lines_by_move[line.move_id].append(line)
            for move, move_lines in lines_by_move.items():
                self._compute_cogs_move_alt_amounts(move, move_lines, stock_amounts)
        return cogs_lines

    @staticmethod
    def _get_alt_lines_snapshot(move):
        return tuple(
            sorted(
                (
                    line.id,
                    line.balance,
                    line.amount_currency,
                    line.account_id.id,
                    line.currency_id.id,
                    line.display_type,
                )
                for line in move.line_ids
            )
        )

    @contextmanager
    def _check_balanced(self, container):
        with self._disable_recursion(
            container, "alt_check_balanced_disabled", default=False, target=True
        ) as alt_disabled:
            if (
                alt_disabled
                or self.env.context.get("alt_internal_write")
                is _ALT_INTERNAL_WRITE_TOKEN
                or self.env.context.get("alt_skip_check_balanced_recompute")
                is _ALT_SKIP_CHECK_BALANCED_TOKEN
                or not self.env.context.get("check_move_validity", True)
            ):
                with super()._check_balanced(container):
                    yield
                return

            pre_moves = container.get("records", self).filtered(
                lambda m: m.company_id.alt_currency_id
            )
            pre_draft_ids = set(pre_moves.filtered(lambda m: m.state == "draft").ids)
            pre_posted_snapshots = {
                move.id: self._get_alt_lines_snapshot(move)
                for move in pre_moves.filtered(lambda m: m.state == "posted")
            }
            with super()._check_balanced(container):
                yield

            after_moves = (
                container.get("records", self)
                .exists()
                .filtered(
                    lambda m: m.state == "posted" and m.company_id.alt_currency_id
                )
            )
            dirty_alt_moves = after_moves.filtered(
                lambda m: (
                    (
                        m.id in pre_posted_snapshots
                        and self._get_alt_lines_snapshot(m)
                        != pre_posted_snapshots[m.id]
                    )
                    or (m.id not in pre_posted_snapshots and m.id not in pre_draft_ids)
                )
            )
            if dirty_alt_moves:
                company_ids = tuple(sorted(set(dirty_alt_moves.company_id.ids)))
                if company_ids:
                    self.env.cr.execute(
                        SQL(
                            "SELECT id FROM res_company WHERE id IN %s "
                            "ORDER BY id FOR KEY SHARE",
                            company_ids,
                        )
                    )
                for move in dirty_alt_moves._sort_moves_for_alt_computation():
                    allow_rounding = not move.inalterable_hash and not (
                        move.company_id.alt_fx_journal_id
                        and move.journal_id == move.company_id.alt_fx_journal_id
                    )
                    move._compute_move_alt_amounts(allow_rounding_line=allow_rounding)
                dirty_alt_moves._check_alt_balanced()

    def copy_data(self, default=None):
        vals_list = super().copy_data(default=default)
        for vals in vals_list:
            if "line_ids" in vals:
                vals["line_ids"] = [
                    cmd
                    for cmd in vals["line_ids"]
                    if not (
                        cmd[0] == Command.CREATE
                        and isinstance(cmd[2], dict)
                        and cmd[2].get("display_type") == "alt_rounding"
                    )
                ]
        return vals_list

    def _reverse_moves(self, default_values_list=None, cancel=False):
        reverse_moves = super(
            AccountMove,
            self.with_context(
                alt_reversing_moves=_ALT_REVERSING_MOVES_TOKEN,
                alt_rate_from_move_id=False,
            ),
        )._reverse_moves(default_values_list=default_values_list, cancel=cancel)
        reverse_moves = reverse_moves.with_env(self.env)
        reverse_moves.filtered(
            lambda m: m.state == "draft" and m.company_id.alt_currency_id
        )._bind_reversal_origin_lines()
        return reverse_moves
