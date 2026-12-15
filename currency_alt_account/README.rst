==================================
Alternate Currency Accounting Core
==================================

This module persists historical exchange rates (``alt_rate``) on posted journal
entries (``account.move``) and historical alternate-currency amounts
(``balance_alt``, ``debit_alt``, ``credit_alt``, ``alt_source``) on posted
journal items (``account.move.line``).

Features
========

* **Opt-in per company:** Configure an optional ``Alternate Currency``
  (``res.company.alt_currency_id``) in *Accounting > Configuration > Settings*.
  Companies without an alternate currency configured keep standard Odoo
  behavior with zero overhead.
* **Consistent rate orientation:** ``alt_rate`` always stores units of company
  currency per 1 unit of alternate currency, resolved using same-day
  (``name <= date``) semantics via ``currency_rate_update``.
* **Deterministic calculation and zero-balance invariant:** Every posted entry
  computes alternate amounts following a single deterministic precedence chain
  (``manual`` -> ``alt_only`` -> ``stock`` hook -> ``reversal`` -> ``fx`` ->
  ``amount_currency`` -> ``converted``) and guarantees
  ``SUM(balance_alt) == 0`` at posting and transaction precommit.
* **Rate inheritance:** Reversals (``reversed_entry_id``), cash-basis tax
  entries (``tax_cash_basis_origin_move_id``), and entries referencing an
  origin move (``alt_rate_from_move_id`` / ``alt_rate_origin_move_id``)
  inherit the historical alternate rate of their origin entry.
* **Non-fiscal adjustment journal:** Optionally configure a dedicated
  miscellaneous journal (``alt_fx_journal_id``) restricted to zero-balance
  company-currency lines (``balance == 0``) for alternate-currency-only
  adjustments.

Configuration
=============

1. Go to *Accounting > Configuration > Settings*.
2. Under *Currencies > Alternate Currency*, select the company's alternate
   reporting currency.
3. Optionally configure an *Alternate Currency Adjustment Journal* (miscellaneous
   journal distinct from the exchange difference journal).
