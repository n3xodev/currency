import { describe, expect, test } from "@odoo/hoot";
import {
    canConvertCurrency,
    convertCurrencyStrict,
} from "@currency_pos/app/utils/payment_currency_utils";

function makeModels({ currencies = [], rates = [] }, companyCurrencyId = 1) {
    const byId = new Map(currencies.map((c) => [c.id, c]));
    return {
        "res.company": {
            getFirst: () => ({ id: 1, currency_id: byId.get(companyCurrencyId) || null }),
        },
        "res.currency": {
            get: (id) => byId.get(id) || null,
            find: (fn) => [...byId.values()].find(fn) || null,
        },
        "res.currency.rate": {
            readAll: () => rates,
        },
    };
}

describe("currency_pos strict display conversion", () => {
    test("converts VES total due to USD using res.currency rate even when res.currency.rate is empty", () => {
        const ves = { id: 1, name: "VES", symbol: "Bs", rate: 1, inverse_rate: 1 };
        const usd = { id: 2, name: "USD", symbol: "$", rate: 1 / 930, inverse_rate: 930 };
        const models = makeModels({ currencies: [ves, usd], rates: [] }, 1);

        expect(canConvertCurrency(ves, usd, models)).toBe(true);
        const converted = convertCurrencyStrict(48468.5, ves, usd, models);
        expect(converted).not.toBe(null);
        expect(converted.toFixed(2)).toBe("52.12");
    });

    test("converts VES total due to USD using inverse_rate when rate is absent", () => {
        const ves = { id: 1, name: "VES", symbol: "Bs", rate: 1, inverse_rate: 1 };
        const usd = { id: 2, name: "USD", symbol: "$", inverse_rate: 930 };
        const models = makeModels({ currencies: [ves, usd], rates: [] }, 1);

        expect(canConvertCurrency(ves, usd, models)).toBe(true);
        expect(convertCurrencyStrict(9300, ves, usd, models).toFixed(2)).toBe("10.00");
    });

    test("converts using res.currency.rate fallback when currency record has no rate fields", () => {
        const ves = { id: 1, name: "VES", symbol: "Bs" };
        const usd = { id: 2, name: "USD", symbol: "$" };
        const models = makeModels(
            { currencies: [ves, usd], rates: [{ currency_id: 2, rate: 1 / 930 }] },
            1
        );

        expect(canConvertCurrency(ves, usd, models)).toBe(true);
        expect(convertCurrencyStrict(9300, ves, usd, models).toFixed(2)).toBe("10.00");
    });

    test("returns null instead of unconverted Bs amount when no exchange rate is available", () => {
        const ves = { id: 1, name: "VES", symbol: "Bs" };
        const usd = { id: 2, name: "USD", symbol: "$", rate: 0, inverse_rate: 0 };
        const models = makeModels({ currencies: [ves, usd], rates: [] }, 1);

        expect(canConvertCurrency(ves, usd, models)).toBe(false);
        expect(convertCurrencyStrict(48468.5, ves, usd, models)).toBe(null);
    });

    test("returns original amount unchanged when source and target currencies match", () => {
        const ves = { id: 1, name: "VES", symbol: "Bs" };
        const models = makeModels({ currencies: [ves], rates: [] }, 1);

        expect(canConvertCurrency(ves, ves, models)).toBe(true);
        expect(convertCurrencyStrict(48468.5, ves, ves, models)).toBe(48468.5);
    });

    test("converts cross-currency (EUR -> USD via VES company) and rejects missing leg", () => {
        const ves = { id: 1, name: "VES", symbol: "Bs", rate: 1, inverse_rate: 1 };
        const usd = { id: 2, name: "USD", symbol: "$", rate: 1 / 500, inverse_rate: 500 };
        const eur = { id: 3, name: "EUR", symbol: "€", rate: 1 / 600, inverse_rate: 600 };
        const models = makeModels({ currencies: [ves, usd, eur], rates: [] }, 1);

        expect(canConvertCurrency(eur, usd, models)).toBe(true);
        expect(convertCurrencyStrict(10, eur, usd, models).toFixed(2)).toBe("12.00");

        const eurNoRate = { id: 4, name: "EUR2", symbol: "€" };
        const brokenModels = makeModels({ currencies: [ves, usd, eurNoRate], rates: [] }, 1);
        expect(canConvertCurrency(eurNoRate, usd, brokenModels)).toBe(false);
        expect(convertCurrencyStrict(10, eurNoRate, usd, brokenModels)).toBe(null);
    });
});
