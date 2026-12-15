"""
Purchase Payment Views
عرض وإدارة دفعات المشتريات
"""
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.contrib import messages
from users.decorators import require_permission
from users.services.data_scoping_service import DataScopingService
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.urls import reverse
from django.http import JsonResponse
from datetime import datetime
import logging

from purchase.models import Purchase, PurchasePayment
from purchase.forms import PurchasePaymentForm, PurchasePaymentEditForm

logger = logging.getLogger(__name__)


@login_required
@require_permission("purchase.view_purchasepayment")
def payment_detail(request, pk):
    """
    عرض تفاصيل دفعة المشتريات
    """
    payment = get_object_or_404(PurchasePayment, pk=pk)
    purchase = payment.purchase

    # معلومات إضافية للدفعة
    financial_info = {
        "has_journal_entry": bool(payment.financial_transaction),
        "journal_entry": payment.financial_transaction,
        "sync_status": payment.financial_status,
        "sync_error": payment.financial_error,
        "can_edit": payment.can_edit,
        "can_delete": payment.can_delete,
        "is_synced": payment.is_financially_synced,
    }

    context = {
        "payment": payment,
        "purchase": purchase,
        "invoice": purchase,  # للتوافق مع القوالب المشتركة
        "financial_info": financial_info,
        "page_title": f"دفعة رقم #{payment.id}",
        "page_subtitle": f"فاتورة {purchase.number} | {purchase.supplier.name}",
        "page_icon": "fas fa-money-bill-wave",
        "header_buttons": [],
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
                "title": purchase.supplier.name,
                "url": reverse("supplier:supplier_detail", args=[purchase.supplier.pk]),
                "icon": "fas fa-truck",
            },
            {
                "title": f"فاتورة {purchase.number}",
                "url": reverse("purchase:purchase_detail", kwargs={"pk": purchase.pk}),
                "icon": "fas fa-file-invoice",
            },
            {
                "title": f"دفعة #{payment.id}",
                "active": True,
                "icon": "fas fa-money-bill-wave",
            },
        ],
    }

    return render(request, "purchase/payment_detail.html", context)


@login_required
@require_permission("purchase.add_purchasepayment")
def add_payment(request, pk):
    """
    إضافة دفعة لفاتورة الشراء - محدث بالتكامل المالي الشامل
    """
    import uuid
    from decimal import Decimal
    from financial.models import CostCenter, ChartOfAccounts, Currency
    from financial.exceptions import FinancialValidationError
    from financial.services.validation_service import FinancialValidationService
    from purchase.services.purchase_service import PurchaseService
    
    purchase = get_object_or_404(DataScopingService.get_scoped_purchases(request.user), pk=pk)

    # التحقق من أن الفاتورة غير مسددة بالكامل
    if purchase.amount_due <= Decimal('0.00') or purchase.payment_status == 'paid':
        messages.info(request, f"فاتورة المشتريات #{purchase.number} مسددة بالكامل بالفعل.")
        return redirect("purchase:purchase_detail", pk=purchase.pk)

    if request.method == "POST":
        form = PurchasePaymentForm(request.POST, purchase=purchase)
        if form.is_valid():
            try:
                pm = request.POST.get('payment_method') or form.cleaned_data.get('payment_method')
                amount = form.cleaned_data['amount']

                # معالجة خاصة للسداد من الرصيد المسبق للمورد
                if pm == 'PREPAID_BALANCE':
                    payment_data = {
                        'amount': amount,
                        'payment_method': 'PREPAID_BALANCE',
                        'payment_date': form.cleaned_data.get('payment_date', timezone.localdate()),
                        'notes': form.cleaned_data.get('notes', ''),
                        'idempotency_key': request.POST.get('idempotency_token'),
                    }
                    payment = PurchaseService.process_payment(purchase, payment_data, request.user)
                    messages.success(request, f"تم خصم الدفعة بنجاح من الرصيد المسبق للمورد - المبلغ: {amount} ج.م")
                    return redirect("purchase:purchase_detail", pk=purchase.pk)

                with transaction.atomic():
                    # حفظ الدفعة أولاً
                    payment = form.save(commit=False)
                    payment.purchase = purchase
                    payment.created_by = request.user

                    # تأكد من أن المبلغ لا يتجاوز المبلغ المستحق
                    if payment.amount > purchase.amount_due:
                        messages.warning(
                            request, _("تم تقليل المبلغ إلى القيمة المستحقة المتبقية")
                        )
                        payment.amount = purchase.amount_due

                    # التحقق من المعاملة المالية قبل الحفظ
                    try:
                        validation_result = FinancialValidationService.validate_transaction(
                            entity=purchase.supplier,
                            transaction_date=payment.payment_date,
                            entity_type='supplier',
                            transaction_type='purchase_payment',
                            transaction_amount=float(payment.amount),
                            user=request.user,
                            module='purchase',
                            view_name='add_payment',
                            request=request,
                            raise_exception=True,
                            log_failures=True
                        )
                    except FinancialValidationError as e:
                        messages.error(request, str(e))
                        raise

                    # استخراج الحساب المالي والعملات
                    acc = ChartOfAccounts.objects.filter(code=payment.payment_method, is_active=True).first()
                    payment.financial_account = acc
                    if acc and acc.currency:
                        payment.payment_currency = acc.currency
                    else:
                        from financial.services.exchange_rate_service import ExchangeRateService
                        func_curr_obj = ExchangeRateService.get_functional_currency()
                        if isinstance(func_curr_obj, Currency):
                            payment.payment_currency = func_curr_obj
                        else:
                            curr_code = getattr(func_curr_obj, 'code', 'EGP')
                            payment.payment_currency = Currency.objects.filter(code=curr_code).first()
                    
                    # قراءة سعر صرف السداد والمبلغ المدفوع بعملة الخزينة
                    raw_pmt_rate = form.cleaned_data.get('payment_exchange_rate') or request.POST.get('payment_exchange_rate')
                    if raw_pmt_rate:
                        try:
                            payment.payment_exchange_rate = Decimal(str(raw_pmt_rate))
                        except Exception:
                            payment.payment_exchange_rate = Decimal('1.000000')
                    elif payment.payment_currency and not payment.payment_currency.is_functional:
                        from financial.services.exchange_rate_service import ExchangeRateService
                        payment.payment_exchange_rate = Decimal(str(ExchangeRateService.get_rate(payment.payment_currency) or 1.0))
                    else:
                        payment.payment_exchange_rate = Decimal('1.000000')

                    treasury_code = acc.currency_code if acc else 'EGP'
                    inv_code = purchase.currency.code if (purchase.currency and purchase.currency.code) else 'EGP'
                    inv_rate = purchase.exchange_rate if hasattr(purchase, 'exchange_rate') and purchase.exchange_rate else Decimal('1.000000')

                    from financial.services.exchange_rate_service import ExchangeRateService
                    settlement = ExchangeRateService.calculate_payment_settlement(
                        invoice_amount=payment.amount,
                        invoice_currency_code=inv_code,
                        invoice_rate=inv_rate,
                        payment_currency_code=treasury_code,
                        settlement_rate=payment.payment_exchange_rate,
                    )

                    payment.amount_paid_currency = settlement['amount_paid_currency']
                    payment.amount_functional = settlement['amount_functional']
                    payment.amount_settled_invoice_currency = settlement['settled_invoice_amt']
                    payment.realized_fx_difference = settlement['realized_fx_difference']
                    payment.idempotency_key = request.POST.get('idempotency_token') or None

                    # حفظ الدفعة
                    payment.status = "draft"
                    payment.save()

                    # إنشاء قيد محاسبي للدفعة وترحيلها باستخدام PurchaseService
                    try:
                        journal_entry = PurchaseService._create_payment_journal_entry(
                            payment=payment,
                            user=request.user,
                        )

                        if journal_entry:
                            payment.financial_transaction = journal_entry
                            payment.financial_status = "synced"
                            payment.status = "posted"
                            payment.posted_at = timezone.now()
                            payment.posted_by = request.user
                            payment.save(
                                update_fields=[
                                    "financial_transaction",
                                    "financial_status",
                                    "status",
                                    "posted_at",
                                    "posted_by",
                                    "realized_fx_difference",
                                ]
                            )
                            logger.info(
                                f"✅ تم إنشاء دفعة وقيد محاسبي للفاتورة: {purchase.number}"
                            )
                    except Exception as e:
                        logger.error(f"❌ خطأ في إنشاء القيد المحاسبي: {str(e)}")
                        raise

                    # تحديث حالة فاتورة الشراء
                    purchase.refresh_from_db()
                    if purchase.amount_due <= 0:
                        purchase.payment_status = "paid"
                    elif purchase.amount_paid > 0:
                        purchase.payment_status = "partially_paid"
                    purchase.save()

                    messages.success(request, _("تم تسجيل الدفعة وترحيلها بنجاح"))
                    return redirect("purchase:purchase_detail", pk=purchase.pk)

            except FinancialValidationError as e:
                logger.warning(f"فشل التحقق المالي لدفعة المشتريات: {str(e)}")
                messages.error(request, str(e))
            except Exception as e:
                logger.error(f"خطأ في حفظ دفعة المشتريات: {str(e)}")
                messages.error(request, f"حدث خطأ أثناء حفظ الدفعة: {str(e)}")
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"خطأ في الحقل {field}: {error}")
    else:
        from financial.services.exchange_rate_service import ExchangeRateService
        latest_rate = Decimal('1.000000')
        if purchase.currency and not purchase.currency.is_functional:
            latest_rate = ExchangeRateService.get_exchange_rate(purchase.currency)
        elif hasattr(purchase, 'exchange_rate') and purchase.exchange_rate:
            latest_rate = purchase.exchange_rate

        initial_data = {
            "amount": purchase.amount_due,
            "payment_date": timezone.localdate(),
            "payment_exchange_rate": latest_rate,
        }
        form = PurchasePaymentForm(initial=initial_data, purchase=purchase)

    supplier_prepaid = Decimal('0.00')
    if purchase.supplier and hasattr(purchase.supplier, 'available_prepaid_balance'):
        supplier_prepaid = purchase.supplier.available_prepaid_balance

    context = {
        "invoice": purchase,
        "form": form,
        "is_purchase": True,
        "supplier_prepaid_balance": supplier_prepaid,
        "cost_centers": CostCenter.objects.filter(is_active=True).order_by('code'),
        "idempotency_token": uuid.uuid4().hex,
        "page_title": f"إضافة دفعة - فاتورة مشتريات #{purchase.number}",
        "page_subtitle": f"المبلغ المستحق: {purchase.amount_due} ج.م | المورد: {purchase.supplier.name if purchase.supplier else '-'}",
        "page_icon": "fas fa-money-bill-wave",
        "header_buttons": [
            {
                "url": reverse("purchase:purchase_detail", kwargs={"pk": purchase.pk}),
                "icon": "fa-arrow-right",
                "text": "العودة للفاتورة",
                "class": "btn-outline-secondary",
            }
        ],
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
            {
                "title": f"فاتورة {purchase.number}",
                "url": reverse("purchase:purchase_detail", kwargs={"pk": purchase.pk}),
            },
            {"title": "إضافة دفعة", "active": True},
        ],
    }

    return render(request, "purchase/purchase_payment_form.html", context)


@login_required
@require_permission("financial.change_journalentry")
@require_POST
def post_payment(request, payment_id):
    """
    ترحيل دفعة مشتريات - إنشاء القيود المحاسبية
    """
    payment = get_object_or_404(
        PurchasePayment.objects.filter(purchase__in=DataScopingService.get_scoped_purchases(request.user)),
        pk=payment_id,
    )

    # التحقق من أن الدفعة مسودة
    if payment.status != "draft":
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': 'لا يمكن ترحيل دفعة مرحّلة مسبقاً'}, status=400)
        messages.error(request, "لا يمكن ترحيل دفعة مرحّلة مسبقاً")
        return redirect("purchase:purchase_detail", pk=payment.purchase.pk)

    try:
        with transaction.atomic():
            # استخدام PurchaseService للترحيل (Single Source of Truth)
            from purchase.services.purchase_service import PurchaseService

            journal_entry = PurchaseService._create_payment_journal_entry(
                payment=payment,
                user=request.user
            )

            if journal_entry:
                # تحديث حالة الدفعة
                # ملاحظة: القيد تم ربطه بالدفعة في الـ service، نحتاج فقط تحديث الحالة
                payment.refresh_from_db()  # تحديث البيانات من قاعدة البيانات
                payment.status = "posted"
                payment.posted_at = timezone.now()
                payment.posted_by = request.user
                payment.save(update_fields=["status", "posted_at", "posted_by"])
                
                # تحديث حالة الدفع للفاتورة
                payment.purchase.update_payment_status()

                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return JsonResponse({
                        'success': True,
                        'message': f'تم ترحيل الدفعة بنجاح - القيد: {journal_entry.number}'
                    })
                
                messages.success(
                    request,
                    f'تم ترحيل الدفعة بنجاح - القيد: {journal_entry.number}',
                )
            else:
                error_msg = 'فشل إنشاء القيد المحاسبي - تحقق من الحسابات المحاسبية'
                logger.error(f"Journal entry is None for payment {payment_id}")
                
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return JsonResponse({'success': False, 'error': error_msg}, status=500)
                messages.error(request, error_msg)

    except Exception as e:
        logger.error(f"خطأ في ترحيل الدفعة {payment_id}: {str(e)}")
        import traceback
        logger.error(traceback.format_exc())
        
        error_msg = f"خطأ: {str(e)}"
        
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': error_msg}, status=500)
        messages.error(request, f"حدث خطأ أثناء الترحيل: {str(e)}")

    return redirect("purchase:purchase_detail", pk=payment.purchase.pk)


@login_required
@require_permission("financial.change_journalentry")
@require_POST
def unpost_payment(request, payment_id):
    """
    إلغاء ترحيل دفعة مشتريات
    """
    payment = get_object_or_404(
        PurchasePayment.objects.filter(purchase__in=DataScopingService.get_scoped_purchases(request.user)),
        pk=payment_id,
    )

    if not payment.is_posted:
        messages.warning(request, "هذه الدفعة غير مرحلة")
    else:
        try:
            result = payment.unpost(user=request.user, reason=f"إلغاء ترحيل دفعة مشتريات رقم {payment.id}")
            if result.get("success"):
                messages.success(request, "تم إلغاء ترحيل الدفعة بنجاح")
            else:
                messages.error(request, result.get("message", "فشل إلغاء الترحيل"))
        except Exception as e:
            logger.error(f"خطأ في إلغاء ترحيل الدفعة {payment_id}: {str(e)}")
            messages.error(request, f"حدث خطأ أثناء إلغاء الترحيل: {str(e)}")

    return redirect("purchase:purchase_detail", pk=payment.purchase.pk)


@login_required
@require_permission("purchase.change_purchasepayment")
def edit_payment(request, payment_id):
    """
    تعديل دفعة مشتريات - نظام مبسط وفعال
    """
    payment = get_object_or_404(PurchasePayment, pk=payment_id)

    # استيراد خدمة التعديل
    try:
        from financial.services.payment_edit_service import PaymentEditService
    except ImportError:
        messages.error(request, "خدمة تعديل الدفعات غير متاحة")
        return redirect("purchase:purchase_detail", pk=payment.purchase.pk)

    # فحص الصلاحيات
    permissions = PaymentEditService.get_edit_permissions(request.user, payment)
    if not permissions["can_edit"]:
        messages.error(request, "ليس لديك صلاحية تعديل هذه الدفعة")
        return redirect("purchase:purchase_detail", pk=payment.purchase.pk)

    if request.method == "POST":
        form = PurchasePaymentEditForm(
            request.POST, instance=payment, purchase=payment.purchase
        )
        if form.is_valid():
            try:
                # تحضير بيانات التعديل
                new_data = {
                    "amount": form.cleaned_data["amount"],
                    "payment_date": form.cleaned_data["payment_date"],
                    "payment_method": form.cleaned_data["payment_method"],
                    "financial_account": form.cleaned_data["financial_account"],
                    "reference_number": form.cleaned_data.get("reference_number", ""),
                    "notes": form.cleaned_data.get("notes", ""),
                }

                # تنفيذ التعديل عبر الخدمة
                result = PaymentEditService.edit_payment(
                    payment=payment,
                    payment_type="purchase",
                    new_data=new_data,
                    user=request.user,
                )

                if result["success"]:
                    messages.success(request, result["message"])
                    # إضافة معلومات لعرض SweetAlert إذا كانت الدفعة مسودة
                    if payment.status == "draft":
                        # إضافة معلومات لعرض SweetAlert
                        request.session["show_post_alert"] = {
                            "payment_id": payment.id,
                            "payment_type": "purchase",
                        }
                    return redirect("purchase:purchase_detail", pk=payment.purchase.pk)
                else:
                    messages.error(request, result["message"])

            except Exception as e:
                logger.error(f"خطأ في تعديل الدفعة {payment_id}: {str(e)}")
                messages.error(request, f"حدث خطأ أثناء تعديل الدفعة: {str(e)}")
        else:
            # عرض أخطاء النموذج
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"خطأ في الحقل {field}: {error}")
    else:
        form = PurchasePaymentEditForm(instance=payment, purchase=payment.purchase)

    context = {
        "form": form,
        "payment": payment,
        "purchase": payment.purchase,
        "permissions": permissions,
        "page_title": f"تعديل الدفعة #{payment.id}",
        "page_subtitle": f"فاتورة {payment.purchase.number} | {payment.purchase.supplier.name}",
        "page_icon": "fas fa-edit",
        "header_buttons": [],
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
                "title": payment.purchase.supplier.name,
                "url": reverse("supplier:supplier_detail", args=[payment.purchase.supplier.pk]),
                "icon": "fas fa-truck",
            },
            {
                "title": f"فاتورة {payment.purchase.number}",
                "url": reverse("purchase:purchase_detail", kwargs={"pk": payment.purchase.pk}),
                "icon": "fas fa-file-invoice",
            },
            {
                "title": f"تعديل دفعة #{payment.id}",
                "active": True,
            },
        ],
    }

    return render(request, "purchase/payment_edit.html", context)


@login_required
@require_permission("financial.change_journalentry")
@require_POST
def unpost_payment_only(request, payment_id):
    """
    إلغاء ترحيل الدفعة فقط (بدون تعديل)
    """
    payment = get_object_or_404(
        PurchasePayment.objects.filter(purchase__in=DataScopingService.get_scoped_purchases(request.user)),
        pk=payment_id,
    )

    # استيراد خدمة التعديل
    try:
        from financial.services.payment_edit_service import PaymentEditService
    except ImportError:
        messages.error(request, "خدمة تعديل الدفعات غير متاحة")
        return redirect("purchase:purchase_detail", pk=payment.purchase.pk)

    # فحص الصلاحيات
    if not PaymentEditService.can_unpost_payment(request.user, payment):
        messages.error(request, "ليس لديك صلاحية إلغاء ترحيل الدفعات")
        return redirect("purchase:purchase_detail", pk=payment.purchase.pk)

    if request.method == "POST":
        reason = request.POST.get("reason", "")

        try:
            result = PaymentEditService.unpost_payment(
                payment=payment,
                payment_type="purchase",
                user=request.user,
                reason=reason,
            )

            if result["success"]:
                messages.success(request, result["message"])
            else:
                messages.error(request, result["message"])

        except Exception as e:
            logger.error(f"خطأ في إلغاء ترحيل الدفعة {payment_id}: {str(e)}")
            messages.error(request, f"حدث خطأ أثناء إلغاء الترحيل: {str(e)}")

    return redirect("purchase:purchase_detail", pk=payment.purchase.pk)


@login_required
@require_permission("purchase.delete_purchasepayment")
def delete_payment(request, payment_id):
    """
    حذف دفعة مشتريات - يُسمح بالحذف فقط للدفعات غير المرحلة
    """
    payment = get_object_or_404(PurchasePayment, pk=payment_id)
    purchase = payment.purchase
    
    # التحقق من إمكانية الحذف
    if not payment.can_delete:
        messages.error(request, "لا يمكن حذف الدفعة المرحلة. يجب إلغاء الترحيل أولاً.")
        return redirect("purchase:purchase_detail", pk=purchase.pk)
    
    if request.method == "POST":
        try:
            # تسجيل العملية في سجل التدقيق قبل الحذف
            if hasattr(payment, 'log_payment_action'):
                payment.log_payment_action(
                    action="delete",
                    user=request.user,
                    description=f"حذف دفعة مشتريات - المبلغ: {payment.amount} - التاريخ: {payment.payment_date}",
                    reason=request.POST.get("reason", "حذف الدفعة"),
                    old_values={
                        "amount": float(payment.amount),
                        "payment_date": payment.payment_date.isoformat(),
                        "payment_method": payment.payment_method,
                        "reference_number": payment.reference_number,
                        "notes": payment.notes,
                        "status": payment.status,
                    }
                )
            # حذف الدفعة المحوكم
            from financial.services.payment_management_service import PaymentManagementService
            PaymentManagementService.delete_payment(payment, user=request.user)
            
            messages.success(request, "تم حذف الدفعة بنجاح")
            
        except Exception as e:
            logger.error(f"خطأ في حذف الدفعة {payment_id}: {str(e)}")
            messages.error(request, f"حدث خطأ أثناء حذف الدفعة: {str(e)}")
    
    return redirect("purchase:purchase_detail", pk=purchase.pk)
