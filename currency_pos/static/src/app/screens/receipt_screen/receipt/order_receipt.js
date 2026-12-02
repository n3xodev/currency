import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";
import { patch } from "@web/core/utils/patch";
import { formatFloat } from "@web/core/utils/numbers";
import {
    computeReceiptCurrencySummary,
    convertAmountToReceiptCurrency,
    formatAmountInCurrency,
    getReceiptCurrency,
    getReceiptPaymentAmount,
} from "@currency_pos/app/utils/receipt_currency_utils";

patch(OrderReceipt.prototype, {
    get receiptCurrency() {
        return getReceiptCurrency(this.order);
    },

    get hasReceiptCurrency() {
        return Boolean(this.receiptCurrency);
    },

    get receiptSummary() {
        const receiptCurrency = this.receiptCurrency;
        if (!receiptCurrency) {
            return null;
        }
        return computeReceiptCurrencySummary(this.order, receiptCurrency);
    },

    formatCurrency(amount) {
        const receiptCurrency = this.receiptCurrency;
        if (receiptCurrency) {
            return formatAmountInCurrency(
                convertAmountToReceiptCurrency(amount, this.order, receiptCurrency),
                receiptCurrency
            );
        }
        return super.formatCurrency(amount);
    },

    formatReceiptSubtotal() {
        const receiptCurrency = this.receiptCurrency;
        if (receiptCurrency) {
            return formatAmountInCurrency(this.receiptSummary.subtotal, receiptCurrency);
        }
        return super.formatCurrency(this.order.priceExcl);
    },

    formatReceiptTotal() {
        const receiptCurrency = this.receiptCurrency;
        if (receiptCurrency) {
            return formatAmountInCurrency(this.receiptSummary.total, receiptCurrency);
        }
        return this.order.currencyDisplayPriceIncl;
    },

    formatReceiptToPay() {
        const receiptCurrency = this.receiptCurrency;
        if (receiptCurrency) {
            return formatAmountInCurrency(this.receiptSummary.toPay, receiptCurrency);
        }
        return super.formatCurrency(this.order.roundedPriceIncl);
    },

    formatReceiptPaymentAmount(line) {
        const receiptCurrency = this.receiptCurrency;
        if (receiptCurrency) {
            return formatAmountInCurrency(
                getReceiptPaymentAmount(line, this.order, receiptCurrency),
                receiptCurrency
            );
        }
        return super.formatCurrency(line.getAmount());
    },

    formatReceiptChange() {
        const receiptCurrency = this.receiptCurrency;
        if (receiptCurrency) {
            return formatAmountInCurrency(this.receiptSummary.change, receiptCurrency);
        }
        return super.formatCurrency(this.order.change);
    },

    // Odoo 19 dropped the pos.payment `export_for_printing()` snapshot
    // entirely (it no longer exists on PosPayment at all; the receipt now
    // reads live records via the `paymentLines` getter, e.g.
    // `line.payment_method_id.name`), so the payment_currency_* fields this
    // used to read off a pre-baked plain object no longer exist. Read the
    // same data from the live getters this module's own pos_payment.js patch
    // already provides.
    formatReceiptPaymentForeignAmount(line) {
        if (!line?.isForeignCurrencyPayment?.()) {
            return "";
        }
        const paymentCurrency = line.getPaymentCurrency();
        const decimalPlaces = paymentCurrency?.decimal_places ?? 2;
        const formattedAmount = formatFloat(line.getPaymentAmountCurrency(), {
            digits: [true, decimalPlaces],
        });
        const symbol = paymentCurrency?.symbol || paymentCurrency?.name || "";
        return `${formattedAmount} ${symbol}`.trim();
    },
});
