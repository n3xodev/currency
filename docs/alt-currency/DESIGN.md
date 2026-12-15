# Moneda alterna histórica en Odoo 20 — Documento de diseño de arquitectura

- **Versión:** 6 · 2026-12-14 · N3xodev (CTO Miguel Gozaine) · Primer cliente: SYAC
- **Registro canónico de decisiones:** [DECISIONS.md](DECISIONS.md) (única fuente de verdad para `D1`–`D31`; este documento no duplica la tabla de decisiones).
- **Uso:** Insumo arquitectónico para las sesiones independientes de cada fase (§12). Los manifiestos exactos de archivos por fase, migraciones y planes de rollback se definen dentro de la sesión de cada fase.
- **Workspace verificado (HEAD rama `20.0`):** Repositorio cliente `syac` con 6 submódulos (`.gitmodules:1-22`):
  - `addons/l10n_ve` (`branch = 20.0` en `.gitmodules`, HEAD `2f1c271` — PR #58 F0 ya fusionado)
  - `addons/currency` (`branch = 20.0` en `.gitmodules`, HEAD `3d3aa6c` — PR #27 F0 y `currency_rate_update_enterprise` ya fusionados)
  - `addons/private` (`branch = 20.0` en `.gitmodules`, HEAD `3493223`)
  - `addons/third-party-addons` (`branch = 20.0` en `.gitmodules`, HEAD `c5b66d9`)
  - `addons/portal-seller` (sin `branch` en `.gitmodules`, checkout local `feat/portal-seller-client-fixes`, HEAD `232b0fd`)
  - `import-addons` (sin `branch` en `.gitmodules`, checkout local `main`, HEAD `63c3ce6`)
- **Alcance de verificación de Odoo 20 core:** Los símbolos internos de **Odoo 20 core** usados en F1 (y las firmas base de conciliación de F2) han sido verificados contra HEAD `7d8d985d0` (rama `20.0`) y quedan tabulados en §10.3 junto a los símbolos aún pendientes de F2 (`account.change.lock.date`) y F3a/F3b (`stock_account`). La especificación detallada de Fase F1 vive en [F1_DESIGN.md](F1_DESIGN.md).

---

## 1. Problema y objetivo

### 1.1 Problema actual

En compañías venezolanas con contabilidad legal en Bolívares (`Bs`, moneda compañía) y operación referenciada a una moneda alterna (`USD`), la implementación actual presenta cuatro fallas estructurales vigentes (la etiqueta errónea `cost_currency_id` en `l10n_ve_product_currency` ya fue corregida en F0, `l10n_ve` PR #58):

1. **Reportes contables con conversión al consultar y silencios de error:** `l10n_ve_reports_enterprise` (Enterprise) y `l10n_ve_reports` (Community) convierten saldos en Bs en tiempo de formato (`_format_value` y `_precompute_grouped_line_converted_values`), usando un modo `document` lento con bloques `except Exception` silenciosos que devuelven valores sin convertir.
2. **Costo histórico de inventario distorsionado por inflación:** El libro de inventario (`l10n_ve_reports_stock_base`) multiplica cantidades por `product.standard_price` en Bs y convierte al vuelo; y `currency_account` calcula `x_cost_currency_*` con consultas N+1 usando la última factura de compra de la compañía (sin siquiera filtrar por producto).
3. **Conciliación inconsistente:** Odoo core concilia notas de crédito y asientos manuales distinto a los pagos (`get_odoo_rate`), `l10n_ve_withholding` concilia retenciones sin tasa de factura, y `addons/private/pr_payments` desactiva el diferencial cambiario y altera importes parciales.
4. **Precios y márgenes basados en costo distorsionados:** Una regla nativa de lista de precios basada en costo (`standard_price` en Bs) o `sale_margin` convierte Bs históricos a la tasa del día actual, subestimando el costo real en moneda alterna.

### 1.2 Objetivo

Persistir en cada apunte contable y en cada movimiento de inventario su valor histórico en la moneda alterna de la compañía (hoy USD), calculado al registrar o actualizar el documento y nunca recalculado al consultar reportes. Con ello:

- Los reportes contables en Enterprise (prioritario) y Community agregan columnas persistidas (`SUM(balance_alt / debit_alt / credit_alt)`) en SQL.
- Cada asiento publicado suma `0` en moneda alterna y cada conciliación parcial refleja exactamente el diferencial de Odoo core o expone al usuario una diferencia alterna explícita sin crear asientos automáticos no solicitados (D22, D31).
- El costo en moneda alterna de inventario es histórico en AVCO, FIFO y costo estándar, sin alterar la lógica nativa en Bs de Odoo.
- El libro de inventario mensual (EE y CE) se construye desde `stock.move.value` (Bs) y `stock.move.value_alt` (auxiliar).

### 1.3 Glosario mínimo

| Término / Sigla | Definición |
|---|---|
| `Bs` / moneda compañía | Bolívar (`VES`), moneda legal base de la compañía (`res.company.currency_id`). |
| Moneda alterna (`alt`) | Moneda auxiliar configurada en `res.company.alt_currency_id` (típicamente USD). El núcleo genérico no asume USD. |
| `BCV` | Banco Central de Venezuela, fuente de tasa oficial cargada vía `res_currency_rate_provider_BCV`. |
| `COT` / `RISLR` / `SENIAT` | Código Orgánico Tributario, Reglamento de la Ley de ISLR y autoridad tributaria venezolana. |
| `IVA` / `ISLR` / `IGTF` | Impuesto al Valor Agregado, Impuesto Sobre la Renta e Impuesto a las Grandes Transacciones Financieras. |
| `NC` / `ND` / `OC` | Nota de crédito, Nota de débito, Orden de compra. |
| `CxC` / `CxP` | Cuentas por cobrar (`asset_receivable`) / Cuentas por pagar (`liability_payable`). |
| Asiento de diferencial cambiario (core) | `account.move` nativo de Odoo (`account.partial.reconcile.exchange_move_id`) que registra diferencial en moneda compañía (`alt_source = fx`). |
| Asiento solo alterno | `account.move` con `balance = 0` en moneda compañía y `balance_alt = ±S` en diario no fiscal `alt_fx_journal_id` (`alt_source = alt_only`), creado solo bajo acción explícita del usuario. |

---

## 2. Principios

1. **Moneda compañía siempre Bs** (Ley BCV art. 129; COT art. 102.8: contabilidad legal en Bs, moneda alterna como auxiliar). Compañías con moneda base distinta de Bs quedan fuera de alcance.
2. **Núcleo agnóstico de moneda y localización:** Nombres genéricos con sufijo `_alt`; los módulos nuevos `currency_alt_*` no asumen USD ni importan nada de `l10n_ve`.
3. **No-op estricto sin `alt_currency_id`:** Si `company.alt_currency_id` es `False`, todos los hooks, guardas (incluida la validación de tasas faltantes de D29), banners y avisos son no-op; Odoo se comporta exactamente como core.
4. **Persistencia histórica:** El monto alterno se calcula al publicar o actualizar el documento (o en replays de valoración de stock) y se persiste; nunca se recalcula al consultar reportes. Solo la revaluación no realizada y la vista de gestión "tasa de hoy" se calculan en consulta.
5. **No destructivo con la lógica nativa de Odoo:** El costo contable oficial sigue en moneda compañía (`standard_price`, `stock.move.value`), y las funciones nuevas sobre listas de precios y márgenes son estrictamente aditivas (no reemplazan `list_price`, `standard_price`, `purchase_price` ni `margin` nativos, D24).
6. **Fuente de verdad y balance cero por asiento:** Cada asiento publicado cumple `ROUND(SUM(balance_alt), dp) = 0`. El redondeo de conversión solo se absorbe en una línea `converted` elegible — nunca en líneas `amount_currency`, `stock`, `tax_line_id` ni `alt_manual` (D27).
7. **Control contable del usuario en diferencias de moneda compañía:** El sistema nunca crea asientos solo alternos automáticamente por defecto; registra la diferencia en `open`, avisa al usuario en la factura y al cierre de período, y la expone por separado en reportes (D22, D31).
8. **Extensión mínima y testeada:** Extender los puntos de extensión de Odoo mediante `super()` cuando es posible; cada desvío tiene pruebas automatizadas.
9. **Paridad de reportes CE + EE priorizando Enterprise:** Los motores de reporte Enterprise (`l10n_ve_reports_enterprise`, `l10n_ve_reports_stock_enterprise`) son prioritarios y mantienen paridad funcional con Community (`l10n_ve_reports`, `l10n_ve_reports_stock`, D25).
10. **Convención única de orientación de tasas:** `alt_rate` siempre expresa **unidades de moneda compañía por 1 unidad de moneda alterna** (ej. `100,00 Bs / 1 USD`, igual a `1 / res.currency.rate`), mientras que `res.currency.rate` y `forced_rate_from_register_payment` de Odoo expresan **moneda alterna por 1 unidad de moneda compañía** (`0,01`).

---

## 3. Alternativas consideradas

| Subsistema | Opción elegida | Alternativas descartadas | Motivo del descarte |
|---|---|---|---|
| **Almacenamiento contable alterno** | Columnas guardadas (`balance_alt`, `debit_alt`, `credit_alt`) en `account.move.line`. | (A) Conversión en consulta SQL/Python (estado actual). (B) Tabla auxiliar paralela de mayor alterno. | (A) No preserva tasas históricas de inventario/reversos/retenciones y degrada rendimiento en 1M+ líneas. (B) Obliga a `UNION ALL` y duplica filtros, permisos y drill-down en cada reporte CE y EE. |
| **Valoración de inventario alterno** | `value_alt` y `remaining_value_alt` en `stock.move` + `standard_price_alt` en producto (sin tabla de capas nueva). | (A) Convertir `stock.move.value` (Bs) al vuelo. (B) Crear una tabla paralela `stock.valuation.layer.alt`. | (A) Destruye el costo histórico en moneda alterna bajo devaluación (ver §5.1). (B) Odoo 20 construye FIFO desde `stock.move`; duplicar una tabla de capas rompe el replay nativo de `_set_value`. |
| **Ajustes solo alternos (`alt_only`)** | `account.move` estándar (`balance = 0`, `balance_alt = ±S`) en un diario misceláneo no fiscal dedicado (`alt_fx_journal_id`) con guarda `balance == 0`. | (A) Publicarlos en `company.currency_exchange_journal_id`. (B) Tabla auxiliar fuera de `account.move`. | (A) `l10n_ve_diary_book_mixin.py:136-158` lee todos los diarios sin filtrar `balance != 0`, contaminando el Libro Diario legal y sus secuencias. (B) Rompe `SUM(balance_alt)` en una sola tabla para todos los reportes. |
| **Diferencias alternas en conciliaciones Bs** | Sin asiento automático por defecto; tracking en `account.partial.reconcile` + banner en factura Bs + aviso de cierre + sección temporal separada en reportes (D22, D23, D31). | (A) Popup modal con estado `pending` y cierre automático (D16/D20/D21 originales). (B) Crear `alt_only` automáticamente siempre. | (A) Cerrar un modal en Odoo no envía RPC al servidor (deja `pending` huérfanos) y acopla `reconcile_bank_line`/`js_assign_outstanding_line` (usados en procesos de fondo) con parches OWL. (B) El cliente decide explícitamente antes de generar asientos contables en su libro auxiliar. |
| **Listas de precios y margen** | Opción adicional `standard_price_alt` en `product.pricelist.item.base` y campos aditivos en `sale_margin` (D24). | (A) Sobrescribir la base nativa `standard_price` y `purchase_price`. (B) Usar `avg_cost_alt` calculado. | (A) Altera reglas existentes en moneda compañía que dependen de la lógica nativa de Odoo. (B) `avg_cost_alt` cae a `0` al agotarse el inventario y no cubre costo estándar. |

Para el historial completo de decisiones `D1`–`D31`, consultar [DECISIONS.md](DECISIONS.md).

---

## 4. Modelo de datos consolidado (D22–D31)

Tabla única de esquema: **todo campo usado en §§5–12 aparece listado aquí con su modelo, tipo, almacenamiento (`store`) y módulo dueño, y todo campo listado aquí tiene uso explícito en §§5–12.** Todo modelo con campos `Monetary (alt)` declara `alt_currency_id` (`store=False`) como `currency_field`. Si `company.alt_currency_id` es `False`, todos los hooks son no-op.

### 4.1 Esquema completo de campos por modelo

| Modelo | Campo | Tipo | Almacenado (`store`) | Módulo dueño | Regla y uso |
|---|---|---|---|---|---|
| `res.company` | `alt_currency_id` | `Many2one('res.currency')` | Sí (`store=True`) | `currency_alt_account` | Activa el cálculo alterno por compañía (independiente en sucursales; las tasas resuelven contra `company.root_id`); restricción `!= currency_id`. Bloqueado contra cambio o borrado si existen apuntes publicados con `balance_alt != 0` (D29). |
| `res.company` | `alt_fx_journal_id` | `Many2one('account.journal')` | Sí (`store=True`) | `currency_alt_account` | Diario misceláneo no fiscal dedicado para asientos `alt_only`. `@api.constrains`: `company_id == company`, `type == 'general'`, `!= currency_exchange_journal_id`, cero apuntes publicados con `balance != 0` y cero líneas con `alt_manual = True` en ese diario (más bloqueo de cambio de `type`/`company_id` en `account.journal`); al publicar se rechaza cualquier asiento en este diario que tenga alguna línea con `balance != 0` (D23). |
| `res.config.settings` | `alt_currency_id` | `Many2one` (`related='company_id.alt_currency_id'`, `readonly=False`) | No (`TransientModel`) | `currency_alt_account` | Expuesto en Ajustes de Contabilidad (F1, F6). |
| `res.config.settings` | `alt_fx_journal_id` | `Many2one` (`related='company_id.alt_fx_journal_id'`, `readonly=False`) | No (`TransientModel`) | `currency_alt_account` | Expuesto en Ajustes de Contabilidad (F1, F6). |
| `account.move` | `alt_rate` | `Float(digits=(16, 8), readonly=True, copy=False, tracking=True)` | Sí (`store=True`) | `currency_alt_account` | Moneda compañía por 1 unidad alterna (`comp_raw / alt_raw`). Se fija al publicar (§6.1) y se recalcula tras `button_draft` + republicar (respetando `alt_manual` y `alt_rate_origin_move_id`). Si `company.alt_currency_id` está configurado y no existe tasa en `res.currency.rate` para `(alt_currency_id, company.root_id o False)`, lanza `UserError` (D29). |
| `account.move` | `alt_rate_origin_move_id` | `Many2one('account.move', ondelete='set null', readonly=True, copy=False, index='btree_not_null')` | Sí (`store=True`) | `currency_alt_account` | Persiste el asiento origen cuando se recibe `alt_rate_from_move_id` en contexto (p.ej. retenciones D10), garantizando que `button_draft` + republicar conserve la tasa histórica de la factura retenida (D29). |
| `account.move` | `alt_currency_id` | `Many2one` (`related='company_id.alt_currency_id'`) | No (`store=False`) | `currency_alt_account` | `currency_field` para widgets monetarios y visibilidad condicional en vistas del asiento. |
| `account.move` | `alt_open_diff_count` | `Integer` (computado) | No (`store=False`) | `currency_alt_account` *(F2)* | Conteo de `account.partial.reconcile` en estado `open` vinculados a las líneas CxC/CxP de facturas/notas (`move_type` de factura); controla visibilidad del banner D22 (§7.2). |
| `account.move` | `alt_open_diff_amount` | `Monetary(currency_field='alt_currency_id')` (computado) | No (`store=False`) | `currency_alt_account` *(F2)* | Suma de `alt_diff` de los parciales `open` de la factura; alimenta el banner D22 (§7.2, reemplaza `alt_residual` según D29). |
| `account.move.line` | `display_type` (extensión) | `Selection` (`selection_add=[('alt_rounding', ...)]`, `ondelete={'alt_rounding': 'set rounding'}`) | Sí (campo nativo existente) | `currency_alt_account` | Valor dedicado para líneas fallback `alt_only` de redondeo al publicar (D27), evitando contaminar `invoice_line_ids` (PDF/EDI/SENIAT) y evitando interferencia con `_recompute_cash_rounding_lines` y `_sync_tax_lines`. |
| `account.move.line` | `alt_currency_id` | `Many2one` (`related='company_id.alt_currency_id'`) | No (`store=False`) | `currency_alt_account` | `currency_field` para `balance_alt`, `debit_alt` y `credit_alt`. |
| `account.move.line` | `balance_alt` | `Monetary(currency_field='alt_currency_id', default=0.0, copy=False)` | Sí (`store=True`) | `currency_alt_account` | Monto histórico alterno calculado por §6.2. Índice parcial `(company_id) WHERE parent_state = 'posted' AND balance_alt != 0` en F1 para bloqueo O(1) de `alt_currency_id`; índice cubriente `(company_id, date, account_id) INCLUDE (balance_alt, debit_alt, credit_alt) WHERE parent_state = 'posted'` condicional al benchmark del Escenario 21 (§11). |
| `account.move.line` | `debit_alt` | `Monetary(currency_field='alt_currency_id', readonly=True, default=0.0, copy=False)` | Sí (`store=True`) | `currency_alt_account` | Derivado de `balance_alt` + `is_storno` replicando `_compute_debit_credit`. |
| `account.move.line` | `credit_alt` | `Monetary(currency_field='alt_currency_id', readonly=True, default=0.0, copy=False)` | Sí (`store=True`) | `currency_alt_account` | Derivado de `balance_alt` + `is_storno` replicando `_compute_debit_credit`. |
| `account.move.line` | `alt_source` | `Selection` (`readonly=True, copy=False`) | Sí (`store=True`) | `currency_alt_account` | Valores: `manual`, `alt_only`, `stock`, `reversal`, `fx`, `amount_currency`, `converted` (`residual` eliminado por D27). |
| `account.move.line` | `alt_manual` | `Boolean` (`groups='account.group_account_manager', default=False, copy=False`) | Sí (`store=True`) | `currency_alt_account` | Editable solo en borrador en asientos manuales (`move_type == 'entry'`, fuera de `alt_fx_journal_id`); editar `balance_alt` en ese contexto lo marca `True` (validado server-side) y §6.2 lo respeta (D29). |
| `account.move.line` | `alt_origin_line_id` | `Many2one('account.move.line', ondelete='set null', readonly=True, copy=False, index='btree_not_null')` | Sí (`store=True`) | `currency_alt_account` | Poblado al generar reversos (`_reverse_moves` + re-vinculación de líneas dinámicas) para emparejamiento 1-a-1 determinista de `alt_source = reversal` cuando el monto coincide con `-origin.balance` (D27). |
| `account.partial.reconcile` | `alt_currency_id` | `Many2one` (`related='company_id.alt_currency_id'`) | No (`store=False`) | `currency_alt_account` *(F2)* | `currency_field` para `alt_diff`. |
| `account.partial.reconcile` | `alt_diff` | `Monetary(currency_field='alt_currency_id')` | Sí (`store=True`) | `currency_alt_account` *(F2)* | Diferencia alterna matched de la parcial (§7.2). Índice parcial `(company_id, max_date) WHERE exchange_move_id IS NULL AND alt_diff != 0` para consultas D31 (`account.change.lock.date` y reportes temporales). |
| `account.partial.reconcile` | `alt_diff_state` | `Selection` | Sí (`store=True`) | `currency_alt_account` *(F2)* | Valores en v1: `none` (`alt_currency.is_zero(alt_diff)` o absorbida en `exchange_move_id`), `open` (sin regularizar), `left` (usuario decidió dejarla así), `fx_entry` (usuario creó `alt_move_id`). *(Un futuro puente de ND en `l10n_ve` añadirá `'debit_note'` vía `selection_add`, D22).* |
| `account.partial.reconcile` | `alt_move_id` | `Many2one('account.move', ondelete='set null')` | Sí (`store=True`) | `currency_alt_account` *(F2)* | Asiento solo alterno (`alt_only`) creado manualmente por el usuario; se revierte antes de `super().unlink()` al desconciliar (D23). |
| `account.change.lock.date` | `alt_currency_id` | `Many2one` (`related='company_id.alt_currency_id'`) | No (`TransientModel`) | `currency_alt_account` *(F2)* | `currency_field` para el aviso no bloqueante de cierre de período (D31). |
| `account.change.lock.date` | `alt_open_diff_count` | `Integer` (computado vía SQL `COUNT(*)`) | No (`TransientModel`) | `currency_alt_account` *(F2)* | Cantidad de parciales `open` con `max_date <= fecha_bloqueo` (`fiscalyear_lock_date` / `hard_lock_date`); controla el aviso no bloqueante y el botón de ventana filtrada (§7.2, D31). |
| `account.change.lock.date` | `alt_open_diff_amount` | `Monetary(currency_field='alt_currency_id')` (computado vía SQL `SUM(alt_diff)`) | No (`TransientModel`) | `currency_alt_account` *(F2)* | Monto neto alterno de parciales `open` del período a cerrar (§7.2, D31). |
| `stock.move` | `alt_currency_id` | `Many2one` (`related='company_id.alt_currency_id'`) | No (`store=False`) | `currency_alt_stock` | `currency_field` para `value_alt` y `remaining_value_alt`. |
| `stock.move` | `value_alt` | `Monetary(currency_field='alt_currency_id')` | Sí (`store=True`) | `currency_alt_stock` | Valor histórico alterno paralelo a `value` (mismo signo: positivo en entradas, negativo en salidas, §5). |
| `stock.move` | `remaining_value_alt` | `Monetary(currency_field='alt_currency_id')` | Sí (`store=True`) | `currency_alt_stock` | Valor alterno remanente por movimiento entrante: actualizado en `_set_value` / `_get_fifo_value_alt` (FIFO: ratio × `value_alt`, absorbiendo residuo al llegar `remaining_qty == 0`; consumido por `total_value_alt` en FIFO, §5). |
| `product.product` y `product.template` | `alt_currency_id` | `Many2one('res.currency')` (computado desde `env.company.alt_currency_id`) | No (`store=False`) | `currency_alt_stock` | `currency_field` para `total_value_alt` y widgets de costo alterno. |
| `product.product` (y proxy en `product.template` para plantilla de variante única) | `standard_price_alt` | `Float(company_dependent=True, digits='Product Price')` | Sí (`company_dependent` JSONB) | `currency_alt_stock` | Campo canónico de costo alterno (D24): AVCO actualizado en replay; FIFO = `total_value_alt / qty` cuando `qty > 0` (conserva último valor si `qty <= 0`); costo estándar editable manualmente (§5, §5.5). |
| `product.product` y `product.template` | `total_value_alt` | `Monetary(currency_field='alt_currency_id')` (computado) | No (`store=False`) | `currency_alt_stock` | Valor total alterno en inventario (§5, §5.5): en FIFO = `SUM(remaining_value_alt)` de movimientos entrantes con `remaining_qty > 0`; en AVCO y costo estándar = `qty_available * standard_price_alt`. |
| `product.product` y `product.template` | `replacement_cost_today` | `Monetary(currency_field='cost_currency_id')` (computado) | No (`store=False`) | `currency_alt_stock` | `standard_price_alt × tasa_del_día` en moneda compañía (D2, §5.5). |
| `product.pricelist.item` | `base` (extensión) | `Selection` (`selection_add=[('standard_price_alt', 'Costo (moneda alterna)')]`) | Sí (campo nativo existente) | `currency_alt_stock` | Opción estrictamente aditiva sin modificar `list_price` ni `standard_price` nativos (D24, §5.5). |
| `stock.landed.cost.lines` | `alt_currency_id` | `Many2one` (`related='cost_id.company_id.alt_currency_id'`) | No (`store=False`) | `currency_alt_stock_landed_costs` | `currency_field` para `price_unit_alt`. |
| `stock.landed.cost.lines` | `price_unit_alt` | `Monetary(currency_field='alt_currency_id')` | Sí (`store=True`) | `currency_alt_stock_landed_costs` | Factura en alterna → `abs(aml.amount_currency)`; otra moneda → `price_unit / alt_rate(factura)`; manual sin factura → `price_unit / alt_rate(cost.date)` (§5.3). |
| `stock.valuation.adjustment.lines` | `alt_currency_id` | `Many2one` (`related='cost_id.company_id.alt_currency_id'`) | No (`store=False`) | `currency_alt_stock_landed_costs` | `currency_field` para `additional_landed_cost_alt`. |
| `stock.valuation.adjustment.lines` | `additional_landed_cost_alt` | `Monetary(currency_field='alt_currency_id')` | Sí (`store=True`) | `currency_alt_stock_landed_costs` | Repartido con la misma regla que `additional_landed_cost`; el residuo de redondeo se ajusta en la última línea para que `SUM == price_unit_alt` (§5.3). |
| `sale.order.line` | `alt_currency_id` | `Many2one` (`related='company_id.alt_currency_id'`) | No (`store=False`) | `currency_alt_sale` | `currency_field` para campos aditivos de margen alterno (totales en cabecera de `sale.order` fuera de alcance v1). |
| `sale.order.line` | `purchase_price_alt` | `Float(digits='Product Price')` (computado) | Sí (`store=True`) | `currency_alt_sale` | Costo unitario alterno aditivo desde `standard_price_alt` convertido de `product_id.uom_id` a `line.product_uom_id` (actualizado con `value_alt` real al validar entrega), sin sobrescribir `purchase_price` nativo (D24, §5.5). |
| `sale.order.line` | `margin_alt` | `Monetary(currency_field='alt_currency_id')` (computado) | Sí (`store=True`) | `currency_alt_sale` | Margen aditivo en moneda alterna (`subtotal_alt − purchase_price_alt × qty`, usando `order.date_order` cuando `order.currency_id != alt_currency_id`), sin modificar `margin` nativo (D24, §5.5). |
| `sale.order.line` | `margin_percent_alt` | `Float` (computado) | Sí (`store=True`) | `currency_alt_sale` | Porcentaje de margen alterno (`margin_alt / subtotal_alt`, `0.0` si `subtotal_alt == 0`, D24, §5.5). |

### 4.2 Claves de contexto (NO son columnas de base de datos)

| Clave de `env.context` | Tipo | Consumidor | Emisores | Uso |
|---|---|---|---|---|
| `alt_rate_from_move_id` | `int` (ID de `account.move`) | `currency_alt_account` (`_compute_alt_rate` y `create()`/`_post()` para poblar `alt_rate_origin_move_id`, §6.1) | `l10n_ve_withholding` (`account_retention.py:962`, D10) | Fuerza a heredar `alt_rate` del asiento indicado sin requerir dependencia dura hacia `currency_alt_account`. Aplica solo a asientos `move_type == 'entry'` (pagos/retenciones); debe ser un `int` válido de la misma `company_id` (lanza `ValidationError` si no existe o es de otra compañía); se limpia antes de llamadas en cascada y se persiste en `alt_rate_origin_move_id` para sobrevivir a `button_draft` + republicar (D29). |
| `alt_creating_exchange_move` | token `object()` *(vía `_with_alt_exchange_move_context(records)`)* | `currency_alt_account` (§6.2) | `currency_alt_account` (F2, override de `_create_exchange_difference_moves`, §7.2) | Marca los asientos de diferencial core (`move_type == 'entry'`, sin `tax_cash_basis_origin_move_id` ni `reversed_entry_id`) durante su `_post()` mediante token sentinel `object()` infalsificable por RPC (patrón `BYPASS_LOCK_CHECK` de Odoo 20 core) para que §6.2 los inicialice con `alt_source = 'fx', balance_alt = 0.0` antes de escribir `partial.exchange_move_id`. En F1 standalone ningún emisor lo activa y el diferencial core cae en `converted`. |
| `alt_internal_write` | token `object()` *(vía `_write_alt_amounts()` / `_create_alt_only_move()`)* | `currency_alt_account` (`account.move.line.{create,write}`, `account.move.{create,write}` campos `alt_*`, `account.move._check_balanced`) | `currency_alt_account` (`_write_alt_amounts`, `_create_alt_only_move`), F2 (`set_fx_move_alt_balance`, `action_create_alt_fx_entry`), F3a (`_update_accounting_entries`, revaluación `alt_only`) | Token sentinel `object()` infalsificable por RPC que autoriza escrituras/creaciones internas del sistema sobre campos `alt_*` (incluidos asientos `alt_only` en `alt_fx_journal_id` y actualizaciones en asientos publicados) sin deshabilitar la transición `draft → posted` (§6.4). |
| `alt_reversing_moves` | token `object()` *(interno)* | `currency_alt_account` (`account.move.line.copy_data`, `_prepare_external_alt_vals`) | `currency_alt_account` (`account.move._reverse_moves`) | Token sentinel `object()` infalsificable por RPC que activa la vinculación 1-a-1 de `alt_origin_line_id` (y la creación interna de líneas negadas `alt_source='alt_only'` en reversos de `alt_fx_journal_id`) únicamente durante `_reverse_moves()`; se limpia al publicar. |
| `alt_skip_check_balanced_recompute` | token `object()` *(interno)* | `currency_alt_account` (`account.move._check_balanced`) | `currency_alt_account` (`account.move._create_cogs_lines`) | Token sentinel `object()` infalsificable por RPC que evita que `_check_balanced()` intercepte la creación interna de líneas COGS sobre un asiento recién publicado antes de que `_create_cogs_lines()` calcule sus pares alternos. |

### 4.3 Campos descartados/retirados (explícitamente excluidos del esquema — D29, D30)

- **No existen en el esquema nuevo:** `res.company.alt_diff_tolerance` (reemplazado por `alt_currency_id.rounding`), `account.move.alt_residual` (ver §4.1 y §9.1 para de dónde leen D22 y D25), `stock.move.alt_rate`, `product.avg_cost_alt`, los 4 campos eliminados de `account.full.reconcile`, y `account.change.lock.date.alt_open_diff_ids` (reemplazado por SQL `COUNT/SUM` + acción de ventana con dominio).
- **Campos heredados a retirar de `currency_account` (F3b):** `x_cost_currency_*` en `addons/currency/currency_account/models/res_currency.py:58-86, 279-301`, `product_template.py:27-90`, y `base.py:14`.
- **Campos existentes en otros submódulos (no reutilizados como núcleo):**
  - `addons/private/pr_payments/models/res_company.py:7-11` (`pr_payment_equiv_currency_id`) y `account_payment.py:8-12` (`ref_currency_id`): descartados (D12).
  - `addons/private/pskloud_migration/models/res_config_settings.py:39-44` (`pskloud_foreign_currency_id`, vía `ir.config_parameter`): módulo de migración.
  - `addons/portal-seller/portal_seller_core/models/res_company.py:9-13` (`portal_seller_alt_currency_id`): portal de vendedores; su convivencia se valida en F6.
- **Fuente de tasas oficial:** `addons/currency/res_currency_rate_provider_BCV` + `addons/currency/currency_rate_update` (`name <= date`, D26) + `addons/currency/currency_rate_update_enterprise` (ya fusionado en `currency` HEAD `3d3aa6c`, deshabilita `currency_rate_live` en Enterprise).

---

## 5. Valoración alterna de inventario (`currency_alt_stock`)

En Odoo 20 la valoración oficial en moneda compañía pasa por `VALUATION_DICT`, `_get_value_data`, `_set_value`, `_get_fifo_value`/`_get_fifo_stack`, `_run_avco`, `_update_standard_price` y `_update_accounting_entries` *(firmas de core a confirmar contra Odoo 20 HEAD en F3a; ver §10.3)*. El diseño extiende este contrato de forma síncrona sin duplicar la lógica:

1. **`VALUATION_DICT`** incorpora la llave `value_alt` (default `0.0`). Cada fuente la calcula:
   - **Factura (`_get_value_from_account_move` / `_get_value_from_bill`)**: se expone `_get_value_alt_from_bill(aml)` (reutilizable por `import_logistics_alt`). Si `aml.currency_id == alt_currency`, usa el subtotal neto en moneda de la factura; si no, `value / alt_rate(factura)`.
   - **Cotización / OC (`_get_value_from_quotation`)**: si la OC está en moneda alterna, usa el precio unitario neto (aplicando descuento, impuestos incluidos si aplica y conversión de UdM, igual que core) × cantidad; si no, `value / alt_rate(fecha del movimiento)`.
   - **Devoluciones**: conserva signo según dirección: `+abs(origin.value_alt) × qty / origin_qty` en entrada, `−abs(origin.value_alt) × qty / origin_qty` en salida.
   - **Compañía previa (intercompañía)**: copia `−Σ value_alt` proporcional **solo si `origin_company.alt_currency_id == dest_company.alt_currency_id`**; si difieren, convierte `value` a la tasa de la compañía destino en la fecha del movimiento.
   - **Precio estándar**: `standard_price_alt × qty` (con signo). Si el usuario modifica `standard_price_alt` manualmente sobre un producto en costo estándar con `qty_available > 0`, exige `company.alt_fx_journal_id` configurado (si falta, `UserError`) y registra un asiento de revaluación solo alterno en `company.alt_fx_journal_id` (`±qty_available × Δstandard_price_alt`, cuenta de valoración vs contrapartida de ajuste, `alt_source = alt_only`).
   - **Extra / costos en destino**: suma `additional_landed_cost_alt` desde `stock.valuation.adjustment.lines`.
   - **Manual**: cuando el usuario corrige `value` a mano, `value_alt = value / alt_rate(move.date)` salvo que informe `value_alt` explícitamente.
2. **`_get_value_data`**: acumula `value_alt` en paralelo a `value`.
3. **`_set_value`, `remaining_value_alt`, `total_value_alt` y replay síncrono (`recompute_date`)**:
   - Entrantes: `value_alt = _get_value_data()['value_alt']`; en FIFO inicializa `remaining_value_alt = value_alt`.
   - Salientes FIFO: `value_alt = −_get_fifo_value_alt(qty)`, decrementando `remaining_value_alt` en cada capa entrante proporcionalmente y absorbiendo cualquier residuo de redondeo (`±0,01`) al llegar `remaining_qty == 0` de una capa; `total_value_alt` suma `remaining_value_alt` de las capas con `remaining_qty > 0` y `standard_price_alt = total_value_alt / qty` cuando `qty > 0`.
   - Salientes AVCO: `value_alt = −standard_price_alt × move_qty`; `total_value_alt = qty_available × standard_price_alt` (evitando reescribir `remaining_value_alt` históricos en cada nueva entrada).
   - **Reglas de corrección AVCO obligatorias** (usando `move_qty = move._get_valued_qty()`):
     - Inicializar `qty` y `std_alt` con el acumulado inmediatamente anterior a `recompute_date`.
     - Si `move_qty == 0` (ajuste puro de valor / costo en destino): suma `move.value_alt` sin dividir por `move_qty`; actualiza `std_alt = (qty * std_alt + move.value_alt) / qty` solo si `qty > 0`.
     - Si `move.is_in` y `qty <= 0`: **no** mezcla el stock negativo en el promedio; fija `std_alt = move.value_alt / move_qty` (si `move_qty > 0`), y registra el ajuste de cierre (`min(move_qty, abs(qty)) × (std_alt_nuevo − std_alt_anterior)`) en COGS/inventario al recuperar stock negativo (espejando el catch-up nativo de Odoo). Solo promedia `(qty * std_alt + move.value_alt) / (qty + move_qty)` cuando `qty > 0`.
     - Si `move.is_out` es devolución a proveedor (`origin_returned_move_id`): preserva su `value_alt` proporcional del origen (no sobrescribe con `-std_alt * move_qty`).
   - **Protección de fechas de cierre contable (`_get_user_fiscal_lock_date`):** Un replay retroactivo nunca muta `balance_alt` en asientos con `date <= lock_date`. Cualquier delta acumulado previo al cierre se registra con fecha posterior al cierre: si `Δbalance != 0`, en el asiento de ajuste de inventario nativo de Odoo; si `Δbalance == 0` y `Δvalue_alt != 0`, exige `company.alt_fx_journal_id` configurado (si falta, `UserError`) y registra un asiento `alt_only` en `company.alt_fx_journal_id` (cuenta de valoración de inventario vs COGS/contrapartida de categoría, `alt_source = alt_only`).

### 5.1 Ejemplo de referencia (test obligatorio)

Tasas: día 1 = `100`, día 2 = `200`, día 3 = `300` Bs/USD.

- Día 1: compra 10 u a 10 USD → `value` 10.000 Bs, `value_alt` 100 USD.
- Día 2: compra 10 u a 10 USD → `value` 20.000 Bs, `value_alt` 100 USD. AVCO: `1.500 Bs/u` y `10 USD/u`.
- Día 3: venta 10 u a 15 USD (45.000 Bs).
- **Esperado AVCO:** COGS 15.000 Bs y 100 USD; margen alterno 50 USD (`≈ 33,33 %`). Stock final (`total_value_alt`): 15.000 Bs / 100 USD.
- **Esperado FIFO:** COGS 10.000 Bs y 100 USD; stock final (`remaining_value_alt` / `total_value_alt`): 20.000 Bs / 100 USD.
- **Control negativo:** `15.000 / 300 = 50 USD` es lo que daría convertir a tasa del día; el test debe fallar si aparece.

### 5.2 Retiros y autoconsumo

En `addons/l10n_ve/l10n_ve_reports_stock_base/models/stock_warehouse.py:9-22` ya existen `l10n_ve_location_retiros_id` y `l10n_ve_location_autoconsumos_id` en `stock.warehouse`. Para que Odoo 20 valore estas salidas nativamente (`move.is_out == True`, verificado en `import-addons/import_logistics/models/stock_move.py:158`), las ubicaciones de retiro y autoconsumo deben configurarse con `usage = 'inventory'`. `l10n_ve_reports_stock_base` las clasifica en columnas separadas (§9.2).

### 5.3 Costos en destino (`currency_alt_stock_landed_costs`)

- Agrega `price_unit_alt` y `additional_landed_cost_alt` (§4.1).
- `_get_value_from_extra` suma `additional_landed_cost_alt` a `value_alt`; en un movimiento entrante FIFO parcialmente consumido, `remaining_value_alt` incrementa únicamente por `additional_landed_cost_alt × (remaining_qty / move_qty)` (igual que core `remaining_value`). `_get_value_from_std_price` descuenta costos ya aplicados también en moneda alterna.
- En el asiento contable del costo en destino, `_compute_line_alt_amount()` escala `±additional_landed_cost_alt` con la **misma proporción de capitalización que Odoo core** (`remaining_qty / move_qty` para la porción aún en stock en FIFO/AVCO), asignando `alt_source = stock`.

### 5.4 Líneas contables de inventario y COGS

- **Propagación directa (sin hook en `account.move.line.write(balance)`):** `currency_alt_stock` sobrescribe `stock.move._get_account_move_line_vals` y `stock.move._update_accounting_entries` directamente (D27), actualizando ambas patas (`balance_alt`) cuando `value_alt` difiere del `balance_alt` ya contabilizado — incluso si el delta en Bs fue `0` (respetando `lock_date` según §5 paso 3).
- **Hook extensible en §6.2:** `currency_alt_stock` implementa `_compute_line_alt_amount()` para:
  - Líneas de asiento de stock (`stock_move_id`): `±(value_alt − alterno ya contabilizado en factura para esa cuenta)`, `alt_source = stock`.
  - Líneas COGS en facturas de cliente (`display_type == 'cogs'`): `±value_alt` proporcional a la cantidad facturada (o `standard_price_alt × qty` si la factura se publica antes de la entrega), `alt_source = stock`.
  - Líneas de diferencia de precio (costo estándar): `subtotal_alt − standard_price_alt × qty`, `alt_source = stock`.
  - Líneas de costos en destino: `±additional_landed_cost_alt × ratio_capitalización`, `alt_source = stock`.

### 5.5 Vista de producto, listas de precios aditivas (`currency_alt_stock`) y margen aditivo (`currency_alt_sale`) — D24

- **Vista de producto (en `currency_alt_stock`):** Muestra los 3 costos de D2 (`Costo contable (Bs)`, `Costo (<alt>)` = `standard_price_alt`, y `Costo de reposición del día` = `replacement_cost_today`) junto al valor total en inventario (`total_value_alt`).
- **Listas de precios (en `currency_alt_stock`, estrictamente aditivo):** Agrega `('standard_price_alt', 'Costo (moneda alterna)')` a `product.pricelist.item.base` **sin modificar la lógica nativa** de `list_price` ni `standard_price`. Si la moneda de la lista coincide con `alt_currency_id`, usa `standard_price_alt` directamente; en otra moneda, convierte `standard_price_alt` a la tasa de la fecha de cotización.
- **Margen comercial (`currency_alt_sale`, `auto_install`, estrictamente aditivo):** No sobrescribe `sale.order.line.purchase_price` ni `margin` nativos en Bs; mantiene `purchase_price_alt` (convirtiendo `standard_price_alt` de `product_id.uom_id` a `line.product_uom_id`, actualizado con `value_alt` real al validar entrega), `margin_alt` (usando tasa de `order.date_order` cuando `order.currency_id != alt_currency_id`) y `margin_percent_alt` (§4.1).

### 5.6 Puente opcional `import_logistics_alt` (Opcional A — D30)

`import-addons/import_logistics` gestiona importaciones en 3 pasos (tránsito → aduana/puerto → almacén), repartiendo la factura tardía entre los movimientos entrantes hermanos del paso 3 (`import-addons/import_logistics/models/stock_move.py:104-182`). Si SYAC confirma el uso de `import_logistics`, el puente `auto_install` en `import-addons`:

- Extiende `_get_value_from_quotation` (`L104-122`): calcula `value_alt` usando `po_price_unit_alt * self._get_cost_ratio(qty)` (`L110-111`, donde `po_price_unit_alt` es el precio unitario de la línea de importación en moneda alterna, no un campo nuevo).
- Extiende `_get_value_from_account_move` (`L124-182`, resta de salidas en `L158-159`): acumula `value_alt` llamando a `self._get_value_alt_from_bill(aml)` de `currency_alt_stock` y lo escala con los mismos factores proporcionales.

---

## 6. Contabilidad alterna (`currency_alt_account`)

### 6.1 Tasa del asiento

```python
def _alt_rate_date(move):
    if move.is_invoice(include_receipts=True):
        return move.invoice_date or move.date  # D15
    return move.date

def _compute_alt_rate(move):
    company = move.company_id
    if not company.alt_currency_id:
        return 0.0  # No-op estricto cuando la compañía no tiene moneda alterna (D29)
    # _resolve_alt_rate_origin() valida move_type == 'entry', mismo company_id y origen distinto de self (§4.2)
    origin = move._resolve_alt_rate_origin()
    if origin:
        return origin.alt_rate or move._get_company_per_alt_rate(_alt_rate_date(origin))  # D29
    if move.reversed_entry_id:
        origin = move.reversed_entry_id
        return origin.alt_rate or move._get_company_per_alt_rate(_alt_rate_date(origin))  # D6
    if move.tax_cash_basis_origin_move_id:
        origin = move.tax_cash_basis_origin_move_id
        return origin.alt_rate or move._get_company_per_alt_rate(_alt_rate_date(origin))  # D28
    # Lanza UserError SOLO cuando company.alt_currency_id está configurado y no existe tasa en
    # res.currency.rate para (alt_currency_id, company_id in (company.root_id.id, False)) (D29)
    return move._get_company_per_alt_rate(_alt_rate_date(move))
```

### 6.2 Algoritmo determinista por asiento (D27)

*(Pseudocódigo conductual; los símbolos de extensión soportados para F2 y F3a se fijan en la tabla de contratos de §6.4).*

Se ejecuta a **nivel de asiento** en la transición `draft → posted` (antes de `_hash_moves()` y `_reconcile_plan()`), en `_create_cogs_lines()`, sincrónicamente al salir de `_check_balanced()` cuando un asiento ya publicado muta sus líneas (p.ej. extracto OCA `edit`), y se valida al cierre en `_post()` y `cr.precommit` (nunca por `write()` individual), únicamente cuando `move.company_id.alt_currency_id` está configurado:

```python
# Limpieza antes de recalcular (en publicación o en ediciones no hasheadas vía _check_balanced):
# En asientos fuera de company.alt_fx_journal_id, eliminar líneas fallback previas
# (display_type == 'alt_rounding', balance == 0 y alt_source == 'alt_only').
# Líneas no contables (display_type in ('line_section', 'line_subsection', 'line_note')):
# balance_alt = debit_alt = credit_alt = 0.0, alt_source = False (excluidas del algoritmo).

stock_amounts = accountable_lines._compute_lines_alt_amounts()  # por defecto delega a _compute_line_alt_amount()

# Orden único de precedencia sobre líneas contables (D27):
for line in accountable_lines:
    if line.sudo().alt_manual:
        src = "manual"                                   # respeta balance_alt digitado
    elif line.alt_source == "alt_only" and move.journal_id == company.alt_fx_journal_id:
        src = "alt_only"                                 # respeta balance_alt solo en diario alt_fx_journal_id
    elif (stock_alt := stock_amounts.get(line.id)) is not None:
        alt = alt_currency.round(stock_alt); src = "stock"  # hook implementado por currency_alt_stock
    elif (
        move.reversed_entry_id
        and line.alt_origin_line_id
        and line.alt_origin_line_id.alt_source           # protege reversos de asientos previos a activar alt_currency_id
        and company_currency.is_zero(line.balance + line.alt_origin_line_id.balance)
        and (
            (
                line.currency_id == line.alt_origin_line_id.currency_id
                and line.currency_id.is_zero(line.amount_currency + line.alt_origin_line_id.amount_currency)
            )
            or line.currency_id == company_currency      # NC fiscal en Bs sobre factura extranjera (l10n_ve_seniat)
        )
    ):
        alt = -line.alt_origin_line_id.balance_alt; src = "reversal"
    elif (
        (
            move.env.context.get("alt_creating_exchange_move") is _ALT_CREATING_EXCHANGE_MOVE_TOKEN
            and move.move_type == "entry"
            and not move.tax_cash_basis_origin_move_id
            and not move.reversed_entry_id
        )
        or line._is_alt_fx_line()
    ):
        alt = 0.0; src = "fx"                            # siempre 0.0 inicial (exchange_move core o FX OCA)
    elif line.currency_id == alt_currency:
        alt = line.amount_currency; src = "amount_currency"
    else:
        alt = alt_currency.round(line.balance / move.alt_rate); src = "converted"

delta = alt_currency.round(-sum(alt))
if not alt_currency.is_zero(delta):
    if any(l.sudo().alt_manual for l in accountable_lines):
        raise ValidationError(...)                       # nunca parchear errores manuales en FX
    if fx_lines_en_mismo_asiento:                        # p.ej. línea FX de extracto OCA (sin tope rounding_cap)
        target_fx = max(fx_lines_en_mismo_asiento, key=lambda l: (abs(l.balance), l.id))
        target_fx.alt += delta
    else:
        converted_eligible = [
            l for l in accountable_lines
            if l.src == "converted" and not l.tax_line_id
        ]
        rounding_cap = max(2, len(converted_eligible)) * alt_currency.rounding
        # Filtrar por balance != 0 y no inversión de signo dentro de cada nivel (Tier 1 -> Tier 2 -> Tier 3)
        # con desempate determinista (abs(line.balance), line.id):
        target = select_eligible_rounding_target(
            converted_eligible, delta, alt_currency, company_currency
        )  # Tier 1: payment_term; Tier 2: _is_automatic_balancing_line(); Tier 3: resto converted_eligible
        if target and abs(delta) <= rounding_cap:
            target.alt += delta                          # conserva alt_source = 'converted'
        elif allow_rounding_line:
            # Solo cuando el asiento es mutable (draft -> posted o no hasheado en _check_balanced;
            # nunca en cr.precommit, en asientos con inalterable_hash ni en alt_fx_journal_id);
            # cuenta FX según signo: delta > 0 -> expense_currency_exchange_account_id,
            # delta < 0 -> income_currency_exchange_account_id
            append_alt_rounding_line(move, delta)        # display_type='alt_rounding', balance=0, balance_alt=delta, alt_source='alt_only'
        else:
            raise ValidationError(...)
```

**Invariantes verificados al publicar y en `cr.precommit`:**
- Verificación Python+SQL (`_get_unbalanced_alt_moves`, mismo patrón que `_get_unbalanced_moves`): `ROUND(SUM(balance_alt)::numeric, dp) = 0` por asiento publicado (incluso en importaciones con `check_move_validity=False`).
- Signo (verificado en `_post()` y en `cr.precommit` por SQL): `sign(balance_alt) ∈ {0, sign(balance)}`, excepto líneas `fx`, `alt_only`, `manual`, `stock` (diferencias de precio estándar y ajustes tardíos de inventario en F3a, §5.4), líneas `amount_currency` con `balance == 0`, y líneas `reversal` cuyo `alt_origin_line_id` raíz (caminando reversos encadenados vía CTE recursivo acotado) pertenezca a esas categorías exentas; además se rechazan líneas contables con `alt_source IS NULL` en asientos publicados con `alt_rate != 0`.
- Nunca se muta una línea `amount_currency`, `stock`, `tax_line_id` ni `alt_manual` para absorber redondeo.
- La línea fallback de redondeo usa `display_type = 'alt_rounding'` (con `ondelete={'alt_rounding': 'set rounding'}`, excluida de `invoice_line_ids`, PDFs, EDI, `_recompute_cash_rounding_lines` y `_sync_tax_lines`), y `l10n_ve_diary_book_mixin` ignora líneas con `balance == 0` (además de excluir `alt_fx_journal_id`), manteniendo limpio el Libro Diario legal en Bs.

### 6.3 Casos especiales verificados contra HEAD del codebase

- **IGTF (`addons/l10n_ve/l10n_ve_igtf/models/account_move.py`)**: `_compute_needed_terms` (`L357-373`, aplica cuando `len(needed_terms) == 1`) ajusta solo `amount_currency` de la cuota, y `L504-508` convierte el IGTF a Bs con `_convert(move.date)`. En facturas en moneda alterna, todas las líneas salen de `amount_currency`; el test verifica `Σ amount_currency == 0` (y en un caso multi-cuota que difiera entra la línea explícita `alt_rounding`/`alt_only` al publicar, sin violar Principio 6 ni contaminar `invoice_line_ids`).
- **NC fiscales en Bs sobre facturas USD (`addons/l10n_ve/l10n_ve_seniat/models/account_move_refund_currency.py:26-191`)**: En diarios fiscales venezolanos, `action_post()` convierte `out_refund` de una factura USD a moneda compañía Bs. Gracias a `reversed_entry_id` (D6, D26) y `alt_origin_line_id` (D27), la NC hereda la tasa alterna exacta de la factura original y cierra el 100 % en USD al conciliar.
- **Tasa manual por línea (`addons/currency/currency_account/models/account_move_line.py:114-133`)**: altera `balance` (Bs), no `amount_currency`; sin efecto en el monto alterno de facturas en moneda alterna.
- **POS (`addons/currency/currency_pos/models/pos_session.py:474-529`)**: `_oca_book_bank_difference` (`L474-529`) asigna `currency_id = self.currency_id` (usa `amount_currency` en sesiones en moneda alterna y `converted` en sesiones en Bs).
- **Extracto bancario OCA (`addons/third-party-addons/account_reconcile_oca/models/account_bank_statement_line.py:771-884, 918-938, 1321-1362`)**: `_reconcile_move_line_vals` (`L918-938`) no persiste `is_exchange_counterpart` y deja `currency_id = line_currency_id, amount_currency = 0`; en modo `keep` (`L815-825`) crea un asiento bancario separado con `statement_line_id = False`, y en modo `edit` (`L771-814`) muta líneas de un asiento ya publicado dentro de `with move._check_balanced(container):` (incluyendo un `write()` interno antes de crear reemplazos) y llama inmediatamente a `reconcile()`. Por ello `_is_alt_fx_line()` evalúa `bool(account_id)` + `statement_line_id or journal_id.type in ('bank', 'cash', 'credit')` + cuenta FX + `currency_id != company_currency` + `amount_currency == 0` + `balance != 0`, y `_check_balanced()` (protegido contra recursión anidada) recalcula sincrónicamente en el marco más externo antes de `reconcile()`.

### 6.4 Contratos fijados en F1 para F2 y F3a (Fuente Única de Verdad)

Esta sección fija la interfaz pública entre **F1 (`currency_alt_account` núcleo)**, **F2 (conciliación)** y **F3a (`currency_alt_stock`)**, permitiendo ejecutar `F2 ∥ F3a` en paralelo sin duplicar las definiciones completas de §4.1 ni los flujos detallados de §7.2 (especificación y plan de implementación F1 en [F1_DESIGN.md](F1_DESIGN.md)).

#### A. Propiedad de esquema por fase (referencia a §4.1 y §4.2)

- **Congelado en F1 (`currency_alt_account` núcleo):**
  - `res.company`: `alt_currency_id`, `alt_fx_journal_id` (bloqueo de `type`/`company_id` en `account.journal`).
  - `res.config.settings`: `alt_currency_id`, `alt_fx_journal_id`.
  - `account.move`: `alt_currency_id` (`store=False`, reutilizado por F2), `alt_rate` (`copy=False`), `alt_rate_origin_move_id` (`ondelete='set null', copy=False, index='btree_not_null'`).
  - `account.move.line`: `display_type` (`selection_add=[('alt_rounding', ...)]`, `ondelete={'alt_rounding': 'set rounding'}`), `alt_currency_id` (`store=False`), `balance_alt` (`default=0.0, copy=False`), `debit_alt` / `credit_alt` (`compute='_compute_debit_credit_alt', readonly=True, default=0.0, copy=False`), `alt_source` (`readonly=True, copy=False`, 7 valores cerrados v1: `manual`, `alt_only`, `stock`, `reversal`, `fx`, `amount_currency`, `converted`), `alt_manual` (`default=False, copy=False, groups='account.group_account_manager'`), `alt_origin_line_id` (`ondelete='set null', readonly=True, copy=False, index='btree_not_null'`).
  - Claves de contexto documentadas en §4.2: `alt_rate_from_move_id`, `alt_creating_exchange_move`, `alt_internal_write`, `alt_reversing_moves`, `alt_skip_check_balanced_recompute`.
- **Diferido a F2 (fuera de F1, sobre `currency_alt_account`):** `account.move.{alt_open_diff_count, alt_open_diff_amount}`, `account.partial.reconcile.{alt_currency_id, alt_diff, alt_diff_state, alt_move_id}` (con índice parcial D31), y `account.change.lock.date.{alt_currency_id, alt_open_diff_count, alt_open_diff_amount}`.

#### B. Métodos y hooks soportados para F2 y F3a

| Modelo | Firma del método / hook | Precondiciones y garantías de F1 | Consumidores |
|---|---|---|---|
| `res.company` | `_get_alt_rate(self, rate_date, move=None) -> float` | `self.ensure_one()`. Resuelve `comp_raw / alt_raw` usando `res.currency._get_rates(self, rate_date)` (`name <= date`, `self.root_id`); lanza `UserError` si no existe tasa en `res.currency.rate` (`alt_rate_date is None` o `<= 0`) y emite `_logger.warning` si `alt_rate_date > rate_date`. `account.move._get_company_per_alt_rate(rate_date)` delega directamente aquí. | **F1**, **F2**, **F3a/F3b** (`stock.move`, `stock.landed.cost`, `sale.order.line` sin requerir `account.move`). |
| `account.move.line` | `_compute_lines_alt_amounts(self) -> dict[int, float]` | Hook por lote invocado una vez sobre `accountable_lines` (en `_compute_move_alt_amounts`) y una vez sobre `cogs_lines` (en `_create_cogs_lines`), **después** de fijar `move.alt_rate`. Su implementación base en F1 delega línea a línea a `_compute_line_alt_amount()`. Para toda clave presente con valor no `None`, F1 aplica `alt_currency.round(...)` y asigna `alt_source = 'stock'`. | **F3a** (`currency_alt_stock`), **F3b** (`currency_alt_stock_landed_costs`) — sobrescribir por lote vía `super()` evitando N+1. |
| `account.move.line` | `_compute_line_alt_amount(self) -> float \| None` | `self.ensure_one()`. Hook por línea invocado por la implementación base de `_compute_lines_alt_amounts()`. Base en F1 retorna `None`. | **F3a/F3b** o extensiones simples por línea. |
| `account.move.line` | `_is_alt_fx_line(self) -> bool` | `self.ensure_one()`. Detecta líneas FX de extracto bancario (`bool(account_id)`, `statement_line_id` o `journal_id.type in ('bank', 'cash', 'credit')`, cuenta FX de la compañía, `currency_id != company_currency`, `amount_currency == 0`, `balance != 0`). Extensible vía `super()`. | **F1/F2/F6** (OCA `edit`/`keep`, extensiones bancarias). |
| `account.move` | `_write_alt_amounts(self, line_vals_by_id: dict[int, dict]) -> None` | Intermediario único de escritura interna sobre líneas de `self` (claves permitidas por línea: `{"balance_alt", "alt_source"}`; verifica pertenencia a `self.line_ids`; redondea `balance_alt` con `alt_currency.round`). Ejecuta con token sentinel `_ALT_INTERNAL_WRITE_TOKEN` (infalsificable vía RPC) + `skip_invoice_sync=True, check_move_validity=False, skip_account_move_synchronization=True`; `@api.depends` deriva `debit_alt`/`credit_alt` y `account.move.line.write()` encola `cr.precommit`. Compatible con asientos publicados y `restrict_mode_hash_table=True`. | **F1**, **F2** (`set_fx_move_alt_balance` sobre `exchange_move`), **F3a** (`stock.move._update_accounting_entries`). |
| `account.move` | `_create_alt_only_move(self, vals)` y `_with_alt_exchange_move_context(self, records)` | Helpers privados `@api.model` en `account.move` (no invocables vía RPC) que inyectan los tokens sentinel `_ALT_INTERNAL_WRITE_TOKEN` / `_ALT_CREATING_EXCHANGE_MOVE_TOKEN`. `_create_alt_only_move(vals)` valida `move_type == 'entry'` y `state == 'draft'`, resuelve la compañía destino (`vals["company_id"]`, o `journal.company_id`, o `self.env.company`), lanza `UserError` si `not company.alt_currency_id`, `not company.alt_fx_journal_id` o `journal != company.alt_fx_journal_id`, y fuerza `move_type='entry', state='draft'` (sobrescribiendo cualquier `default_move_type`/`default_state` de contexto) al crear un asiento en **borrador** (`balance=0, amount_currency=0, currency_id=company.currency_id, balance_alt=±monto, alt_source='alt_only'`); el llamador lo publica por separado y cualquier `delta != 0` en `alt_fx_journal_id` lanza `ValidationError` (`allow_rounding_line=False`). En F2, `_create_exchange_difference_moves` invoca `scoped_self = self.env["account.move"]._with_alt_exchange_move_context(self)` y delega `super(AccountMoveLine, scoped_self)._create_exchange_difference_moves(...)`. | **F2**, **F3a**. |
| `account.move` | `_post(self, soft=True)`, `write({'state': 'posted'})` y `_create_cogs_lines()` | Al ejecutarse `to_post.write({'state': 'posted'})` dentro de `_post()`, F1 adquiere `SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR KEY SHARE` (compatible con `REPEATABLE READ` de Odoo 20, sin bloqueo entre publicaciones concurrentes ni actualizaciones no relacionadas de `res_company`, y con `SerializationFailure` automático frente a `FOR UPDATE` en `res.company.write()`), sella `alt_rate`, `balance_alt` y cualquier `alt_rounding` (solo fuera de `alt_fx_journal_id`) **antes** de `_hash_moves()` y **antes** de `_reconcile_plan()`. `_create_cogs_lines()` corre bajo `_ALT_SKIP_CHECK_BALANCED_TOKEN` y calcula pares COGS vía `_compute_lines_alt_amounts()`. `_post()` y `cr.precommit` validan `_check_alt_balanced()` (balance + signo). | **F2** (`_reconcile_plan` / `partial.create()` leen `balance_alt` ya finalizados), **F3a**. |
| `account.move` | `_reverse_moves(self, default_values_list=None, cancel=False)` | Pasa `cancel=cancel` intacto a `super()` bajo token sentinel `_ALT_REVERSING_MOVES_TOKEN` (nunca `alt_internal_write`, para que `draft → posted` siga ejecutando `alt_rate` y la guarda de `alt_fx_journal_id`; `_prepare_external_alt_vals` exime la creación de líneas `alt_source='alt_only'` en `alt_fx_journal_id` bajo `_ALT_REVERSING_MOVES_TOKEN`). Re-vincula líneas dinámicas (`tax`/`payment_term`) en borrador tras `super()` y en la transición `draft → posted` si `cancel=True`. | **F2** (`reverse_alt_only_move` en `partial.unlink()`, guardas en `button_draft`/`unlink`/`_reverse_moves`). |
| `account.move` | `_check_balanced(self, container)` | Protegido contra recursión anidada (`_disable_recursion`); solo el marco más externo recalcula sincrónicamente asientos ya publicados cuyas líneas mutaron fuera de `_ALT_INTERNAL_WRITE_TOKEN` y `_ALT_SKIP_CHECK_BALANCED_TOKEN` (`allow_rounding_line = not move.inalterable_hash and move.journal_id != move.company_id.alt_fx_journal_id`). | **F2/F6** (OCA `_reconcile_bank_line_edit` antes de `reconcile()`). |

#### C. Frontera de extensión de F2 en `account.partial.reconcile` (resumen contractual de §7.1–§7.3)

F1 no crea columnas ni overrides en `account.partial.reconcile`. En Fase F2 (sobre `currency_alt_account` + `l10n_ve_withholding`), F2 implementa §7.1–§7.3 apoyándose en los contratos de §6.4 B:
1.  **Campos en `account.partial.reconcile` (§4.1):** `alt_currency_id`, `alt_diff`, `alt_diff_state`, `alt_move_id` e índice parcial D31.
2.  **Overrides acoplados en `account.partial.reconcile.{create, write, unlink}` (§7.2):** `create` calcula `alt_diff` y `alt_diff_state` (`none` / `open`); `write({'exchange_move_id': ...})` invoca `exchange_move._write_alt_amounts(...)` con `alt_source='fx'`; `unlink` revierte `alt_move_id` vía `_reverse_moves(..., cancel=True)` antes de `super().unlink()`.
3.  **Overrides de conciliación y UI (§7.1–§7.3):** `_create_exchange_difference_moves` delega sobre `self.env["account.move"]._with_alt_exchange_move_context(self)`; `_prepare_move_line_residual_amounts` aplica D9/D26; `action_create_alt_fx_entry` crea `alt_only` vía `account.move._create_alt_only_move(...)`; `account.move.{button_draft, unlink, _reverse_moves}` protegen `partial.alt_move_id`; vistas banner factura Bs, lista de diferencias y aviso `account.change.lock.date` (D22, D31); retenciones en `l10n_ve_withholding` pasan `alt_rate_from_move_id` (D10).

---

## 7. Conciliación

### 7.1 Tasa consistente asimétrica (D9, D26)

Override activo **solo cuando `company.alt_currency_id` está configurado**, acotado explícitamente mediante `reversed_entry_id` y `move_type` (evitando corromper `factura USD × NC/asiento Bs independiente` y soportando NC fiscales en Bs de `l10n_ve_seniat`):

```python
# Dentro del override de _prepare_move_line_residual_amounts (firma core verificada @ 7d8d985d0, §10.3):
def get_odoo_rate(aml, other_aml, currency):
    if forced_rate:
        return forced_rate
    if (
        other_aml
        and aml.currency_id == aml.company_currency_id
        and other_aml.currency_id == currency
        and currency != aml.company_currency_id
        and not is_payment(aml)
    ):
        # Caso A: NC fiscal en Bs revirtiendo una factura extranjera (l10n_ve_seniat)
        is_fiscal_bs_refund_of_other = aml.move_id.reversed_entry_id == other_aml.move_id
        # Caso B: Factura de cliente o proveedor en Bs conciliada contra NC o asiento manual extranjero (no reverso)
        is_bs_invoice_settled_by_foreign = (
            aml.move_id.move_type in ("out_invoice", "in_invoice")
            and other_aml.move_id.reversed_entry_id != aml.move_id
        )
        if is_fiscal_bs_refund_of_other or is_bs_invoice_settled_by_foreign:
            rate = get_accounting_rate(other_aml, currency)
            if rate:
                return rate
    return comportamiento_core(aml, other_aml, currency)
```

*(Al modificar el diferencial legal en Bs en esos casos, requiere validación contable antes de F2).*

### 7.2 Hook acoplado en `account.partial.reconcile` y cierre de período (D22, D23, D31)

**Definición explícita de `matched_alt_amount(aml, partial, is_debit)`:**
- Si `aml.currency_id == alt_currency`: `partial.debit_amount_currency` (si `is_debit`) o `-partial.credit_amount_currency` (si crédito).
- Si `aml.currency_id` es tercera moneda (`!= company_currency` y `!= alt_currency`): `aml.balance_alt * (matched_cur / abs(aml.amount_currency))`, absorbiendo el residuo de redondeo cuando el último parcial cierra `aml.amount_residual_currency == 0`.
- Si `aml.currency_id == company_currency` (Bs): `aml.balance_alt * (partial.amount / abs(aml.balance))`, absorbiendo el residuo de redondeo cuando el último parcial cierra `aml.amount_residual == 0`.

**Flujo acoplado de Parcial #1 + `exchange_move_id` + Parcial #2** (verificado en `addons/portal-seller/portal_seller_payment/models/portal_payment_report.py:938-951`):

```python
# 0. En _create_exchange_difference_moves():
#    Ejecutar super() sobre self.env["account.move"]._with_alt_exchange_move_context(self)
#    (token sentinel _ALT_CREATING_EXCHANGE_MOVE_TOKEN) para que exchange_move._post()
#    inicialice sus líneas con alt_source = 'fx' y balance_alt = 0.0 (nunca 'converted').

# 1. En account.partial.reconcile.create() (no-op si not company.alt_currency_id):
if partial.debit_move_id.alt_source == "fx" or partial.credit_move_id.alt_source == "fx":
    # Parcial #2 contra el asiento de diferencial core: contabilizada junto a Parcial #1
    partial.alt_diff = 0.0
    partial.alt_diff_state = "none"
else:
    S = matched_alt_amount(partial.debit_move_id, partial, True) \
        + matched_alt_amount(partial.credit_move_id, partial, False)
    partial.alt_diff = S
    partial.alt_diff_state = "none" if alt_currency.is_zero(S) else "open"  # SIN asiento automático (D22)

# 2. En account.partial.reconcile.write(vals):
#    Cuando core o portal-seller vincula exchange_move_id en Parcial #1 después de create():
if "exchange_move_id" in vals and partial.company_id.alt_currency_id and partial.exchange_move_id:
    exch = partial.exchange_move_id
    # Buscar Parcial #2 creada entre exch y la línea de mayor |balance| de Parcial #1;
    # cuando p1 + p2 cierran amount_residual == 0, combined_matched_alt usa
    # aml.balance_alt - sum(parciales previas fuera de {p1, p2}) para no absorber doble redondeo.
    p2 = find_linked_exchange_partial(partial, exch)
    S_total = combined_matched_alt(partial, p2)  # suma matched combinada de Parcial #1 + Parcial #2
    # Escribir ±S_total y recalcular debit_alt/credit_alt en exch (bypass atómico en misma tx)
    set_fx_move_alt_balance(exch, S_total)       # línea conciliada = -S_total, cuenta FX = +S_total, src = 'fx'
    partial.alt_diff = S_total
    partial.alt_diff_state = "none"

# 3. En account.partial.reconcile.unlink():
#    Ejecutar ANTES de super().unlink():
for partial in self.filtered("alt_move_id"):
    if partial.alt_move_id.state == "draft":
        partial.alt_move_id.unlink()
    elif partial.alt_move_id.state == "posted" and not partial.alt_move_id.reversal_move_ids:
        # Reverso explícito negando balance_alt por account_id, con fecha >= lock_date + 1 día
        reverse_alt_only_move(partial.alt_move_id)
return super().unlink()
#    Bloquear cancelación, borrado o reverso manual directo (_reverse_moves / button_draft / unlink)
#    de un partial.alt_move_id publicado fuera de partial.unlink() (el usuario debe desconciliar
#    para revertirlo, preservando la inmutabilidad histórica de los reportes D31).
```

**Acciones explícitas del usuario (banner en vista formulario de facturas/notas en Bs alimentado por `alt_open_diff_count`/`alt_open_diff_amount` + vista filtrable de diferencias):**
- **Crear asiento solo alterno (`action_create_alt_fx_entry`):**
  - Verifica permiso server-side `env.user.has_group('account.group_account_manager')` (además de `groups=` en XML) y `company.alt_fx_journal_id` configurado (si no, `UserError`).
  - Bloquea filas en orden determinista (`SELECT ... FROM account_partial_reconcile WHERE id IN ... ORDER BY id FOR UPDATE`) y verifica `alt_diff_state == 'open' and not alt_move_id` (idempotencia ante doble clic concurrente).
  - Crea `account.move` en `company.alt_fx_journal_id` con fecha `max(partial.max_date, lock_date + 1)`, dos líneas con `balance = 0`: cuenta conciliada con `partner_id = partial.debit_move_id.partner_id or partial.credit_move_id.partner_id` (`balance_alt = −S`, `alt_source = alt_only`) y cuenta de gasto (`S > 0` → débito en `expense_currency_exchange_account_id`) o ingreso (`S < 0` → crédito en `income_currency_exchange_account_id`, `balance_alt = +S`, `alt_source = alt_only`).
  - Nunca se concilia vía `_reconcile_plan`; vincula `partial.alt_move_id` y fija `partial.alt_diff_state = 'fx_entry'`.
- **Dejar así (`action_mark_alt_diff_left`):** verifica `env.user.has_group('account.group_account_manager')`, ejecuta `SELECT ... ORDER BY id FOR UPDATE`, valida `alt_diff_state == 'open' and not alt_move_id`, y marca `partial.alt_diff_state = 'left'` (oculta el banner en la factura; visible en la vista de auditoría y reportes D31).

**Aviso no bloqueante al cierre de período (D31):**
- En `account.change.lock.date` (verificado en `l10n_ve_reports/tests/test_report_engines.py:1882-1887`), si `company.alt_currency_id` está configurado y `alt_open_diff_count > 0` (calculando `alt_open_diff_count` y `alt_open_diff_amount` vía SQL `COUNT(*), SUM(alt_diff) WHERE company_id = %s AND exchange_move_id IS NULL AND alt_diff != 0 AND alt_diff_state = 'open' AND max_date <= %s` usando el índice parcial D31 contra `max(fiscalyear_lock_date, hard_lock_date)` nueva), el asistente muestra un aviso no bloqueante con un botón que devuelve un `ir.actions.act_window` filtrado por dominio `[('company_id', '=', company_id.id), ('exchange_move_id', '=', False), ('alt_diff', '!=', 0), ('alt_diff_state', '=', 'open'), ('max_date', '<=', target_date)]`. Nunca bloquea `change_lock_date()` ni crea asientos.

### 7.3 Retenciones (D10)

En `addons/l10n_ve/l10n_ve_withholding/models/account_retention.py`:
- `_reconcile_supplier_payment` / `_reconcile_customer_payment` (`L1021-1031`): si la línea CxC/CxP de la factura está en moneda `!= company_currency_id` y `invoice_line.balance != 0`, pasar contexto `forced_rate_from_register_payment = abs(invoice_line.amount_currency / invoice_line.balance)`.
- Al publicar el pago de retención (`L962`): pasar contexto `alt_rate_from_move_id = factura.id` (persistido por `currency_alt_account` en `alt_rate_origin_move_id`, sin dependencia dura).

Ejemplo: IVA 16 USD a tasa 100 (`1.600 Bs`), retención 75 % = `1.200 Bs` emitida a tasa 125 → cancela `12 USD` (no `9,6 USD`).

### 7.4 `force_balance` (D11 — Opcional B)

`addons/l10n_ve/l10n_ve_igtf/models/account_payment_register.py:174-181` detecta el caso (`_l10n_ve_will_use_force_balance`). Antes de ejecutar Opcional B se elige una sola opción (A: línea de ajuste explícita a tasa del día sin `force_balance`, o B: deshabilitar la opción en ese caso).

### 7.5 Matriz esperada (base Bs, alterna USD; factura a 100, contrapartida a 125)

| Factura × contrapartida | Conciliación | Diferencial Bs (core) | Resultado alterno en `account.partial.reconcile` |
|---|---|---|---|
| USD × USD (pago, NC, asiento, extracto) | USD, tasas contables | Sí | `S_total = 0`, `state = none` (`fx` en `exchange_move_id`) |
| USD × Bs (pago, extracto, asiento, NC sin `reversed_entry_id`) | USD, tasa de contrapartida (`125`) | Sí | `S_total = 0`, `state = none` (Parcial #1 + #2 combinadas en `exchange_move_id`) |
| USD × NC fiscal Bs con `reversed_entry_id` (`l10n_ve_seniat`) | USD, tasa de factura (`100`, D26) | No | `alt_diff = 0`, `state = none` |
| USD × Bs, wizard con tasa forzada (`12.000 Bs` a `125` = `96 USD`) | USD, tasa forzada | Sí (ganancia Bs) | `S_total = +4 USD` en `exchange_move_id` (`fx`), grupo cierra a `0` |
| USD × retención Bs | USD, tasa de factura | No | `alt_diff = 0`, `state = none` |
| Bs 10.000 × USD 80 (cualquier ruta) | USD, tasa de contrapartida | No | `alt_diff = +20`, `state = open` (banner en factura; sin asiento automático) |
| Bs 10.000 × Bs 10.000 (pago a 125) | Bs | No | `alt_diff = +20`, `state = open` (banner en factura; sin asiento automático) |
| Bs × NC Bs de reverso (`reversed_entry_id`) | Bs, tasa alterna del origen | No | `alt_diff = 0`, `state = none` |

---

## 8. Reglas por tipo de asiento

| Tipo de asiento | Regla de monto alterno | Residuo |
|---|---|---|
| Factura / NC en moneda alterna | `amount_currency`; COGS y dif. de precio vía `stock` (`value_alt`) | `0` (o línea `alt_only` al publicar si hay desfase) |
| Factura / NC en moneda compañía (Bs) | `balance / alt_rate` (`invoice_date`) | Línea `converted` (`payment_term`) |
| Factura en tercera moneda (EUR) | `balance / alt_rate` (`invoice_date`) | Línea `converted` (`payment_term`) |
| Cierre de sesión POS | Regla de factura; diferencias bancarias según moneda de sesión | Línea `converted` (`payment_term`) |
| Pago / extracto en diario alterno | `amount_currency` | `0` (o línea FX de extracto OCA sin tope) |
| Pago / extracto en moneda compañía | `balance / alt_rate(date)` | `0` |
| Transferencia alterna ↔ compañía (tasa oficial, D19) | Cada lado con su regla | Redondeo a línea `converted` / `alt_only` |
| Diferencial cambiario (core `exchange_move_id`) | Fijado por hook §7.2 (`alt_source = fx`) | `0` |
| Asiento solo alterno (`alt_only`) | `balance = 0`, `balance_alt = ±S` (solo acción explícita del usuario) | `0` |
| Retención IVA / ISLR / municipal | `alt_rate_from_move_id` persistido en `alt_rate_origin_move_id` (D10, D29) | `0` |
| Impuestos base de efectivo (`tax_cash_basis`) | `tax_cash_basis_origin_move_id.alt_rate` (D28) | `0` |
| Recepción, entrega, ajuste, retiro/autoconsumo | `±value_alt` (`alt_source = stock`) | `0` |
| Devolución de inventario | `±value_alt` proporcional del origen (`alt_source = stock`) | `0` |
| Costos en destino | `±additional_landed_cost_alt × ratio_capitalización` (`alt_source = stock`) | `0` |
| COGS en factura de cliente | `±value_alt` proporcional (`alt_source = stock`) | `0` |
| Diferencia de precio (costo estándar) | `subtotal_alt − standard_price_alt × qty` (`alt_source = stock`) | `0` |
| Asiento manual | `manual` / `amount_currency` / `balance / alt_rate` | Línea `converted` mayor `\|balance\|` o `ValidationError` si `any(alt_manual)` descuadra |
| Reverso total | `−alt_origin_line_id.balance_alt` (solo si monto exacto, `alt_source = reversal`) | `0` |
| NC parcial con `reversed_entry_id` | Tasa alterna del origen (D6) | Línea `converted` (`payment_term`) |
| Apertura anual (manual, D17) | Copia `Σ balance_alt` histórico por cuenta | `0` |
| Revaluación no realizada | Solo en reporte sobre cuentas monetarias Bs y partidas abiertas en Bs (D14, D25) | — |

---

## 9. Reportes y libros (Paridad EE + CE, prioridad Enterprise — D25, D31)

### 9.1 Reportes contables (`l10n_ve_reports_enterprise` [prioritario], `l10n_ve_reports`, `l10n_ve_reports_base`)

**Código existente verificado en `addons/l10n_ve` HEAD (`2f1c271`):**
- **Enterprise (prioritario):** `addons/l10n_ve/l10n_ve_reports_enterprise/models/account_report.py:22-404` (`_init_options_display_currency` L22–63, `_get_document_dates_for_lines` L100–147, `_precompute_grouped_line_converted_values` L149–273 con `except Exception` en L187, `_format_column_values` L275–345, `_format_value` L366–404).
- **Community (paridad):** `addons/l10n_ve/l10n_ve_reports/models/account_report.py` (`_precompute_grouped_line_converted_values` L3625–3774 con `except Exception` en L3673 y L3751; `_format_value` L8023–8126 con conversión en L8042–8095 y `except Exception` en L8091; opciones `currency_rate_date_type` en L2001–2009 y L8063–8082).
- **Mixins compartidos en `l10n_ve_reports_base`:**
  - `l10n_ve_diary_book_mixin.py:136-158`: excluir `company.alt_fx_journal_id` (vía detección dinámica) y líneas con `balance == 0` del Libro Diario legal en Bs.
  - `l10n_ve_daily_payments_mixin.py:157-169` y `l10n_ve_report_x_mixin.py:48-51`: revisar/alinear sus conversiones a `display_currency`.
  - `l10n_ve_report_adapter_mixin.py:10-96`: centralizar los helpers compartidos entre EE y CE usando detección dinámica (`'balance_alt' in aml._fields`); en modo standalone sin `currency_alt_account`, el reporte opera en Bs o con conversión SQL simple a `date_to` (sin modo `document` ni `except Exception`).

**Diseño objetivo:**
- **Selector de modo (EE y CE):** `Histórico guardado` (defecto: `SUM(balance_alt / debit_alt / credit_alt)` en SQL) vs `Gestión a tasa de hoy` (conversión SQL explícita con la tasa de `options['date']['date_to']` o `today()`, **no** `_get_currency_table` de `account_report.py:1938-1948`). Se retiran modo `document` y todo `except Exception` silencioso.
- **Revaluación no realizada (D14, D25):**
  - **Cuentas monetarias puras en Bs:** restringido estrictamente a cuentas denominadas en moneda compañía (`COALESCE(account.currency_id, company.currency_id) == company.currency_id`, excluyendo cuentas vinculadas a diarios de liquidez en moneda extranjera / filtrando `aml.currency_id == company.currency_id`), evitando fabricar pérdidas sobre cuentas bancarias en USD: `SUM(balance) / tasa(date_to) − SUM(balance_alt)`.
  - **Cuentas mixtas conciliables (`asset_receivable`, `liability_payable`):** calculada **únicamente sobre partidas abiertas (`currency_id != alt_currency_id`, `residual_as_of(date_to) != 0`)**: `open_bs / tasa(date_to) − open_alt`, cubriendo partidas abiertas en Bs (y como simplificación explícita v1 para terceras monedas como EUR, revaluando su Bs histórico contra la moneda alterna) sin revaluar facturas en moneda alterna ni diferencias cerradas (`open` / `left`).
- **Antigüedad y libro de socio históricos en SQL (D25, sin `account.move.alt_residual`):** En **Antigüedad** (partidas abiertas), replicar `addons/l10n_ve/l10n_ve_reports/models/account_aged_partner_balance.py:297-353` (`LEFT JOIN LATERAL` sobre `account_partial_reconcile WHERE max_date <= date_to`, excluyendo líneas `balance == 0` / `alt_source == 'alt_only'` para evitar `0/0` y mantener ajustes solo alternos fuera de partidas abiertas). En **Libro de Socio** (`account_partner_ledger`), incluir las líneas publicadas `alt_only` (con su `partner_id`) para que `action_create_alt_fx_entry` cierre el saldo del socio a `0,00`:
  - Partidas en `alt_currency_id`: residual histórico en `amount_currency`.
  - Partidas en Bs o tercera moneda (EUR): en modo `Histórico guardado`, residual histórico proporcional de `balance_alt`; en modo `Gestión a tasa de hoy`, residual histórico en Bs ÷ `tasa(date_to)` (rotulado como no realizado).
- **Visibilidad temporal separada de diferencias sin regularizar y aviso de período (D31):**
  - En los reportes de período EE y CE (Balance General, Balance de Comprobación, Mayor y Antigüedad), si existen parciales sin regularizar a `date_to`, mostrar un **banner informativo no bloqueante** con conteo, monto neto y enlace a la vista filtrada.
  - Incluir una **sección informativa separada** (`"Diferencias alternas en conciliaciones Bs sin regularizar a la fecha de corte"`, desglosando `open` / regularizadas post-`date_to` vs `left`), calculada de forma **estrictamente temporal a `date_to`** en SQL **sin filtro `amount_residual == 0`** (cubriendo tanto facturas totalmente pagadas como parcialmente pagadas):
    - `FROM account_partial_reconcile part LEFT JOIN account_move alt_move ON alt_move.id = part.alt_move_id JOIN account_move_line aml ON aml.id = part.debit_move_id` (un solo lado para agrupar por `account_id`/`partner_id` sin doble conteo; aplica la convención de signo propia de cada reporte: `+1` `part.alt_diff` sin invertir en Balance de Comprobación / Mayor, y el `multiplicator` del reporte `+1 AR / -1 AP` en Antigüedad y secciones de Pasivo negadas del Balance General)
    - `WHERE part.company_id IN (...) AND part.max_date <= date_to AND part.exchange_move_id IS NULL AND part.alt_diff != 0 AND (part.alt_move_id IS NULL OR alt_move.state != 'posted' OR alt_move.date > date_to)` (con filtro adicional de `account_type` en Antigüedad)
  - Con ello la identidad contable es exacta e inmutable en reportes históricos:
    `Mayor CxC/CxP (alt, a date_to) = Partidas abiertas (Antigüedad histórica, a date_to) + Diferencias alternas sin regularizar (a date_to)`.
- **Libros fiscales de compras y ventas:** Permanecen en Bs sin cambio.
- **Coexistencia con `currency_account` (D30):** `currency_account` mantiene `x_amount_currency_*` (`account_move_line.py:208-215`), `x_price_unit_currency_*` (`L217-223`) y `x_subtotal_currency_*` (`L225-231`) sin depender de `currency_alt_account`; en `currency_account/models/account_move_line.py` (vista lista de apuntes `account.move.line`, donde `balance_alt`/`debit_alt`/`credit_alt` duplicarían `x_*`), suprime las columnas `x_*` de `company.alt_currency_id` mediante chequeo dinámico `'alt_currency_id' in self.env.company._fields` (sin carrera MRO y manteniendo intactos los totales de cabecera `x_*` en `account.move`).

### 9.2 Libro de inventario (`l10n_ve_reports_stock_base`, `l10n_ve_reports_stock_enterprise` [prioritario], `l10n_ve_reports_stock`)

En `addons/l10n_ve/l10n_ve_reports_stock_base/models/l10n_ve_inventory_book_mixin.py` (ejecutado en **F5, tras F3a y F4**):
- Añadir dependencia explícita `stock_account` en `l10n_ve_reports_stock_base/__manifest__.py` (requerida para leer `stock.move.value`).
- Retirar `_convert_to_display_currency` (`L52-79`, incluyendo `except Exception`) y la conversión posterior de columnas (`L298-319`).
- Reescribir `_get_product_data` (`L81-231`): reemplazar `qty * product.standard_price` por agregación de `stock.move.value` (Bs) y `stock.move.value_alt` (auxiliar alterno, vía detección dinámica `'value_alt' in stock_move._fields`) para inventario inicial, entradas, salidas, devoluciones, ajustes, retiros y autoconsumo (`stock_warehouse.py:9-22`).
- Eliminar `if not product.active: continue` (`L286-287`) para incluir productos archivados con movimiento en el período.
- Actualizar definiciones XML en **`l10n_ve_reports_stock_enterprise/data/inventory_book_report.xml`** (prioritario) y **`l10n_ve_reports_stock/data/inventory_book_report.xml`** (CE): ajustes y devoluciones separados, columnas auxiliares alternas, rótulo FIFO/AVCO y cortes en hora local (`company.partner_id.tz` o `America/Caracas`).

### 9.3 Corrección de moneda de costo de producto (`l10n_ve_product_currency` — COMPLETADA EN F0)

Ya fusionado en `l10n_ve` HEAD (`2f1c271`, PR #58) y `currency` HEAD (`3d3aa6c`, PR #27): `_compute_cost_currency_id` fue retirado de `addons/l10n_ve/l10n_ve_product_currency/models/product_template.py` (ahora de 32 líneas, conservando únicamente `_compute_currency_id` en `L27-32`). `l10n_ve_inventory_book_mixin.py:42-50` (`_get_product_cost_currency`) ya lee moneda compañía.

---

## 10. Módulos, repositorios y estado de verificación en HEAD

### 10.1 Grafo real verificado (`.gitmodules` y manifests de `syac`)

- `syac` contiene **6 submódulos** (`.gitmodules:1-22`): `addons/l10n_ve` (`branch = 20.0`), `addons/currency` (`branch = 20.0`), `addons/private` (`branch = 20.0`), `addons/third-party-addons` (`branch = 20.0`), `addons/portal-seller` (sin `branch` en `.gitmodules`), e `import-addons` (sin `branch` en `.gitmodules`).
- Dependencias existentes verificadas (0 ciclos a nivel módulo):
  - `currency_pos` → `l10n_ve_product_currency`
  - `currency_rate_update_enterprise` → `currency_rate_update`, `currency_rate_live` (`auto_install`)
  - `l10n_ve_igtf`, `l10n_ve_loyalty` → `currency_account`
  - `l10n_ve_pos_igtf` → `currency_pos`
  - `l10n_ve_seniat` → `account_debit_note`, `currency_rate_update`
  - `currency_old_rate_notify` → `web_notify`
  - `l10n_ve_bank_reconcile_ref` → `account_reconcile_oca`; `l10n_ve_edi_queue_job` → `queue_job`
  - `import_documents` → `documents` (Enterprise); `import_logistics` → sin dependencia Enterprise.

### 10.2 Ubicación objetivo (4 módulos nuevos obligatorios; 0 puentes extra de reportes)

| Módulo | Repo | Estado | Depende de | Contenido |
|---|---|---|---|---|
| `currency_alt_account` | `currency` | Nuevo (F1–F2) | `account`, `currency_rate_update` | §4.1–4.2, §6, §7.1–7.2, banner factura Bs, aviso `account.change.lock.date` (D31), vista diferencias alternas |
| `currency_alt_stock` | `currency` | Nuevo (F3a) | `currency_alt_account`, `stock_account`, `purchase_stock` | §4.1 (`stock.move`, `product.*`, `product.pricelist.item`), §5, §5.4, vista D2, opción aditiva `standard_price_alt` en listas |
| `currency_alt_stock_landed_costs` | `currency` | Nuevo, `auto_install` (F3b) | `currency_alt_stock`, `stock_landed_costs` | §4.1 (landed costs), §5.3 |
| `currency_alt_sale` | `currency` | Nuevo, `auto_install` (F3b) | `currency_alt_stock`, `sale_stock_margin` | §4.1 (`sale.order.line`), §5.5 (campos aditivos de margen) |
| `currency_account` | `currency` | Cambio (F3b) | sin nueva dependencia | Retiro completo de `x_cost_currency_*` y supresión dinámica de `x_*` duplicadas en vista lista de apuntes (§9.1) |
| `l10n_ve_product_currency` | `l10n_ve` | **Hecho en F0** (`2f1c271`) | sin cambio | §9.3 |
| `l10n_ve_withholding` | `l10n_ve` | Cambio (F2) | sin nueva dependencia (contextos) | §7.3 |
| `l10n_ve_reports_base` | `l10n_ve` | Cambio (F4) | sin dependencia dura de `currency_alt_account` (detección dinámica) | Exclusión `alt_fx_journal_id` y `balance == 0` en Libro Diario, helpers en `l10n_ve_report_adapter_mixin` |
| `l10n_ve_reports_enterprise` (**prioritario**) + `l10n_ve_reports` | `l10n_ve` | Cambio (F4) | sin dependencia dura (detección dinámica, D25) | §9.1 (SQL `*_alt`, vista "tasa de hoy", antigüedad histórica, no realizado segmentado, aviso y sección temporal D31) |
| `l10n_ve_reports_stock_base` + `l10n_ve_reports_stock_enterprise` (**prioritario**) + `l10n_ve_reports_stock` | `l10n_ve` | Cambio (F5) | `+ stock_account` en `l10n_ve_reports_stock_base`; detección dinámica de `value_alt` (D25) | §9.2 (libro mensual desde `value`/`value_alt`, columnas EE y CE) |
| `import_logistics_alt` | `import-addons` | **Opcional A** (`auto_install`) | `import_logistics`, `currency_alt_stock` | §5.6 (solo si SYAC confirma uso) |
| `currency_alt_account_reconcile_oca` | — | **Eliminado (D22)** | — | Reemplazado por detección genérica `_is_alt_fx_line()` en `currency_alt_account` |
| `syac` | `syac` | Cliente (F0/F6) | submódulos | Punteros de submódulos, configuración (`res.config.settings`), suite integración multi-módulo (IGTF, POS, OCA, `l10n_ve_seniat` NC, `portal-seller`) |

### 10.3 Matriz de verificación de referencias en HEAD (D22–D31)

- **Verificados en HEAD de los submódulos de `syac`:**
  - `account.partial.reconcile.exchange_move_id` (`l10n_ve_igtf/models/account_move.py:815,902`; `portal_seller_payment/models/portal_payment_report.py:938-951` — confirma doble parcial y escritura post-`create()`).
  - `account.move.tax_cash_basis_origin_move_id` (`l10n_ve_reports/models/account_move_line.py:36,41`).
  - `account.move.reversed_entry_id` y `account.move._reverse_moves` (`l10n_ve_igtf/models/account_move.py:184,489,569`; `l10n_ve_seniat/models/account_move_refund_currency.py:36,168`).
  - `res.currency._get_rates` (`name < date` en Odoo 20 core; override `name <= date` y `company.root_id` en `currency_rate_update/models/res_currency.py:12-34`; `test_same_day_rate.py:15`; fallback `1.0` en `l10n_ve_pos_credit_currency/tests/test_pos_credit_invoice_currency.py:352`).
  - `res.company._get_user_fiscal_lock_date(journal)` (`l10n_ve_reports/models/bank_reconciliation_report.py:860`).
  - `account.change.lock.date` y `change_lock_date()` (`l10n_ve_reports/tests/test_report_engines.py:1882-1887`).
  - `account.move._check_balanced(container)` (`portal_payment_report.py:929`, `currency_pos/models/pos_session.py:737`).
  - `account.move.line._prepare_reconciliation_single_partial` (`pr_payments/models/account_move_line.py:57-93`, `portal_payment_report.py:897`).
  - `account.partial.reconcile._create_tax_cash_basis_moves` (`portal_payment_report.py:959`).
  - `forced_rate_from_register_payment` (`pr_payments/models/account_payment_register.py:712`).
  - `stock.move._set_value`, `_get_value_from_quotation`, `_get_value_from_account_move`, `_get_value_from_bill`, `_get_cost_ratio`, `move.is_in`, `move.is_out`, `move._get_valued_qty()` (`import-addons/import_logistics/models/stock_move.py:104-182`, `purchase_order.py:189`).
  - Todos los archivos de reportes verificados en §9.1–9.3 y §6.3.
- **Símbolos internos de Odoo 20 core (matriz verificada contra Odoo 20 HEAD `7d8d985d0` / pendientes):**

| Fase | Modelo y símbolo | Estado | Firma exacta y nota de contrato |
|---|---|---|---|
| F1 | `odoo.sql_db.Connection.cursor` | **Verificado @ `7d8d985d0`** | `odoo/sql_db.py:799-808`: abre cada cursor con `ISOLATION_LEVEL_REPEATABLE_READ`; por ello el bloqueo concurrente de `res.company.{alt_currency_id, alt_fx_journal_id}` usa `SELECT ... FOR KEY SHARE` / `FOR UPDATE` sobre `res_company` + cursor fresco en `res.company.write()` fuera de test mode. |
| F1 | `res.currency._get_rates` | **Verificado @ `7d8d985d0`** | `odoo/addons/base/models/res_currency.py:171-213`: `_get_rates(self, company, date) -> dict[int, tuple[float, date \| None]]`; usa `company.root_id` y `cr.cache` si `not self`; `rate_date is None` ⇔ 0 filas en `res.currency.rate` (sobrescrito por `currency_rate_update` con `name <= date`). |
| F1 | `account.move._post`, `write` y `_field_will_change_list` | **Verificado @ `7d8d985d0`** | `account_move.py:4014-4142, 6164-6436, 7922-7927`: `_post(self, soft=True)` fija `invoice_date`, filtra `future_moves`, ajusta `date` por cierres, expande `to_post`, llama `to_post.write({'state': 'posted', 'posted_before': True})` (que corre `_hash_moves()` en `L4128`), luego `_create_cogs_lines()` (`L6379`) y `_reconcile_plan()` (`L6408`); `write()` valida `unmodifiable_fields` (`L4020-4027`, 9 campos) con `_field_will_change_list` (`L4033, L7922-7927`) salvo `skip_readonly_check=True` (`L4082`). |
| F1 | `account.move._create_cogs_lines` | **Verificado @ `7d8d985d0`** | `account_move.py:6008-6046` (vive en core `account`, no solo `stock_account`): retorna `account.move.line` creadas tras `state='posted'`. |
| F1 | `account.move._check_balanced`, `_get_unbalanced_moves` y `_disable_recursion` | **Verificado @ `7d8d985d0`** | `account_move.py:2945-2984, 7929-7956`: `@contextmanager _check_balanced(self, container)` opera sobre `container['records']` y SQL `HAVING ROUND(SUM(line.balance), currency.decimal_places) != 0`; `_disable_recursion(self, container, key, default, target)` usa `StackMap` transaccional en `self.env.cr.cache['account_disable_recursion_stack']` (protege marcos anidados con `container` distinto como OCA `_reconcile_bank_line_edit`). |
| F1 | `account.move._get_automatic_balancing_account` | **Verificado @ `7d8d985d0`** | `account_move.py:3274-3322`: retorna `int \| False`; **no existe** campo `automatic_balancing` en `account.move.line`; `_sync_unbalanced_lines` usa `move._get_automatic_balancing_account()` → cubierto por `_is_automatic_balancing_line()`. |
| F1 | `account.move._reverse_moves`, `copy_data` y `button_draft` | **Verificado @ `7d8d985d0`** | `account_move.py:3883-3902, 5921-5960, 6963-6983`: **no existen** `_reverse_move_vals` ni `_prepare_default_reversal`; `_reverse_moves` usa `move.copy(default_values)` + `_sync_dynamic_lines` → enlace vía `copy_data` (`alt_reversing_moves=_ALT_REVERSING_MOVES_TOKEN`) + re-vinculación 1-a-1 `_bind_reversal_origin_lines()`; `button_draft()` reinicia `state='draft'` y elimina líneas `cogs`. |
| F1 | `account.move.invoice_line_ids` y `account.move.line.display_type` | **Verificado @ `7d8d985d0`** | `account_move.py:374-380`, `account_move_line.py:385-403`: `invoice_line_ids` filtra `('product', 'line_section', 'line_subsection', 'line_note')`; `display_type` no tiene `default` y `'rounding'` es borrado por `_recompute_cash_rounding_lines` (`L3237`) → se añade `display_type='alt_rounding'` con `ondelete={'alt_rounding': 'set rounding'}`. |
| F1 | `account.move.line._compute_debit_credit`, `is_storno` y restricciones SQL | **Verificado @ `7d8d985d0`** | `account_move_line.py:93-97, 548-563, 858-867`: `is_storno` es `Boolean(store=True)` en `account.move.line`; `_check_credit_debit`, `_check_amount_currency_balance_sign`, `_check_accountable_required_fields` y `_check_non_accountable_fields_null` compatibles con líneas `alt_rounding` (`balance=0, amount_currency=0, account_id` FX). |
| F1 | `account.move.line._compute_currency_id`, `_compute_currency_rate` y `copy_data` | **Verificado @ `7d8d985d0`** | `account_move_line.py:641-649, 868-884, 2451-2467`: `_compute_currency_id` y `_compute_currency_rate` extendidos para `display_type == 'alt_rounding'` → `company_currency_id` y `1.0`; `copy_data` inyecta `alt_origin_line_id` bajo `alt_reversing_moves`. |
| F2 | `account.move.line._prepare_move_line_residual_amounts`, `_reconcile_plan`, `_create_exchange_difference_moves` | **Verificado @ `7d8d985d0`** | `account_move_line.py:2508-2580, 3142-3260, 3454-3506`: clausuras `get_odoo_rate` / `get_accounting_rate` y `self.is_payment(...)` confirmadas; `_reconcile_plan_with_sync` crea parciales (`L3216`), crea `exchange_moves` (`L3226`) y luego asigna `partial.exchange_move_id` (`L3239`). |
| F2 | `account.partial.reconcile.{create, unlink}` | **Verificado @ `7d8d985d0`** | `account_partial_reconcile.py:107-178`: `unlink()` revierte `exchange_move_id` antes de `super().unlink()`, `create(vals_list)` actualiza pagos y `matching_number`. |
| F2 | `account.change.lock.date` (`fiscalyear_lock_date`, `hard_lock_date`) | Pendiente (al iniciar F2) | Confirmar nombres exactos de campos de fecha y vista del asistente en Odoo 20 HEAD. |
| F3a/F3b | `stock.move` (`VALUATION_DICT`, `_get_value_data`, `_get_account_move_line_vals`, `_update_accounting_entries`, `remaining_value`, `recompute_date`), `product.product` (`_get_fifo_value`, `_run_avco`, `_update_standard_price`), `stock_landed_costs`, `product.pricelist.item.base`, `sale.order.line.{purchase_price, margin}` | Pendiente (al iniciar F3a/F3b) | Confirmar firmas exactas contra el repo Odoo 20 (rama `20.0`) al iniciar F3a/F3b. |

---

## 11. Plan de pruebas (escenarios verificables)

Tasas consecutivas de prueba: `100`, `125`, `200`, `300` Bs/USD; compañía Bs con `alt_currency_id = USD` (`currency_rate_update` activo; con `l10n_ve_seniat` instalado usar contexto `l10n_ve_allow_historical_rate_write=True` para fixtures históricos).

1. **Factura USD 100 + IVA 16 %:** alterno = `amount_currency`, `Σ balance_alt = 0`, cero líneas de redondeo.
2. **Factura Bs 10.000 + IVA a tasa 100** (3 líneas con redondeo): residuo en línea `converted` (`payment_term`), `Σ = 0`.
3. **Factura EUR (tercera moneda):** alterno por `balance / alt_rate`, residuo en `payment_term`, `Σ = 0`.
4. **Factura USD con IGTF 3 %** (suite integración `syac`): `Σ balance_alt = 0` sin mutar líneas `amount_currency`.
5. **Tasa manual por línea (`currency_account`)** en factura USD: `balance_alt` intacto.
6. **POS** con sesiones USD y Bs (`currency_pos`, suite integración `syac`): cierre y diferencias bancarias cuadran en alterno.
7. **Reverso total** (`alt_origin_line_id`) y **NC parcial editada con `reversed_entry_id`** a tasa 125 → usa tasa `100` sin aplicar `reversal` a líneas editadas. *(Sub-caso NC fiscal forzada a Bs de `l10n_ve_seniat` validado en F6).*
8. **Conciliación parcial y total (Matriz §7.5)** por widget factura y wizard registrar pago (F2), y por OCA (`edit`/`keep`) + `portal-seller` + NC fiscal Bs de `l10n_ve_seniat` (F6): valida el flujo acoplado Parcial #1 + `exchange_move_id` + Parcial #2 (`USD 100 @ 100` × `Bs 12.500 @ 125` → `S_total = 0`, `Parcial #2 = none`, cero `open` fantasma), pagos parciales Bs y múltiples parciales con fechas de cierre.
9. **Banner de factura Bs, vista de diferencias y cierre de período (D22, D31):** Bs 10.000 a 100 pagada con Bs 10.000 a 125 → `alt_diff = +20`, `state = open`, **cero asientos creados automáticamente**; `alt_open_diff_count == 1` y `alt_open_diff_amount == 20` solo en la factura; `account.change.lock.date` lista la diferencia `open` sin bloquear `change_lock_date()`; acciones manuales "Crear asiento solo alterno" (idempotente, en `alt_fx_journal_id`, rechazando asientos con `balance != 0` en ese diario) y "Dejar así" (`left`); desconciliar revierte `alt_move_id` antes de `super().unlink()` respetando fecha de cierre.
10. **Retenciones IVA/ISLR/municipal (D10):** 1.200 Bs a tasa 125 sobre factura IVA 16 USD a 100 → cancela `12 USD` (con guarda `balance != 0`), y tras `button_draft` + republicar conserva `alt_rate = 100` vía `alt_rate_origin_move_id`.
11. **Wizard de pago Bs con tasa forzada** (12.000 Bs a 125 contra factura 100 USD a 100): flujo acoplado Parcial #1 + #2 asigna `S_total = +4 USD` en `exchange_move_id` (`fx`, débito `+4 USD` en la cuenta FX de Odoo core y crédito `−4 USD` en CxC); grupo cierra a `0`.
12. **Impuestos base de efectivo (`tax_cash_basis`, D28):** factura Bs a 100 pagada a 125 → cuenta transitoria de IVA cierra exactamente a `0,00 USD`.
13. **Inventario §5.1 AVCO y FIFO (`value_alt`, `remaining_value_alt`, `total_value_alt`, `standard_price_alt`):** stock negativo → positivo (con catch-up), ajuste puro de valor (`move_qty = 0`), agotamiento de capa FIFO (`remaining_qty == 0` sin polvo residual en `remaining_value_alt`), devolución de 5 u (preservada en replay), retiro y autoconsumo (`usage = 'inventory'`), costo estándar (incluida revaluación manual de `standard_price_alt`) y transferencia intercompañía con distinta `alt_currency_id`.
14. **Factura de proveedor tardía** (incluyendo `Δvalue_alt != 0` con `Δbalance (Bs) == 0`): `_update_accounting_entries` actualiza `balance_alt` en ambas patas (o asiento `alt_only` en `alt_fx_journal_id` si `date <= lock_date`).
15. **Costos en destino** (USD, Bs y costo manual sin factura, incluido lote parcialmente consumido): reparto sin polvo residual y líneas contables escaladas por `ratio_capitalización` con `alt_source = stock`.
16. **Corrección retroactiva (`recompute_date`)** y respeto a fecha de cierre contable (`lock_date`).
17. **Vista D2, listas de precios aditivas y `sale_margin` aditivo (D24):** `list_price`, `standard_price` (Bs), `purchase_price` y `margin` nativos sin cambio; lista con base `standard_price_alt` cotiza `10 USD + 30 % = 13 USD` (y `3.900 Bs` en lista Bs a tasa 300) incluso con stock `0`; `purchase_price_alt` (con conversión de UdM) y `margin_alt` actualizados tras entrega.
18. **Restricciones y ciclo de vida (D29):** `Σ balance_alt = 0`, signo, `alt_manual` (permisos y `ValidationError` ante cualquier descuadre parcial o total), `button_draft` + republicar, `UserError` sin tasas **solo cuando `alt_currency_id` está configurado** (evaluando `company.root_id` y tasas globales), comportamiento core intacto sin error cuando `alt_currency_id = False`, y bloqueo de cambio de `alt_currency_id`.
19. **Reportes contables EE (prioritario) y CE (D25, D31):** balance de comprobación, mayor, antigüedad histórica as-of-`date_to` (incluyendo EUR y pagos parciales Bs), revaluación no realizada en cuentas monetarias Bs (excluyendo bancos USD) y cuentas mixtas CxC/CxP (solo `residual_as_of != 0`), **aviso no bloqueante de período y sección temporal separada de diferencias `open`/`left` (probando inmutabilidad histórica cuando una diferencia de enero se regulariza en febrero)**, vista gestión "tasa de hoy", exclusión de `alt_fx_journal_id` y `balance == 0` en Libro Diario Bs, y comportamiento standalone sin `currency_alt_account`.
20. **Libro de inventario mensual EE (prioritario) y CE:** escenario 13 + producto archivado con movimiento + retiros/autoconsumo/ajustes/devoluciones separados + corte hora local.
21. **Rendimiento (benchmark fuera de CI unitario):** balance de comprobación alterno sobre 1M de `account_move_line` publicados en EE y CE; criterio de aceptación: **p95 < 2,0 s** (agregar índice cubriente parcial si `EXPLAIN ANALYZE` lo requiere).
22. **Regresión de conciliación core con D9/D26 activo y en modo no-op:** documentar aserciones core sustituidas por D26 y confirmar 100 % verde en modo no-op.
23. *(Opcional A)* `import_logistics_alt`: OC importación 3 pasos, `_get_cost_ratio` y factura tardía repartida entre hermanos.

---

## 12. Fases de entrega (DAG coherente con D22–D31)

Cada fase es una sesión de diseño e implementación independiente con sus propios manifiestos de archivos y plan de rollback. Las fases multi-repositorio se fusionan en orden **proveedor → consumidor** (un PR por repositorio).

| Fase | Estado | Repo(s) y orden de PR | Contenido | Depende de | Validación al cierre |
|---|---|---|---|---|---|
| **F0 Preparación** | **Fusionado en `l10n_ve` (#58) y `currency` (#27)**; falta puntero/config `syac` | `l10n_ve` → `currency` → `syac` | §9.3 (`l10n_ve_product_currency` ya en `2f1c271`); test `currency_pos` (ya en `3d3aa6c`); verificar `pr_payments` desinstalado; subir punteros en `syac` | — | Costo del producto rotulado en Bs; regresión F0 verde |
| **F1 Núcleo contable** | Pendiente | `currency` | `currency_alt_account` sin conciliación: §4.1 (`res.company`, `res.config.settings.{alt_currency_id, alt_fx_journal_id}`, `account.move.{alt_rate, alt_rate_origin_move_id, alt_currency_id}`, `account.move.line`), guarda `balance == 0` en `alt_fx_journal_id`, §6, `currency_rate_update` dep, guardas condicionales D29 (stock/COGS temporalmente `converted`) | F0 | Escenarios 1–3, 5, 7 (core), 12, 18 |
| **F2 Conciliación** | Pendiente | `currency` → `l10n_ve` | `account.move.{alt_open_diff_count, alt_open_diff_amount}`, `account.partial.reconcile` (`create`/`write`/`unlink` acoplado, D23), §7.1 (D26), banner factura Bs (D22), aviso `account.change.lock.date` (D31), vista diferencias alternas, retenciones (§7.3). *(Sin `currency_alt_account_reconcile_oca`, wizard modal ni ND).* | F1 | Escenarios 8 (core), 9, 10, 11, 22 |
| **F3a Valoración alterna** | Pendiente | `currency` | `currency_alt_stock`: §4.1 (`stock.move`, `product.*`, `product.pricelist.item`), §5, §5.1–5.2, §5.4, vista D2 y opción aditiva `standard_price_alt` en listas (D24) | F1 (paralela a F2) | Escenarios 13, 14, 16, parte de 17 |
| **F3b Costos en destino, margen aditivo y limpieza** | Pendiente | `currency` | `currency_alt_stock_landed_costs` (§5.3), `currency_alt_sale` (`sale_stock_margin`, §5.5 aditivo), retiro completo de `x_cost_currency_*` y supresión dinámica de columnas `x_*` duplicadas en vista lista de `currency_account` (D30) | F3a | Escenarios 15, 17 completo |
| **F4 Reportes contables (EE prioritario + CE)** | Pendiente | `l10n_ve` | §9.1 (`l10n_ve_reports_enterprise`, `l10n_ve_reports`, `l10n_ve_reports_base`: SQL `*_alt`, vista "tasa de hoy", antigüedad histórica, no realizado segmentado, aviso de período y sección temporal D31, exclusión Libro Diario Bs) | F2 | Escenarios 19, 21 |
| **F5 Libro de inventario (EE prioritario + CE)** | Pendiente | `l10n_ve` | §9.2 (`l10n_ve_reports_stock_enterprise`, `l10n_ve_reports_stock`, `l10n_ve_reports_stock_base` `+ stock_account`) | F3a, F4 | Escenario 20 |
| **F6 Integración SYAC** | Pendiente | `syac` | Subir punteros de submódulos, configurar `res.config.settings.{alt_currency_id, alt_fx_journal_id}`, suite integración IGTF/POS/OCA/`l10n_ve_seniat` NC/`portal-seller` (incl. convivencia con `portal_seller_alt_currency_id`), validación funcional con contador | F3b, F5 | Escenarios 4, 6, 7 (`l10n_ve_seniat`), 8 (OCA + `portal-seller`), checklist punta a punta |
| **Opcional A (`import_logistics_alt`)** | Opcional | `import-addons` | §5.6 (solo si SYAC confirma uso de `import_logistics`, D30) | F3a | Escenario 23 |
| **Opcional B (D11 `force_balance`)** | Opcional | `currency` | §7.4 (elegir opción A o B antes de iniciar) | F2 | Test dedicado `force_balance` |
| **Opcional C (Backfill bases existentes)** | Opcional | `currency` | Script por lotes: 1) stock `value_alt` + replay; 2) GL respetando `stock_move_id`, `reversed_entry_id`, retenciones y `exchange_move_id`; 3) auditoría invariantes. *(SYAC no lo requiere).* | F2, F3a | Auditoría invariantes 0 errores |

**Orden de ejecución (DAG):** `F0 → F1 → (F2 ∥ F3a) → (F3b [tras F3a] ∥ F4 [tras F2]) → F5 [tras F3a+F4] → F6 [tras F3b+F5]`.

---

## 13. Riesgos y mitigaciones

- **D9/D26 altera diferencial legal en Bs:** Mitigación: activo solo con `alt_currency_id`, asimétrico por `move_type` y `reversed_entry_id`, validado con contador y Escenario 22.
- **Brecha fiscal en Libro Diario Bs por exclusión de `alt_fx_journal_id`:** Mitigación: restricción `alt_fx_journal_id != currency_exchange_journal_id`, rechazo en `_post()` de cualquier línea con `balance != 0` en ese diario, y filtro `balance != 0` en `l10n_ve_diary_book_mixin`.
- **Escalabilidad de reportes contables con 1M+ apuntes:** Mitigación: agregación directa SQL sobre columnas guardadas, índice parcial en `account_partial_reconcile` para D31, e índice cubriente parcial `INCLUDE (balance_alt, debit_alt, credit_alt)` en `account_move_line` si el benchmark de Escenario 21 supera `p95 = 2,0 s`.
- **Replay de inventario sobre SKUs de alto volumen o períodos cerrados:** Mitigación: respeto estricto a `lock_date` (ajuste en período abierto), bloqueo determinista de producto durante `_set_value` y pruebas de regresión (Escenario 16).
- **Diferencias alternas `open` acumuladas sin decisión del usuario (D22, D31):** Mitigación: banner en facturas Bs, aviso no bloqueante en `account.change.lock.date` y reportes de período (vía SQL `COUNT/SUM`, sin `Many2many`), sección temporal separada en reportes D25, y exclusión de partidas cerradas en revaluación no realizada (§9.1).
- **Tasas BCV ausentes o desactualizadas:** Mitigación: `UserError` (solo si `company.alt_currency_id` está configurado, evaluando `company.root_id` y tasas globales, D29) + alertas existentes de `currency_old_rate_notify`.
- **Importaciones con `check_move_validity=False`:** Mitigación: cálculo y validación `_check_alt_balanced()` obligatorios al publicar y en `cr.precommit`.
- **Divergencia CE vs EE en reportes:** Mitigación: lógica compartida en `l10n_ve_report_adapter_mixin.py` y ejecución obligatoria de Escenarios 19–21 sobre ambos motores (EE primero).
- **Firmas internas de Odoo 20 core aún pendientes (§10.3):** Mitigación: los símbolos de F1 y base de F2 ya fueron verificados contra Odoo 20 HEAD `7d8d985d0`; verificar `account.change.lock.date` al abrir F2 y los símbolos de `stock_account`/`sale_stock_margin` al abrir F3a/F3b antes de escribir código.
- **Permisos, idempotencia y auditoría de acciones manuales (`alt_manual`, `action_create_alt_fx_entry`, `action_mark_alt_diff_left`):** Mitigación: restringido a `account.group_account_manager`, `SELECT ... FOR UPDATE` + guarda de estado `open`, y `ValidationError` si cualquier línea `alt_manual` deja descuadre.

---

## 14. Fuera de alcance (v1)

- Compañías con moneda base distinta de Bs.
- Reglas especializadas de moneda alterna para nómina, activos fijos y diferidos (si un módulo tercero genera `account.move` estándar, aplica la regla genérica de §6.2).
- Asistente de cierre/apertura anual (D17; regla manual documentada).
- Libro anual de inventarios (Código de Comercio arts. 32–35 y 44, D18).
- Transferencias entre diarios a tasa distinta de la tasa oficial (D19; detección operativa por saldo alterno ≠ 0 en cuentas puente).
- Fabricación (`mrp`), valoración periódica de inventario, dropshipping, consignación y valoración por lote (`lot_valuated`) (D30).
- Totales agregados de margen alterno en cabecera de `sale.order` (v1 expone `sale.order.line`).
- Nota de débito fiscal por diferencia alterna en v1 (requiere validación contable de SYAC y vivirá en puente `l10n_ve` vía `selection_add`).
- Diferencia fiscal de ±0,01 Bs en el cálculo de IVA del libro fiscal (tema independiente).

---

## 15. Pendientes (con dueño y fase límite)

1. **Validación contable con SYAC de Nota de Débito por diferencia alterna** (dueño: CTO + contador SYAC; bloquea únicamente un futuro puente opcional en `l10n_ve`, no bloquea F0–F6).
2. **Confirmar si SYAC utilizará `import_logistics`** y fijar `branch` en `.gitmodules` para `import-addons` y `addons/portal-seller` (dueño: CTO; antes de decidir Opcional A / F6).
3. **Validación contable del efecto legal en Bs de D9/D26** (NC/asiento manual extranjero vs factura Bs) (dueño: CTO + contador SYAC; antes de F2).
4. **Definir Opción A vs Opción B para D11 (`force_balance`)** (dueño: CTO; solo si se decide ejecutar Opcional B).
