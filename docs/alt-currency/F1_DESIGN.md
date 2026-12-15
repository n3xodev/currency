# Phase F1 Design Specification: Alternate Currency Accounting Core (`currency_alt_account`)

*   **Phase:** F1 — Accounting Core (no reconciliation, no inventory valuation)
*   **Author:** Miguel Gozaine
*   **Status:** Approved (Revision 8)
*   **Date:** 2026-12-14
*   **Target Repository / Module / Branch:** `addons/currency` / `currency_alt_account` / `20.0-alt-currency-f1`
*   **Architecture Baseline:** [DESIGN.md](DESIGN.md) (v6)
*   **Decisions in Scope:** [DECISIONS.md](DECISIONS.md) (`D6` reversal rate inheritance, `D10` withholding rate context persistence, `D15` document rate date, `D23` non-fiscal journal `alt_fx_journal_id` & `balance == 0` guard, `D26` `currency_rate_update` dependency, `D27` deterministic line precedence & rounding, `D28` cash-basis tax rate inheritance, `D29` minimal schema & lifecycle guards, `D30` decoupling from `currency_account`)
*   **Verified Odoo 20 Core SHA:** `7d8d985d0` (branch `20.0`)
*   **Document Authority Rule:** [DECISIONS.md](DECISIONS.md) > [DESIGN.md](DESIGN.md) (cross-phase architecture, consolidated schema §4, locked F1 contracts §6.4, verified core table §10.3, phase boundaries §12) > `F1_DESIGN.md` (Phase F1 specification and implementation plan).

---

## Overview

Phase F1 delivers the base accounting module `currency_alt_account` in the `currency` repository. For companies that configure an alternate reporting currency (`res.company.alt_currency_id`, typically USD alongside legal company currency VES/Bs), the module persists a historical exchange rate (`alt_rate`) on every posted journal entry (`account.move`) and historical alternate-currency amounts (`balance_alt`, `debit_alt`, `credit_alt`, `alt_source`) on every posted journal item (`account.move.line`).

When `res.company.alt_currency_id` is unset, all posting, rate-lookup, balance-computation, and transaction-precommit hooks behave as no-ops; alternate-currency fields and columns on the journal entry form stay hidden, while Accounting Settings exposes the opt-in configuration and the journal-items list view adds alternate columns hidden by default (`optional="hide"`).

Phase F1 excludes reconciliation tracking (Phase F2) and inventory valuation (Phase F3a), while locking and documenting the cross-phase contracts in [DESIGN.md](DESIGN.md) (§4.2, §6.4, §10.3) so F2 and F3a can proceed in parallel (`F1 -> (F2 || F3a)`).

## The Problem

Venezuelan companies keeping legal accounting in Bolívares (`Bs`, company currency) while operating operationally in an alternate currency (`USD`) currently lack persisted historical alternate-currency amounts on journal items. Downstream reports convert legal balances at query time using current rates or slow document-date lookups that fall back silently on error, distorting historical profit-and-loss, balance-sheet, and partner balances under devaluation.

Before reconciliation adjustments (F2), inventory costing (F3a), or historical SQL reports (F4–F5) can be implemented, the accounting core must guarantee four properties when entries post:

1.  Every posted journal entry resolves a deterministic historical rate (`alt_rate`) under same-day (`name <= date`) rate semantics and inherits origin rates for reversals, cash-basis tax entries, and withholding moves.
2.  Every posted journal item persists its historical alternate-currency amount (`balance_alt`, `debit_alt`, `credit_alt`) and provenance (`alt_source`) following a single deterministic precedence order.
3.  Every posted journal entry sums to zero in the alternate currency (`SUM(balance_alt) == 0` at `alt_currency.decimal_places`), absorbing rounding and conversion residuals without modifying foreign-currency, tax, inventory, or manual lines.
4.  Extension hooks and internal write APIs are defined and aligned with verified Odoo 20 core (`7d8d985d0`) seams so F2 and F3a can integrate without modifying core F1 logic.

## Glossary & Core Conventions

*   **Company currency (`Bs` / `VES`):** Legal base currency of `res.company.currency_id`.
*   **Alternate currency (`alt`):** Optional reporting currency configured in `res.company.alt_currency_id` (distinct from `company.currency_id`). The module never hardcodes USD.
*   **`alt_rate` orientation convention:** `alt_rate` always represents **units of company currency per 1 unit of alternate currency** (for example, `100.00 Bs / 1 USD`). Odoo's `res.currency.rate.rate` stores the inverse orientation: alternate-currency units per 1 company-currency unit (`0.01 USD / 1 Bs`).
    *   *Worked example:* With `1 USD = 100 Bs` (`res.currency.rate.rate = 0.01`), `alt_rate = 100.0`. A company-currency line with `balance = 10,000.00 Bs` converts to `round(10,000.00 / 100.0) = 100.00 USD`.
*   **`currency_rate_update` dependency (`D26`):** Core Odoo 20 selects exchange rates using strict `name < date`, applying day `D`'s rate only on `D + 1`. `currency_rate_update` overrides `res.currency._get_rates` to restore `name <= date` semantics (applying day `D`'s rate on day `D`). `currency_alt_account` depends directly on `currency_rate_update` to inherit same-day lookup without duplicating date-shift logic.
*   **Non-fiscal alternate-currency journal (`res.company.alt_fx_journal_id`, `D23`):** A dedicated miscellaneous journal (`type == 'general'`, distinct from `company.currency_exchange_journal_id`, belonging to the same company) reserved for alternate-currency-only entries (`alt_source == 'alt_only'`). Every line posted in this journal must carry legal company-currency `balance == 0`, leaving legal Bs ledgers and the Venezuelan legal diary book unaffected while storing alternate-currency adjustments inside `account.move.line`. Valid `alt_only` moves in this journal are created programmatically by internal workflows (F2 manual difference regularization, F3a inventory revaluations, and tests) via the private helper `account.move._create_alt_only_move()`.
*   **Cash-basis tax entry (`CABA`, `D28`):** An Odoo `tax_cash_basis` journal entry created when a cash-basis tax becomes exigible on payment, linked to its source invoice via `account.move.tax_cash_basis_origin_move_id`.
*   **Sign invariant:** Every posted accountable line satisfies `sign(balance_alt) in {0, sign(balance)}`, except explicitly exempt categories (`fx`, `alt_only`, `manual`, `stock` — allowing legitimate F3a standard-cost price differences and late-bill inventory adjustments with zero or opposite-sign legal `balance` per [DESIGN.md §5.4](DESIGN.md) — `amount_currency` lines with `balance == 0`, and `reversal` lines whose root `alt_origin_line_id` — walking chained reversals via a bounded recursive CTE — belongs to an exempt category). Additionally, posted moves with `alt_rate != 0` cannot carry accountable lines with `alt_source IS NULL`.
*   **Ecosystem companion modules referenced in F1 boundaries:**
    *   `account_reconcile_oca`: OCA bank reconciliation addon. Its `edit` mode mutates lines on an already-posted bank move inside `with move._check_balanced(container):` (removing suspense lines and adding replacement + FX lines) and immediately reconciles without calling `_post()`. Its `keep` mode creates a separate bank/cash journal entry whose `statement_line_id` is `False`.
    *   `l10n_ve_seniat`: Venezuelan fiscal localization for SENIAT (the Venezuelan tax authority). On fiscal credit notes for USD invoices, it converts the refund currency to `Bs` before posting while preserving `reversed_entry_id`. On VE fiscal companies, it also guards `res.currency.rate`: `write()` honors `l10n_ve_allow_historical_rate_write` and `l10n_ve_skip_currency_rate_validation`, while `unlink()` is blocked unconditionally.
    *   `l10n_ve_withholding` & `l10n_ve_igtf`: Venezuelan tax addons for VAT/ISLR/municipal withholdings (Phase F2 emits `alt_rate_from_move_id` per `D10`) and IGTF (Venezuelan foreign-currency transaction tax, validated in full-stack integration Phase F6).
    *   `currency_account`: Sibling addon in `addons/currency` that supports manual line-level Bs rate overrides (`price_subtotal_currency`, `manually_price_subtotal_currency`), altering `balance` without changing `amount_currency`. `currency_alt_account` has zero dependency on `currency_account` (`D30`).
    *   `currency_rate_update_enterprise`: Sibling Enterprise bridge in `addons/currency` that hides Odoo's native `update_exchange_rates` settings block in favor of `currency_rate_update`.
*   **`alt_source` taxonomy (stored on `account.move.line`):**

| Value | Meaning | Entry Predicate (evaluated in strict order) | Formula for `balance_alt` |
|---|---|---|---|
| `manual` | Accountant-entered override on a draft manual journal entry (`move_type == 'entry'`, outside `alt_fx_journal_id`). | `line.sudo().alt_manual is True` | Preserves entered `balance_alt` (rounded to `alt_currency`). |
| `alt_only` | Alternate-currency-only adjustment line (`balance == 0`). | Pre-populated `line.alt_source == 'alt_only'` inside `move.journal_id == company.alt_fx_journal_id` (created via internal API `_create_alt_only_move()` or reversed from `alt_fx_journal_id`), or fallback `alt_rounding` line appended during posting. | Preserves pre-populated `balance_alt`, or receives residual `delta`. |
| `stock` | Historical inventory valuation, COGS, price-difference, or landed-cost amount supplied by Phase F3a. | Batch hook `_compute_lines_alt_amounts()` (delegating to `_compute_line_alt_amount()`) returns a non-`None` float (always empty in standalone F1). | `alt_currency.round(hook_result)` |
| `reversal` | Exact 1-to-1 negated copy of an original line on a reversal move. | `move.reversed_entry_id` is set, `line.alt_origin_line_id` is set, `bool(origin.alt_source)` is True, `company_currency.is_zero(line.balance + origin.balance)`, and either `(line.currency_id == origin.currency_id and line.currency_id.is_zero(line.amount_currency + origin.amount_currency))` or `line.currency_id == company_currency` (cross-currency fiscal Bs refund of a foreign invoice). | `-origin.balance_alt` |
| `fx` | Core reconciliation exchange-difference move (`account.partial.reconcile.exchange_move_id`) or bank/cash journal FX counterpart line. | Helper `_with_alt_exchange_move_context()` (unforgeable sentinel token emitted by Phase F2 on `move_type == 'entry'` moves without `tax_cash_basis_origin_move_id` or `reversed_entry_id`; inactive in standalone F1, where core exchange-difference moves fall through to `converted` to stay balanced without F2's partial-reconciliation adjustment) or `line._is_alt_fx_line() is True`. | Initialized to `0.0` (in F2, `exchange_move_id` is finalized later by `account.partial.reconcile.write` once the reconciliation's alternate FX difference is known); on bank/cash/credit or statement moves outside `_with_alt_exchange_move_context()`, lines matching `_is_alt_fx_line()` carry `amount_currency == 0` and non-zero legal `balance` (pure Bs FX gain/loss on a foreign-currency settlement), so the largest FX line absorbs any residual `delta != 0` unconditionally before rounding limits to balance the alternate-currency bank leg. |
| `amount_currency` | Line natively denominated in the company's alternate currency. | `line.currency_id == alt_currency` | `line.amount_currency` |
| `converted` | Company-currency (`Bs`) or third-currency (`EUR`, etc.) line converted at the move's historical `alt_rate`. | Fallback for all remaining accountable lines. | `alt_currency.round(line.balance / move.alt_rate)` |

Non-accountable display lines (`display_type` in `('line_section', 'line_subsection', 'line_note')`) receive `balance_alt = debit_alt = credit_alt = 0.0` and `alt_source = False`, and never participate in rounding absorption.

## Goals

1.  **Minimal F1 Schema ([DESIGN.md §4.1 & §12](DESIGN.md)):** Add only the F1-owned fields on `res.company`, `res.config.settings`, `account.move`, and `account.move.line`, with `alt_currency_id` as `currency_field` on every alternate Monetary field and a dedicated `display_type` value `'alt_rounding'` for fallback rounding lines.
2.  **Deterministic Rate Resolution & Inheritance:** Provide company-level rate lookup (`res.company._get_alt_rate`) and move-level resolution using `invoice_date or date` for invoices, credit notes, and receipts (`D15`) and `date` otherwise, inheriting rates in strict precedence: (1) `alt_rate_from_move_id` context / persisted `alt_rate_origin_move_id` (`D10`, `D29`), (2) `reversed_entry_id` (`D6`), (3) `tax_cash_basis_origin_move_id` (`D28`), (4) same-day rate via `currency_rate_update` (`D26`).
3.  **Deterministic Line Classification, Rounding & Zero-Balance Invariant:** Implement the [DESIGN.md §6.2](DESIGN.md) precedence chain including the extensible `_compute_lines_alt_amounts()` / `_compute_line_alt_amount()` hooks (returning empty / `None` in F1 so stock and COGS fall through to `converted`), tier-filtered rounding absorption on eligible `converted` lines up to `rounding_cap = max(2, len(converted_eligible)) * alt_currency.rounding`, fallback `alt_rounding` (`alt_source='alt_only'`) line creation during posting (outside `alt_fx_journal_id`) when no eligible target can absorb `delta`, and both zero-balance (`ROUND(SUM(balance_alt), dp) = 0`) and sign-invariant verification at posting and transaction precommit (`D27`).
4.  **Reversal Lineage:** Populate `account.move.line.alt_origin_line_id` deterministically on move reversals (including dynamic `tax` and `payment_term` lines) and support reversing `alt_only` entries in `alt_fx_journal_id`.
5.  **Lifecycle Guards & Opt-Out Isolation (`D23`, `D29`):** Enforce the `alt_fx_journal_id` `balance == 0` guard, bidirectional journal/company configuration constraints, missing-rate `UserError`, `alt_currency_id` change lock when posted `balance_alt != 0` lines exist, `alt_manual` manager-only draft-entry enforcement, `button_draft` + re-post recomputation, and no-op computation when `company.alt_currency_id` is unset.
6.  **Reusable Test Rate Fixtures & F1 Verification Suite:** Provide a reusable test base class with consecutive rates (`100`, `125`, `200`, `300` Bs/USD) per [DESIGN.md §11](DESIGN.md) and automated tests covering [DESIGN.md §12](DESIGN.md) F1 acceptance scenarios (`1`, `2`, `3`, `5`, `7 core`, `12`, `18`).
7.  **Locked Cross-Phase Contracts ([DESIGN.md §4.2, §6.4 & §10.3](DESIGN.md)):** Maintain exact field ownership, hook signatures, internal write APIs, verified Odoo 20 HEAD (`7d8d985d0`) symbols, and F2's `account.partial.reconcile` extension boundary in `DESIGN.md`.

## Non-Goals

Per [DESIGN.md §12](DESIGN.md), the following items are out of scope for Phase F1:

*   **Phase F2 reconciliation fields and hooks:** `account.move.alt_open_diff_count`, `account.move.alt_open_diff_amount`, `account.partial.reconcile.{alt_currency_id, alt_diff, alt_diff_state, alt_move_id}`, `account.partial.reconcile.{create, write, unlink}`, `account.change.lock.date` period-close warning fields/views, asymmetric foreign-to-Bs reconciliation rate override in `_prepare_move_line_residual_amounts` (`D9`, active only when `alt_currency_id` is configured), `_create_exchange_difference_moves` emitter of `alt_creating_exchange_move`, invoice Bs warning banner, differences list view, and `l10n_ve_withholding` changes (`D10`).
*   **Phase F3a/F3b inventory & sales:** `currency_alt_stock`, `currency_alt_stock_landed_costs`, `currency_alt_sale`, `stock.move.value_alt`, `product.standard_price_alt`, and `currency_account` cleanup (`D30`).
*   **Phase F4/F5 reports:** Enterprise and Community accounting reports and inventory books (`l10n_ve_reports*`).
*   **Dependency on `currency_account` or `l10n_ve*`:** `currency_alt_account` depends exclusively on `account` and `currency_rate_update`.
*   **Backfill of pre-existing posted moves:** Historical backfill belongs to a separate optional phase ([DESIGN.md §12](DESIGN.md), Optional C).

## Documented Assumptions & Open Questions

No blocking open questions remain for F1. The following design assumptions are locked:

*   **Assumption A1 (Missing-rate guard strictness):** When `company.alt_currency_id` is set, missing-rate validation checks whether any `res.currency.rate` row exists for `(alt_currency_id, company_id in (company.root_id.id, False))` (matching [DECISIONS.md](DECISIONS.md) D29). If rates exist only for dates strictly after `rate_date`, Odoo core + `currency_rate_update`'s earliest-rate fallback applies (`addons/currency/currency_rate_update/tests/test_same_day_rate.py:69-73`) rather than returning `1.0`, and F1 logs a structured warning so post-dated fallback is visible in monitoring.
*   **Assumption A2 (Multi-company branch configuration):** `res.company.alt_currency_id` and `res.company.alt_fx_journal_id` are stored per company so sibling and branch companies opt in independently, while exchange rates resolve against `company.root_id` (the top-level parent company in Odoo's multi-branch hierarchy) per Odoo 20 core `res.currency._get_rates`.
*   **Assumption A3 (`alt_only` moves in `alt_fx_journal_id`):** Moves posted in `alt_fx_journal_id` still resolve and store `alt_rate` (enforcing D29 rate presence) while preserving `alt_source='alt_only'` and `balance_alt` on their lines without Bs conversion; any `delta != 0` raises `ValidationError` (`allow_rounding_line=False`). Reversing them via `_reverse_moves()` negates `balance_alt` and preserves `alt_source='alt_only'` under an unforgeable reversal token recognized by `account.move.line` creation guards.
*   **Assumption A4 (`account.move.alt_currency_id` retained in F1):** Although `account.move` has no stored alternate Monetary fields until F2 (`alt_open_diff_amount`), `account.move.alt_currency_id` (`store=False`, `related='company_id.alt_currency_id'`) is included in F1 per [DESIGN.md §12](DESIGN.md) to drive conditional visibility on the journal entry form so opt-out companies see no alternate-currency fields or columns there.
*   **Assumption A5 (Batch + single-line extension hook contract):** `account.move.line._compute_lines_alt_amounts(self) -> dict[int, float]` is the batch entry point invoked once per move/COGS batch after `move.alt_rate` is stored; its base implementation delegates line-by-line to `account.move.line._compute_line_alt_amount(self) -> float | None` (returning `None` in F1). F1 rounds any non-`None` value via `alt_currency.round(...)` and assigns `alt_source='stock'`.
*   **Assumption A6 (Audit-trail hash compatibility):** Alternate-currency columns (`balance_alt`, `debit_alt`, `credit_alt`, `alt_source`) are not added to `_get_integrity_hash_fields()`, preserving compatibility with `journal.restrict_mode_hash_table=True` for internal post-hash updates (`_create_cogs_lines()`, F2 `exchange_move`, F3a `_update_accounting_entries`), while external writes to posted moves remain blocked by F1's write guard.
*   **Assumption A7 (`alt_fx_journal_id` optional at F1 activation):** Setting `alt_currency_id` does not require `alt_fx_journal_id` immediately in F1; `alt_fx_journal_id` is validated when configured (`type == 'general'`, `!= currency_exchange_journal_id`, same company) and required only when creating `alt_only` entries in that journal (F2/F3a).

## Critical User Journeys (CUJs)

### CUJ 1: Posting an Invoice in the Alternate Currency (USD) — Scenarios 1 & 5

*   **Given:** A company with `currency_id = VES`, `alt_currency_id = USD`, and a rate of `100 Bs/USD` on Day 1.
*   **When:** An accountant (including a non-manager invoicing user with `account.group_account_invoice`) posts a customer invoice for `100 USD + 16% VAT` on Day 1, or posts a USD invoice whose line `balance` in Bs was manually adjusted while `amount_currency` remained unchanged (standalone rate-divergence case and co-installed `currency_account` manual line rate case).
*   **Then:** `move.alt_rate == 100.0`; every accountable line has `balance_alt == amount_currency` and `alt_source == 'amount_currency'`; `SUM(balance_alt) == 0.0`; zero `alt_rounding` lines are created; `invoice_line_ids` is unchanged.

### CUJ 2: Posting a Company-Currency (Bs) or Third-Currency (EUR) Invoice with Rounding Residual — Scenarios 2 & 3

*   **Given:** A company with `currency_id = VES`, `alt_currency_id = USD`, and a rate on `invoice_date` producing a `±0.01 USD` rounding residual across multiple lines (e.g., 3 product lines + VAT in Bs, or an invoice in EUR).
*   **When:** The invoice is posted.
*   **Then:** `move.alt_rate` resolves from `invoice_date`; each line converts via `round(balance / alt_rate)` with `alt_source == 'converted'`; the residual `delta` (`|delta| <= rounding_cap`, on a non-zero-balance line without flipping sign relative to `balance`) is absorbed into the highest-priority eligible `converted` line (`payment_term` -> Odoo's automatic balancing line, i.e., the suspense/balancing line auto-generated for unbalanced manual entries -> largest `converted` line, never `tax_line_id` or `amount_currency`); `SUM(balance_alt) == 0.0`. If no eligible `converted` line can absorb `delta` within `rounding_cap`, a fallback `display_type='alt_rounding'` line (`balance = 0`, `balance_alt = delta`, `alt_source = 'alt_only'`) is appended before posting without appearing in `invoice_line_ids`.

### CUJ 3: Full Reversal and Partial Edited Credit Note — Scenario 7 (Core)

*   **Given:** A posted Bs invoice on Day 1 (`100 Bs/USD`) and a new rate on Day 2 (`125 Bs/USD`).
*   **When:**
    1.  The accountant creates and posts a full reversal on Day 2 (`_reverse_moves`), OR
    2.  The accountant creates a reversal on Day 2, edits a line quantity or price to make it a partial credit note, and posts it.
*   **Then:** Both moves inherit `alt_rate == 100.0` from `reversed_entry_id`. On the full reversal, unedited lines match `-origin.balance` and get `balance_alt = -origin.balance_alt` with `alt_source = 'reversal'`. On the partial edited credit note, edited lines fail the exact-opposite balance check and convert via `converted` at `100.0 Bs/USD` without modifying other lines' provenance, while `SUM(balance_alt) == 0.0`.

### CUJ 4: Cash-Basis Tax Entry (`tax_cash_basis`) — Scenario 12

*   **Given:** A Bs invoice posted on Day 1 (`100 Bs/USD`) with cash-basis VAT and a Bs payment posted on Day 2 (`125 Bs/USD`) generating a cash-basis entry with `tax_cash_basis_origin_move_id == invoice`.
*   **When:** The cash-basis entry posts on Day 2.
*   **Then:** It inherits `alt_rate == 100.0` from `tax_cash_basis_origin_move_id` (`D28`), closing the VAT transition account to `0.00 USD`.

### CUJ 5: Manual Entry Override (`alt_manual`) and Guard Enforcement — Scenario 18

*   **Given:** A draft manual journal entry (`move_type == 'entry'`, outside `alt_fx_journal_id`) in a company with `alt_currency_id = USD`.
*   **When:** An Accounting Manager (`account.group_account_manager`) edits `balance_alt` on one or more draft lines and attempts to post.
*   **Then:** Edited lines automatically set `alt_manual = True` and `alt_source = 'manual'`. If the resulting lines sum to `0.00 USD`, posting succeeds and preserves the manual values (including across `button_draft` + re-post unless `alt_manual` is unchecked). If any residual `delta != 0` remains on a move with `any(l.sudo().alt_manual)`, posting raises `ValidationError` and never patches the imbalance with rounding or fallback lines. Non-managers attempting to write `balance_alt` or `alt_manual` receive `AccessError`; manual edits on non-`entry` moves, posted moves, or moves inside `alt_fx_journal_id` receive `UserError`.

### CUJ 6: Non-Fiscal Journal Guards, Missing Rate Guard, and Company Currency Lock — Scenario 18

*   **Given:** A company with `alt_currency_id = USD` and `alt_fx_journal_id` configured.
*   **When:**
    1.  A user attempts to post a move in `alt_fx_journal_id` containing a line with `balance != 0`, OR
    2.  An admin attempts to set `alt_fx_journal_id == currency_exchange_journal_id` (from either side), assign a non-`general` journal, a cross-company journal, or an existing journal that already contains posted lines with `balance != 0` or any lines with `alt_manual = True`, or change the referenced journal's `type` or `company_id`, OR
    3.  A user attempts to post a move when zero `res.currency.rate` rows exist for `(USD, company.root_id or False)`, OR
    4.  An admin attempts to change or clear `company.alt_currency_id` after posted lines with `balance_alt != 0` exist.
*   **Then:** Each operation is rejected with a `UserError` or `ValidationError` naming the offending journal, move, currency, or company.

### CUJ 7: Opt-Out Company Behavior Without `alt_currency_id` — Scenario 18

*   **Given:** A company with `alt_currency_id = False` and zero `res.currency.rate` rows in the database.
*   **When:** Users create, post, reverse, edit, or delete invoices, bills, and manual entries (including in multi-company batches alongside a company with `alt_currency_id` set).
*   **Then:** No missing-rate error is raised, no `alt_rate` or `balance_alt` is computed (`0.0` / `False`), alternate-currency elements on the journal entry form stay hidden, journal-items list columns stay hidden by default (`optional="hide"`), and core Odoo posting/write paths execute unaltered.

## Technical Plan (Architecture)

### Lifecycle State Machine & Hook Seam Architecture

To avoid duplicating Odoo 20's `account.move._post()`, F1 segments alternate-currency computation across four posting and mutation seams (`account.move.write`, `_create_cogs_lines`, `_post`, and `_check_balanced`, plus `create` and `_reverse_moves` for lineage) so `alt_rate`, `balance_alt`, and any fallback `alt_rounding` line are sealed *after* date/line normalization and *before* hashing (`_hash_moves`) and auto-reconciliation (`_reconcile_plan`):

```text
  [Draft Move Created]
     |  create(): persist validated alt_rate_origin_move_id from context['alt_rate_from_move_id'] (move_type == 'entry' only)
     |  _reverse_moves(): pass cancel unmodified under unforgeable reversal token; bind draft dynamic lines
     |  external create/write(alt_* fields): reject readonly alt_* writes; Manager + draft + entry (non-alt_fx_journal) -> alt_manual=True
     v
  [Posting Transition: _post(soft=True)]
     |  1. Persist validated alt_rate_origin_move_id from context['alt_rate_from_move_id'], then strip key & reversal token
     |  2. Core _post(): defaults invoice_date, filters future_moves (soft=True),
     |     shifts date past lock_date, includes any linked draft exchange/CABA moves in to_post
     |  3. Core calls to_post.write({'state': 'posted', 'posted_before': True})
     |       |
     |       +--> F1 write() pre-super seam (for draft moves):
     |       |      a. Acquire SELECT ... FROM res_company WHERE id IN %s ORDER BY id FOR KEY SHARE across candidate companies
     |       |         (including any pre_vals company_id/journal_id); early-return super().write(vals) if none enable alt_currency_id
     |       |      b. If non-posting fields exist in pre_vals, enforce core _UNMODIFIABLE_POSTED_FIELDS guard directly (never fail-open),
     |       |         apply pre_vals on draft_moves, and invalidate move/line related alt_currency_id caches
     |       |      c. Filter draft_to_post (company.alt_currency_id set); guard alt_fx_journal_id (balance == 0) & topologically sort batch
     |       |      d. _compute_move_alt_amounts(allow_rounding_line = journal != alt_fx_journal_id):
     |       |           - Remove stale alt_rounding lines (outside alt_fx_journal_id)
     |       |           - Re-bind missing alt_origin_line_id on reversed dynamic lines
     |       |           - Resolve & store move.alt_rate via company._get_alt_rate()
     |       |           - Invoke accountable_lines._compute_lines_alt_amounts() (batch hook)
     |       |           - Classify accountable lines ([DESIGN.md §6.2]) & resolve delta/rounding
     |       |           - Write via move._write_alt_amounts()
     |       |      e. super().write({'state': 'posted', ...}) -> runs _hash_moves(); enqueue precommit check
     |       v
     |  4. Core calls to_post._create_cogs_lines()
     |       +--> F1 _create_cogs_lines(): suppress _check_balanced recompute during super(),
     |            then compute COGS/price-diff alt amounts via _compute_lines_alt_amounts() / converted
     |  5. Core calls _reconcile_plan() / _reconcile_marked() (reads finalized balance_alt; recursively posts new exchange/CABA moves)
     |  6. F1 _post() exit: synchronous _check_alt_balanced() (zero-balance + sign) & discard verified IDs from precommit
     v
  [Posted Move Mutations (OCA edit mode / Imports / F2 / F3a)]
     |  - OCA _reconcile_bank_line_edit mutates lines inside nested with move._check_balanced():
     |      -> Outermost _check_balanced() exit synchronously recomputes dirty posted moves
     |         (allow_rounding_line = not move.inalterable_hash and journal != alt_fx_journal_id) before OCA calls reconcile()
     |  - Authorized F2/F3a updates call move._write_alt_amounts() (unforgeable internal sentinel token)
     |      -> account.move.line.write() enqueues move.id into cr.precommit safety-net check
     |  - check_move_validity=False imports mutate posted lines
     |      -> cr.precommit runs batched SQL zero-balance + sign-invariant verification
     v
  [Reset to Draft: button_draft()]
     |  - Preserves alt_rate_origin_move_id (D29) and alt_manual (D29)
     |  - Next _post() removes stale alt_rounding lines and recomputes alt_rate & balance_alt
     v
  [Duplication: copy()]
     |  - All stored alt_* fields have copy=False; alt_rounding lines stripped in copy_data
```

### Key Architectural Mechanisms

1.  **Topological Batch Ordering:** Within a single `draft -> posted` batch, moves referencing another move in the same batch via `alt_rate_origin_move_id`, `reversed_entry_id`, or `tax_cash_basis_origin_move_id` compute after their origin move (with cycle protection) so inherited `alt_rate` and `origin.balance_alt` are populated first.
2.  **Company-Level Rate Lookup (`res.company._get_alt_rate`):** Centralizes same-day rate resolution (`name <= date`, root-company cache via `res.currency._get_rates`), D29 missing-rate `UserError`, and post-dated fallback warning logging on `res.company` so `account.move` (F1/F2) and non-accounting models (`stock.move`, `stock.landed.cost`, `sale.order.line` in F3a/F3b) share one lookup without cross-layer coupling.
3.  **Tier-Filtered Rounding Absorption & Fallback Isolation:** Eligible `converted` lines (excluding `tax_line_id`) are filtered by non-zero company-currency `balance` and no sign flip relative to `balance` across three priority tiers (`payment_term` -> automatic balancing line -> remaining `converted` lines) before falling back to an `alt_rounding` (`alt_source='alt_only'`) line. Fallback `alt_rounding` is disabled (`allow_rounding_line=False`) on `alt_fx_journal_id` moves (which never convert currency and must raise `ValidationError` on any `delta != 0`) and on hashed moves (`inalterable_hash` set inside `_check_balanced`), raising `ValidationError` synchronously rather than mutating immutable moves or passing unbalanced data to reconciliation.
4.  **Reversal Lineage & `alt_only` Reversal Support:** `account.move._reverse_moves` preserves `cancel=cancel` unmodified and attaches an unforgeable reversal sentinel token (never suppressing the `draft -> posted` seam). In core Odoo, `cancel=True` auto-posts and reconciles the reversal inside `_reverse_moves()` with `move_reverse_cancel=True` and `skip_invoice_sync=True` (preserving `partner_id` on reversed manual entries); downgrading `cancel=True` to `cancel=False` plus manual `_post()` would break that core contract. Static lines receive `alt_origin_line_id` during `copy_data`, while dynamic `tax` and `payment_term` lines recreated by core invoice sync are re-bound 1-to-1 deterministically after copy (for draft reversals) and before posting (for `cancel=True` or edited drafts). Reversal classification uses a per-line exact-opposite check gated on `bool(origin.alt_source)` (protecting reversals of pre-activation legacy moves).
5.  **RPC-Safe Internal Write Boundary & Strict External Guards:** All internal bypasses (`_write_alt_amounts()`, `_create_alt_only_move()`, `_with_alt_exchange_move_context()`, `_reverse_moves()`, `_create_cogs_lines()`) use module-level Python `object()` sentinel tokens checked by identity (`is _TOKEN`, matching Odoo 20 core's `BYPASS_LOCK_CHECK` / `_ignore_tax_lock_date` pattern) so JSON-RPC/XML-RPC callers cannot spoof `env.context` booleans. External `create()` and `write()` calls reject non-internal writes and `default_<field>` context injections targeting system-owned or protected alt fields (`alt_rate`, `alt_rate_origin_move_id`, `alt_source`, `debit_alt`, `credit_alt`, `alt_origin_line_id`, plus `default_balance_alt`/`default_alt_manual` on `create()`), and enforce `account.group_account_manager`, `move_type == 'entry'`, `state == 'draft'`, `company.alt_currency_id` set, and `journal_id != alt_fx_journal_id` on external `balance_alt` / `alt_manual` changes (including `move.write({'journal_id': ..., 'move_type': ...})` constraints). Internal reads of `alt_manual` use `.sudo()` so standard invoicing users (`account.group_account_invoice`) post routine invoices without `AccessError`.
6.  **Cross-Phase Contracts:** Authoritative field ownership, context keys, method signatures, and F2's `account.partial.reconcile` extension boundaries live in [DESIGN.md §4.1–§4.2](DESIGN.md) and [DESIGN.md §6.4](DESIGN.md) to keep one source of truth across F1, F2, and F3a.

## Alternatives Considered

### Alternative A: Computing Alternate Amounts After `super()._post()`

*   **Pros:** Single override in `_post()`.
*   **Cons:** Core `_post()` executes `_hash_moves()` inside `write({'state': 'posted'})` and executes `_reconcile_plan()` before returning. Running after `super()._post()` leaves `balance_alt == 0.0` during auto-reconciliation (breaking F2's `account.partial.reconcile.create()`) and mutates already-posted/hashed moves when appending a fallback `alt_rounding` line.
*   **Reason for Rejection:** Breaks hash immutability and F2 auto-reconciliation invariants verified in Odoo 20 HEAD (`7d8d985d0`).

### Alternative B: Copy-Pasting Core `account.move._post()`

*   **Pros:** Direct control over every step inside `_post()`.
*   **Cons:** Duplicates ~270 lines of core accounting logic, violates [DESIGN.md §2](DESIGN.md) Principle 8 (minimal `super()` extension), and creates high maintenance burden across Odoo 20 point releases.
*   **Reason for Rejection:** High maintenance burden across point releases; using the `write`, `_create_cogs_lines`, `_post`, and `_check_balanced` seams preserves posting, hashing, and reconciliation ordering with zero core duplication.

### Alternative C: Using `display_type = 'product'` or `'rounding'` for Fallback `alt_only` Lines

*   **Pros:** Avoids adding a `selection_add` value to `account.move.line.display_type`.
*   **Cons:** `'product'` injects `0.00` rows into `invoice_line_ids` (corrupting PDFs, portal views, EDI, and SENIAT fiscal output); `'rounding'` is deleted by `_recompute_cash_rounding_lines()` and included in invoice total/tax computation (`addons/account/models/account_move.py:1239, 1245, 3237, 3370`).
*   **Reason for Rejection:** Violates fiscal document integrity on invoices.

### Alternative D: Scoping `_is_alt_fx_line()` to `bool(move.statement_line_id)`

*   **Pros:** Narrow predicate for bank statement edits.
*   **Cons:** Verified in `addons/third-party-addons/account_reconcile_oca/models/account_bank_statement_line.py:815-825` that OCA `keep` mode creates a separate bank/cash journal move with `statement_line_id = False`, which would miss FX detection and generate spurious fallback lines.
*   **Reason for Rejection:** Fails OCA `keep`-mode bank reconciliation.

### Alternative E: Shipping Test Exchange Rates as Module XML Data (`data/*.xml`)

*   **Pros:** Declarative fixtures automatically loaded on install.
*   **Cons:** Inserts synthetic `100/125/200/300` Bs/USD rates into production databases on module install.
*   **Reason for Rejection:** A reusable Python test base class (`CurrencyAltAccountTestCommon`) provides shared fixtures for F1, F2, and F3a without inserting synthetic rates into production databases.

### Alternative F: Adding `currency_account` to `depends` to Test Scenario 5

*   **Pros:** Allows direct reference to `manually_price_subtotal_currency` in every F1 test run.
*   **Cons:** Violates [DECISIONS.md](DECISIONS.md) D30 decoupling between `currency_alt_account` and `currency_account`.
*   **Reason for Rejection:** Separating Scenario 5 into an unconditional standalone core test plus a tagged co-installed integration test preserves zero manifest dependency.

## Risks, Limits & Mitigations

| Risk / Limit | Impact | Mitigation |
|---|---|---|
| **Post-dated rate fallback under Assumption A1** | If a move is backdated before the earliest `res.currency.rate` row, core `_get_rates` applies the earliest future rate (`alt_rate_date > rate_date`) instead of raising. | Matches D29 and `currency_rate_update` behavior while emitting a structured `_logger.warning` with `rate_date`, `alt_rate_date`, and `alt_rate` for operational monitoring. |
| **Unconfigured FX accounts during fallback `alt_rounding`** | If `expense_currency_exchange_account_id` or `income_currency_exchange_account_id` is unset on the company when a fallback line is needed, posting cannot proceed. | Raise a descriptive `UserError` naming the missing company FX account rather than hitting a database `NOT NULL` error. |
| **Temporary `converted` classification for stock & COGS in F1** | Until Phase F3a (`currency_alt_stock`) is installed, inventory and COGS lines convert at document-date `alt_rate` rather than historical layer cost. | Expected by [DESIGN.md §12](DESIGN.md); F1 locks `_compute_lines_alt_amounts()` / `_compute_line_alt_amount()` and `_create_cogs_lines()` hooks so F3a plugs in without F1 changes. |
| **Uncapped fallback `alt_rounding` outside `alt_fx_journal_id`** | Per D27, non-manual moves outside `alt_fx_journal_id` with `abs(delta) > rounding_cap` (e.g., mixed-currency entries or IGTF multi-installment differences) route the residual to `alt_rounding` rather than mutating `amount_currency`/`stock`/`tax_line_id`, which could also mask a buggy F3a hook returning mismatched legs. | `alt_fx_journal_id` moves always set `allow_rounding_line=False` (raising `ValidationError` on any imbalance); outside `alt_fx_journal_id`, every fallback emits a structured `_logger.warning` and is explicitly tagged `display_type='alt_rounding', alt_source='alt_only'` for audit queries. |
| **Concurrent TOCTOU on `res.company.{alt_currency_id, alt_fx_journal_id}` change** | Odoo 20 opens every PostgreSQL cursor at `REPEATABLE READ` (`odoo/sql_db.py:799-808`). Without row-level locking on `res_company`, a posting transaction and a concurrent `res.company.write()` operate on independent frozen snapshots, allowing posted `balance_alt != 0` lines to land after `alt_currency_id` is cleared/changed or posted `balance != 0` lines to land in `alt_fx_journal_id`. | Posting (`account.move.write({'state': 'posted'})`) and `_check_balanced()` acquire `SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR KEY SHARE` (zero contention among concurrent postings or unrelated `UPDATE res_company` `FOR NO KEY UPDATE` writes; triggers PostgreSQL `SerializationFailure` + automatic Odoo retry on a fresh snapshot whenever `res.company.write()` commits first). `res.company.write()` (for `alt_currency_id` or `alt_fx_journal_id` changes) acquires `SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR UPDATE` and then runs its O(1) existence checks on both `self.env.cr` and (outside test mode) a fresh cursor `self.env.registry.cursor()` whose snapshot is guaranteed strictly after every committed posting transaction. |
| **Loose-coupling `alt_rate_from_move_id` context key (`D10`)** | Because `l10n_ve_withholding` emits `alt_rate_from_move_id` without a hard dependency on `currency_alt_account`, it cannot pass a Python sentinel token. | Restrict `alt_rate_from_move_id` to `move_type == 'entry'` moves (payments/withholdings), require a valid existing `int` ID in the same `company_id`, and strip the key before cascading `_post()` calls. |
| **Full-reversal FX account split when `alt_rounding` was used** | Stripping `alt_rounding` on copy causes a 100% reversal of an invoice that triggered `alt_rounding` to post the offsetting residual into the opposite FX account (income vs. expense). | Accepted trade-off for v1: `alt_rounding` lines stay excluded from `copy_data` so partial credit notes never inherit stale rounding lines; net P&L impact is `0.00`. |
| **Third-party modules mutating posted moves outside `_check_balanced`** | A third-party addon modifying posted lines via raw SQL or `check_move_validity=False` skips synchronous recomputation. | Transaction-end `cr.precommit` SQL checks enforce both zero-balance and sign invariants before commit. |
| **Post-activation module uninstall caveats** | Uninstalling `currency_alt_account` after posting entries drops `*_alt` columns, converts persisted `alt_rounding` lines to zero-balance `rounding` (`ondelete={'alt_rounding': 'set rounding'}` — never `'product'`), and removes the `balance == 0` guard on `alt_fx_journal_id` while leaving posted `0.00` Bs entries in that journal. | Documented in the Rollback Plan: post-activation rollback requires archiving/reversing posted `alt_fx_journal_id` entries before uninstalling; legal Bs balances remain unaffected (`balance == 0`). |
| **Large-table reporting & mass-posting throughput** | Report aggregation on 1M+ rows is benchmarked in Phase F4 ([DESIGN.md §11](DESIGN.md) Scenario 21). | F1 keeps install O(1) via guarded column creation, indexes self-referencing FKs (`btree_not_null`), adds a partial index for the `alt_currency_id` lock, and discards already-verified IDs from `cr.precommit` after `_post()`. |

## Non-Functional Requirements

*   **Security & Access Control:**
    *   `alt_manual` carries `groups='account.group_account_manager'`, and server-side checks enforce manager-only manual overrides on draft `entry` moves (outside `alt_fx_journal_id`) across both UI and direct RPC calls; internal posting paths read `alt_manual` via `.sudo()` so standard invoicing users are never blocked.
    *   Internal write bypasses use module-level `object()` sentinel tokens checked by identity (`is`) rather than JSON-serializable booleans, preventing XML-RPC/JSON-RPC context spoofing; external writes and `default_<field>` context injections targeting system-owned or protected alt fields (`alt_rate`, `alt_rate_origin_move_id`, `alt_source`, `debit_alt`, `credit_alt`, `alt_origin_line_id`, plus `default_balance_alt`/`default_alt_manual`) are rejected server-side with `AccessError`.
    *   `alt_rate_from_move_id` context values apply only to `move_type == 'entry'` moves, must be valid `int` IDs belonging to the same `company_id` (raising `ValidationError` otherwise), and are stripped before cascading calls.
    *   F1 introduces no new models, so no `ir.model.access.csv` rules are required.
*   **Performance & Large-Table Install Safety:**
    *   Module installation and upgrades avoid O(N) table rewrites and unnecessary locks on `account_move_line`.
    *   Self-referencing foreign keys on `account.move` and `account.move.line` are partially indexed so `DELETE FROM account_move_line` during draft invoice edits never scans the table.
    *   The `res.company.alt_currency_id` change lock uses a partial index so both positive and negative checks stay O(1) on 1M+ row tables.
    *   Transaction precommit validation stores only move IDs (never ORM recordsets) and validates both balance and sign invariants in batched SQL.
*   **Observability & Diagnostics:**
    *   Structured `_logger.warning` on fallback `alt_rounding` creation (move, company, rate, delta, cap, reason, `alt_source` counts) and on post-dated rate fallback (`alt_rate_date > rate_date`).
    *   Structured `_logger.info` when `button_draft` + re-post changes a previously stored `alt_rate` or when `res.company.{alt_currency_id, alt_fx_journal_id}` changes.
    *   `UserError` / `ValidationError` messages include move ID/name, currency code, date, company/root company, delta, and offending accounts.
*   **Opt-In Activation:** Installing `currency_alt_account` leaves `res.company.alt_currency_id = False`, keeping posting, rate lookup, and precommit hooks dormant until an administrator configures an alternate currency. (Detailed rollback steps live in [Rollback Plan](#rollback-plan).)

---

## Detailed Implementation Plan

### Verified Odoo 20 Core HEAD (`7d8d985d0`) Hook Summary

All F1 core hooks and field signatures were verified against `odoo` branch `20.0` at commit `7d8d985d0` and recorded in the canonical table at [DESIGN.md §10.3](DESIGN.md). Key verified constraints driving the file-level design below:

*   `odoo.sql_db.Connection.cursor()` (`odoo/sql_db.py:799-808`) unconditionally opens cursors with `ISOLATION_LEVEL_REPEATABLE_READ` (PostgreSQL snapshot isolation), driving F1's `SELECT ... FROM res_company ... FOR KEY SHARE` / `FOR UPDATE` + fresh-cursor verification protocol.
*   `res.currency._get_rates(company, date)` (`odoo/addons/base/models/res_currency.py:171-213`) caches all currencies in `cr.cache` when called on an empty recordset, resolves against `company.root_id`, and returns `rate_date is None` iff zero `res.currency.rate` rows exist. `currency_rate_update` already shifts `date + 1` for `name <= date`.
*   `account.move._post(soft=True)` (`addons/account/models/account_move.py:6164-6436`) sets `invoice_date`, filters `future_moves`, shifts `date` past lock dates, expands `to_post`, calls `to_post.write({'state': 'posted', 'posted_before': True})` (which runs `_hash_moves()` at `L4128`), then calls `to_post._create_cogs_lines()` (`L6008-6046`, directly in core `account`), then `_reconcile_plan()` / `_reconcile_marked()`. In `account.move.write()` (`L4020-4090`), `unmodifiable_fields` is a 9-field local list checked via `_field_will_change_list(move, vals, unmodifiable_fields)` (`L7922-7927`) unless `skip_readonly_check=True` (`L4082`).
*   `account.move._disable_recursion(container, key, default, target)` (`account_move.py:7929-7956`) uses a transaction-scoped `StackMap` stored in `self.env.cr.cache['account_disable_recursion_stack']` (ignoring `container`), safely suppressing nested `_check_balanced` frames even when OCA `_reconcile_bank_line_edit` invokes an inner `move.write()` with a fresh `container` dict.
*   `account.move._reverse_moves(default_values_list, cancel)` (`account_move.py:5921-5960`) calls `move.copy(default_values)` with `move_reverse_cancel=cancel, include_business_fields=True, skip_invoice_sync=move.move_type == 'entry'`, followed by `reverse_moves.with_context(skip_invoice_sync=cancel).write(...)`; there is no `_reverse_move_vals` or `_prepare_default_reversal`.
*   `account.move._get_automatic_balancing_account()` (`account_move.py:3274-3279`) returns `int | False`; there is no `automatic_balancing` field on `account.move.line`.
*   `account.move.line.display_type` (`account_move_line.py:385-403`) is `required=True` with no `default` (so `ondelete={'alt_rounding': 'set default'}` is invalid; use `ondelete={'alt_rounding': 'set rounding'}`, matching `addons/l10n_ve/l10n_ve_igtf/models/account_move_line.py:7-10`). `invoice_line_ids` (`account_move.py:374-380`) includes only `('product', 'line_section', 'line_subsection', 'line_note')`.
*   `account.move.line.is_storno` (`account_move_line.py:93-97, 858-867`) is a stored `Boolean` on `account.move.line`.
*   `account.res_config_settings_view_form` (`addons/account/views/res_config_settings_views.xml:128, 294-300`) places `currency_exchange_journal_id` inside `<t groups="account.group_account_user">` (not implied by `account.group_account_manager` in standalone `account`), so `views/res_config_settings_views.xml` must include `<field name="currency_exchange_journal_id" invisible="1"/>` inside `<setting id="alt_currency_setting">`.

### Implementation Write Allowlist (`addons/currency/currency_alt_account/**`)

All implementation code changes live exclusively under `addons/currency/currency_alt_account/` on branch `20.0-alt-currency-f1`, adhering to `addons/currency/.ruff.toml` (`target-version = "py310"`, `E501 = 88`, McCabe `max-complexity = 16`, 7-section isort) and `addons/currency/prettier.config.cjs` (`printWidth: 88`).

*(Design-phase contract updates to [DESIGN.md](DESIGN.md) — §4.1–§4.2, §6.1–§6.4, §10.3, §13 — are already completed in this design session and are outside the code-implementation write allowlist.)*

#### Target Files to Create

##### 1. `addons/currency/currency_alt_account/__manifest__.py` (Create)
*   **Type / Scope:** Odoo 20 module manifest.
*   **Proposed Changes:**
    *   `name`: `"Alternate Currency Accounting Core"`
    *   `version`: `"20.0.1.0.0"`
    *   `author`: `"n3xodev, Odoo Community Association (OCA)"`
    *   `website`: `"https://github.com/OCA/currency"`
    *   `license`: `"AGPL-3"`
    *   `category`: `"Accounting/Accounting"`
    *   `depends`: `["account", "currency_rate_update"]` (zero dependency on `currency_account`, `stock_account`, or `l10n_ve*`)
    *   `data`:
        *   `"views/res_config_settings_views.xml"`
        *   `"views/account_move_views.xml"`
        *   `"views/account_move_line_views.xml"`
    *   `installable`: `True`, `auto_install`: `False`.

##### 2. `addons/currency/currency_alt_account/__init__.py` & `models/__init__.py` (Create)
*   **Type / Scope:** Python package initializers.
*   **Proposed Changes:** Import `models` in root `__init__.py`; import `res_company`, `res_config_settings`, `account_journal`, `account_move`, `account_move_line` in `models/__init__.py`.

##### 3. `addons/currency/currency_alt_account/README.rst` (Create)
*   **Type / Scope:** OCA-compliant module documentation (satisfies `.pylintrc-mandatory` `missing-readme`).
*   **Proposed Changes:** Concise English overview of `currency_alt_account` (configuration, `alt_rate` orientation, deterministic calculation, non-fiscal `alt_fx_journal_id`, opt-out behavior).

##### 4. `addons/currency/currency_alt_account/models/res_company.py` (Create)
*   **Type / Scope:** Python model extending `res.company`.
*   **Proposed Changes:**
    *   Fields:
        *   `alt_currency_id = fields.Many2one("res.currency", string="Alternate Currency", domain="[('id', '!=', currency_id)]", help="Optional reporting currency persisted historically on journal items.")`
        *   `alt_fx_journal_id = fields.Many2one("account.journal", string="Alternate Currency Adjustment Journal", check_company=True, domain="[('type', '=', 'general'), ('id', '!=', currency_exchange_journal_id)]", help="Dedicated non-fiscal miscellaneous journal for alternate-currency-only adjustments (balance = 0 in company currency).")`
    *   Helper `_exists_on_cr_or_fresh(self, sql_query) -> bool`: accepts an `odoo.tools.SQL(...)` object (satisfying `.pylintrc-mandatory`'s `sql-injection` check), executes it on `self.env.cr` first (catching uncommitted writes in the current transaction and `TransactionCase` savepoints); if `False` and `not (tools.config["test_enable"] or modules.module.current_test)` (matching Odoo 20 core `addons/account/models/account_move_send.py:709-713` verbatim so `TransactionCase` tests never open a second connection), opens `with self.env.registry.cursor() as fresh_cr:` (after `FOR UPDATE` is already held on `res_company`) and runs the same read-only `SELECT 1 ... LIMIT 1` so any posting transaction committed before `FOR UPDATE` was granted is guaranteed visible despite `REPEATABLE READ` snapshot isolation. *(Note: outside test mode, if an admin script drafts/deletes the last posted `balance_alt != 0` entry, that transaction must commit before calling `company.write({"alt_currency_id": False})`.)*
    *   Constraints:
        *   `@api.constrains("alt_currency_id", "currency_id") def _check_alt_currency_id(self)`: raises `ValidationError` if `company.alt_currency_id and company.alt_currency_id == company.currency_id`.
        *   `@api.constrains("alt_fx_journal_id", "currency_exchange_journal_id") def _check_alt_fx_journal_id(self)`: raises `ValidationError` if `company.alt_fx_journal_id` has `company_id != company`, `type != "general"`, `== company.currency_exchange_journal_id`, or if the journal already contains posted non-zero Bs lines or `alt_manual` lines (flush `account.move.line` `["journal_id", "parent_state", "balance", "alt_manual"]` and check via `_exists_on_cr_or_fresh` with `SQL("SELECT 1 FROM account_move_line WHERE journal_id = %s AND parent_state = 'posted' AND balance != 0 LIMIT 1", journal.id)` and `SQL("SELECT 1 FROM account_move_line WHERE journal_id = %s AND alt_manual IS TRUE LIMIT 1", journal.id)`, preventing accidental exclusion of historical legal Bs entries from the statutory diary book or posting `alt_manual` entries inside `alt_fx_journal_id`).
    *   Canonical Rate Helper ([DESIGN.md §6.4 B](DESIGN.md)):
        *   `def _get_alt_rate(self, rate_date, move=None) -> float`: `self.ensure_one()`. If `not self.alt_currency_id`, returns `0.0`. Resolves `rate_date = fields.Date.to_date(rate_date) or fields.Date.context_today(self)`. Calls `rates = self.env["res.currency"]._get_rates(self, rate_date)`. Reads `alt_raw, alt_rate_date = rates.get(self.alt_currency_id.id, (0.0, None))` and `comp_raw, _ = rates.get(self.currency_id.id, (1.0, None))`. Raises `UserError` (naming `self.alt_currency_id.name`, `rate_date`, `self.name`, `self.root_id.name`, and `move.display_name` if supplied) when `alt_rate_date is None or alt_raw <= 0 or comp_raw <= 0`. If `alt_rate_date > rate_date`, emits `_logger.warning(...)` logging company, move, `rate_date`, `alt_rate_date`, and `comp_raw / alt_raw`. Returns `comp_raw / alt_raw`.
    *   Override `write(self, vals)`:
        *   When `self and ("alt_currency_id" in vals or "alt_fx_journal_id" in vals)`: acquire `SQL("SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR UPDATE", tuple(self.sorted("id").ids))` on `self.env.cr` (blocking until all in-flight posting transactions holding `FOR KEY SHARE` complete, and causing any concurrent stale-snapshot posting to fail with `SerializationFailure` and auto-retry).
        *   When `self and "alt_currency_id" in vals`: `new_alt_cur_id = vals["alt_currency_id"] or False`; for each `company` in `self.sorted("id")` where `company.alt_currency_id` is truthy and `company.alt_currency_id.id != new_alt_cur_id`: flush `account.move.line` (`["company_id", "parent_state", "balance_alt"]`) and run `_exists_on_cr_or_fresh(SQL("SELECT 1 FROM account_move_line WHERE company_id = %s AND parent_state = 'posted' AND balance_alt != 0 LIMIT 1", company.id))` (predicate `balance_alt != 0` matches `_alt_posted_nonzero_idx` directly in O(1)). If found, raise `UserError` naming the company and current `alt_currency_id`.
        *   Log `INFO` whenever `alt_currency_id` or `alt_fx_journal_id` changes.

##### 5. `addons/currency/currency_alt_account/models/account_journal.py` (Create)
*   **Type / Scope:** Python model extending `account.journal`.
*   **Proposed Changes:**
    *   `@api.constrains("type", "company_id") def _check_alt_fx_journal_type_and_company(self)`: finds `referencing_companies = self.env["res.company"].sudo().search([("alt_fx_journal_id", "in", self.ids)])`. For each `company` in `referencing_companies`, checks `journal = company.alt_fx_journal_id`; if `journal.type != "general"` or `journal.company_id != company`, raises `ValidationError` naming the journal and company.

##### 6. `addons/currency/currency_alt_account/models/res_config_settings.py` (Create)
*   **Type / Scope:** Python transient model extending `res.config.settings`.
*   **Proposed Changes:**
    *   `alt_currency_id = fields.Many2one(related="company_id.alt_currency_id", readonly=False, domain="[('id', '!=', currency_id)]")`
    *   `alt_fx_journal_id = fields.Many2one(related="company_id.alt_fx_journal_id", readonly=False, check_company=True, domain="[('type', '=', 'general'), ('id', '!=', currency_exchange_journal_id)]")`

##### 7. `addons/currency/currency_alt_account/models/account_move.py` (Create)
*   **Type / Scope:** Python model extending `account.move` (decomposed into helpers keeping McCabe complexity `<= 16`).
*   **Proposed Changes:**
    *   **Fields:**
        *   `alt_currency_id = fields.Many2one("res.currency", related="company_id.alt_currency_id", store=False)`
        *   `alt_rate = fields.Float(string="Alternate Rate", digits=(16, 8), readonly=True, copy=False, tracking=True, help="Company currency units per 1 unit of alternate currency at document date.")`
        *   `alt_rate_origin_move_id = fields.Many2one("account.move", string="Alternate Rate Origin Entry", ondelete="set null", copy=False, index="btree_not_null", readonly=True)`
    *   **Unforgeable Sentinel Tokens, Constants & Internal Helpers (shared module constants imported by `account_move_line.py`):**
        *   Define module-level sentinels `_ALT_INTERNAL_WRITE_TOKEN = object()`, `_ALT_CREATING_EXCHANGE_MOVE_TOKEN = object()`, `_ALT_REVERSING_MOVES_TOKEN = object()`, `_ALT_SKIP_CHECK_BALANCED_TOKEN = object()` (checked strictly with `is`, never truthiness, mirroring Odoo 20 core's `BYPASS_LOCK_CHECK` / `_ignore_tax_lock_date`), and `_UNMODIFIABLE_POSTED_FIELDS = ("line_ids", "invoice_line_ids", "date", "invoice_date", "partner_id", "fiscal_position_id", "invoice_payment_term_id", "currency_id", "invoice_cash_rounding_id")` (mirroring `addons/account/models/account_move.py:4020-4027`).
        *   `@api.model def _with_alt_exchange_move_context(self, records)`: returns `records.with_context(alt_creating_exchange_move=_ALT_CREATING_EXCHANGE_MOVE_TOKEN)`. In Phase F2, `account.move.line._create_exchange_difference_moves` calls `scoped_self = self.env["account.move"]._with_alt_exchange_move_context(self)` and delegates `super(AccountMoveLine, scoped_self)._create_exchange_difference_moves(exchange_diff_values_list)`.
        *   `@api.model def _create_alt_only_move(self, vals)`: validates `vals.get("move_type", "entry") == "entry"` and `vals.get("state", "draft") == "draft"` (else raises `UserError`); resolves `journal = self.env["account.journal"].browse(vals.get("journal_id")) if vals.get("journal_id") else self.env["account.journal"]` and `company = self.env["res.company"].browse(vals["company_id"]) if vals.get("company_id") else (journal.company_id or self.env.company)`; raises `UserError` if `not company.alt_currency_id or not company.alt_fx_journal_id or not journal or journal != company.alt_fx_journal_id` (preventing falsy `False == False` bypasses when `alt_fx_journal_id` is unset); builds `sanitized_vals = {**vals, "move_type": "entry", "state": "draft"}` and calls `self.with_context(alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN, default_move_type="entry", default_state="draft").create(sanitized_vals)` (preventing `default_move_type='out_invoice'` / `default_state` context leakage from invoice form actions; caller posts separately; used by F2 manual difference regularization, F3a revaluations, and tests).
    *   **Constraints:**
        *   `@api.constrains("journal_id", "move_type") def _check_alt_manual_and_alt_only_lines_on_move(self)`: raises `ValidationError` if any move has `move.line_ids.sudo().filtered("alt_manual")` while `move.move_type != "entry"` or `(bool(move.company_id.alt_fx_journal_id) and move.journal_id == move.company_id.alt_fx_journal_id)`, OR if any move where `not move.company_id.alt_fx_journal_id or move.journal_id != move.company_id.alt_fx_journal_id` contains non-`alt_rounding` lines with `alt_source == "alt_only"`.
    *   **Rate & Inheritance Helpers:**
        *   `_alt_rate_date(self) -> date`: `self.invoice_date or self.date` when `self.is_invoice(include_receipts=True)`, else `self.date` (`D15`).
        *   `_get_company_per_alt_rate(self, rate_date) -> float`: delegates to `self.company_id._get_alt_rate(rate_date, move=self)`.
        *   `_is_creating_alt_exchange_move(self) -> bool`: returns `self.env.context.get("alt_creating_exchange_move") is _ALT_CREATING_EXCHANGE_MOVE_TOKEN and self.move_type == "entry" and not self.tax_cash_basis_origin_move_id and not self.reversed_entry_id` (prevents leakage onto any cascading CABA or reversal move triggered inside `_reconcile_marked()`).
        *   `_resolve_alt_rate_origin(self) -> account.move`:
            *   If `self.move_type != "entry"` or `self.tax_cash_basis_origin_move_id` or `self._is_creating_alt_exchange_move()`: returns `self.env["account.move"]` (rate-origin inheritance via `alt_rate_from_move_id` / `alt_rate_origin_move_id` applies only to `entry` moves, never invoices, CABA moves, or core exchange moves).
            *   Reads `raw_id = self.env.context.get("alt_rate_from_move_id")`. If `raw_id is not None and raw_id is not False` (strict identity checks, because in Python `0 == False` so `0 not in (None, False)` would skip `0`): raises `ValidationError` if `not (isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0)`; browses `origin = self.env["account.move"].browse(raw_id)`, and raises `ValidationError` if `not origin.exists()` or `origin == self` or `origin.company_id != self.company_id`. Returns `origin`.
            *   If `self.alt_rate_origin_move_id`: re-validates `self.alt_rate_origin_move_id != self` and `self.alt_rate_origin_move_id.company_id == self.company_id` (else `ValidationError`) and returns `self.alt_rate_origin_move_id`.
            *   Otherwise returns `self.env["account.move"]`.
        *   `_compute_alt_rate(self) -> float`: returns `0.0` if `not self.company_id.alt_currency_id`. Checks precedence: (1) `_resolve_alt_rate_origin()` (`D10`/`D29`), (2) `self.reversed_entry_id` (`D6`), (3) `self.tax_cash_basis_origin_move_id` (`D28`). For any matched origin, returns `origin.alt_rate or self._get_company_per_alt_rate(origin._alt_rate_date())`. Otherwise returns `self._get_company_per_alt_rate(self._alt_rate_date())`.
    *   **Internal Write Intermediary ([DESIGN.md §6.4 B](DESIGN.md)):**
        *   `_write_alt_amounts(self, line_vals_by_id: dict[int, dict]) -> None`:
            *   Accepts `{line_id: {"balance_alt": float, "alt_source": str | False}}` (allowlist `{"balance_alt", "alt_source"}`; rejects unknown keys with `ValueError`).
            *   Verifies every `line_id` belongs to `self.line_ids.ids` (else raises `ValueError`).
            *   Rounds each `balance_alt` with `line.company_id.alt_currency_id.round(val)` when `line.company_id.alt_currency_id` is set.
            *   Groups lines sharing identical sanitized `(balance_alt, alt_source)` payloads and writes each group via `lines_group.with_context(alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN, skip_invoice_sync=True, check_move_validity=False, skip_account_move_synchronization=True).write(sanitized_vals)`.
            *   Relies on `@api.depends("balance_alt", "is_storno")` `_compute_debit_credit_alt` to derive `debit_alt`/`credit_alt` and on `account.move.line.write()` to enqueue posted moves into `cr.precommit`.
    *   **Algorithm Helpers ([DESIGN.md §6.2](DESIGN.md), Complexity `<= 16` each):**
        *   `_sort_moves_for_alt_computation(self)`: topological sort within batch so origin moves (`alt_rate_origin_move_id`, `reversed_entry_id`, `tax_cash_basis_origin_move_id`) compute before dependents (cycle-safe), returning a single ordered recordset `self.browse(ordered_ids)` so ORM `_prefetch_ids` is preserved across the batch.
        *   `_cleanup_alt_rounding_lines(self)`: deletes prior `display_type == "alt_rounding"` (`balance == 0`, `alt_source == "alt_only"`) lines outside `company_id.alt_fx_journal_id` via `with_context(dynamic_unlink=True, force_delete=True, skip_invoice_sync=True, check_move_validity=False, skip_account_move_synchronization=True, skip_readonly_check=True, alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN)` (`dynamic_unlink=True` permits unlinking ORM-managed lines; sync/readonly flags keep `_check_balanced` posted-move re-edits safe).
        *   `_bind_reversal_origin_lines(self)`: multi-record deterministic 1-to-1 re-binder iterating `for move in self.filtered("reversed_entry_id"):` (safe for batch reversals). Filters accountable eligible lines excluding `display_type in ("line_section", "line_subsection", "line_note", "alt_rounding", "cogs")` on both `move` and `move.reversed_entry_id` (`"cogs"` is excluded because core regenerates COGS lines separately during `_post()`). Unconditionally clears and re-binds all dynamic lines (`display_type in ("payment_term", "tax")`) on each pass — guarding against `_sync_dynamic_line`'s in-place `to_delete` recycling at `account_move.py:3759-3764`, equal-balance dynamic lines, and stale references on edited partial credit notes — while preserving valid bindings on static lines and tracking already-bound origin line IDs. Uses document-type-invariant tax attributes (`line.tax_line_id.id`, `line.group_tax_id.id`, `line.tax_repartition_line_id.factor_percent or 0.0`) rather than `tax_repartition_line_id.id` (which differs between invoice and refund repartition lines). For each eligible reversal line:
            *   *Same-currency match key:* `(line.display_type, line.account_id.id, line.tax_line_id.id, line.group_tax_id.id, line.tax_repartition_line_id.factor_percent or 0.0, line.partner_id.id, line.currency_id.id, company_currency.round(-line.balance), line.currency_id.round(-line.amount_currency))` matched against origin's `(..., company_currency.round(orig.balance), orig.currency_id.round(orig.amount_currency))` (for `payment_term`, preferring exact `date_maturity` match first; consuming origins FIFO by `orig.id`).
            *   *Cross-currency Bs refund fallback (`line.currency_id == company_currency` and `orig.currency_id != company_currency`):* `(line.display_type, line.account_id.id, line.tax_line_id.id, line.group_tax_id.id, line.tax_repartition_line_id.factor_percent or 0.0, line.partner_id.id, company_currency.round(-line.balance))` matched against origin's `(..., company_currency.round(orig.balance))` FIFO by `orig.id`.
            *   Writes `alt_origin_line_id` using `with_context(alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN, skip_invoice_sync=True, check_move_validity=False, skip_account_move_synchronization=True)`.
        *   `_compute_move_alt_amounts(self, allow_rounding_line=True)`: runs per move (skipping moves without `company_id.alt_currency_id`):
            1.  If `allow_rounding_line`: calls `_cleanup_alt_rounding_lines()`.
            2.  Calls `_bind_reversal_origin_lines()`.
            3.  Computes `new_rate = self._compute_alt_rate()`. Compares via `float_compare(self.alt_rate, new_rate, precision_digits=8) != 0` (matching `Float(digits=(16, 8))`); if `self.alt_rate` was previously set and differs, logs `INFO`. Builds `move_vals` containing only changed fields (`alt_rate` if `float_compare(self.alt_rate, new_rate, precision_digits=8) != 0`; `alt_rate_origin_move_id` if resolved from context and different); if `move_vals` is non-empty, writes via `with_context(alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN, skip_is_manually_modified=True, skip_invoice_sync=True, check_move_validity=False, skip_account_move_synchronization=True)` (avoiding redundant mail tracking or dynamic-line sync on unchanged rates).
            4.  Partitions `self.line_ids` into non-accountable display lines (`display_type in ("line_section", "line_subsection", "line_note")` -> `balance_alt=0.0, alt_source=False`) and accountable lines.
            5.  Calls `stock_amounts = accountable_lines._compute_lines_alt_amounts()` once per move.
            6.  Classifies each accountable line via `line._classify_alt_amount(new_rate, stock_amounts)` (using `line.sudo().alt_manual` for manual checks).
            7.  Computes `delta = alt_currency.round(-sum(alt_map.values()))`; if `not alt_currency.is_zero(delta)`: calls `_resolve_alt_delta(accountable_lines, alt_map, src_map, delta, allow_rounding_line)`.
            8.  Persists all line values via `_write_alt_amounts(...)`.
        *   `_resolve_alt_delta(self, accountable_lines, alt_map, src_map, delta, allow_rounding_line)`:
            1.  If `any(l.sudo().alt_manual for l in accountable_lines)`: raises `ValidationError` naming move, delta, and `alt_currency.name`.
            2.  If `not self._is_creating_alt_exchange_move()` and any accountable line has `src_map[l.id] == "fx"` and `l._is_alt_fx_line()`: picks deterministic target `max(fx_lines, key=lambda l: (abs(l.balance), l.id))` and updates `alt_map[target.id] = alt_currency.round(alt_map[target.id] + delta)`.
            3.  Otherwise builds `converted_eligible = [l for l in accountable_lines if src_map[l.id] == "converted" and not l.tax_line_id]`, `rounding_cap = max(2, len(converted_eligible)) * alt_currency.rounding`.
            4.  Selects target across tiers in strict priority order:
                *   Tier 1: `[l for l in converted_eligible if l.display_type == "payment_term"]`
                *   Tier 2: `[l for l in converted_eligible if l._is_automatic_balancing_line()]`
                *   Tier 3: `converted_eligible`
                Filtering each tier to candidates where `not company_currency.is_zero(l.balance)` and `not flips_sign(l.balance, alt_map[l.id] + delta, alt_currency)` — where `flips_sign(balance, new_alt, alt_currency)` is `not alt_currency.is_zero(new_alt) and ((new_alt > 0) != (balance > 0))` (permitting rounding down to `0.0`) — picking `max(valid_tier, key=lambda l: (abs(l.balance), l.id))` from the first non-empty tier.
            5.  If `target` is found and `float_compare(abs(delta), rounding_cap, precision_rounding=alt_currency.rounding) <= 0`: updates `alt_map[target.id] = alt_currency.round(alt_map[target.id] + delta)`.
            6.  Otherwise determines diagnostic `reason`: `"exceeds_rounding_cap"` if `float_compare(abs(delta), rounding_cap, precision_rounding=alt_currency.rounding) > 0`, `"no_eligible_target"` if `not converted_eligible` or all have zero `balance`, else `"flips_sign"`. If `allow_rounding_line`, calls `_append_alt_rounding_line(delta, rounding_cap, reason, src_map)`; else raises `ValidationError` synchronously (prevents mutating `alt_fx_journal_id` or hashed moves, or passing unbalanced data to reconciliation).
        *   `_append_alt_rounding_line(self, delta, rounding_cap, reason, src_map)`:
            *   Selects `company.expense_currency_exchange_account_id` (`delta > 0`) or `company.income_currency_exchange_account_id` (`delta < 0`); raises `UserError` naming the company and missing FX account if unset.
            *   Logs structured `_logger.warning(...)` with `move.id`, `move.name`, `company.id`, `alt_currency.name`, `move.alt_rate`, `delta`, `rounding_cap`, `reason`, and `alt_source` counts.
            *   Creates one `account.move.line` under `with_context(skip_invoice_sync=True, check_move_validity=False, skip_account_move_synchronization=True, alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN)` with:
                *   `move_id`: `self.id`
                *   `name`: `self.env._("Alternate Currency Rounding")`
                *   `account_id`: `fx_account.id`
                *   `display_type`: `"alt_rounding"`
                *   `currency_id`: `company.currency_id.id`
                *   `partner_id`: `False`
                *   `balance`: `0.0`, `amount_currency`: `0.0`
                *   `balance_alt`: `delta`, `alt_source`: `"alt_only"`
    *   **Validation & `cr.precommit` Helpers:**
        *   `_check_alt_fx_journal_zero_balance(self)`: for moves with `company_id.alt_currency_id`, `company_id.alt_fx_journal_id`, and `journal_id == company_id.alt_fx_journal_id`, checks every accountable line has `company_currency_id.is_zero(line.balance)` (else raises `UserError` naming journal, move, and offending account code(s)/name(s)) and rejects any line with `line.sudo().alt_manual` (raising `ValidationError`, closing any write-skew window between concurrent draft `alt_manual` edits and `alt_fx_journal_id` assignment).
        *   `_get_unbalanced_alt_moves(self) -> list[tuple[int, float, float]]`: returns `[]` early if `not self`; flushes `account.move.line` (`["balance_alt", "debit_alt", "credit_alt", "move_id"]`), `account.move` (`["state", "company_id"]`), and `res.company` (`["alt_currency_id"]`), then executes `self.env.execute_query(SQL(...))` joining `account_move`, `res_company`, `res_currency` on `company.alt_currency_id`, returning `(move_id, ROUND(SUM(COALESCE(debit_alt, 0.0))::numeric, dp), ROUND(SUM(COALESCE(credit_alt, 0.0))::numeric, dp))` `HAVING ROUND(SUM(COALESCE(balance_alt, 0.0))::numeric, dp) != 0` restricted to `move.id IN %s AND move.state = 'posted' AND company.alt_currency_id IS NOT NULL`.
        *   `_check_alt_sign_invariant(self)`: returns early if `not self`; flushes `account.move.line` (`["balance", "balance_alt", "alt_source", "alt_origin_line_id", "display_type", "move_id"]`), `account.move` (`["state", "company_id", "alt_rate"]`), and `res.company` (`["alt_currency_id"]`), then runs two batched `self.env.execute_query(SQL(...))` checks over `move.id IN %s AND move.state = 'posted' AND company.alt_currency_id IS NOT NULL AND COALESCE(aml.display_type, '') NOT IN ('line_section', 'line_subsection', 'line_note')`:
            *   *Uncomputed-line guard:* rejects any row where `COALESCE(move.alt_rate, 0.0) != 0.0 AND aml.alt_source IS NULL` (catches balanced `balance_alt = 0.0, alt_source = NULL` lines injected via `check_move_validity=False` without breaking pre-activation legacy moves whose `alt_rate` is `0.0` / `NULL`).
            *   *Sign-invariant guard (with bounded `WITH RECURSIVE` CTE, depth cap `32`, walking `alt_origin_line_id` only for candidate `reversal` lines and joining only the terminal CTE row `WHERE COALESCE(root.alt_source, '') != 'reversal' OR root.alt_origin_line_id IS NULL OR root.depth = 32` so intermediate `reversal` hops cannot produce false positives):* rejects any row where:
                *   `COALESCE(aml.alt_source, '') NOT IN ('fx', 'alt_only', 'manual', 'stock')`
                *   `NOT (COALESCE(aml.alt_source, '') = 'amount_currency' AND ABS(COALESCE(aml.balance, 0.0)) < comp_cur.rounding / 2.0)`
                *   `NOT (COALESCE(aml.alt_source, '') = 'reversal' AND (COALESCE(root.alt_source, '') IN ('fx', 'alt_only', 'manual', 'stock') OR (COALESCE(root.alt_source, '') = 'amount_currency' AND ABS(COALESCE(aml.balance, 0.0)) < comp_cur.rounding / 2.0)))`
                *   and `ABS(COALESCE(aml.balance_alt, 0.0)) >= alt_cur.rounding / 2.0` AND `(ABS(COALESCE(aml.balance, 0.0)) < comp_cur.rounding / 2.0 OR (COALESCE(aml.balance_alt, 0.0) > 0) != (COALESCE(aml.balance, 0.0) > 0))`.
            Raises `ValidationError` listing offending move/line details if any rows match.
        *   `_check_alt_balanced(self)`: filters `posted = self.filtered(lambda m: m.state == "posted" and m.company_id.alt_currency_id)`, runs `_check_alt_fx_journal_zero_balance()`, `_get_unbalanced_alt_moves()` (raising `ValidationError` listing up to 10 `(move_id, name, delta)` entries and emitting `_logger.error`), and `_check_alt_sign_invariant()`. Discards `posted.ids` from `cr.precommit.data["currency_alt_account.check_balanced_move_ids"]` if present so already-verified moves are not re-queried at commit.
        *   `_enqueue_alt_balance_check(self)`: adds `move.id`s (`set[int]`) to `self.env.cr.precommit.data.setdefault("currency_alt_account.check_balanced_move_ids", set())` and registers `self.env["account.move"].sudo()._precommit_check_alt_balanced` via `self.env.cr.precommit.add(...)` (normalized empty `sudo()` model recordset for exact deduplication and multi-company safety).
        *   `@api.model def _precommit_check_alt_balanced(self)`: pops move IDs, filters `self.browse(ids).exists().filtered(lambda m: m.state == "posted" and m.company_id.alt_currency_id)`, calls `_check_alt_balanced()`.
    *   **Core ORM Overrides:**
        *   `_check_external_move_alt_write(self, vals, is_create=False)`: when `self.env.context.get("alt_internal_write") is not _ALT_INTERNAL_WRITE_TOKEN`, raises `AccessError` if `{"alt_rate", "alt_rate_origin_move_id"} & vals.keys()` is non-empty, OR (when `is_create=True`) if `{"default_alt_rate", "default_alt_rate_origin_move_id"} & self.env.context.keys()` is non-empty (prevents RPC `vals` and `default_<field>` tampering on UI-only `readonly=True` move fields).
        *   `create(self, vals_list)`: calls `_check_external_move_alt_write(vals, is_create=True)` per dict; calls `moves = super().create(vals_list)`; reads `raw_id = self.env.context.get("alt_rate_from_move_id")`; if `raw_id is not None and raw_id is not False`, resolves via `_resolve_alt_rate_origin()` and persists `alt_rate_origin_move_id` (`alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN, skip_is_manually_modified=True`) onto created `entry` moves with `company_id.alt_currency_id`.
        *   `write(self, vals)`:
            *   Calls `_check_external_move_alt_write(vals)`.
            *   If `vals.get("state") == "posted"`:
                1.  Find `draft_moves = self.filtered(lambda m: m.state == "draft")`. If `not draft_moves`, immediately `return super().write(vals)`.
                2.  Bundle `posting_keys = {"state", "posted_before"}`; `pre_vals = {k: v for k, v in vals.items() if k not in posting_keys}`; `posting_vals = {k: v for k, v in vals.items() if k in posting_keys}`.
                3.  Collect `candidate_company_ids = set(draft_moves.company_id.ids)`; if `pre_vals.get("company_id")`: add `pre_vals["company_id"]`; if `pre_vals.get("journal_id")`: add `self.env["account.journal"].browse(pre_vals["journal_id"]).company_id.id` (if truthy). If `candidate_company_ids`: acquire `SQL("SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR KEY SHARE", tuple(sorted(candidate_company_ids)))` on `self.env.cr` (under `REPEATABLE READ`, zero contention with concurrent postings or unrelated `FOR NO KEY UPDATE` company updates, while raising `SerializationFailure` for automatic Odoo retry if `res.company.write()` concurrently modified `res_company`). If none of `self.env["res.company"].browse(sorted(candidate_company_ids))` has `alt_currency_id`, immediately `return super().write(vals)` (zero behavior change on pure opt-out companies).
                4.  If `pre_vals`: first enforce core's exact posted-readonly rule directly (never failing open to `super().write(vals)`): if `not self.env.context.get("skip_readonly_check")`, check each `m` in `draft_moves` with `self._field_will_change_list(m, pre_vals, _UNMODIFIABLE_POSTED_FIELDS)` (`account_move.py:4020-4027, 4082, 7922-7927`) and raise `UserError` if any field matches; otherwise apply `super(AccountMove, draft_moves).write(pre_vals)` and invalidate `draft_moves.invalidate_recordset(["alt_currency_id"])` and `draft_moves.line_ids.invalidate_recordset(["alt_currency_id"])` so dates, lines, and any changed company/journal are fresh before alt computation.
                5.  Filter `draft_to_post = draft_moves.filtered(lambda m: m.company_id.alt_currency_id)`. If `draft_to_post`: run `draft_to_post._check_alt_fx_journal_zero_balance()`, sort via `_sort_moves_for_alt_computation()`, and run `move._compute_move_alt_amounts(allow_rounding_line=move.journal_id != move.company_id.alt_fx_journal_id)` on each move while still `draft` (before `_hash_moves()`).
                6.  Call `res = super(AccountMove, draft_moves).write(posting_vals)`; if `non_draft := self - draft_moves`: also call `super(AccountMove, non_draft).write(vals)`.
                7.  Call `draft_to_post._enqueue_alt_balance_check()` (so direct `write({'state': 'posted'})` outside `_post()` is validated in `cr.precommit`; `_post()` discards verified IDs synchronously at exit). Return `res`.
            *   Otherwise `return super().write(vals)`.
        *   `_post(self, soft=True)`:
            *   Before calling `super()`: reads `raw_id = self.env.context.get("alt_rate_from_move_id")`; if `raw_id is not None and raw_id is not False`, for moves in `self.filtered(lambda m: m.state == "draft" and m.company_id.alt_currency_id)`, resolve via `_resolve_alt_rate_origin()` and persist `alt_rate_origin_move_id` (`alt_internal_write=_ALT_INTERNAL_WRITE_TOKEN, skip_is_manually_modified=True`).
            *   Call `posted = super(AccountMove, self.with_context(alt_rate_from_move_id=False, alt_reversing_moves=False))._post(soft=soft)`.
            *   Run `posted._check_alt_balanced()` synchronously (which also discards `posted.ids` from `cr.precommit`).
            *   Return `posted`.
        *   `_create_cogs_lines(self)`:
            *   Call `cogs_lines = super(AccountMove, self.with_context(alt_skip_check_balanced_recompute=_ALT_SKIP_CHECK_BALANCED_TOKEN))._create_cogs_lines()` (suppresses `_check_balanced` recomputation because `self` is already `state == "posted"` at step 4 of `_post()`, so inserting COGS lines would otherwise trigger full-move recomputation on an already-computed/hashed move).
            *   Filter `alt_cogs = cogs_lines.filtered(lambda l: l.company_id.alt_currency_id and l.move_id.state == "posted")`. If `alt_cogs`:
                *   Call `stock_amounts = alt_cogs._compute_lines_alt_amounts()` once for the batch.
                *   Group `alt_cogs` by `move`: guard `if not move.alt_rate: raise UserError(...)`, compute each line as `(alt_currency.round(stock_val), "stock")` when `(stock_val := stock_amounts.get(l.id)) is not None` else `(alt_currency.round(l.balance / move.alt_rate), "converted")`.
                *   Compute `cogs_delta = alt_currency.round(-sum(move_cogs_alt.values()))` over `move`'s newly created COGS lines and `cogs_rounding_cap = max(2, len(converted_cogs_lines)) * alt_currency.rounding`; if non-zero and `float_compare(abs(cogs_delta), cogs_rounding_cap, precision_rounding=alt_currency.rounding) <= 0`, pick the largest eligible `converted` COGS line satisfying `not company_currency.is_zero(l.balance)` and `not flips_sign(l.balance, move_cogs_alt[l.id] + cogs_delta, alt_currency)` (reusing the same non-zero/non-sign-flip filter as `_resolve_alt_delta`) and absorb `cogs_delta` (never appending a post-hash `alt_rounding` line; any unabsorbable COGS mismatch fails at `_post()`'s `_check_alt_balanced()`).
                *   Write via `move._write_alt_amounts(...)` (balanced verification runs immediately afterward at `_post()` exit).
            *   Return `cogs_lines`.
        *   `@contextmanager def _check_balanced(self, container)`:
            *   Use `with self._disable_recursion(container, "alt_check_balanced_disabled", default=False, target=True) as alt_disabled:` (backed by `self.env.cr.cache['account_disable_recursion_stack']`, so nested `_check_balanced` frames such as `account_reconcile_oca` `_reconcile_bank_line_edit` at `account_bank_statement_line.py:781-791` never run mid-edit).
            *   If `alt_disabled`, `self.env.context.get("alt_internal_write") is _ALT_INTERNAL_WRITE_TOKEN`, `self.env.context.get("alt_skip_check_balanced_recompute") is _ALT_SKIP_CHECK_BALANCED_TOKEN`, or `not self.env.context.get("check_move_validity", True)`: bypass both snapshotting and post-yield alt recomputation (`with super()._check_balanced(container): yield; return`).
            *   Before `yield`, inspect `pre_moves = container.get("records", self)`: record `pre_draft_ids = set(pre_moves.filtered(lambda m: m.state == "draft").ids)` and `pre_posted_snapshots = {m.id: tuple(sorted((l.id, l.balance, l.amount_currency, l.account_id.id, l.currency_id.id, l.display_type) for l in m.line_ids)) for m in pre_moves.filtered(lambda m: m.state == "posted")}` (sorted tuples prevent PG row-order false positives).
            *   Run `with super()._check_balanced(container): yield`.
            *   After `super()._check_balanced` exits cleanly on the outermost frame, inspect `after_moves = container.get("records", self).exists().filtered(lambda m: m.state == "posted")`. Collect `dirty_candidates = after_moves.filtered(lambda m: (m.id in pre_posted_snapshots and snapshot(m) != pre_posted_snapshots[m.id]) or (m.id not in pre_posted_snapshots and m.id not in pre_draft_ids))` (catching both posted-move edits and `account.move.line.create()` / direct posted-move creation). If `dirty_candidates`: collect `company_ids = sorted(set(dirty_candidates.company_id.ids))`; if `company_ids`: acquire `SQL("SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR KEY SHARE", tuple(company_ids))` on `self.env.cr`; filter `dirty_alt_moves = dirty_candidates.filtered(lambda m: m.company_id.alt_currency_id)`, call `move._compute_move_alt_amounts(allow_rounding_line=not move.inalterable_hash and move.journal_id != move.company_id.alt_fx_journal_id)` for each move, and call `dirty_alt_moves._check_alt_balanced()` once after the loop.
        *   `copy_data(self, default=None)`:
            *   Call `vals_list = super().copy_data(default)`.
            *   Strip any `Command.CREATE` line in `vals["line_ids"]` with `line_vals.get("display_type") == "alt_rounding"`.
        *   `_reverse_moves(self, default_values_list=None, cancel=False)`:
            *   Call `reverse_moves = super(AccountMove, self.with_context(alt_reversing_moves=_ALT_REVERSING_MOVES_TOKEN))._reverse_moves(default_values_list=default_values_list, cancel=cancel)` preserving `cancel` unmodified (never setting `alt_internal_write`, so `draft -> posted` runs normally on `cancel=True`; `account.move.line._prepare_external_alt_vals` exempts `alt_source="alt_only"` creation in `alt_fx_journal_id` under `_ALT_REVERSING_MOVES_TOKEN`).
            *   Call `reverse_moves.filtered(lambda m: m.state == "draft" and m.company_id.alt_currency_id)._bind_reversal_origin_lines()` (`cancel=True` already ran `_bind_reversal_origin_lines()` inside the `draft -> posted` seam; opt-out companies remain strict no-ops).
            *   Return `reverse_moves`.

##### 8. `addons/currency/currency_alt_account/models/account_move_line.py` (Create)
*   **Type / Scope:** Python model extending `account.move.line`.
*   **Proposed Changes:**
    *   **Fields & Indexes:**
        *   `display_type = fields.Selection(selection_add=[("alt_rounding", "Alternate Currency Rounding")], ondelete={"alt_rounding": "set rounding"})`
        *   `alt_currency_id = fields.Many2one("res.currency", related="company_id.alt_currency_id", store=False)`
        *   `balance_alt = fields.Monetary(string="Balance (Alt)", currency_field="alt_currency_id", store=True, default=0.0, copy=False)`
        *   `debit_alt = fields.Monetary(string="Debit (Alt)", currency_field="alt_currency_id", compute="_compute_debit_credit_alt", store=True, readonly=True, default=0.0, copy=False)`
        *   `credit_alt = fields.Monetary(string="Credit (Alt)", currency_field="alt_currency_id", compute="_compute_debit_credit_alt", store=True, readonly=True, default=0.0, copy=False)`
        *   `alt_source = fields.Selection(selection=[("manual", "Manual"), ("alt_only", "Alternate Currency Only"), ("stock", "Inventory Valuation"), ("reversal", "Reversal"), ("fx", "Exchange Difference"), ("amount_currency", "Document Currency"), ("converted", "Converted")], string="Alternate Source", store=True, readonly=True, copy=False)` *(non-redundant label satisfies `.pylintrc-mandatory` `attribute-string-redundant`)*
        *   `alt_manual = fields.Boolean(string="Manual Alt Amount", store=True, default=False, copy=False, groups="account.group_account_manager")`
        *   `alt_origin_line_id = fields.Many2one("account.move.line", string="Alternate Origin Line", ondelete="set null", store=True, readonly=True, copy=False, index="btree_not_null")`
        *   `_alt_posted_nonzero_idx = models.Index("(company_id) WHERE parent_state = 'posted' AND balance_alt != 0")` (makes `res.company.alt_currency_id` change lock O(1) on both positive and negative paths).
    *   **Large-Table Install Optimization (`_auto_init`):**
        *   Override `_auto_init(self)`: for each `(col, col_type)` in `(("balance_alt", SQL("numeric DEFAULT 0.0")), ("debit_alt", SQL("numeric DEFAULT 0.0")), ("credit_alt", SQL("numeric DEFAULT 0.0")), ("alt_manual", SQL("boolean DEFAULT false")))`, check `if not column_exists(self.env.cr, self._table, col): create_column(self.env.cr, self._table, col, col_type)` (using `odoo.tools.SQL` + `odoo.tools.sql.create_column`, since Odoo 20's `create_column` wraps plain `str` `columntype` values in `SQL.identifier()`; see `DEV-02` in [DECISIONS.md](DECISIONS.md)) before `super()._auto_init()`, avoiding O(N) ORM recompute/default-backfill locks on install and avoiding `ACCESS EXCLUSIVE` locks on upgrades (`-u`).
    *   **Compute & Constraints:**
        *   `@api.depends("balance_alt", "is_storno") def _compute_debit_credit_alt(self)`: mirrors core `_compute_debit_credit` (`account_move_line.py:859-866`): when `not line.is_storno`, `debit_alt = balance_alt if balance_alt > 0.0 else 0.0` and `credit_alt = -balance_alt if balance_alt < 0.0 else 0.0`; when `line.is_storno`, `debit_alt = balance_alt if balance_alt < 0.0 else 0.0` and `credit_alt = -balance_alt if balance_alt > 0.0 else 0.0`.
        *   `@api.depends("move_id.currency_id", "display_type") def _compute_currency_id(self)`: calls `super()._compute_currency_id()`, then sets `line.currency_id = line.company_currency_id` for `line.display_type == "alt_rounding"`.
        *   `@api.depends("display_type") def _compute_currency_rate(self)`: calls `super()._compute_currency_rate()`, then sets `line.currency_rate = 1.0` for `line.display_type == "alt_rounding"` (mirroring `cogs`; note that when co-installed with `currency_account`, whose `_compute_currency_rate` omits `super()`, `currency_rate` on zero-balance `alt_rounding` lines is benignly ignored).
        *   `@api.constrains("alt_manual", "alt_source", "move_id", "display_type") def _check_alt_manual_and_alt_only_move_type(self)`: uses `self.sudo()` when reading `alt_manual`; raises `ValidationError` if any line has `alt_manual=True` on a move with `move_type != "entry"` or `(bool(move.company_id.alt_fx_journal_id) and move.journal_id == move.company_id.alt_fx_journal_id)`, OR if any non-`alt_rounding` line has `alt_source == "alt_only"` on a move where `not move.company_id.alt_fx_journal_id or move.journal_id != move.company_id.alt_fx_journal_id`.
    *   **Contracted Extension Hooks ([DESIGN.md §6.4 B](DESIGN.md)):**
        *   `def _compute_lines_alt_amounts(self) -> dict[int, float]`: batch entry point returning `{line.id: alt_amount}` for lines owned by an extension; base implementation loops `self` and collects non-`None` results from `line._compute_line_alt_amount()`.
        *   `def _compute_line_alt_amount(self) -> float | None`: `self.ensure_one()`; returns `None` in F1.
        *   `def _is_alt_fx_line(self) -> bool`: `self.ensure_one()`; returns `True` iff `bool(self.account_id)`, `company = self.company_id`, `self.account_id in (company.expense_currency_exchange_account_id, company.income_currency_exchange_account_id)`, `(bool(self.move_id.statement_line_id) or self.move_id.journal_id.type in ("bank", "cash", "credit"))`, `self.currency_id != self.company_currency_id`, `self.currency_id.is_zero(self.amount_currency)`, and `not self.company_currency_id.is_zero(self.balance)`.
        *   `def _is_automatic_balancing_line(self) -> bool`: `self.ensure_one()`; `auto_acc_id = self.move_id._get_automatic_balancing_account()` (verified `int | False`), returns `bool(self.move_id.is_entry() and auto_acc_id and self.account_id.id == auto_acc_id)`.
        *   `def _classify_alt_amount(self, alt_rate, stock_amounts) -> tuple[float, str]`: implements [DESIGN.md §6.2](DESIGN.md) single-line precedence (`manual` via `self.sudo().alt_manual` -> `alt_only` gated on `self.move_id.journal_id == self.company_id.alt_fx_journal_id` -> `stock_amounts.get(self.id)` -> `reversal` -> `fx` via `self.move_id._is_creating_alt_exchange_move()` or `_is_alt_fx_line()` -> `amount_currency` -> `converted`), rounding via `alt_currency.round(...)`.
    *   **Core ORM Overrides (`create`, `write`, `unlink`, `copy_data`):**
        *   `copy_data(self, default=None)`: when `self.env.context.get("alt_reversing_moves") is _ALT_REVERSING_MOVES_TOKEN` and `line.move_id.company_id.alt_currency_id`: sets `vals["alt_origin_line_id"] = line.id`; and if `line.move_id.journal_id == line.move_id.company_id.alt_fx_journal_id` and `line.alt_source == "alt_only"`, sets `vals["balance_alt"] = -line.balance_alt` and `vals["alt_source"] = "alt_only"`.
        *   `_prepare_external_alt_vals(self, vals, moves, is_create=False) -> dict`: copies `vals = dict(vals)`.
            *   Bypassed when `self.env.context.get("alt_internal_write") is _ALT_INTERNAL_WRITE_TOKEN`.
            *   On `is_create=True`: immediately raises `AccessError` if any protected `default_*` context key (`{"default_alt_source", "default_debit_alt", "default_credit_alt", "default_alt_origin_line_id", "default_balance_alt", "default_alt_manual"} & self.env.context.keys()`) is present (blocking RPC `default_<field>` bypasses).
            *   Also bypassed when `is_create` and `self.env.context.get("alt_reversing_moves") is _ALT_REVERSING_MOVES_TOKEN` and `set(vals) & {"alt_source", "debit_alt", "credit_alt", "alt_origin_line_id", "balance_alt", "alt_manual"}` contains only `alt_origin_line_id` (all reversals) or `alt_origin_line_id` + `balance_alt` + `alt_source == "alt_only"` on moves in `company_id.alt_fx_journal_id`.
            *   Otherwise rejects any external write setting system-owned fields `{"alt_source", "debit_alt", "credit_alt", "alt_origin_line_id"}` with `AccessError`.
            *   Determines `balance_alt_changed` and `alt_manual_changed`:
                *   On `create`: `balance_alt_changed = "balance_alt" in vals and not float_is_zero(vals["balance_alt"] or 0.0, precision_digits=max((m.company_id.alt_currency_id.decimal_places for m in moves if m.company_id.alt_currency_id), default=2))`; `alt_manual_changed = bool(vals.get("alt_manual"))`.
                *   On `write`: `balance_alt_changed = "balance_alt" in vals and any(float_compare(vals["balance_alt"] or 0.0, line.balance_alt or 0.0, precision_digits=line.alt_currency_id.decimal_places if line.alt_currency_id else 2) != 0 for line in self)`; `alt_manual_changed = "alt_manual" in vals and any(bool(vals["alt_manual"]) != bool(line.sudo().alt_manual) for line in self)` (handling zero-decimal currencies like JPY and `None` values safely).
            *   Strips no-op keys before proceeding: if `not balance_alt_changed`: `vals.pop("balance_alt", None)` (prevents sub-cent values like `0.004` from persisting unrounded on opt-out companies); if `not alt_manual_changed`: `vals.pop("alt_manual", None)` (prevents ORM `groups="account.group_account_manager"` `AccessError` for non-managers on no-op form saves). If `not balance_alt_changed and not alt_manual_changed`: returns `vals` immediately.
            *   When manual guard triggers (`balance_alt_changed or alt_manual_changed`), enforces:
                1.  `self.env.su or self.env.user.has_group("account.group_account_manager")` (else `AccessError`).
                2.  `bool(moves)` and every affected move has `company_id.alt_currency_id` set, `move_type == "entry"`, `state == "draft"`, and `journal_id != company_id.alt_fx_journal_id` (else `UserError`).
            *   State normalization (when manual guard triggers):
                *   On `create`: unconditionally sets `vals["alt_manual"] = True` and `vals["alt_source"] = "manual"` (ignoring OWL's default-serialized `"alt_manual": False` when a manager enters a non-zero `balance_alt` on a new line).
                *   On `write`: if `alt_manual_changed and not vals["alt_manual"]` (explicitly unchecking via `False`, `None`, or `0`): if `balance_alt_changed` and not `float_is_zero(vals["balance_alt"] or 0.0, precision_digits=...)`, raises `ValidationError` (cannot set a non-zero manual `balance_alt` while clearing `alt_manual`); otherwise normalizes `vals["alt_manual"] = False` and `vals["alt_source"] = False` so next `_post()` recomputes automatically. Else (truthy `alt_manual` or `balance_alt_changed`), sets `vals["alt_manual"] = True` and `vals["alt_source"] = "manual"`.
        *   `create(self, vals_list)`: applies `_prepare_external_alt_vals` per `vals` (resolving `move_id = vals.get("move_id") or self.env.context.get("default_move_id")` so `default_move_id` cannot bypass checks); calls `super().create(sanitized_vals_list)`; enqueues posted `lines.move_id.filtered(lambda m: m.state == "posted" and m.company_id.alt_currency_id)` into `_enqueue_alt_balance_check()`.
        *   `write(self, vals)`: captures `old_moves = self.move_id` before `super().write()`; computes `affected_moves = old_moves | self.env["account.move"].browse(vals["move_id"])` if `vals.get("move_id")` else `old_moves`; applies `_prepare_external_alt_vals(vals, affected_moves, is_create=False)`; calls `super().write(sanitized_vals)`; if `{"balance", "balance_alt", "debit", "credit", "amount_currency", "account_id", "alt_source", "display_type", "currency_id", "is_storno", "move_id"} & sanitized_vals.keys()`, enqueues `(old_moves | self.move_id).filtered(lambda m: m.state == "posted" and m.company_id.alt_currency_id)` into `_enqueue_alt_balance_check()`.
        *   `unlink(self)`: captures `posted_moves = self.move_id.filtered(lambda m: m.state == "posted" and m.company_id.alt_currency_id)`, calls `super().unlink()`, and calls `posted_moves.exists()._enqueue_alt_balance_check()`.

##### 9. `addons/currency/currency_alt_account/views/res_config_settings_views.xml` (Create)
*   **Type / Scope:** XML view inheriting `account.res_config_settings_view_form`.
*   **Proposed Changes:** Anchor inside `<xpath expr="//block[@name='main_currency_setting_container']" position="inside">` (avoiding `update_exchange_rates`, which `currency_rate_update_enterprise` hides). Add `<setting id="alt_currency_setting" string="Alternate Currency" company_dependent="1">` with `<div class="content-group">` wrapping `<field name="currency_exchange_journal_id" invisible="1"/>` (ensuring domain evaluation works in standalone `account` where `group_account_manager` does not imply `group_account_user`), a `<div class="row mt16">` with `<label for="alt_currency_id" class="col-lg-3 o_light_label"/>` and `<field name="alt_currency_id" options="{'no_create': True, 'no_open': True}"/>`, and a `<div class="row mt16" invisible="not alt_currency_id">` with `<label for="alt_fx_journal_id" class="col-lg-3 o_light_label"/>` and `<field name="alt_fx_journal_id" options="{'no_create': True}"/>`.

##### 10. `addons/currency/currency_alt_account/views/account_move_views.xml` (Create)
*   **Type / Scope:** XML view inheriting `account.view_move_form`.
*   **Proposed Changes:**
    *   `<xpath expr="//sheet/field[@name='company_currency_id']" position="after">`: add `<field name="alt_currency_id" invisible="1"/>`.
    *   `<xpath expr="//group[@id='header_right_group']" position="inside">`: add `<field name="alt_rate" invisible="not alt_currency_id"/>` and `<field name="alt_rate_origin_move_id" invisible="not alt_rate_origin_move_id"/>`.
    *   `<xpath expr="//page[@id='aml_tab']//field[@name='line_ids']/list/field[@name='credit']" position="after">`: add:
        *   `<field name="alt_currency_id" column_invisible="1"/>`
        *   `<field name="debit_alt" sum="Total Debit (Alt)" optional="show" column_invisible="not parent.alt_currency_id" invisible="display_type in ('line_section', 'line_subsection', 'line_note')"/>`
        *   `<field name="credit_alt" sum="Total Credit (Alt)" optional="show" column_invisible="not parent.alt_currency_id" invisible="display_type in ('line_section', 'line_subsection', 'line_note')"/>`
        *   `<field name="balance_alt" optional="hide" column_invisible="not parent.alt_currency_id" invisible="display_type in ('line_section', 'line_subsection', 'line_note')" readonly="parent.state != 'draft' or parent.move_type != 'entry'" groups="account.group_account_manager"/>` *(draft edits inside `alt_fx_journal_id` are rejected server-side with `UserError` rather than adding an extra view-only field on `account.move`)*
        *   `<field name="alt_manual" optional="hide" column_invisible="not parent.alt_currency_id or parent.move_type != 'entry'" readonly="parent.state != 'draft'" groups="account.group_account_manager"/>`
        *   `<field name="alt_source" optional="hide" column_invisible="not parent.alt_currency_id"/>`

##### 11. `addons/currency/currency_alt_account/views/account_move_line_views.xml` (Create)
*   **Type / Scope:** XML view inheriting `account.view_move_line_tree`.
*   **Proposed Changes:** `<xpath expr="//field[@name='credit']" position="after">` adds `<field name="alt_currency_id" column_invisible="1"/>`, `<field name="debit_alt" sum="Total Debit (Alt)" optional="hide" readonly="1"/>`, `<field name="credit_alt" sum="Total Credit (Alt)" optional="hide" readonly="1"/>`, `<field name="balance_alt" sum="Total Balance (Alt)" optional="hide" readonly="1"/>`, and `<field name="alt_source" optional="hide" readonly="1"/>` (all default-hidden via `optional="hide"` because list view spans multiple companies without a single `parent.alt_currency_id`).

##### 12. `addons/currency/currency_alt_account/tests/__init__.py` & `tests/common.py` (Create)
*   **Type / Scope:** Reusable test fixture base class for F1, F2, and F3a.
*   **Proposed Changes:**
    *   `CurrencyAltAccountTestCommon(AccountTestInvoicingCommon)`: activates `base.VES`, `base.USD`, and `base.EUR`; creates a VES-based test company via `cls.setup_other_company(name="VES Alt Company", currency_id=cls.env.ref("base.VES").id)` (`addons/account/tests/common.py:229-237`) with a dedicated general journal `alt_fx_journal_id` (distinct from `currency_exchange_journal_id`) and `alt_currency_id = USD`; creates consecutive rates on `day_1..day_4` (`100`, `125`, `200`, `300` Bs/USD -> `rate = 0.01, 0.008, 0.005, 1.0 / 300.0`, plus EUR rates for Scenario 3) without unlinking pre-existing rates (preserving compatibility with `l10n_ve_seniat`'s unconditional `unlink()` guard on VE companies in downstream full-stack integration Phase F6 per [DESIGN.md §12](DESIGN.md)). Documents `l10n_ve_allow_historical_rate_write=True` and `l10n_ve_skip_currency_rate_validation=True` context helpers for `write()` updates.

##### 13. `addons/currency/currency_alt_account/tests/test_alt_currency_core.py` (Create)
*   **Type / Scope:** Unit tests (`@tagged("post_install", "-at_install")`) for [DESIGN.md §11](DESIGN.md) Scenarios 1, 2, 3, 5 (standalone rate-divergence case), 7 (core), and 12.
*   **Proposed Changes:**
    *   `test_scenario_01_usd_invoice`: 100 USD + 16% VAT -> `alt_source == 'amount_currency'`, `balance_alt == amount_currency`, `SUM == 0`, 0 `alt_rounding` lines.
    *   `test_scenario_02_bs_invoice_rounding`: 10,000 Bs + VAT with 3 lines producing rounding residual -> absorbed into `payment_term` line (`alt_source == 'converted'`), tax lines untouched, `SUM == 0`; also tests Tier 1 skipped when `payment_term` would flip sign or has `balance == 0`, falling through to Tier 2/Tier 3.
    *   `test_scenario_02b_fallback_alt_rounding_line_invoice`: patches `_compute_line_alt_amount()` on a product line to produce a residual exceeding `rounding_cap` (unreachable on pure Bs `converted` lines alone) -> appends `display_type='alt_rounding'` line (`balance == 0`, `alt_source == 'alt_only'`), asserts `move.invoice_line_ids` is unchanged, `SUM(balance_alt) == 0`, and warning logged.
    *   `test_scenario_03_eur_third_currency_invoice`: EUR invoice -> `balance / alt_rate`, residual in `payment_term`, `SUM == 0`.
    *   `test_scenario_05_standalone_bs_rate_divergence_usd_invoice`: USD invoice where line `balance` deviates from `amount_currency * alt_rate` -> `balance_alt == amount_currency` intact.
    *   `test_scenario_07_full_reversal_and_partial_edited_cn`: full reversal (`cancel=False` and `cancel=True`, verifying `partner_id` preserved on `entry` `cancel=True` reversals) on Day 2 (`125`) inherits `alt_rate=100`, binds `alt_origin_line_id` (including dynamic `tax` and `payment_term` lines), uses `alt_source='reversal'`; edited partial CN on Day 2 inherits `alt_rate=100` and falls back to `converted` on edited lines; also tests legacy pre-activation move reversal (does not zero `balance_alt`), reversal and chained reversal (M1 -> M2 -> M3) of a `manual` entry with `balance == 0`, and `alt_only` move reversal in `alt_fx_journal_id`.
    *   `test_scenario_12_tax_cash_basis_inherits_origin_rate`: Bs invoice on Day 1 (`100`) paid on Day 2 (`125`) with cash-basis VAT -> CABA move inherits `alt_rate=100`, transition account closes to `0.00 USD`.

##### 14. `addons/currency/currency_alt_account/tests/test_alt_currency_guards.py` (Create)
*   **Type / Scope:** Unit tests (`@tagged("post_install", "-at_install")`) for Scenario 18, RBAC, hash-table compatibility, multi-company, and OCA-style posted-move `_check_balanced` edits.
*   **Proposed Changes:**
    *   `test_noop_without_alt_currency`: zero rates in DB, `alt_currency_id=False` -> create/post/reverse succeeds with zero `balance_alt` and no errors (including mixed-company batch alongside an enabled company).
    *   `test_non_manager_invoicing_user_can_post_invoice`: user with `account.group_account_invoice` (not `group_account_manager`) posts a standard invoice without hitting `AccessError` on `alt_manual`.
    *   `test_missing_rate_raises_user_error_and_respects_root_global_and_postdated_warning`: zero rates -> `UserError`; global rate (`company_id=False`) or `company.root_id` rate on branch company succeeds; backdated move before earliest rate logs warning and uses earliest rate.
    *   `test_alt_currency_change_lock`: changing or clearing `alt_currency_id` blocked by `UserError` once posted `balance_alt != 0` exists; allowed when none exist.
    *   `test_alt_fx_journal_constraints_and_zero_balance_guard`: rejects `type != 'general'`, `== currency_exchange_journal_id` (from both sides), cross-company journal, assigning an existing journal containing posted non-zero Bs lines or pre-existing `alt_manual = True` lines, mutating journal `type`/`company_id`, manual `alt_manual` edits inside `alt_fx_journal_id`, moving a draft `alt_manual` entry into `alt_fx_journal_id` or moving a draft `alt_only` entry out of `alt_fx_journal_id`, posting any move in `alt_fx_journal_id` with `balance != 0`, and posting an unbalanced `alt_only` move in `alt_fx_journal_id` (`ValidationError`, zero `alt_rounding` fallback); allows posting balanced `alt_only` (`balance == 0`, created via `_create_alt_only_move()`) move.
    *   `test_alt_manual_permissions_validation_and_draft_repost`: non-manager writing non-zero `balance_alt` / `alt_manual` gets `AccessError`; spoofing `context={'alt_internal_write': True}`, injecting `context={'default_alt_source': 'alt_only', 'default_balance_alt': 50.0}` / `{'default_alt_rate_origin_move_id': ...}`, or writing `alt_source`/`alt_rate` externally gets `AccessError`; `Command.create({"account_id": ..., "balance_alt": 50.0, "alt_manual": False})` (OWL form serialization) sets `alt_manual=True, alt_source='manual'`; `default_move_id` pointing to a posted move and `line.write({"move_id": posted_or_opt_out_move.id, "balance_alt": 50.0})` raise `UserError`; no-op `balance_alt: 0.0` form save does not error or set `alt_manual`; non-`entry`, posted, or opt-out move gets `UserError`; manager balanced edit succeeds and survives `button_draft` + re-post; unbalanced `alt_manual` raises `ValidationError`; unchecking `alt_manual` restores automatic computation; `copy()` resets `alt_manual`, `alt_rate`, `alt_origin_line_id`, and strips `alt_rounding` lines.
    *   `test_alt_rate_from_move_id_persisted_and_non_leaking`: context `alt_rate_from_move_id` persists in `alt_rate_origin_move_id` on both `create()` and `_post()`, survives `button_draft` + re-post, raises `ValidationError` on nonexistent, `0`, self-ID, or cross-company IDs (even when both companies use `(VES, USD)`), and does not leak to cascading moves.
    *   `test_precommit_balance_and_sign_invariant_guards`: `check_move_validity=False` unbalanced `balance_alt` write, reassigning a posted line's `move_id` under `check_move_validity=False`, uncomputed `balance_alt = 0.0, alt_source = NULL` line injection on a posted move with `alt_rate != 0`, and sign-violating write all fail when `env.cr.precommit.run()` executes; also tests `account.move.line.create()` adding balanced lines onto an already-posted move triggers `_check_balanced` recomputation.
    *   `test_hash_table_compatibility_and_cogs_and_storno`: posting with `journal.restrict_mode_hash_table=True` + COGS lines (testing both `converted` and patched `_compute_lines_alt_amounts()` returning `"stock"`, plus 3-line COGS rounding) + `company.account_storno=True` (`debit_alt`/`credit_alt` negative storno signs) succeeds without double recomputation.
    *   `test_posted_move_check_balanced_oca_edit_and_keep_fx`: reproduces OCA `_reconcile_bank_line_edit`'s exact two-step nested `write(delete)` + `create` inside outer `with move._check_balanced(container):` (plus separate bank-journal `keep`-mode move without `statement_line_id`), verifying nested frame does not fail prematurely, `_is_alt_fx_line()` absorbs `delta`, and `balance_alt` is populated synchronously before `reconcile()`.

##### 15. `addons/currency/currency_alt_account/tests/test_currency_account_compat.py` (Create)
*   **Type / Scope:** Tagged co-installed integration test (`@tagged("post_install", "-at_install", "-standard", "currency_account_compat")`) for Scenario 5 co-installed `currency_account` case.
*   **Proposed Changes:** Asserts `"manually_price_subtotal_currency" in self.env["account.move.line"]._fields`, exercises `currency_account`'s manual line rate (`price_subtotal_currency` + `manually_price_subtotal_currency=True`) on a USD invoice, and confirms `balance_alt == amount_currency` and `alt_source == "amount_currency"`.

### Ordered Implementation Tasks

1.  Create branch/worktree `20.0-alt-currency-f1` off `addons/currency` `20.0` (e.g., `<repo-parent>/currency-worktrees/f1-alt-account`).
2.  Scaffold `currency_alt_account` (`__manifest__.py`, `__init__.py`, `README.rst`, `models/__init__.py`).
3.  Implement `res_company.py`, `account_journal.py`, and `res_config_settings.py` + `views/res_config_settings_views.xml`.
4.  Implement `account_move_line.py` (fields, `_alt_posted_nonzero_idx`, `_auto_init` via `column_exists`/`create_column`, `_compute_debit_credit_alt`, `_compute_currency_id`, `_compute_currency_rate`, hooks, `copy_data`, external write guards, `cr.precommit` enqueue).
5.  Implement `account_move.py` (rate inheritance, topological sort, `DESIGN.md §6.2` classification/tier-filtered rounding/`alt_rounding`, `_write_alt_amounts`, `_post`/`write`/`_create_cogs_lines`/`_check_balanced`/`_reverse_moves`, SQL `_get_unbalanced_alt_moves` and `_check_alt_sign_invariant`).
6.  Add `views/account_move_views.xml` and `views/account_move_line_views.xml`.
7.  Add `tests/common.py`, `tests/test_alt_currency_core.py`, `tests/test_alt_currency_guards.py`, and `tests/test_currency_account_compat.py`.
8.  Run linters, standalone tests, co-installed Scenario 5 tests, core no-op regression tests, and fresh-context independent code review before push/PR.

### Verification Plan

Run in `addons/currency` (with local Odoo 20 CLI and a disposable PostgreSQL test database):

*   **Static Analysis & Linting:**
    *   `ruff check currency_alt_account`
    *   `ruff format --check currency_alt_account`
    *   `pylint --rcfile=.pylintrc-mandatory --valid-odoo-versions=20.0 currency_alt_account` *(overrides `.pylintrc-mandatory`'s pre-existing `18.0` version pin without modifying repo-level lint config)*
    *   `pre-commit run prettier --files currency_alt_account/views/*.xml` *(or `npx -p prettier@3.3.3 -p @prettier/plugin-xml@3.4.1 prettier --check "currency_alt_account/**/*.xml"`, matching `.pre-commit-config.yaml`)*
*   **Standalone F1 Unit Tests (verifies D30 independence and zero core regression):**
    *   `odoo-bin -d <test_db> -i currency_alt_account --test-tags /currency_alt_account --stop-after-init` (executes `test_alt_currency_core.py` and `test_alt_currency_guards.py`).
*   **Co-Installed Scenario 5 Integration Test (verifies real `currency_account` compatibility without manifest dependency):**
    *   `odoo-bin -d <test_db_compat> -i currency_alt_account,currency_account --test-tags currency_account_compat --stop-after-init`.
*   **Core Accounting No-Op Regression Check:**
    *   `odoo-bin -d <test_db_core> -i currency_alt_account --test-tags /account:TestAccountMoveInInvoiceOnchanges,/account:TestAccountMoveOutInvoiceOnchanges,/account:TestAccountMove,/account:TestAccountMoveOutRefundOnchanges,/account:TestAccountMoveInRefundOnchanges --stop-after-init` (with `alt_currency_id = False`, verifying zero regressions in core posting, entry, refund, and reversal flows).
*   **Acceptance Criteria:** All [DESIGN.md §12](DESIGN.md) F1 scenarios (`1`, `2`, `3`, `5`, `7 core`, `12`, `18`) plus non-manager invoicing, RPC token spoofing rejection, hash-table, COGS, storno, `alt_rounding` `invoice_line_ids` invariance, legacy/manual/`alt_only` reversals, and OCA `edit`/`keep` posted-move tests pass with 0 failures.

### Rollback Plan

1.  **Pre-Activation Rollback (`alt_currency_id` never enabled):** Uninstall `currency_alt_account` (`--uninstall`). Odoo drops added columns on `res_company`, `account_move`, and `account_move_line` with no impact on legal Bs accounting.
2.  **Post-Activation Rollback (after entries have been posted with `alt_currency_id` set):**
    *   Reverse or archive any posted moves in `alt_fx_journal_id` (which already carry `balance == 0` in Bs) so no unguarded `0.00` Bs entries remain in an active journal after uninstall.
    *   Uninstall `currency_alt_account`: Odoo drops added `*_alt` columns and converts any persisted `display_type = 'alt_rounding'` rows to `display_type = 'rounding'` via `ondelete={'alt_rounding': 'set rounding'}` (zero-balance rows excluded from `invoice_line_ids` and automatically removed if an invoice is later reset to draft). Legal Bs balances (`debit`, `credit`, `balance`, `amount_currency`) are untouched throughout.
