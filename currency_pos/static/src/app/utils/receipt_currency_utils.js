/**
 * Helpers to display POS bills and receipts in a configured display currency
 * while keeping all visible sums on the ticket visually reconciled.
 */
import { formatCurrency as formatWebCurrency, getCurrency } from "@web/core/currency";
import { formatFloat, roundDecimals } from "@web/core/utils/numbers";
import { convertCurrency, getCurrencyRecord } from "./payment_currency_utils";

export function getReceiptCurrency(order) {
    const config = order?.config;
    const orderCurrency = order?.currency;
    if (!config || !orderCurrency) {
        return null;
    }
    const models = order.models || config.models;
    const rawCandidate = config.receipt_currency_id ?? config.raw?.receipt_currency_id;
    const receiptCurrency = getCurrencyRecord(models, rawCandidate);
    if (!receiptCurrency || receiptCurrency.id === orderCurrency.id) {
        return null;
    }
    return receiptCurrency;
}

export function roundForCurrency(amount, currency) {
    const decimals = currency?.decimal_places ?? 2;
    const rounded = roundDecimals(amount ?? 0, decimals);
    return Object.is(rounded, -0) ? 0 : rounded;
}

export function formatAmountInCurrency(amount, currency) {
    const value = amount ?? 0;
    if (!currency) {
        return formatFloat(value, { digits: [true, 2] });
    }
    if (currency.id && getCurrency(currency.id)) {
        return formatWebCurrency(value, currency.id);
    }
    const decimals = currency.decimal_places ?? 2;
    const formatted = formatFloat(value, { digits: [true, decimals] });
    const symbol = currency.symbol || currency.name || "";
    if (!symbol) {
        return formatted;
    }
    if (currency.position === "before") {
        return `${symbol}\u00a0${formatted}`;
    }
    return `${formatted}\u00a0${symbol}`;
}

export function convertAmountToReceiptCurrency(amount, order, receiptCurrency) {
    if (!receiptCurrency || !order?.currency) {
        return amount ?? 0;
    }
    const models = order.models || order.config?.models;
    const converted = convertCurrency(amount ?? 0, order.currency, receiptCurrency, models);
    return roundForCurrency(converted, receiptCurrency);
}

export function getReceiptPaymentAmount(paymentLine, order, receiptCurrency) {
    if (!paymentLine) {
        return 0;
    }
    if (!receiptCurrency) {
        return paymentLine.getAmount?.() ?? paymentLine.amount ?? 0;
    }
    const paymentCurrency = paymentLine.getPaymentCurrency?.();
    if (
        paymentLine.isForeignCurrencyPayment?.() &&
        paymentCurrency &&
        paymentCurrency.id === receiptCurrency.id
    ) {
        return roundForCurrency(paymentLine.getPaymentAmountCurrency?.() ?? 0, receiptCurrency);
    }
    return convertAmountToReceiptCurrency(
        paymentLine.getAmount?.() ?? paymentLine.amount ?? 0,
        order,
        receiptCurrency
    );
}

/**
 * Compute visually reconciled receipt totals in `receiptCurrency`.
 *
 * Guarantees:
 * - In tax-included mode (`iface_tax_included === "total"`):
 *   sum(visible line totals) === total AND subtotal + sum(visible taxes) === total.
 * - In tax-excluded mode (`iface_tax_included !== "total"`):
 *   sum(visible line totals) === subtotal AND subtotal + sum(visible taxes) === total.
 * - With cash rounding: total + rounding === toPay.
 * - With change (positive order where displayed payments cover total):
 *   sum(visible payments) - dueTotal === change.
 */
export function computeReceiptCurrencySummary(order, receiptCurrency) {
    if (!order || !receiptCurrency) {
        return null;
    }
    const lines = order.lines || [];
    let linesSum = 0;
    for (const line of lines) {
        if (line.combo_parent_id) {
            continue;
        }
        if (typeof line.getDiscount === "function" && line.getDiscount() === 100) {
            continue;
        }
        linesSum += convertAmountToReceiptCurrency(line.displayPrice ?? 0, order, receiptCurrency);
    }
    linesSum = roundForCurrency(linesSum, receiptCurrency);

    const taxTotals = order.prices?.taxDetails;
    const hasTaxGroups = Boolean(taxTotals?.has_tax_groups);
    let taxesSum = 0;
    if (hasTaxGroups) {
        for (const subtotalGroup of taxTotals.subtotals || []) {
            for (const taxGroup of subtotalGroup.tax_groups || []) {
                taxesSum += convertAmountToReceiptCurrency(
                    taxGroup.tax_amount_currency ?? 0,
                    order,
                    receiptCurrency
                );
            }
        }
    }
    taxesSum = roundForCurrency(taxesSum, receiptCurrency);

    let subtotal;
    let total;
    if (order.config?.iface_tax_included === "total") {
        total = linesSum;
        subtotal = hasTaxGroups
            ? roundForCurrency(total - taxesSum, receiptCurrency)
            : total;
    } else {
        subtotal = linesSum;
        total = hasTaxGroups
            ? roundForCurrency(subtotal + taxesSum, receiptCurrency)
            : subtotal;
    }

    const rounding = order.appliedRounding
        ? convertAmountToReceiptCurrency(order.appliedRounding, order, receiptCurrency)
        : 0;
    const toPay = roundForCurrency(total + rounding, receiptCurrency);

    const paymentLines = (order.payment_ids || []).filter((p) => !p.is_change);
    let paidSum = 0;
    for (const paymentLine of paymentLines) {
        paidSum += getReceiptPaymentAmount(paymentLine, order, receiptCurrency);
    }
    paidSum = roundForCurrency(paidSum, receiptCurrency);

    const dueTotal = order.appliedRounding ? toPay : total;
    let change = 0;
    if (order.showChange) {
        if ((order.change ?? 0) > 0 && paidSum >= dueTotal) {
            change = roundForCurrency(paidSum - dueTotal, receiptCurrency);
        } else {
            change = convertAmountToReceiptCurrency(order.change ?? 0, order, receiptCurrency);
        }
    }

    return {
        linesSum,
        taxesSum,
        subtotal,
        total,
        rounding,
        toPay,
        paidSum,
        change,
    };
}
