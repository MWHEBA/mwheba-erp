"""
Context Processors موحدة ومحسّنة للأداء
تستخدم Cache لتقليل استعلامات قاعدة البيانات
"""
import logging
from datetime import timedelta
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)


def global_settings(request):
    """
    إضافة إعدادات عامة للقوالب مع Cache
    ✅ تحسين: استخدام cache بدلاً من query في كل طلب
    """
    cache_key = 'global_settings_dict_v2'
    settings_dict = cache.get(cache_key)

    if settings_dict is None:
        try:
            from core.models import SystemSetting

            all_settings = SystemSetting.objects.filter(is_active=True).values(
                'key', 'value', 'data_type'
            )

            settings_dict = {}
            for setting in all_settings:
                key = setting['key']
                value = setting['value']
                data_type = setting['data_type']

                if data_type == "boolean":
                    value = value.lower() in ["true", "1", "yes", "نعم"]
                elif data_type == "integer":
                    try:
                        value = int(value)
                    except ValueError:
                        value = 0
                elif data_type == "float":
                    try:
                        value = float(value)
                    except ValueError:
                        value = 0.0
                elif data_type == "json":
                    try:
                        import json
                        value = json.loads(value)
                    except Exception:
                        value = {}

                settings_dict[key] = value

            # الربط بالجاهزية التشغيلية الحقيقية الكاملة لمنظومة WhatsApp
            try:
                from core.services.whatsapp_service import WhatsAppService
                settings_dict['whatsapp_enabled'] = WhatsAppService.is_enabled()
            except Exception:
                settings_dict['whatsapp_enabled'] = False

            cache.set(cache_key, settings_dict, 15)

        except Exception as e:
            logger.error(f"Error loading global settings: {e}")
            settings_dict = {}

    DEFAULT_SETTINGS = {
        'invoice_product_code_display': 'none',
        'sale_invoice_item_types': 'both',
        'site_name': 'موهبة ERP',
        'enable_thermal_printing': False,
        'enable_company_stamp': True,
        'enable_tax': False,
        'default_tax_rate': 14.0,
        'color_primary': '#04578d',
        'color_primary_dark': '#033d64',
        'color_primary_light': '#e6f0fa',
        'color_primary_hover': '#0462a0',
        'show_foreign_currency_exchange_rate': False,
    }
    for def_key, def_val in DEFAULT_SETTINGS.items():
        if def_key not in settings_dict or settings_dict[def_key] is None or settings_dict[def_key] == '':
            settings_dict[def_key] = def_val

    maintenance_value = settings_dict.get("maintenance_mode", False)
    if isinstance(maintenance_value, str):
        maintenance_value = maintenance_value.lower() in ["true", "1", "yes", "نعم"]

    thermal_value = settings_dict.get("enable_thermal_printing", False)
    if isinstance(thermal_value, str):
        thermal_value = thermal_value.lower() in ["true", "1", "yes", "نعم"]
    settings_dict["enable_thermal_printing"] = thermal_value

    stamp_value = settings_dict.get("enable_company_stamp", True)
    if isinstance(stamp_value, str):
        stamp_value = stamp_value.lower() in ["true", "1", "yes", "نعم"]
    settings_dict["enable_company_stamp"] = stamp_value

    enable_tax_value = settings_dict.get("enable_tax", True)
    if isinstance(enable_tax_value, str):
        enable_tax_value = enable_tax_value.lower() in ["true", "1", "yes", "نعم"]
    settings_dict["enable_tax"] = enable_tax_value

    fc_rate_value = settings_dict.get("show_foreign_currency_exchange_rate", False)
    if isinstance(fc_rate_value, str):
        fc_rate_value = fc_rate_value.lower() in ["true", "1", "yes", "نعم"]
    settings_dict["show_foreign_currency_exchange_rate"] = fc_rate_value

    try:
        settings_dict["default_tax_rate"] = float(settings_dict.get("default_tax_rate", 14.0))
    except (ValueError, TypeError):
        settings_dict["default_tax_rate"] = 14.0

    pending_approvals_count = 0
    if getattr(request, 'user', None) and request.user.is_authenticated:
        if (
            request.user.is_superuser or
            request.user.has_perm('governance.approve_workflow') or
            request.user.has_perm('financial.approve_workflow')
        ):
            try:
                from financial.models.approval import EnterpriseApprovalRequest
                pending_approvals_count = EnterpriseApprovalRequest.objects.filter(status="PENDING").count()
            except Exception:
                pending_approvals_count = 0

    cache_key_modules = 'enabled_modules_dict_v1'
    enabled_modules = cache.get(cache_key_modules)
    if enabled_modules is None:
        try:
            from core.models import SystemModule
            enabled_modules = {
                m.code: m.is_enabled
                for m in SystemModule.objects.all()
            }
            cache.set(cache_key_modules, enabled_modules, 300)
        except Exception as e:
            logger.error(f"Error loading enabled modules: {e}")
            enabled_modules = {}

    return {
        "settings": settings_dict,
        "SITE_NAME": settings_dict.get("site_name", "موهبة ERP"),
        "maintenance_mode": maintenance_value,
        "pending_approvals_count": pending_approvals_count,
        "enabled_modules": enabled_modules,
    }


def user_permissions(request):
    """
    إضافة بيانات المستخدم وصلاحيات سرية الأسعار وهوامش الربح للقوالب بحساب لمرة واحدة لكل طلب
    """
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        empty_flags = {
            "can_view_selling_price": False,
            "can_view_profit_margin": False,
            "can_view_work_order_commercials": False,
            "can_view_operational_costs": False,
        }
        return {
            **empty_flags,
            "user_permissions": empty_flags,
        }

    can_view_selling_price = getattr(user, 'can_view_selling_price', True)
    can_view_profit_margin = getattr(user, 'can_view_profit_margin', True)
    can_view_work_order_commercials = getattr(user, 'can_view_work_order_commercials', True)
    can_view_operational_costs = getattr(user, 'can_view_operational_costs', True)

    perms_dict = {
        "can_view_selling_price": can_view_selling_price,
        "can_view_profit_margin": can_view_profit_margin,
        "can_view_work_order_commercials": can_view_work_order_commercials,
        "can_view_operational_costs": can_view_operational_costs,
    }

    return {
        **perms_dict,
        "user_permissions": perms_dict,
    }


def payment_accounts(request):
    """
    إضافة حسابات الدفع (الخزينة/البنك/العهد) المصنفة للقوالب مع User-Scoped Cache
    ✅ حماية الأداء للزوار وفصل صلاحيات الإيداع والصرف للمستخدم المسجل
    """
    if hasattr(request, "user") and not request.user.is_authenticated:
        return {
            "payment_accounts": [],
            "cash_payment_accounts": [],
            "cash_deposit_accounts": [],
            "cash_disbursement_accounts": [],
            "bank_payment_accounts": [],
            "bank_deposit_accounts": [],
            "bank_disbursement_accounts": [],
            "custody_payment_accounts": [],
            "default_payment_account": None,
            "default_bank_account": None,
        }

    user = getattr(request, "user", None)
    user_id = user.id if (user and user.is_authenticated) else "raw_request"

    from financial.services.treasury_security_service import TreasurySecurityService
    cache_key = TreasurySecurityService.get_cache_key(user_id)
    cached_data = cache.get(cache_key)

    if cached_data is None:
        try:
            from financial.services.account_helper import AccountHelperService

            # جلب الحسابات المصرح بها للمستخدم بحسب نوع العملية
            deposit_cash_qs = AccountHelperService.get_cash_accounts(user=user, action="deposit").select_related("currency")
            disburse_cash_qs = AccountHelperService.get_cash_accounts(user=user, action="disburse").select_related("currency")
            all_cash_qs = AccountHelperService.get_cash_accounts(user=user, action="any").select_related("currency")

            deposit_bank_qs = AccountHelperService.get_bank_accounts(user=user, action="deposit").select_related("currency")
            disburse_bank_qs = AccountHelperService.get_bank_accounts(user=user, action="disburse").select_related("currency")
            all_bank_qs = AccountHelperService.get_bank_accounts(user=user, action="any").select_related("currency")

            custody_qs = AccountHelperService.get_custody_accounts(user=user).select_related("currency")

            def _serialize_acc(acc):
                curr_code = "EGP"
                curr_symbol = "ج.م"
                curr_rate = "1.000000"
                is_func = "1"
                if getattr(acc, "currency", None):
                    curr = acc.currency
                    curr_code = curr.code or "EGP"
                    curr_symbol = getattr(curr, "symbol", None) or curr_code
                    curr_rate = str(getattr(curr, "current_rate", "1.000000") or "1.000000")
                    is_func = "1" if getattr(curr, "is_functional", False) else "0"
                return {
                    "id": acc.id,
                    "code": acc.code,
                    "name": acc.name,
                    "currency_code": curr_code,
                    "currency_symbol": curr_symbol,
                    "currency_rate": curr_rate,
                    "currency_is_functional": is_func,
                    "is_cash_account": getattr(acc, "is_cash_account", False),
                    "is_bank_account": getattr(acc, "is_bank_account", False),
                }

            deposit_cash_data = [_serialize_acc(a) for a in deposit_cash_qs]
            disburse_cash_data = [_serialize_acc(a) for a in disburse_cash_qs]
            all_cash_data = [_serialize_acc(a) for a in all_cash_qs]

            deposit_bank_data = [_serialize_acc(a) for a in deposit_bank_qs]
            disburse_bank_data = [_serialize_acc(a) for a in disburse_bank_qs]
            all_bank_data = [_serialize_acc(a) for a in all_bank_qs]

            custody_data = [_serialize_acc(a) for a in custody_qs]

            all_accounts_data = all_cash_data + all_bank_data

            # الحساب الافتراضي للنقدية والبنك
            def_cash_obj = AccountHelperService.get_default_cash_account(user=user, action="deposit")
            default_account_data = _serialize_acc(def_cash_obj) if def_cash_obj else (deposit_cash_data[0] if deposit_cash_data else None)

            default_bank_data = deposit_bank_data[0] if deposit_bank_data else (all_bank_data[0] if all_bank_data else None)

            cached_data = {
                "accounts": all_accounts_data,
                "cash_accounts": all_cash_data,
                "cash_deposit_accounts": deposit_cash_data,
                "cash_disbursement_accounts": disburse_cash_data,
                "bank_accounts": all_bank_data,
                "bank_deposit_accounts": deposit_bank_data,
                "bank_disbursement_accounts": disburse_bank_data,
                "custody_accounts": custody_data,
                "default": default_account_data,
                "default_bank": default_bank_data,
            }

            cache.set(cache_key, cached_data, TreasurySecurityService.CACHE_TIMEOUT)

        except Exception as e:
            logger.debug(f"Payment accounts context processor error: {e}")
            cached_data = {
                "accounts": [],
                "cash_accounts": [],
                "cash_deposit_accounts": [],
                "cash_disbursement_accounts": [],
                "bank_accounts": [],
                "bank_deposit_accounts": [],
                "bank_disbursement_accounts": [],
                "custody_accounts": [],
                "default": None,
                "default_bank": None,
            }

    return {
        "payment_accounts": cached_data["accounts"],
        "cash_payment_accounts": cached_data.get("cash_accounts", []),
        "cash_deposit_accounts": cached_data.get("cash_deposit_accounts", []),
        "cash_disbursement_accounts": cached_data.get("cash_disbursement_accounts", []),
        "bank_payment_accounts": cached_data.get("bank_accounts", []),
        "bank_deposit_accounts": cached_data.get("bank_deposit_accounts", []),
        "bank_disbursement_accounts": cached_data.get("bank_disbursement_accounts", []),
        "custody_payment_accounts": cached_data.get("custody_accounts", []),
        "default_payment_account": cached_data["default"],
        "default_bank_account": cached_data.get("default_bank"),
    }


def enabled_modules(request):
    """
    إضافة التطبيقات المفعلة للقوالب مع Cache
    ✅ تحسين: cache لمدة 5 دقائق
    """
    cache_key = 'enabled_modules_dict_v2'
    enabled_modules_dict = cache.get(cache_key)

    if enabled_modules_dict is None:
        try:
            from core.models import SystemModule

            modules = SystemModule.objects.filter(is_enabled=True).values(
                'code', 'name_ar', 'icon', 'menu_id', 'url_namespace'
            )
            enabled_modules_dict = {m['code']: m for m in modules}

            cache.set(cache_key, enabled_modules_dict, 300)

        except Exception as e:
            logger.error(f"Error loading enabled modules: {e}")
            enabled_modules_dict = {}

    return {
        'enabled_modules': enabled_modules_dict,
        'is_module_enabled': lambda code: code in enabled_modules_dict
    }


def notifications(request):
    """
    إضافة الإشعارات للمستخدم الحالي
    """
    from core.models import Notification

    if not request.user.is_authenticated:
        return {"notifications": [], "header_notifications": [], "unread_notifications_count": 0}

    try:
        base_qs = Notification.objects.filter(user=request.user).order_by("-created_at", "-id")
        unread_count = base_qs.filter(is_read=False).count()
        unread_list = list(base_qs.filter(is_read=False)[:10])
        read_list = list(base_qs.filter(is_read=True)[:5])
        user_notifications = unread_list + read_list

    except Exception as e:
        logger.error(f"Error loading notifications: {e}")
        user_notifications = []
        unread_count = 0

    return {
        "notifications": user_notifications,
        "header_notifications": user_notifications,
        "unread_notifications_count": unread_count,
    }
