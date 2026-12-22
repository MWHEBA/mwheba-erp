from typing import Any
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.fields import GenericForeignKey
from django.conf import settings

User = get_user_model()


class SystemSetting(models.Model):
    """
    نموذج إعدادات النظام
    """

    DATA_TYPES = (
        ("string", _("نص")),
        ("integer", _("عدد صحيح")),
        ("decimal", _("عدد عشري")),
        ("boolean", _("منطقي")),
        ("json", _("JSON")),
        ("date", _("تاريخ")),
        ("datetime", _("تاريخ ووقت")),
    )

    GROUPS = (
        ("general", _("عام")),
        ("finance", _("مالي")),
        ("inventory", _("مخزون")),
        ("sales", _("مبيعات")),
        ("purchases", _("مشتريات")),
        ("hr", _("موارد بشرية")),
        ("system", _("نظام")),
        ("whatsapp", _("واتساب")),
    )

    key = models.CharField(_("المفتاح"), max_length=100, unique=True)
    value = models.TextField(_("القيمة"))
    data_type = models.CharField(
        _("نوع البيانات"), max_length=20, choices=DATA_TYPES, default="string"
    )
    description = models.TextField(_("الوصف"), blank=True, null=True)
    group = models.CharField(
        _("المجموعة"), max_length=20, choices=GROUPS, default="general"
    )
    is_active = models.BooleanField(_("نشط"), default=True)
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)
    updated_at = models.DateTimeField(_("تاريخ التحديث"), auto_now=True)

    class Meta:
        verbose_name = _("إعداد النظام")
        verbose_name_plural = _("إعدادات النظام")
        ordering = ["group", "key"]
        permissions = [
            ("reset_system_transactions", _("تصفير وتفريغ الحركات التجريبية")),
        ]

    def __str__(self):
        return f"{self.key} ({self.group})"

    @classmethod
    def _get_all_settings_dict(cls):
        from django.core.cache import cache
        cache_key = 'global_settings_dict_v2'
        settings_dict = cache.get(cache_key)
        if settings_dict is None:
            settings_dict = {}
            for s in cls.objects.filter(is_active=True).values('key', 'value', 'data_type'):
                val = s['value']
                dt = s['data_type']
                if dt == "boolean":
                    val = str(val).lower() in ("true", "1", "yes", "نعم")
                elif dt == "integer":
                    try:
                        val = int(val)
                    except (ValueError, TypeError):
                        val = 0
                elif dt in ("decimal", "float"):
                    try:
                        val = float(val)
                    except (ValueError, TypeError):
                        val = 0.0
                elif dt == "json":
                    import json
                    try:
                        val = json.loads(val)
                    except Exception:
                        val = {}
                settings_dict[s['key']] = val

            # Single Source of Truth for Default VAT Tax Rate
            try:
                from financial.models import TaxCode
                default_vat = TaxCode.objects.filter(tax_type="VAT", is_default=True, is_active=True).first()
                if default_vat:
                    settings_dict["default_tax_rate"] = float(default_vat.rate)
            except Exception:
                pass

            # Bridge to SystemModule for operational sub-module feature toggles
            MODULE_BRIDGE_MAP = {
                'enable_quotations': ('quotations', 'customers_sales'),
                'enable_sales_orders': ('sales_orders', 'customers_sales'),
                'enable_purchase_orders': ('purchase_orders', 'suppliers_purchases'),
                'whatsapp_enabled': ('whatsapp', None),
            }
            try:
                # Check if SystemModule has any matching submodule records
                existing_submodules = {m.code: m.is_enabled for m in SystemModule.objects.filter(code__in=['quotations', 'sales_orders', 'purchase_orders', 'customers_sales', 'suppliers_purchases', 'whatsapp'])}
                for setting_key, (sub_code, parent_code) in MODULE_BRIDGE_MAP.items():
                    if sub_code in existing_submodules:
                        is_sub_on = existing_submodules[sub_code]
                        is_parent_on = (not parent_code) or existing_submodules.get(parent_code, True)
                        settings_dict[setting_key] = is_sub_on and is_parent_on
            except Exception:
                pass

            cache.set(cache_key, settings_dict, 300)
        return settings_dict

    @classmethod
    def invalidate_all_system_caches(cls):
        """
        تفريغ كافة الكاشات المرتبطة بالإعدادات، المنشأة، والعملات والموديولات دفعة واحدة
        """
        from django.core.cache import cache
        cache.delete('global_settings_dict_v2')
        cache.delete('enabled_modules_dict')
        cache.delete('enabled_modules_dict_v2')
        cache.delete('enabled_modules_set')
        cache.delete('company_info_v1')
        cache.delete('default_currency_symbol')
        cache.delete('default_currency_symbol_en')
        cache.delete('module_enabled_whatsapp')

    @classmethod
    def invalidate_cache(cls):
        cls.invalidate_all_system_caches()

    @classmethod
    def get_setting(cls, key, default=None):
        """
        الحصول على قيمة إعداد معين باستخدام الكاش الموحد
        """
        if key == "default_tax_rate":
            try:
                from financial.models import TaxCode
                default_vat = TaxCode.objects.filter(tax_type="VAT", is_default=True, is_active=True).first()
                if default_vat:
                    return float(default_vat.rate)
            except Exception:
                pass

        try:
            settings_dict = cls._get_all_settings_dict()
            if key in settings_dict:
                return settings_dict[key]
            return default
        except Exception:
            try:
                setting = cls.objects.get(key=key, is_active=True)
                if setting.data_type == "integer":
                    return int(setting.value)
                elif setting.data_type == "decimal":
                    return float(setting.value)
                elif setting.data_type == "boolean":
                    return setting.value.lower() in ("true", "1", "yes", "نعم")
                elif setting.data_type == "json":
                    import json
                    return json.loads(setting.value)
                else:
                    return setting.value
            except cls.DoesNotExist:
                return default

    @classmethod
    def get_bool(cls, key, default=False):
        """
        الحصول على قيمة إعداد منطقي كـ boolean بشكل آمن وموحد مع الربط المباشر بـ SystemModule
        """
        MODULE_BRIDGE_MAP = {
            'enable_quotations': ('quotations', 'customers_sales'),
            'enable_sales_orders': ('sales_orders', 'customers_sales'),
            'enable_purchase_orders': ('purchase_orders', 'suppliers_purchases'),
            'whatsapp_enabled': ('whatsapp', None),
        }
        if key in MODULE_BRIDGE_MAP:
            sub_code, parent_code = MODULE_BRIDGE_MAP[key]
            try:
                from django.core.cache import cache
                cached_modules = cache.get('enabled_modules_dict_v2')
                if cached_modules is not None and sub_code in cached_modules:
                    is_sub_on = bool(cached_modules[sub_code])
                    is_parent_on = (not parent_code) or (parent_code in cached_modules)
                    return is_sub_on and is_parent_on
                
                sub_mod = SystemModule.objects.filter(code=sub_code).first()
                if sub_mod is not None:
                    if not sub_mod.is_enabled:
                        return False
                    if parent_code:
                        parent_mod = SystemModule.objects.filter(code=parent_code).first()
                        if parent_mod and not parent_mod.is_enabled:
                            return False
                    return True
            except Exception:
                pass

        val = cls.get_setting(key, default)
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        return str(val).strip().lower() in ("true", "1", "yes", "on", "نعم")

    @classmethod
    def set_setting(cls, key, value, group="general", data_type="string", description=""):
        """
        تحديث أو إنشاء إعداد مع مسح الكاش صراحة
        """
        obj, created = cls.objects.update_or_create(
            key=key,
            defaults={
                "value": str(value),
                "group": group,
                "data_type": data_type,
                "description": description,
                "is_active": True,
            }
        )
        cls.invalidate_cache()
        return obj

    def save(self, *args, **kwargs):
        # مزامنة SystemModule عند تحديث مفاتيح الموديولات
        MODULE_BRIDGE_MAP = {
            'enable_quotations': 'quotations',
            'enable_sales_orders': 'sales_orders',
            'enable_purchase_orders': 'purchase_orders',
            'whatsapp_enabled': 'whatsapp',
        }
        if self.key in MODULE_BRIDGE_MAP:
            sub_code = MODULE_BRIDGE_MAP[self.key]
            is_true = str(self.value).strip().lower() in ("true", "1", "yes", "on", "نعم")
            try:
                if sub_code == 'whatsapp':
                    updated = SystemModule.objects.filter(code='whatsapp').update(is_enabled=is_true)
                    if not updated:
                        SystemModule.objects.bulk_create([
                            SystemModule(
                                code='whatsapp',
                                name_ar='رسائل WhatsApp',
                                name_en='WhatsApp Messaging',
                                module_type='optional',
                                is_enabled=is_true
                            )
                        ], ignore_conflicts=True)
                else:
                    SystemModule.objects.filter(code=sub_code).update(is_enabled=is_true)
            except Exception:
                pass

        super().save(*args, **kwargs)
        self.invalidate_cache()

    def delete(self, *args, **kwargs):
        super().delete(*args, **kwargs)
        self.invalidate_cache()
    
    @classmethod
    def get_currency_symbol(cls):
        """
        الحصول على رمز العملة الأساسية رسمياً من موديل العملات المحاسبي
        """
        try:
            from financial.services.exchange_rate_service import ExchangeRateService
            func_curr = ExchangeRateService.get_functional_currency()
            if func_curr:
                return getattr(func_curr, "symbol", None) or getattr(func_curr, "code", None) or "ج.م"
        except Exception:
            pass
        return "ج.م"

    @classmethod
    def get_currency_symbol_en(cls):
        """
        الحصول على كود العملة بالإنجليزية رسمياً من موديل العملات المحاسبي
        """
        try:
            from financial.services.exchange_rate_service import ExchangeRateService
            func_curr = ExchangeRateService.get_functional_currency()
            if func_curr:
                return getattr(func_curr, "code", None) or "EGP"
        except Exception:
            pass
        return "EGP"

    @classmethod
    def get_default_print_language(cls):
        """
        الحصول على لغة الطباعة الافتراضية
        """
        return cls.get_setting('default_print_language', 'ar')

    @classmethod
    def get_company_address_en(cls):
        """
        الحصول على عنوان الشركة بالإنجليزية
        """
        return cls.get_setting('company_address_en', '')

    @classmethod
    def get_sale_invoice_notes_en(cls):
        """
        الحصول على الشروط والأحكام الإنجليزية لفواتير المبيعات
        """
        return cls.get_setting('default_sale_invoice_notes_en', '')

    @classmethod
    def get_quotation_notes_en(cls):
        """
        الحصول على الشروط والأحكام الإنجليزية لعروض الأسعار
        """
        return cls.get_setting('default_quotation_notes_en', '')

    @classmethod
    def get_invoice_title_sale_en(cls):
        """
        الحصول على عنوان فاتورة المبيعات بالإنجليزية
        """
        return cls.get_setting('invoice_title_sale_en', 'TAX INVOICE')

    @classmethod
    def get_invoice_title_quotation_en(cls):
        """
        الحصول على عنوان عرض السعر بالإنجليزية
        """
        return cls.get_setting('invoice_title_quotation_en', 'QUOTATION')
    
    @classmethod
    def get_site_name(cls):
        """
        الحصول على اسم الموقع من الإعدادات
        """
        return cls.get_setting('site_name', 'موهبة ERP')
    
    @classmethod
    def get_light_logo(cls):
        """
        الحصول على مسار اللوجو الفاتح من الإعدادات
        """
        return cls.get_setting('light_logo', 'img/logo-mini.png')
    
    @classmethod
    def get_timezone(cls):
        """
        الحصول على المنطقة الزمنية من الإعدادات
        """
        return cls.get_setting('system_timezone') or cls.get_setting('timezone', 'Africa/Cairo')


class DashboardStat(models.Model):
    """
    نموذج إحصائيات لوحة التحكم
    """

    PERIODS = (
        ("daily", _("يومي")),
        ("weekly", _("أسبوعي")),
        ("monthly", _("شهري")),
        ("yearly", _("سنوي")),
        ("current", _("حالي")),
    )

    TYPES = (
        ("sales", _("مبيعات")),
        ("purchases", _("مشتريات")),
        ("inventory", _("مخزون")),
        ("finance", _("مالي")),
        ("customers", _("عملاء")),
        ("suppliers", _("موردين")),
        ("users", _("مستخدمين")),
        ("invoices", _("فواتير")),
    )

    CHANGE_TYPES = (
        ("increase", _("زيادة")),
        ("decrease", _("نقصان")),
        ("no_change", _("لا تغيير")),
    )

    title = models.CharField(_("العنوان"), max_length=100)
    value = models.CharField(_("القيمة"), max_length=100)
    icon = models.CharField(_("الأيقونة"), max_length=50, blank=True, null=True)
    color = models.CharField(_("اللون"), max_length=20, blank=True, null=True)
    order = models.PositiveIntegerField(_("الترتيب"), default=0)
    is_active = models.BooleanField(_("نشط"), default=True)
    period = models.CharField(
        _("الفترة"), max_length=20, choices=PERIODS, default="monthly"
    )
    type = models.CharField(_("النوع"), max_length=20, choices=TYPES, default="sales")
    change_value = models.CharField(
        _("قيمة التغيير"), max_length=20, blank=True, null=True
    )
    change_type = models.CharField(
        _("نوع التغيير"), max_length=20, choices=CHANGE_TYPES, default="no_change"
    )
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)
    updated_at = models.DateTimeField(_("تاريخ التحديث"), auto_now=True)

    class Meta:
        verbose_name = _("إحصائية لوحة التحكم")
        verbose_name_plural = _("إحصائيات لوحة التحكم")
        ordering = ["order", "title"]

    def __str__(self):
        return f"{self.title} ({self.period})"


class Notification(models.Model):
    """
    نموذج الإشعارات
    """

    TYPE_CHOICES = (
        # أنواع عامة
        ("info", _("معلومات")),
        ("success", _("نجاح")),
        ("warning", _("تحذير")),
        ("danger", _("خطر")),
        
        # المخزون والمنتجات
        ("inventory_alert", _("تنبيه مخزون")),
        ("product_expiry", _("انتهاء صلاحية منتج")),
        ("stock_transfer", _("نقل مخزون")),
        
        # المبيعات
        ("new_sale", _("مبيعات جديدة")),
        ("sale_payment", _("دفعة مبيعات")),
        ("sale_return", _("إرجاع مبيعات")),
        
        # المشتريات
        ("new_purchase", _("مشتريات جديدة")),
        ("purchase_payment", _("دفعة مشتريات")),
        ("purchase_return", _("إرجاع مشتريات")),
        
        # المالية
        ("payment_received", _("دفعة مستلمة")),
        ("payment_made", _("دفعة مسددة")),
        ("new_invoice", _("فاتورة جديدة")),
        
        # الموارد البشرية
        ("hr_leave_request", _("طلب إجازة")),
        ("hr_attendance", _("حضور وانصراف")),
        ("hr_payroll", _("رواتب")),
        ("hr_contract", _("عقد موظف")),
        
        # أخرى
        ("return_request", _("طلب إرجاع")),
        ("system_alert", _("تنبيه نظام")),
    )

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        verbose_name=_("المستخدم"),
        related_name="notifications",
    )
    title = models.CharField(_("العنوان"), max_length=100)
    message = models.TextField(_("الرسالة"))
    type = models.CharField(
        _("النوع"), max_length=20, choices=TYPE_CHOICES, default="info"
    )
    is_read = models.BooleanField(_("مقروءة"), default=False)
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)
    
    # حقول الربط بالكائنات
    link_url = models.CharField(_("رابط"), max_length=255, blank=True, null=True, help_text="الرابط المباشر للصفحة المتعلقة بالإشعار")
    related_model = models.CharField(_("النموذج المرتبط"), max_length=50, blank=True, null=True, help_text="مثل: Sale, Purchase, Product")
    related_id = models.PositiveIntegerField(_("معرف الكائن المرتبط"), blank=True, null=True)

    class Meta:
        verbose_name = _("إشعار")
        verbose_name_plural = _("الإشعارات")
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.title} ({self.user.username})"
    
    def get_link_url(self):
        """
        الحصول على رابط الإشعار
        """
        if self.link_url:
            return self.link_url
        
        # إنشاء رابط تلقائي بناءً على النموذج المرتبط
        if self.related_model and self.related_id:
            from django.urls import reverse
            try:
                if self.related_model == 'Sale':
                    # return reverse('sale:sale_detail', kwargs={'pk': self.related_id})
                    return "#"  # تم تعطيل المبيعات مؤقتاً
                elif self.related_model == 'Purchase':
                    return reverse('purchase:purchase_detail', kwargs={'pk': self.related_id})
                elif self.related_model == 'Product':
                    return reverse('product:product_detail', kwargs={'pk': self.related_id})
                elif self.related_model == 'Leave':
                    return reverse('hr:leave_detail', kwargs={'pk': self.related_id})
                elif self.related_model == 'PermissionRequest':
                    return reverse('hr:permission_detail', kwargs={'pk': self.related_id})
            except:
                pass
        
        return None
    
    def get_icon(self):
        """
        الحصول على أيقونة الإشعار من المصدر الموحد
        """
        from .notification_icons import get_notification_icon
        return get_notification_icon(self.type)


class NotificationPreference(models.Model):
    """
    نموذج تفضيلات الإشعارات للمستخدم
    """
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        verbose_name=_("المستخدم"),
        related_name="notification_preferences"
    )
    
    # ==================== أنواع الإشعارات ====================
    enable_inventory_alerts = models.BooleanField(
        _("تنبيهات المخزون"),
        default=True,
        help_text=_("تنبيهات المخزون المنخفض ونفاذ المنتجات")
    )
    enable_invoice_notifications = models.BooleanField(
        _("إشعارات الفواتير"),
        default=True,
        help_text=_("فواتير المبيعات والمشتريات الجديدة")
    )
    enable_payment_notifications = models.BooleanField(
        _("إشعارات الدفعات"),
        default=True,
        help_text=_("الدفعات المستلمة والمسددة")
    )
    enable_return_notifications = models.BooleanField(
        _("إشعارات الإرجاع"),
        default=True,
        help_text=_("طلبات إرجاع المبيعات والمشتريات")
    )
    enable_customer_notifications = models.BooleanField(
        _("إشعارات العملاء"),
        default=False,
        help_text=_("عملاء جدد وتحديثات العملاء")
    )
    enable_product_notifications = models.BooleanField(
        _("إشعارات المنتجات"),
        default=False,
        help_text=_("منتجات جديدة وتحديثات المنتجات")
    )
    enable_user_notifications = models.BooleanField(
        _("إشعارات المستخدمين"),
        default=False,
        help_text=_("مستخدمين جدد وتحديثات المستخدمين")
    )
    enable_system_notifications = models.BooleanField(
        _("إشعارات النظام"),
        default=True,
        help_text=_("إشعارات النظام والتحديثات المهمة")
    )
    
    # ==================== طرق الإشعار ====================
    notify_in_app = models.BooleanField(
        _("داخل النظام"),
        default=True,
        help_text=_("عرض الإشعارات داخل النظام")
    )
    notify_email = models.BooleanField(
        _("البريد الإلكتروني"),
        default=True,
        help_text=_("إرسال إشعارات عبر البريد الإلكتروني")
    )
    email_for_notifications = models.EmailField(
        _("البريد الإلكتروني للإشعارات"),
        blank=True,
        null=True,
        help_text=_("البريد الإلكتروني المستخدم لإرسال الإشعارات")
    )
    notify_sms = models.BooleanField(
        _("رسائل SMS"),
        default=False,
        help_text=_("إرسال إشعارات عبر رسائل SMS")
    )
    phone_for_notifications = models.CharField(
        _("رقم الهاتف للإشعارات"),
        max_length=20,
        blank=True,
        null=True,
        help_text=_("رقم الهاتف المستخدم لإرسال الإشعارات")
    )
    notify_whatsapp = models.BooleanField(
        _("واتساب"),
        default=False,
        help_text=_("إرسال إشعارات للعملاء عبر واتساب")
    )
    
    # ==================== جدولة التنبيهات ====================
    inventory_check_frequency = models.CharField(
        _("تكرار فحص المخزون"),
        max_length=20,
        choices=[
            ('hourly', _('كل ساعة')),
            ('3hours', _('كل 3 ساعات')),
            ('6hours', _('كل 6 ساعات')),
            ('daily', _('يومياً')),
        ],
        default='6hours'
    )
    invoice_check_frequency = models.CharField(
        _("تكرار فحص الفواتير"),
        max_length=20,
        choices=[
            ('daily', _('يومياً')),
            ('3days', _('كل 3 أيام')),
            ('weekly', _('أسبوعياً')),
        ],
        default='daily'
    )
    send_daily_summary = models.BooleanField(
        _("إرسال ملخص يومي"),
        default=False,
        help_text=_("إرسال ملخص يومي بجميع الإشعارات")
    )
    daily_summary_time = models.TimeField(
        _("وقت الملخص اليومي"),
        default='09:00',
        help_text=_("الوقت المفضل لإرسال الملخص اليومي")
    )
    
    # ==================== حدود التنبيهات ====================
    alert_on_minimum_stock = models.BooleanField(
        _("تنبيه عند الحد الأدنى"),
        default=True,
        help_text=_("تنبيه عند وصول المخزون للحد الأدنى")
    )
    alert_on_half_minimum = models.BooleanField(
        _("تنبيه عند 50% من الحد الأدنى"),
        default=True,
        help_text=_("تنبيه عند وصول المخزون لـ 50% من الحد الأدنى")
    )
    alert_on_out_of_stock = models.BooleanField(
        _("تنبيه عند نفاذ المخزون"),
        default=True,
        help_text=_("تنبيه عند نفاذ المخزون تماماً")
    )
    invoice_due_days_before = models.IntegerField(
        _("التنبيه قبل الاستحقاق بـ (أيام)"),
        default=3,
        help_text=_("عدد الأيام قبل استحقاق الفاتورة للتنبيه")
    )
    alert_on_invoice_due = models.BooleanField(
        _("تنبيه عند الاستحقاق"),
        default=True,
        help_text=_("تنبيه عند استحقاق الفاتورة")
    )
    alert_on_invoice_overdue = models.BooleanField(
        _("تنبيه بعد التأخير"),
        default=True,
        help_text=_("تنبيه بعد تأخر سداد الفاتورة")
    )
    invoice_overdue_days_after = models.IntegerField(
        _("التنبيه بعد التأخير بـ (أيام)"),
        default=1,
        help_text=_("عدد الأيام بعد التأخير للتنبيه")
    )
    
    # ==================== عدم الإزعاج ====================
    enable_do_not_disturb = models.BooleanField(
        _("تفعيل عدم الإزعاج"),
        default=False,
        help_text=_("عدم إرسال إشعارات في أوقات محددة")
    )
    do_not_disturb_start = models.TimeField(
        _("بداية عدم الإزعاج"),
        null=True,
        blank=True,
        default='22:00',
        help_text=_("وقت بداية فترة عدم الإزعاج")
    )
    do_not_disturb_end = models.TimeField(
        _("نهاية عدم الإزعاج"),
        null=True,
        blank=True,
        default='08:00',
        help_text=_("وقت نهاية فترة عدم الإزعاج")
    )
    
    # ==================== إدارة الإشعارات القديمة ====================
    auto_delete_read_notifications = models.BooleanField(
        _("حذف الإشعارات المقروءة تلقائياً"),
        default=False,
        help_text=_("حذف الإشعارات المقروءة بعد فترة محددة")
    )
    auto_delete_after_days = models.IntegerField(
        _("الحذف بعد (أيام)"),
        default=30,
        help_text=_("عدد الأيام قبل حذف الإشعارات المقروءة")
    )
    auto_archive_old_notifications = models.BooleanField(
        _("أرشفة الإشعارات القديمة تلقائياً"),
        default=False,
        help_text=_("أرشفة الإشعارات القديمة بعد فترة محددة")
    )
    auto_archive_after_months = models.IntegerField(
        _("الأرشفة بعد (أشهر)"),
        default=6,
        help_text=_("عدد الأشهر قبل أرشفة الإشعارات")
    )
    
    # ==================== الحقول الإضافية ====================
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)
    updated_at = models.DateTimeField(_("تاريخ التحديث"), auto_now=True)
    
    class Meta:
        verbose_name = _("تفضيلات الإشعارات")
        verbose_name_plural = _("تفضيلات الإشعارات")
        db_table = "core_notification_preference"
    
    def __str__(self):
        return f"تفضيلات إشعارات {self.user.get_full_name() or self.user.username}"
    
    @classmethod
    def get_or_create_for_user(cls, user):
        """
        الحصول على تفضيلات المستخدم أو إنشاؤها إذا لم تكن موجودة
        """
        user_email = (getattr(user, "email", "") or "").strip() or None
        preference, created = cls.objects.get_or_create(
            user=user,
            defaults={
                "notify_email": True,
                "email_for_notifications": user_email,
            },
        )
        return preference
    
    def is_notification_enabled(self, notification_type):
        """
        التحقق من تفعيل نوع إشعار معين
        """
        type_mapping = {
            'inventory_alert': self.enable_inventory_alerts,
            'new_invoice': self.enable_invoice_notifications,
            'payment_received': self.enable_payment_notifications,
            'return_request': self.enable_return_notifications,
            'info': self.enable_system_notifications,
            'success': self.enable_system_notifications,
            'warning': self.enable_system_notifications,
            'danger': self.enable_system_notifications,
        }
        return type_mapping.get(notification_type, True)
    
    def is_in_do_not_disturb_period(self):
        """
        التحقق من وجود المستخدم في فترة عدم الإزعاج
        """
        if not self.enable_do_not_disturb or not self.do_not_disturb_start or not self.do_not_disturb_end:
            return False
        
        from datetime import datetime
        now = datetime.now().time()
        
        # إذا كانت فترة عدم الإزعاج تمتد لليوم التالي
        if self.do_not_disturb_start > self.do_not_disturb_end:
            return now >= self.do_not_disturb_start or now <= self.do_not_disturb_end
        else:
            return self.do_not_disturb_start <= now <= self.do_not_disturb_end


# ============================================================
# PHASE 5: DATA PROTECTION MODELS
# ============================================================

class BackupRecord(models.Model):
    """
    Track backup operations and their status
    """
    BACKUP_TYPES = [
        ('full', 'Full Backup'),
        ('database', 'Database Only'),
        ('media', 'Media Files Only'),
        ('config', 'Configuration Only'),
        ('incremental', 'Incremental Backup'),
    ]
    
    BACKUP_STATUS = [
        ('started', 'Started'),
        ('in_progress', 'In Progress'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
        ('verified', 'Verified'),
        ('corrupted', 'Corrupted'),
    ]
    
    STORAGE_TYPES = [
        ('local', 'Local Storage'),
        ('s3', 'Amazon S3'),
        ('ftp', 'FTP Server'),
        ('sftp', 'SFTP Server'),
    ]
    
    backup_id = models.CharField(max_length=100, unique=True, db_index=True)
    backup_type = models.CharField(max_length=20, choices=BACKUP_TYPES)
    status = models.CharField(max_length=20, choices=BACKUP_STATUS, default='started')
    storage_type = models.CharField(max_length=20, choices=STORAGE_TYPES)
    
    # Backup details
    total_size_bytes = models.BigIntegerField(default=0)
    file_count = models.IntegerField(default=0)
    compression_ratio = models.FloatField(null=True, blank=True)
    
    # Timing information
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.IntegerField(null=True, blank=True)
    
    # Verification information
    verification_status = models.CharField(max_length=20, null=True, blank=True)
    verified_files = models.IntegerField(default=0)
    failed_files = models.IntegerField(default=0)
    verification_errors = models.TextField(blank=True)
    
    # Remote storage information
    remote_path = models.CharField(max_length=500, blank=True)
    remote_upload_status = models.CharField(max_length=20, blank=True)
    
    # Metadata
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    
    class Meta:
        db_table = 'core_backup_record'
        ordering = ['-started_at']
        verbose_name = _("سجل النسخة الاحتياطية")
        verbose_name_plural = _("سجلات النسخ الاحتياطية")
    
    def __str__(self):
        return f"Backup {self.backup_id} ({self.backup_type}) - {self.status}"
    
    @property
    def size_mb(self):
        """Return size in megabytes"""
        return self.total_size_bytes / (1024 * 1024) if self.total_size_bytes else 0
    
    @property
    def is_successful(self):
        """Check if backup was successful"""
        return self.status in ['completed', 'verified']


class BackupFile(models.Model):
    """
    Track individual files within a backup
    """
    FILE_TYPES = [
        ('database', 'Database Dump'),
        ('media', 'Media Archive'),
        ('config', 'Configuration Files'),
        ('logs', 'Log Files'),
        ('other', 'Other Files'),
    ]
    
    backup_record = models.ForeignKey(BackupRecord, on_delete=models.CASCADE, related_name='files')
    file_type = models.CharField(max_length=20, choices=FILE_TYPES)
    filename = models.CharField(max_length=255)
    file_path = models.CharField(max_length=500)
    
    # File information
    size_bytes = models.BigIntegerField()
    checksum = models.CharField(max_length=64)  # SHA-256 hash
    is_encrypted = models.BooleanField(default=False)
    is_compressed = models.BooleanField(default=False)
    
    # Verification
    is_verified = models.BooleanField(default=False)
    verification_date = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'core_backup_file'
        ordering = ['file_type', 'filename']
        verbose_name = _("ملف النسخة الاحتياطية")
        verbose_name_plural = _("ملفات النسخ الاحتياطية")
    
    def __str__(self):
        return f"{self.filename} ({self.file_type})"
    
    @property
    def size_mb(self):
        """Return size in megabytes"""
        return self.size_bytes / (1024 * 1024)


class DataRetentionPolicy(models.Model):
    """
    Define data retention policies for different data types
    """
    POLICY_STATUS = [
        ('active', 'Active'),
        ('inactive', 'Inactive'),
        ('draft', 'Draft'),
    ]
    
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    model_name = models.CharField(max_length=100)  # e.g., "customer.Customer"
    
    # Retention settings
    retention_days = models.IntegerField()
    archive_before_delete = models.BooleanField(default=True)
    anonymize_before_delete = models.BooleanField(default=False)
    cascade_delete = models.BooleanField(default=False)
    
    # Notification settings
    notification_days = models.IntegerField(default=30)
    
    # Policy conditions (stored as JSON)
    conditions = models.JSONField(default=dict, blank=True)
    exclude_conditions = models.JSONField(default=dict, blank=True)
    
    # Status and metadata
    status = models.CharField(max_length=20, choices=POLICY_STATUS, default='active')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    
    class Meta:
        db_table = 'core_data_retention_policy'
        verbose_name = _("سياسة الاحتفاظ بالبيانات")
        verbose_name_plural = _("سياسات الاحتفاظ بالبيانات")
        ordering = ['name']
    
    def __str__(self):
        return f"{self.name} ({self.retention_days} days)"
    
    @property
    def is_active(self):
        """Check if policy is active"""
        return self.status == 'active'


class DataRetentionExecution(models.Model):
    """
    Track data retention cleanup executions
    """
    EXECUTION_STATUS = [
        ('started', 'Started'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
        ('partial', 'Partially Completed'),
    ]
    
    execution_id = models.CharField(max_length=100, unique=True, db_index=True)
    policy = models.ForeignKey(DataRetentionPolicy, on_delete=models.CASCADE, related_name='executions')
    
    # Execution details
    status = models.CharField(max_length=20, choices=EXECUTION_STATUS, default='started')
    dry_run = models.BooleanField(default=False)
    
    # Results
    records_found = models.IntegerField(default=0)
    records_deleted = models.IntegerField(default=0)
    records_archived = models.IntegerField(default=0)
    records_anonymized = models.IntegerField(default=0)
    
    # Timing
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.IntegerField(null=True, blank=True)
    
    # Error tracking
    errors = models.TextField(blank=True)
    
    class Meta:
        db_table = 'core_data_retention_execution'
        ordering = ['-started_at']
        verbose_name = _("تنفيذ سياسة الاحتفاظ")
        verbose_name_plural = _("تنفيذات سياسات الاحتفاظ")
    
    def __str__(self):
        return f"Retention execution {self.execution_id} - {self.policy.name}"


class EncryptionKey(models.Model):
    """
    Track encryption keys and their rotation
    """
    KEY_STATUS = [
        ('active', 'Active'),
        ('rotated', 'Rotated'),
        ('revoked', 'Revoked'),
    ]
    
    key_id = models.CharField(max_length=100, unique=True, db_index=True)
    key_hash = models.CharField(max_length=64)  # SHA-256 hash of the key
    algorithm = models.CharField(max_length=50, default='fernet')
    
    # Key lifecycle
    status = models.CharField(max_length=20, choices=KEY_STATUS, default='active')
    created_at = models.DateTimeField(auto_now_add=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    rotated_at = models.DateTimeField(null=True, blank=True)
    
    # Usage tracking
    encryption_count = models.IntegerField(default=0)
    decryption_count = models.IntegerField(default=0)
    last_used_at = models.DateTimeField(null=True, blank=True)
    
    # Metadata
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    rotation_reason = models.CharField(max_length=200, blank=True)
    
    class Meta:
        db_table = 'core_encryption_key'
        ordering = ['-created_at']
        verbose_name = _("مفتاح التشفير")
        verbose_name_plural = _("مفاتيح التشفير")
    
    def __str__(self):
        return f"Encryption Key {self.key_id} ({self.status})"
    
    @property
    def is_active(self):
        """Check if key is active"""
        return self.status == 'active'


class DataProtectionAudit(models.Model):
    """
    Audit trail for data protection operations
    """
    OPERATION_TYPES = [
        ('backup_created', 'Backup Created'),
        ('backup_verified', 'Backup Verified'),
        ('backup_restored', 'Backup Restored'),
        ('data_encrypted', 'Data Encrypted'),
        ('data_decrypted', 'Data Decrypted'),
        ('data_anonymized', 'Data Anonymized'),
        ('data_deleted', 'Data Deleted'),
        ('key_rotated', 'Key Rotated'),
        ('policy_applied', 'Policy Applied'),
    ]
    
    operation_type = models.CharField(max_length=30, choices=OPERATION_TYPES)
    object_type = models.CharField(max_length=100)  # Model name or object type
    object_id = models.CharField(max_length=100, blank=True)
    
    # Operation details
    description = models.TextField()
    success = models.BooleanField(default=True)
    error_message = models.TextField(blank=True)
    
    # Context information
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, blank=True)
    
    # Metadata
    metadata = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    
    class Meta:
        db_table = 'core_data_protection_audit'
        ordering = ['-timestamp']
        verbose_name = _("سجل تدقيق حماية البيانات")
        verbose_name_plural = _("سجلات تدقيق حماية البيانات")
    
    def __str__(self):
        return f"{self.operation_type} - {self.object_type} ({self.timestamp})"


class DataClassification(models.Model):
    """
    Classify data sensitivity levels
    """
    CLASSIFICATION_LEVELS = [
        ('public', 'Public'),
        ('internal', 'Internal'),
        ('confidential', 'Confidential'),
        ('restricted', 'Restricted'),
    ]
    
    model_name = models.CharField(max_length=100)
    field_name = models.CharField(max_length=100)
    classification_level = models.CharField(max_length=20, choices=CLASSIFICATION_LEVELS)
    
    # Classification rules
    requires_encryption = models.BooleanField(default=False)
    requires_anonymization = models.BooleanField(default=False)
    retention_days = models.IntegerField(null=True, blank=True)
    
    # Metadata
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'core_data_classification'
        unique_together = ['model_name', 'field_name']
        ordering = ['model_name', 'field_name']
        verbose_name = _("تصنيف البيانات")
        verbose_name_plural = _("تصنيفات البيانات")
    
    def __str__(self):
        return f"{self.model_name}.{self.field_name} ({self.classification_level})"
    
    @property
    def is_sensitive(self):
        """Check if data is sensitive (confidential or restricted)"""
        return self.classification_level in ['confidential', 'restricted']

# ✅ PHASE 7: Simplified Monitoring Models (Consolidated from 7 to 3 models)

class UnifiedLog(models.Model):
    """
    ✅ SIMPLIFIED MONITORING: Unified logging model
    Consolidates SystemLog, SecurityLog, PerformanceLog, AuditLog, and SystemMetric into one model
    """
    LOG_TYPES = [
        ('system', 'System Log'),
        ('security', 'Security Log'),
        ('performance', 'Performance Log'),
        ('audit', 'Audit Log'),
        ('metric', 'System Metric'),
    ]
    
    LEVEL_CHOICES = [
        ('DEBUG', 'تصحيح'),
        ('INFO', 'معلومات'),
        ('WARNING', 'تحذير'),
        ('ERROR', 'خطأ'),
        ('CRITICAL', 'حرج'),
    ]
    
    CATEGORY_CHOICES = [
        ('general', 'عام'),
        ('authentication', 'مصادقة'),
        ('authorization', 'صلاحيات'),
        ('performance', 'أداء'),
        ('security', 'أمان'),
        ('audit', 'مراجعة'),
        ('financial', 'مالي'),
        ('database', 'قاعدة بيانات'),
        ('integration', 'تكامل'),
        ('system_metric', 'مقاييس النظام'),
    ]
    
    # Core fields (common to all log types)
    log_type = models.CharField(_("نوع السجل"), max_length=15, choices=LOG_TYPES, db_index=True)
    level = models.CharField(_("المستوى"), max_length=10, choices=LEVEL_CHOICES, default='INFO')
    category = models.CharField(_("الفئة"), max_length=20, choices=CATEGORY_CHOICES, default='general')
    message = models.TextField(_("الرسالة"))
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, 
                            verbose_name=_("المستخدم"), related_name='unified_logs')
    
    # Request/Session tracking
    request_id = models.CharField(_("معرف الطلب"), max_length=100, blank=True, null=True)
    ip_address = models.GenericIPAddressField(_("عنوان IP"), blank=True, null=True)
    user_agent = models.TextField(_("وكيل المستخدم"), blank=True)
    
    # Flexible data storage for all log types
    data = models.JSONField(_("البيانات"), default=dict, blank=True, help_text="Stores all type-specific data")
    
    # Timestamp
    timestamp = models.DateTimeField(_("الوقت"), auto_now_add=True, db_index=True)
    
    class Meta:
        verbose_name = _("السجل الموحد")
        verbose_name_plural = _("السجلات الموحدة")
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['log_type', 'timestamp']),
            models.Index(fields=['level', 'timestamp']),
            models.Index(fields=['category', 'timestamp']),
            models.Index(fields=['user', 'timestamp']),
        ]
    
    def __str__(self):
        return f"[{self.log_type.upper()}] [{self.level}] {self.message[:50]}..."
    
    @classmethod
    def log_system(cls, level, message, user=None, category='general', **extra_data):
        """Create a system log entry"""
        return cls.objects.create(
            log_type='system',
            level=level,
            category=category,
            message=message,
            user=user,
            data=extra_data
        )
    
    @classmethod
    def log_security(cls, event_type, user=None, success=False, severity='medium', **extra_data):
        """Create a security log entry"""
        return cls.objects.create(
            log_type='security',
            level='WARNING' if not success else 'INFO',
            category='security',
            message=f"Security event: {event_type}",
            user=user,
            data={
                'event_type': event_type,
                'success': success,
                'severity': severity,
                **extra_data
            }
        )
    
    @classmethod
    def log_performance(cls, metric_name, metric_value, unit='ms', threshold=None, **extra_data):
        """Create a performance log entry"""
        level = 'WARNING' if threshold and metric_value > threshold else 'INFO'
        return cls.objects.create(
            log_type='performance',
            level=level,
            category='performance',
            message=f"Performance metric: {metric_name} = {metric_value}{unit}",
            data={
                'metric_name': metric_name,
                'metric_value': metric_value,
                'unit': unit,
                'threshold': threshold,
                **extra_data
            }
        )
    
    @classmethod
    def log_audit(cls, user, action, resource_type, resource_id, **extra_data):
        """Create an audit log entry"""
        return cls.objects.create(
            log_type='audit',
            level='INFO',
            category='audit',
            message=f"User {user.username} performed {action} on {resource_type}:{resource_id}",
            user=user,
            data={
                'action': action,
                'resource_type': resource_type,
                'resource_id': resource_id,
                **extra_data
            }
        )
    
    @classmethod
    def log_metric(cls, metric_category, metric_name, value, unit='count', **extra_data):
        """Create a system metric entry"""
        return cls.objects.create(
            log_type='metric',
            level='INFO',
            category='system_metric',
            message=f"Metric: {metric_category}.{metric_name} = {value}{unit}",
            data={
                'metric_category': metric_category,
                'metric_name': metric_name,
                'value': value,
                'unit': unit,
                **extra_data
            }
        )


class AlertRule(models.Model):
    """
    ✅ SIMPLIFIED ALERTING: Alert rules configuration model
    Defines conditions and thresholds for automated alerts
    """
    METRIC_TYPES = [
        ('error_rate', 'Error Rate'),
        ('response_time', 'Response Time'),
        ('memory_usage', 'Memory Usage'),
        ('cpu_usage', 'CPU Usage'),
        ('disk_usage', 'Disk Usage'),
        ('failed_logins', 'Failed Logins'),
        ('concurrent_users', 'Concurrent Users'),
        ('database_connections', 'Database Connections'),
    ]
    
    OPERATORS = [
        ('gt', 'Greater Than'),
        ('gte', 'Greater Than or Equal'),
        ('lt', 'Less Than'),
        ('lte', 'Less Than or Equal'),
        ('eq', 'Equal'),
        ('ne', 'Not Equal'),
    ]
    
    SEVERITY_LEVELS = [
        ('info', 'Info'),
        ('warning', 'Warning'),
        ('error', 'Error'),
        ('critical', 'Critical'),
    ]
    
    name = models.CharField(_("اسم القاعدة"), max_length=100, unique=True)
    description = models.TextField(_("الوصف"), blank=True)
    metric_type = models.CharField(_("نوع المقياس"), max_length=30, choices=METRIC_TYPES)
    operator = models.CharField(_("المشغل"), max_length=5, choices=OPERATORS)
    threshold_value = models.FloatField(_("قيمة العتبة"))
    severity = models.CharField(_("مستوى الخطورة"), max_length=10, choices=SEVERITY_LEVELS)
    time_window_minutes = models.PositiveIntegerField(_("نافذة الوقت (دقائق)"), default=5)
    is_active = models.BooleanField(_("نشط"), default=True)
    email_recipients = models.TextField(_("مستقبلو البريد الإلكتروني"), help_text="Comma-separated email addresses", blank=True)
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)
    updated_at = models.DateTimeField(_("تاريخ التحديث"), auto_now=True)
    
    class Meta:
        verbose_name = _("قاعدة التنبيه")
        verbose_name_plural = _("قواعد التنبيهات")
        ordering = ['name']
    
    def __str__(self):
        return f"{self.name} ({self.metric_type} {self.operator} {self.threshold_value})"


class Alert(models.Model):
    """
    ✅ SIMPLIFIED ALERTING: Alert instances model
    Stores triggered alerts and their status
    """
    STATUS_CHOICES = [
        ('active', 'Active'),
        ('acknowledged', 'Acknowledged'),
        ('resolved', 'Resolved'),
        ('suppressed', 'Suppressed'),
    ]
    
    rule = models.ForeignKey(AlertRule, on_delete=models.CASCADE, verbose_name=_("القاعدة"))
    status = models.CharField(_("الحالة"), max_length=15, choices=STATUS_CHOICES, default='active')
    message = models.TextField(_("الرسالة"))
    metric_value = models.FloatField(_("قيمة المقياس"))
    threshold_value = models.FloatField(_("قيمة العتبة"))
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, 
        related_name='acknowledged_alerts', verbose_name=_("تم الإقرار بواسطة")
    )
    acknowledged_at = models.DateTimeField(_("وقت الإقرار"), null=True, blank=True)
    resolved_at = models.DateTimeField(_("وقت الحل"), null=True, blank=True)
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(_("تاريخ التحديث"), auto_now=True)
    
    class Meta:
        verbose_name = _("تنبيه")
        verbose_name_plural = _("التنبيهات")
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'created_at']),
            models.Index(fields=['rule', 'created_at']),
        ]
    
    def acknowledge(self, user=None):
        """Acknowledge the alert"""
        self.status = 'acknowledged'
        self.acknowledged_by = user
        self.acknowledged_at = timezone.now()
        self.save()
    
    def resolve(self):
        """Mark alert as resolved"""
        self.status = 'resolved'
        self.resolved_at = timezone.now()
        self.save()
    
    def __str__(self):
        return f"[{self.rule.severity.upper()}] {self.rule.name} - {self.status}"


# ============================================================
# SYSTEM MODULES MANAGEMENT
# ============================================================

class SystemModule(models.Model):
    """
    نموذج لإدارة تطبيقات النظام القابلة للتفعيل/التعطيل
    """
    MODULE_TYPES = [
        ('core', 'تطبيق أساسي'),
        ('optional', 'تطبيق اختياري'),
    ]
    
    code = models.CharField(max_length=50, unique=True, verbose_name='كود التطبيق')
    name_ar = models.CharField(max_length=100, verbose_name='الاسم بالعربية')
    name_en = models.CharField(max_length=100, verbose_name='الاسم بالإنجليزية')
    description = models.TextField(blank=True, verbose_name='الوصف')
    icon = models.CharField(max_length=50, default='fas fa-cube', verbose_name='الأيقونة')
    
    module_type = models.CharField(max_length=20, choices=MODULE_TYPES, default='optional', verbose_name='نوع التطبيق')
    is_enabled = models.BooleanField(default=True, verbose_name='مفعّل')
    
    # التطبيقات المطلوبة (dependencies)
    required_modules = models.ManyToManyField(
        'self', 
        symmetrical=False, 
        blank=True, 
        related_name='dependent_modules',
        verbose_name='التطبيقات المطلوبة'
    )
    
    # معلومات إضافية
    url_namespace = models.CharField(max_length=50, blank=True, verbose_name='URL Namespace')
    menu_id = models.CharField(max_length=50, blank=True, verbose_name='معرف القائمة')
    
    order = models.IntegerField(default=0, verbose_name='الترتيب')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاريخ الإنشاء')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='تاريخ التحديث')
    
    class Meta:
        verbose_name = 'تطبيق النظام'
        verbose_name_plural = 'تطبيقات النظام'
        ordering = ['order', 'name_ar']
    
    def __str__(self):
        return f"{self.name_ar} ({self.code})"
    
    def can_disable(self):
        """التحقق من إمكانية تعطيل التطبيق"""
        if self.module_type == 'core':
            return False
        # التحقق من عدم وجود تطبيقات أخرى مفعلة تعتمد عليه
        if self.dependent_modules.filter(is_enabled=True).exists():
            return False

        # فحص خاص لمنظومة الشيكات: لا يمكن التعطيل إذا كانت هناك شيكات نشطة قيد التحصيل أو الصرف
        if self.code == 'cheques':
            try:
                from cheques.services.toggle_service import ChequeToggleService
                if not ChequeToggleService.can_disable_module():
                    return False
            except Exception:
                pass

        return True
    
    def get_dependencies_status(self):
        """الحصول على حالة التطبيقات المطلوبة"""
        deps = self.required_modules.all()
        return {
            'all_enabled': all(dep.is_enabled for dep in deps),
            'missing': [dep for dep in deps if not dep.is_enabled]
        }

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # مزامنة SystemSetting التلقائية إذا كان الموديول هو WhatsApp
        if self.code == 'whatsapp':
            try:
                updated = SystemSetting.objects.filter(key='whatsapp_enabled').update(
                    value='true' if self.is_enabled else 'false'
                )
                if not updated:
                    SystemSetting.objects.bulk_create([
                        SystemSetting(
                            key='whatsapp_enabled',
                            value='true' if self.is_enabled else 'false',
                            data_type='boolean',
                            group='whatsapp',
                            is_active=True
                        )
                    ], ignore_conflicts=True)
            except Exception:
                pass
        try:
            from django.core.cache import cache
            cache.delete(f'module_enabled_{self.code}')
            SystemSetting.invalidate_all_system_caches()
        except Exception:
            pass

    def delete(self, *args, **kwargs):
        super().delete(*args, **kwargs)
        try:
            from django.core.cache import cache
            cache.delete(f'module_enabled_{self.code}')
            SystemSetting.invalidate_all_system_caches()
        except Exception:
            pass


# ============================================================
# ENTERPRISE DOCUMENT MANAGEMENT SYSTEM (DMS) MODELS
# ============================================================
import uuid
from django.db.models import Q, UniqueConstraint
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType


def attachment_upload_path(instance, filename):
    """
    توليد مسار تخزين فيزيائي مخصص ومفهرس حسب الشركة والفئة لمنع ثغرات Directory Traversal
    """
    company_id = getattr(instance, 'company_id', 1) or 1
    sha_prefix = getattr(instance, 'sha256_hash', 'blob')[:16]
    random_suffix = uuid.uuid4().hex[:8]
    return f"companies/{company_id}/attachments/%Y/%m/{sha_prefix}_{random_suffix}.dat"


class AttachmentCategory(models.Model):
    """
    نموذج فئات المستندات والمرفقات بحوكمة الاستبقاء والأمان (AttachmentCategory Model)
    """
    code = models.CharField(_("كود الفئة"), max_length=50, unique=True, db_index=True)
    name = models.CharField(_("اسم الفئة"), max_length=150)
    description = models.TextField(_("الوصف"), blank=True, null=True)

    max_size_mb = models.PositiveIntegerField(_("الحد الأقصى لحجم الملف (ميجابايت)"), default=10)
    allowed_extensions = models.CharField(_("الامتدادات المسموح بها"), max_length=255, default="pdf,png,jpg,jpeg,docx,xlsx")
    retention_days = models.PositiveIntegerField(_("مدة الاستبقاء القانونية (أيام)"), default=365)
    requires_integrity_check = models.BooleanField(_("يتطلب فحص السلامة (SHA-256)"), default=True)
    permission_required = models.CharField(_("الصلاحية المطلوبة للوصول"), max_length=150, blank=True, null=True)

    class Meta:
        verbose_name = _("فئة مستندات")
        verbose_name_plural = _("فئات المستندات")
        ordering = ['code']

    def __str__(self):
        return f"{self.code} - {self.name}"

    def get_allowed_extensions_list(self):
        if not self.allowed_extensions:
            return []
        return [ext.strip().lower().lstrip('.') for ext in self.allowed_extensions.split(',') if ext.strip()]


class FileBlob(models.Model):
    """
    نموذج كتلة التخزين الفيزيائية والمعزولة للملفات (FileBlob Model)
    """
    SECURITY_STATUS_CHOICES = (
        ('PENDING', _('قيد الفحص')),
        ('CLEAN', _('سليم')),
        ('BLOCKED', _('محظور')),
        ('QUARANTINED', _('في الحجر الصحي')),
    )

    sha256_hash = models.CharField(_("بصمة الملف (SHA-256)"), max_length=64, unique=True, db_index=True)
    file = models.FileField(_("الملف الفيزيائي"), upload_to=attachment_upload_path)
    file_size = models.PositiveBigIntegerField(_("حجم الملف (بايت)"))
    content_type = models.CharField(_("نوع MIME"), max_length=100)
    company_id = models.PositiveIntegerField(_("معرف الشركة"), default=1, db_index=True)
    reference_count = models.PositiveIntegerField(_("عداد الإشارات المرجعية الذري"), default=0)
    security_status = models.CharField(_("حالة الأمان"), max_length=20, choices=SECURITY_STATUS_CHOICES, default='CLEAN')
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)

    class Meta:
        verbose_name = _("كتلة تخزين فيزيائية")
        verbose_name_plural = _("كتل التخزين الفيزيائية")
        indexes = [
            models.Index(fields=['sha256_hash']),
            models.Index(fields=['company_id', 'security_status']),
        ]

    def __str__(self):
        return f"Blob [{self.sha256_hash[:8]}] - {self.file_size} Bytes (Refs: {self.reference_count})"


class Attachment(models.Model):
    """
    نموذج المرفقات المربوطة بمصادر الأعمال وقواعد الإصدارات (Attachment Model)
    """
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField(db_index=True)
    content_object = GenericForeignKey('content_type', 'object_id')

    category = models.ForeignKey(AttachmentCategory, on_delete=models.PROTECT, related_name='attachments', verbose_name=_("فئة المستند"))
    file_blob = models.ForeignKey(FileBlob, on_delete=models.PROTECT, related_name='attachments', verbose_name=_("كتلة التخزين الفيزيائية"))
    original_name = models.CharField(_("اسم الملف الأصلي"), max_length=255)
    version = models.PositiveIntegerField(_("رقم الإصدار"), default=1)
    is_latest = models.BooleanField(_("النسخة الأحدث"), default=True, db_index=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("القائم بالرفع"))
    deleted_at = models.DateTimeField(_("تاريخ الحذف الناعم"), null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(_("تاريخ الرفع"), auto_now_add=True)

    class Meta:
        verbose_name = _("مرفق مستند")
        verbose_name_plural = _("مرفقات المستندات")
        indexes = [
            models.Index(fields=['content_type', 'object_id', 'is_latest']),
            models.Index(fields=['deleted_at']),
        ]

    def __str__(self):
        return f"{self.original_name} (V{self.version}) -> {self.category.name}"


class DraftAttachment(models.Model):
    """
    نموذج المسودات المؤقتة للمرفقات قبل حفظ الكائن الرئيسي (DraftAttachment Model)
    """
    draft_token = models.UUIDField(_("رمز المسودة الموقت"), default=uuid.uuid4, db_index=True, unique=True)
    session_key = models.CharField(_("مفتاح الجلسة"), max_length=100, db_index=True)
    file_blob = models.ForeignKey(FileBlob, on_delete=models.CASCADE, related_name='draft_attachments', verbose_name=_("كتلة التخزين"))
    category = models.ForeignKey(AttachmentCategory, on_delete=models.CASCADE, verbose_name=_("فئة المستند"))
    original_name = models.CharField(_("اسم الملف الأصلي"), max_length=255)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("القائم بالرفع"))
    expires_at = models.DateTimeField(_("تاريخ الانتهاء"), db_index=True)
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)

    class Meta:
        verbose_name = _("مسودة مرفق مؤقتة")
        verbose_name_plural = _("مسودات المرفقات المؤقتة")

    def __str__(self):
        return f"Draft [{self.draft_token}] - {self.original_name}"


class AttachmentAuditLog(models.Model):
    """
    سجل التدقيق التاريخي للمرفقات (AttachmentAuditLog Model)
    """
    ACTION_CHOICES = (
        ('UPLOADED', _('رفع')),
        ('VIEWED', _('عرض')),
        ('DOWNLOADED', _('تحميل')),
        ('REPLACED', _('استبدال / تحديث إصدار')),
        ('DELETED', _('حذف ناعم')),
        ('RESTORED', _('استعادة')),
    )

    attachment = models.ForeignKey(Attachment, on_delete=models.SET_NULL, null=True, blank=True, related_name='audit_logs', verbose_name=_("المرفق"))
    action = models.CharField(_("نوع الإجراء"), max_length=20, choices=ACTION_CHOICES)
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("القائم بالإجراء"))
    user_name_snapshot = models.CharField(_("لقطة اسم المستخدم"), max_length=150, blank=True, null=True)
    user_email_snapshot = models.CharField(_("لقطة بريد المستخدم"), max_length=150, blank=True, null=True)
    ip_address = models.GenericIPAddressField(_("عنوان IP"), blank=True, null=True)
    timestamp = models.DateTimeField(_("التوقيت"), auto_now_add=True)

    class Meta:
        verbose_name = _("سجل تدقيق مرفق")
        verbose_name_plural = _("سجلات تدقيق المرفقات")
        ordering = ['-timestamp']


class AttachmentOrphanReview(models.Model):
    """
    نموذج مراجعة وإدارة كتل التخزين الأيتام (AttachmentOrphanReview Model)
    """
    STATUS_CHOICES = (
        ('FOUND', _('مكتشف كأيتام')),
        ('REVIEWED', _('تمت المراجعة')),
        ('MARKED_FOR_DELETE', _('مُعلم للحذف')),
        ('DELETED', _('تم الحذف النهائي')),
    )

    file_blob = models.ForeignKey(FileBlob, on_delete=models.CASCADE, related_name='orphan_reviews')
    status = models.CharField(_("حالة المراجعة"), max_length=30, choices=STATUS_CHOICES, default='FOUND')
    detected_at = models.DateTimeField(_("توقيت الاكتشاف"), auto_now_add=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("المراجع"))
    deleted_at = models.DateTimeField(_("تاريخ الحذف النهائي"), null=True, blank=True)

    class Meta:
        verbose_name = _("مراجعة مستند يتيتم")
        verbose_name_plural = _("مراجعات المستندات الأيتام")


class DocumentSequenceRule(models.Model):
    """
    نموذج قواعد ترقيم المستندات (DocumentSequenceRule Model)
    """
    company_code = models.CharField(_("كود الشركة"), max_length=50, default="DEFAULT", db_index=True)
    warehouse = models.ForeignKey('product.Warehouse', on_delete=models.SET_NULL, null=True, blank=True, related_name='sequence_rules', verbose_name=_("المخزن / الفرع"))
    document_type = models.CharField(_("نوع المستند"), max_length=50, db_index=True)
    prefix = models.CharField(_("البادئة"), max_length=20)
    padding = models.PositiveIntegerField(_("طول الخانة التسلسلية"), default=4)
    numbering_basis = models.CharField(_("أساس السنة التسلسلية"), max_length=20, default="POSTING_DATE")
    version = models.PositiveIntegerField(_("إصدار القاعدة"), default=1)
    is_locked = models.BooleanField(_("مقفلة لإنشاء مستندات حقيقية"), default=False, help_text=_("تقفل القاعدة تلقائياً بعد إنتاج أول رقم لحماية تاريخ السجلات"))
    status = models.CharField(_("الحالة"), max_length=20, default="ACTIVE")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("قاعدة ترقيم مستند")
        verbose_name_plural = _("قواعد ترقيم المستندات")
        constraints = [
            models.UniqueConstraint(
                fields=["company_code", "warehouse", "document_type", "version"],
                name="unique_sequence_rule_version",
            ),
        ]

    def __str__(self):
        return f"{self.document_type} - {self.prefix} (v{self.version})"


class DocumentSequenceCounter(models.Model):
    """
    نموذج عداد ترقيم المستندات (DocumentSequenceCounter Model)
    """
    company_code = models.CharField(_("كود الشركة"), max_length=50, default="DEFAULT", db_index=True)
    warehouse = models.ForeignKey('product.Warehouse', on_delete=models.SET_NULL, null=True, blank=True, related_name='sequence_counters', verbose_name=_("المخزن / الفرع"))
    document_type = models.CharField(_("نوع المستند"), max_length=50, db_index=True)
    year = models.PositiveIntegerField(_("السنة التسلسلية"), db_index=True)
    last_number = models.PositiveIntegerField(_("آخر رقم تسلسلي"), default=0)
    last_reserved_at = models.DateTimeField(_("تاريخ آخر حجز/توليد"), auto_now=True)
    rule = models.ForeignKey(DocumentSequenceRule, on_delete=models.PROTECT, related_name='counters', verbose_name=_("قاعدة الترقيم المرتبطة"))

    class Meta:
        verbose_name = _("عداد ترقيم مستند")
        verbose_name_plural = _("عدادات ترقيم المستندات")
        constraints = [
            models.UniqueConstraint(
                fields=["company_code", "warehouse", "document_type", "year"],
                name="unique_sequence_counter_scope",
            ),
        ]

    def __str__(self):
        return f"{self.document_type} - {self.year}: {self.last_number}"


class DocumentSequenceAudit(models.Model):
    """
    سجل تدقيق الترقيم (DocumentSequenceAudit Model)
    """
    event_type = models.CharField(_("نوع الحدث"), max_length=30, db_index=True)
    document_type = models.CharField(_("نوع المستند"), max_length=50, db_index=True)
    document_number = models.CharField(_("رقم المستند الناتج"), max_length=100, blank=True, null=True, db_index=True)
    company_code = models.CharField(_("كود الشركة"), max_length=50, default="DEFAULT")
    warehouse = models.ForeignKey('product.Warehouse', on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("المخزن / الفرع"))
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("المستخدم (إن وجد)"))
    source_type = models.CharField(_("مصدر الطلب"), max_length=20, default="USER")
    timestamp = models.DateTimeField(_("تاريخ وتوقيت الحدث"), auto_now_add=True, db_index=True)
    reason = models.TextField(_("السبب / الملاحظات"), blank=True, null=True)
    old_value = models.CharField(_("القيمة القديمة"), max_length=100, blank=True, null=True)
    new_value = models.CharField(_("القيمة الجديدة"), max_length=100, blank=True, null=True)
    prefix_snapshot = models.CharField(_("لقطة البادئة"), max_length=20, blank=True, null=True)
    padding_snapshot = models.PositiveIntegerField(_("لقطة الطول"), blank=True, null=True)
    year_snapshot = models.PositiveIntegerField(_("لقطة السنة"), blank=True, null=True)
    sequence_number = models.PositiveIntegerField(_("الرقم التسلسلي المجرد"), blank=True, null=True)

    class Meta:
        verbose_name = _("سجل تدقيق الترقيم")
        verbose_name_plural = _("سجلات تدقيق الترقيم")
        ordering = ["-timestamp"]


class WhatsAppAccount(models.Model):
    """
    حساب واتساب للأعمال الموحد (WhatsApp Business Account - Multi-Tenant / Multi-WABA)
    يدعم التعايش المتوازي (Coexistence) والتسجيل المزدوج الذاتي واليدوي مع التشفير بـ AES-256
    """
    STATUS_CHOICES = [
        ('CONNECTED', _('متصل ويعمل ✅')),
        ('RESTRICTED', _('مقيد من Meta ⚠️')),
        ('FLAGGED', _('تحذير / مهدد بالحظر 🛑')),
        ('DISCONNECTED', _('غير متصل / ملغي ❌')),
    ]

    QUALITY_CHOICES = [
        ('GREEN', _('عالي / ممتاز (High)')),
        ('YELLOW', _('متوسط (Medium)')),
        ('RED', _('منخفض / خطر (Low)')),
        ('UNKNOWN', _('غير محدد (Unknown)')),
    ]

    LIMIT_TIER_CHOICES = [
        ('TIER_50', _('50 محادثة / 24 ساعة (تجريبي)')),
        ('TIER_250', _('250 محادثة / 24 ساعة (Coexistence)')),
        ('TIER_1K', _('1,000 محادثة / 24 ساعة')),
        ('TIER_10K', _('10,000 محادثة / 24 ساعة')),
        ('TIER_100K', _('100,000 محادثة / 24 ساعة')),
        ('TIER_UNLIMITED', _('غير محدود')),
    ]

    name = models.CharField(_("اسم الحساب / الفرع"), max_length=150)
    company_name = models.CharField(_("اسم الشركة / المؤسسة"), max_length=150, blank=True, default="")
    phone_number_id = models.CharField(_("معرف رقم الهاتف (Phone Number ID)"), max_length=50, unique=True, db_index=True)
    waba_id = models.CharField(_("معرف حساب واتساب للأعمال (WABA ID)"), max_length=50, blank=True, default="", db_index=True)
    display_phone_number = models.CharField(_("رقم الهاتف الظاهر"), max_length=30, blank=True, default="")
    verified_name = models.CharField(_("الاسم المعتمد في Meta"), max_length=150, blank=True, default="")
    encrypted_access_token = models.TextField(_("رمز الوصول المشفر (Encrypted Access Token)"), blank=True, default="")
    app_id = models.CharField(_("معرف تطبيق Meta (App ID)"), max_length=50, blank=True, default="")

    is_coexistence = models.BooleanField(_("وضع التعايش المشترك (Coexistence Mode)"), default=True)
    is_default = models.BooleanField(_("الحساب الافتراضي للنظام"), default=False, db_index=True)
    account_status = models.CharField(_("حالة الاتصال"), max_length=30, choices=STATUS_CHOICES, default='CONNECTED', db_index=True)
    quality_rating = models.CharField(_("تقييم الجودة"), max_length=20, choices=QUALITY_CHOICES, default='GREEN')
    daily_limit_tier = models.CharField(_("الشريحة اليومية"), max_length=30, choices=LIMIT_TIER_CHOICES, default='TIER_250')

    notes = models.TextField(_("ملاحظات إضافية"), blank=True, default="")
    created_at = models.DateTimeField(_("تاريخ الربط"), auto_now_add=True)
    updated_at = models.DateTimeField(_("آخر تحديث"), auto_now=True)

    class Meta:
        verbose_name = _("حساب واتساب للأعمال")
        verbose_name_plural = _("حسابات واتساب للأعمال")
        ordering = ['-is_default', '-created_at']
        indexes = [
            models.Index(fields=['phone_number_id']),
            models.Index(fields=['is_default']),
            models.Index(fields=['account_status']),
        ]
        permissions = [
            ("can_manage_whatsapp_accounts", _("يمكنه إدارة وربط حسابات الواتساب ومزود الحلول")),
            ("can_send_whatsapp_invoice", _("يمكنه إرسال الفواتير والمستندات المالية عبر الواتساب")),
            ("can_use_whatsapp_live_chat", _("يمكنه استخدام المحادثة المباشرة مع العملاء")),
            ("can_broadcast_whatsapp_campaigns", _("يمكنه إرسال الحملات")),
        ]

    def __str__(self):
        default_badge = " [الافتراضي ⭐]" if self.is_default else ""
        coex_badge = " (تعايش متوازي 📱)" if self.is_coexistence else ""
        return f"{self.name} - {self.display_phone_number or self.phone_number_id}{default_badge}{coex_badge}"

    @property
    def access_token(self) -> str:
        """جلب التوكن المفكوك تلقائياً بالاستفادة من الكاش المؤقت في الذاكرة"""
        from .services.whatsapp_crypto import get_cached_decrypted_token
        return get_cached_decrypted_token(self.pk or 0, self.encrypted_access_token)

    @property
    def decrypted_access_token(self) -> str:
        """مرادف آمن لجلب التوكن المفكوك"""
        return self.access_token

    @property
    def phone_number(self) -> str:
        """رقم الهاتف الظاهر أو معرف الرقم"""
        return self.display_phone_number or self.phone_number_id

    @property
    def status(self) -> str:
        """حالة الحساب المعتمدة"""
        return self.account_status

    @property
    def is_active(self) -> bool:
        """هل الحساب نشط وغير ملغي"""
        return self.account_status != 'DISCONNECTED'

    @access_token.setter
    def access_token(self, value: str):
        """تشفير التوكن النصي تلقائياً بـ AES-256 قبل الحفظ ومسح الكاش"""
        from .services.whatsapp_crypto import encrypt_token, invalidate_token_cache
        self.encrypted_access_token = encrypt_token(value)
        if self.pk:
            invalidate_token_cache(self.pk)

    def save(self, *args, **kwargs):
        # ضمان الحساب الافتراضي الواحد (Single Default Integrity Guard)
        if self.is_default:
            WhatsAppAccount.objects.exclude(pk=self.pk).update(is_default=False)
        elif not WhatsAppAccount.objects.exclude(pk=self.pk).filter(is_default=True).exists():
            self.is_default = True

        super().save(*args, **kwargs)
        if self.pk:
            from .services.whatsapp_crypto import invalidate_token_cache
            invalidate_token_cache(self.pk)


class WhatsAppMessageLog(models.Model):
    """
    سجل تدقيق ومراقبة رسائل الواتساب السحابية الموحد (WhatsApp Business Cloud Message Log)
    يدعم التعايش المشترك (Coexistence)، والرسائل الواردة، ورسائل تطبيق الموبايل
    """
    STATUS_CHOICES = [
        ('PENDING', _('قيد الإرسال')),
        ('IN_FLIGHT', _('جارٍ المعالجة والإرسال ⏳')),
        ('SENT', _('تم الإرسال لـ Meta')),
        ('DELIVERED', _('تم التسليم للهاتف')),
        ('READ', _('تمت القراءة 👁️')),
        ('FAILED', _('فشل الإرسال')),
        ('SKIPPED', _('تم التخطي (رقم غير صالح / Opt-Out)')),
        ('SUSPENDED', _('وارد أثناء التعطيل ⏸️')),
    ]

    # مصفوفة التدرج الآمن لمنع ارتداد الحالات للخلف
    STATUS_RANK = {
        'PENDING': 0,
        'IN_FLIGHT': 0,
        'SENT': 1,
        'DELIVERED': 2,
        'READ': 3,
        'FAILED': 99,
        'SKIPPED': 99,
        'SUSPENDED': 2,
    }

    DIRECTION_CHOICES = [
        ('OUTBOUND_ERP', _('صادر من النظام 🖥️')),
        ('OUTBOUND_MOBILE', _('صادر من الموبايل 📱')),
        ('INBOUND', _('وارد من الشريك 📥')),
    ]

    MESSAGE_TYPE_CHOICES = [
        ('template', _('قالب معتمد (Template)')),
        ('text', _('نص حر (Free Text)')),
        ('image', _('صورة (Image)')),
        ('document', _('مستند (Document/PDF)')),
        ('audio', _('صوت (Audio)')),
        ('location', _('موقع (Location)')),
        ('interactive', _('تفاعلي (Interactive)')),
        ('unknown', _('غير محدد (Unknown)')),
    ]

    CATEGORY_CHOICES = [
        ('UTILITY', _('خدمية (Utility)')),
        ('AUTHENTICATION', _('تحقق وأمان (Authentication)')),
        ('MARKETING', _('تسويقية (Marketing)')),
        ('SERVICE', _('خدمة عملاء (Service)')),
    ]

    account = models.ForeignKey(
        'core.WhatsAppAccount',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='message_logs',
        verbose_name=_("حساب الواتساب"),
        db_index=True
    )
    direction = models.CharField(
        _("اتجاه ومصدر الرسالة"),
        max_length=20,
        choices=DIRECTION_CHOICES,
        default='OUTBOUND_ERP',
        db_index=True
    )
    sent_via = models.CharField(
        _("وسيلة الإرسال"),
        max_length=20,
        default='SYSTEM',
        choices=[('SYSTEM', _('النظام المالي')), ('MOBILE_APP', _('تطبيق الموبايل'))],
        db_index=True
    )
    message_type = models.CharField(
        _("نوع الرسالة"),
        max_length=20,
        choices=MESSAGE_TYPE_CHOICES,
        default='template',
        db_index=True
    )
    body_text = models.TextField(_("نص ومحتوى الرسالة"), blank=True, default="")
    inbound_media_file = models.FileField(
        _("ملف الوسائط الواردة محلياً"),
        upload_to="whatsapp_inbound/%Y/%m/",
        blank=True,
        null=True
    )

    recipient_phone = models.CharField(_("رقم المستلم / المرسل"), max_length=30, db_index=True)
    recipient_name = models.CharField(_("اسم المستلم / المرسل"), max_length=150, blank=True, default="")
    is_custom_phone = models.BooleanField(_("رقم مخصص يدوياً"), default=False)
    document_sha256 = models.CharField(_("البصمة التشفيرية للمستند SHA-256"), max_length=64, blank=True, null=True, db_index=True)

    # دعم الشركاء المتعددين (عملاء وموردين)
    customer = models.ForeignKey(
        'customer.Customer',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='whatsapp_messages',
        verbose_name=_("العميل")
    )
    supplier = models.ForeignKey(
        'supplier.Supplier',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='whatsapp_messages',
        verbose_name=_("المورد")
    )

    # Generic Foreign Key لكافة المستندات الـ 49 المدعومة في النظام
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, null=True, blank=True)
    object_id = models.PositiveIntegerField(null=True, blank=True)
    document_object = GenericForeignKey('content_type', 'object_id')

    template_name = models.CharField(_("اسم القالب"), max_length=100, blank=True, default="")
    language_code = models.CharField(_("لغة القالب"), max_length=10, default='ar')
    pricing_category = models.CharField(_("فئة التسعير"), max_length=30, choices=CATEGORY_CHOICES, default='UTILITY')

    # قيد الـ Idempotency الصارم لمنع تكرار أي رسالة في الداتابيز
    message_id = models.CharField(_("معرف الرسالة (wamid)"), max_length=150, blank=True, null=True, unique=True, db_index=True)
    event_idempotency_key = models.CharField(_("مفتاح منع تكرار الحدث"), max_length=150, blank=True, null=True, unique=True, db_index=True)
    status = models.CharField(_("حالة الرسالة"), max_length=20, choices=STATUS_CHOICES, default='PENDING', db_index=True)

    has_media = models.BooleanField(_("يحتوي على مرفق PDF"), default=False)
    media_id = models.CharField(_("معرف الوسائط (Media ID)"), max_length=150, blank=True, null=True)

    error_code = models.CharField(_("كود الخطأ"), max_length=50, blank=True, null=True)
    error_message = models.TextField(_("تفاصيل الخطأ"), blank=True, null=True)

    is_automatic = models.BooleanField(_("إرسال تلقائي"), default=False)
    retry_count = models.PositiveIntegerField(_("عدد محاولات الإرسال"), default=0)

    # التوثيق الزمني المنفصل للإثبات القانوني والضريبي
    delivered_at = models.DateTimeField(_("توقيت التسليم للهاتف"), null=True, blank=True)
    read_at = models.DateTimeField(_("توقيت فتح وقراءة العميل 👁️"), null=True, blank=True)
    document_reference_text = models.CharField(_("مرجع المستند النصي الدائم"), max_length=255, blank=True, default="")

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_whatsapp_messages',
        verbose_name=_("المستخدم المنشئ")
    )
    assigned_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_whatsapp_messages',
        verbose_name=_("الموظف المسؤول / المستلم"),
        db_index=True
    )
    created_at = models.DateTimeField(_("تاريخ وتوقيت الإرسال"), auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(_("آخر تحديث"), auto_now=True)

    class Meta:
        verbose_name = _("سجل رسائل الواتساب")
        verbose_name_plural = _("سجلات رسائل الواتساب")
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['direction', '-created_at']),
            models.Index(fields=['content_type', 'object_id', 'status']),
            models.Index(fields=['recipient_phone', '-created_at']),
            models.Index(fields=['customer', '-created_at']),
            models.Index(fields=['supplier', '-created_at']),
            models.Index(fields=['status', '-created_at']),
            models.Index(fields=['assigned_user', '-created_at']),
        ]
        permissions = [
            ("can_send_whatsapp", _("يمكنه إرسال إشعارات ومستندات عبر الواتساب")),
        ]

    campaign = models.ForeignKey(
        'core.WhatsAppCampaign',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='message_logs',
        verbose_name=_("الحملة المرتبطة"),
        db_index=True
    )

    def __str__(self):
        label = self.template_name or self.get_message_type_display()
        return f"[{self.get_direction_display()}] {self.recipient_phone} ({label}) - {self.get_status_display()}"

    def update_status_safely(self, new_status: str, message_id: str = None, error_code: str = None, error_message: str = None):
        """تحديث آمن للحالة يمنع ارتداد الرسالة من READ إلى DELIVERED في حال وصول Webhooks متأخرة مع توثيق التوقيت القانوني"""
        current_rank = self.STATUS_RANK.get(self.status, 0)
        new_rank = self.STATUS_RANK.get(new_status, 0)

        update_fields = ['status', 'updated_at']
        if message_id:
            self.message_id = str(message_id)
            update_fields.append('message_id')

        # التحديث مسموح فقط للأمام أو في حال الفشل
        if new_rank >= current_rank or new_status in ('FAILED', 'SKIPPED'):
            self.status = new_status
            if error_code is not None:
                self.error_code = str(error_code)
                update_fields.append('error_code')
            if error_message is not None:
                self.error_message = str(error_message)
                update_fields.append('error_message')

            now = timezone.now()
            if new_status == 'DELIVERED' and not self.delivered_at:
                self.delivered_at = now
                update_fields.append('delivered_at')
            elif new_status == 'READ':
                if not self.delivered_at:
                    self.delivered_at = now
                    update_fields.append('delivered_at')
                if not self.read_at:
                    self.read_at = now
                    update_fields.append('read_at')

            self.save(update_fields=list(set(update_fields)))
        elif message_id:
            self.save(update_fields=['message_id', 'updated_at'])

    @property
    def safe_document_label(self) -> str:
        """عرض آمن للمستند يمنع انهيار الشاشة في حال حذف المستند الأصل"""
        try:
            if self.document_object:
                if hasattr(self.document_object, 'number'):
                    return f"{self.document_object._meta.verbose_name} #{self.document_object.number}"
                return str(self.document_object)
        except Exception:
            pass
        if self.content_type and self.object_id:
            return f"{self.content_type.name} #{self.object_id} (محذوف أو غير متوفر)"
        return "مستند غير محدد"


# ==================== نماذج الحملات وخنق التدفق (Phase 5 Campaigns) ====================

class WhatsAppCampaign(models.Model):
    """
    نموذج الحملات عبر الواتساب (WhatsApp Campaigns)
    يدعم إرسال كشوف الحسابات الجماعية، وإشعارات التحصيل، مع خنق التدفق Throttling ودرع حماية الجودة
    """
    STATUS_CHOICES = [
        ('DRAFT', _('مسودة')),
        ('SCHEDULED', _('مجدولة')),
        ('RUNNING', _('قيد الإرسال والتنفيذ 🚀')),
        ('COMPLETED', _('مكتملة بنجاح ✅')),
        ('PAUSED', _('متوقفة مؤقتاً ⏸️')),
        ('FROZEN_QUALITY', _('مجمدة لحماية جودة الرقم 🛡️')),
        ('FAILED', _('فشلت ❌')),
    ]

    CAMPAIGN_TYPE_CHOICES = [
        ('STATEMENT', _('كشوف حسابات دورية (Statement of Account)')),
        ('COLLECTION_REMINDER', _('تذكير مالي ومطالبات تحصيل')),
        ('PROMOTIONAL', _('حملة ترويجية وإعلانية (Marketing)')),
        ('SERVICE_ANNOUNCEMENT', _('إعلان خدمي عام (Utility/Service)')),
    ]

    AUDIENCE_TYPE_CHOICES = [
        ('ALL_CUSTOMERS', _('جميع العملاء النشطين')),
        ('CUSTOMERS_WITH_BALANCE', _('العملاء ذوو الأرصدة المدينة (> 0)')),
        ('CUSTOMER_TIER', _('شريحة عملاء محددة')),
        ('ALL_SUPPLIERS', _('جميع الموردين')),
        ('CUSTOM_LIST', _('قائمة مخصصة')),
    ]

    name = models.CharField(_("اسم الحملة"), max_length=200)
    campaign_type = models.CharField(_("نوع الحملة"), max_length=30, choices=CAMPAIGN_TYPE_CHOICES, default='STATEMENT')
    audience_type = models.CharField(_("الجمهور المستهدف"), max_length=30, choices=AUDIENCE_TYPE_CHOICES, default='CUSTOMERS_WITH_BALANCE')
    
    account = models.ForeignKey(
        'core.WhatsAppAccount',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='campaigns',
        verbose_name=_("حساب الواتساب المرسل")
    )
    
    template_name = models.CharField(_("اسم القالب المعتمد"), max_length=100, default="order_status_ar")
    language_code = models.CharField(_("لغة القالب"), max_length=10, default="ar")
    custom_message = models.TextField(_("نص مخصص إضافي"), blank=True, default="")
    
    customer_tier = models.ForeignKey(
        'customer.CustomerTier',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='whatsapp_campaigns',
        verbose_name=_("شريحة العملاء")
    )

    status = models.CharField(_("حالة الحملة"), max_length=30, choices=STATUS_CHOICES, default='DRAFT', db_index=True)
    
    # مقاييس وإحصائيات الحملة
    total_recipients = models.PositiveIntegerField(_("إجمالي المستلمين"), default=0)
    sent_count = models.PositiveIntegerField(_("تم الإرسال لـ Meta"), default=0)
    delivered_count = models.PositiveIntegerField(_("تم التسليم للهواتف"), default=0)
    read_count = models.PositiveIntegerField(_("تمت القراءة 👁️"), default=0)
    failed_count = models.PositiveIntegerField(_("فشل الإرسال"), default=0)
    skipped_count = models.PositiveIntegerField(_("تم التخطي (Opt-Out / أرضي)"), default=0)
    
    throttle_rate = models.PositiveIntegerField(_("معدل التدفق (رسالة/ثانية)"), default=15, help_text=_("الحد الأقصى للرسائل في الثانية لحماية مؤشر جودة الرقم"))
    
    scheduled_at = models.DateTimeField(_("موعد الإرسال المجدول"), null=True, blank=True)
    started_at = models.DateTimeField(_("تاريخ بدء التنفيذ"), null=True, blank=True)
    completed_at = models.DateTimeField(_("تاريخ اكتمال الحملة"), null=True, blank=True)
    
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_whatsapp_campaigns',
        verbose_name=_("المستخدم المنشئ")
    )
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)
    updated_at = models.DateTimeField(_("آخر تحديث"), auto_now=True)

    class Meta:
        verbose_name = _("حملة واتساب جماعية")
        verbose_name_plural = _("حملات واتساب الجماعية")
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.name} ({self.get_status_display()})"

    @property
    def progress_percentage(self) -> int:
        if self.total_recipients == 0:
            return 0
        processed = self.sent_count + self.failed_count + self.skipped_count
        return min(100, int((processed / self.total_recipients) * 100))


class WhatsAppCampaignRecipient(models.Model):
    """
    سجل مستلمي الحملة الفرديين
    """
    STATUS_CHOICES = [
        ('PENDING', _('قيد الانتظار')),
        ('SENT', _('تم الإرسال لـ Meta')),
        ('DELIVERED', _('تم التسليم للهاتف')),
        ('READ', _('تمت القراءة 👁️')),
        ('FAILED', _('فشل الإرسال')),
        ('SKIPPED', _('تم التخطي (Opt-Out / أرضي)')),
    ]

    campaign = models.ForeignKey(
        WhatsAppCampaign,
        on_delete=models.CASCADE,
        related_name='recipients',
        verbose_name=_("الحملة")
    )
    customer = models.ForeignKey(
        'customer.Customer',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='campaign_recipients',
        verbose_name=_("العميل")
    )
    supplier = models.ForeignKey(
        'supplier.Supplier',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='campaign_recipients',
        verbose_name=_("المورد")
    )
    recipient_phone = models.CharField(_("رقم الهاتف"), max_length=30, db_index=True)
    recipient_name = models.CharField(_("اسم المستلم"), max_length=150, blank=True, default="")
    
    status = models.CharField(_("حالة الإرسال"), max_length=20, choices=STATUS_CHOICES, default='PENDING', db_index=True)
    error_message = models.TextField(_("رسالة الخطأ إن وجدت"), blank=True, default="")
    
    message_log = models.ForeignKey(
        'core.WhatsAppMessageLog',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='campaign_recipient_entry',
        verbose_name=_("سجل الرسالة المرتبط")
    )
    sent_at = models.DateTimeField(_("تاريخ الإرسال"), null=True, blank=True)

    class Meta:
        verbose_name = _("مستلم في حملة واتساب")
        verbose_name_plural = _("مستلمو حملات واتساب")
        ordering = ['id']
        unique_together = ('campaign', 'recipient_phone')


