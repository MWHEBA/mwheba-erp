"""
Purchase Invoice Views
عرض وإدارة فواتير المشتريات
"""
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from users.decorators import require_permission
from django.db import transaction
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.urls import reverse
from django.core.paginator import Paginator
from django.db.models import Sum
from decimal import Decimal
from django.core.exceptions import ValidationError
import json
import logging

from purchase.models import Purchase, PurchasePayment, PurchaseItem
from purchase.forms import PurchaseForm
from product.models import Product, Warehouse
from supplier.models import Supplier
from django.contrib.contenttypes.models import ContentType
from core.models import SystemSetting
from core.services.whatsapp_service import WhatsAppService
from users.services.data_scoping_service import DataScopingService
from utils.text_sanitizer import normalize_line_details

logger = logging.getLogger(__name__)


@login_required
@require_permission("purchase.view_purchase")
def purchase_list(request):
    """
    عرض قائمة فواتير المشتريات
    """
    purchases_query = DataScopingService.get_scoped_purchases(
        request.user, Purchase.objects.with_list_details().all()
    ).order_by("-date", "-id")

    # تصفية حسب نص البحث
    search = request.GET.get("search") or request.GET.get("q")
    if search:
        from utils.search import smart_search_filter
        purchases_query = smart_search_filter(
            purchases_query,
            search.strip(),
            text_fields=["supplier__name", "supplier__contact_person", "notes"],
            code_fields=["number", "supplier__code", "supplier__phone"]
        )

    # تصفية حسب المورد
    supplier = request.GET.get("supplier")
    if supplier and str(supplier).isdigit():
        purchases_query = purchases_query.filter(supplier_id=int(supplier))

    # تصفية حسب المخزن
    warehouse = request.GET.get("warehouse")
    if warehouse and str(warehouse).isdigit():
        purchases_query = purchases_query.filter(warehouse_id=int(warehouse))

    # تصفية حسب حالة الدفع
    payment_status = request.GET.get("payment_status")
    if payment_status:
        purchases_query = purchases_query.filter(payment_status=payment_status)
    
    # تصفية حسب نوع الفاتورة (خدمة/منتج)
    is_service = request.GET.get("is_service")
    if is_service == "true":
        purchases_query = purchases_query.filter(is_service=True)
    elif is_service == "false":
        purchases_query = purchases_query.filter(is_service=False)
    
    # تصفية حسب نوع الخدمة
    service_type = request.GET.get("service_type")
    if service_type:
        purchases_query = purchases_query.filter(service_type=service_type)

    # تصفية حسب التاريخ
    date_from = request.GET.get("date_from")
    if date_from:
        purchases_query = purchases_query.filter(date__gte=date_from)

    date_to = request.GET.get("date_to")
    if date_to:
        purchases_query = purchases_query.filter(date__lte=date_to)

    # التصدير المزدوج: تصدير كافة فواتير المشتريات المفلترة من الباك إند
    if request.GET.get('export') == 'excel':
        from utils.export import export_queryset_to_excel
        return export_queryset_to_excel(
            purchases_query,
            filename="purchase_invoices_export.xlsx",
            fields=["number", "created_at", "supplier.name", "total", "amount_paid", "amount_due", "payment_status"],
            headers=["رقم الفاتورة", "التاريخ", "المورد", "الإجمالي", "المدفوع", "المتبقي", "حالة الدفع"]
        )

    # Whitelist الفرز الأمني
    allowed_sort_fields = {
        'number': 'number',
        'created_at': 'created_at',
        'supplier.name': 'supplier__name',
        'warehouse.name': 'warehouse__name',
        'total': 'total',
        'amount_due': 'amount_due',
        'payment_status': 'payment_status',
    }

    # الترقيم والفرز الـ SSR عبر المحرك المركزي
    from core.utils import paginate_queryset, render_paginated_response
    pagination_data = paginate_queryset(
        purchases_query,
        request,
        default_per_page=25,
        allowed_sort_fields=allowed_sort_fields
    )

    purchases = pagination_data['page_obj']

    # الحصول على قائمة الموردين للفلترة
    suppliers = Supplier.objects.filter(is_active=True).order_by("name")

    # تعريف عناوين أعمدة الجدول
    purchase_headers = [
        {
            "key": "number",
            "label": _("رقم الفاتورة"),
            "sortable": True,
            "class": "text-center",
            "format": "reference",
            "variant": "highlight-code",
            "app": "purchase",
        },
        {
            "key": "created_at",
            "label": _("التاريخ"),
            "sortable": True,
            "class": "text-center",
            "format": "datetime_12h",
        },
        {"key": "supplier.name", "label": _("المورد"), "sortable": True, "class": "fw-bold"},
        {"key": "items_summary", "label": _("الأصناف والبنود"), "sortable": False, "format": "html"},
        {"key": "warehouse.name", "label": _("المخزن"), "sortable": True},
        {
            "key": "total",
            "label": _("الإجمالي"),
            "sortable": True,
            "class": "text-center",
            "format": "currency",
            "decimals": 2,
        },
        {
            "key": "amount_due",
            "label": _("المتبقي"),
            "sortable": True,
            "class": "text-center",
            "format": "currency",
            "variant": "text-danger",
        },

        {
            "key": "payment_status",
            "label": _("حالة الدفع"),
            "sortable": True,
            "class": "text-center",
            "format": "status",
        },

        {
            "key": "actions",
            "label": _(u"الإجراءات"),
            "sortable": False,
            "class": "text-center text-nowrap",
            "width": "1%",
        },
    ]

    # تحضير بيانات الجدول
    table_data = []
    for purchase in purchases:
        actions = []
        actions.append({
            'url': reverse('purchase:purchase_detail', args=[purchase.pk]),
            'icon': 'fa-eye',
            'label': 'عرض التفاصيل',
            'class': 'action-view',
        })
        can_add_supplier_pay = request.user.has_perm('supplier.add_supplierpayment') or request.user.has_perm('purchase.change_purchase') or request.user.is_superuser
        if purchase.payment_status != 'paid' and can_add_supplier_pay:
            actions.append({
                'url': reverse('purchase:purchase_add_payment', args=[purchase.pk]),
                'icon': 'fa-money-bill-wave',
                'label': 'إضافة دفعة',
                'class': 'action-paid',
            })
        if purchase.payment_status == 'paid':
            actions.append({
                'url': reverse('purchase:purchase_print', args=[purchase.pk]),
                'icon': 'fa-print',
                'label': 'طباعة',
                'class': 'action-print',
                'target': '_blank',
            })
        if request.user.has_perm('purchase.add_purchase') or request.user.is_superuser:
            actions.append({
                'url': reverse('purchase:purchase_duplicate', args=[purchase.pk]),
                'icon': 'fa-copy',
                'label': 'نسخ الفاتورة',
                'class': 'action-copy',
            })
        
        # Build items badges
        items = purchase.items.select_related('product').all()
        badges = []
        for it in items:
            p_name = it.product.name if it.product else 'منتج'
            badges.append(
                format_html(
                    '<span class="badge bg-light text-dark border me-1 mb-1" style="font-size: 0.85rem;">'
                    '<i class="fas fa-box text-primary me-1"></i>{}'
                    '</span>',
                    p_name,
                )
            )
        items_summary = "".join(badges) if badges else '<span class="text-muted">-</span>'

        row_data = {
            'id': purchase.id,
            'number': purchase.number,
            'created_at': purchase.created_at,
            'supplier.name': purchase.supplier.name if purchase.supplier else 'غير محدد',
            'supplier': purchase.supplier.name if purchase.supplier else 'غير محدد',
            'supplier_name': purchase.supplier.name if purchase.supplier else 'غير محدد',
            'items_summary': items_summary,
            'warehouse.name': purchase.warehouse.name if purchase.warehouse else ('خدمية' if purchase.is_service else 'غير محدد'),
            'warehouse': purchase.warehouse.name if purchase.warehouse else ('خدمية' if purchase.is_service else 'غير محدد'),
            'warehouse_name': purchase.warehouse.name if purchase.warehouse else ('خدمية' if purchase.is_service else 'غير محدد'),
            'total': purchase.total,
            'amount_due': purchase.amount_due,
            'currency_symbol': purchase.currency_symbol,
            'payment_status': purchase.payment_status,
            'actions': actions
        }
        table_data.append(row_data)

    context = {
        **pagination_data,
        "purchases": purchases,
        "table_headers": purchase_headers,
        "table_data": table_data,
        "suppliers": suppliers,
        "warehouses": DataScopingService.get_transaction_warehouses(request.user),
        "purchase_headers": purchase_headers,
        "service_types": Purchase.SERVICE_TYPES,
        "show_export": True,
        "page_title": "فواتير المشتريات",
        "page_subtitle": "قائمة بجميع فواتير المشتريات في النظام",
        "page_icon": "fas fa-shopping-cart",
        "header_buttons": ([
            {
                "url": reverse("purchase:purchase_create"),
                "icon": "fa-plus",
                "text": "إضافة فاتورة",
                "class": "btn-primary",
            }
        ] if request.user.has_perm('purchase.add_purchase') or request.user.is_superuser else []),
        "breadcrumb_items": [
            {
                "title": _("الرئيسية"),
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {"title": _("المشتريات"), "active": True},
        ],
    }

    return render_paginated_response(
        request,
        "purchase/purchase_list.html",
        context,
        table_template_name="components/data_table.html"
    )


@login_required
@require_permission("purchase.add_purchase")
def purchase_create(request, supplier_id=None):
    """
    إنشاء فاتورة مشتريات جديدة
    يمكن تمرير معرف المورد لاختياره تلقائياً
    """
    # التحقق من وجود المورد إذا تم تمرير معرفه
    selected_supplier = None
    is_service_invoice = False
    
    # قراءة أمر الشغل إذا تم تمريره
    work_order_id = request.GET.get('work_order') or request.POST.get('work_order')
    selected_work_order = None
    if work_order_id:
        from work_order.models import WorkOrder
        try:
            if str(work_order_id).isdigit():
                selected_work_order = WorkOrder.objects.filter(id=int(work_order_id)).first()
            else:
                selected_work_order = WorkOrder.objects.filter(number=work_order_id).first()
            if selected_work_order and selected_work_order.status == 'cancelled':
                messages.warning(request, _("أمر الشغل المحدد ملغي ولا يمكن ربطه بفاتورة مشتريات."))
                selected_work_order = None
        except Exception:
            selected_work_order = None
    
    # قراءة أمر الشراء إذا تم تمريره للتحويل
    from_po_id = request.GET.get('from_po')
    selected_po = None
    duplicate_items = None
    is_duplicate = False
    duplicate_from = ""
    if from_po_id:
        from purchase.models.procurement_models import PurchaseOrder
        try:
            selected_po = PurchaseOrder.objects.prefetch_related('items__product', 'items__unit').get(id=from_po_id)
            selected_supplier = selected_po.supplier
            selected_work_order = selected_po.work_order
            is_duplicate = True
            duplicate_from = f"أمر الشراء #{selected_po.order_number}"
            
            po_items_list = []
            for item in selected_po.items.all():
                qty = float(item.ordered_qty - item.billed_qty if item.ordered_qty > item.billed_qty else item.ordered_qty)
                po_items_list.append({
                    "product_id": item.product_id,
                    "name": item.product.name,
                    "code": item.product.sku or "",
                    "quantity": qty,
                    "unit_price": float(item.unit_price),
                    "discount": float(item.discount),
                    "total": float(item.total_price),
                    "unit": item.unit.name if item.unit else (item.product.unit.name if getattr(item.product, 'unit', None) else ""),
                    "details": getattr(item, "details", "") or "",
                })
            duplicate_items = json.dumps(po_items_list)
        except PurchaseOrder.DoesNotExist:
            pass

    # قراءة إذن الاستلام إذا تم تمريره للتحويل (GRN to Purchase Invoice Flow)
    from_grn_id = request.GET.get('from_grn')
    selected_grn = None
    if from_grn_id and not is_duplicate:
        from purchase.models.procurement_models import GoodsReceivedNote
        try:
            selected_grn = GoodsReceivedNote.objects.prefetch_related('items__product', 'supplier', 'purchase_order').get(id=from_grn_id)
            selected_supplier = selected_grn.supplier
            if selected_grn.purchase_order:
                selected_po = selected_grn.purchase_order
                selected_work_order = selected_po.work_order
            is_duplicate = True
            duplicate_from = f"إذن استلام البضاعة #{selected_grn.grn_number}"

            grn_items_list = []
            for item in selected_grn.items.all():
                qty = float(item.received_qty - item.billed_qty if item.received_qty > item.billed_qty else item.received_qty)
                grn_items_list.append({
                    "product_id": item.product_id,
                    "name": item.product.name,
                    "code": item.product.sku or "",
                    "quantity": qty,
                    "unit_price": float(item.unit_price),
                    "discount": 0.0,
                    "total": float(Decimal(str(qty)) * item.unit_price),
                    "unit": item.product.unit.name if getattr(item.product, 'unit', None) else "",
                    "details": getattr(item, "details", "") or "",
                })
            duplicate_items = json.dumps(grn_items_list)
        except GoodsReceivedNote.DoesNotExist:
            pass

    if supplier_id and not selected_supplier:
        try:
            selected_supplier = Supplier.objects.get(id=supplier_id, is_active=True)
            # تحديد نوع الفاتورة من إعدادات نوع المورد
            if selected_supplier.primary_type and hasattr(selected_supplier.primary_type, 'settings') and selected_supplier.primary_type.settings:
                is_service_invoice = selected_supplier.primary_type.settings.is_service_provider
            else:
                # Fallback للطريقة القديمة
                is_service_invoice = selected_supplier.is_service_provider()
        except Supplier.DoesNotExist:
            messages.error(request, "المورد المحدد غير موجود أو غير نشط")
            return redirect("purchase:purchase_list")
    
    # فلترة المنتجات حسب نوع المورد
    # استثناء المنتجات المجمعة - لا يمكن شراؤها من الموردين
    if is_service_invoice:
        # موردين خدميين → عرض الخدمات فقط
        products = Product.objects.filter(is_active=True, is_service=True).order_by("name")
    else:
        # موردين عامين → عرض المنتجات فقط (ليس خدمات وليس مجمعة)
        products = Product.objects.filter(is_active=True, is_service=False, is_bundle=False).order_by("name")

    if request.method == "POST":
        form = PurchaseForm(request.POST)

        if form.is_valid():
            try:
                with transaction.atomic():
                    # إنشاء فاتورة المشتريات
                    purchase = form.save(commit=False)
                    purchase.subtotal = Decimal(request.POST.get("subtotal", 0))
                    purchase.total = Decimal(request.POST.get("total", 0))
                    purchase.created_by = request.user
                    
                    # معالجة نوع الفاتورة (نقدي/آجل)
                    invoice_type = request.POST.get("invoice_type", "")
                    if invoice_type == "credit":
                        # فاتورة آجلة: تعيين payment_method كـ credit
                        purchase.payment_method = "credit"
                    elif invoice_type == "cash":
                        # فاتورة نقدية: استخدام payment_method من الفورم (account code)
                        # القيمة موجودة بالفعل في form.cleaned_data
                        pass
                    
                    # تعيين حقول الخدمة تلقائياً من نوع المورد
                    purchase.auto_set_service_fields()
                    
                    # التأكد من عدم وجود مخزن للفواتير الخدمية
                    if purchase.is_service:
                        purchase.warehouse = None
                    
                    if selected_work_order:
                        from work_order.models import WorkOrder
                        wo = WorkOrder.objects.select_for_update().get(id=selected_work_order.id)
                        if wo.status == 'cancelled':
                            raise ValueError(_("لا يمكن حفظ فاتورة المشتريات لأن أمر الشغل المرتبط ملغي."))
                        purchase.work_order = wo
                    
                    # معالجة العملة وسعر الصرف مع الحوكمة المالية
                    currency_id = request.POST.get("currency")
                    if currency_id:
                        from financial.models import Currency
                        curr_obj = Currency.objects.filter(id=currency_id).first() if str(currency_id).isdigit() else Currency.objects.filter(code=currency_id).first()
                        if curr_obj:
                            purchase.currency = curr_obj

                    if purchase.currency and not purchase.currency.is_functional:
                        from financial.services.exchange_rate_service import ExchangeRateService
                        sys_rate = Decimal(str(ExchangeRateService.get_exchange_rate(purchase.currency) or 1.0))
                        purchase.exchange_rate = sys_rate
                        purchase.total_foreign = purchase.total
                        purchase.total_functional = (purchase.total * sys_rate).quantize(Decimal("0.01"))
                    else:
                        purchase.exchange_rate = Decimal("1.000000")
                        purchase.total_foreign = Decimal("0.00")
                        purchase.total_functional = purchase.total

                    purchase.show_line_details = SystemSetting.get_bool("show_purchase_line_details", False)
                    purchase.save()

                    # إضافة بنود الفاتورة
                    product_ids = request.POST.getlist("product[]")
                    quantities = request.POST.getlist("quantity[]")
                    unit_prices = request.POST.getlist("unit_price[]")
                    discounts = request.POST.getlist("discount[]")
                    details_list = request.POST.getlist("details[]")

                    for i in range(len(product_ids)):
                        if product_ids[i] and str(product_ids[i]).isdigit():
                            product = get_object_or_404(Product, id=product_ids[i])
                            try:
                                raw_qty = quantities[i] if i < len(quantities) and quantities[i] else "1"
                                quantity = Decimal(str(raw_qty))
                            except (ValueError, TypeError):
                                quantity = Decimal("1")

                            try:
                                raw_price = unit_prices[i] if i < len(unit_prices) and unit_prices[i] else "0"
                                unit_price = Decimal(str(raw_price).replace(',', ''))
                            except (ValueError, TypeError):
                                unit_price = Decimal("0")

                            # فحص صلاحية تعديل تكلفة الشراء
                            if not request.user.has_perm('purchase.change_unit_cost') and not request.user.is_superuser:
                                official_cost = getattr(product, 'cost_price', Decimal('0.00')) or Decimal('0.00')
                                if official_cost > Decimal('0.00') and unit_price != official_cost:
                                    raise ValidationError(f"غير مصرح لك بتعديل تكلفة شراء الصنف '{product.name}'. السعر المعتمد هو {official_cost} ج.م")

                            try:
                                raw_disc = discounts[i] if i < len(discounts) and discounts[i] else "0"
                                discount = Decimal(str(raw_disc).replace(',', ''))
                            except (ValueError, TypeError):
                                discount = Decimal("0")

                            if quantity <= Decimal("0"):
                                raise ValidationError(f"كمية الصنف '{product.name}' يجب أن تكون أكبر من الصفر.")
                            if unit_price < Decimal("0"):
                                raise ValidationError(f"سعر وحدة الصنف '{product.name}' لا يمكن أن يكون سالباً.")
                            if discount < Decimal("0") or discount > (quantity * unit_price):
                                raise ValidationError(f"خصم الصنف '{product.name}' لا يمكن أن يكون سالباً أو أكبر من إجمالي البند.")

                            raw_det = details_list[i] if i < len(details_list) and details_list[i] else ""
                            clean_details = normalize_line_details(raw_det, row_index=i + 1)

                            # إنشاء بند فاتورة
                            item = PurchaseItem(
                                purchase=purchase,
                                product=product,
                                quantity=quantity,
                                unit_price=unit_price,
                                discount=discount,
                                total=(quantity * unit_price) - discount,
                                details=clean_details,
                            )
                            item.save()

                            # إنشاء السعر الاسترشادي المبدئي إذا لم يكن مسجلاً
                            if purchase.currency and not purchase.currency.is_functional and unit_price > Decimal("0"):
                                from product.services.indicative_price_service import IndicativePriceService
                                IndicativePriceService.create_if_missing(
                                    product=product,
                                    currency=purchase.currency,
                                    price=unit_price,
                                    price_type="cost",
                                    user=request.user
                                )

                    # إعادة حساب إجماليات الفاتورة والضرائب المتعددة
                    subtotal = sum(item.total for item in purchase.items.all())
                    purchase.subtotal = subtotal
                    net_taxable_base = max(Decimal('0'), subtotal - purchase.discount)

                    tax_active = request.POST.get('tax_active') in ['on', 'true', True]
                    vat_active = request.POST.get('vat_active') in ['on', 'true', True] or tax_active
                    default_tax_rate_str = str(SystemSetting.get_setting('default_tax_rate', '14.00') or '14.00')
                    vat_rate = Decimal(str(request.POST.get('vat_rate', default_tax_rate_str) or default_tax_rate_str))
                    wht_active = request.POST.get('wht_active') in ['on', 'true', True]
                    wht_rate = Decimal(str(request.POST.get('wht_rate', '1.00') or '1.00'))

                    if purchase.discount < Decimal("0"):
                        raise ValidationError("خصم الفاتورة لا يمكن أن يكون سالباً.")
                    if vat_rate < Decimal("0") or vat_rate > Decimal("100"):
                        raise ValidationError("نسبة ضريبة القيمة المضافة يجب أن تكون بين 0% و 100%.")
                    if wht_rate < Decimal("0") or wht_rate > Decimal("100"):
                        raise ValidationError("نسبة ضريبة الخصم من المنبع يجب أن تكون بين 0% و 100%.")

                    purchase.tax_active = tax_active
                    purchase.vat_active = vat_active
                    purchase.vat_rate = vat_rate
                    purchase.wht_active = wht_active
                    purchase.wht_rate = wht_rate

                    if vat_active and tax_active:
                        purchase.tax = (net_taxable_base * vat_rate / Decimal("100.00")).quantize(Decimal("0.01"))
                    else:
                        purchase.tax = Decimal("0.00")

                    if wht_active:
                        purchase.wht_amount = (net_taxable_base * wht_rate / Decimal("100.00")).quantize(Decimal("0.01"))
                    else:
                        purchase.wht_amount = Decimal("0.00")

                    gross_total = net_taxable_base + purchase.tax
                    purchase.total = max(Decimal('0'), gross_total - purchase.wht_amount)

                    if purchase.currency and not purchase.currency.is_functional:
                        purchase.total_foreign = purchase.total
                        purchase.total_functional = (purchase.total * purchase.exchange_rate).quantize(Decimal("0.01"))
                    else:
                        purchase.total_foreign = Decimal("0.00")
                        purchase.total_functional = purchase.total

                    purchase.save()

                    # إنشاء حركات المخزون للفواتير غير الخدمية
                    created_movements = []
                    if not purchase.is_service:
                        try:
                            from purchase.services.purchase_service import PurchaseService
                            created_movements = PurchaseService._create_stock_movements(purchase, request.user) or []
                            logger.info(f"✅ تم إنشاء حركات المخزون للفاتورة: {purchase.number}")
                        except Exception as e:
                            logger.error(f"❌ خطأ في إنشاء حركات المخزون: {str(e)}")
                            raise

                    # إنشاء القيد المحاسبي لفاتورة المشتريات
                    try:
                        from purchase.services.purchase_service import PurchaseService
                        journal_entry = PurchaseService._create_purchase_journal_entry(purchase, request.user)
                        if journal_entry:
                            purchase.journal_entry = journal_entry
                            purchase.save(update_fields=['journal_entry'])
                            if created_movements:
                                from product.models import StockMovement
                                StockMovement.objects.filter(id__in=[m.id for m in created_movements]).update(journal_entry=journal_entry)
                            logger.info(f"✅ تم إنشاء وربط القيد المحاسبي: {journal_entry.number} للفاتورة: {purchase.number}")
                    except Exception as e:
                        logger.error(f"❌ خطأ في إنشاء القيد المحاسبي لفاتورة المشتريات {purchase.number}: {str(e)}")
                        raise

                    # تحديث رصيد المورد والأستاذ المساعد للموردين
                    if purchase.supplier:
                        from financial.services.partner_subledger_service import PartnerSubledgerService
                        from financial.services.partner_balance_service import PartnerBalanceService
                        PartnerSubledgerService.record_purchase_bill(purchase, request.user)
                        func_tot = getattr(purchase, "total_functional", None) or (purchase.total * (getattr(purchase, "exchange_rate", Decimal("1.000000")) or Decimal("1.000000"))).quantize(Decimal("0.01"))
                        PartnerBalanceService.apply_document_delta("supplier", purchase.supplier.id, func_tot, is_addition=True)

                    # إنشاء دفعة تلقائية للفواتير النقدية وترحيلها مباشرة
                    if invoice_type == "cash" and purchase.payment_method not in ["credit", ""]:
                        # payment_method هو account code (مثل 10100) أو PREPAID_BALANCE
                        payment_account_code = purchase.payment_method
                        if payment_account_code:
                            try:
                                from purchase.services.purchase_service import PurchaseService
                                
                                payment_data = {
                                    'amount': purchase.total,
                                    'payment_date': purchase.date,
                                    'payment_method': payment_account_code,
                                    'notes': 'دفعة تلقائية كاملة - فاتورة نقدية'
                                }
                                if payment_account_code != 'PREPAID_BALANCE':
                                    if request.POST.get('payment_exchange_rate'):
                                        payment_data['payment_exchange_rate'] = request.POST.get('payment_exchange_rate')
                                    if request.POST.get('amount_paid_currency'):
                                        payment_data['amount_paid_currency'] = request.POST.get('amount_paid_currency')
                                
                                payment = PurchaseService.process_payment(
                                    purchase=purchase,
                                    payment_data=payment_data,
                                    user=request.user,
                                    auto_post=True  # الترحيل التلقائي الذكي
                                )
                                
                                if payment and payment.status == 'posted':
                                    logger.info(
                                        f"✅ تم إنشاء وترحيل الدفعة النقدية بنجاح للفاتورة: {purchase.number}"
                                    )
                                    messages.success(
                                        request,
                                        "تم إنشاء الفاتورة وترحيل الدفعة النقدية وسدادها بالكامل."
                                    )
                                else:
                                    logger.info(
                                        f"ℹ️ تم إنشاء الفاتورة وظلت الدفعة كمسودة للفاتورة: {purchase.number}"
                                    )
                                    messages.info(
                                        request,
                                        "تم إنشاء الفاتورة بنجاح، وظلت الدفعة كمسودة بانتظار ترحيلها من المسؤول المالي."
                                    )

                            except Exception as e:
                                logger.error(
                                    f"❌ خطأ في معالجة الدفعة التلقائية: {str(e)}"
                                )
                                messages.warning(
                                    request,
                                    f"تم إنشاء الفاتورة لكن حدث خطأ أثناء معالجة الدفعة: {str(e)}",
                                )
                        else:
                            messages.warning(
                                request, "تحذير: لم يتم اختيار خزينة للفاتورة النقدية"
                            )
                    else:
                        messages.success(request, "تم إنشاء فاتورة المشتريات بنجاح")
                    if purchase.work_order:
                        return redirect(reverse("work_order:work_order_detail", kwargs={"pk": purchase.work_order.pk}) + "?tab=purchases")
                    return redirect("purchase:purchase_list")

            except Exception as e:
                messages.error(request, str(e))
        else:
            messages.error(request, "يرجى تصحيح الأخطاء الموجودة في النموذج")
    else:
        # إنشاء رقم فاتورة مشتريات جديد
        last_purchase = Purchase.objects.order_by("-id").first()
        next_number = f"PUR{(last_purchase.id + 1 if last_purchase else 1):04d}"

        initial_data = {
            "date": timezone.localdate(),
            "number": next_number,
        }
        # إضافة المورد المحدد إلى البيانات الافتراضية
        if selected_supplier:
            initial_data["supplier"] = selected_supplier
            if hasattr(selected_supplier, 'default_currency') and selected_supplier.default_currency:
                initial_data["currency"] = selected_supplier.default_currency
        if selected_work_order:
            initial_data["work_order"] = selected_work_order
        if selected_po:
            if selected_po.warehouse:
                initial_data["warehouse"] = selected_po.warehouse
            if selected_po.currency:
                initial_data["currency"] = selected_po.currency
            if selected_po.cost_center:
                initial_data["cost_center"] = selected_po.cost_center
            initial_data["discount"] = selected_po.discount
            initial_data["tax_active"] = selected_po.tax_active
            initial_data["vat_active"] = selected_po.vat_active
            initial_data["vat_rate"] = selected_po.vat_rate
            initial_data["wht_active"] = selected_po.wht_active
            initial_data["wht_rate"] = selected_po.wht_rate
            initial_data["adjustment_name"] = selected_po.adjustment_name
            initial_data["adjustment_type"] = selected_po.adjustment_type
            initial_data["adjustment_amount"] = selected_po.adjustment_amount
            
        form = PurchaseForm(initial=initial_data)

    # جلب البيانات المطلوبة للقوائم المنسدلة (مطلوب في كل الحالات)
    suppliers = Supplier.objects.filter(is_active=True).order_by("name")
    warehouses = Warehouse.objects.filter(is_active=True).order_by("name")

    # جلب التصنيفات للمودال
    from product.models import Category
    if is_service_invoice:
        product_categories = Category.objects.filter(
            is_active=True, products__is_active=True, products__is_service=True
        ).distinct().order_by("name")
    else:
        product_categories = Category.objects.filter(
            is_active=True, products__is_active=True, products__is_service=False, products__is_bundle=False
        ).distinct().order_by("name")
    
    # إضافة أول مخزن متاح كافتراضي للنموذج الجديد
    if request.method == "GET" and warehouses.exists() and "warehouse" not in form.initial:
        form.initial["warehouse"] = warehouses.first()

    # إنشاء رقم فاتورة مشتريات جديد
    last_purchase = Purchase.objects.order_by("-id").first()
    next_purchase_number = f"PUR{(last_purchase.id + 1 if last_purchase else 1):04d}"

    from financial.models import Currency, CostCenter
    from financial.services.exchange_rate_service import ExchangeRateService
    
    functional_currency = ExchangeRateService.get_functional_currency() or Currency.objects.filter(is_functional=True).first()
    selected_curr_id = (
        selected_po.currency_id if selected_po and selected_po.currency_id else (
            selected_supplier.default_currency_id if selected_supplier and getattr(selected_supplier, 'default_currency_id', None) else (
                functional_currency.id if functional_currency else None
            )
        )
    )
    selected_curr_is_foreign = bool(selected_curr_id and functional_currency and selected_curr_id != functional_currency.id)

    context = {
        "form": form,
        "products": products,
        "product_categories": product_categories,
        "suppliers": suppliers,
        "warehouses": warehouses,
        "cost_centers": CostCenter.objects.filter(is_active=True).order_by("code"),
        "currencies": Currency.objects.filter(is_active=True).order_by("code"),
        "active_currencies": Currency.objects.filter(is_active=True).order_by("code"),
        "functional_currency": functional_currency,
        "selected_currency_id": selected_curr_id,
        "selected_currency_is_foreign": selected_curr_is_foreign,
        "next_purchase_number": next_purchase_number,
        "selected_supplier": selected_supplier,
        "selected_work_order": selected_work_order,
        "is_service_invoice": is_service_invoice,
        "supplier_type_code": selected_supplier.get_primary_type_code() if selected_supplier else None,
        "default_warehouse": warehouses.first() if warehouses.exists() else None,
        "duplicate_items": duplicate_items,
        "is_duplicate": is_duplicate,
        "duplicate_from": duplicate_from,
        "duplicate_discount": str(selected_po.discount) if selected_po else "0",
        "duplicate_discount_type": selected_po.discount_type if selected_po else "fixed",
        "duplicate_adjustment_name": selected_po.adjustment_name if selected_po else "",
        "duplicate_adjustment_type": selected_po.adjustment_type if selected_po else "add",
        "duplicate_adjustment_amount": str(selected_po.adjustment_amount) if selected_po else "0",
        "show_line_details": SystemSetting.get_bool("show_purchase_invoice_line_details", False) or SystemSetting.get_bool("show_purchase_line_details", False),
        "page_title": "إضافة فاتورة مشتريات" + (f" - {selected_supplier.name}" if selected_supplier else ""),
        "page_subtitle": "إضافة فاتورة مشتريات جديدة إلى النظام",
        "page_icon": "fas fa-plus-circle",
        "header_buttons": ([
            {
                "url": reverse("work_order:work_order_detail", kwargs={"pk": selected_work_order.pk}) + "?tab=purchases",
                "icon": "fa-arrow-right",
                "text": f"العودة لتفاصيل أمر الشغل ({selected_work_order.number})",
                "class": "btn-secondary",
            },
        ] if selected_work_order else ([
            {
                "url": reverse("supplier:supplier_detail", kwargs={"pk": selected_supplier.pk}),
                "icon": "fa-arrow-right",
                "text": "العودة لتفاصيل المورد",
                "class": "btn-secondary",
            },
        ] if selected_supplier else [])),
        "breadcrumb_items": [
            {"title": _("الرئيسية"), "url": reverse("core:dashboard"), "icon": "fa-home"},
            *([
                {"title": _("أوامر الشغل"), "url": reverse("work_order:work_order_list"), "icon": "fa-briefcase"},
                {"title": selected_work_order.number, "url": reverse("work_order:work_order_detail", kwargs={"pk": selected_work_order.pk}), "icon": "fa-file-alt"},
            ] if selected_work_order else [
                {"title": _("المشتريات"), "url": reverse("purchase:purchase_list"), "icon": "fa-shopping-bag"},
            ] + ([{
                "title": selected_supplier.name,
                "url": reverse("supplier:supplier_detail", kwargs={"pk": selected_supplier.pk}),
                "icon": "fa-truck",
            }] if selected_supplier else [])),
            {"title": _("إضافة فاتورة مشتريات"), "active": True, "icon": "fa-plus-circle"},
        ],
    }

    return render(request, "purchase/purchase_form.html", context)


@login_required
@require_permission("purchase.view_purchase")
def purchase_detail(request, pk):
    """
    عرض تفاصيل فاتورة المشتريات
    """
    from users.services.data_scoping_service import DataScopingService
    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user).with_details(), pk=pk)
    # الحصول على المدفوعات مرتبة حسب تاريخ الإنشاء من الأحدث إلى الأقدم
    payments = purchase.payments.all().order_by("-created_at")

    # فحص إذا كان يجب عرض SweetAlert للترحيل
    show_post_alert = request.session.pop("show_post_alert", None)
    
    # تحديد نوع الفاتورة للعنوان
    invoice_type_name = "فاتورة خدمات" if purchase.is_service_invoice else "فاتورة مشتريات"

    context = {
        "purchase": purchase,
        "payments": payments,
        "title": f"{invoice_type_name} {purchase.number}",
        "page_title": f"{invoice_type_name} {purchase.number}",
        "page_subtitle": format_html(
            'المورد: <a href="{}" class="text-decoration-none fw-bold text-primary"><i class="fas fa-truck me-1"></i>{}</a>',
            reverse("supplier:supplier_detail", args=[purchase.supplier.pk]),
            purchase.supplier.name,
        ),
        "page_icon": purchase.invoice_type_icon,
        "show_post_alert": show_post_alert,
        "header_buttons": (
            ([
                {
                    "url": reverse("purchase:purchase_add_payment", kwargs={"pk": purchase.pk}),
                    "icon": "fa-money-bill",
                    "text": "إضافة دفعة",
                    "class": "btn-success",
                }
            ] if (purchase.payment_status != 'paid') and (
                request.user.has_perm('supplier.add_supplierpayment')
                or request.user.has_perm('purchase.change_purchase')
                or request.user.is_superuser
            ) else [])
            + [
                {
                    "url": reverse("purchase:purchase_print", kwargs={"pk": purchase.pk}),
                    "icon": "fa-print",
                    "text": "طباعة",
                    "class": "btn-info",
                },
                {
                    "dropdown": True,
                    "icon": "fa-file-pdf",
                    "text": "مشاركة",
                    "class": "btn-success",
                    "items": [
                        {
                            "onclick": f"downloadDocumentPDF('{reverse('purchase:purchase_pdf_download', kwargs={'pk': purchase.pk})}', '{reverse('purchase:purchase_print', kwargs={'pk': purchase.pk})}', '{purchase.number}')",
                            "icon": "fas fa-file-download text-primary",
                            "text": "تحميل PDF"
                        },
                        {
                            "onclick": f"openWhatsAppModal({json.dumps({'contentTypeId': ContentType.objects.get_for_model(Purchase).id, 'objectId': purchase.pk, 'partnerId': purchase.supplier.pk if purchase.supplier else None, 'partnerType': 'supplier', 'phone': WhatsAppService.get_partner_best_mobile(purchase.supplier), 'docNumber': purchase.number or str(purchase.pk), 'docTitle': 'فاتورة مشتريات', 'pdfUrl': reverse('purchase:purchase_pdf_download', kwargs={'pk': purchase.pk}), 'hasPdf': True})})",
                            "icon": "fab fa-whatsapp text-success",
                            "text": "إرسال واتساب"
                        },
                        {
                            "onclick": f"sendEmailPDF('{reverse('purchase:purchase_email_pdf', kwargs={'pk': purchase.pk})}', '{purchase.supplier.email if purchase.supplier and purchase.supplier.email else ''}', '{purchase.number}', 'فاتورة مشتريات', '{reverse('purchase:purchase_pdf_download', kwargs={'pk': purchase.pk})}', '{reverse('purchase:purchase_print', kwargs={'pk': purchase.pk})}')",
                            "icon": "far fa-envelope text-primary",
                            "text": "إرسال بريد"
                        }
                    ]
                },
            ]
            + ([
                {
                    "url": reverse("purchase:purchase_duplicate", kwargs={"pk": purchase.pk}),
                    "icon": "fa-copy",
                    "text": "نسخ",
                    "class": "btn-outline-primary",
                }
            ] if (request.user.has_perm('purchase.add_purchase') or request.user.is_superuser) else [])
            + [
                {
                    "url": "#",
                    "icon": "fa-ellipsis-v",
                    "text": "",
                    "class": "btn-outline-secondary",
                    "toggle": "modal",
                    "target": "#actionsModal",
                },
            ]
        ),
        "header_badges": [
            *([{"text": purchase.work_order.number, "class": "bg-info text-white", "icon": "fas fa-tasks", "url": reverse("work_order:work_order_detail", kwargs={"pk": purchase.work_order.pk})}] if hasattr(purchase, 'work_order') and purchase.work_order else []),
            *([{"text": purchase.get_status_display(), "class": "bg-warning text-dark" if purchase.status == 'draft' else "bg-danger text-white", "icon": "fas fa-info-circle"}] if purchase.status != 'confirmed' else []),
        ],
        "breadcrumb_items": [
            {
                "title": "لوحة التحكم",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-tachometer-alt",
            },
            *([
                {"title": "أوامر الشغل", "url": reverse("work_order:work_order_list"), "icon": "fas fa-tasks"},
                {"title": f"أمر شغل {purchase.work_order.number}", "url": reverse("work_order:work_order_detail", kwargs={"pk": purchase.work_order.pk})},
            ] if hasattr(purchase, 'work_order') and purchase.work_order else [
                {
                    "title": "المشتريات",
                    "url": reverse("purchase:purchase_list"),
                    "icon": "fas fa-shopping-basket",
                },
                {
                    "title": purchase.supplier.name,
                    "url": reverse("supplier:supplier_detail", args=[purchase.supplier.pk]),
                    "icon": "fas fa-truck",
                },
            ]),
            {"title": f"{invoice_type_name} {purchase.number}", "active": True},
        ],
    }
    return render(request, "purchase/purchase_detail.html", context)


@login_required
@require_permission("purchase.change_purchase")
def allocate_supplier_prepaid_balance(request, pk):
    """
    تخصيص وتسوية رصيد مسبق/دفعة مقدمة للمورد على فاتورة مشتريات بنسبة 1:1 للعملات المتطابقة
    """
    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)
    if not purchase.supplier:
        messages.error(request, _("لا يوجد مورد مرتبط بهذه الفاتورة."))
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    if request.method == "POST":
        amount_str = request.POST.get("amount")
        is_auto = request.POST.get("auto_fifo") == "true"

        try:
            from financial.services.partner_advance_service import PartnerAdvanceService
            from decimal import Decimal

            target_currency = purchase.currency
            if not target_currency:
                from financial.services.exchange_rate_service import ExchangeRateService
                target_currency = ExchangeRateService.get_functional_currency()

            payment = purchase.supplier.advance_payments.filter(currency=target_currency).order_by("payment_date").first()
            if not payment:
                payment = purchase.supplier.advance_payments.order_by("payment_date").first()

            if not payment:
                messages.error(request, "لا تتوفر أي دفعات مقدمة مسجلة ومتاحة للمورد.")
                return redirect("purchase:purchase_detail", pk=purchase.pk)

            available = PartnerAdvanceService.get_available_balance(purchase.supplier, currency=target_currency)
            open_amount = purchase.amount_due

            if is_auto:
                alloc_amount = min(available, open_amount)
            else:
                alloc_amount = Decimal(amount_str) if amount_str else Decimal("0.00")

            if alloc_amount <= Decimal("0.00"):
                messages.error(request, "يرجى إدخال مبلغ تخصيص أكبر من صفر.")
            elif alloc_amount > available:
                messages.error(request, f"المبلغ المطلوب ({alloc_amount}) يتجاوز الرصيد المسبق المتاح للمورد ({available}).")
            else:
                settlement = PartnerAdvanceService.allocate(
                    partner=purchase.supplier,
                    payment=payment,
                    invoice=purchase,
                    amount=alloc_amount,
                    user=request.user,
                )
                messages.success(request, f"تم تخصيص تسوية رصيد مسبق بمبلغ {alloc_amount} بنجاح.")
        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء تخصيص الرصيد المسبق: {str(e)}")

    return redirect("purchase:purchase_detail", pk=purchase.pk)


@login_required
@require_permission("purchase.change_purchase")
def purchase_update(request, pk):
    """
    تعديل فاتورة مشتريات مع دعم القيود التصحيحية للفواتير المرحّلة
    """
    from users.services.data_scoping_service import DataScopingService
    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)

    # التحقق من الصلاحيات
    if not request.user.has_perm("purchase.change_purchase"):
        messages.error(request, "ليس لديك صلاحية لتعديل فواتير المشتريات")
        return redirect("purchase:purchase_list")

    # منع تعديل الفواتير المدفوعة بالكامل
    if purchase.payment_status == "paid":
        messages.error(request, "لا يمكن تعديل فاتورة مدفوعة بالكامل")
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    # التحقق من حالة القيد المحاسبي
    has_posted_entry = (
        purchase.journal_entry and 
        purchase.journal_entry.status == 'posted'
    )

    # حفظ القيم الأصلية للمقارنة (قبل التعديل)
    original_total = purchase.total

    # تجميع الكميات الأصلية حسب الصنف لفحص الأرصدة المخزنية بدقة
    original_items = {}
    for item in purchase.items.all():
        original_items[item.product_id] = original_items.get(item.product_id, Decimal('0')) + Decimal(str(item.quantity))

    # درع الحماية من مسح التفاصيل عند إرسال النموذج بدون حقول التفاصيل (Server-Side Snapshot Shield)
    existing_items_details = {item.id: item.details for item in purchase.items.all()}
    fallback_details_by_product = {item.product_id: item.details for item in purchase.items.all() if item.details}

    if request.method == "POST":
        from purchase.forms import PurchaseUpdateForm
        form = PurchaseForm(request.POST, instance=purchase)
        if form.is_valid():
            try:
                # استيراد StockMovement محلياً لتجنب مشاكل الاستيراد الدائري
                from product.models import StockMovement
                
                with transaction.atomic():
                    updated_purchase = form.save(commit=False)

                    # الحصول على قيمة الضريبة من النموذج (إذا كانت مقدمة) وتحويلها إلى Decimal
                    tax_value = Decimal(form.cleaned_data.get("tax", 0) or 0)

                    # معالجة بنود الفاتورة
                    item_ids = request.POST.getlist("item_id[]")
                    product_ids = request.POST.getlist("product[]")
                    quantities = request.POST.getlist("quantity[]")
                    unit_prices = request.POST.getlist("unit_price[]")
                    discounts = request.POST.getlist("discount[]")
                    details_list = request.POST.getlist("details[]")
                    has_details_in_post = "details[]" in request.POST

                    # تتبع البنود المحفوظة لحذف أي بنود محذوفة
                    saved_item_ids = []

                    # حساب المجموع الفرعي
                    subtotal = Decimal("0")

                    # إنشاء قاموس للكميات الجديدة مجمعة حسب الصنف للفحص المخزني
                    new_items = {}

                    # حفظ البنود
                    for i in range(len(product_ids)):
                        if not product_ids[i] or not str(product_ids[i]).isdigit():  # تخطي البنود الفارغة
                            continue

                        product = get_object_or_404(Product, id=product_ids[i])
                        try:
                            raw_qty = quantities[i] if i < len(quantities) and quantities[i] else "1"
                            quantity = Decimal(str(raw_qty))
                        except (ValueError, TypeError):
                            quantity = Decimal("1")

                        try:
                            raw_price = unit_prices[i] if i < len(unit_prices) and unit_prices[i] else "0"
                            unit_price = Decimal(str(raw_price).replace(',', ''))
                        except (ValueError, TypeError):
                            unit_price = Decimal("0")

                        # فحص صلاحية تعديل تكلفة الشراء
                        if not request.user.has_perm('purchase.change_unit_cost') and not request.user.is_superuser:
                            official_cost = getattr(product, 'cost_price', Decimal('0.00')) or Decimal('0.00')
                            if official_cost > Decimal('0.00') and unit_price != official_cost:
                                raise ValidationError(f"غير مصرح لك بتعديل تكلفة شراء الصنف '{product.name}'. السعر المعتمد هو {official_cost} ج.م")

                        try:
                            raw_disc = discounts[i] if i < len(discounts) and discounts[i] else "0"
                            discount = Decimal(str(raw_disc).replace(',', ''))
                        except (ValueError, TypeError):
                            discount = Decimal("0")

                        if quantity <= Decimal("0"):
                            raise ValidationError(f"كمية الصنف '{product.name}' يجب أن تكون أكبر من الصفر.")
                        if unit_price < Decimal("0"):
                            raise ValidationError(f"سعر وحدة الصنف '{product.name}' لا يمكن أن يكون سالباً.")
                        if discount < Decimal("0") or discount > (quantity * unit_price):
                            raise ValidationError(f"خصم الصنف '{product.name}' لا يمكن أن يكون سالباً أو أكبر من إجمالي البند.")

                        # معالجة تفاصيل السطر مع درع الحماية
                        raw_item_id = item_ids[i] if i < len(item_ids) and item_ids[i] else None
                        if has_details_in_post:
                            raw_det = details_list[i] if i < len(details_list) and details_list[i] else ""
                            clean_details = normalize_line_details(raw_det, row_index=i + 1)
                        else:
                            if raw_item_id and str(raw_item_id).isdigit() and int(raw_item_id) in existing_items_details:
                                clean_details = existing_items_details[int(raw_item_id)]
                            elif product.id in fallback_details_by_product:
                                clean_details = fallback_details_by_product[product.id]
                            else:
                                clean_details = ""

                        # حساب إجمالي البند
                        item_total = (quantity * unit_price) - discount
                        subtotal += item_total

                        # التحديث الدقيق للبند القائم أو إنشاء سطر جديد بدون تصادم الأصناف المتكررة
                        item = None
                        if raw_item_id and str(raw_item_id).isdigit():
                            item = PurchaseItem.objects.filter(id=int(raw_item_id), purchase=purchase).first()

                        if item:
                            item.product = product
                            item.quantity = quantity
                            item.unit_price = unit_price
                            item.discount = discount
                            item.total = item_total
                            item.details = clean_details
                            item.save()
                        else:
                            item = PurchaseItem.objects.create(
                                purchase=purchase,
                                product=product,
                                quantity=quantity,
                                unit_price=unit_price,
                                discount=discount,
                                total=item_total,
                                details=clean_details,
                            )

                        saved_item_ids.append(item.id)
                        # تجميع الكمية الإجمالية للصنف الواحد في المخزن للتحقق الدقيق من فروق الرصيد
                        prev_qty = new_items[product.id][0] if product.id in new_items else Decimal('0')
                        new_items[product.id] = (prev_qty + quantity, unit_price)

                    # التحقق المسبق من كفاية الرصيد قبل إنقاص أو حذف أي بند من بنود المشتريات
                    from product.models import Stock
                    insufficient_stock_errors = []
                    target_warehouse = updated_purchase.warehouse

                    # 1. فحص البنود المعدلة بالإنقاص
                    for p_id, (new_qty, p_price) in new_items.items():
                        orig_qty = original_items.get(p_id, Decimal('0'))
                        diff = Decimal(str(new_qty)) - Decimal(str(orig_qty))
                        if diff < Decimal('0'):
                            prod_obj = Product.objects.filter(id=p_id).first()
                            if prod_obj and not prod_obj.is_service:
                                stock_obj = Stock.objects.filter(product=prod_obj, warehouse=target_warehouse).first()
                                avail = stock_obj.quantity if stock_obj else Decimal('0')
                                needed = abs(diff)
                                if avail < needed:
                                    insufficient_stock_errors.append(
                                        f"الصنف «{prod_obj.name}»: الرصيد المتوفر في المخزن ({avail}) أقل من الكمية المطلوب إنقاصها ({needed})."
                                    )

                    # 2. فحص البنود المحذوفة
                    for p_id, orig_qty in original_items.items():
                        if p_id not in new_items:
                            prod_obj = Product.objects.filter(id=p_id).first()
                            if prod_obj and not prod_obj.is_service:
                                stock_obj = Stock.objects.filter(product=prod_obj, warehouse=target_warehouse).first()
                                avail = stock_obj.quantity if stock_obj else Decimal('0')
                                if avail < Decimal(str(orig_qty)):
                                    insufficient_stock_errors.append(
                                        f"الصنف «{prod_obj.name}»: لا يمكن حذف البند لأن الرصيد المتوفر في المخزن ({avail}) أقل من كمية الشراء السابقة ({orig_qty})."
                                    )

                    if insufficient_stock_errors:
                        raise ValidationError("لا يمكن تعديل فاتورة المشتريات لعدم كفاية الرصيد في المخزن: " + " | ".join(insufficient_stock_errors))

                    # حذف البنود الغير موجودة في النموذج
                    PurchaseItem.objects.filter(purchase=purchase).exclude(
                        id__in=saved_item_ids
                    ).delete()

                    # تحديث المجموع الفرعي والإجمالي مع احترام الخصم من المنبع والتسوية
                    updated_purchase.subtotal = subtotal
                    updated_purchase.tax = tax_value
                    net_base = max(Decimal("0.00"), subtotal - Decimal(updated_purchase.discount or 0))
                    wht_amt = Decimal(getattr(updated_purchase, 'wht_amount', 0) or 0)
                    adj_amt = Decimal(getattr(updated_purchase, 'adjustment_amount', 0) or 0)
                    updated_purchase.total = max(Decimal("0.00"), net_base + tax_value - wht_amt + adj_amt)

                    from financial.services.accounting_integration_service import AccountingIntegrationService
                    _, pur_rate, pur_is_foreign = AccountingIntegrationService._get_document_currency_context(updated_purchase)
                    if pur_is_foreign:
                        updated_purchase.total_foreign = updated_purchase.total
                        updated_purchase.total_functional = AccountingIntegrationService._to_functional(updated_purchase.total, pur_rate)
                    else:
                        updated_purchase.total_foreign = Decimal("0.00")
                        updated_purchase.total_functional = updated_purchase.total

                    # حفظ التعديلات
                    updated_purchase.save()

                    # تعريف رقم المرجع الرئيسي
                    main_reference = f"PURCHASE-{updated_purchase.number}"

                    # معالجة المنتجات المضافة أو التي تغيرت كميتها - استخدام MovementService
                    from governance.services import MovementService
                    
                    movement_service = MovementService()
                    edit_mv_ids = []
                    
                    for product_id, (new_quantity, item_unit_price) in new_items.items():
                        original_quantity = original_items.get(product_id, 0)
                        quantity_diff = new_quantity - original_quantity

                        if quantity_diff != 0:  # فقط إذا كان هناك تغيير في الكمية
                            product = Product.objects.get(id=product_id)
                            
                            # تخطي الخدمات
                            if product.is_service:
                                continue

                            # استخدام MovementService بدلاً من التحديث المباشر
                            try:
                                if quantity_diff > 0:  # زيادة الكمية
                                    if item_unit_price and item_unit_price > 0:
                                        unit_cost_func = (Decimal(str(item_unit_price)) * pur_rate).quantize(Decimal('0.0001'))
                                    elif product and product.cost_price and product.cost_price > 0:
                                        unit_cost_func = Decimal(str(product.cost_price)).quantize(Decimal('0.0001'))
                                    else:
                                        unit_cost_func = Decimal('0.01')
                                    movement = movement_service.process_movement(
                                        product_id=product_id,
                                        quantity_change=Decimal(str(quantity_diff)),
                                        movement_type='in',
                                        source_reference=f"PUR-EDIT-{updated_purchase.number}",
                                        idempotency_key=f"purchase_edit_{updated_purchase.id}_{product_id}_increase_{timezone.now().timestamp()}",
                                        user=request.user,
                                        unit_cost=unit_cost_func,
                                        document_number=updated_purchase.number,
                                        notes=f"زيادة كمية منتج في تعديل فاتورة مشتريات رقم {updated_purchase.number}",
                                        skip_accounting=True,
                                    )
                                    edit_mv_ids.append(movement.id)
                                else:  # نقص الكمية
                                    movement = movement_service.process_movement(
                                        product_id=product_id,
                                        quantity_change=-Decimal(str(abs(quantity_diff))),
                                        movement_type='out',
                                        source_reference=f"PUR-EDIT-{updated_purchase.number}",
                                        idempotency_key=f"purchase_edit_{updated_purchase.id}_{product_id}_decrease_{timezone.now().timestamp()}",
                                        user=request.user,
                                        document_number=updated_purchase.number,
                                        notes=f"نقص كمية منتج في تعديل فاتورة مشتريات رقم {updated_purchase.number}",
                                        skip_accounting=True,
                                    )
                                    edit_mv_ids.append(movement.id)
                                
                                logger.info(
                                    f"✅ تم تحديث المخزون عبر MovementService: {movement.id} - "
                                    f"المنتج {product.name} - الفرق: {quantity_diff}"
                                )
                            except Exception as e:
                                logger.error(f"❌ خطأ في تحديث المخزون عبر MovementService: {str(e)}")
                                raise

                    # معالجة المنتجات المحذوفة - استخدام MovementService
                    for product_id, original_quantity in original_items.items():
                        if product_id not in new_items:  # إذا كان المنتج موجود سابقًا وتم حذفه
                            product = Product.objects.get(id=product_id)
                            
                            # تخطي الخدمات
                            if product.is_service:
                                continue

                            # استخدام MovementService لخصم الكمية المحذوفة
                            try:
                                movement = movement_service.process_movement(
                                    product_id=product_id,
                                    quantity_change=-Decimal(str(original_quantity)),
                                    movement_type='out',
                                    source_reference=f"PUR-EDIT-DELETE-{updated_purchase.number}",
                                    idempotency_key=f"purchase_edit_{updated_purchase.id}_{product_id}_delete_{timezone.now().timestamp()}",
                                    user=request.user,
                                    document_number=updated_purchase.number,
                                    notes=f"حذف منتج من فاتورة مشتريات رقم {updated_purchase.number}",
                                    skip_accounting=True,
                                )
                                edit_mv_ids.append(movement.id)
                                
                                logger.info(
                                    f"✅ تم خصم المخزون عبر MovementService: {movement.id} - "
                                    f"المنتج {product.name} - الكمية: {original_quantity}"
                                )
                            except Exception as e:
                                logger.error(f"❌ خطأ في خصم المخزون عبر MovementService: {str(e)}")
                                raise

                    # تحديث مديونية المورد والأستاذ المساعد للموردين عند التعديل
                    if updated_purchase.supplier:
                        from financial.services.partner_subledger_service import PartnerSubledgerService
                        PartnerSubledgerService.record_purchase_bill(updated_purchase, request.user)

                    # إنشاء قيد تصحيحي إذا كانت الفاتورة مرحّلة
                    if has_posted_entry:
                        try:
                            from financial.services.accounting_integration_service import (
                                AccountingIntegrationService,
                            )
                            
                            adjustment_entry = AccountingIntegrationService.create_purchase_adjustment_entry(
                                purchase=updated_purchase,
                                old_total=original_total,
                                user=request.user
                            )
                            linked_entry = adjustment_entry or updated_purchase.journal_entry
                            if linked_entry and edit_mv_ids:
                                from product.models import StockMovement
                                StockMovement.objects.filter(id__in=edit_mv_ids).update(journal_entry=linked_entry)
                            
                            if adjustment_entry:
                                messages.success(
                                    request,
                                    f"تم تعديل فاتورة المشتريات بنجاح وإنشاء قيد تصحيحي: {adjustment_entry.number}"
                                )
                                logger.info(
                                    f"✅ تم إنشاء قيد تصحيحي {adjustment_entry.number} "
                                    f"لتعديل فاتورة {updated_purchase.number}"
                                )
                            else:
                                messages.success(
                                    request,
                                    "تم تعديل فاتورة المشتريات بنجاح (لا توجد فروقات تتطلب قيد تصحيحي)"
                                )
                        except Exception as e:
                            logger.error(f"❌ خطأ في إنشاء القيد التصحيحي: {str(e)}")
                            messages.warning(
                                request,
                                f"تم تعديل الفاتورة لكن فشل إنشاء القيد التصحيحي: {str(e)}"
                            )
                    else:
                        messages.success(request, _("تم تعديل فاتورة المشتريات بنجاح"))
                    
                return redirect("purchase:purchase_detail", pk=pk)
            except Exception as e:
                messages.error(request, f"حدث خطأ أثناء تعديل الفاتورة: {str(e)}")
                logger.error(f"Error updating purchase: {str(e)}")
        else:
            # طباعة أخطاء النموذج بشكل مفصل
            logger.error(f"Form errors: {form.errors}")
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"خطأ في الحقل {field}: {error}")
    else:
        from purchase.forms import PurchaseUpdateForm
        form = PurchaseUpdateForm(instance=purchase)

    # جلب البيانات المطلوبة للقوائم المنسدلة
    suppliers = Supplier.objects.filter(is_active=True).order_by("name")
    warehouses = DataScopingService.get_transaction_warehouses(request.user)
    products = Product.objects.filter(is_active=True).order_by("name")

    from financial.models import Currency, CostCenter
    from financial.services.exchange_rate_service import ExchangeRateService
    from financial.models import Currency
    currencies_qs = Currency.objects.filter(is_active=True).order_by("code")
    functional_currency = ExchangeRateService.get_functional_currency() or Currency.objects.filter(is_functional=True).first()
    selected_curr_id = purchase.currency_id if purchase.currency_id else (functional_currency.id if functional_currency else None)
    selected_curr_is_foreign = bool(purchase.currency and not purchase.currency.is_functional)

    context = {
        "form": form,
        "purchase": purchase,
        "selected_work_order": purchase.work_order,
        "products": products,
        "suppliers": suppliers,
        "warehouses": warehouses,
        "cost_centers": CostCenter.objects.filter(is_active=True).order_by("code"),
        "currencies": currencies_qs,
        "active_currencies": currencies_qs,
        "functional_currency": functional_currency,
        "selected_currency_id": selected_curr_id,
        "selected_currency_is_foreign": selected_curr_is_foreign,
        "current_exchange_rate": purchase.exchange_rate or "1.000000",
        "show_line_details": purchase.show_line_details if purchase.show_line_details is not None else (SystemSetting.get_bool("show_purchase_invoice_line_details", False) or SystemSetting.get_bool("show_purchase_line_details", False)),
        "title": "تعديل فاتورة مشتريات",
        "page_title": f"تعديل فاتورة مشتريات - {purchase.number}",
        "page_icon": "fas fa-edit",
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {
                "title": "فواتير المشتريات",
                "url": reverse("purchase:purchase_list"),
                "icon": "fas fa-shopping-cart",
            },
            {"title": f"تعديل {purchase.number}", "active": True},
        ],
    }

    return render(request, "purchase/purchase_form.html", context)


@login_required
@require_permission("purchase.delete_purchase")
def purchase_delete(request, pk):
    """
    حذف فاتورة المشتريات (مقتصر حصراً على فواتير المسودة مع الحفاظ على الثبات المحاسبي)
    """
    from users.services.data_scoping_service import DataScopingService
    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)

    # التحقق من الملكية
    is_owner = (purchase.created_by_id == request.user.id)
    has_all = request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.has_perm('purchase.view_all_purchases')
    if not is_owner and not has_all:
        messages.error(request, "غير مصرح لك بحذف فاتورة مسجلة بواسطة مستخدم آخر.")
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    # 1. الحظر المطلق لحذف الفواتير المرحلة أو المعتمدة أو التي تولد عنها قيد
    if purchase.status == "posted" or purchase.journal_entry_id:
        messages.error(
            request,
            "عفواً، لا يمكن حذف فاتورة مشتريات مرحلة أو مولدة لقيود محاسبية حفاظاً على الثبات المحاسبي والأستاذ العام. يرجى استخدام مسار مردودات المشتريات (Purchase Return) وإشعار التسوية."
        )
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    # 2. التحقق مما إذا كانت الفاتورة لها مرتجعات مؤكدة
    has_confirmed_returns = purchase.returns.filter(status="confirmed").exists()
    if has_confirmed_returns:
        messages.error(request, "لا يمكن حذف الفاتورة لأنها تحتوي على مرتجعات مؤكدة.")
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    # 3. التحقق من وجود دفعات مرحلة
    has_posted_payments = purchase.payments.filter(status="posted").exists()
    if has_posted_payments:
        messages.error(
            request,
            "لا يمكن حذف الفاتورة لأنها تحتوي على دفعات مسجلة أو مرحلة. يجب إلغاء الدفعات أولاً."
        )
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    # 4. السماح فقط بفواتير المسودة
    if purchase.status != "draft":
        messages.error(request, "يُسمح بحذف فواتير المشتريات بحالة مسودة فقط.")
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    if request.method == "POST":
        try:
            with transaction.atomic():
                purchase_number = purchase.number
                # مسح الفاتورة المسودة وبنودها فقط
                purchase.delete()

                messages.success(
                    request,
                    f"تم حذف مسودة فاتورة المشتريات {purchase_number} بنجاح.",
                )
                return redirect("purchase:purchase_list")

        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء حذف الفاتورة: {str(e)}")
            return redirect("purchase:purchase_detail", pk=purchase.pk)

    context = {
        "purchase": purchase,
        "page_title": f"حذف فاتورة {purchase.number}",
        "page_subtitle": f"{purchase.supplier.name} | {purchase.date.strftime('%d-%m-%Y')}",
        "page_icon": "fas fa-trash",
        "breadcrumb_items": [
            {
                "title": "لوحة التحكم",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-tachometer-alt",
            },
            {
                "title": "المشتريات",
                "url": reverse("purchase:purchase_list"),
                "icon": "fas fa-shopping-basket",
            },
            {
                "title": f"فاتورة {purchase.number}",
                "url": reverse("purchase:purchase_detail", kwargs={"pk": purchase.pk}),
                "icon": "fas fa-file-invoice",
            },
            {"title": "حذف", "active": True},
        ],
    }

    return render(request, "purchase/purchase_confirm_delete.html", context)


@login_required
@require_permission("purchase.cancel_approved_purchase")
def purchase_void(request, pk):
    """
    إلغاء فاتورة مشتريات معتمدة (Void) بشروط الحوكمة الصارمة مع عكس القيد والمخزون
    """
    from users.services.data_scoping_service import DataScopingService
    from django.core.exceptions import ValidationError, PermissionDenied
    from purchase.services.purchase_service import PurchaseService

    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)

    if request.method != "POST":
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    reason = request.POST.get("cancellation_reason", "").strip()
    try:
        PurchaseService.void_purchase(purchase, request.user, reason=reason)
        messages.success(
            request,
            f"تم إلغاء فاتورة المشتريات {purchase.number} وعكس القيد المحاسبي وحركات المخزون بنجاح.",
        )
    except (ValidationError, PermissionDenied) as e:
        err_msg = e.message if hasattr(e, "message") else str(e)
        messages.error(request, err_msg)
    except Exception as e:
        messages.error(request, f"حدث خطأ أثناء إلغاء الفاتورة: {str(e)}")

    return redirect("purchase:purchase_detail", pk=purchase.pk)


def get_purchase_print_context(request, pk):
    from users.services.data_scoping_service import DataScopingService
    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)
    items = purchase.items.all().select_related('product', 'product__unit', 'product__category')

    default_lang = SystemSetting.get_default_print_language()
    print_lang = request.GET.get('lang', default_lang).lower()
    if print_lang not in ['ar', 'en']:
        print_lang = 'ar'
    
    is_english = (print_lang == 'en')
    is_bilingual = False
    print_dir = 'ltr' if is_english else 'rtl'
    from django.utils import timezone
    today = timezone.localdate()
    year = timezone.now().year
    currency_symbol_active = (getattr(purchase.currency, 'code', None) if is_english else (purchase.currency_symbol if hasattr(purchase, 'currency_symbol') else SystemSetting.get_currency_symbol())) or SystemSetting.get_currency_symbol()
    status_map = {
        'paid': 'مدفوع بالكامل' if not is_english else 'PAID',
        'unpaid': 'غير مدفوع' if not is_english else 'UNPAID',
        'partial': 'مدفوع جزئياً' if not is_english else 'PARTIALLY PAID',
        'draft': 'مسودة' if not is_english else 'DRAFT'
    }
    status_code = getattr(purchase, 'payment_status', getattr(purchase, 'status', 'unpaid'))
    translated_status = status_map.get(str(status_code).lower(), str(status_code))

    context = {
        "purchase": purchase,
        "items": items,
        "title": f"طباعة فاتورة المشتريات - {purchase.number}",
        "today": today,
        "year": year,
        "print_lang": print_lang,
        "print_dir": print_dir,
        "is_english": is_english,
        "is_bilingual": is_bilingual,
        "currency_symbol_active": currency_symbol_active,
        "translated_status": translated_status,
        "has_item_discounts": purchase.has_item_discounts,
    }
    return purchase, context


@login_required
@require_permission("purchase.view_purchase")
def purchase_print(request, pk):
    """
    طباعة فاتورة المشتريات (عربي / إنجليزي / ثنائي اللغة)
    """
    purchase, context = get_purchase_print_context(request, pk)
    return render(request, "purchase/purchase_print.html", context)


@login_required
@require_permission("purchase.view_purchase")
def purchase_pdf_download(request, pk):
    """
    تصدير/تحميل فاتورة مشتريات مباشرة كـ PDF بنسق نقي
    """
    from django.template.loader import render_to_string
    from utils.pdf_utils import generate_pdf_from_html, generate_guaranteed_pdf_response
    
    purchase, context = get_purchase_print_context(request, pk)
    
    try:
        html_content = render_to_string("purchase/purchase_print.html", context, request=request)
        pdf_response = generate_pdf_from_html(html_content, request=request, filename=f"{purchase.number}.pdf", doc_type="purchase", context=context)
        
        if pdf_response:
            return pdf_response
    except Exception as e:
        logger.error(f"Purchase PDF generation error for {purchase.number}: {e}")
        
    return generate_guaranteed_pdf_response("purchase", context, filename=f"{purchase.number}.pdf")


@login_required
@require_permission("purchase.view_purchase")
def purchase_email_pdf(request, pk):
    """
    إرسال فاتورة المشتريات عبر البريد الإلكتروني للمورد مباشرة
    """
    from django.http import JsonResponse
    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)
    supplier_email = purchase.supplier.email if purchase.supplier and purchase.supplier.email else None
    if not supplier_email:
        return JsonResponse({'success': False, 'message': 'لا يوجد بريد إلكتروني مسجل للمورد'}, status=400)
    
    try:
        from utils.email_utils import send_email
        subject = f"فاتورة مشتريات #{purchase.number}"
        body = f"مرحباً {purchase.supplier.name}،\n\nيرجى الاطلاع على فاتورة المشتريات الخاصة بكم رقم #{purchase.number}.\n\nرابط الفاتورة المباشر:\n{request.build_absolute_uri(reverse('purchase:purchase_print', kwargs={'pk': purchase.pk}))}\n\nشكراً لتعاملكم معنا."
        send_email(subject, body, [supplier_email])
        return JsonResponse({'success': True, 'message': 'تم إرسال البريد بنجاح!'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=500)


@login_required
@require_permission("purchase.add_purchase")
def purchase_duplicate(request, pk):
    """
    نسخ فاتورة مشتريات - فتح صفحة الإنشاء مع تحميل بيانات الفاتورة الأصلية
    المستخدم يراجع ويعدّل ثم يحفظ
    """
    original = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)

    # تحديد نوع الفاتورة
    is_service_invoice = original.is_service_invoice
    selected_supplier = original.supplier

    # فلترة المنتجات حسب نوع المورد مع تضمين المنتجات في الفاتورة الأصلية
    original_item_product_ids = list(original.items.values_list("product_id", flat=True))

    from django.db import models
    if is_service_invoice:
        products = Product.objects.filter(models.Q(is_active=True, is_service=True) | models.Q(id__in=original_item_product_ids)).order_by("name")
    else:
        products = Product.objects.filter(models.Q(is_active=True, is_service=False, is_bundle=False) | models.Q(id__in=original_item_product_ids)).order_by("name")

    suppliers = Supplier.objects.filter(is_active=True).order_by("name")
    warehouses = Warehouse.objects.filter(is_active=True).order_by("name")

    # جلب التصنيفات للمودال
    from product.models import Category
    if is_service_invoice:
        product_categories = Category.objects.filter(
            is_active=True, products__is_active=True, products__is_service=True
        ).distinct().order_by("name")
    else:
        product_categories = Category.objects.filter(
            is_active=True, products__is_active=True, products__is_service=False, products__is_bundle=False
        ).distinct().order_by("name")

    # رقم الفاتورة الجديد
    last_purchase = Purchase.objects.order_by("-id").first()
    next_purchase_number = f"PUR{(last_purchase.id + 1 if last_purchase else 1):04d}"

    # تحديد نوع الفاتورة وحساب الدفع والدفعة المقدمة
    first_payment = original.payments.order_by("id").first()
    payment_account_code = ""
    if first_payment:
        payment_account_code = first_payment.payment_method or (
            first_payment.financial_account.code if first_payment.financial_account else ""
        )

    down_payment_amount = 0

    if original.payment_method == "credit":
        invoice_type = "credit"
    elif original.payment_method == "credit_with_downpayment":
        invoice_type = "credit_with_downpayment"
        if first_payment:
            down_payment_amount = float(first_payment.amount)
    else:
        invoice_type = "cash"
        if not payment_account_code and original.payment_method not in ["cash", "bank_transfer", "check"]:
            payment_account_code = original.payment_method

    # بيانات الخصم والتسوية
    discount_val = float(original.discount) if getattr(original, 'discount', 0) else 0
    discount_type = getattr(original, 'discount_type', 'fixed') or "fixed"

    adj_name = getattr(original, 'adjustment_name', '') or ""
    adj_amount = float(getattr(original, 'adjustment_amount', 0)) if getattr(original, 'adjustment_amount', 0) else 0
    adj_type = "subtract" if adj_amount < 0 else "add"
    abs_adj_amount = abs(adj_amount)

    # تحضير بيانات البنود للـ template متضمنة الاسم والكود
    import json
    duplicate_items = json.dumps([
        {
            "product_id": item.product.id,
            "code": getattr(item.product, 'code', None) or getattr(item.product, 'sku', '') or getattr(item.product, 'barcode', '') or "",
            "name": item.product.name,
            "quantity": float(item.quantity),
            "unit_price": float(item.unit_price),
            "discount": float(item.discount),
            "total": float(item.total),
            "is_service": item.product.is_service,
            "details": item.details or "",
        }
        for item in original.items.all()
    ])

    form = PurchaseForm(initial={
        "date": timezone.localdate(),
        "supplier": original.supplier,
        "warehouse": original.warehouse,
        "discount": discount_val,
        "discount_type": discount_type,
        "adjustment_name": adj_name,
        "adjustment_type": adj_type,
        "adjustment_amount": abs_adj_amount,
        "notes": original.notes,
        "payment_method": payment_account_code,
        "invoice_type": invoice_type,
        "down_payment_amount": down_payment_amount,
        "financial_category": original.financial_category,
    })

    from financial.models import Currency
    currencies_qs = Currency.objects.filter(is_active=True).order_by("code")

    context = {
        "form": form,
        "products": products,
        "product_categories": product_categories,
        "suppliers": suppliers,
        "warehouses": warehouses,
        "currencies": currencies_qs,
        "active_currencies": currencies_qs,
        "next_purchase_number": next_purchase_number,
        "selected_supplier": selected_supplier,
        "is_service_invoice": is_service_invoice,
        "supplier_type_code": selected_supplier.get_primary_type_code() if selected_supplier else None,
        "default_warehouse": original.warehouse or (warehouses.first() if warehouses.exists() else None),
        # بيانات النسخ
        "is_duplicate": True,
        "duplicate_from": original.number,
        "duplicate_items": duplicate_items,
        "duplicate_invoice_type": invoice_type,
        "duplicate_payment_method": payment_account_code,
        "duplicate_down_payment_amount": down_payment_amount,
        "duplicate_financial_category_id": f"cat_{original.financial_category.id}" if original.financial_category else None,
        "duplicate_discount": discount_val,
        "duplicate_discount_type": discount_type,
        "duplicate_adjustment_name": adj_name,
        "duplicate_adjustment_type": adj_type,
        "duplicate_adjustment_amount": abs_adj_amount,
        "show_line_details": original.show_line_details if original.show_line_details is not None else (SystemSetting.get_bool("show_purchase_invoice_line_details", False) or SystemSetting.get_bool("show_purchase_line_details", False)),
        "page_title": f"نسخ فاتورة - {original.number}",
        "page_subtitle": f"نسخة من فاتورة {original.number} | {original.supplier.name}",
        "page_icon": "fas fa-copy",
        "header_buttons": [
            {
                "url": reverse("purchase:purchase_detail", kwargs={"pk": original.pk}),
                "icon": "fa-arrow-right",
                "text": "العودة للفاتورة الأصلية",
                "class": "btn-secondary",
            },
        ],
        "breadcrumb_items": [
            {"title": "الرئيسية", "url": reverse("core:dashboard"), "icon": "fas fa-home"},
            {"title": "المشتريات", "url": reverse("purchase:purchase_list"), "icon": "fas fa-shopping-bag"},
            {"title": original.number, "url": reverse("purchase:purchase_detail", kwargs={"pk": original.pk}), "icon": "fas fa-file-invoice"},
            {"title": "نسخ الفاتورة", "active": True},
        ],
    }

    return render(request, "purchase/purchase_form.html", context)
