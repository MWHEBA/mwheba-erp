from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.db.models import Sum, Count, Q, F
from django.utils import timezone
from django.urls import reverse
from django.conf import settings
from datetime import datetime, timedelta
import logging
import re

logger = logging.getLogger(__name__)


def _sanitize_tab(tab_value, default):
    """تطهير قيمة التبويب لمنع حقن معاملات غير صالحة في رابط إعادة التوجيه."""
    if isinstance(tab_value, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,50}', tab_value):
        return tab_value
    return default

from supplier.models import Supplier
from purchase.models import Purchase
from core.models import SystemSetting


@login_required
def dashboard(request):
    """
    لوحة التحكم الرئيسية - Corporate ERP مع تطبيق حوكمة الصلاحيات وعزل البيانات (RBAC & Data Scoping)
    """
    from users.services.data_scoping_service import DataScopingService
    from core.models import SystemModule

    now = timezone.now()
    current_year = now.year
    current_month = now.month
    today = now.date()
    curr_sym = SystemSetting.get_currency_symbol()

    user = request.user
    is_super_or_admin = user.is_superuser or getattr(user, 'is_admin', False)

    # 1. صلاحيات المبيعات وعزل البيانات
    can_view_sales = is_super_or_admin or user.has_perm('sale.view_sale') or user.has_perm('sale.view_all_sales')
    sales_month_total = 0
    sales_month_count = 0
    customer_dues = 0
    customer_invoices_headers = []
    customer_invoices_data = []

    if can_view_sales and SystemModule.objects.filter(code__in=['customers_sales', 'sale'], is_enabled=True).exists():
        try:
            from sale.models import Sale
            scoped_sales = DataScopingService.get_scoped_sales(user)
            
            # إحصائيات المبيعات للشهر الحالي بناء على النطاق المسموح
            sales_month = scoped_sales.filter(
                date__month=current_month,
                date__year=current_year
            ).aggregate(
                total=Sum('total'),
                count=Count('id')
            )
            sales_month_total = sales_month.get('total') or 0
            sales_month_count = sales_month.get('count') or 0
            
            # ديون ومستحقات العملاء
            customer_dues_total = scoped_sales.filter(
                payment_status__in=['unpaid', 'partially_paid']
            ).aggregate(total=Sum('total'))['total'] or 0
            
            customer_paid_total = scoped_sales.filter(
                payment_status__in=['unpaid', 'partially_paid']
            ).aggregate(paid=Sum('payments__amount', filter=Q(payments__status='posted')))['paid'] or 0
            
            customer_dues = customer_dues_total - customer_paid_total
            
            # فواتير العملاء المستحقة
            overdue_customer_invoices = scoped_sales.filter(
                payment_status__in=['unpaid', 'partially_paid']
            ).select_related('customer').order_by('date')[:5]
            
            customer_invoices_headers = [
                {'key': 'number', 'label': 'رقم الفاتورة', 'width': '20%', 'format': 'html'},
                {'key': 'customer', 'label': 'العميل', 'width': '25%'},
                {'key': 'date', 'label': 'التاريخ', 'width': '15%', 'class': 'text-center'},
                {'key': 'days_overdue', 'label': 'أيام التأخير', 'width': '15%', 'class': 'text-center', 'format': 'html'},
                {'key': 'amount', 'label': 'المبلغ المستحق', 'width': '25%', 'class': 'text-end fw-bold'}
            ]
            
            for invoice in overdue_customer_invoices:
                days_overdue = (today - invoice.date).days
                if days_overdue > 60:
                    badge_class = 'bg-danger'
                elif days_overdue > 30:
                    badge_class = 'bg-warning'
                else:
                    badge_class = 'bg-info'
                
                remaining = invoice.amount_due
                customer_invoices_data.append({
                    'number': f'<a href="/sales/{invoice.id}/" class="text-primary">{invoice.number}</a>',
                    'customer': invoice.customer.name if invoice.customer else '-',
                    'date': invoice.date.strftime('%d-%m-%Y'),
                    'days_overdue': f'<span class="badge {badge_class}">{days_overdue} يوم</span>',
                    'amount': f'{remaining:,.2f} {curr_sym}'
                })
        except Exception as e:
            logger.warning(f"Error calculating scoped sales for dashboard: {e}")

    # 2. صلاحيات المشتريات
    can_view_purchases = is_super_or_admin or user.has_perm('purchase.view_purchase')
    purchases_month = {'total': 0, 'count': 0}
    purchases_month_total = 0
    supplier_dues = 0
    supplier_invoices_headers = []
    supplier_invoices_data = []

    if can_view_purchases and SystemModule.objects.filter(code__in=['suppliers_purchases', 'purchase'], is_enabled=True).exists():
        try:
            purchases_month_agg = Purchase.objects.filter(
                date__month=current_month,
                date__year=current_year
            ).aggregate(
                total=Sum('total'),
                count=Count('id')
            )
            purchases_month = purchases_month_agg
            purchases_month_total = purchases_month_agg.get('total') or 0

            supplier_dues_total = Purchase.objects.filter(
                payment_status__in=['unpaid', 'partially_paid']
            ).aggregate(total=Sum('total'))['total'] or 0
            
            supplier_paid_total = Purchase.objects.filter(
                payment_status__in=['unpaid', 'partially_paid']
            ).aggregate(paid=Sum('payments__amount', filter=Q(payments__status='posted')))['paid'] or 0
            
            supplier_dues = supplier_dues_total - supplier_paid_total

            overdue_supplier_invoices = Purchase.objects.filter(
                payment_status__in=['unpaid', 'partially_paid']
            ).select_related('supplier').order_by('date')[:5]

            supplier_invoices_headers = [
                {'key': 'number', 'label': 'رقم الفاتورة', 'width': '20%', 'format': 'html'},
                {'key': 'supplier', 'label': 'المورد', 'width': '25%'},
                {'key': 'date', 'label': 'التاريخ', 'width': '15%', 'class': 'text-center'},
                {'key': 'days_overdue', 'label': 'أيام التأخير', 'width': '15%', 'class': 'text-center', 'format': 'html'},
                {'key': 'amount', 'label': 'المبلغ المستحق', 'width': '25%', 'class': 'text-end fw-bold'}
            ]
            
            for invoice in overdue_supplier_invoices:
                days_overdue = (today - invoice.date).days
                if days_overdue > 60:
                    badge_class = 'bg-danger'
                elif days_overdue > 30:
                    badge_class = 'bg-warning'
                else:
                    badge_class = 'bg-info'
                
                remaining = invoice.amount_due
                supplier_invoices_data.append({
                    'number': f'<a href="/purchases/{invoice.id}/" class="text-primary">{invoice.number}</a>',
                    'supplier': invoice.supplier.name if invoice.supplier else '-',
                    'date': invoice.date.strftime('%d-%m-%Y'),
                    'days_overdue': f'<span class="badge {badge_class}">{days_overdue} يوم</span>',
                    'amount': f'{remaining:,.2f} {curr_sym}'
                })
        except Exception as e:
            logger.warning(f"Error calculating purchases for dashboard: {e}")

    # 3. إحصائيات الموردين
    can_view_suppliers = is_super_or_admin or user.has_perm('supplier.view_supplier')
    suppliers_count = 0
    if can_view_suppliers:
        suppliers_count = Supplier.objects.filter(is_active=True).count()

    # 4. إحصائيات المخزون والمنتجات
    can_view_products = is_super_or_admin or user.has_perm('product.view_product')
    products_count = 0
    low_stock_products = []
    if can_view_products:
        try:
            from product.models import Product
            products_count = Product.objects.filter(is_active=True).count()
            low_stock_products = Product.objects.filter(
                is_active=True,
                stocks__quantity__lt=F('min_stock')
            ).distinct()[:5]
        except Exception:
            products_count = 0
            low_stock_products = []

    # إجمالي المستحقات المسموحة للمستخدم
    total_dues = customer_dues + supplier_dues

    # 5. آخر العمليات (مفلترة ومحمية بالصلاحيات ونطاق البيانات)
    recent_activities = []
    if can_view_sales:
        try:
            from sale.models import Sale
            recent_sales = DataScopingService.get_scoped_sales(user).select_related('customer').order_by('-created_at')[:3]
            for sale in recent_sales:
                recent_activities.append({
                    'icon': 'fa-shopping-cart',
                    'title': f'فاتورة مبيعات {sale.number}',
                    'description': f'العميل: {sale.customer.name if sale.customer else "-"} - المبلغ: {sale.total:,.2f} {curr_sym}',
                    'time': sale.created_at.strftime('%d-%m-%Y %I:%M %p'),
                    'raw_time': sale.created_at
                })
        except Exception:
            pass

    if can_view_purchases:
        try:
            recent_purchases = Purchase.objects.select_related('supplier').order_by('-created_at')[:3]
            for purchase in recent_purchases:
                recent_activities.append({
                    'icon': 'fa-truck',
                    'title': f'فاتورة مشتريات {purchase.number}',
                    'description': f'المورد: {purchase.supplier.name if purchase.supplier else "-"} - المبلغ: {purchase.total:,.2f} {curr_sym}',
                    'time': purchase.created_at.strftime('%d-%m-%Y %I:%M %p'),
                    'raw_time': purchase.created_at
                })
        except Exception:
            pass

    recent_activities = sorted(recent_activities, key=lambda x: x.get('raw_time', timezone.now()), reverse=True)[:5]

    # 6. السيولة والخزائن
    try:
        from financial.services.treasury_security_service import TreasurySecurityService
        treasury_balances = TreasurySecurityService.get_user_visible_treasury_balances(user)
    except Exception:
        treasury_balances = {"total_cash": 0, "total_bank": 0, "total_liquidity": 0, "count": 0}

    context = {
        # إحصائيات أساسية
        "suppliers_count": suppliers_count,
        "products_count": products_count,
        "low_stock_products": low_stock_products,
        
        # إحصائيات المشتريات
        "purchases_month": purchases_month,
        "purchases_month_total": purchases_month_total,
        
        # إحصائيات المبيعات
        "sales_month_total": sales_month_total,
        "sales_month_count": sales_month_count,
        
        # المستحقات
        "supplier_dues": supplier_dues,
        "customer_dues": customer_dues,
        "total_dues": total_dues,
        
        # بيانات الجداول
        "customer_invoices_headers": customer_invoices_headers,
        "customer_invoices_data": customer_invoices_data,
        "supplier_invoices_headers": supplier_invoices_headers,
        "supplier_invoices_data": supplier_invoices_data,
        
        # إحصائيات السيولة والخزن المرئية للمستخدم فقط
        "treasury_balances": treasury_balances,

        # آخر العمليات
        "recent_activities": recent_activities,
        "can_view_sales": can_view_sales,
        "can_view_purchases": can_view_purchases,
        "can_view_suppliers": can_view_suppliers,
        "can_view_products": can_view_products,
    }

    return render(request, "core/dashboard.html", context)


@login_required
def company_settings(request):
    """
    عرض وتعديل إعدادات المنشـأة
    """
    from core.models import SystemSetting
    from django.contrib import messages
    from django.db import transaction
    from django.core.files.storage import default_storage
    
    # التحقق الموحد من صلاحيات المشرفين
    if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.is_staff):
        return render(
            request,
            "core/permission_denied.html",
            {"title": "غير مصرح", "message": "ليس لديك صلاحية للوصول إلى هذه الصفحة"},
        )

    # معالجة حفظ الإعدادات عند POST
    if request.method == "POST":
        settings_fields = [
            "company_name", "company_name_en", "company_address_en", "company_tax_number",
            "company_commercial_register", "company_country",
            "company_address", "company_phone", "company_mobile",
            "company_email", "company_website", "company_whatsapp",
            "company_working_hours", "company_bank_name", "company_bank_account",
            "company_bank_iban", "company_bank_swift",
            "enable_company_stamp",
            # ألوان الـ CSS
            "color_primary", "color_primary_dark", "color_primary_light", "color_primary_hover",
            "color_success", "color_success_dark",
            "color_warning", "color_warning_dark",
            "color_danger", "color_danger_dark",
            "color_info", "color_info_dark",
            "color_bg_body", "color_text", "color_bg_card", "color_border",
            "color_sidebar_bg", "color_header_bg",
        ]
        
        with transaction.atomic():
            for field in settings_fields:
                if field == "enable_company_stamp":
                    value = "true" if "enable_company_stamp" in request.POST else "false"
                    data_type = "boolean"
                else:
                    value = request.POST.get(field, "").strip()
                    data_type = "string"
                
                SystemSetting.objects.update_or_create(
                    key=field,
                    defaults={"value": value, "data_type": data_type, "group": "general", "is_active": True}
                )

            # الحفاظ على التوافق الخلفي لمفاتيح الضرائب والسجل التجاري
            tax_num = request.POST.get("company_tax_number", "").strip()
            if tax_num:
                SystemSetting.objects.update_or_create(
                    key="tax_number",
                    defaults={"value": tax_num, "data_type": "string", "group": "general", "is_active": True}
                )
            cr_num = request.POST.get("company_commercial_register", "").strip()
            if cr_num:
                SystemSetting.objects.update_or_create(
                    key="commercial_register",
                    defaults={"value": cr_num, "data_type": "string", "group": "general", "is_active": True}
                )

            # معالجة رفع ملفات الميديا (الشعارات والختم) مع التحقق الأمني
            allowed_extensions = ['png', 'jpg', 'jpeg', 'svg', 'webp']
            max_size_bytes = 2 * 1024 * 1024  # 2MB
            
            for file_key in ['company_logo', 'company_logo_light', 'company_logo_mini', 'company_stamp']:
                if file_key in request.FILES:
                    uploaded_file = request.FILES[file_key]
                    ext = uploaded_file.name.split('.')[-1].lower()
                    if ext not in allowed_extensions:
                        messages.warning(request, f"امتداد الملف {uploaded_file.name} غير مدعوم. الصيغ المسموحة: {', '.join(allowed_extensions)}")
                        continue
                    if uploaded_file.size > max_size_bytes:
                        messages.warning(request, f"حجم الملف {uploaded_file.name} يتجاوز الحد الأقصى (2 ميجابايت)")
                        continue
                    
                    file_path = default_storage.save(f"company/{file_key}_{uploaded_file.name}", uploaded_file)
                    SystemSetting.objects.update_or_create(
                        key=file_key,
                        defaults={"value": file_path, "data_type": "string", "group": "general", "is_active": True}
                    )

            # تفريغ الكاش الموحد فوراً
            SystemSetting.invalidate_all_system_caches()

        messages.success(request, "تم حفظ إعدادات المنشـأة بنجاح ✅")
        active_tab = _sanitize_tab(request.POST.get("active_tab", "basic"), "basic")
        return redirect(f"{reverse('core:company_settings')}?tab={active_tab}")

    # جلب الإعدادات الحالية
    settings_dict = {}
    for setting in SystemSetting.objects.all():
        settings_dict[setting.key] = setting.value

    # التحقق من وجود ملفات الشعارات والختم فعلياً على الـ storage
    for logo_key in ['company_logo', 'company_logo_light', 'company_logo_mini', 'company_stamp']:
        if logo_key in settings_dict and settings_dict[logo_key]:
            if not default_storage.exists(settings_dict[logo_key]):
                settings_dict[logo_key] = ""

    # إعداد الهيدر
    header_buttons = [
        {
            'id': 'exportCompanyBtn',
            'icon': 'fa-file-export',
            'text': 'تصدير الإعدادات',
            'class': 'btn-outline-secondary'
        },
        {
            'toggle': 'modal',
            'target': '#importCompanyModal',
            'icon': 'fa-file-import',
            'text': 'استيراد الإعدادات',
            'class': 'btn-outline-primary'
        }
    ]

    # مسار التنقل الموحد (Rule #6)
    breadcrumb_items = [
        {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
        {'title': 'الإعدادات', 'icon': 'fas fa-cog'},
        {'title': 'إعدادات المنشـأة', 'active': True}
    ]

    context = {
        "title": "إعدادات المنشـأة",
        "subtitle": "إدارة معلومات المنشـأة، البيانات القانونية، الهوية البصرية والمستندات",
        "icon": "fas fa-building",
        "header_buttons": header_buttons,
        "breadcrumb_items": breadcrumb_items,
        "settings": settings_dict,
        "MEDIA_URL": settings.MEDIA_URL,
        "company_name": settings_dict.get("company_name", ""),
        "company_name_en": settings_dict.get("company_name_en", ""),
        "company_tax_number": settings_dict.get("company_tax_number", ""),
        "company_commercial_register": settings_dict.get("company_commercial_register", ""),
        "company_country": settings_dict.get("company_country", ""),
        "company_address": settings_dict.get("company_address", ""),
        "company_address_en": settings_dict.get("company_address_en", ""),
        "company_phone": settings_dict.get("company_phone", ""),
        "company_mobile": settings_dict.get("company_mobile", ""),
        "company_email": settings_dict.get("company_email", ""),
        "company_website": settings_dict.get("company_website", ""),
        "company_whatsapp": settings_dict.get("company_whatsapp", ""),
        "company_working_hours": settings_dict.get("company_working_hours", ""),
        "company_bank_name": settings_dict.get("company_bank_name", ""),
        "company_bank_account": settings_dict.get("company_bank_account", ""),
        "company_bank_iban": settings_dict.get("company_bank_iban", ""),
        "company_bank_swift": settings_dict.get("company_bank_swift", ""),
        "company_logo": settings_dict.get("company_logo", ""),
        "company_logo_light": settings_dict.get("company_logo_light", ""),
        "company_logo_mini": settings_dict.get("company_logo_mini", ""),
        "company_stamp": settings_dict.get("company_stamp", ""),
        "enable_company_stamp": settings_dict.get("enable_company_stamp", "true") == "true",
        # ألوان الـ CSS
        "color_primary": settings_dict.get("color_primary", "#04578d"),
        "color_primary_dark": settings_dict.get("color_primary_dark", "#033d64"),
        "color_primary_light": settings_dict.get("color_primary_light", "#0570b0"),
        "color_primary_hover": settings_dict.get("color_primary_hover", "#0462a0"),
        "color_success": settings_dict.get("color_success", "#22c55e"),
        "color_success_dark": settings_dict.get("color_success_dark", "#059669"),
        "color_warning": settings_dict.get("color_warning", "#f59e0b"),
        "color_warning_dark": settings_dict.get("color_warning_dark", "#d97706"),
        "color_danger": settings_dict.get("color_danger", "#ef4444"),
        "color_danger_dark": settings_dict.get("color_danger_dark", "#dc2626"),
        "color_info": settings_dict.get("color_info", "#0ea5e9"),
        "color_info_dark": settings_dict.get("color_info_dark", "#0284c7"),
        "color_bg_body": settings_dict.get("color_bg_body", "#f9fafb"),
        "color_text": settings_dict.get("color_text", "#374151"),
        "color_bg_card": settings_dict.get("color_bg_card", "#ffffff"),
        "color_border": settings_dict.get("color_border", "#e5e7eb"),
        "color_sidebar_bg": settings_dict.get("color_sidebar_bg", "#ffffff"),
        "color_header_bg": settings_dict.get("color_header_bg", "#ffffff"),
    }

    return render(request, "core/company_settings.html", context)


@login_required
def operations_settings(request):
    """
    عرض وتعديل سياسات التشغيل والفواتير والطباعة وعروض الأسعار
    """
    from core.models import SystemSetting
    from core.forms import OperationsSettingsForm
    from django.contrib import messages
    from django.db import transaction

    # التحقق الموحد من صلاحيات المشرفين
    if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.is_staff):
        return render(
            request,
            "core/permission_denied.html",
            {"title": "غير مصرح", "message": "ليس لديك صلاحية للوصول إلى هذه الصفحة"},
        )

    # جلب الإعدادات الحالية
    settings_dict = {}
    for setting in SystemSetting.objects.all():
        settings_dict[setting.key] = setting.value

    # تهيئة البيانات الافتراضية للفورم
    initial_data = {
        'sale_invoice_item_types': settings_dict.get('sale_invoice_item_types', 'both'),
        'purchase_invoice_item_types': settings_dict.get('purchase_invoice_item_types', 'both'),
        'invoice_product_code_display': settings_dict.get('invoice_product_code_display', 'sku'),
        'enable_custom_fields': settings_dict.get('enable_custom_fields', 'true') == 'true',
        'custom_fields_display_mode': settings_dict.get('custom_fields_display_mode', 'expanded'),
        'default_quotation_validity_days': int(settings_dict.get('default_quotation_validity_days', 15)) if settings_dict.get('default_quotation_validity_days') else 15,
        'show_quotation_line_details': settings_dict.get('show_quotation_line_details') == 'true',
        'show_sales_order_line_details': settings_dict.get('show_sales_order_line_details') == 'true',
        'show_sale_invoice_line_details': (settings_dict.get('show_sale_invoice_line_details') or settings_dict.get('show_sale_line_details')) == 'true',
        'show_purchase_order_line_details': settings_dict.get('show_purchase_order_line_details') == 'true',
        'show_purchase_invoice_line_details': (settings_dict.get('show_purchase_invoice_line_details') or settings_dict.get('show_purchase_line_details')) == 'true',
        'default_sale_invoice_notes': settings_dict.get('default_sale_invoice_notes', settings_dict.get('invoice_notes', '')),
        'default_sale_invoice_notes_en': settings_dict.get('default_sale_invoice_notes_en', ''),
        'default_quotation_notes': settings_dict.get('default_quotation_notes', ''),
        'default_quotation_notes_en': settings_dict.get('default_quotation_notes_en', ''),
        'default_print_language': settings_dict.get('default_print_language', 'ar'),
        'invoice_title_sale_en': settings_dict.get('invoice_title_sale_en', 'TAX INVOICE'),
        'invoice_title_quotation_en': settings_dict.get('invoice_title_quotation_en', 'QUOTATION'),
        'enable_thermal_printing': settings_dict.get('enable_thermal_printing') == 'true',
        'receipt_paper_width': settings_dict.get('receipt_paper_width', '80'),
        'show_foreign_currency_exchange_rate': settings_dict.get('show_foreign_currency_exchange_rate', 'false') == 'true',
        'policy_hide_selling_prices_for_non_privileged': settings_dict.get('policy_hide_selling_prices_for_non_privileged') == 'true',
        'policy_hide_profit_margins_for_non_privileged': settings_dict.get('policy_hide_profit_margins_for_non_privileged') == 'true',
        'policy_work_order_hide_selling_price': settings_dict.get('policy_work_order_hide_selling_price') == 'true',
    }

    if request.method == "POST":
        form = OperationsSettingsForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                for key, value in form.cleaned_data.items():
                    if isinstance(value, bool):
                        db_value = 'true' if value else 'false'
                        data_type = 'boolean'
                    elif value is None:
                        db_value = ''
                        data_type = 'string'
                    else:
                        db_value = str(value)
                        data_type = 'integer' if isinstance(value, int) else 'string'

                    SystemSetting.objects.update_or_create(
                        key=key,
                        defaults={"value": db_value, "group": "sales", "data_type": data_type, "is_active": True}
                    )

                # مزامنة المفاتيح البديلة لفواتير البيع والشراء لضمان توافق الخدمات الخلفية
                sale_details_val = 'true' if form.cleaned_data.get('show_sale_invoice_line_details') else 'false'
                SystemSetting.objects.update_or_create(
                    key='show_sale_line_details',
                    defaults={"value": sale_details_val, "group": "sales", "data_type": "boolean", "is_active": True}
                )
                purchase_details_val = 'true' if form.cleaned_data.get('show_purchase_invoice_line_details') else 'false'
                SystemSetting.objects.update_or_create(
                    key='show_purchase_line_details',
                    defaults={"value": purchase_details_val, "group": "sales", "data_type": "boolean", "is_active": True}
                )

                # تفريغ الكاش الموحد فوراً
                SystemSetting.invalidate_all_system_caches()

            messages.success(request, "تم حفظ سياسات التشغيل بنجاح ✅")
            active_tab = _sanitize_tab(request.POST.get("active_tab", "invoices"), "invoices")
            return redirect(f"{reverse('core:operations_settings')}?tab={active_tab}")
        else:
            messages.error(request, "حدث خطأ أثناء حفظ السياسات، يرجى مراجعة الحقول")
    else:
        form = OperationsSettingsForm(initial=initial_data)

    header_buttons = [
        {
            'id': 'exportOperationsBtn',
            'icon': 'fa-file-export',
            'text': 'تصدير السياسات',
            'class': 'btn-outline-secondary'
        },
        {
            'toggle': 'modal',
            'target': '#importOperationsModal',
            'icon': 'fa-file-import',
            'text': 'استيراد السياسات',
            'class': 'btn-outline-primary'
        }
    ]

    breadcrumb_items = [
        {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
        {'title': 'الإعدادات', 'icon': 'fas fa-cog'},
        {'title': 'سياسات التشغيل', 'active': True}
    ]

    context = {
        "title": "سياسات التشغيل",
        "subtitle": "إدارة سياسات الفواتير، المبيعات، الشراء، عروض الأسعار ونماذج الطباعة",
        "icon": "fas fa-sliders-h",
        "header_buttons": header_buttons,
        "breadcrumb_items": breadcrumb_items,
        "settings": settings_dict,
        "form": form,
    }

    return render(request, "core/operations_settings.html", context)


@login_required
def system_settings(request):
    """
    عرض وتعديل إعدادات النظام والبنية التحتية والأمان
    """
    from core.models import SystemSetting
    from core.forms import SystemSettingsForm
    from django.contrib import messages
    from django.db import transaction
    
    # التحقق الموحد من صلاحيات المشرفين
    if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.is_staff):
        return render(
            request,
            "core/permission_denied.html",
            {"title": "غير مصرح", "message": "ليس لديك صلاحية للوصول إلى هذه الصفحة"},
        )

    # التثبت من وجود أي عمليات مالية أو تجارية بالنظام للقفل المحاسبي
    from financial.models import JournalEntry, Currency
    from sale.models.sale import Sale
    from sale.models.quotation import Quotation
    from sale.models.sales_models import SalesOrder
    from purchase.models.purchase import Purchase
    from purchase.models.procurement_models import PurchaseOrder

    has_transactions = False
    try:
        has_transactions = (
            JournalEntry.objects.exists() or
            Sale.objects.exists() or
            Purchase.objects.exists() or
            Quotation.objects.exists() or
            SalesOrder.objects.exists() or
            PurchaseOrder.objects.exists()
        )
    except Exception:
        pass

    func_curr = None
    try:
        func_curr = Currency.objects.filter(is_functional=True).first() or Currency.objects.first()
    except Exception:
        pass

    # جلب الإعدادات الحالية
    settings_dict = {}
    for setting in SystemSetting.objects.all():
        settings_dict[setting.key] = setting.value

    # تهيئة البيانات الافتراضية للفورم
    initial_data = {
        'site_name': settings_dict.get('site_name', 'موهبة ERP'),
        'language': settings_dict.get('language', 'ar'),
        'timezone': settings_dict.get('system_timezone') or settings_dict.get('timezone', 'Africa/Cairo'),
        'date_format': settings_dict.get('date_format', 'd/m/Y'),
        'time_format': settings_dict.get('time_format', '12'),
        'default_currency': func_curr.id if func_curr else None,
        'maintenance_mode': settings_dict.get('maintenance_mode') == 'true',
        'maintenance_message': settings_dict.get('maintenance_message', ''),
        'session_timeout': int(settings_dict.get('session_timeout', 60)) if settings_dict.get('session_timeout') else 60,
        'enable_two_factor': settings_dict.get('enable_two_factor') == 'true',
        'password_policy': settings_dict.get('password_policy', 'medium'),
        'failed_login_attempts': int(settings_dict.get('failed_login_attempts', 5)) if settings_dict.get('failed_login_attempts') else 5,
        'account_lockout_time': int(settings_dict.get('account_lockout_time', 30)) if settings_dict.get('account_lockout_time') else 30,
        'email_host': settings_dict.get('email_host', ''),
        'email_port': int(settings_dict.get('email_port', 587)) if settings_dict.get('email_port') else 587,
        'email_username': settings_dict.get('email_username', ''),
        'email_password': settings_dict.get('email_password', ''),
        'email_encryption': settings_dict.get('email_encryption', 'tls'),
        'email_from': settings_dict.get('email_from', ''),
        'daftra_enabled': settings_dict.get('daftra_enabled') == 'true',
        'daftra_domain': settings_dict.get('daftra_domain', ''),
        'daftra_api_key': settings_dict.get('daftra_api_key', ''),
    }

    if request.method == "POST":
        form = SystemSettingsForm(request.POST, is_locked=has_transactions)
        if form.is_valid():
            with transaction.atomic():
                for key, value in form.cleaned_data.items():
                    # حماية كلمات المرور من المسح إذا تم ترك الحقل فارغاً
                    if key in ('email_password', 'daftra_api_key') and not value:
                        continue

                    if key == 'timezone':
                        SystemSetting.objects.update_or_create(
                            key='system_timezone',
                            defaults={"value": str(value), "group": "system", "data_type": "string", "is_active": True}
                        )
                        SystemSetting.objects.update_or_create(
                            key='timezone',
                            defaults={"value": str(value), "group": "system", "data_type": "string", "is_active": True}
                        )
                        continue
                    elif key == 'default_currency':
                        if not has_transactions and value:
                            try:
                                if hasattr(value, 'is_functional'):
                                    value.is_functional = True
                                    value.save()
                                    from financial.services.partner_advance_service import PartnerAdvanceService
                                    PartnerAdvanceService.rebuild_all_snapshots()
                            except Exception as e:
                                logger.error(f"Error promoting functional currency: {e}")
                        continue

                    if isinstance(value, bool):
                        db_value = 'true' if value else 'false'
                        data_type = 'boolean'
                    elif value is None:
                        db_value = ''
                        data_type = 'string'
                    else:
                        db_value = str(value)
                        data_type = 'integer' if isinstance(value, int) else 'string'

                    # تحديد المجموعة بدقة
                    if key.startswith('email_') or key.startswith('daftra_') or key in ('maintenance_mode', 'maintenance_message', 'session_timeout', 'failed_login_attempts', 'account_lockout_time', 'enable_two_factor', 'password_policy'):
                        group_val = 'system'
                    else:
                        group_val = 'general'

                    SystemSetting.objects.update_or_create(
                        key=key,
                        defaults={"value": db_value, "group": group_val, "data_type": data_type, "is_active": True}
                    )

                # تفريغ الكاش الموحد فوراً
                SystemSetting.invalidate_all_system_caches()

            messages.success(request, "تم حفظ إعدادات النظام بنجاح ✅")
            active_tab = _sanitize_tab(request.POST.get("active_tab", "general"), "general")
            return redirect(f"{reverse('core:system_settings')}?tab={active_tab}")
        else:
            messages.error(request, "حدث خطأ أثناء حفظ الإعدادات، يرجى مراجعة الحقول")
    else:
        form = SystemSettingsForm(initial=initial_data, is_locked=has_transactions)

    header_buttons = [
        {
            'id': 'exportSystemBtn',
            'icon': 'fa-file-export',
            'text': 'تصدير الإعدادات',
            'class': 'btn-outline-secondary'
        },
        {
            'toggle': 'modal',
            'target': '#importSystemModal',
            'icon': 'fa-file-import',
            'text': 'استيراد الإعدادات',
            'class': 'btn-outline-primary'
        }
    ]

    breadcrumb_items = [
        {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
        {'title': 'الإعدادات', 'icon': 'fas fa-cog'},
        {'title': 'إعدادات النظام', 'active': True}
    ]

    default_vat_code = None
    try:
        from financial.models import TaxCode
        default_vat_code = TaxCode.objects.filter(tax_type="VAT", is_default=True, is_active=True).first()
    except Exception:
        pass

    context = {
        "title": "إعدادات النظام",
        "subtitle": "إدارة إعدادات النظام العامة، البنية التحتية، الأمان والتكامل",
        "icon": "fas fa-cogs",
        "header_buttons": header_buttons,
        "breadcrumb_items": breadcrumb_items,
        "settings": settings_dict,
        "form": form,
        "is_locked": has_transactions,
        "func_curr": func_curr,
        "default_vat_code": default_vat_code,
    }

    return render(request, "core/system_settings.html", context)


@login_required
def get_current_time(request):
    """
    API للحصول على الوقت الحالي
    """
    from django.http import JsonResponse
    
    return JsonResponse({
        'success': True,
        'time': timezone.now().isoformat(),
        'timestamp': timezone.now().timestamp()
    })


@login_required
def system_reset(request):
    """
    تفريغ وتصفير الحركات والمعاملات التجريبية (للمدير العام فقط)
    مع الحفاظ الكامل على الإعدادات والمستخدمين وشجرة الحسابات والعملات.
    """
    from django.contrib import messages
    from django.http import JsonResponse
    from core.services.system_reset_service import SystemResetService
    
    if not request.user.is_superuser:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'message': 'عفواً، هذه العملية مقتصرة على المدير العام فقط.'}, status=403)
        return render(
            request,
            "core/permission_denied.html",
            {"title": "غير مصرح", "message": "ليس لديك صلاحية للوصول إلى هذه الصفحة"},
        )
    
    if request.method == "POST":
        confirmation = request.POST.get("confirmation", "").strip()
        if confirmation not in ["تأكيد", "RESET", "reset"]:
            msg = "يرجى كتابة كلمة 'تأكيد' أو 'RESET' للموافقة على تفريغ الحركات."
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'message': msg}, status=400)
            messages.error(request, msg)
            return redirect("core:system_reset")
        
        try:
            summary = SystemResetService.reset_test_transactions(user=request.user)
            total_deleted = sum(summary.values())
            success_msg = f"تم تفريغ وتصفير الحركات والمعاملات بنجاح ({total_deleted} سجل). تم الحفاظ على الإعدادات وشجرة الحسابات والمستخدمين."
            
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': success_msg,
                    'total_deleted': total_deleted,
                    'redirect_url': reverse('core:dashboard')
                })
            
            messages.success(request, success_msg)
            return redirect("core:dashboard")
        except Exception as e:
            error_msg = f"حدث خطأ أثناء تفريغ البيانات: {str(e)}"
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'message': error_msg}, status=500)
            messages.error(request, error_msg)
            return redirect("core:system_reset")
    
    context = {
        "title": "تفريغ وتصفير الحركات التجريبية",
        "subtitle": "تصفير الفواتير والسندات والقيود مع الحفاظ التام على الإعدادات وشجرة الحسابات",
        "icon": "fas fa-trash-restore",
        "breadcrumb_items": [
            {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
            {'title': 'إعدادات النظام', 'url': reverse('core:system_settings'), 'icon': 'fas fa-cogs'},
            {'title': 'تفريغ الحركات', 'active': True}
        ]
    }
    
    return render(request, "core/system_reset.html", context)



@login_required
def notifications_list(request):
    """
    قائمة الإشعارات للمستخدم مع الفلترة والترقيم
    """
    from django.core.paginator import Paginator
    from core.models import Notification

    filter_type = request.GET.get("filter", "all")
    if filter_type not in ("all", "unread", "read"):
        filter_type = "all"

    notification_type = request.GET.get("type", "all") or "all"

    base_qs = Notification.objects.filter(user=request.user)
    total_count = base_qs.count()
    unread_count = base_qs.filter(is_read=False).count()
    read_count = total_count - unread_count

    type_counts = {
        row["type"]: row["count"]
        for row in base_qs.values("type").annotate(count=Count("id"))
    }

    filtered_qs = base_qs
    if filter_type == "unread":
        filtered_qs = filtered_qs.filter(is_read=False)
    elif filter_type == "read":
        filtered_qs = filtered_qs.filter(is_read=True)

    if notification_type != "all":
        filtered_qs = filtered_qs.filter(type=notification_type)

    filtered_qs = filtered_qs.order_by("-created_at", "-id")
    filtered_count = filtered_qs.count()

    paginator = Paginator(filtered_qs, 20)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    page_items = list(page_obj.object_list)

    unread_notifications = [n for n in page_items if not n.is_read]
    read_notifications = [n for n in page_items if n.is_read]

    # إعداد الهيدر
    header_buttons = []
    if unread_count > 0:
        header_buttons.append({
            "form_id": "mark_all_read_form",
            "icon": "fa-check-double",
            "text": "تعليم الكل كمقروء",
            "class": "btn-primary",
        })
    header_buttons.append({
        "url": reverse("core:dashboard"),
        "icon": "fa-arrow-right",
        "text": "العودة للوحة التحكم",
        "class": "btn-outline-secondary",
    })

    # مسار التنقل
    breadcrumb_items = [
        {"title": "الرئيسية", "url": reverse("core:dashboard"), "icon": "fas fa-home"},
        {"title": "الإشعارات", "active": True},
    ]

    context = {
        "title": "الإشعارات",
        "subtitle": "جميع إشعاراتك",
        "icon": "fas fa-bell",
        "page_title": "الإشعارات",
        "page_subtitle": "جميع إشعاراتك",
        "page_icon": "fas fa-bell",
        "header_buttons": header_buttons,
        "breadcrumb_items": breadcrumb_items,
        "notifications": page_items,
        "unread_notifications": unread_notifications,
        "read_notifications": read_notifications,
        "total_count": total_count,
        "unread_count": unread_count,
        "read_count": read_count,
        "filtered_count": filtered_count,
        "filter_type": filter_type,
        "notification_type": notification_type,
        "type_counts": type_counts,
        "page_obj": page_obj,
        "is_paginated": page_obj.has_other_pages(),
    }

    return render(request, "core/notifications_list.html", context)


@login_required
def notification_settings(request):
    """
    إعدادات الإشعارات للمستخدم
    """
    from datetime import timedelta
    from django.contrib import messages
    from django.db.models import Count
    from django.utils import timezone
    from core.forms import NotificationSettingsForm
    from core.models import Notification, NotificationPreference

    preference = NotificationPreference.get_or_create_for_user(request.user)

    if request.method == "POST":
        form = NotificationSettingsForm(request.POST, instance=preference)
        if form.is_valid():
            form.save()
            messages.success(request, "تم حفظ إعدادات الإشعارات بنجاح")
            return redirect("core:notification_settings")
        else:
            messages.error(request, "يرجى تصحيح الأخطاء الموضحة أدناه")
    else:
        form = NotificationSettingsForm(instance=preference)

    # إحصائيات آخر 30 يوم
    thirty_days_ago = timezone.now() - timedelta(days=30)
    user_notifications = Notification.objects.filter(
        user=request.user,
        created_at__gte=thirty_days_ago
    )
    total_notifications = user_notifications.count()
    read_notifications = user_notifications.filter(is_read=True).count()
    unread_notifications = total_notifications - read_notifications

    if total_notifications > 0:
        read_percentage = round((read_notifications / total_notifications) * 100)
        unread_percentage = 100 - read_percentage
    else:
        read_percentage = 0
        unread_percentage = 0

    type_counts = (
        user_notifications.values('type')
        .annotate(count=Count('id'))
        .order_by('-count')[:5]
    )
    type_choices_dict = dict(Notification.TYPE_CHOICES)
    type_stats = [
        {
            'label': type_choices_dict.get(item['type'], item['type']),
            'count': item['count']
        }
        for item in type_counts
    ]

    header_buttons = [
        {
            'url': reverse('core:notifications_list'),
            'icon': 'fa-arrow-right',
            'text': 'العودة للإشعارات',
            'class': 'btn-outline-secondary'
        }
    ]

    breadcrumb_items = [
        {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
        {'title': 'الإشعارات', 'url': reverse('core:notifications_list'), 'icon': 'fas fa-bell'},
        {'title': 'الإعدادات', 'active': True}
    ]

    context = {
        "page_title": "إعدادات الإشعارات",
        "title": "إعدادات الإشعارات",
        "subtitle": "إدارة تفضيلات الإشعارات",
        "icon": "fas fa-cog",
        "header_buttons": header_buttons,
        "breadcrumb_items": breadcrumb_items,
        "form": form,
        "preference": preference,
        "total_notifications": total_notifications,
        "read_notifications": read_notifications,
        "unread_notifications": unread_notifications,
        "read_percentage": read_percentage,
        "unread_percentage": unread_percentage,
        "type_stats": type_stats,
    }

    return render(request, "core/notification_settings.html", context)

