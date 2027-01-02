/**
 * Unified Product Picker & Fast Barcode Scanner Component Engine
 * MWHEBA ERP System
 */
(function(window, $) {
    'use strict';

    var ProductPicker = {
        options: {
            type: 'sale', // 'sale', 'purchase', or 'quotation'
            priceField: 'selling_price',
            currencySymbol: 'ج.م',
            getWarehouseId: function($row) {
                if ($row && $row.length) {
                    var lineWh = $row.find('.item-warehouse-select').val();
                    if (lineWh) return lineWh;
                }
                return $('#id_warehouse').val() || '';
            },
            getSupplierId: function() { return $('#id_supplier').val() || ''; },
            getInvoiceId: function() { return '0'; },
            enableMultiSelect: false,
            showLineDetails: false,
            onProductSelect: null // function($row, product, matchType) {}
        },
        _activePickerRow: null,
        _activeCategory: 'all',
        _activeType: 'all',
        _searchTerm: '',
        _lookupTimeout: null,
        _modalSearchTimeout: null,

        escapeHtml: function(text) {
            if (!text) return '';
            return String(text)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#039;');
        },

        init: function(userOptions) {
            this.options = $.extend({}, this.options, userOptions);
            var savedShowAll = localStorage.getItem('mwheba_picker_show_all');
            if (savedShowAll !== null) {
                this.syncShowAllState(savedShowAll === 'true');
            }
            this.syncCurrencyLock();
            this.bindEvents();
            this.bindItemsContainer();
            this.bindPreSubmitSanitation();
            this.loadInitialStock();
        },

        syncCurrencyLock: function() {
            var hasRowsWithProducts = false;
            $('#items-container .product-id-input').each(function() {
                if ($(this).val()) {
                    hasRowsWithProducts = true;
                    return false;
                }
            });
            
            var $currSelect = $('#id_currency');
            if ($currSelect.length) {
                if (hasRowsWithProducts) {
                    $currSelect.data('is-locked-by-items', true);
                } else {
                    $currSelect.data('is-locked-by-items', false);
                }
            }
        },

        syncShowAllState: function(isChecked) {
            $('.show-all-products-toggle, #show-all-products, #modal-show-all-products, #page-show-all-products').prop('checked', isChecked);
            localStorage.setItem('mwheba_picker_show_all', isChecked ? 'true' : 'false');
        },

        resolveProductPrice: function(p) {
            if (!p) return 0;
            var currencyCode = $('#id_currency').val() || 'EGP';
            var rate = parseFloat($('#id_exchange_rate').val()) || 1.0;
            var isPurchase = (this.options.type === 'purchase');
            var priceType = isPurchase ? 'cost' : 'selling';

            var basePrice = isPurchase ? (p.cost_price !== undefined ? p.cost_price : (p.price || 0)) : (p.selling_price !== undefined ? p.selling_price : (p.price || 0));

            if (!currencyCode || currencyCode === 'EGP') {
                return basePrice;
            }

            if (p.currency_prices && p.currency_prices[currencyCode]) {
                var explicitVal = p.currency_prices[currencyCode][priceType];
                if (explicitVal !== null && explicitVal !== undefined && parseFloat(explicitVal) > 0) {
                    return parseFloat(explicitVal);
                }
            }

            if (rate > 0) {
                var converted = basePrice / rate;
                return parseFloat(converted.toFixed(4));
            }

            return basePrice;
        },

        renderRow: function(itemData, customOptions) {
            itemData = itemData || {};
            var opts = $.extend({}, this.options, customOptions || {});
            var self = this;
            
            var isSalesRepOnly = $('#django-sales-form-data').data('is-sales-rep-only') === true;
            var priceReadonly = (isSalesRepOnly && opts.type === 'sale') ? 'readonly' : '';
            var currencySymbol = opts.currencySymbol || 'ج.م';
            var isPurchase = (opts.type === 'purchase');
            var isServiceType = (opts.allowedItemTypes === 'services');
            var isBatchVoucher = (opts.type === 'batch_voucher' || opts.type === 'voucher');
            var canEditUnitCost = (opts.canEditUnitCost === true);
            
            var labelProductText = isServiceType ? 'الخدمة' : (isPurchase ? 'المنتج / الصنف' : 'المنتج / الخدمة');
            var priceFieldName = 'unit_price[]';

            var itemId = itemData.item_id || itemData.id || '';
            var productId = itemData.product_id || (itemData.product ? itemData.product.id : (itemData.id && !itemData.product_id ? itemData.id : ''));
            var variantId = itemData.variant_id || (itemData.variant ? itemData.variant.id : '');
            var unitId = itemData.unit_id || (itemData.unit ? itemData.unit.id : '');
            var productCode = itemData.code || itemData.sku || '';
            var unitPrice = (itemData.price !== undefined && itemData.price !== null) ? itemData.price : (itemData.unit_price || itemData.unit_cost || 0);
            var qty = itemData.quantity || itemData.ordered_qty || 1;
            var itemDisc = itemData.discount || 0;

            var productName = itemData.name || (productId ? 'منتج #' + productId : 'اختر المنتج...');
            var productStock = itemData.stock || 0;
            var productPrice = unitPrice;
            var isService = itemData.is_service === true || itemData.is_service === "true";

            if (window._allProducts && productId) {
                var found = window._allProducts.find(function(p) { return String(p.id) === String(productId); });
                if (found) {
                    productName = found.name;
                    productStock = found.stock;
                    var resolvedP = self.resolveProductPrice(found);
                    productPrice = resolvedP;
                    if (!itemData.price && !itemData.unit_price && !itemData.unit_cost) {
                        unitPrice = resolvedP;
                    }
                    isService = found.is_service === true || found.is_service === "true";
                    if (!productCode && (found.code || found.sku)) {
                        productCode = found.code || found.sku;
                    }
                }
            }

            var taxRate = (itemData.tax_rate !== undefined && itemData.tax_rate !== null) ? itemData.tax_rate : 14.0;
            var isTaxable = itemData.is_taxable !== undefined ? itemData.is_taxable : (!itemData.is_tax_exempt && parseFloat(taxRate) > 0);
            var taxBadgeHtml = isTaxable && parseFloat(taxRate) > 0 
                ? '<span class="tax-info-badge badge bg-info-subtle text-info border ms-1" style="font-size:0.68rem;">' + taxRate + '% ض.ق.م</span>'
                : '<span class="tax-info-badge badge bg-light text-muted border ms-1" style="font-size:0.68rem;">معفى</span>';

            var itemTotal = itemData.total !== undefined ? itemData.total : (itemData.total_price !== undefined ? itemData.total_price : ((qty * unitPrice) - itemDisc));

            var removeBtn = (opts.showRemoveButton !== false)
                ? '<a href="javascript:void(0)" class="remove-item" title="إزالة البند"><i class="fas fa-times-circle"></i></a>'
                : '';

            var costPriceBase = itemData.cost_price_base !== undefined ? itemData.cost_price_base : (itemData.cost_price !== undefined ? itemData.cost_price : (itemData.cost !== undefined ? itemData.cost : ''));
            var costPrice = itemData.cost_price !== undefined ? itemData.cost_price : (itemData.cost !== undefined ? itemData.cost : '');
            var uomFactor = itemData.uom_factor !== undefined ? itemData.uom_factor : (itemData.conversion_factor || 1.0);

            var itemDetails = itemData.details || '';
            var showLineDetails = (opts.showLineDetails === true || opts.showLineDetails === 'true');
            var detailsHtml = '<div class="item-details-wrapper mt-1 ' + (showLineDetails || itemDetails ? '' : 'd-none') + '">' +
                '<textarea name="details[]" class="form-control form-control-sm item-details-textarea" rows="1" placeholder="تفاصيل ومواصفات البند (اختياري)..." style="font-size: 0.75rem; resize: vertical; min-height: 26px; border-color: var(--border-color);">' + self.escapeHtml(itemDetails) + '</textarea>' +
            '</div>';

            var $row;
            if (isBatchVoucher) {
                $row = $('<div class="item-row row g-2 align-items-center">' +
                    '<input type="hidden" name="item_id[]" class="item-id-input" value="' + itemId + '">' +
                    '<input type="hidden" name="tax_rate[]" class="item-tax-rate" value="' + taxRate + '">' +
                    '<input type="hidden" name="is_taxable[]" class="item-is-taxable" value="' + (isTaxable ? 'true' : 'false') + '">' +
                    '<div class="col-12 col-md-2">' +
                        '<label class="form-label form-label-sm product-code-label">الكود / الباركود</label>' +
                        '<input type="text" class="form-control form-control-sm product-code-input" placeholder="الكود / الباركود" value="' + productCode + '">' +
                    '</div>' +
                    '<div class="col-12 col-md-4">' +
                        '<div class="product-header-row d-flex align-items-center mb-1 justify-content-between">' +
                            '<label class="form-label form-label-sm product-label product-header required-field mb-0">المنتج <span class="text-danger">*</span></label>' +
                            '<div>' + taxBadgeHtml + '<span class="stock-info ms-1"></span></div>' +
                        '</div>' +
                        '<button type="button" class="product-picker-btn"><span class="' + (productId ? 'selected-text' : 'placeholder-text text-muted') + '">' + productName + '</span><i class="fas fa-th-large text-muted small"></i></button>' +
                        detailsHtml +
                        '<input type="hidden" name="product[]" class="product-id-input" value="' + productId + '" data-price="' + productPrice + '" data-stock="' + productStock + '" data-is-service="' + isService + '" data-cost-base="' + costPriceBase + '" data-cost="' + costPrice + '" data-uom-factor="' + uomFactor + '" required>' +
                        '<input type="hidden" name="variant[]" class="variant-id-input" value="' + variantId + '">' +
                        '<input type="hidden" name="unit[]" class="unit-id-input" value="' + unitId + '">' +
                    '</div>' +
                    '<div class="col-6 col-md-2"><label class="form-label form-label-sm required-field">الكمية <span class="text-danger">*</span></label><input type="number" name="quantity[]" class="form-control form-control-sm quantity text-center" min="1" step="1" value="' + qty + '" required></div>' +
                    '<div class="col-6 col-md-2"><label class="form-label form-label-sm">تكلفة الوحدة</label><input type="text" inputmode="decimal" name="unit_cost[]" class="form-control form-control-sm unit-cost' + (canEditUnitCost ? '' : ' bg-light') + ' text-center" value="' + unitPrice + '"' + (canEditUnitCost ? '' : ' readonly') + '></div>' +
                    '<div class="col-6 col-md-2"><label class="form-label form-label-sm">الإجمالي</label><div class="input-group input-group-sm"><input type="text" class="form-control form-control-sm item-total text-center" value="' + itemTotal + '" readonly><span class="input-group-text px-1">' + currencySymbol + '</span></div></div>' +
                    removeBtn +
                '</div>');
            } else {
                var whList = window._transactionWarehouses || [];
                var defaultWhId = $('#id_warehouse').val() || (whList.length > 0 ? whList[0].id : '');
                var whId = itemData.warehouse_id || itemData.warehouse || defaultWhId || '';
                var whOptionsHtml = '';
                if (itemData.warehouse_stocks && itemData.warehouse_stocks.length > 0) {
                    var availableWs = itemData.warehouse_stocks.filter(function(ws) { return parseFloat(ws.available_quantity || 0) > 0; });
                    if (availableWs.length > 0) {
                        var targetWh = availableWs.find(function(ws) { return String(ws.warehouse_id) === String(whId); }) ? whId : availableWs[0].warehouse_id;
                        whId = targetWh;
                        availableWs.forEach(function(ws) {
                            var isSel = (String(ws.warehouse_id) === String(targetWh));
                            whOptionsHtml += '<option value="' + ws.warehouse_id + '" data-stock="' + ws.available_quantity + '" ' + (isSel ? 'selected' : '') + '>' + ws.warehouse_name + ' (رصيد: ' + ws.available_quantity + ')</option>';
                        });
                    } else {
                        var pStk = parseFloat(itemData.stock || 0);
                        if (pStk > 0) {
                            whOptionsHtml = '<option value="' + whId + '" data-stock="' + pStk + '" selected>المخزن (رصيد: ' + pStk + ')</option>';
                        } else {
                            whOptionsHtml = '<option value="" data-stock="0" disabled selected>لا يوجد مخزون متاح بأي مخزن</option>';
                        }
                    }
                }

                var hasProduct = Boolean(productId);
                var showWhSelect = (!isPurchase && !isServiceType && !isService && hasProduct);

                var whSelectHtml = (!isPurchase && !isServiceType) ? (
                    '<div class="warehouse-select-wrapper mt-1 d-flex align-items-center gap-1 ' + (showWhSelect ? '' : 'd-none') + '">' +
                        '<i class="fas fa-warehouse text-muted" style="font-size: 0.72rem;" title="المخزن"></i>' +
                        '<select name="warehouse[]" class="form-select form-select-sm item-warehouse-select" tabindex="-1" style="font-size: 0.75rem; padding: 1px 4px; height: 24px; border-radius: 4px;">' +
                            whOptionsHtml +
                        '</select>' +
                        '<span class="item-wh-stock badge bg-light text-dark border" style="font-size: 0.68rem;" title="الرصيد المتاح بالمخزن"></span>' +
                        '<button type="button" class="btn btn-xs btn-outline-warning btn-split-item d-none" tabindex="-1" title="توزيع الكمية على المخازن" style="font-size: 0.65rem; padding: 1px 4px; white-space: nowrap;">' +
                            '<i class="fas fa-code-branch"></i> تقسيم' +
                        '</button>' +
                    '</div>'
                ) : '';

                $row = $('<div class="item-row row g-2 align-items-center">' +
                    '<input type="hidden" name="item_id[]" class="item-id-input" value="' + itemId + '">' +
                    '<input type="hidden" name="tax_rate[]" class="item-tax-rate" value="' + taxRate + '">' +
                    '<input type="hidden" name="is_taxable[]" class="item-is-taxable" value="' + (isTaxable ? 'true' : 'false') + '">' +
                    '<div class="col-12 col-md-2">' +
                        '<label class="form-label form-label-sm product-code-label">الكود / الباركود</label>' +
                        '<input type="text" class="form-control form-control-sm product-code-input" placeholder="الكود / الباركود" value="' + productCode + '">' +
                    '</div>' +
                    '<div class="col-12 col-md-3">' +
                        '<div class="product-header-row d-flex align-items-center mb-1 justify-content-between">' +
                            '<label class="form-label form-label-sm product-label product-header required-field mb-0">' + labelProductText + '</label>' +
                            '<div>' + taxBadgeHtml + '<span class="stock-info ms-1"></span></div>' +
                        '</div>' +
                        '<button type="button" class="product-picker-btn"><span class="' + (productId ? 'selected-text' : 'placeholder-text text-muted') + '">' + productName + '</span><i class="fas fa-th-large text-muted small"></i></button>' +
                        whSelectHtml +
                        detailsHtml +
                        '<input type="hidden" name="product[]" class="product-id-input" value="' + productId + '" data-price="' + productPrice + '" data-stock="' + productStock + '" data-is-service="' + isService + '" data-cost-base="' + costPriceBase + '" data-cost="' + costPrice + '" data-uom-factor="' + uomFactor + '" required>' +
                        '<input type="hidden" name="variant[]" class="variant-id-input" value="' + variantId + '">' +
                        '<input type="hidden" name="unit[]" class="unit-id-input" value="' + unitId + '">' +
                    '</div>' +
                    '<div class="col-6 col-md-2"><label class="form-label form-label-sm required-field">' + (isPurchase ? 'الكمية المطلوبة' : 'الكمية') + '</label><input type="number" name="quantity[]" class="form-control form-control-sm quantity" min="0.0001" step="0.0001" value="' + qty + '" required></div>' +
                    '<div class="col-6 col-md-2"><label class="form-label form-label-sm required-field">' + (isPurchase ? 'سعر الشراء' : 'سعر الوحدة') + '</label><input type="number" step="0.0001" name="' + priceFieldName + '" class="form-control form-control-sm unit-price" value="' + unitPrice + '" required ' + priceReadonly + '></div>' +
                    '<div class="col-6 col-md-1">' +
                        '<div class="discount-header-row d-flex align-items-center mb-1 justify-content-center">' +
                            '<label class="form-label form-label-sm discount-label mb-0">الخصم</label>' +
                            '<span class="discount-rule-info discount-rule-badge"></span>' +
                        '</div>' +
                        '<input type="number" name="discount[]" class="form-control form-control-sm item-discount" min="0" step="0.01" value="' + itemDisc + '">' +
                    '</div>' +
                    '<div class="col-6 col-md-2"><label class="form-label form-label-sm">الإجمالي</label><div class="input-group input-group-sm"><input type="text" class="form-control form-control-sm item-total" value="' + itemTotal + '" readonly><span class="input-group-text px-1">' + currencySymbol + '</span></div></div>' +
                    removeBtn +
                '</div>');
            }

            if (itemData.warehouse_stocks && itemData.warehouse_stocks.length > 0) {
                $row.data('warehouse-stocks', itemData.warehouse_stocks);
                var matchedWh = itemData.warehouse_stocks.find(function(ws) { return String(ws.warehouse_id) === String(whId); });
                if (matchedWh) {
                    productStock = matchedWh.available_quantity;
                    $row.find('.item-wh-stock').text('متاح: ' + productStock);
                    $row.find('.product-id-input').attr('data-stock', productStock);
                }
            }

            if (productId && typeof this.renderStockState === 'function') {
                this.renderStockState($row, {
                    stock: productStock,
                    is_service: isService,
                    quantity: qty,
                    unit_name: itemData.unit_name || ''
                }, isPurchase ? 'purchase' : 'sale');
            }

            return $row;
        },

        renderItems: function(container, items, customOptions) {
            var $container = $(container);
            $container.empty();
            if (!items || !Array.isArray(items)) return;

            var self = this;
            items.forEach(function(item, index) {
                var opts = $.extend({}, customOptions, { showRemoveButton: index > 0 });
                var $row = self.renderRow(item, opts);
                $container.append($row);
            });

            if (typeof window.bindEventHandlers === 'function') {
                window.bindEventHandlers();
            }
            if (typeof window.calculateTotals === 'function') {
                window.calculateTotals();
            }
        },

        // إطار عمل موحد لإدارة جدول البنود (إضافة، حذف، استنساخ وتطهير صفوف)
        bindItemsContainer: function() {
            var self = this;

            // إضافة بند جديد عند النقر على #add-item
            $(document).off('click.productPickerAdd', '#add-item').on('click.productPickerAdd', '#add-item', function(e) {
                e.preventDefault();
                var $container = $('#items-container');
                var $lastRow = $container.find('.item-row:last-child');
                
                // حماية من التكرار الفارغ: إذا كان الصف الأخير فارغاً، يتم توجيه مؤشر الكتابة إليه
                if ($lastRow.length) {
                    var lastProductId = $lastRow.find('.product-id-input').val();
                    var lastCode = $lastRow.find('.product-code-input').val();
                    if (!lastProductId && (!lastCode || lastCode.trim() === '')) {
                        $lastRow.find('.product-code-input').focus();
                        return;
                    }
                }

                var $newRow = self.renderRow({}, { showRemoveButton: true });

                // دعم تحديث Django Formset TOTAL_FORMS إن وجد
                var $totalForms = $('#id_items-TOTAL_FORMS, input[name$="-TOTAL_FORMS"]');
                if ($totalForms.length) {
                    var count = $container.find('.item-row').length;
                    $totalForms.val(count + 1);
                }

                $container.append($newRow);

                if (typeof window.bindEventHandlers === 'function') {
                    window.bindEventHandlers();
                }

                if (typeof window.calculateTotals === 'function') {
                    window.calculateTotals();
                }

                if (typeof self.options.onRowAdded === 'function') {
                    self.options.onRowAdded($newRow);
                }

                self.syncCurrencyLock();

                setTimeout(function() {
                    $newRow.find('.product-code-input').focus();
                }, 100);
            });

            // إزالة بند عند النقر على .remove-item
            $(document).off('click.productPickerRemove', '.remove-item').on('click.productPickerRemove', '.remove-item', function(e) {
                e.preventDefault();
                var $container = $('#items-container');
                if ($container.find('.item-row').length > 1) {
                    var $row = $(this).closest('.item-row');
                    $row.remove();

                    // تحديث TOTAL_FORMS لـ Django Formset
                    var $totalForms = $('#id_items-TOTAL_FORMS, input[name$="-TOTAL_FORMS"]');
                    if ($totalForms.length) {
                        $totalForms.val($container.find('.item-row').length);
                    }

                    if (typeof window.calculateTotals === 'function') {
                        window.calculateTotals();
                    }

                    self.syncCurrencyLock();

                    if (typeof self.options.onRowRemoved === 'function') {
                        self.options.onRowRemoved();
                    }
                } else {
                    if (typeof toastr !== 'undefined') {
                        toastr.warning('يجب الإبقاء على بند واحد على الأقل في الفاتورة');
                    }
                }
            });

            // تفاعل شارة المخزون فورياً مع أي تغيير في حقل الكمية عبر كافة النماذج
            $(document).off('input.productPickerQty change.productPickerQty keyup.productPickerQty', '#items-container .quantity, .item-row .quantity, input[name^="quantity"]').on('input.productPickerQty change.productPickerQty keyup.productPickerQty', '#items-container .quantity, .item-row .quantity, input[name^="quantity"]', function() {
                var $row = $(this).closest('.item-row');
                var $idInput = $row.find('.product-id-input');
                var productId = $idInput.val();
                if (!productId) return;

                var isService = $idInput.attr('data-is-service') === 'true' || 
                                $idInput.attr('data-is-service') === true || 
                                $idInput.data('is-service') === true;
                var stock = parseInt($idInput.attr('data-stock') !== undefined ? $idInput.attr('data-stock') : ($idInput.data('stock') || 0));
                if (isNaN(stock)) stock = 0;
                var qty = parseFloat($(this).val()) || 0;

                self.renderStockState($row, {
                    stock: stock,
                    is_service: isService,
                    quantity: qty
                }, self.options.type);
            });
        },

        // تنظيف وتخليص جدول البنود من الصفوف الفارغة الأخيرة تلقائياً
        sanitizeTrailingEmptyRows: function() {
            var $container = $('#items-container');
            if (!$container.length) return;
            
            var $rows = $container.find('.item-row');
            while ($rows.length > 1) {
                var $lastRow = $rows.last();
                var lastProductId = $lastRow.find('.product-id-input').val();
                var lastCode = $lastRow.find('.product-code-input').val();
                if (!lastProductId && (!lastCode || lastCode.trim() === '')) {
                    $lastRow.remove();
                    $rows = $container.find('.item-row');
                } else {
                    break;
                }
            }

            // تحديث TOTAL_FORMS لـ Django Formset
            var $totalForms = $('#id_items-TOTAL_FORMS, input[name$="-TOTAL_FORMS"]');
            if ($totalForms.length) {
                $totalForms.val($container.find('.item-row').length);
            }

            if (typeof window.calculateTotals === 'function') {
                window.calculateTotals();
            }
        },

        bindPreSubmitSanitation: function() {
            var self = this;

            // تنفيذ التنظيف وتأكيد إرسال قيمة العملة حتى لو كانت معطلة بالواجهة
            $(document).off('click.productPickerSanitizeSubmit', 'button[type="submit"], input[type="submit"]').on('click.productPickerSanitizeSubmit', 'button[type="submit"], input[type="submit"]', function() {
                self.sanitizeTrailingEmptyRows();
                $('#id_currency').prop('disabled', false);
            });

            $(document).off('submit.productPickerSanitizeForm', 'form:has(#items-container)').on('submit.productPickerSanitizeForm', 'form:has(#items-container)', function() {
                self.sanitizeTrailingEmptyRows();
                $('#id_currency').prop('disabled', false);
            });
        },

        bindEvents: function() {
            var self = this;

            // 1. فتح المودال عند النقر على زر اختيار المنتج
            $(document).off('click.productPicker', '.product-picker-btn').on('click.productPicker', '.product-picker-btn', function() {
                self._activePickerRow = $(this).closest('.item-row');
                self._activeCategory = 'all';
                self._activeType = 'all';
                self._searchTerm = '';

                $('#picker-search').val('');
                var typeRadioAll = document.getElementById('type-all');
                if (typeRadioAll) typeRadioAll.checked = true;

                $('#categoryTabs .nav-link').removeClass('active');
                $('#categoryTabs .nav-link[data-category="all"]').addClass('active');

                // استرجاع حالة زر "إظهار كافة المنتجات" الحالية المحفوظة ومزامنتها
                var savedShowAll = localStorage.getItem('mwheba_picker_show_all');
                if (savedShowAll !== null) {
                    self.syncShowAllState(savedShowAll === 'true');
                }

                self.loadModalProducts();
                var modalEl = document.getElementById('productPickerModal');
                if (modalEl) {
                    var modal = bootstrap.Modal.getInstance(modalEl) || new bootstrap.Modal(modalEl);
                    modal.show();
                }
            });

            // 2. الفوكس التلقائي على حقل البحث عند اكتمال ظهور المودال
            $(document).off('shown.bs.modal.productPicker', '#productPickerModal').on('shown.bs.modal.productPicker', '#productPickerModal', function() {
                $('#picker-search').focus().select();
            });

            // 3. التبديل بين التصنيفات داخل المودال
            $(document).off('click.productPicker', '#categoryTabs .nav-link').on('click.productPicker', '#categoryTabs .nav-link', function(e) {
                e.preventDefault();
                $('#categoryTabs .nav-link').removeClass('active');
                $(this).addClass('active');
                self._activeCategory = $(this).data('category');
                self.loadModalProducts();
            });

            // 4. تغيير نوع البند (المنتجات / الخدمات) عبر أزرار الراديو
            $(document).off('change.productPicker', 'input[name="picker-type"]').on('change.productPicker', 'input[name="picker-type"]', function() {
                self._activeType = $(this).val();
                self._activeCategory = 'all';
                $('#categoryTabs .nav-link').removeClass('active');
                $('#categoryTabs .nav-link[data-category="all"]').addClass('active');
                self.loadModalProducts();
            });

            // 5. البحث الفوري داخل المودال
            $(document).off('input.productPicker', '#picker-search').on('input.productPicker', '#picker-search', function() {
                self._searchTerm = $(this).val().trim().toLowerCase();
                self.loadModalProducts();
            });

            // 6. اختيار منتج من شبكة الكروت في المودال
            $(document).off('click.productPicker', '.product-card').on('click.productPicker', '.product-card', function(e) {
                // إذا تم النقر على checkbox التحديد المتعدد، لا نغلق المودال
                if ($(e.target).is('.picker-card-checkbox') || $(e.target).closest('.picker-checkbox-wrapper').length) {
                    return;
                }

                var $card = $(this);
                if (!self._activePickerRow) return;

                var pRaw = $card.data('product-data') || {};
                var product = $.extend({}, pRaw, {
                    id: $card.data('id'),
                    name: $card.data('name'),
                    code: $card.data('code') || '',
                    price: $card.data('price'),
                    selling_price: $card.data('price'),
                    cost_price: parseFloat($card.data('cost') || 0),
                    cost_price_base: parseFloat($card.data('cost-base') !== undefined ? $card.data('cost-base') : ($card.data('cost') || 0)),
                    uom_factor: parseFloat($card.data('uom-factor') || 1.0),
                    discount_amount: parseFloat($card.data('discount-amount') || 0),
                    discount_percentage: parseFloat($card.data('discount-percentage') || 0),
                    rule_name: $card.data('rule-name') || '',
                    is_below_cost: $card.data('is-below-cost') === true || $card.data('is-below-cost') === "true",
                    stock: parseFloat($card.data('stock') || 0),
                    is_service: $card.data('is-service') === true || $card.data('is-service') === "true",
                    variant_id: $card.data('variant-id') || '',
                    unit_id: $card.data('unit-id') || '',
                    unit_name: $card.data('unit-name') || '',
                    reorder_point: $card.data('reorder-point') || 0,
                    warehouse_stocks: pRaw.warehouse_stocks || [],
                    suggested_warehouse_id: pRaw.suggested_warehouse_id || null,
                    suggested_warehouse_name: pRaw.suggested_warehouse_name || '',
                    suggested_warehouse_stock: pRaw.suggested_warehouse_stock || 0
                });

                self.applyProductToRow(self._activePickerRow, product, 'modal');

                var modalEl = document.getElementById('productPickerModal');
                if (modalEl) {
                    var modal = bootstrap.Modal.getInstance(modalEl);
                    if (modal) modal.hide();
                }

                var $row = self._activePickerRow;
                self._activePickerRow = null;

                setTimeout(function() {
                    var $qtyInput = $row.find('.quantity');
                    if ($qtyInput.length) $qtyInput.focus().select();
                }, 300);
            });

            // 6.b التحديد المتعدد في المودال (Bulk Multi-Select)
            $(document).off('change.pickerBulkCheck', '.picker-card-checkbox').on('change.pickerBulkCheck', '.picker-card-checkbox', function() {
                var checkedCount = $('.picker-card-checkbox:checked').length;
                var $btn = $('#btn-picker-add-selected');
                var $countBadge = $('#picker-selected-count');

                if (checkedCount > 0) {
                    $btn.removeClass('d-none').html('<i class="fas fa-plus-circle me-1"></i>إضافة (' + checkedCount + ') أصناف');
                    $countBadge.removeClass('d-none').text(checkedCount + ' محدد');
                } else {
                    $btn.addClass('d-none');
                    $countBadge.addClass('d-none');
                }
            });

            $(document).off('click.pickerAddSelected', '#btn-picker-add-selected').on('click.pickerAddSelected', '#btn-picker-add-selected', function(e) {
                e.preventDefault();
                var $checked = $('.picker-card-checkbox:checked');
                if (!$checked.length) return;

                var $container = $('#items-container');
                var isFirstRow = true;

                $checked.each(function() {
                    var $cb = $(this);
                    var $card = $cb.closest('.product-card');
                    var pRaw = $card.data('product-data') || {};
                    var pData = $.extend({}, pRaw, {
                        id: $card.data('id'),
                        name: $card.data('name'),
                        code: $card.data('code') || '',
                        price: $card.data('price'),
                        cost_price: parseFloat($card.data('cost') || 0),
                        cost_price_base: parseFloat($card.data('cost-base') !== undefined ? $card.data('cost-base') : ($card.data('cost') || 0)),
                        uom_factor: parseFloat($card.data('uom-factor') || 1.0),
                        stock: parseFloat($card.data('stock') || 0),
                        is_service: $card.data('is-service') === true || $card.data('is-service') === "true",
                        variant_id: $card.data('variant-id') || '',
                        unit_id: $card.data('unit-id') || '',
                        unit_name: $card.data('unit-name') || '',
                        quantity: 1,
                        warehouse_stocks: pRaw.warehouse_stocks || [],
                        suggested_warehouse_id: pRaw.suggested_warehouse_id || null
                    });

                    var $targetRow = null;
                    if (isFirstRow && self._activePickerRow) {
                        $targetRow = self._activePickerRow;
                        isFirstRow = false;
                    } else {
                        // التحقق مما إذا كان الصف الأخير فارغاً
                        var $lastRow = $container.find('.item-row:last-child');
                        if ($lastRow.length && !$lastRow.find('.product-id-input').val()) {
                            $targetRow = $lastRow;
                        } else {
                            $targetRow = self.renderRow({}, { showRemoveButton: true });
                            $container.append($targetRow);
                        }
                    }

                    self.applyProductToRow($targetRow, pData, 'modal');
                });

                var modalEl = document.getElementById('productPickerModal');
                if (modalEl) {
                    var modal = bootstrap.Modal.getInstance(modalEl);
                    if (modal) modal.hide();
                }

                self._activePickerRow = null;
                if (typeof window.calculateTotals === 'function') {
                    window.calculateTotals();
                }
                if (typeof window.bindEventHandlers === 'function') {
                    window.bindEventHandlers();
                }
            });

            // 7. تغيير إعداد إظهار كافة المنتجات ومزامنة المفتاحين (في الشاشة والمودال)
            $(document).off('change.productPicker', '.show-all-products-toggle, #show-all-products, #modal-show-all-products, #page-show-all-products').on('change.productPicker', '.show-all-products-toggle, #show-all-products, #modal-show-all-products, #page-show-all-products', function() {
                var isChecked = $(this).is(':checked');
                self.syncShowAllState(isChecked);
                if ($('#productPickerModal').hasClass('show')) {
                    self.loadModalProducts();
                }
            });

            // 8. مسار الكيبورد السريع (Fast-Lane Keyboard Flow)
            $(document).off('keydown.enterFocusNext', '#items-container .quantity').on('keydown.enterFocusNext', '#items-container .quantity', function(e) {
                if (e.which === 13 || e.key === 'Enter') {
                    e.preventDefault();
                    var $row = $(this).closest('.item-row');
                    var $nextInput = $row.find('.unit-price:not([readonly]), .unit-cost:not([readonly])');
                    if ($nextInput.length) {
                        $nextInput.focus().select();
                    } else {
                        $('#add-item').trigger('click');
                    }
                }
            });

            $(document).off('keydown.enterFocusNewRow', '#items-container .unit-price, #items-container .unit-cost, #items-container .item-discount').on('keydown.enterFocusNewRow', '#items-container .unit-price, #items-container .unit-cost, #items-container .item-discount', function(e) {
                if (e.which === 13 || e.key === 'Enter') {
                    e.preventDefault();
                    $('#add-item').trigger('click');
                }
            });

            // 9. التنقل بالأسهم و Enter و Escape في حقل الكود / الباركود والقائمة المنسدلة
            $(document).off('keydown.enterCodeInput keydown.codeInputNav', '.product-code-input').on('keydown.codeInputNav', '.product-code-input', function(e) {
                var $input = $(this);
                var $dropdown = $input.parent().find('.code-lookup-dropdown');

                // التنقل بالأسهم و Enter/Escape عند وجود قائمة البحث المنسدلة
                if ($dropdown.length > 0) {
                    var $items = $dropdown.find('.code-lookup-item');
                    if ($items.length > 0) {
                        var currentIndex = $items.filter('.active').index();

                        if (e.key === 'ArrowDown' || e.which === 40) {
                            e.preventDefault();
                            var nextIndex = (currentIndex < 0 || currentIndex >= $items.length - 1) ? 0 : currentIndex + 1;
                            $items.removeClass('active');
                            var $nextItem = $items.eq(nextIndex).addClass('active');
                            if ($nextItem.length && $nextItem[0].scrollIntoView) {
                                $nextItem[0].scrollIntoView({ block: 'nearest' });
                            }
                            return;
                        }

                        if (e.key === 'ArrowUp' || e.which === 38) {
                            e.preventDefault();
                            var prevIndex = (currentIndex <= 0) ? $items.length - 1 : currentIndex - 1;
                            $items.removeClass('active');
                            var $prevItem = $items.eq(prevIndex).addClass('active');
                            if ($prevItem.length && $prevItem[0].scrollIntoView) {
                                $prevItem[0].scrollIntoView({ block: 'nearest' });
                            }
                            return;
                        }

                        if (e.key === 'Escape' || e.which === 27) {
                            e.preventDefault();
                            $dropdown.remove();
                            return;
                        }

                        if (e.key === 'Enter' || e.which === 13) {
                            e.preventDefault();
                            e.stopPropagation();
                            var $activeItem = $items.filter('.active');
                            if (!$activeItem.length) {
                                $activeItem = $items.first();
                            }
                            if ($activeItem.length) {
                                $activeItem.trigger('click');
                            } else {
                                $dropdown.remove();
                            }
                            return;
                        }
                    }
                }

                // ضغط Enter في حقل الكود عند عدم وجود القائمة المنسدلة
                if (e.which === 13 || e.key === 'Enter') {
                    e.preventDefault();
                    e.stopPropagation();
                    var query = $input.val().trim();
                    var $row = $input.closest('.item-row');

                    if (query === '') {
                        // كود فارغ -> فتح المودال فوراً بدون إرسال النموذج
                        self._activePickerRow = $row;
                        self._activeCategory = 'all';
                        self._activeType = 'all';
                        self._searchTerm = '';
                        $('#picker-search').val('');
                        var modalEl = document.getElementById('productPickerModal');
                        if (modalEl) {
                            var modal = bootstrap.Modal.getOrCreateInstance(modalEl);
                            modal.show();
                            self.loadModalProducts();
                        }
                        return;
                    }

                    // إجراء بحث صريح فوري والتطابق السريع
                    self.performCodeLookup($row, query, true);
                }
            });

            // 8. البحث المباشر في حقل الباركود / الكود بجدول البنود
            $(document).off('input.productPicker', '.product-code-input').on('input.productPicker', '.product-code-input', function() {
                var $input = $(this);
                var query = $input.val().trim();
                var $row = $input.closest('.item-row');

                $input.removeClass('is-valid is-invalid');

                if (query === '') {
                    self.clearRowProductData($row);
                    return;
                }

                clearTimeout(self._lookupTimeout);
                self._lookupTimeout = setTimeout(function() {
                    self.performCodeLookup($row, query, false);
                }, 300);
            });

            // 9. التحقق عند مغادرة حقل الباركود
            $(document).off('blur.productPicker', '.product-code-input').on('blur.productPicker', '.product-code-input', function() {
                var $input = $(this);
                var query = $input.val().trim();
                var $row = $input.closest('.item-row');

                if (query !== '' && !$input.hasClass('is-valid')) {
                    self.performCodeLookup($row, query, true, true);
                }
            });

            // 10. تفريغ البنود عند تغيير المخزن
            $(document).off('change.productPicker', '#id_warehouse').on('change.productPicker', '#id_warehouse', function() {
                var firstRow = $('#items-container .item-row:first');
                $('#items-container .item-row:not(:first)').remove();
                self.clearRowProductData(firstRow);
                self.syncCurrencyLock();
                if (typeof window.calculateTotals === 'function') {
                    window.calculateTotals();
                }
            });

            // 11. إغلاق قائمة البحث السريعة المنسدلة عند النقر خارجها
            $(document).off('click.productPickerDismissCodeDropdown').on('click.productPickerDismissCodeDropdown', function(e) {
                if (!$(e.target).closest('.code-lookup-wrapper').length) {
                    $('.code-lookup-dropdown').remove();
                }
            });

            // 12. الاستماع لتغيير العملة وإدارة القفل والتحديث الديناميكي
            $(document).off('change.productPickerCurrency', '#id_currency').on('change.productPickerCurrency', '#id_currency', function() {
                var $curr = $(this);
                var newCurrencyId = $curr.val();
                
                var hasRowsWithProducts = false;
                $('#items-container .product-id-input').each(function() {
                    if ($(this).val()) {
                        hasRowsWithProducts = true;
                        return false;
                    }
                });

                if (hasRowsWithProducts) {
                    var msg = 'لا يمكن تغيير العملة أثناء وجود بنود في الجدول. يرجى مسح كافة البنود أولاً لتمكين تغيير العملة.';
                    if (typeof toastr !== 'undefined') {
                        toastr.warning(msg);
                    } else {
                        alert(msg);
                    }
                    var prevVal = $curr.data('previous-val') || '';
                    if (prevVal) {
                        $curr.val(prevVal).trigger('change.select2');
                    }
                    return false;
                }

                $curr.data('previous-val', newCurrencyId);

                var $opt = $curr.find('option:selected');
                var symbol = $opt.data('symbol') || $opt.data('code') || 'ج.م';
                var isFunctional = $opt.data('is-functional') === true || $opt.data('is-functional') === "true";
                var rate = parseFloat($opt.data('rate')) || 1.0;

                self.options.currencySymbol = symbol;
                $('.item-total').next('.input-group-text').text(symbol);
                $('#id_discount_type option[value="fixed"], select[name="discount_type"] option[value="fixed"]').text(symbol);
                $('#exchange_rate_container').toggleClass('d-none', isFunctional);
                $('#id_exchange_rate').val(rate.toFixed(6));

                if (typeof window.calculateTotals === 'function') {
                    window.calculateTotals();
                }
            });
        },

        // البحث الفوري عن الكود / الباركود
        performCodeLookup: function($row, query, isExactRequest, isBlur) {
            var self = this;
            var $input = $row.find('.product-code-input');
            var warehouseId = (typeof self.options.getWarehouseId === 'function') ? self.options.getWarehouseId($row) : ($('#id_warehouse').val() || '');
            var invoiceId = self.options.getInvoiceId();
            var currencyId = $('#id_currency').val() || '';
            var supplierId = self.options.getSupplierId();

            var lookupType = (self.options.type === 'purchase') ? 'purchase' : 'sale';

            // إزالة أي قائمة بحث منسدلة سابقة
            $input.parent().find('.code-lookup-dropdown').remove();

            if (query.length < 2 && !isExactRequest) {
                return;
            }

            var customerId = (typeof self.options.getCustomerId === 'function') ? self.options.getCustomerId() : ($('#id_customer').val() || '');
            var priceListId = (typeof self.options.getPriceListId === 'function') ? self.options.getPriceListId() : ($('#id_price_list').val() || '');

            $.ajax({
                url: '/products/api/invoice-product-lookup/',
                method: 'GET',
                data: {
                    q: query,
                    exact: isExactRequest ? 'true' : 'false',
                    show_all: 'true',
                    warehouse_id: warehouseId,
                    invoice_id: invoiceId,
                    currency_id: currencyId,
                    supplier_id: supplierId,
                    customer_id: customerId,
                    price_list_id: priceListId,
                    type: lookupType
                },
                success: function(response) {
                    var products = response.products || [];

                    if (products.length === 0) {
                        if (isBlur) {
                            $input.addClass('is-invalid');
                            if (typeof window.showNotification === 'function') {
                                window.showNotification('كود الصنف غير صحيح أو غير متوفر', 'warning');
                            } else if (typeof toastr !== 'undefined') {
                                toastr.warning('كود الصنف غير صحيح أو غير متوفر');
                            }
                        }
                        return;
                    }

                    // في حالة التطابق التام أو الضغط الصريح على Enter (أو نتيجة واحدة مطابقة تماماً)
                    var exactMatch = products.find(function(p) {
                        return (p.code && p.code.toLowerCase() === query.toLowerCase()) ||
                               (p.barcode && p.barcode.toLowerCase() === query.toLowerCase());
                    });

                    if (isExactRequest && (exactMatch || products.length === 1)) {
                        var targetProduct = exactMatch || products[0];
                        var price = self.resolveProductPrice(targetProduct);
                        var product = {
                            id: targetProduct.id,
                            name: targetProduct.name,
                            code: targetProduct.code || targetProduct.sku || query,
                            price: price,
                            cost_price: parseFloat(targetProduct.cost_price || 0),
                            cost_price_base: parseFloat(targetProduct.cost_price_base !== undefined ? targetProduct.cost_price_base : (targetProduct.cost_price || 0)),
                            uom_factor: parseFloat(targetProduct.uom_factor || 1.0),
                            discount_amount: parseFloat(targetProduct.discount_amount || 0),
                            rule_name: targetProduct.rule_name || '',
                            is_below_cost: targetProduct.is_below_cost === true || targetProduct.is_below_cost === "true",
                            stock: targetProduct.stock,
                            is_service: targetProduct.is_service === true || targetProduct.is_service === "true",
                            variant_id: targetProduct.variant_id || '',
                            unit_id: targetProduct.unit_id || '',
                            unit_name: targetProduct.unit_name || '',
                            reorder_point: targetProduct.reorder_point || 0,
                            warehouse_stocks: targetProduct.warehouse_stocks || [],
                            suggested_warehouse_id: targetProduct.suggested_warehouse_id || null,
                            suggested_warehouse_name: targetProduct.suggested_warehouse_name || '',
                            suggested_warehouse_stock: targetProduct.suggested_warehouse_stock || 0
                        };

                        $input.removeClass('is-invalid').addClass('is-valid');
                        self.applyProductToRow($row, product, 'input');
                        setTimeout(function() {
                            var $qtyInput = $row.find('.quantity');
                            if ($qtyInput.length) $qtyInput.focus().select();
                        }, 100);
                        return;
                    }

                    // إظهار قائمة البحث السريعة المنسدلة تحت حقل الكود
                    var $parent = $input.parent();
                    if (!$parent.hasClass('code-lookup-wrapper')) {
                        $parent.addClass('code-lookup-wrapper');
                    }

                    var $dropdown = $('<ul class="code-lookup-dropdown"></ul>');
                    products.slice(0, 8).forEach(function(p, idx) {
                        var price = self.resolveProductPrice(p);
                        var displayPrice = typeof smartFloat === 'function' ? smartFloat(price) : price;
                        var activeClass = (idx === 0) ? ' active' : '';
                        var costBase = p.cost_price_base !== undefined ? p.cost_price_base : (p.cost_price || 0);
                        var costVal = p.cost_price || 0;
                        var uomFact = p.uom_factor || 1.0;
                        var isBelowCost = p.is_below_cost ? 'true' : 'false';
                        var discAmt = p.discount_amount || 0;
                        var ruleNm = p.rule_name || '';

                        var $item = $('<li class="code-lookup-item' + activeClass + '" ' +
                            'data-id="' + p.id + '" ' +
                            'data-name="' + p.name + '" ' +
                            'data-code="' + (p.code || p.sku || '') + '" ' +
                            'data-price="' + price + '" ' +
                            'data-cost="' + costVal + '" ' +
                            'data-cost-base="' + costBase + '" ' +
                            'data-uom-factor="' + uomFact + '" ' +
                            'data-is-below-cost="' + isBelowCost + '" ' +
                            'data-discount-amount="' + discAmt + '" ' +
                            'data-rule-name="' + ruleNm + '" ' +
                            'data-stock="' + p.stock + '" ' +
                            'data-is-service="' + p.is_service + '" ' +
                            'data-variant-id="' + (p.variant_id || '') + '" ' +
                            'data-unit-id="' + (p.unit_id || '') + '" ' +
                            'data-unit-name="' + (p.unit_name || '') + '">' +
                            '<div><span class="code-badge">' + (p.code || p.sku || 'بدون كود') + '</span> <strong class="ms-1">' + p.name + '</strong></div>' +
                            '<span class="badge bg-light text-dark border">' + displayPrice + ' ' + self.options.currencySymbol + '</span>' +
                            '</li>');
                        $item.data('product-data', p);
                        $dropdown.append($item);
                    });

                    $parent.append($dropdown);

                    // تفعيل العنصر الممر عليه بالماوس لمزامنة الماوس مع لوحة المفاتيح
                    $dropdown.find('.code-lookup-item').on('mouseenter', function() {
                        $dropdown.find('.code-lookup-item').removeClass('active');
                        $(this).addClass('active');
                    });

                    // اختيار عنصر من القائمة السريعة عند النقر
                    $dropdown.find('.code-lookup-item').on('mousedown click', function(e) {
                        e.preventDefault();
                        var $item = $(this);
                        var pData = $item.data('product-data') || {};
                        var selectedProduct = $.extend({}, pData, {
                            id: $item.data('id'),
                            name: $item.data('name'),
                            code: $item.data('code'),
                            price: $item.data('price'),
                            cost_price: parseFloat($item.data('cost') || 0),
                            cost_price_base: parseFloat($item.data('cost-base') !== undefined ? $item.data('cost-base') : ($item.data('cost') || 0)),
                            uom_factor: parseFloat($item.data('uom-factor') || 1.0),
                            discount_amount: parseFloat($item.data('discount-amount') || 0),
                            rule_name: $item.data('rule-name') || '',
                            is_below_cost: $item.data('is-below-cost') === true || $item.data('is-below-cost') === "true",
                            stock: parseFloat($item.data('stock') || 0),
                            is_service: $item.data('is-service') === true || $item.data('is-service') === "true",
                            variant_id: $item.data('variant-id') || '',
                            unit_id: $item.data('unit-id') || '',
                            unit_name: $item.data('unit-name') || '',
                            warehouse_stocks: pData.warehouse_stocks || [],
                            suggested_warehouse_id: pData.suggested_warehouse_id || null
                        });

                        $input.removeClass('is-invalid');
                        self.applyProductToRow($row, selectedProduct, 'input');
                        $dropdown.remove();

                        setTimeout(function() {
                            var $qtyInput = $row.find('.quantity');
                            if ($qtyInput.length) $qtyInput.focus().select();
                        }, 100);
                    });
                }
            });
        },

        // تطبيق المنتج المختار على الصف مع حماية التفاصيل عند التغيير (FIN-GAP-019)
        applyProductToRow: function($row, product, matchType) {
            var self = this;
            var currentProductId = $row.find('.product-id-input').val();
            var $detailsTextarea = $row.find('.item-details-textarea');
            var currentDetails = ($detailsTextarea.val() || '').trim();

            // فحص ما إذا كان البند يحتوي على منتج وتفاصيل مسجلة مسبقاً وتم اختيار منتج مختلف
            if (currentProductId && String(currentProductId) !== String(product.id) && currentDetails.length > 0) {
                var prevCode = $row.find('.product-code-input').val();
                if (typeof Swal !== 'undefined') {
                    Swal.fire({
                        title: 'تغيير المنتج للبند',
                        text: 'هذا البند يحتوي على تفاصيل ومواصفات مسجلة مسبقاً. هل ترغب في الاحتفاظ بها للمنتج الجديد أم مسحها؟',
                        icon: 'question',
                        showCancelButton: true,
                        showDenyButton: true,
                        confirmButtonText: 'الاحتفاظ بالتفاصيل',
                        denyButtonText: 'مسح التفاصيل',
                        cancelButtonText: 'إلغاء التغيير',
                        confirmButtonColor: 'var(--primary, #0d6efd)',
                        denyButtonColor: 'var(--danger, #dc3545)',
                        cancelButtonColor: 'var(--secondary, #6c757d)'
                    }).then(function(result) {
                        if (result.isConfirmed) {
                            self._executeApplyProductToRow($row, product, matchType);
                        } else if (result.isDenied) {
                            $detailsTextarea.val('');
                            self._executeApplyProductToRow($row, product, matchType);
                        } else {
                            // إلغاء: التراجع الكامل عن التحديد وإبقاء المنتج السابق وتفاصيله دون أي تعديل
                            if (prevCode) {
                                $row.find('.product-code-input').val(prevCode);
                            }
                        }
                    });
                    return;
                } else {
                    var keep = confirm('هذا البند يحتوي على مواصفات مسجلة. هل ترغب في الاحتفاظ بالتفاصيل للمنتج الجديد؟\n(اضغط "موافق" للاحتفاظ بها، أو "إلغاء" لمسحها)');
                    if (!keep) {
                        $detailsTextarea.val('');
                    }
                    self._executeApplyProductToRow($row, product, matchType);
                    return;
                }
            }

            self._executeApplyProductToRow($row, product, matchType);
        },

        _executeApplyProductToRow: function($row, product, matchType) {
            var self = this;
            $row.find('.product-picker-btn').html('<span class="selected-text">' + product.name + '</span><i class="fas fa-th-large text-muted small"></i>');
            var $codeInput = $row.find('.product-code-input');
            $codeInput.val(product.code);
            if (matchType === 'input' || matchType === 'scan') {
                $codeInput.removeClass('is-invalid').addClass('is-valid');
            } else {
                $codeInput.removeClass('is-valid is-invalid');
            }
            var effectivePrice;
            if (self.options && self.options.priceField === 'cost_price') {
                effectivePrice = (product.cost_price !== undefined && product.cost_price !== null) ? product.cost_price : ((product.price !== undefined && product.price !== null) ? product.price : product.selling_price);
            } else {
                effectivePrice = (product.selling_price !== undefined && product.selling_price !== null) ? product.selling_price : product.price;
            }

            // تحديد الرصيد الفعلي للصنف مع فحص أرصدة المخازن لتفادي التصفير الخاطئ
            var effectiveStock = parseFloat(product.stock !== undefined ? product.stock : 0);
            var whStocks = product.warehouse_stocks || [];
            if ((isNaN(effectiveStock) || effectiveStock <= 0) && whStocks.length > 0) {
                var availWs = whStocks.filter(function(ws) { return parseFloat(ws.available_quantity || 0) > 0; });
                if (availWs.length > 0) {
                    effectiveStock = parseFloat(availWs[0].available_quantity || 0);
                    product.stock = effectiveStock;
                }
            }

            var $idInput = $row.find('.product-id-input');
            $idInput.val(product.id)
                .attr('data-price', effectivePrice)
                .attr('data-stock', effectiveStock)
                .attr('data-is-service', product.is_service)
                .attr('data-cost-base', (product.cost_price_base !== undefined ? product.cost_price_base : (product.cost_price || 0)))
                .attr('data-cost', (product.cost_price !== undefined ? product.cost_price : 0))
                .attr('data-uom-factor', (product.uom_factor !== undefined ? product.uom_factor : 1.0));

            $row.data('warehouse-stocks', product.warehouse_stocks || []);
            $row.data('product-data', product);

            if (product.variant_id) {
                $row.find('.variant-id-input').val(product.variant_id);
            }
            if (product.unit_id) {
                $row.find('.unit-id-input').val(product.unit_id);
            }

            $row.find('.unit-price, .unit-cost').val(effectivePrice !== '' && effectivePrice !== undefined ? (typeof smartFloat === 'function' ? smartFloat(effectivePrice) : effectivePrice) : '');

            // تطبيق الخصم التلقائي إن وجد
            $row.find('.cost-warning-badge').remove();
            var $discInput = $row.find('.item-discount, .discount, input[name="discount[]"]');
            if (product.discount_amount !== undefined && parseFloat(product.discount_amount) > 0) {
                if ($discInput.length) {
                    $discInput.val(typeof smartFloat === 'function' ? smartFloat(product.discount_amount) : product.discount_amount);
                }
                if (product.rule_name) {
                    self.renderDiscountRuleState($row, product.rule_name);
                } else {
                    self.renderDiscountRuleState($row, null);
                }
            } else if ($discInput.length) {
                $discInput.val('0');
                self.renderDiscountRuleState($row, null);
            }
            var isPurchase = (self.options && self.options.type === 'purchase');
            if (product.is_below_cost && !isPurchase) {
                $row.find('.unit-price').after('<small class="cost-warning-badge text-danger d-block" style="font-size:0.7rem;"><i class="fas fa-exclamation-triangle me-1"></i>أقل من التكلفة</small>');
            }

            var isService = product.is_service === true || product.is_service === 'true' || product.is_service === 1;

            // ضبط بيانات الضريبة للصنف المختار
            var taxRate = (product.tax_rate !== undefined && product.tax_rate !== null) ? parseFloat(product.tax_rate) : 14.0;
            var isTaxable = product.is_taxable !== undefined ? Boolean(product.is_taxable) : (!product.is_tax_exempt && taxRate > 0);

            var $taxRateInput = $row.find('.item-tax-rate, input[name="tax_rate[]"]');
            if ($taxRateInput.length) {
                $taxRateInput.val(taxRate);
            } else {
                $row.append('<input type="hidden" name="tax_rate[]" class="item-tax-rate" value="' + taxRate + '">');
            }

            var $isTaxableInput = $row.find('.item-is-taxable, input[name="is_taxable[]"]');
            if ($isTaxableInput.length) {
                $isTaxableInput.val(isTaxable ? 'true' : 'false');
            } else {
                $row.append('<input type="hidden" name="is_taxable[]" class="item-is-taxable" value="' + (isTaxable ? 'true' : 'false') + '">');
            }

            var $taxBadge = $row.find('.tax-info-badge');
            if (!$taxBadge.length) {
                $taxBadge = $('<span class="tax-info-badge badge ms-1" style="font-size:0.68rem;"></span>');
                $row.find('.product-header-row').append($taxBadge);
            }
            if (isTaxable && taxRate > 0) {
                $taxBadge.removeClass('bg-light text-muted').addClass('bg-info-subtle text-info border').text(taxRate + '% ض.ق.م');
            } else {
                $taxBadge.removeClass('bg-info-subtle text-info').addClass('bg-light text-muted border').text('معفى');
            }

            self.renderStockState($row, {
                stock: product.stock,
                is_service: isService,
                quantity: parseFloat($row.find('.quantity').val()) || 1,
                unit_name: product.unit_name || '',
                reorder_point: product.reorder_point || 0
            }, self.options.type);

            if (typeof self.options.onProductSelect === 'function') {
                self.options.onProductSelect($row, product, matchType);
            } else {
                if (typeof window.calculateRowTotal === 'function') {
                    window.calculateRowTotal($row);
                }
            }
        },

        // مسح بيانات الصف عند تفريغ البند
        clearRowProductData: function($row) {
            $row.find('.product-picker-btn').html('<span class="placeholder-text">اختر المنتج</span><i class="fas fa-th-large text-muted small"></i>');
            $row.find('.product-id-input').val('').removeAttr('data-price data-stock data-is-service');
            $row.find('.variant-id-input').val('');
            $row.find('.unit-id-input').val('');
            $row.find('.product-code-input').removeClass('is-valid is-invalid').val('');
            $row.find('.unit-price').val('');
            $row.find('.warehouse-select-wrapper').addClass('d-none');
            $row.find('.item-warehouse-select').empty();
            $row.find('.item-wh-stock').text('');
            $row.find('.btn-split-item').addClass('d-none');
            $row.removeData('warehouse-stocks');
            $row.removeData('product-data');
            this.renderStockState($row, null);
            if (typeof window.calculateRowTotal === 'function') {
                window.calculateRowTotal($row);
            }
        },

        // تنظيف وحجم الصف عند إضافة بند جديد
        resetRow: function($row) {
            this.clearRowProductData($row);
            $row.find('.quantity').val('1');
            $row.find('.item-discount').val('0');
            $row.find('.item-total').val('0');
        },

        // تحميل أجهزة ومحتويات المودال
        loadModalProducts: function() {
            var self = this;
            var warehouseId = (typeof self.options.getWarehouseId === 'function') ? self.options.getWarehouseId(self._activePickerRow) : ($('#id_warehouse').val() || '');
            var supplierId = self.options.getSupplierId();
            var invoiceId = self.options.getInvoiceId();
            var showAll = $('#modal-show-all-products').is(':checked') || $('#show-all-products').is(':checked');

            clearTimeout(self._modalSearchTimeout);
            self._modalSearchTimeout = setTimeout(function() {
                var $grid = $('#products-grid');
                $grid.html('<div class="no-results text-center py-5 text-muted"><span class="spinner-border spinner-border-sm me-2"></span>جاري البحث...</div>');

                var lookupType = self._activeType;
                if (lookupType === 'all') {
                    lookupType = (self.options.type === 'purchase') ? 'purchase' : 'sale';
                }

                var currencyId = $('#id_currency').val() || '';
                var customerId = (typeof self.options.getCustomerId === 'function') ? self.options.getCustomerId() : ($('#id_customer').val() || '');
                var priceListId = (typeof self.options.getPriceListId === 'function') ? self.options.getPriceListId() : ($('#id_price_list').val() || '');

                $.ajax({
                    url: '/products/api/invoice-product-lookup/',
                    method: 'GET',
                    data: {
                        q: self._searchTerm,
                        exact: 'false',
                        warehouse_id: warehouseId,
                        supplier_id: supplierId,
                        customer_id: customerId,
                        price_list_id: priceListId,
                        invoice_id: invoiceId,
                        currency_id: currencyId,
                        type: lookupType,
                        show_all: showAll
                    },
                    success: function(response) {
                        var rawProducts = response.products || [];
                        var isForeign = response.is_foreign === true;
                        self.updateCategoryTabs(rawProducts);

                        var products = rawProducts;
                        if (self._activeCategory !== 'all') {
                            products = products.filter(function(p) {
                                return String(p.category_id) === String(self._activeCategory);
                            });
                        }

                        $grid.empty();
                        $('#picker-selected-count').addClass('d-none');
                        $('#btn-picker-add-selected').addClass('d-none');

                        if (products.length === 0) {
                            $grid.html('<div class="no-results text-center py-5 text-muted"><i class="fas fa-box-open fa-2x mb-2 d-block"></i>لا توجد نتائج</div>');
                            return;
                        }

                        var isPurchase = (self.options.type === 'purchase');

                        products.forEach(function(p) {
                            var price = (self.options.priceField === 'cost_price') ? p.cost_price : p.selling_price;
                            var isService = p.is_service === true || p.is_service === "true" || p.is_service === "True" || p.is_service === 1;

                            // فحص الرصيد الفعلي المتاح عبر كافة المخازن
                            var pStock = parseFloat(p.stock !== undefined ? p.stock : 0);
                            if (p.warehouse_stocks && p.warehouse_stocks.length > 0 && (isNaN(pStock) || pStock <= 0)) {
                                var anyAvail = p.warehouse_stocks.find(function(ws) { return parseFloat(ws.available_quantity || 0) > 0; });
                                if (anyAvail) {
                                    pStock = parseFloat(anyAvail.available_quantity || 0);
                                    p.stock = pStock;
                                }
                            }

                            var stockClass = (!isService && pStock <= 0 && !isPurchase) ? 'out-of-stock' : '';
                            var stockLabel = '';

                            if (isService) {
                                stockLabel = '<span class="product-stock text-success"><i class="fas fa-tools"></i> خدمة</span>';
                            } else if (isPurchase) {
                                stockLabel = '<span class="product-stock text-muted">مخزون: ' + pStock + (p.unit_name ? ' ' + p.unit_name : '') + '</span>';
                            } else {
                                stockLabel = pStock <= 0
                                    ? '<span class="product-stock low-stock">غير متوفر</span>'
                                    : (pStock <= 5
                                        ? '<span class="product-stock low-stock">مخزون: ' + pStock + '</span>'
                                        : '<span class="product-stock">مخزون: ' + pStock + '</span>');
                            }

                            var priceDisplayHtml = '';
                            if (p.price_source === 'NEW_PRICE' || (price <= 0 && p.price_source !== 'PRODUCT_CURRENCY_PRICE')) {
                                priceDisplayHtml = '<span class="product-price text-warning fw-normal" style="font-size: 0.85rem;">غير معرّف <span class="badge bg-secondary ms-1" style="font-size: 0.65rem;">NEW PRICE</span></span>';
                            } else {
                                var displayPrice = typeof smartFloat === 'function' ? smartFloat(price) : price;
                                var badgeHtml = (isForeign && p.price_source === 'PRODUCT_CURRENCY_PRICE') ? '<span class="badge bg-success ms-1" style="font-size: 0.65rem;">سعر معتمد</span>' : '';
                                priceDisplayHtml = '<span class="product-price">' + displayPrice + ' ' + self.options.currencySymbol + badgeHtml + '</span>';
                            }

                            var codeBadge = p.code ? '<div class="product-code text-muted small mb-1" style="font-size: 0.75rem;"><i class="fas fa-barcode me-1 opacity-75"></i>' + p.code + '</div>' : '<div class="product-code text-muted small mb-1" style="font-size: 0.75rem;">&nbsp;</div>';
                            
                            var multiSelectCheckbox = self.options.enableMultiSelect
                                ? '<div class="picker-checkbox-wrapper position-absolute top-0 start-0 m-2"><input type="checkbox" class="form-check-input picker-card-checkbox" data-product-id="' + p.id + '"></div>'
                                : '';

                            var discAttr = ' data-discount-amount="' + (p.discount_amount || 0) + '" data-discount-percentage="' + (p.discount_percentage || 0) + '" data-rule-name="' + (p.rule_name || '') + '" data-is-below-cost="' + (p.is_below_cost ? 'true' : 'false') + '"' +
                                ' data-cost="' + (p.cost_price || 0) + '" data-cost-base="' + (p.cost_price_base !== undefined ? p.cost_price_base : (p.cost_price || 0)) + '" data-uom-factor="' + (p.uom_factor || 1.0) + '"';

                            var $card = $('<div class="col-md-3 col-sm-4 col-6">' +
                                '<div class="product-card position-relative ' + stockClass + '" data-id="' + p.id + '" data-price="' + price + '" data-stock="' + pStock + '" data-name="' + p.name + '" data-is-service="' + isService + '" data-code="' + (p.code || '') + '" data-variant-id="' + (p.variant_id || '') + '" data-unit-id="' + (p.unit_id || '') + '" data-unit-name="' + (p.unit_name || '') + '" data-reorder-point="' + (p.reorder_point || 0) + '"' + discAttr + '>' +
                                    multiSelectCheckbox +
                                    '<div class="product-name">' + p.name + '</div>' +
                                    codeBadge +
                                    '<div class="product-footer">' +
                                        priceDisplayHtml +
                                        stockLabel +
                                    '</div>' +
                                '</div>' +
                            '</div>');
                            $card.find('.product-card').data('product-data', p);
                            $grid.append($card);
                        });
                    }
                });
            }, 300);
        },

        // تحديث تبويبات التصنيفات بناءً على نتائج البحث
        updateCategoryTabs: function(products) {
            var categories = {};
            products.forEach(function(p) {
                if (p.category_id && p.category_name) {
                    categories[p.category_id] = p.category_name;
                }
            });

            var $tabs = $('#categoryTabs');
            var self = this;
            $tabs.find('.nav-item').each(function() {
                var $tab = $(this).find('.nav-link');
                var catId = $tab.data('category');
                if (catId !== 'all') {
                    if (categories[catId]) {
                        $(this).show();
                    } else {
                        $(this).hide();
                    }
                    if ($tab.hasClass('active')) {
                        $tab.removeClass('active');
                        $tabs.find('.nav-link[data-category="all"]').addClass('active');
                        self._activeCategory = 'all';
                    }
                }
            });
        },

        // الدالة المركزية لرسم وتحديث رصيد المخزون وحالة البند
        renderStockState: function($row, data, docType) {
            var $stockContainer = $row.find('.stock-info');
            var $headerRow = $row.find('.product-header-row');
            if (!$stockContainer.length) return;

            if (!data) {
                $stockContainer.empty().removeAttr('title');
                $headerRow.removeClass('has-stock-info');
                return;
            }

            var isService = data.is_service === true || data.is_service === 'true' || data.is_service === 1;
            if (isService) {
                $stockContainer.html('<span class="text-success small"><i class="fas fa-tools me-1"></i>خدمة</span>')
                               .attr('title', 'صنف خدمي - لا يتطلب مخزون');
                $headerRow.addClass('has-stock-info');
                return;
            }

            var stock = parseFloat(data.stock !== undefined ? data.stock : 0);
            if (isNaN(stock)) stock = 0;
            var qty = parseFloat(data.quantity !== undefined ? data.quantity : ($row.find('.quantity').val() || 0));
            if (isNaN(qty)) qty = 0;
            var unitName = data.unit_name || '';

            if (docType === 'purchase') {
                // وضع المشتريات: عرض هادئ وإرشادي لرصيد المخزون الحالي
                $stockContainer.html('<span class="badge bg-light text-secondary border px-2 py-1" style="font-size: 0.75rem;">المخزون الحالي: ' + stock + (unitName ? ' ' + unitName : '') + '</span>')
                               .attr('title', 'الرصيد المتوفر حالياً في المخزن المحدد');
                $headerRow.addClass('has-stock-info');
                return;
            }

            // وضع المبيعات
            if (stock <= 0) {
                $stockContainer.html('<span class="stock-warning">لا يوجد مخزون</span>')
                               .attr('title', 'الرصيد المتاح حالياً هو 0');
            } else if (qty > stock) {
                $stockContainer.html('<span class="stock-warning">الكمية أكبر من المخزون (' + stock + ')</span>')
                               .attr('title', 'الكمية المطلوبة (' + qty + ') أكبر من المخزون المتاح (' + stock + ')');
            } else if (stock <= 5) {
                $stockContainer.html('<span class="stock-warning">المخزون المتاح: ' + stock + ' (منخفض)</span>')
                               .attr('title', 'المخزون المتاح: ' + stock + ' (وصل لحد إعادة الطلب)');
            } else {
                $stockContainer.html('المخزون المتاح: ' + stock)
                               .attr('title', 'المخزون المتاح: ' + stock);
            }
            $headerRow.addClass('has-stock-info');
        },

        // الدالة المركزية لرسم وتحديث شارة قاعدة الخصم
        renderDiscountRuleState: function($row, ruleName) {
            var $badge = $row.find('.discount-rule-badge, .discount-rule-info');
            var $headerRow = $row.find('.discount-header-row');
            if (!$badge.length) return;

            if (!ruleName) {
                $badge.empty().removeAttr('title');
                $headerRow.removeClass('has-discount-info');
                return;
            }

            $badge.html('<i class="fas fa-tag me-1"></i>' + ruleName)
                  .attr('title', 'قاعدة الخصم المطبقة: ' + ruleName);
            $headerRow.addClass('has-discount-info');
        },

        // متوافقة مع الاستدعاءات السابقة
        renderStockInfo: function($row, stock) {
            var $idInput = $row.find('.product-id-input');
            var isService = $idInput.attr('data-is-service') === 'true' || 
                            $idInput.attr('data-is-service') === true || 
                            $idInput.data('is-service') === true ||
                            $idInput.data('is-service') === 'true';
            var qty = parseFloat($row.find('.quantity').val()) || 1;
            var docType = this.options ? this.options.type : 'sale';
            this.renderStockState($row, { stock: stock, is_service: isService, quantity: qty }, docType);
        },

        // طلب تجمعي واحد لتحميل أرصدة المخزون للبنود القديمة عند فتح الصفحة
        loadInitialStock: function() {
            var self = this;
            var warehouseId = self.options.getWarehouseId();
            var supplierId = self.options.getSupplierId();
            var invoiceId = self.options.getInvoiceId();
            var productIds = [];

            $('#items-container .product-id-input').each(function() {
                var val = $(this).val();
                if (val && productIds.indexOf(val) === -1) productIds.push(val);
            });

            if (productIds.length === 0) return;

            var lookupType = (self.options.type === 'purchase') ? 'purchase' : 'sale';
            $.ajax({
                url: '/products/api/invoice-product-lookup/',
                method: 'GET',
                data: {
                    product_ids: productIds.join(','),
                    warehouse_id: warehouseId,
                    invoice_id: invoiceId,
                    type: lookupType,
                    show_all: 'true'
                },
                success: function(response) {
                    var products = response.products || [];
                    products.forEach(function(p) {
                        $('#items-container .product-id-input[value="' + p.id + '"]').each(function() {
                            var $row = $(this).closest('.item-row');
                            var price = (self.options.priceField === 'cost_price') ? p.cost_price : p.selling_price;
                            $row.find('.product-id-input')
                                .attr('data-price', price)
                                .attr('data-is-service', p.is_service);
                            $row.find('.product-code-input').val(p.code);

                            var isService = p.is_service === true || p.is_service === 'true' || p.is_service === 1;

                            if (typeof self.options.onProductSelect === 'function') {
                                self.options.onProductSelect($row, p, 'initial');
                            } else {
                                if (p.stock !== undefined) {
                                    $row.find('.product-id-input').attr('data-stock', p.stock);
                                }
                                self.renderStockState($row, {
                                    stock: p.stock,
                                    is_service: isService,
                                    quantity: parseFloat($row.find('.quantity').val()) || 1,
                                    unit_name: p.unit_name || ''
                                }, lookupType);
                            }
                        });
                    });
                }
            });
        }
    };

    // تصدير دالة renderStockState و renderStockInfo و ProductPicker عالمياً
    window.renderStockState = function($row, data, docType) {
        ProductPicker.renderStockState($row, data, docType);
    };

    window.renderStockInfo = function($row, stock) {
        ProductPicker.renderStockInfo($row, stock);
    };

    window.openQuickProductFromPicker = function() {
        if (!window.openQuickProductModal) {
            console.warn('openQuickProductModal is not defined.');
            return;
        }
        var pickerEl = document.getElementById('productPickerModal');
        if (pickerEl && $(pickerEl).hasClass('show')) {
            $(pickerEl).one('hidden.bs.modal', function () {
                window.openQuickProductModal();
            });
            var bsModal = (window.bootstrap && bootstrap.Modal) ? (bootstrap.Modal.getInstance(pickerEl) || new bootstrap.Modal(pickerEl)) : null;
            if (bsModal) {
                bsModal.hide();
            } else {
                $(pickerEl).modal('hide');
            }
        } else {
            window.openQuickProductModal();
        }
    };

    window.ProductPicker = ProductPicker;
})(window, jQuery);
