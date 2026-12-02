import { describe, expect, test } from "@odoo/hoot";
import { patchWithCleanup } from "@web/../tests/web_test_helpers";
import { localization } from "@web/core/l10n/localization";
import { applyInheritance } from "@web/core/template_inheritance";
import {
    computeReceiptCurrencySummary,
    convertAmountToReceiptCurrency,
    formatAmountInCurrency,
    getReceiptCurrency,
    getReceiptPaymentAmount,
} from "@currency_pos/app/utils/receipt_currency_utils";

const parser = new DOMParser();
const serializer = new XMLSerializer();

function applyTemplateInheritance(arch, operations) {
    const archXmlDoc = parser.parseFromString(arch, "text/xml");
    archXmlDoc.documentElement.setAttribute("t-translation-context", "point_of_sale");
    const inheritsDoc = parser.parseFromString(operations, "text/xml");
    const modifiedTemplate = applyInheritance(
        archXmlDoc.documentElement,
        inheritsDoc.documentElement,
        "currency_pos/test"
    );
    return serializer.serializeToString(modifiedTemplate);
}

function makeModels({ vesRate = 1, usdInverseRate = 36.5 } = {}) {
    const ves = {
        id: 1,
        name: "VES",
        symbol: "Bs",
        position: "after",
        decimal_places: 2,
        rate: vesRate,
        inverse_rate: 1,
    };
    const usd = {
        id: 2,
        name: "USD",
        symbol: "$",
        position: "before",
        decimal_places: 2,
        rate: 1 / usdInverseRate,
        inverse_rate: usdInverseRate,
    };
    const byId = new Map([
        [1, ves],
        [2, usd],
    ]);
    const models = {
        "res.company": {
            getFirst: () => ({ id: 1, currency_id: ves }),
        },
        "res.currency": {
            get: (id) => byId.get(id) || null,
            find: (fn) => [...byId.values()].find(fn) || null,
        },
        "res.currency.rate": {
            readAll: () => [],
        },
    };
    return { ves, usd, models };
}

function makeLine(displayPrice, { comboParent = null, discount = 0 } = {}) {
    return {
        displayPrice,
        combo_parent_id: comboParent,
        getDiscount: () => discount,
    };
}

function makePayment({ amount, isForeign = false, currency = null, foreignAmount = null, isChange = false }) {
    return {
        amount,
        is_change: isChange,
        getAmount: () => amount,
        isForeignCurrencyPayment: () => isForeign,
        getPaymentCurrency: () => currency,
        getPaymentAmountCurrency: () => foreignAmount ?? amount,
    };
}

const ODOO19_ORDER_RECEIPT_ARCH = `<t t-name="point_of_sale.OrderReceipt">
    <div class="pos-receipt p-2">
        <div t-if="taxTotals and taxTotals.has_tax_groups" class="pos-receipt-taxes pt-3">
            <div class="d-flex">
                <span class="text-nowrap mw-100">Subtotal</span>
                <span t-out="formatCurrency(order.priceExcl)" class="ms-auto font-monospace"/>
            </div>
        </div>
        <div class="pos-receipt-amount receipt-total fw-bolder">
            <span class="label-total">Total</span>
            <span t-out="order.currencyDisplayPriceIncl" class="pos-receipt-right-align font-monospace"/>
        </div>
        <div class="pos-receipt-amount receipt-to-pay">
            To Pay
            <span t-out="formatCurrency(order.roundedPriceIncl)" class="pos-receipt-right-align font-monospace"/>
        </div>
        <div class="paymentlines text-start pt-1" t-foreach="paymentLines" t-as="line" t-key="line_index">
            <t t-esc="line.payment_method_id.name" />
            <span t-out="formatCurrency(line.getAmount())" class="pos-receipt-right-align font-monospace"/>
        </div>
        <div t-if="order.showChange" class="pos-receipt-amount receipt-change">
            <span class="label-change">Change</span>
            <span t-out="formatCurrency(order.change)" class="pos-receipt-right-align font-monospace"/>
        </div>
    </div>
</t>`;

const ORDER_RECEIPT_EXT_OPERATIONS = `<t t-inherit="point_of_sale.OrderReceipt" t-inherit-mode="extension">
    <xpath expr="//div[hasclass('pos-receipt-taxes')]//span[@t-out='formatCurrency(order.priceExcl)']" position="replace">
        <span t-out="formatReceiptSubtotal()" class="ms-auto font-monospace"/>
    </xpath>
    <xpath expr="//div[hasclass('receipt-total')]//span[@t-out='order.currencyDisplayPriceIncl']" position="replace">
        <span t-out="formatReceiptTotal()" class="pos-receipt-right-align font-monospace"/>
    </xpath>
    <xpath expr="//div[hasclass('receipt-to-pay')]//span[@t-out='formatCurrency(order.roundedPriceIncl)']" position="replace">
        <span t-out="formatReceiptToPay()" class="pos-receipt-right-align font-monospace"/>
    </xpath>
    <xpath expr="//div[hasclass('paymentlines')]" position="replace">
        <div
            class="paymentlines text-start pt-1 d-flex justify-content-between"
            t-foreach="paymentLines"
            t-as="line"
            t-key="line_index"
        >
            <t t-esc="line.payment_method_id.name" />
            <span class="pos-receipt-right-align font-monospace text-end">
                <t t-if="hasReceiptCurrency">
                    <t t-esc="formatReceiptPaymentAmount(line)" />
                </t>
                <t t-elif="line.isForeignCurrencyPayment()">
                    <div>
                        <t t-esc="formatReceiptPaymentForeignAmount(line)" />
                    </div>
                    <div>
                        (<t t-esc="formatCurrency(line.getAmount())" />)
                    </div>
                </t>
                <t t-else="">
                    <t t-esc="formatCurrency(line.getAmount())" />
                </t>
            </span>
        </div>
    </xpath>
    <xpath expr="//div[hasclass('receipt-change')]//span[@t-out='formatCurrency(order.change)']" position="replace">
        <span t-out="formatReceiptChange()" class="pos-receipt-right-align font-monospace"/>
    </xpath>
</t>`;

describe("currency_pos receipt currency", () => {
    test("getReceiptCurrency returns null when unset or matching order currency", () => {
        const { ves, usd, models } = makeModels();
        expect(getReceiptCurrency({ currency: ves, models, config: {} })).toBe(null);
        expect(
            getReceiptCurrency({ currency: ves, models, config: { receipt_currency_id: ves } })
        ).toBe(null);
        expect(
            getReceiptCurrency({ currency: ves, models, config: { receipt_currency_id: 2 } })
        ).toEqual(usd);
    });

    test("tax-excluded mode reconciles line sum === subtotal and subtotal + taxes === total", () => {
        // Rate = 3.0 VES/USD: three lines of 10.00 VES each -> 3.33 USD each (sum = 9.99 USD),
        // raw sum 30.00 VES would convert to 10.00 USD without visual reconciliation.
        const { ves, usd, models } = makeModels({ usdInverseRate: 3.0 });
        const order = {
            currency: ves,
            models,
            config: { iface_tax_included: "subtotal", receipt_currency_id: usd },
            lines: [makeLine(10.0), makeLine(10.0), makeLine(10.0)],
            prices: {
                taxDetails: {
                    has_tax_groups: true,
                    subtotals: [
                        {
                            tax_groups: [{ tax_amount_currency: 4.8 }], // 1.60 USD
                        },
                    ],
                },
            },
            appliedRounding: 0,
            payment_ids: [],
            showChange: false,
            change: 0,
        };
        const summary = computeReceiptCurrencySummary(order, usd);
        expect(summary.linesSum).toBe(9.99);
        expect(summary.subtotal).toBe(9.99);
        expect(summary.taxesSum).toBe(1.6);
        expect(summary.total).toBe(11.59);
    });

    test("tax-included mode reconciles line sum === total and subtotal + taxes === total", () => {
        // Rate = 3.0 VES/USD: three tax-included lines of 10.00 VES -> 3.33 USD each -> Total = 9.99 USD.
        // Tax = 4.14 VES -> 1.38 USD. Subtotal must be 9.99 - 1.38 = 8.61 USD.
        const { ves, usd, models } = makeModels({ usdInverseRate: 3.0 });
        const order = {
            currency: ves,
            models,
            config: { iface_tax_included: "total", receipt_currency_id: usd },
            lines: [makeLine(10.0), makeLine(10.0), makeLine(10.0)],
            prices: {
                taxDetails: {
                    has_tax_groups: true,
                    subtotals: [
                        {
                            tax_groups: [{ tax_amount_currency: 4.14 }],
                        },
                    ],
                },
            },
            appliedRounding: 0,
            payment_ids: [],
            showChange: false,
            change: 0,
        };
        const summary = computeReceiptCurrencySummary(order, usd);
        expect(summary.total).toBe(9.99);
        expect(summary.taxesSum).toBe(1.38);
        expect(summary.subtotal).toBe(8.61);
        expect(Number((summary.subtotal + summary.taxesSum).toFixed(2))).toBe(summary.total);
    });

    test("skips combo children and 100%-discounted free lines when summing", () => {
        const { ves, usd, models } = makeModels({ usdInverseRate: 10.0 });
        const parent = makeLine(100.0);
        const child = makeLine(50.0, { comboParent: parent });
        const free = makeLine(40.0, { discount: 100 });
        const order = {
            currency: ves,
            models,
            config: { iface_tax_included: "total", receipt_currency_id: usd },
            lines: [parent, child, free],
            prices: { taxDetails: { has_tax_groups: false, subtotals: [] } },
            appliedRounding: 0,
            payment_ids: [],
            showChange: false,
            change: 0,
        };
        const summary = computeReceiptCurrencySummary(order, usd);
        expect(summary.linesSum).toBe(10.0);
        expect(summary.total).toBe(10.0);
    });

    test("uses exact foreign payment amount when paid in receipt currency and reconciles change", () => {
        const { ves, usd, models } = makeModels({ usdInverseRate: 36.5 });
        const usdPayment = makePayment({
            amount: 365.0,
            isForeign: true,
            currency: usd,
            foreignAmount: 10.0,
        });
        const vesPayment = makePayment({
            amount: 182.5,
            isForeign: false,
            currency: ves,
        });
        const changeLine = makePayment({ amount: -109.5, isChange: true });
        const order = {
            currency: ves,
            models,
            config: { iface_tax_included: "total", receipt_currency_id: usd },
            lines: [makeLine(438.0)], // 12.00 USD
            prices: { taxDetails: { has_tax_groups: false, subtotals: [] } },
            appliedRounding: 0,
            payment_ids: [usdPayment, vesPayment, changeLine],
            showChange: true,
            change: 109.5,
        };
        expect(getReceiptPaymentAmount(usdPayment, order, usd)).toBe(10.0);
        expect(getReceiptPaymentAmount(vesPayment, order, usd)).toBe(5.0);
        const summary = computeReceiptCurrencySummary(order, usd);
        expect(summary.total).toBe(12.0);
        expect(summary.paidSum).toBe(15.0);
        expect(summary.change).toBe(3.0);
    });

    test("reconciles cash rounding so total + rounding === toPay", () => {
        const { ves, usd, models } = makeModels({ usdInverseRate: 10.0 });
        const order = {
            currency: ves,
            models,
            config: { iface_tax_included: "total", receipt_currency_id: usd },
            lines: [makeLine(100.3)], // 10.03 USD
            prices: { taxDetails: { has_tax_groups: false, subtotals: [] } },
            appliedRounding: -0.3, // -0.03 USD
            payment_ids: [],
            showChange: false,
            change: 0,
        };
        const summary = computeReceiptCurrencySummary(order, usd);
        expect(summary.total).toBe(10.03);
        expect(summary.rounding).toBe(-0.03);
        expect(summary.toPay).toBe(10.0);
    });

    test("converts and formats fallback currency when session.currencies lacks entry", () => {
        patchWithCleanup(localization, {
            decimalPoint: ".",
            thousandsSep: ",",
            grouping: [3, 0],
        });
        const { ves, usd, models } = makeModels({ usdInverseRate: 10.0 });
        const customUsd = { ...usd, id: 99999 };
        const order = { currency: ves, models };
        expect(convertAmountToReceiptCurrency(250, order, usd)).toBe(25);
        expect(formatAmountInCurrency(25, customUsd)).toBe("$\u00a025.00");
    });

    test("Odoo 19 OrderReceipt inheritance applies cleanly without xpath errors", () => {
        const result = applyTemplateInheritance(
            ODOO19_ORDER_RECEIPT_ARCH,
            ORDER_RECEIPT_EXT_OPERATIONS
        );
        expect(result).toInclude("formatReceiptSubtotal()");
        expect(result).toInclude("formatReceiptTotal()");
        expect(result).toInclude("formatReceiptToPay()");
        expect(result).toInclude("formatReceiptPaymentAmount(line)");
        expect(result).toInclude("formatReceiptChange()");
        expect(result).toInclude("hasReceiptCurrency");
    });
});
