import { describe, expect, test } from "@odoo/hoot";
import {
    isProductTemplateRecord,
    isProductVariantRecord,
    resolveProductInfoVariant,
    resolveProductVariantRecords,
    resolveSavedProductVariants,
} from "../../src/app/utils/product_price_utils";

function makeTemplate(id, extra = {}) {
    return {
        id,
        model: { name: "product.template" },
        update(vals) {
            if ("lst_price" in vals) {
                throw new Error("The field 'lst_price' does not exist in model 'product.template'");
            }
            Object.assign(this, vals);
        },
        ...extra,
    };
}

function makeVariant(id, templateId, extra = {}) {
    return {
        id,
        product_tmpl_id: { id: templateId },
        model: { name: "product.product" },
        update(vals) {
            Object.assign(this, vals);
        },
        ...extra,
    };
}

function buildModels({ variants = [], templates = [] }) {
    return {
        "product.product": {
            get(id) {
                return variants.find((variant) => variant.id === id);
            },
            getAll() {
                return variants;
            },
        },
        "product.template": {
            get(id) {
                return templates.find((template) => template.id === id);
            },
            getAll() {
                return templates;
            },
        },
    };
}

describe("currency_pos product record resolution", () => {
    test("identifies product.template vs product.product records", () => {
        const tmpl = makeTemplate(10);
        const variant = makeVariant(10, 10);
        const unrelated = { id: 1, model: { name: "pos.order" } };
        const plainTemplateLike = { id: 11, product_variant_ids: [variant] };

        expect(isProductTemplateRecord(tmpl)).toBe(true);
        expect(isProductVariantRecord(tmpl)).toBe(false);

        expect(isProductTemplateRecord(variant)).toBe(false);
        expect(isProductVariantRecord(variant)).toBe(true);

        expect(isProductTemplateRecord(unrelated)).toBe(false);
        expect(isProductVariantRecord(unrelated)).toBe(false);

        expect(isProductVariantRecord(plainTemplateLike)).toBe(false);
    });

    test("resolveProductVariantRecords expands product.template via product_variant_ids objects and Proxy", () => {
        const v1 = makeVariant(101, 10);
        const v2 = makeVariant(102, 10);
        const proxiedVariants = new Proxy([v1, v2], {});
        const tmpl = makeTemplate(10, { product_variant_ids: proxiedVariants });

        const resolved = resolveProductVariantRecords([tmpl]);
        expect(resolved).toEqual([v1, v2]);
        for (const product of resolved) {
            product.update({ lst_price: 15, standard_price: 7 });
        }
        expect(v1.lst_price).toBe(15);
        expect(v2.standard_price).toBe(7);
    });

    test("resolveProductVariantRecords supports Set iterables and numeric product_variant_ids", () => {
        const v1 = makeVariant(201, 20);
        const v2 = makeVariant(202, 20);
        const tmpl = makeTemplate(20, { product_variant_ids: new Set([201, v2]) });
        const models = buildModels({ variants: [v1, v2] });

        expect(resolveProductVariantRecords([tmpl], models)).toEqual([v1, v2]);
    });

    test("resolveProductVariantRecords falls back to scanning product.product when ids are empty or uncached", () => {
        const v1 = makeVariant(301, 30, { product_tmpl_id: 30 });
        const other = makeVariant(401, 40);
        const tmplEmpty = makeTemplate(30, { product_variant_ids: [] });
        const tmplUncached = makeTemplate(30, { product_variant_ids: [999] });
        const models = buildModels({ variants: [v1, other] });

        expect(resolveProductVariantRecords([tmplEmpty], models)).toEqual([v1]);
        expect(resolveProductVariantRecords([tmplUncached], models)).toEqual([v1]);
    });

    test("resolveProductVariantRecords never returns product.template when no variants are loaded", () => {
        const tmpl = makeTemplate(50, { product_variant_ids: [] });
        const models = buildModels({ variants: [] });

        expect(resolveProductVariantRecords([tmpl, null, undefined, {}], models)).toEqual([]);
    });

    test("resolveProductVariantRecords deduplicates overlapping template and variant inputs", () => {
        const v1 = makeVariant(601, 60);
        const v2 = makeVariant(602, 60);
        const tmpl = makeTemplate(60, { product_variant_ids: [v1, v2] });

        expect(resolveProductVariantRecords([v1, tmpl, v2])).toEqual([v1, v2]);
    });

    test("resolveProductInfoVariant preserves prototype-getter ProductProduct inheriting product_variant_ids", () => {
        class FakeProductProduct {
            constructor(id, variants) {
                this._id = id;
                this._variants = variants;
                this.model = { name: "product.product" };
            }
            get id() {
                return this._id;
            }
            get product_variant_ids() {
                return this._variants;
            }
        }
        const v1 = new FakeProductProduct(701, []);
        const v2 = new FakeProductProduct(702, [v1]);
        v1._variants = [v1, v2];
        v2._variants = [v1, v2];

        expect(resolveProductInfoVariant(v2, false, buildModels({ variants: [v1, v2] }))).toBe(v2);
    });

    test("resolveProductInfoVariant handles getter-based template without spreading away getters", () => {
        const variant = makeVariant(77, 77);
        class FakeProductTemplate {
            get id() {
                return 77;
            }
            get product_variant_ids() {
                return [variant];
            }
        }
        const tmpl = new FakeProductTemplate();
        const resolved = resolveProductInfoVariant(tmpl, false, buildModels({ variants: [variant] }));
        expect(resolved).toBe(variant);
    });

    test("resolveProductInfoVariant resolves template to variant when productProduct is false", () => {
        const variant = makeVariant(77, 77);
        const tmpl = makeTemplate(77, { product_variant_ids: [variant] });
        const models = buildModels({ variants: [variant], templates: [tmpl] });

        const resolved = resolveProductInfoVariant(tmpl, false, models);
        expect(resolved).toBe(variant);
        expect(isProductVariantRecord(resolved)).toBe(true);
    });

    test("resolveProductInfoVariant prefers explicit productProduct when supplied", () => {
        const v1 = makeVariant(801, 80);
        const v2 = makeVariant(802, 80);
        const tmpl = makeTemplate(80, { product_variant_ids: [v1, v2] });
        const models = buildModels({ variants: [v1, v2], templates: [tmpl] });

        expect(resolveProductInfoVariant(tmpl, v2, models)).toBe(v2);
    });

    test("resolveProductInfoVariant returns null when template has no loaded variants", () => {
        const tmpl = makeTemplate(90, { product_variant_ids: [] });
        const models = buildModels({ variants: [], templates: [tmpl] });

        expect(resolveProductInfoVariant(tmpl, false, models)).toBe(null);
    });

    test("resolveSavedProductVariants respects resModel and prevents template/variant ID collisions", () => {
        const unrelatedVariantSameId = makeVariant(42, 999);
        const realVariant = makeVariant(500, 42);
        const tmplWithNoVariants = makeTemplate(42, { product_variant_ids: [] });
        const tmplWithVariant = makeTemplate(42, { product_variant_ids: [realVariant] });

        // Template id=42 with no loaded variants must NOT touch unrelated product.product id=42
        const modelsNoMatch = buildModels({
            variants: [unrelatedVariantSameId],
            templates: [tmplWithNoVariants],
        });
        expect(
            resolveSavedProductVariants(
                { resModel: "product.template", evalContext: { id: 42 } },
                modelsNoMatch
            )
        ).toEqual([]);

        // Template id=42 with realVariant resolves realVariant, not unrelatedVariantSameId
        const modelsWithMatch = buildModels({
            variants: [unrelatedVariantSameId, realVariant],
            templates: [tmplWithVariant],
        });
        expect(
            resolveSavedProductVariants(
                { resModel: "product.template", evalContext: { id: 42 } },
                modelsWithMatch
            )
        ).toEqual([realVariant]);

        // Explicit product.product resModel resolves only product.product id=42
        expect(
            resolveSavedProductVariants(
                { resModel: "product.product", evalContext: { id: 42 } },
                modelsWithMatch
            )
        ).toEqual([unrelatedVariantSameId]);
    });
});
