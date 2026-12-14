/**
 * Helpers for normalizing POS product records before applying product.product
 * price updates (`lst_price`, `standard_price`).
 *
 * Odoo 19's POS UI passes `product.template` records in several places (e.g.
 * `PosStore.getProductInfo(productTemplate, qty, priceExtra, productProduct)`
 * when `productProduct` is `false`, or `editProduct()` saving a template).
 * Calling `record.update({ lst_price, ... })` on a `product.template` throws
 * `The field 'lst_price' does not exist in model 'product.template'`.
 */

function isIterableCollection(value) {
    return Boolean(value && typeof value !== "string" && typeof value[Symbol.iterator] === "function");
}

export function isProductTemplateRecord(record) {
    return Boolean(record && record.model?.name === "product.template");
}

export function isProductVariantRecord(record) {
    if (!record?.id) {
        return false;
    }
    if (record.model?.name) {
        return record.model.name === "product.product";
    }
    return !isIterableCollection(record.product_variant_ids);
}

function getAllProductVariants(models) {
    const productModel = models?.["product.product"];
    if (!productModel) {
        return [];
    }
    if (typeof productModel.getAll === "function") {
        return productModel.getAll();
    }
    if (typeof productModel.readAll === "function") {
        return productModel.readAll();
    }
    return Array.isArray(productModel) ? productModel : [];
}

function resolveTemplateVariants(template, models, addVariant) {
    const productModel = models?.["product.product"];
    const linked = isIterableCollection(template.product_variant_ids)
        ? template.product_variant_ids
        : [];
    let found = false;
    for (const entry of linked) {
        if (entry && typeof entry === "object" && entry.id) {
            if (addVariant(entry)) {
                found = true;
            }
        } else if (typeof entry === "number" && productModel?.get) {
            const loaded = productModel.get(entry);
            if (loaded && addVariant(loaded)) {
                found = true;
            }
        }
    }
    if (found) {
        return;
    }
    for (const variant of getAllProductVariants(models)) {
        const tmplId = variant?.product_tmpl_id?.id || variant?.product_tmpl_id;
        if (tmplId === template.id) {
            addVariant(variant);
        }
    }
}

/**
 * Resolve any mix of `product.product` and `product.template` records into a
 * deduplicated array of `product.product` records.
 */
export function resolveProductVariantRecords(products, models = null) {
    const resolved = [];
    const seenIds = new Set();

    const addVariant = (variant) => {
        if (!isProductVariantRecord(variant)) {
            return false;
        }
        if (!seenIds.has(variant.id)) {
            seenIds.add(variant.id);
            resolved.push(variant);
        }
        return true;
    };

    for (const item of products || []) {
        if (!item?.id) {
            continue;
        }
        if (
            isProductTemplateRecord(item) ||
            (!item.model?.name && isIterableCollection(item.product_variant_ids))
        ) {
            resolveTemplateVariants(item, models, addVariant);
            continue;
        }
        addVariant(item);
    }

    return resolved;
}

/**
 * Resolve the `product.product` variant to refresh in `getProductInfo()`.
 * Returns `null` if no variant is loaded rather than falling back to the
 * `product.template` record.
 */
export function resolveProductInfoVariant(productTemplate, productProduct = false, models = null) {
    if (isProductVariantRecord(productProduct)) {
        return productProduct;
    }
    if (!productTemplate?.id) {
        return null;
    }
    if (productTemplate.model?.name === "product.product") {
        return productTemplate;
    }
    if (
        isProductTemplateRecord(productTemplate) ||
        isIterableCollection(productTemplate.product_variant_ids)
    ) {
        const templateRef = {
            id: productTemplate.id,
            product_variant_ids: productTemplate.product_variant_ids,
            model: { name: "product.template" },
        };
        const variants = resolveProductVariantRecords([templateRef], models);
        return variants[0] || null;
    }
    return isProductVariantRecord(productTemplate) ? productTemplate : null;
}

/**
 * Resolve the `product.product` records to refresh after `editProduct()` saves
 * a form record, respecting `record.resModel` so `product.template` IDs never
 * collide with unrelated `product.product` IDs.
 */
export function resolveSavedProductVariants(record, models = null) {
    const recordId = record?.evalContext?.id;
    if (!recordId || !models) {
        return [];
    }
    if (record.resModel === "product.product") {
        const productRecord = models["product.product"]?.get?.(recordId);
        return productRecord ? resolveProductVariantRecords([productRecord], models) : [];
    }
    const templateRecord = models["product.template"]?.get?.(recordId) || {
        id: recordId,
        model: { name: "product.template" },
    };
    return resolveProductVariantRecords([templateRecord], models);
}
