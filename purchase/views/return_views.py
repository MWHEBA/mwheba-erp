"""
Purchase Return Views
عرض وإدارة مرتجعات المشتريات
"""
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.contrib import messages
from users.decorators import require_permission
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.urls import reverse
from decimal import Decimal
import json
import logging

from django.core.paginator import Paginator
from datetime import datetime
from supplier.models import Supplier
from purchase.models import Purchase, PurchaseItem, PurchaseReturn, PurchaseReturnItem
from purchase.forms import PurchaseReturnForm
from core.models import SystemSetting
from core.services.whatsapp_service import WhatsAppService
from users.services.data_scoping_service import DataScopingService

logger = logging.getLogger(__name__)


@login_required
@require_permission("purchase.add_purchasereturn")
def purchase_return(request, pk):
    """
    إرجاع فاتورة المشتريات
    """
    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)
    items = purchase.items.all()

    # الحصول على الكميات المرتجعة سابقاً لكل عنصر
    previously_returned_quantities = {}
    for item in items:
        returned_items = PurchaseReturnItem.objects.filter(
            purchase_item=item, purchase_return__status__in=["draft", "confirmed"]
        )
        previously_returned_quantities[item.id] = sum(
            returned_item.quantity for returned_item in returned_items
        )

    if request.method == "POST":
        try:
            # استيراد StockMovement محلياً لتجنب مشاكل الاستيراد الدائري
            from product.models import StockMovement
            
            with transaction.atomic():
                # إنشاء مرتجع المشتريات
                return_data = {
                    "date": request.POST.get("date") or timezone.localdate(),
                    "warehouse": purchase.warehouse.id,  # استخدام نفس مخزن الفاتورة
                    "notes": request.POST.get("notes", ""),
                }

                return_form = PurchaseReturnForm(return_data)
                if return_form.is_valid():
                    purchase_return = return_form.save(commit=False)
                    purchase_return.purchase = purchase
                    purchase_return.created_by = request.user
                    purchase_return.warehouse = (
                        purchase.warehouse
                    )  # استخدام نفس مخزن الفاتورة

                    # تعيين قيم افتراضية للحقول المطلوبة
                    purchase_return.subtotal = 0
                    purchase_return.discount = 0
                    purchase_return.tax = 0
                    purchase_return.total = 0

                    # تحديد رقم المرتجع
                    if not purchase_return.number:
                        from django.utils.crypto import get_random_string

                        purchase_return.number = f"RET-{get_random_string(6).upper()}"

                    purchase_return.save()

                    # إضافة بنود المرتجع
                    item_ids = request.POST.getlist("item_id")
                    return_quantities = request.POST.getlist("return_quantity")
                    return_reasons = request.POST.getlist("return_reason")

                    valid_items = False  # التحقق من وجود منتجات مرتجعة
                    subtotal = 0
                    for i in range(len(item_ids)):
                        try:
                            parsed_qty = int(float(return_quantities[i]))
                        except (TypeError, ValueError):
                            continue
                        if not item_ids[i] or parsed_qty <= 0:
                            continue  # تجاهل البنود الفارغة أو الصفرية

                        purchase_item = get_object_or_404(
                            PurchaseItem, id=item_ids[i], purchase=purchase
                        )
                        return_quantity = parsed_qty
                        previously_returned = previously_returned_quantities.get(
                            purchase_item.id, 0
                        )
                        available_quantity = (
                            purchase_item.quantity - previously_returned
                        )

                        return_reason = (
                            return_reasons[i]
                            if i < len(return_reasons) and return_reasons[i]
                            else "إرجاع بضاعة"
                        )

                        # التأكد من أن الكمية المرتجعة لا تتجاوز الكمية المتبقية
                        if return_quantity > available_quantity:
                            messages.warning(
                                request,
                                f"تم تعديل الكمية المرتجعة للمنتج {purchase_item.product.name} إلى {available_quantity} (الكمية المتبقية المتاحة للإرجاع)",
                            )
                            return_quantity = available_quantity

                        # تجاهل العناصر التي ليس لديها كمية متاحة للإرجاع
                        if return_quantity <= 0:
                            continue

                        # إنشاء بند المرتجع
                        return_item = PurchaseReturnItem(
                            purchase_return=purchase_return,
                            purchase_item=purchase_item,
                            product=purchase_item.product,
                            quantity=return_quantity,
                            unit_price=purchase_item.unit_price,
                            discount=0,  # تعيين قيمة افتراضية
                            total=(
                                return_quantity * purchase_item.unit_price
                            ),  # حساب الإجمالي
                            reason=return_reason,
                        )
                        return_item.save()

                        valid_items = True  # تم إنشاء بند واحد على الأقل بنجاح

                        # تحديث المجموع (خصم المخزون يتم ذرياً عند التأكيد في purchase_return_confirm)
                        subtotal += return_item.total

                    if not valid_items:
                        # إذا لم يتم إضافة أي بنود صالحة، قم بإلغاء العملية
                        messages.error(
                            request, "يرجى تحديد كمية مرتجعة واحدة على الأقل"
                        )
                        raise Exception("لم يتم تحديد أي منتجات للإرجاع")

                    # تحديث المرتجع واحتساب ضريبة المدخلات المعكوسة
                    purchase_return.subtotal = Decimal(str(subtotal))
                    if purchase.subtotal and purchase.subtotal > Decimal("0.00") and purchase.tax and purchase.tax > Decimal("0.00"):
                        tax_ratio = purchase.tax / purchase.subtotal
                        purchase_return.tax = (purchase_return.subtotal * tax_ratio).quantize(Decimal("0.01"))
                    else:
                        purchase_return.tax = Decimal("0.00")

                    purchase_return.total = purchase_return.subtotal + purchase_return.tax
                    purchase_return.save()

                    # Trigger Tax Reversal Audit if original audit exists
                    try:
                        from financial.models import TaxDeterminationAudit
                        from financial.services.tax_service import TaxDeterminationService
                        orig_audit = TaxDeterminationAudit.objects.filter(document_type="PurchaseInvoice", document_id=purchase.id).first()
                        if orig_audit and purchase_return.tax > Decimal("0.00"):
                            TaxDeterminationService.process_tax_reversal(
                                audit_id=orig_audit.id,
                                reversal_amount=purchase_return.tax,
                                reason=f"مرتجع مشتريات #{purchase_return.number}",
                                user=request.user
                            )
                    except Exception as tax_rev_err:
                        logger.warning(f"Could not log tax reversal for purchase return: {tax_rev_err}")

                    messages.success(request, "تم إنشاء مرتجع المشتريات بنجاح")
                    return redirect("purchase:purchase_detail", pk=purchase.pk)
                else:
                    for field, errors in return_form.errors.items():
                        for error in errors:
                            messages.error(request, f"خطأ في حقل {field}: {error}")
        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء إنشاء مرتجع المشتريات: {str(e)}")
            logger.error(f"Error creating purchase return: {str(e)}")

    # حساب الكميات المتبقية للعرض
    available_quantities = {}
    for item in items:
        available_quantities[item.id] = item.quantity - previously_returned_quantities.get(item.id, 0)
    
    context = {
        "purchase": purchase,
        "items": items,
        "page_title": f"مرتجع مشتريات",
        "page_subtitle": f"فاتورة {purchase.number} | {purchase.supplier.name}",
        "page_icon": "fas fa-undo-alt",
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
            {"title": "مرتجع مشتريات", "active": True},
        ],
        "previously_returned_quantities": previously_returned_quantities,
        "has_returns": any(previously_returned_quantities.values()),
    }
    return render(request, "purchase/purchase_return.html", context)


@login_required
@require_permission("purchase.view_purchasereturn")
def purchase_return_list(request):
    """
    عرض وإدارة مرتجعات المشتريات وفق النظام الموحد ERP
    """
    scoped_purchases = DataScopingService.get_scoped_purchases(request.user)
    base_qs = PurchaseReturn.objects.filter(purchase__in=scoped_purchases)
    queryset = base_qs.select_related("purchase", "purchase__supplier").order_by("-date", "-id")

    # الفلترة
    supplier_id = request.GET.get("supplier")
    status_filter = request.GET.get("status")
    date_from = request.GET.get("date_from")
    date_to = request.GET.get("date_to")

    if supplier_id:
        queryset = queryset.filter(purchase__supplier_id=supplier_id)
    if status_filter:
        queryset = queryset.filter(status=status_filter)
    if date_from:
        try:
            d_from = datetime.strptime(date_from, "%Y-%m-%d").date()
            queryset = queryset.filter(date__gte=d_from)
        except ValueError:
            pass
    if date_to:
        try:
            d_to = datetime.strptime(date_to, "%Y-%m-%d").date()
            queryset = queryset.filter(date__lte=d_to)
        except ValueError:
            pass

    # الكروت الإحصائية المعزولة أمنياً
    total_returns_count = base_qs.count()
    total_returns_amount = base_qs.aggregate(total=Sum("total"))["total"] or 0
    confirmed_returns_count = base_qs.filter(status="confirmed").count()
    draft_returns_count = base_qs.filter(status="draft").count()

    # Pagination SSR
    from core.utils import paginate_queryset
    pagination_context = paginate_queryset(queryset, request)
    page_obj = pagination_context["page_obj"]

    curr_sym = SystemSetting.get_currency_symbol()

    # تجهيز بيانات الجدول الموحد
    return_headers = [
        {"key": "id", "label": "#", "width": "5%", "class": "text-center"},
        {"key": "purchase_number", "label": "الفاتورة الأصلية", "width": "15%", "format": "html"},
        {"key": "supplier_name", "label": "المورد", "width": "25%"},
        {"key": "date", "label": "تاريخ المرتجع", "width": "15%", "class": "text-center"},
        {"key": "total_amount", "label": "إجمالي المرتجع", "width": "15%", "class": "text-end fw-bold"},
        {"key": "status", "label": "الحالة", "width": "10%", "class": "text-center", "format": "html"},
        {"key": "actions", "label": "الإجراءات", "width": "15%", "class": "text-center text-nowrap"}
    ]

    purchase_returns_data = []
    for ret in page_obj:
        if ret.status == 'confirmed':
            status_badge = '<span class="badge bg-success">مؤكد</span>'
        elif ret.status == 'cancelled':
            status_badge = '<span class="badge bg-danger">ملغي</span>'
        else:
            status_badge = '<span class="badge bg-secondary">مسودة</span>'

        purchase_num_html = f'<a href="/purchases/{ret.purchase.id}/" class="text-primary fw-bold">{ret.purchase.number}</a>' if ret.purchase else '-'
        actions_html = f'<a href="/purchases/returns/{ret.id}/" class="btn btn-sm btn-outline-primary" title="عرض"><i class="fas fa-eye"></i></a>'

        purchase_returns_data.append({
            'id': ret.id,
            'purchase_number': purchase_num_html,
            'supplier_name': ret.purchase.supplier.name if (ret.purchase and ret.purchase.supplier) else '-',
            'date': ret.date.strftime('%Y-%m-%d') if ret.date else '-',
            'total_amount': f'{ret.total:,.2f} {curr_sym}',
            'status': status_badge,
            'actions': actions_html,
        })

    suppliers = Supplier.objects.filter(is_active=True).order_by("name")

    context = {
        "returns": page_obj,
        "page_obj": page_obj,
        **pagination_context,
        "purchase_returns_data": purchase_returns_data,
        "return_headers": return_headers,
        "total_returns_count": total_returns_count,
        "total_returns_amount": total_returns_amount,
        "confirmed_returns_count": confirmed_returns_count,
        "draft_returns_count": draft_returns_count,
        "suppliers": suppliers,
        "currency_symbol": curr_sym,
        "active_menu": "purchases",
        "title": "مرتجعات المشتريات",
        "page_title": "مرتجعات المشتريات",
        "page_subtitle": "عرض وإدارة جميع مرتجعات المشتريات",
        "page_icon": "fas fa-undo-alt",
        "header_buttons": [
            {
                "url": reverse("purchase:purchase_list"),
                "icon": "fa-shopping-cart",
                "text": "المشتريات",
                "class": "btn-outline-primary",
            },
        ],
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {
                "title": "المشتريات",
                "url": reverse("purchase:purchase_list"),
                "icon": "fas fa-truck",
            },
            {"title": "مرتجعات المشتريات", "active": True},
        ],
    }

    return render(request, "purchase/purchase_return_list.html", context)


@login_required
@require_permission("purchase.view_purchasereturn")
def purchase_return_detail(request, pk):
    """
    عرض تفاصيل مرتجع المشتريات
    """
    purchase_return = get_object_or_404(
        PurchaseReturn.objects.filter(purchase__in=DataScopingService.get_scoped_purchases(request.user)),
        pk=pk
    )

    from django.contrib.contenttypes.models import ContentType
    ct_id = ContentType.objects.get_for_model(PurchaseReturn).id
    supplier_id = getattr(getattr(purchase_return, 'purchase', None), 'supplier_id', None)

    header_buttons = []
    if purchase_return.status == 'draft':
        header_buttons.extend([
            {
                "url": reverse("purchase:purchase_return_confirm", kwargs={"pk": purchase_return.pk}),
                "icon": "fa-check",
                "text": "تأكيد المرتجع",
                "class": "btn-success",
                "is_post": True,
                "confirm_message": "هل أنت متأكد من تأكيد هذا المرتجع؟ سيتم خصم الكميات من المخزون.",
            },
            {
                "url": reverse("purchase:purchase_return_cancel", kwargs={"pk": purchase_return.pk}),
                "icon": "fa-times",
                "text": "إلغاء المرتجع",
                "class": "btn-danger",
                "is_post": True,
                "confirm_message": "هل أنت متأكد من إلغاء هذا المرتجع؟",
            },
        ])
    elif purchase_return.status == 'confirmed':
        supplier_obj = getattr(purchase_return.purchase, 'supplier', None) if getattr(purchase_return, 'purchase', None) else None
        header_buttons.append({
            "url": "#",
            "icon": "fab fa-whatsapp",
            "text": "إرسال واتساب",
            "class": "btn-success",
            "onclick": f"openWhatsAppModal({json.dumps({'contentTypeId': ct_id, 'objectId': purchase_return.pk, 'partnerId': supplier_id or None, 'partnerType': 'supplier', 'phone': WhatsAppService.get_partner_best_mobile(supplier_obj), 'docNumber': purchase_return.number or str(purchase_return.pk), 'docTitle': 'مرتجع مشتريات', 'hasPdf': True})}); return false;",
        })

    context = {
        "purchase_return": purchase_return,
        "page_title": f"مرتجع رقم {purchase_return.number}",
        "page_subtitle": f"فاتورة {purchase_return.purchase.number} | {purchase_return.purchase.supplier.name}",
        "page_icon": "fas fa-undo-alt",
        "header_buttons": header_buttons,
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
                "title": "مرتجعات المشتريات",
                "url": reverse("purchase:purchase_return_list"),
                "icon": "fas fa-undo-alt",
            },
            {"title": purchase_return.number, "active": True},
        ],
    }

    return render(request, "purchase/purchase_return_detail.html", context)


@login_required
@require_permission("purchase.change_purchasereturn")
@require_POST
def purchase_return_confirm(request, pk):
    """
    تأكيد مرتجع المشتريات وتغيير حالته من مسودة إلى مؤكد
    """
    purchase_return = get_object_or_404(
        PurchaseReturn.objects.filter(purchase__in=DataScopingService.get_scoped_purchases(request.user)),
        pk=pk
    )

    # التأكد من أن المرتجع في حالة مسودة
    if purchase_return.status != "draft":
        messages.error(request, "لا يمكن تأكيد مرتجع تم تأكيده أو إلغاؤه من قبل")
        return redirect("purchase:purchase_return_detail", pk=purchase_return.pk)

    try:
        with transaction.atomic():
            from governance.services.movement_service import MovementService
            from purchase.services.purchase_service import PurchaseService
            from financial.services.accounting_integration_service import AccountingIntegrationService

            journal_entry = PurchaseService._create_return_journal_entry(purchase_return, request.user)
            if journal_entry:
                purchase_return.journal_entry = journal_entry

            _, rate, _ = AccountingIntegrationService._get_document_currency_context(purchase_return.purchase)
            movement_service = MovementService()
            for return_item in purchase_return.items.select_related('product').all():
                unit_cost_func = (Decimal(str(return_item.unit_price or 0)) * rate).quantize(Decimal('0.0001'))
                movement_service.process_movement(
                    product_id=return_item.product_id,
                    quantity_change=-abs(return_item.quantity),
                    movement_type='out',
                    source_reference=f"PURCHASE_RETURN:{purchase_return.number}",
                    idempotency_key=f"SM:purchase_return:{purchase_return.id}:item:{return_item.id}",
                    user=request.user,
                    unit_cost=unit_cost_func,
                    warehouse_id=purchase_return.warehouse_id,
                    document_number=purchase_return.number,
                    notes=f"مرتجع مشتريات - {return_item.reason or 'إرجاع بضاعة'}",
                    skip_accounting=True,
                    existing_journal_entry=journal_entry,
                )

            # تحديث حالة المرتجع إلى مؤكد
            purchase_return.status = "confirmed"
            purchase_return.save()

            # يمكن هنا إضافة أي إجراءات إضافية مثل تحديث حسابات المورد
            # أو إنشاء قيود محاسبية أو إرسال إشعارات للموردين المعنيين

            messages.success(request, "تم تأكيد مرتجع المشتريات بنجاح")
    except Exception as e:
        logger.error(f"Error confirming purchase return: {str(e)}")
        messages.error(request, f"حدث خطأ أثناء تأكيد المرتجع: {str(e)}")

    return redirect("purchase:purchase_return_detail", pk=purchase_return.pk)


@login_required
@require_permission("purchase.change_purchasereturn")
@require_POST
def purchase_return_cancel(request, pk):
    """
    إلغاء مرتجع المشتريات وتغيير حالته إلى ملغي
    """
    purchase_return = get_object_or_404(
        PurchaseReturn.objects.filter(purchase__in=DataScopingService.get_scoped_purchases(request.user)),
        pk=pk
    )

    # التأكد من أن المرتجع في حالة مسودة
    if purchase_return.status != "draft":
        messages.error(request, "لا يمكن إلغاء مرتجع تم تأكيده أو إلغاؤه من قبل")
        return redirect("purchase:purchase_return_detail", pk=purchase_return.pk)

    try:
        with transaction.atomic():
            # تحديث حالة المرتجع إلى ملغي
            purchase_return.status = "cancelled"
            purchase_return.save()

            # يمكن هنا إضافة أي إجراءات إضافية مثل عكس حركات المخزون المرتبطة بالمرتجع

            messages.success(request, "تم إلغاء مرتجع المشتريات بنجاح")
    except Exception as e:
        logger.error(f"Error cancelling purchase return: {str(e)}")
        messages.error(request, f"حدث خطأ أثناء إلغاء المرتجع: {str(e)}")

    return redirect("purchase:purchase_return_detail", pk=purchase_return.pk)
