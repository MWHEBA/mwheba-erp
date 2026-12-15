# financial/views/account_views.py
# عروض دليل الحسابات وإدارة الحسابات وأنواع الحسابات

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required, permission_required
from users.decorators import require_permission
from django.contrib import messages
from django.urls import reverse
from django.core.paginator import Paginator
from django.db.models import Q, Sum, Count, Avg
from django.db import transaction
from django.http import JsonResponse, Http404
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST
from django.core.exceptions import ValidationError
from datetime import date, datetime, timedelta
from decimal import Decimal
from django.db import models
import json

# استيراد النماذج والخدمات الجديدة
from ..forms.expense_forms import ExpenseForm, ExpenseEditForm, ExpenseFilterForm
from ..forms.income_forms import IncomeForm, IncomeEditForm, IncomeFilterForm
from ..services.expense_income_service import ExpenseIncomeService
from ..services.account_helper import AccountHelperService
from ..services.role_registry import AccountRoleRegistry
from ..services.exchange_rate_service import ExchangeRateService

# استيراد النماذج الأساسية (موجودة بالتأكيد)
from ..models import (
    AccountType,
    ChartOfAccounts,
    AccountingPeriod,
    JournalEntry,
    JournalEntryLine,
)

# استيراد النماذج الاختيارية
try:
    from ..models import (
        AccountGroup,
        JournalEntryTemplate,
        JournalEntryTemplateLine,
        BalanceSnapshot,
        AccountBalanceCache,
        BalanceAuditLog,
        PaymentSyncOperation,
        PaymentSyncLog,
    )
except ImportError:
    # في حالة عدم توفر بعض النماذج الاختيارية
    AccountGroup = None
    JournalEntryTemplate = None
    JournalEntryTemplateLine = None
    BalanceSnapshot = None
    AccountBalanceCache = None
    BalanceAuditLog = None
    PaymentSyncOperation = None
    PaymentSyncLog = None

# استيراد النماذج القديمة للتوافق (اختيارية)
try:
    from ..models import Transaction, Account, TransactionLine, TransactionForm
except ImportError:
    # في حالة عدم توفر النماذج القديمة، إنشاء نماذج وهمية
    class Transaction:
        objects = type(
            "MockManager",
            (),
            {
                "filter": lambda *args, **kwargs: type(
                    "MockQuerySet",
                    (),
                    {
                        "order_by": lambda *args: [],
                        "aggregate": lambda *args: {"amount__sum": 0, "total": 0},
                        "count": lambda: 0,
                        "exists": lambda: False,
                    },
                )(),
                "create": lambda *args, **kwargs: None,
                "all": lambda: type(
                    "MockQuerySet", (), {"order_by": lambda *args: []}
                )(),
            },
        )()

    Account = ChartOfAccounts  # استخدام النموذج الجديد
    TransactionLine = JournalEntryLine
    TransactionForm = None


# ============== الدوال المساعدة الأساسية ==============


def get_cash_and_bank_accounts():
    """الحصول على الحسابات النقدية والبنكية من النظام الجديد"""
    try:
        return (
            ChartOfAccounts.objects.filter(is_active=True, is_leaf=True)
            .filter(
                Q(is_cash_account=True)
                | Q(is_bank_account=True)
                | Q(account_type__name__icontains="نقدي")
                | Q(account_type__name__icontains="بنك")
                | Q(account_type__name__icontains="صندوق")
            )
            .order_by("code")
        )
    except Exception:
        return ChartOfAccounts.objects.none()


def get_all_active_accounts():
    """الحصول على جميع الحسابات النشطة من النظام الجديد"""
    try:
        return ChartOfAccounts.objects.filter(is_active=True, is_leaf=True).order_by(
            "code"
        )
    except Exception:
        return ChartOfAccounts.objects.none()


def get_accounts_by_category(category):
    """الحصول على الحسابات حسب التصنيف من النظام الجديد"""
    try:
        return ChartOfAccounts.objects.filter(
            is_active=True, is_leaf=True, account_type__category=category
        ).order_by("code")
    except Exception:
        return ChartOfAccounts.objects.none()


def get_bank_accounts():
    """الحصول على الحسابات البنكية فقط"""
    try:
        return ChartOfAccounts.objects.filter(
            is_active=True, is_leaf=True, is_bank_account=True
        ).order_by("code")
    except Exception:
        return ChartOfAccounts.objects.none()


def get_next_available_code(account_type_id=None, parent_id=None):
    """
    الحصول على أول كود متاح بناءً على الحساب الأب ونوع الحساب بما يوافق الهيكل المحاسبي للنظام
    
    Args:
        account_type_id: معرف نوع الحساب
        parent_id: معرف الحساب الأب
    
    Returns:
        str: الكود المقترح
    """
    if not ChartOfAccounts:
        return "11000"
    
    existing_codes = set(ChartOfAccounts.objects.values_list("code", flat=True))
    
    # إذا كان هناك حساب أب، نقترح كود بناءً عليه
    if parent_id:
        try:
            parent = ChartOfAccounts.objects.get(id=parent_id)
            p_code = str(parent.code).strip()
            
            # 1. إذا كان الأب من 3 أرقام (مثل 111, 112, 113, 121, 122, 211, 312)
            if len(p_code) == 3:
                for i in range(1, 10):
                    candidate = f"{p_code}{i}0"
                    if candidate not in existing_codes:
                        return candidate
                for i in range(1, 100):
                    candidate = f"{p_code}{i:02d}"
                    if candidate not in existing_codes:
                        return candidate

            # 2. إذا كان الأب من رقمين (مثل 11, 12, 21, 22, 31, 41, 42, 43, 51, 52, 54)
            elif len(p_code) == 2:
                for i in range(1, 100):
                    candidate = f"{p_code}{i:02d}0"
                    if candidate not in existing_codes:
                        return candidate

            # 3. إذا كان الأب من 5 أرقام أو أكثر (حساب رقابي فرعي مثل العملاء 11210، الموردين 21110)
            elif len(p_code) >= 5:
                prefix = p_code[:4]
                for i in range(1, 10000):
                    candidate = f"{prefix}{i:04d}"
                    if candidate not in existing_codes:
                        return candidate

            # 4. أي طول آخر
            else:
                for i in range(1, 100):
                    candidate = f"{p_code}{i:02d}"
                    if candidate not in existing_codes:
                        return candidate
        except ChartOfAccounts.DoesNotExist:
            pass
    
    # إذا كان هناك نوع حساب، نقترح كود بناءً على التصنيف
    if account_type_id and AccountType:
        try:
            account_type = AccountType.objects.get(id=account_type_id)
            prefix_map = {
                "asset": "11",
                "liability": "21",
                "equity": "31",
                "revenue": "41",
                "expense": "51",
            }
            pref = prefix_map.get(account_type.category, "11")
            for i in range(10, 100):
                cand = f"{pref}{i}0"
                if cand not in existing_codes:
                    return cand
        except AccountType.DoesNotExist:
            pass
    
    # الكود الافتراضي
    return "11450"


@login_required
@require_http_methods(["GET"])
def suggest_account_code(request):
    """
    API endpoint للحصول على كود مقترح للحساب
    """
    account_type_id = request.GET.get("account_type_id")
    parent_id = request.GET.get("parent_id")
    
    # تحويل القيم إلى integers أو None
    try:
        account_type_id = int(account_type_id) if account_type_id else None
    except (ValueError, TypeError):
        account_type_id = None
    
    try:
        parent_id = int(parent_id) if parent_id else None
    except (ValueError, TypeError):
        parent_id = None
    
    suggested_code = get_next_available_code(account_type_id, parent_id)
    
    return JsonResponse({
        "success": True,
        "suggested_code": suggested_code
    })


@login_required
@require_http_methods(["GET"])
def get_parent_accounts_by_type(request):
    """
    API endpoint للحصول على الحسابات الأب المتاحة حسب نوع الحساب
    """
    account_type_id = request.GET.get("account_type_id")
    
    if not account_type_id:
        return JsonResponse({
            "success": False,
            "error": "account_type_id is required"
        }, status=400)
    
    try:
        account_type = AccountType.objects.get(id=account_type_id)
        
        # جلب الحسابات من نفس التصنيف وليست حسابات نهائية
        parent_accounts = ChartOfAccounts.objects.filter(
            account_type__category=account_type.category,
            is_leaf=False,
            is_active=True
        ).select_related('account_type').order_by('code')
        
        accounts_data = [
            {
                "id": account.id,
                "code": account.code,
                "name": account.name,
                "display": f"{account.code} - {account.name}"
            }
            for account in parent_accounts
        ]
        
        return JsonResponse({
            "success": True,
            "accounts": accounts_data
        })
        
    except AccountType.DoesNotExist:
        return JsonResponse({
            "success": False,
            "error": "Account type not found"
        }, status=404)
    except Exception as e:
        return JsonResponse({
            "success": False,
            "error": str(e)
        }, status=500)


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def quick_add_cash_bank_account(request):
    """
    API endpoint لإضافة خزنة، حساب بنكي، أو صندوق عهدة بشكل سريع ومحوكم
    مع دعم العملات المتعددة، السحب على المكشوف، القيد الافتتاحي عبر AccountingGateway،
    والإسناد التلقائي للصلاحيات وسجل تاريخ العهدة.
    """
    # 1. التحقق الصارم من الصلاحية الأمنية (Zero-Trust RBAC)
    if not (request.user.is_superuser or getattr(request.user, "is_admin", False) or getattr(request.user, "is_financial_manager", False) or request.user.has_perm("financial.add_chartofaccounts")):
        return JsonResponse({
            "success": False,
            "error": "غير مصرح لك بإضافة خزن أو حسابات بنكية أو عهد جديدة."
        }, status=403)

    try:
        from decimal import Decimal
        from datetime import datetime
        from django.core.exceptions import ValidationError
        from django.db.models import Q
        from financial.models.currency import Currency
        from financial.models import AccountingPeriod
        from financial.services.exchange_rate_service import ExchangeRateService
        from financial.services.subledger_account_service import SubledgerAccountService
        from financial.services.role_registry import AccountRoleRegistry
        from financial.services.treasury_security_service import TreasurySecurityService
        from financial.models.treasury_access import UserTreasuryAccess
        from financial.models.custody_history import CustodyAssignmentHistory
        from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData
        from hr.models.employee import Employee
        from hr.models.work_location import WorkLocation

        # قراءة نوع الحساب بمرونة (لدعم كلا المسميين account_category أو account_type)
        account_type = request.POST.get("account_category") or request.POST.get("account_type")
        if not account_type:
            account_type = "cash"
        account_type = str(account_type).strip().lower()

        name = request.POST.get("name", "").strip()
        opening_balance_raw = request.POST.get("opening_balance", "0")
        opening_balance_date_str = request.POST.get("opening_balance_date")
        description = request.POST.get("description", "").strip()
        currency_id = request.POST.get("currency_id")
        custom_exchange_rate = request.POST.get("exchange_rate")

        work_location_id = request.POST.get("work_location_id") or request.POST.get("work_location")
        minimum_balance_raw = request.POST.get("minimum_balance")
        max_holding_limit_raw = request.POST.get("max_holding_limit")
        employee_id = request.POST.get("employee_id") or request.POST.get("assigned_employee_id")
        custody_type_val = request.POST.get("custody_type", "permanent")
        card_masked_number = request.POST.get("card_masked_number", "").strip()
        bank_name = request.POST.get("bank_name", "").strip()
        account_number = request.POST.get("account_number", "").strip()
        iban = request.POST.get("iban", "").strip()
        swift_code = request.POST.get("swift_code", "").strip()

        if account_type not in ["cash", "bank", "custody"]:
            return JsonResponse({"success": False, "error": "نوع الحساب مطلوب ويجب أن يكون: خزنة، بنك، أو عهدة."}, status=400)
        if not name:
            return JsonResponse({"success": False, "error": "اسم الحساب / الخزينة مطلوب."}, status=400)

        # التحقق من تاريخ الرصيد الافتتاحي
        if opening_balance_date_str:
            try:
                op_date = datetime.strptime(opening_balance_date_str, "%Y-%m-%d").date()
            except ValueError:
                op_date = timezone.localdate()
        else:
            op_date = timezone.localdate()

        try:
            op_balance = Decimal(str(opening_balance_raw)) if opening_balance_raw else Decimal("0.00")
        except (ValueError, TypeError):
            op_balance = Decimal("0.00")

        # منع الرصيد الافتتاحي السالب للعهد النقدية
        if account_type == "custody" and op_balance < Decimal("0.00"):
            return JsonResponse({
                "success": False,
                "error": "لا يمكن إنشاء صندوق أو بطاقة عهدة برصيد افتتاحي سالب."
            }, status=400)

        # التحقق من إيجابية سعر الصرف المخصص في حال إدخاله
        if custom_exchange_rate is not None and str(custom_exchange_rate).strip() != "":
            try:
                parsed_rate = Decimal(str(custom_exchange_rate))
                if parsed_rate <= Decimal("0.00"):
                    return JsonResponse({
                        "success": False,
                        "error": "سعر الصرف يجب أن يكون أكبر من الصفر."
                    }, status=400)
            except (ValueError, TypeError):
                return JsonResponse({
                    "success": False,
                    "error": "سعر الصرف المحدد غير صالح."
                }, status=400)

        # التحقق من سريان الفترة المحاسبية في حال وجود رصيد افتتاحي
        if op_balance != Decimal("0.00"):
            open_period = AccountingPeriod.objects.filter(
                start_date__lte=op_date,
                end_date__gte=op_date,
                status="open"
            ).first()
            if not open_period:
                return JsonResponse({
                    "success": False,
                    "error": f"التاريخ المحدد للرصيد الافتتاحي ({op_date}) لا يقع ضمن أي فترة محاسبية مفتوحة حالياً."
                }, status=400)

        # مطابقة العملة
        currency_obj = None
        if currency_id:
            try:
                currency_obj = Currency.objects.get(pk=currency_id)
            except Currency.DoesNotExist:
                pass
        if not currency_obj:
            currency_obj = ExchangeRateService.get_functional_currency()

        func_curr = ExchangeRateService.get_functional_currency()
        base_code = func_curr.code if func_curr else "EGP"
        is_foreign = bool(currency_obj and currency_obj.code != base_code)

        # تحديد الحساب الأب الرقابي المناسب
        parent_account = None
        if account_type == "cash":
            parent_account = ChartOfAccounts.objects.filter(code="11120", is_active=True).first()
            if not parent_account:
                parent_account = AccountRoleRegistry.get_account("CASH_CONTROL_ACCOUNT")
        elif account_type == "custody":
            # العهد النقدية تتفرع تحت 11130 (العهد النقدية) مع مسار fallback آمن
            parent_account = ChartOfAccounts.objects.filter(code="11130", is_active=True).first()
            if not parent_account:
                parent_account = ChartOfAccounts.objects.filter(Q(code="11180") | Q(code__startswith="1113"), is_active=True).first()
        else:  # bank
            if is_foreign:
                parent_account = ChartOfAccounts.objects.filter(code="11170", is_active=True).first()
            else:
                parent_account = ChartOfAccounts.objects.filter(code="11160", is_active=True).first()
            if not parent_account:
                parent_account = AccountRoleRegistry.get_account("BANK_CONTROL_ACCOUNT")

        if not parent_account:
            return JsonResponse({
                "success": False,
                "error": f"لم يتم العثور على الحساب الرقابي الرئيسي لـ {account_type} في دليل الحسابات."
            }, status=400)

        # تحديث حالة الحساب الأب ليكون غير نهائي لحماية الشجرة الهرمية
        if parent_account.is_leaf:
            parent_account.is_leaf = False
            parent_account.save(update_fields=['is_leaf'])

        # منع تكرار اسم الخزنة / الحساب البنكي / صندوق العهدة
        if account_type == "cash":
            if ChartOfAccounts.objects.filter(is_cash_account=True, name__iexact=name).exists():
                return JsonResponse({
                    "success": False,
                    "error": f"يوجد خزينة مسجلة مسبقاً بنفس الاسم '{name}'. يرجى اختيار اسم فريد للخزنة."
                }, status=400)
        elif account_type == "bank":
            if ChartOfAccounts.objects.filter(is_bank_account=True, name__iexact=name).exists():
                return JsonResponse({
                    "success": False,
                    "error": f"يوجد حساب بنكي مسجل مسبقاً بنفس الاسم '{name}'. يرجى اختيار اسم فريد للحساب البنكي."
                }, status=400)
        elif account_type == "custody":
            if ChartOfAccounts.objects.filter(is_custody_account=True, name__iexact=name).exists():
                return JsonResponse({
                    "success": False,
                    "error": f"يوجد صندوق عهدة مسجل مسبقاً بنفس الاسم '{name}'. يرجى اختيار اسم فريد لصندوق العهدة."
                }, status=400)

        # منع تكرار اسم الحساب تحت نفس الحساب الأب
        if ChartOfAccounts.objects.filter(parent=parent_account, name__iexact=name, is_active=True).exists():
            return JsonResponse({
                "success": False,
                "error": f"يوجد حساب آخر مسجل مسبقاً بنفس الاسم '{name}' تحت نفس التصنيف."
            }, status=400)

        # التحقق من عدم تكرار رقم الحساب البنكي لنفس البنك
        if account_type == "bank" and account_number:
            if ChartOfAccounts.objects.filter(is_bank_account=True, bank_name=bank_name, account_number=account_number, is_active=True).exists():
                return JsonResponse({
                    "success": False,
                    "error": f"يوجد حساب بنكي مسجل مسبقاً برقم الحساب '{account_number}' لدى '{bank_name}'."
                }, status=400)

        # التحقق من إلزامية اختيار الموظف للعهد النقدية
        assigned_emp_obj = None
        if account_type == "custody":
            if not employee_id:
                return JsonResponse({
                    "success": False,
                    "error": "يجب اختيار الموظف المسؤول عن صندوق أو بطاقة العهدة."
                }, status=400)
            try:
                assigned_emp_obj = Employee.objects.get(pk=employee_id)
            except Employee.DoesNotExist:
                return JsonResponse({
                    "success": False,
                    "error": "الموظف المختار غير موجود في قاعدة البيانات."
                }, status=400)

        # توليد كود الحساب الفرعي ذرياً
        suggested_code, parent_account = SubledgerAccountService._generate_next_sub_code(parent_account)

        min_balance = None
        if minimum_balance_raw:
            try:
                min_balance = Decimal(str(minimum_balance_raw))
            except (ValueError, TypeError):
                min_balance = None

        max_holding = None
        if max_holding_limit_raw:
            try:
                max_holding = Decimal(str(max_holding_limit_raw))
            except (ValueError, TypeError):
                max_holding = None

        # إنشاء سجل شجرة الحسابات
        account = ChartOfAccounts()
        account.code = suggested_code
        account.name = name
        account.account_type = parent_account.account_type
        account.parent = parent_account
        account.is_leaf = True
        account.is_active = True
        account.is_cash_account = (account_type in ["cash", "custody"])
        account.is_bank_account = (account_type == "bank")
        account.is_custody_account = (account_type == "custody")
        account.currency = currency_obj
        account.description = description
        account.created_by = request.user
        account.opening_balance = op_balance
        account.opening_balance_date = op_date
        account.minimum_balance = min_balance
        account.max_holding_limit = max_holding

        if work_location_id:
            try:
                account.work_location = WorkLocation.objects.get(pk=work_location_id)
            except WorkLocation.DoesNotExist:
                pass

        if account_type == "bank":
            account.bank_name = bank_name
            account.account_number = account_number
            account.iban = iban
            account.swift_code = swift_code
            account.is_reconcilable = True
        elif account_type == "custody":
            account.custody_type = custody_type_val if custody_type_val in ["permanent", "temporary", "card"] else "permanent"
            account.assigned_employee = assigned_emp_obj
            if card_masked_number:
                account.card_masked_number = card_masked_number

        account.save()

        # إذا كان حساب عهدة مسند لموظف، تسجيل السجل التاريخي
        if account_type == "custody" and account.assigned_employee:
            CustodyAssignmentHistory.objects.create(
                account=account,
                employee=account.assigned_employee,
                assigned_by=request.user,
                start_date=account.opening_balance_date,
                is_active=True,
                opening_balance_on_handover=op_balance,
                notes="إسناد تلقائي عند إنشاء حساب العهدة"
            )

        # الإسناد التلقائي للصلاحيات في UserTreasuryAccess قبل إنشاء القيد الافتتاحي
        UserTreasuryAccess.objects.get_or_create(
            user=request.user,
            treasury=account,
            defaults={
                'can_deposit': True,
                'can_disburse': True,
                'assigned_by': request.user,
                'notes': 'إسناد تلقائي عند إنشاء الحساب'
            }
        )

        if account_type == "custody" and account.assigned_employee:
            emp_user = getattr(account.assigned_employee, 'user', None)
            if emp_user and emp_user != request.user:
                UserTreasuryAccess.objects.get_or_create(
                    user=emp_user,
                    treasury=account,
                    defaults={
                        'can_deposit': True,
                        'can_disburse': True,
                        'employee': account.assigned_employee,
                        'assigned_by': request.user,
                        'notes': 'إسناد مسؤول صندوق العهدة'
                    }
                )

        # توليد القيد الافتتاحي المحوكم عبر AccountingGateway في حال وجود رصيد
        if op_balance != Decimal("0.00"):
            curr_code = account.currency_code
            if custom_exchange_rate:
                try:
                    rate = Decimal(str(custom_exchange_rate))
                except Exception:
                    rate = Decimal("1.000000")
            else:
                try:
                    rate = ExchangeRateService.get_rate(curr_code, base_code, date=account.opening_balance_date)
                except Exception:
                    rate = Decimal("1.000000")

            base_op_amount = (abs(op_balance) * rate).quantize(Decimal("0.01"))
            abs_foreign_amount = abs(op_balance)

            opening_equity_account = AccountRoleRegistry.get_account_by_role("OPENING_BALANCE_EQUITY")
            if not opening_equity_account:
                opening_equity_account = ChartOfAccounts.objects.filter(
                    code="31010", is_active=True
                ).first()
            if not opening_equity_account:
                opening_equity_account = ChartOfAccounts.objects.filter(
                    Q(code="30100") | Q(code="30000") | Q(code="31000") | Q(account_type__category="equity"),
                    is_active=True, is_leaf=True
                ).first()
            if not opening_equity_account:
                equity_type, _ = AccountType.objects.get_or_create(
                    code="TYPE_EQUITY",
                    defaults={"name": "حقوق الملكية", "category": "equity", "nature": "credit"}
                )
                opening_equity_account, _ = ChartOfAccounts.objects.get_or_create(
                    code="31010",
                    defaults={
                        "name": "الأرصدة الافتتاحية",
                        "account_type": equity_type,
                        "is_active": True,
                        "is_leaf": True
                    }
                )

            if opening_equity_account:
                lines_data = []
                if op_balance > Decimal("0.00"):
                    # رصيد افتتاحي موجب (مدين الحساب، دائن الأرصدة الافتتاحية)
                    lines_data.append(JournalEntryLineData(
                        account_code=account.code,
                        debit=base_op_amount,
                        credit=Decimal("0.00"),
                        description=f"رصيد افتتاحي لـ {account.name}",
                        currency=curr_code,
                        exchange_rate=rate,
                        foreign_debit=abs_foreign_amount,
                        foreign_credit=Decimal("0.00")
                    ))
                    lines_data.append(JournalEntryLineData(
                        account_code=opening_equity_account.code,
                        debit=Decimal("0.00"),
                        credit=base_op_amount,
                        description=f"مقابل رصيد افتتاحي لـ {account.name}",
                        currency=base_code,
                        exchange_rate=Decimal("1.000000"),
                        foreign_debit=Decimal("0.00"),
                        foreign_credit=base_op_amount
                    ))
                else:
                    # رصيد افتتاحي سالب مكشوف (دائن الحساب، مدين الأرصدة الافتتاحية)
                    lines_data.append(JournalEntryLineData(
                        account_code=account.code,
                        debit=Decimal("0.00"),
                        credit=base_op_amount,
                        description=f"رصيد افتتاحي مكشوف لـ {account.name}",
                        currency=curr_code,
                        exchange_rate=rate,
                        foreign_debit=Decimal("0.00"),
                        foreign_credit=abs_foreign_amount
                    ))
                    lines_data.append(JournalEntryLineData(
                        account_code=opening_equity_account.code,
                        debit=base_op_amount,
                        credit=Decimal("0.00"),
                        description=f"مقابل رصيد افتتاحي مكشوف لـ {account.name}",
                        currency=base_code,
                        exchange_rate=Decimal("1.000000"),
                        foreign_debit=base_op_amount,
                        foreign_credit=Decimal("0.00")
                    ))

                gateway = AccountingGateway()
                gateway.create_journal_entry(
                    source_module="financial",
                    source_model="JournalEntry",
                    source_id=account.id,
                    entry_type="opening",
                    date=account.opening_balance_date,
                    description=f"قيد رصيد افتتاحي محوكم لـ {account.name}",
                    reference=f"OPB-{account.code}",
                    lines=lines_data,
                    idempotency_key=f"JE:financial:OpeningBalance:{account.id}:create",
                    user=request.user
                )

        # إبطال الكاش الأمني فورياً
        TreasurySecurityService.invalidate_all_users_cache()

        return JsonResponse({
            "success": True,
            "message": f'تم إضافة {account.name} بنجاح (كود: {account.code})',
            "account_category": account_type,
            "account": {
                "id": account.id,
                "code": account.code,
                "name": account.name,
                "balance": float(account.opening_balance),
                "currency": account.currency_code
            }
        })
    except ValidationError as ve:
        transaction.set_rollback(True)
        err_msg = ve.messages[0] if hasattr(ve, 'messages') and ve.messages else str(ve)
        return JsonResponse({"success": False, "error": err_msg}, status=400)
    except Exception as e:
        transaction.set_rollback(True)
        err_msg = str(e)
        if hasattr(e, 'messages') and e.messages:
            err_msg = e.messages[0]
        return JsonResponse({"success": False, "error": err_msg}, status=500)



# ============== قائمة الخزن والحسابات النقدية ==============

@login_required
def cash_and_bank_accounts_list(request):
    """عرض قائمة الحسابات النقدية والبنكية فقط (الخزن) متوافقة 100% مع العملات المتعددة والحوكمة"""
    from decimal import Decimal
    from django.core.exceptions import PermissionDenied
    from django.db.models import Sum, Max, Q
    from financial.models.currency import Currency
    from financial.models.cost_center import CostCenter
    from financial.services.exchange_rate_service import ExchangeRateService
    from financial.services.exchange_rate_sync_service import ExchangeRateSyncService
    from financial.services.treasury_security_service import TreasurySecurityService

    # فحص الصلاحية: سوبر أدمن أو يملك صلاحية عرض الحسابات أو مسند إليه خزينة نشطة
    has_perm_access = (
        request.user.is_superuser
        or getattr(request.user, "is_admin", False)
        or request.user.has_perm("financial.view_chartofaccounts")
        or request.user.has_perm("financial.view_cashaccount")
        or request.user.has_perm("financial.view_journalentry")
    )
    if not has_perm_access:
        has_treasury = TreasurySecurityService.get_user_accessible_treasuries(request.user, action="any").exists()
        if not has_treasury:
            raise PermissionDenied("غير مصرح لك بالوصول إلى الخزن والحسابات النقدية.")

    func_currency = ExchangeRateService.get_functional_currency()
    base_currency_code = func_currency.code if func_currency else "EGP"
    base_currency_symbol = (func_currency.symbol or func_currency.code) if func_currency else "ج.م"

    accounts = TreasurySecurityService.get_user_accessible_treasuries(request.user, action="any").select_related("account_type", "currency").order_by("code")

    try:
        cash_accounts_count = accounts.filter(is_cash_account=True).count()
        bank_accounts_count = accounts.filter(is_bank_account=True).count()
    except Exception:
        cash_accounts_count = accounts.filter(account_type__name__icontains="نقدي").count()
        bank_accounts_count = accounts.filter(account_type__name__icontains="بنك").count()

    accounts_list = list(accounts)
    account_ids = [a.id for a in accounts_list]

    balances_qs = (
        JournalEntryLine.objects
        .filter(journal_entry__status="posted", account_id__in=account_ids)
        .values("account_id")
        .annotate(
            total_debit=Sum("debit"),
            total_credit=Sum("credit"),
            total_foreign_debit=Sum("foreign_debit"),
            total_foreign_credit=Sum("foreign_credit"),
            total_tx_debit=Sum("transaction_debit"),
            total_tx_credit=Sum("transaction_credit"),
        )
    )
    balances_map = {
        row["account_id"]: {
            "debit": row["total_debit"] or Decimal("0"),
            "credit": row["total_credit"] or Decimal("0"),
            "foreign_debit": row["total_foreign_debit"] or row["total_tx_debit"] or Decimal("0"),
            "foreign_credit": row["total_foreign_credit"] or row["total_tx_credit"] or Decimal("0"),
        }
        for row in balances_qs
    }

    last_movement_qs = (
        JournalEntryLine.objects
        .filter(account_id__in=account_ids)
        .values("account_id")
        .annotate(last_date=Max("journal_entry__date"))
    )
    last_movement_map = {row["account_id"]: row["last_date"] for row in last_movement_qs}

    accounts_with_opening_je = set(
        JournalEntryLine.objects.filter(
            journal_entry__status="posted",
            account_id__in=account_ids
        ).filter(
            Q(journal_entry__entry_type="opening") | Q(journal_entry__reference__startswith="OPB-")
        ).values_list("account_id", flat=True).distinct()
    )

    total_balance_base = Decimal("0")

    for account in accounts_list:
        b_data = balances_map.get(account.id, {
            "debit": Decimal("0"),
            "credit": Decimal("0"),
            "foreign_debit": Decimal("0"),
            "foreign_credit": Decimal("0"),
        })
        debit = b_data["debit"]
        credit = b_data["credit"]
        f_debit = b_data["foreign_debit"]
        f_credit = b_data["foreign_credit"]

        nature = account.account_type.nature if account.account_type else "debit"

        if account.is_foreign_currency and account.currency:
            curr_code = account.currency.code
            if nature == "debit":
                calc_foreign = f_debit - f_credit
                recorded_base = debit - credit
            else:
                calc_foreign = f_credit - f_debit
                recorded_base = credit - debit

            rate_error = False
            try:
                spot_rate = ExchangeRateService.get_rate(curr_code, base_currency_code)
            except Exception:
                spot_rate = Decimal("1.000000")
                rate_error = True

            calc_base = (calc_foreign * spot_rate).quantize(Decimal("0.01"))

            account.calculated_balance = calc_foreign
            account.calculated_foreign_balance = calc_foreign
            account.calculated_base_balance = calc_base
            account.recorded_base_balance = recorded_base
            account.current_spot_rate = spot_rate
            account.rate_error = rate_error
            total_balance_base += calc_base
        else:
            if nature == "debit":
                calc_base = debit - credit
            else:
                calc_base = credit - debit

            account.calculated_balance = calc_base
            account.calculated_foreign_balance = calc_base
            account.calculated_base_balance = calc_base
            account.recorded_base_balance = calc_base
            account.current_spot_rate = Decimal("1.000000")
            account.rate_error = False
            total_balance_base += calc_base

        account.last_movement_date = last_movement_map.get(account.id)

    from financial.models.treasury_access import UserTreasuryAccess
    user_access_map = {}
    assigned_users_count_map = {}

    if request.user.is_authenticated:
        user_accesses = UserTreasuryAccess.objects.filter(user=request.user, treasury_id__in=account_ids)
        for ua in user_accesses:
            user_access_map[ua.treasury_id] = ua

        if request.user.is_superuser or request.user.has_perm("financial.change_chartofaccounts"):
            from django.db.models import Count
            counts = UserTreasuryAccess.objects.filter(treasury_id__in=account_ids).values('treasury_id').annotate(cnt=Count('id'))
            for c in counts:
                assigned_users_count_map[c['treasury_id']] = c['cnt']

    for account in accounts_list:
        account.user_access = user_access_map.get(account.id)
        account.assigned_users_count = assigned_users_count_map.get(account.id, 0)

    # التصدير الموحد لقائمة الخزن والحسابات النقدية إلى ملف Excel
    if request.GET.get('export') == 'excel':
        from utils.export import export_queryset_to_excel

        return export_queryset_to_excel(
            accounts_list,
            filename="treasury_accounts_export.xlsx",
            fields=["code", "name", "type", "currency", "balance", "base_balance", "status", "last_movement"],
            headers=["كود الحساب", "اسم الحساب", "النوع", "العملة", "الرصيد", f"المعادل ({base_currency_symbol})", "الحالة", "تاريخ آخر حركة"],
            annotations={
                "code": lambda acc: acc.code,
                "name": lambda acc: acc.name,
                "type": lambda acc: "خزينة نقدية" if acc.is_cash_account else ("حساب بنكي" if acc.is_bank_account else "حساب آخر"),
                "currency": lambda acc: acc.currency_code or base_currency_code,
                "balance": lambda acc: float(acc.current_balance or 0),
                "base_balance": lambda acc: float(acc.calculated_base_balance or 0),
                "status": lambda acc: "نشطة" if acc.is_active else "معطلة",
                "last_movement": lambda acc: acc.last_movement_date.strftime('%Y-%m-%d') if acc.last_movement_date else "-",
            }
        )

    # جلب حسابات العهد وصناديق الموظفين
    from hr.models.employee import Employee
    custody_accounts_qs = ChartOfAccounts.objects.filter(is_custody_account=True).select_related("assigned_employee", "currency", "work_location", "account_type").order_by("code")
    custody_accounts_list = list(custody_accounts_qs)
    custody_account_ids = [ca.id for ca in custody_accounts_list]

    custody_balances_qs = (
        JournalEntryLine.objects
        .filter(journal_entry__status="posted", account_id__in=custody_account_ids)
        .values("account_id")
        .annotate(
            total_debit=Sum("debit"),
            total_credit=Sum("credit"),
        )
    )
    custody_balances_map = {
        row["account_id"]: (row["total_debit"] or Decimal("0")) - (row["total_credit"] or Decimal("0"))
        for row in custody_balances_qs
    }

    total_custody_balance = Decimal("0.00")
    for ca in custody_accounts_list:
        c_bal = custody_balances_map.get(ca.id, Decimal("0.00"))
        ca.current_balance = c_bal
        total_custody_balance += c_bal

    from hr.models.work_location import WorkLocation
    active_employees = list(Employee.objects.active().order_by("name"))
    work_locations = list(WorkLocation.objects.filter(is_active=True).order_by("name_ar"))
    currencies = list(Currency.objects.filter(is_active=True).order_by("-is_functional", "code"))
    cost_centers = list(CostCenter.objects.filter(is_active=True).order_by("code"))

    context = {
        "accounts": accounts_list,
        "accounts_count": len(accounts_list),
        "cash_accounts_count": cash_accounts_count,
        "bank_accounts_count": bank_accounts_count,
        "custody_accounts": custody_accounts_list,
        "custody_accounts_count": len(custody_accounts_list),
        "total_custody_balance": total_custody_balance,
        "employees": active_employees,
        "work_locations": work_locations,
        "total_balance": total_balance_base,
        "base_currency_code": base_currency_code,
        "base_currency_symbol": base_currency_symbol,
        "currencies": currencies,
        "cost_centers": cost_centers,
        "page_title": "قائمة الخزن والحسابات النقدية والعهد",
        "page_subtitle": "إدارة وحوكمة الخزن النقدية، الحسابات البنكية، وصناديق وبطاقات عهد الموظفين",
        "page_icon": "fas fa-money-bill-wave",
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {"title": "الإدارة المالية", "url": reverse("financial:chart_of_accounts_list"), "icon": "fas fa-money-bill-wave"},
            {"title": "الخزن والعهد النقدية", "active": True},
        ],
        "header_buttons": [
            *(
                [{
                    "url": reverse("financial:treasury_assignments_list"),
                    "icon": "fas fa-user-shield",
                    "text": "إسناد الخزن",
                    "class": "btn-outline-primary me-2",
                }] if (request.user.has_perm("financial.change_chartofaccounts") or request.user.is_superuser) else []
            ),
            *(
                [{
                    "onclick": "openTransferModal()",
                    "icon": "fas fa-exchange-alt",
                    "text": "تحويل بين الخزائن",
                    "class": "btn-primary me-2",
                }] if (request.user.has_perm("financial.change_chartofaccounts") or request.user.has_perm("financial.add_journalentry") or request.user.is_superuser) else []
            ),
            *(
                [{
                    "onclick": "openQuickAddModal()",
                    "icon": "fas fa-plus",
                    "text": "إضافة خزنة جديدة",
                    "class": "btn-success",
                }] if (request.user.has_perm("financial.add_chartofaccounts") or request.user.is_superuser) else []
            ),
        ],
    }
    return render(
        request, "financial/banking/cash_and_bank_accounts_list.html", context
    )


@login_required
@require_POST
def assign_custody_account_employee(request):
    """تحديث وإسناد الموظف المسؤول عن صندوق أو بطاقة العهدة مع توثيق السجل التاريخي"""
    from django.http import JsonResponse, Http404
    from financial.models.custody_history import CustodyAssignmentHistory
    from hr.models.employee import Employee

    if not (request.user.is_superuser or request.user.has_perm("financial.change_chartofaccounts")):
        return JsonResponse({"status": "error", "message": "غير مصرح لك بتعديل وإسناد مسؤولي العهد."}, status=403)

    account_id = request.POST.get("account_id")
    employee_id = request.POST.get("employee_id")
    notes = request.POST.get("notes", "")

    from django.db import transaction

    with transaction.atomic():
        try:
            account = ChartOfAccounts.objects.select_for_update().get(id=account_id, is_custody_account=True)
        except ChartOfAccounts.DoesNotExist:
            return JsonResponse({"status": "error", "message": "حساب العهدة غير موجود."}, status=404)

        old_employee = account.assigned_employee
        employee = Employee.objects.filter(id=employee_id, status="active").first() if employee_id else None
        account.assigned_employee = employee
        account.save(update_fields=["assigned_employee"])

        # إغلاق سجل المسؤول السابق ذرياً وتحديد تاريخ انتهاء المسؤولية في جميع الأحوال (إسناد جديد أو إلغاء)
        CustodyAssignmentHistory.objects.filter(account=account, is_active=True).update(
            is_active=False,
            end_date=timezone.localdate(),
        )

        if employee:
            handover_balance = (
                account.get_balance(currency_type="local")
                if hasattr(account, "get_balance")
                else Decimal("0.00")
            )

            CustodyAssignmentHistory.objects.create(
                account=account,
                employee=employee,
                assigned_by=request.user,
                is_active=True,
                opening_balance_on_handover=handover_balance,
                notes=notes or f"إسناد وتكليف إدارة العهدة للموظف {employee.name}" + (f" (بدلاً من {old_employee.name})" if old_employee else ""),
            )

    return JsonResponse({
        "status": "success",
        "message": f"تم إسناد وتحديث مسؤول العهدة بنجاح إلى: {employee.name if employee else 'بدون مسؤول'}",
        "employee_name": employee.name if employee else "غير مسند",
    })


# ============== دليل الحسابات ==============

@login_required
@require_permission('financial.view_chartofaccounts')
def chart_of_accounts_list(request):
    """عرض قائمة دليل الحسابات بشكل فائق السرعة مع شجرة هرمية تفاعلية وتجميع أرصدة الأمهات في الذاكرة"""
    from django.db.models import Sum, Count, Q
    from decimal import Decimal
    from financial.services.exchange_rate_service import ExchangeRateService

    # 1. الحصول على العملة الوظيفية للنظام ديناميكياً
    func_currency = ExchangeRateService.get_functional_currency()
    functional_currency_code = func_currency.code if func_currency else "EGP"
    functional_currency_symbol = (func_currency.symbol or func_currency.code) if func_currency else "ج.م"

    if ChartOfAccounts is None:
        context = {
            "accounts": [],
            "root_accounts": [],
            "root_nodes": [],
            "tree_data": [],
            "stats": {},
            "currency_symbol": functional_currency_symbol,
            "currency_code": functional_currency_code,
            "page_title": "دليل الحسابات",
        }
        return render(request, "financial/accounts/chart_of_accounts_list.html", context)

    search_query = request.GET.get("search", "").strip()
    if search_query == "None":
        search_query = ""
    type_filter = request.GET.get("type")
    show_inactive = request.GET.get("show_inactive", False)
    status_filter = request.GET.get("status")
    hide_zero_balance = request.GET.get("hide_zero")

    # ============================================================
    # STEP 1: استعلام موحد لجلب كل أرصدة القيود في استعلام واحد
    # ============================================================
    balances_qs = (
        JournalEntryLine.objects
        .filter(journal_entry__status="posted")
        .values("account_id")
        .annotate(
            total_debit=Sum("debit"),
            total_credit=Sum("credit"),
            total_foreign_debit=Sum("foreign_debit"),
            total_foreign_credit=Sum("foreign_credit"),
            total_tx_debit=Sum("transaction_debit"),
            total_tx_credit=Sum("transaction_credit"),
        )
    )
    balances_map = {
        row["account_id"]: {
            "debit": row["total_debit"] or Decimal("0"),
            "credit": row["total_credit"] or Decimal("0"),
            "f_debit": (row["total_foreign_debit"] or Decimal("0")) or (row["total_tx_debit"] or Decimal("0")),
            "f_credit": (row["total_foreign_credit"] or Decimal("0")) or (row["total_tx_credit"] or Decimal("0")),
        }
        for row in balances_qs
    }

    # ============================================================
    # STEP 2: استعلام موحد لجلب كل الحسابات مع الأنواع والعملات
    # ============================================================
    accounts_query = (
        ChartOfAccounts.objects
        .select_related("account_type", "parent", "currency")
        .order_by("code")
    )
    if not show_inactive:
        accounts_query = accounts_query.filter(is_active=True)

    all_accounts_list = list(accounts_query)

    # ============================================================
    # STEP 3: بناء عقد الشجرة في الذاكرة (In-Memory Node Assembly)
    # ============================================================
    nodes_by_id = {}
    for acc in all_accounts_list:
        b_data = balances_map.get(acc.id, {
            "debit": Decimal("0"),
            "credit": Decimal("0"),
            "f_debit": Decimal("0"),
            "f_credit": Decimal("0")
        })
        debit = b_data["debit"]
        credit = b_data["credit"]
        f_debit = b_data["f_debit"]
        f_credit = b_data["f_credit"]
        nature = acc.account_type.nature if acc.account_type else "debit"

        if nature == "debit":
            balance = debit - credit
            foreign_bal = f_debit - f_credit
        else:
            balance = credit - debit
            foreign_bal = f_credit - f_debit

        # العملة الأجنبية
        acc_currency = acc.currency
        is_foreign = bool(acc_currency and not getattr(acc_currency, "is_functional", False) and acc_currency.code != functional_currency_code)
        acc_curr_symbol = (acc_currency.symbol or acc_currency.code) if acc_currency else functional_currency_symbol
        acc_curr_code = acc_currency.code if acc_currency else functional_currency_code

        nodes_by_id[acc.id] = {
            "id": acc.id,
            "pk": acc.id,
            "code": acc.code,
            "name": acc.name,
            "name_en": acc.name_en or "",
            "account": acc,  # كائن الموديل الأصلي للتوافق الكامل
            "account_type": acc.account_type,
            "type_name": acc.account_type.name if acc.account_type else "",
            "category": acc.account_type.category if acc.account_type else "",
            "nature": nature,
            "is_leaf": acc.is_leaf,
            "is_active": acc.is_active,
            "is_cash": acc.is_cash_account,
            "is_bank": acc.is_bank_account,
            "is_foreign": is_foreign,
            "currency_symbol": acc_curr_symbol,
            "currency_code": acc_curr_code,
            "opening_balance": acc.opening_balance or Decimal("0"),
            "foreign_balance": foreign_bal if is_foreign else None,
            "balance": balance,
            "roll_up_balance": balance,
            "debit_total": debit,
            "credit_total": credit,
            "children": [],
            "parent_id": acc.parent_id,
            "leaf_count": 1 if acc.is_leaf else 0,
            "url_detail": reverse("financial:account_detail", kwargs={"pk": acc.id}),
            "url_edit": reverse("financial:account_edit", kwargs={"pk": acc.id}),
            "url_statement": f"/financial/reports/account-statement/?account={acc.id}",
        }

    # ============================================================
    # STEP 4: تجميع الشجرة الهرمية وتجميع أرصدة الأمهات (Roll-up Engine)
    # ============================================================
    root_nodes = []
    for acc in all_accounts_list:
        node = nodes_by_id[acc.id]
        if acc.parent_id and acc.parent_id in nodes_by_id:
            nodes_by_id[acc.parent_id]["children"].append(node)
        else:
            root_nodes.append(node)

    # دالة التجميع الصاعد (Bottom-Up Recursive Roll-up)
    def compute_rollups(node):
        if node["is_leaf"]:
            node["roll_up_balance"] = node["balance"]
            node["leaf_count"] = 1
            return node["balance"], 1

        total_bal = Decimal("0.00")
        total_leafs = 0
        for child in node["children"]:
            c_bal, c_leafs = compute_rollups(child)
            total_bal += c_bal
            total_leafs += c_leafs

        node["roll_up_balance"] = total_bal
        node["leaf_count"] = total_leafs
        return total_bal, total_leafs

    for root in root_nodes:
        compute_rollups(root)

    # ============================================================
    # STEP 5: الإحصائيات الشاملة من الذاكرة (0 Queries)
    # ============================================================
    leaf_nodes = [n for n in nodes_by_id.values() if n["is_leaf"]]

    def category_sum(category):
        return sum(
            n["balance"] for n in leaf_nodes
            if n["category"] == category
        )

    assets_balance      = category_sum("asset")
    liabilities_balance = category_sum("liability")
    equity_balance      = category_sum("equity")
    revenue_balance     = category_sum("revenue")
    expense_balance     = category_sum("expense")
    cash_balance        = sum(n["balance"] for n in leaf_nodes if n["is_cash"] or n["is_bank"])

    total_count    = len(all_accounts_list)
    active_count   = sum(1 for n in nodes_by_id.values() if n["is_active"])
    inactive_count = total_count - active_count
    leaf_count     = len(leaf_nodes)
    parent_count   = total_count - leaf_count
    cash_count     = sum(1 for n in leaf_nodes if n["is_cash"])
    bank_count     = sum(1 for n in leaf_nodes if n["is_bank"])

    # إحصائيات الأنواع
    account_types = AccountType.objects.filter(is_active=True).order_by("category", "code")
    type_stats = []
    for acc_type in account_types:
        count = sum(1 for n in leaf_nodes if n["account"].account_type_id == acc_type.id)
        if count > 0:
            type_stats.append({"type": acc_type, "count": count})

    stats = {
        "total": total_count,
        "active": active_count,
        "inactive": inactive_count,
        "leaf": leaf_count,
        "parent": parent_count,
        "cash": cash_count,
        "bank": bank_count,
        "assets_balance": assets_balance,
        "liabilities_balance": liabilities_balance,
        "equity_balance": equity_balance,
        "revenue_balance": revenue_balance,
        "expense_balance": expense_balance,
        "net_assets": assets_balance - liabilities_balance,
        "net_profit": revenue_balance - expense_balance,
        "cash_balance": cash_balance,
        "by_type": type_stats,
    }

    # فلتر مخصص بالنوع لو طلب
    if type_filter == "parents" or type_filter == "customers":
        root_accounts_display = [n for n in root_nodes if n["code"] in ["11210", "112", "11030", "10300"] or any(c["code"].startswith("112") for c in n["children"])]
    else:
        root_accounts_display = root_nodes

    context = {
        "accounts": [n["account"] for n in leaf_nodes],
        "root_accounts": root_accounts_display,
        "root_nodes": root_accounts_display,
        "nodes_by_id": nodes_by_id,
        "account_types": account_types,
        "stats": stats,
        "search_query": search_query,
        "selected_type": type_filter,
        "status_filter": status_filter,
        "show_inactive": show_inactive,
        "hide_zero_balance": hide_zero_balance,
        "currency_symbol": functional_currency_symbol,
        "currency_code": functional_currency_code,
        "view_mode": "tree",
        "page_title": "دليل الحسابات",
        "page_subtitle": "إدارة دليل الحسابات المحاسبي الشامل",
        "page_icon": "fas fa-sitemap",
        "header_buttons": [
            b for b in [
                {
                    "url": reverse("financial:account_types_list"),
                    "icon": "fa-layer-group",
                    "text": "أنواع الحسابات",
                    "class": "btn-outline-secondary",
                },
                {
                    "url": reverse("financial:chart_of_accounts_create"),
                    "icon": "fa-plus",
                    "text": "إضافة حساب جديد",
                    "class": "btn-primary",
                } if request.user.has_perm("financial.add_chartofaccounts") else None,
            ] if b is not None
        ],
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {"title": "النظام المحاسبي", "url": "#", "icon": "fas fa-calculator"},
            {"title": "دليل الحسابات", "active": True},
        ],
    }
    return render(request, "financial/accounts/chart_of_accounts_list.html", context)


@login_required
def chart_tree_api(request):
    """API لجلب بيانات الشجرة الهرمية بشكل ديناميكي"""
    from django.http import JsonResponse, Http404
    from decimal import Decimal

    try:
        account_id = request.GET.get("account_id")
        expand_all = request.GET.get("expand_all", "false").lower() == "true"

        if account_id:
            # جلب حساب معين مع أطفاله
            account = get_object_or_404(ChartOfAccounts, id=account_id)
            children = account.children.filter(is_active=True).order_by("code")

            tree_data = []
            for child in children:
                balance = child.get_balance() or Decimal("0")
                
                tree_data.append(
                    {
                        "id": child.id,
                        "code": child.code,
                        "name": child.name,
                        "account_type": child.account_type.name,
                        "balance": float(balance),
                        "balance_formatted": f"{balance:,.2f}",
                        "is_leaf": child.is_leaf,
                        "is_active": child.is_active,
                        "is_cash": child.is_cash_account,
                        "is_bank": child.is_bank_account,
                        "has_children": child.children.filter(is_active=True).exists(),
                        "url_detail": f"/financial/accounts/{child.id}/",
                        "url_edit": f"/financial/accounts/{child.id}/edit/",
                    }
                )
        else:
            # جلب الشجرة الكاملة أو الجذور فقط
            if expand_all:
                # بناء الشجرة الكاملة
                def build_full_tree(account, level=0):
                    balance = account.get_balance() or Decimal("0")
                    children_data = []

                    for child in account.children.filter(is_active=True).order_by(
                        "code"
                    ):
                        children_data.append(build_full_tree(child, level + 1))

                    return {
                        "id": account.id,
                        "code": account.code,
                        "name": account.name,
                        "account_type": account.account_type.name,
                        "balance": float(balance),
                        "balance_formatted": f"{balance:,.2f}",
                        "is_leaf": account.is_leaf,
                        "is_active": account.is_active,
                        "is_cash": account.is_cash_account,
                        "is_bank": account.is_bank_account,
                        "level": level,
                        "has_children": len(children_data) > 0,
                        "children": children_data,
                        "expanded": True,
                        "url_detail": f"/financial/accounts/{account.id}/",
                        "url_edit": f"/financial/accounts/{account.id}/edit/",
                    }

                root_accounts = ChartOfAccounts.objects.filter(
                    parent=None, is_active=True
                ).order_by("code")

                tree_data = [build_full_tree(account) for account in root_accounts]
            else:
                # جلب الجذور فقط
                root_accounts = ChartOfAccounts.objects.filter(
                    parent=None, is_active=True
                ).order_by("code")

                tree_data = []
                for account in root_accounts:
                    balance = account.get_balance() or Decimal("0")
                    tree_data.append(
                        {
                            "id": account.id,
                            "code": account.code,
                            "name": account.name,
                            "account_type": account.account_type.name,
                            "balance": float(balance),
                            "balance_formatted": f"{balance:,.2f}",
                            "is_leaf": account.is_leaf,
                            "is_active": account.is_active,
                            "is_cash": account.is_cash_account,
                            "is_bank": account.is_bank_account,
                            "has_children": account.children.filter(
                                is_active=True
                            ).exists(),
                            "expanded": False,
                            "url_detail": f"/financial/accounts/{account.id}/",
                            "url_edit": f"/financial/accounts/{account.id}/edit/",
                        }
                    )

        return JsonResponse(
            {"success": True, "data": tree_data, "count": len(tree_data)}
        )

    except Exception as e:
        return JsonResponse({"success": False, "error": "خطأ في العملية"}, status=400)


@login_required
@require_permission('financial.add_chartofaccounts')
def chart_of_accounts_create(request):
    """إنشاء حساب جديد في دليل الحسابات"""
    from financial.models.currency import Currency

    currencies = list(Currency.objects.filter(is_active=True).order_by("code"))
    account_types = list(AccountType.objects.filter(is_active=True).order_by("category", "level", "code")) if AccountType else []
    parent_accounts = list(ChartOfAccounts.objects.filter(is_active=True).order_by("code")) if ChartOfAccounts else []

    if request.method == "POST":
        try:
            # التحقق من توفر الكود
            code = request.POST.get("code", "").strip()
            if not code:
                messages.error(request, "كود الحساب مطلوب")
                raise ValueError("كود الحساب مطلوب")

            if ChartOfAccounts and ChartOfAccounts.objects.filter(code=code).exists():
                messages.error(
                    request, f"كود الحساب {code} موجود مسبقاً. يرجى استخدام كود آخر."
                )
                account_type_id = request.POST.get("account_type")
                parent_id = request.POST.get("parent")
                suggested_code = get_next_available_code(
                    int(account_type_id) if account_type_id else None,
                    int(parent_id) if parent_id else None
                )
                messages.info(request, f"كود مقترح متاح: {suggested_code}")

                context = {
                    "account_types": account_types,
                    "parent_accounts": parent_accounts,
                    "currencies": currencies,
                    "suggested_code": suggested_code,
                    "form_data": request.POST,
                    "page_title": "إضافة حساب جديد",
                    "page_subtitle": "إنشاء حساب جديد في دليل الحسابات",
                    "page_icon": "fas fa-plus-circle",
                    "header_buttons": [
                        {
                            "url": reverse("financial:chart_of_accounts_list"),
                            "icon": "fa-arrow-left",
                            "text": "العودة للقائمة",
                            "class": "btn-secondary",
                        }
                    ],
                    "breadcrumb_items": [
                        {
                            "title": "الرئيسية",
                            "url": reverse("core:dashboard"),
                            "icon": "fas fa-home",
                        },
                        {
                            "title": "دليل الحسابات",
                            "url": reverse("financial:chart_of_accounts_list"),
                            "icon": "fas fa-sitemap",
                        },
                        {"title": "إضافة حساب جديد", "active": True},
                    ],
                }
                return render(
                    request, "financial/accounts/chart_of_accounts_form.html", context
                )

            # التحقق من نوع الحساب
            account_type_id = request.POST.get("account_type")
            if not account_type_id:
                messages.error(request, "نوع الحساب مطلوب")
                raise ValueError("نوع الحساب مطلوب")
            
            account_type = AccountType.objects.get(id=account_type_id)
            
            # التحقق من تطابق الكود مع نوع الحساب
            category_prefixes = {
                "asset": "1",
                "liability": "2",
                "equity": "3",
                "revenue": "4",
                "expense": "5",
            }
            
            expected_prefix = category_prefixes.get(account_type.category)
            if expected_prefix and not code.startswith(expected_prefix):
                messages.error(
                    request, 
                    f"كود الحساب يجب أن يبدأ بـ {expected_prefix} لأنه من نوع {account_type.get_category_display()}"
                )
                raise ValueError("كود الحساب لا يتطابق مع نوع الحساب")
            
            # التحقق من الحساب الأب
            parent_id = request.POST.get("parent")
            parent = None
            if parent_id:
                parent = ChartOfAccounts.objects.get(id=parent_id)
                
                # التحقق من أن الحساب الأب ليس حساب نهائي
                if parent.is_leaf:
                    messages.error(
                        request, 
                        f"لا يمكن إضافة حسابات فرعية للحساب '{parent.name}' لأنه حساب نهائي"
                    )
                    raise ValueError("الحساب الأب حساب نهائي")
                
                # التحقق من تطابق الكود مع الحساب الأب
                if not code.startswith(parent.code):
                    messages.error(
                        request, 
                        f"كود الحساب يجب أن يبدأ بكود الحساب الأب: {parent.code}"
                    )
                    raise ValueError("كود الحساب لا يتطابق مع الحساب الأب")

            # إنشاء حساب جديد
            account = ChartOfAccounts()

            # تحديث البيانات الأساسية
            account.code = code
            account.name = request.POST.get("name", "").strip()
            account.name_en = request.POST.get("name_en", "").strip()
            account.account_type = account_type
            account.parent = parent

            # حساب المستوى
            if parent:
                account.level = parent.level + 1
            elif len(code) == 1:
                account.level = 1
            elif len(code) == 2:
                account.level = 2
            elif len(code) <= 4:
                account.level = 3
            else:
                account.level = 4

            # تحديث الرصيد الافتتاحي
            opening_balance = request.POST.get("opening_balance", "0")
            try:
                account.opening_balance = (
                    float(opening_balance) if opening_balance else 0.00
                )
            except (ValueError, TypeError):
                account.opening_balance = 0.00

            # تحديث تاريخ الرصيد الافتتاحي
            opening_balance_date = request.POST.get("opening_balance_date")
            if opening_balance_date:
                from datetime import datetime
                try:
                    account.opening_balance_date = datetime.strptime(
                        opening_balance_date, "%Y-%m-%d"
                    ).date()
                except ValueError:
                    pass

            # تحديث الخصائص
            account.is_leaf = "is_leaf" in request.POST
            account.is_bank_account = "is_bank_account" in request.POST
            account.is_cash_account = "is_cash_account" in request.POST
            account.is_reconcilable = "is_reconcilable" in request.POST
            account.is_control_account = "is_control_account" in request.POST
            account.is_active = "is_active" in request.POST

            # العملة
            currency_id = request.POST.get("currency") or request.POST.get("currency_id")
            if currency_id:
                try:
                    account.currency = Currency.objects.get(pk=currency_id)
                except Exception:
                    pass

            # المعلومات البنكية
            if account.is_bank_account:
                account.bank_name = request.POST.get("bank_name", "").strip()
                account.account_number = request.POST.get("account_number", "").strip()
                account.iban = request.POST.get("iban", "").strip()
                account.swift_code = request.POST.get("swift_code", "").strip()

            # تحديث المعلومات الإضافية
            account.description = request.POST.get("description", "").strip()
            account.notes = request.POST.get("notes", "").strip()

            # تعيين المستخدم الحالي
            account.created_by = request.user

            # حفظ الحساب الجديد
            account.save()

            # توليد قيد افتتاحي محوكم ومتزن آلياً عند إدخال رصيد افتتاحي
            op_balance = Decimal(str(account.opening_balance or "0.00"))
            if account.is_leaf and op_balance != Decimal("0.00"):
                from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData
                opening_equity_account = AccountRoleRegistry.get_account_by_role("OPENING_BALANCE_EQUITY")
                if not opening_equity_account:
                    opening_equity_account = ChartOfAccounts.objects.filter(code="31010", is_active=True).first()
                if not opening_equity_account:
                    opening_equity_account = ChartOfAccounts.objects.filter(
                        Q(code="30100") | Q(code="30000") | Q(code="31000") | Q(account_type__category="equity"),
                        is_active=True, is_leaf=True
                    ).first()

                if opening_equity_account:
                    curr_code = account.currency.code if account.currency else "EGP"
                    func_curr = ExchangeRateService.get_functional_currency()
                    base_code = func_curr.code if func_curr else "EGP"
                    rate = Decimal("1.000000")
                    if curr_code != base_code:
                        try:
                            rate = ExchangeRateService.get_rate(curr_code, base_code, date=account.opening_balance_date)
                        except Exception:
                            rate = Decimal("1.000000")

                    base_op_amount = (abs(op_balance) * rate).quantize(Decimal("0.01"))
                    nature = account.account_type.nature if account.account_type else "debit"
                    is_debit = (nature == "debit" and op_balance > 0) or (nature == "credit" and op_balance < 0)

                    lines_data = []
                    if is_debit:
                        lines_data.append(JournalEntryLineData(
                            account_code=account.code,
                            debit=base_op_amount,
                            credit=Decimal("0.00"),
                            description=f"رصيد افتتاحي لـ {account.name}",
                            currency=curr_code,
                            exchange_rate=rate,
                            foreign_debit=abs(op_balance) if curr_code != base_code else Decimal("0.00"),
                            foreign_credit=Decimal("0.00")
                        ))
                        lines_data.append(JournalEntryLineData(
                            account_code=opening_equity_account.code,
                            debit=Decimal("0.00"),
                            credit=base_op_amount,
                            description=f"مقابل رصيد افتتاحي لـ {account.name}",
                            currency=base_code,
                            exchange_rate=Decimal("1.000000"),
                            foreign_debit=Decimal("0.00"),
                            foreign_credit=Decimal("0.00")
                        ))
                    else:
                        lines_data.append(JournalEntryLineData(
                            account_code=account.code,
                            debit=Decimal("0.00"),
                            credit=base_op_amount,
                            description=f"رصيد افتتاحي لـ {account.name}",
                            currency=curr_code,
                            exchange_rate=rate,
                            foreign_debit=Decimal("0.00"),
                            foreign_credit=abs(op_balance) if curr_code != base_code else Decimal("0.00")
                        ))
                        lines_data.append(JournalEntryLineData(
                            account_code=opening_equity_account.code,
                            debit=base_op_amount,
                            credit=Decimal("0.00"),
                            description=f"مقابل رصيد افتتاحي لـ {account.name}",
                            currency=base_code,
                            exchange_rate=Decimal("1.000000"),
                            foreign_debit=Decimal("0.00"),
                            foreign_credit=Decimal("0.00")
                        ))

                    gateway = AccountingGateway()
                    gateway.create_journal_entry(
                        source_module="financial",
                        source_model="ChartOfAccounts",
                        source_id=account.id,
                        entry_type="opening",
                        date=account.opening_balance_date or timezone.localdate(),
                        description=f"قيد رصيد افتتاحي محوكم لـ {account.name}",
                        reference=f"OPB-{account.code}",
                        lines=lines_data,
                        idempotency_key=f"JE:financial:ChartOfAccounts:{account.id}:create",
                        user=request.user
                    )

            messages.success(request, f'تم إنشاء الحساب "{account.code} - {account.name}" بنجاح.')
            return redirect("financial:account_detail", pk=account.pk)

        except AccountType.DoesNotExist:
            messages.error(request, "نوع الحساب المحدد غير موجود")
        except ChartOfAccounts.DoesNotExist:
            messages.error(request, "الحساب الأب المحدد غير موجود")
        except ValueError:
            pass
        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء إنشاء الحساب: {str(e)}")
        
        # في حالة الخطأ، إعادة تحميل الصفحة مع البيانات
        context = {
            "account_types": account_types,
            "parent_accounts": parent_accounts,
            "currencies": currencies,
            "form_data": request.POST,
            "page_title": "إضافة حساب جديد",
            "page_subtitle": "إنشاء حساب جديد في دليل الحسابات",
            "page_icon": "fas fa-plus-circle",
            "header_buttons": [
                {
                    "url": reverse("financial:chart_of_accounts_list"),
                    "icon": "fa-arrow-left",
                    "text": "العودة للقائمة",
                    "class": "btn-secondary",
                }
            ],
            "breadcrumb_items": [
                {
                    "title": "الرئيسية",
                    "url": reverse("core:dashboard"),
                    "icon": "fas fa-home",
                },
                {
                    "title": "دليل الحسابات",
                    "url": reverse("financial:chart_of_accounts_list"),
                    "icon": "fas fa-sitemap",
                },
                {"title": "إضافة حساب جديد", "active": True},
            ],
        }
        return render(request, "financial/accounts/chart_of_accounts_form.html", context)

    # اقتراح كود متاح
    suggested_code = get_next_available_code()

    context = {
        "account_types": account_types,
        "parent_accounts": parent_accounts,
        "currencies": currencies,
        "suggested_code": suggested_code,
        "page_title": "إضافة حساب جديد",
        "page_subtitle": "إنشاء حساب جديد في دليل الحسابات",
        "page_icon": "fas fa-plus-circle",
        "header_buttons": [
            {
                "url": reverse("financial:chart_of_accounts_list"),
                "icon": "fa-arrow-left",
                "text": "العودة للقائمة",
                "class": "btn-secondary",
            }
        ],
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {
                "title": "دليل الحسابات",
                "url": reverse("financial:chart_of_accounts_list"),
                "icon": "fas fa-sitemap",
            },
            {"title": "إضافة حساب جديد", "active": True},
        ],
    }
    return render(request, "financial/accounts/chart_of_accounts_form.html", context)


@login_required
@require_permission('financial.view_chartofaccounts')
def chart_of_accounts_detail(request, pk):
    """عرض تفاصيل حساب مع الحركات للحسابات النقدية"""
    if ChartOfAccounts is None:
        messages.error(request, "نموذج دليل الحسابات غير متاح.")
        return redirect("financial:chart_of_accounts_list")

    account = get_object_or_404(ChartOfAccounts, pk=pk)

    # فحص السرية التامة والحجب للخزن والبنوك والعهد غير المصرح بها للمستخدم (Stealth 404)
    is_treasury = getattr(account, 'is_cash_account', False) or getattr(account, 'is_bank_account', False) or (account.account_type and getattr(account.account_type, 'code', '').lower() in ['cash', 'bank']) or (str(account.code).startswith('1145') or str(account.code).startswith('1051'))
    if is_treasury and not request.user.is_superuser:
        from financial.services.treasury_security_service import TreasurySecurityService
        if not TreasurySecurityService.get_user_accessible_treasuries(request.user, action="any").filter(id=account.id).exists():
            from django.http import Http404
            raise Http404("الحساب غير موجود أو غير مصرح لك بالوصول إليه.")
    movements = []
    filter_form = None
    balance_summary = None

    # إنشاء ملخص رصيد أساسي لجميع الحسابات
    balance_summary = {
        "opening_balance": account.opening_balance or 0,
        "total_in": 0,
        "total_out": 0,
        "current_balance": account.opening_balance or 0,
    }

    # محاولة جلب البيانات من القيود المحاسبية أولاً (الأكثر استقراراً)
    try:
        # جلب جميع القيود (مرحلة وغير مرحلة)
        all_lines = JournalEntryLine.objects.filter(account=account)
        total_debit_all = all_lines.aggregate(Sum("debit"))["debit__sum"] or 0
        total_credit_all = all_lines.aggregate(Sum("credit"))["credit__sum"] or 0

        # جلب القيود المرحلة فقط للرصيد المعتمد
        posted_lines = all_lines.filter(journal_entry__status="posted")
        total_debit_posted = posted_lines.aggregate(Sum("debit"))["debit__sum"] or 0
        total_credit_posted = posted_lines.aggregate(Sum("credit"))["credit__sum"] or 0

        # حساب الرصيد حسب طبيعة الحساب
        if account.nature == "debit":  # حسابات مدينة
            # للحسابات المدينة: الرصيد = الافتتاحي + المدين - الدائن
            total_balance = (
                (account.opening_balance or 0) + total_debit_all - total_credit_all
            )
            approved_balance_calc = (
                (account.opening_balance or 0)
                + total_debit_posted
                - total_credit_posted
            )
        else:  # حسابات دائنة
            # للحسابات الدائنة: الرصيد = الافتتاحي + الدائن - المدين
            total_balance = (
                (account.opening_balance or 0) + total_credit_all - total_debit_all
            )
            approved_balance_calc = (
                (account.opening_balance or 0)
                + total_credit_posted
                - total_debit_posted
            )

        # حساب الرصيد المعتمد (القيود المرحلة فقط)
        try:
            approved_balance = account.get_balance(include_opening=True)
        except Exception:
            approved_balance = approved_balance_calc

        # تحديد الوارد والصادر حسب طبيعة الحساب
        if account.nature == "debit":  # حسابات مدينة (أصول، مصروفات)
            # للحسابات المدينة: المدين = وارد، الدائن = صادر
            total_in_all = total_debit_all
            total_out_all = total_credit_all
            total_in_posted = total_debit_posted
            total_out_posted = total_credit_posted
        else:  # حسابات دائنة (خصوم، حقوق ملكية، إيرادات)
            # للحسابات الدائنة: الدائن = وارد، المدين = صادر
            total_in_all = total_credit_all
            total_out_all = total_debit_all
            total_in_posted = total_credit_posted
            total_out_posted = total_debit_posted

        # تحديث ملخص الرصيد مع إظهار الفرق
        balance_summary = {
            "opening_balance": account.opening_balance or 0,
            "total_in": total_in_all,
            "total_out": total_out_all,
            "total_in_posted": total_in_posted,
            "total_out_posted": total_out_posted,
            "current_balance": total_balance,  # الرصيد الإجمالي
            "approved_balance": approved_balance,  # الرصيد المعتمد
            "pending_amount": total_balance - approved_balance,  # المبلغ المعلق
            # قيم تشخيصية
            "total_debit_all": total_debit_all,
            "total_credit_all": total_credit_all,
            "total_debit_posted": total_debit_posted,
            "total_credit_posted": total_credit_posted,
        }

        # جلب آخر 50 قيد محاسبي كحركات (مع حالة الترحيل)
        journal_lines = (
            JournalEntryLine.objects.filter(account=account)
            .select_related("journal_entry")
            .order_by("-journal_entry__date", "-id")[:50]
        )
        movements = journal_lines

    except Exception as e:
        movements = []

    # يمكن عرض معلومات إضافية للحسابات النقدية/البنكية لاحقاً

    # تحميل أنواع الحسابات للنموذج
    account_types = []
    if AccountType:
        account_types = AccountType.objects.filter(is_active=True).order_by("code")

    # تحميل الحسابات الأب المحتملة (تجنب الحساب الحالي وأطفاله)
    parent_accounts = []
    if ChartOfAccounts:
        # الحصول على جميع أطفال الحساب الحالي لتجنبها
        children_ids = [child.id for child in account.get_children_recursive()]
        children_ids.append(account.id)  # تجنب الحساب نفسه

        parent_accounts = (
            ChartOfAccounts.objects.filter(is_active=True)
            .exclude(id__in=children_ids)
            .order_by("code")
        )

    # إضافة المتغيرات المطلوبة للقالب الجديد
    transactions = movements  # نفس البيانات بس اسم مختلف

    # حساب التحليلات
    analytics = {
        "current_balance": balance_summary.get("current_balance", 0),
        "previous_balance": balance_summary.get("opening_balance", 0),
        "balance_change": balance_summary.get("current_balance", 0)
        - balance_summary.get("opening_balance", 0),
        "total_debit": balance_summary.get("total_debit_all", 0),
        "total_credit": balance_summary.get("total_credit_all", 0),
        "transaction_count": len(movements),
        "accounts_included": 1,
        "period_days": 30,
        "avg_daily_transactions": len(movements) / 30 if len(movements) > 0 else 0,
        "trend": "positive"
        if balance_summary.get("current_balance", 0)
        > balance_summary.get("opening_balance", 0)
        else "negative",
        "trend_icon": "fa-arrow-up"
        if balance_summary.get("current_balance", 0)
        > balance_summary.get("opening_balance", 0)
        else "fa-arrow-down",
        "trend_color": "success"
        if balance_summary.get("current_balance", 0)
        > balance_summary.get("opening_balance", 0)
        else "danger",
    }

    # الحسابات الفرعية
    sub_accounts = (
        account.children.filter(is_active=True).order_by("code")
        if not account.is_leaf
        else []
    )

    # إحصائيات إضافية
    income_sum = balance_summary.get("total_credit_all", 0)
    expense_sum = balance_summary.get("total_debit_all", 0)

    context = {
        "account": account,
        "movements": movements,
        "transactions": transactions,  # للقالب الجديد
        "analytics": analytics,  # للقالب الجديد
        "sub_accounts": sub_accounts,  # للقالب الجديد
        "income_sum": income_sum,  # للقالب الجديد
        "expense_sum": expense_sum,  # للقالب الجديد
        "balance_summary": balance_summary,
        "is_cash_account": account.is_cash_account or account.is_bank_account,
        "page_title": f"تفاصيل حساب: {account.name}",
        "page_subtitle": f"كود الحساب: {account.code} - {account.account_type.name if account.account_type else 'غير محدد'}",
        "page_icon": "fas fa-file-invoice-dollar",
        "header_buttons": [
            b for b in [
                {
                    "url": f"{reverse('financial:ledger_report')}?account={account.pk}",
                    "icon": "fa-file-invoice-dollar",
                    "text": "كشف الحساب",
                    "class": "btn-outline-info",
                },
                {
                    "url": reverse("financial:account_edit", args=[account.pk]),
                    "icon": "fa-edit",
                    "text": "تعديل",
                    "class": "btn-outline-warning",
                } if request.user.has_perm("financial.change_chartofaccounts") else None,
                {
                    "url": reverse("financial:account_delete", args=[account.pk]),
                    "icon": "fa-trash-alt",
                    "text": "حذف",
                    "class": "btn-outline-danger",
                } if request.user.has_perm("financial.delete_chartofaccounts") else None,
                {
                    "url": reverse("financial:chart_of_accounts_list"),
                    "icon": "fa-arrow-right",
                    "text": "العودة للقائمة",
                    "class": "btn-outline-secondary",
                },
            ] if b is not None
        ],
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {"title": "النظام المحاسبي", "url": "#", "icon": "fas fa-calculator"},
            {
                "title": "دليل الحسابات",
                "url": reverse("financial:chart_of_accounts_list"),
                "icon": "fas fa-sitemap",
            },
            {"title": f"{account.name}", "active": True},
        ],
    }
    return render(request, "financial/accounts/chart_of_accounts_detail.html", context)


@login_required
@require_permission('financial.delete_chartofaccounts')
def chart_of_accounts_delete(request, pk):
    """
    حذف أو أرشفة حساب من دليل الحسابات مع حماية القيود وشجرة الحسابات
    """
    account = get_object_or_404(ChartOfAccounts, pk=pk)
    
    from financial.models import JournalEntryLine
    has_children = account.children.exists()
    children_count = account.children.count() if has_children else 0
    has_lines = JournalEntryLine.objects.filter(account=account).exists()
    lines_count = JournalEntryLine.objects.filter(account=account).count() if has_lines else 0
    
    can_delete_permanently = (not has_children and not has_lines)
    can_archive = (not has_children and has_lines)

    if request.method == "POST":
        if has_children:
            messages.error(request, f'لا يمكن حذف أو أرشفة الحساب "{account.name}" لأنه يحتوي على {children_count} حساب فرعي. يرجى حذف أو نقل الحسابات الفرعية أولاً.')
            return redirect("financial:chart_of_accounts_list")
            
        if can_delete_permanently:
            account_name = account.name
            account_code = account.code
            account.delete()
            messages.success(request, f'تم حذف الحساب "{account_name}" ({account_code}) وتطهيره من الدليل نهائياً.')
        else:
            account.is_active = False
            account.save(update_fields=['is_active'])
            messages.warning(request, f'تمت أرشفة وتعطيل الحساب "{account.name}" بنجاح لوجود {lines_count} قيد محاسبي مرتبط.')
            
        return redirect("financial:chart_of_accounts_list")

    context = {
        "account": account,
        "has_children": has_children,
        "children_count": children_count,
        "has_lines": has_lines,
        "lines_count": lines_count,
        "can_delete_permanently": can_delete_permanently,
        "can_archive": can_archive,
        "page_title": f"حذف / أرشفة حساب: {account.name}",
        "page_icon": "fas fa-trash",
    }
    return render(request, "financial/accounts/chart_of_accounts_delete.html", context)


# ============== أنواع الحسابات ==============

@login_required
def account_types_list(request):
    """عرض قائمة أنواع الحسابات بشكل هرمي مع جميع المستويات"""

    def build_tree_structure(parent=None, level=0):
        """بناء الهيكل الهرمي للأنواع"""
        types = AccountType.objects.filter(parent=parent).order_by("code")
        tree_data = []

        for account_type in types:
            # عدد الحسابات المرتبطة بهذا النوع
            accounts_count = 0
            if ChartOfAccounts:
                accounts_count = ChartOfAccounts.objects.filter(
                    account_type=account_type
                ).count()

            # عدد الأنواع الفرعية
            children_count = AccountType.objects.filter(parent=account_type).count()

            type_data = {
                "type": account_type,
                "level": level,
                "accounts_count": accounts_count,
                "children_count": children_count,
                "has_children": children_count > 0,
                "children": [],
            }

            # إضافة الأطفال بشكل تكراري
            if children_count > 0:
                type_data["children"] = build_tree_structure(account_type, level + 1)

            tree_data.append(type_data)

        return tree_data

    # بناء الشجرة كاملة
    tree_structure = build_tree_structure()

    # جلب جميع الأنواع للإحصائيات
    all_types = AccountType.objects.all()
    root_types = AccountType.objects.filter(parent=None)

    # إحصائيات شاملة
    total_types = all_types.count()
    root_count = root_types.count()
    child_count = AccountType.objects.exclude(parent=None).count()

    # إحصائيات النشطة فقط
    active_types = all_types.filter(is_active=True).count()
    inactive_types = total_types - active_types

    # إحصائيات حسب التصنيف
    category_stats = {}
    for category in ["asset", "liability", "equity", "revenue", "expense"]:
        category_stats[category] = all_types.filter(category=category).count()

    # إحصائيات حسب المستوى
    level_stats = {}
    for level in range(1, 6):  # حتى 5 مستويات
        level_stats[level] = all_types.filter(level=level).count()

    context = {
        "tree_structure": tree_structure,
        "all_types": all_types,  # لعرض جدول مسطح إضافي إذا لزم الأمر
        "total_types": total_types,
        "root_count": root_count,
        "child_count": child_count,
        "active_types": active_types,
        "inactive_types": inactive_types,
        "category_stats": category_stats,
        "level_stats": level_stats,
        "page_title": "أنواع الحسابات (معايير النظام)",
        "page_subtitle": "عرض معايير وتصنيفات أنواع الحسابات المحاسبية (للقراءة فقط)",
        "page_icon": "fas fa-layer-group",
        "header_buttons": [
            {
                "url": reverse("financial:chart_of_accounts_list"),
                "icon": "fa-sitemap",
                "text": "دليل الحسابات",
                "class": "btn-primary",
            }
        ],
        "breadcrumb_items": [
            {"title": "الرئيسية", "url": reverse("core:dashboard"), "icon": "fas fa-home"},
            {"title": "الإدارة المالية", "url": reverse("financial:chart_of_accounts_list"), "icon": "fas fa-calculator"},
            {"title": "أنواع الحسابات", "active": True},
        ],
    }
    return render(request, "financial/accounts/account_types_list.html", context)


@login_required
def account_types_detail(request, pk):
    """عرض تفاصيل نوع حساب (للقراءة فقط)"""
    account_type = get_object_or_404(AccountType, pk=pk)
    
    # جلب الحسابات المرتبطة بهذا النوع
    related_accounts = []
    if ChartOfAccounts:
        related_accounts = ChartOfAccounts.objects.filter(
            account_type=account_type,
            is_active=True
        ).order_by("code")
    
    # جلب الأنواع الفرعية
    child_types = AccountType.objects.filter(parent=account_type).order_by("code")
    
    # إحصائيات
    accounts_count = len(related_accounts)
    children_count = child_types.count()
    
    context = {
        "account_type": account_type,
        "related_accounts": related_accounts,
        "child_types": child_types,
        "accounts_count": accounts_count,
        "children_count": children_count,
        "page_title": f"تفاصيل نوع الحساب: {account_type.name}",
        "page_subtitle": f"عرض بيانات وتصنيف نوع الحساب ({account_type.code})",
        "page_icon": "fas fa-layer-group",
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {"title": "الإدارة المالية", "url": reverse("financial:chart_of_accounts_list"), "icon": "fas fa-calculator"},
            {
                "title": "أنواع الحسابات",
                "url": reverse("financial:account_types_list"),
                "icon": "fas fa-layer-group",
            },
            {"title": account_type.name, "active": True},
        ],
        "header_buttons": [
            {
                "url": reverse("financial:account_types_list"),
                "icon": "fa-arrow-left",
                "text": "العودة لأنواع الحسابات",
                "class": "btn-secondary",
            },
            {
                "url": reverse("financial:chart_of_accounts_list"),
                "icon": "fa-sitemap",
                "text": "دليل الحسابات",
                "class": "btn-primary",
            },
        ],
    }
    return render(request, "financial/accounts/account_types_detail.html", context)


@login_required
def account_types_create(request):
    """أنواع الحسابات هي معايير نظامية للقراءة فقط"""
    messages.info(request, "أنواع الحسابات هي معايير وتصنيفات نظامية أساسية للقراءة فقط.")
    return redirect("financial:account_types_list")


@login_required
def account_types_edit(request, pk):
    """أنواع الحسابات هي معايير نظامية للقراءة فقط"""
    messages.info(request, "أنواع الحسابات هي معايير وتصنيفات نظامية أساسية للقراءة فقط.")
    return redirect("financial:account_types_list")


@login_required
def account_types_delete(request, pk):
    """أنواع الحسابات هي معايير نظامية للقراءة فقط"""
    messages.warning(request, "لا يمكن حذف أنواع الحسابات الأساسية لأنها معايير نظامية للقراءة فقط.")
    return redirect("financial:account_types_list")

    context = {
        "page_title": f"حذف نوع حساب: {account_type.name}",
        "page_icon": "fas fa-times-circle",
    }
    return render(request, "financial/accounts/account_types_delete.html", context)


def get_account_transactions(account, limit=50, transaction_type="all"):
    """
    جلب حركات الحساب بطريقة ذكية حسب نوع الحساب
    """
    transactions = []

    if account.is_leaf:
        # جلب جميع القيود للحساب النهائي
        all_journal_lines = JournalEntryLine.objects.filter(account=account)

        # جلب جميع القيود بغض النظر عن الحالة
        transactions = list(
            all_journal_lines.select_related("journal_entry").order_by(
                "-journal_entry__date", "-id"
            )[:limit]
        )

        # إضافة حركات الخزن إذا كان حساب نقدي/بنكي (تم إزالة CashMovement)
        if account.is_cash_account or account.is_bank_account:
            try:
                # البحث في القيود المحاسبية المرتبطة بالحساب
                from ..models.journal_entry import JournalEntry

                journal_entries = (
                    JournalEntry.objects.filter(lines__account=account, status="posted")
                    .distinct()
                    .order_by("-date")[: limit // 2]
                )

                # دمج الحركات (سيتم تطويرها لاحقاً)
                # transactions = merge_transactions(journal_lines, cash_movements)
            except ImportError:
                pass

    else:
        # حساب أب: جلب حركات جميع الأحفاد النهائيين
        leaf_accounts = account.get_leaf_descendants(include_self=True)

        if leaf_accounts:
            # جلب جميع القيود للأحفاد
            all_lines = JournalEntryLine.objects.filter(account__in=leaf_accounts)

            # جلب جميع القيود بغض النظر عن الحالة
            transactions = list(
                all_lines.select_related("journal_entry", "account").order_by(
                    "-journal_entry__date", "-id"
                )[:limit]
            )

    return transactions


def get_account_analytics(account, period_days=30):
    """
    تحليلات متقدمة للحساب
    """
    from datetime import datetime, timedelta
    from decimal import Decimal

    end_date = datetime.now().date()
    start_date = end_date - timedelta(days=period_days)

    # جلب ملخص المعاملات
    summary = account.get_transactions_summary(date_from=start_date, date_to=end_date)

    # حساب الرصيد الحالي
    current_balance = account.get_balance()

    # حساب الرصيد في بداية الفترة
    previous_balance = account.get_balance(date_to=start_date)

    analytics = {
        "current_balance": current_balance,
        "previous_balance": previous_balance,
        "balance_change": current_balance - previous_balance,
        "total_debit": summary["total_debit"],
        "total_credit": summary["total_credit"],
        "transaction_count": summary["transaction_count"],
        "accounts_included": summary["accounts_included"],
        "period_days": period_days,
        "avg_daily_transactions": summary["transaction_count"] / period_days
        if period_days > 0
        else 0,
    }

    # تحديد اتجاه التغيير
    if analytics["balance_change"] > 0:
        analytics["trend"] = "positive"
        analytics["trend_icon"] = "fa-arrow-up"
        analytics["trend_color"] = "success"
    elif analytics["balance_change"] < 0:
        analytics["trend"] = "negative"
        analytics["trend_icon"] = "fa-arrow-down"
        analytics["trend_color"] = "danger"
    else:
        analytics["trend"] = "stable"
        analytics["trend_icon"] = "fa-minus"
        analytics["trend_color"] = "secondary"

    return analytics


# تم حذف account_detail - مكرر مع chart_of_accounts_detail

# تم حذف view account_create القديم - غير مستخدم
# استخدم chart_of_accounts_create بدلاً منه


@login_required
@require_permission('financial.change_chartofaccounts')
def account_edit(request, pk):
    """
    تعديل حساب مالي - استخدام النظام الجديد
    """
    account = get_object_or_404(ChartOfAccounts, pk=pk)

    if request.method == "POST":
        try:
            # تحديث بيانات الحساب
            account.name = request.POST.get("name")
            account.code = request.POST.get("code")
            account.description = request.POST.get("description", "")

            # تحديث نوع الحساب
            account_type_id = request.POST.get("account_type")
            if account_type_id:
                account.account_type = AccountType.objects.get(id=account_type_id)

            # تحديث الحساب الأب
            parent_id = request.POST.get("parent")
            if parent_id:
                account.parent = ChartOfAccounts.objects.get(id=parent_id)
            else:
                account.parent = None

            # الرصيد الافتتاحي محوكم وثابت بعد التأسيس، ولا يُعدل مباشرة على الموديل لحماية دفتر الأستاذ العام
            # إذا لم تكن هناك أي قيود مرحلة على الحساب، يُسمح بتصحيح القيمة التأسيسية الأولية
            if not account.journal_lines.filter(journal_entry__status='posted').exists():
                opening_balance = request.POST.get("opening_balance")
                if opening_balance:
                    account.opening_balance = Decimal(opening_balance)
                opening_balance_date = request.POST.get("opening_balance_date")
                if opening_balance_date:
                    account.opening_balance_date = opening_balance_date

            # تحديث الخصائص
            account.is_cash_account = request.POST.get("is_cash_account") == "on"
            account.is_bank_account = request.POST.get("is_bank_account") == "on"
            account.is_active = request.POST.get("is_active", "on") == "on"
            
            # تحديث المعلومات البنكية
            account.bank_name = request.POST.get("bank_name", "").strip()
            account.account_number = request.POST.get("account_number", "").strip()
            account.iban = request.POST.get("iban", "").strip()
            account.swift_code = request.POST.get("swift_code", "").strip()

            account.save()
            messages.success(request, f'تم تعديل الحساب "{account.name}" بنجاح.')
            next_url = request.POST.get("next") or request.GET.get("next")
            if next_url:
                return redirect(next_url)
            if account.is_cash_account or account.is_bank_account:
                return redirect("financial:cash_account_movements", pk=account.pk)
            return redirect("financial:account_detail", pk=account.pk)
        except Exception as e:
            messages.error(request, f"خطأ في تعديل الحساب: {str(e)}")

    # تحميل البيانات المطلوبة
    account_types = AccountType.objects.filter(is_active=True).order_by("name")
    parent_accounts = (
        ChartOfAccounts.objects.filter(is_active=True)
        .exclude(id=account.id)
        .order_by("code")
    )

    context = {
        "account": account,
        "account_types": account_types,
        "parent_accounts": parent_accounts,
        "title": f"تعديل حساب: {account.name}",
        "page_title": f"تعديل حساب: {account.name}",
        "page_icon": "fas fa-edit",
        "header_buttons": [
            {
                "url": reverse("financial:chart_of_accounts_list"),
                "icon": "fa-arrow-left",
                "text": "العودة للقائمة",
                "class": "btn-secondary",
            }
        ],
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {
                "title": "دليل الحسابات",
                "url": reverse("financial:chart_of_accounts_list"),
                "icon": "fas fa-sitemap",
            },
            {"title": f"تعديل: {account.name}", "active": True},
        ],
    }

    return render(request, "financial/accounts/chart_of_accounts_form.html", context)


# تم حذف account_delete - مكرر مع chart_of_accounts_delete


@login_required
def bank_reconciliation_list(request):
    """
    عرض وحوكمة قائمة التسويات البنكية وكشوف الحسابات (Bank Statement Batches)
    """
    from financial.models.bank_reconciliation import BankStatementBatch

    if request.method == "POST":
        bank_account_id = request.POST.get('bank_account') or request.POST.get('bank_account_id')
        statement_date = request.POST.get('statement_date')
        opening_balance = Decimal(str(request.POST.get('opening_balance', '0.00') or '0.00'))
        closing_balance = Decimal(str(request.POST.get('closing_balance') or request.POST.get('bank_balance') or '0.00'))

        if not bank_account_id or not statement_date:
            messages.error(request, _("يرجى اختيار الحساب البنكي وتاريخ كشف الحساب."))
            return redirect("financial:bank_reconciliation_list")

        bank_account = get_object_or_404(ChartOfAccounts, pk=bank_account_id)

        # 1. رصيد البداية: استدعاؤه تلقائياً من آخر كشف أو إدخاله
        opening_balance_input = request.POST.get('opening_balance')
        if opening_balance_input and opening_balance_input.strip() != '':
            opening_balance = Decimal(str(opening_balance_input))
        else:
            last_batch = BankStatementBatch.objects.filter(bank_account=bank_account).order_by('-statement_date', '-id').first()
            opening_balance = last_batch.closing_balance if last_batch else Decimal('0.00')

        closing_balance_input = request.POST.get('closing_balance') or request.POST.get('bank_balance')
        closing_balance = Decimal(str(closing_balance_input or '0.00'))

        from core.services.sequence_service import SequenceService
        from core.enums.document_types import DocumentType
        batch_num = SequenceService.get_next_number(DocumentType.BANK_RECONCILIATION, date=statement_date)

        batch = BankStatementBatch.objects.create(
            batch_number=batch_num,
            bank_account=bank_account,
            statement_date=statement_date,
            opening_balance=opening_balance,
            closing_balance=closing_balance,
            status='imported',
            created_by=request.user
        )

        statement_file = request.FILES.get("statement_file")
        if statement_file:
            try:
                file_content = statement_file.read()
                from financial.services.bank_reconciliation_service import SmartBankStatementParser, BankReconciliationService
                from financial.models.bank_reconciliation import BankStatementLine
                import hashlib

                col_map = {
                    'date_col': request.POST.get('col_date'),
                    'ref_col': request.POST.get('col_ref'),
                    'desc_col': request.POST.get('col_desc'),
                    'debit_col': request.POST.get('col_debit'),
                    'credit_col': request.POST.get('col_credit'),
                    'invert_directions': bool(request.POST.get('invert_directions')),
                }

                raw_lines = SmartBankStatementParser.parse(file_content, column_mapping=col_map)

                # حساب أعداد البنود المطابقة المحفوظة مسبقاً بالتبويب الثاني
                preserved_matched_count = batch.lines.filter(is_matched=True).count()

                # حماية البنود المطابقة بالتبويب الثاني ومسح البنود المعلقة بالتبويب الأول فقط لإعادة تحديثها
                batch.lines.filter(is_matched=False).delete()

                added_count = 0
                net_movement = Decimal('0.00')
                for idx, line_data in enumerate(raw_lines, start=1):
                    deb = Decimal(str(line_data.get('debit', '0.00')))
                    cred = Decimal(str(line_data.get('credit', '0.00')))
                    raw_hash = f"{batch.id}_{batch.bank_account_id}_{idx}_{line_data.get('transaction_date', batch.statement_date)}_{line_data.get('reference_number', '')}_{deb}_{cred}_{line_data.get('description', '')[:30]}"
                    l_hash = hashlib.sha256(raw_hash.encode('utf-8')).hexdigest()
                    BankStatementLine.objects.create(
                        batch=batch,
                        transaction_date=line_data.get('transaction_date', batch.statement_date),
                        reference_number=line_data.get('reference_number', ''),
                        description=line_data.get('description', ''),
                        debit=deb,
                        credit=cred,
                        line_hash=l_hash,
                        is_matched=False
                    )
                    added_count += 1
                    net_movement += (deb - cred)

                # احتساب رصيد النهاية تلقائياً إن لم يقم المستخدم بإدخاله يدويًا وكانت هناك بنود مستوردة
                if closing_balance == Decimal('0.00') and added_count > 0:
                    batch.closing_balance = batch.opening_balance + net_movement
                    batch.save(update_fields=['closing_balance'])

                if added_count > 0:
                    if preserved_matched_count > 0:
                        messages.success(
                            request,
                            _("تم تحديث كشف الحساب رقم {} بنجاح: تم استيراد وتحديث {} بنداً معلقاً بالتبويب الأول، وحفظ وتأمين {} بنداً مطابقاً بالتبويب الثاني.").format(
                                batch.batch_number, added_count, preserved_matched_count
                            )
                        )
                    else:
                        messages.success(
                            request,
                            _("تم استيراد وتحديث {} بنداً بنكياً معلقاً بنجاح بالتبويب الأول.").format(added_count)
                        )
                else:
                    messages.success(request, _("تم تحديث التسوية البنكية رقم {} بنجاح.").format(batch.batch_number))
            except Exception as e:
                messages.warning(request, _("تم إنشاء التسوية ولكن حدث خطأ في معالجة الملف: {}").format(str(e)))
        else:
            messages.success(request, _("تم إنشاء دفعة كشف الحساب البنكي رقم {} بنجاح.").format(batch.batch_number))

        return redirect("financial:bank_reconciliation_detail", pk=batch.id)

    # GET Query & Filtering
    qs = BankStatementBatch.objects.select_related('bank_account', 'created_by').order_by('-statement_date', '-id')

    search_query = request.GET.get('search', '').strip()
    selected_account = request.GET.get('bank_account', '').strip()
    selected_status = request.GET.get('status', '').strip()

    if search_query:
        qs = qs.filter(
            Q(batch_number__icontains=search_query) |
            Q(bank_account__name__icontains=search_query) |
            Q(bank_account__code__icontains=search_query)
        )

    if selected_account:
        qs = qs.filter(bank_account_id=selected_account)

    if selected_status:
        qs = qs.filter(status=selected_status)

    # KPI Statistics
    total_count = qs.count()
    imported_count = qs.filter(status='imported').count()
    reconciling_count = qs.filter(status='reconciling').count()
    completed_count = qs.filter(status='completed').count()

    # SSR Pagination
    from core.utils import paginate_queryset
    pagination_context = paginate_queryset(qs, request, default_per_page=25)
    page_obj = pagination_context["page_obj"]

    accounts = list(ChartOfAccounts.objects.filter(is_active=True, is_leaf=True))
    for acc in accounts:
        last_b = BankStatementBatch.objects.filter(bank_account=acc).order_by('-statement_date', '-id').first()
        acc.last_closing_balance = last_b.closing_balance if last_b else Decimal('0.00')

    breadcrumb_items = [
        {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
        {'title': _('الخزينة والمالية'), 'url': reverse('financial:cash_accounts_list'), 'icon': 'fa-landmark'},
        {'title': _('التسويات البنكية'), 'active': True}
    ]

    header_buttons = [
        {
            'text': _('إضافة تسوية جديدة'),
            'icon': 'fa-plus',
            'class': 'btn-primary',
            'toggle': 'modal',
            'target': '#createReconciliationModal'
        }
    ]

    context = {
        "page_title": _("التسويات البنكية وكشوف الحسابات"),
        "title": _("التسويات البنكية"),
        "breadcrumb_items": breadcrumb_items,
        "header_buttons": header_buttons,
        "page_obj": page_obj,
        "accounts": accounts,
        "total_count": total_count,
        "imported_count": imported_count,
        "reconciling_count": reconciling_count,
        "completed_count": completed_count,
        "search_query": search_query,
        "selected_account": selected_account,
        "selected_status": selected_status,
    }

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.GET.get('ajax') == '1':
        from django.template.loader import render_to_string
        table_html = render_to_string("financial/banking/partials/bank_reconciliation_table_partial.html", context, request=request)
        pagination_html = render_to_string("partials/pagination.html", context, request=request)
        return JsonResponse({
            "table_html": table_html,
            "pagination_html": pagination_html,
            "status": "success"
        })

    return render(request, "financial/banking/bank_reconciliation_list.html", context)


@login_required
def bank_reconciliation_detail(request, pk):
    """
    عرض تفاصيل الدفعة البنكية والمطابقات والمؤشرات المزدوجة (Phase 1 Split Workspace)
    """
    from financial.models.bank_reconciliation import BankStatementBatch, BankStatementLine
    from financial.services.bank_reconciliation_service import BankReconciliationService, BankCandidateEngine
    from financial.models.chart_of_accounts import ChartOfAccounts
    from financial.models.cost_center import CostCenter

    batch = get_object_or_404(BankStatementBatch.objects.select_related('bank_account', 'created_by'), pk=pk)

    # تشغيل المطابقة الآلية أو رفع بنود كشف الحساب أو التخصيص عبر POST
    if request.method == "POST":
        action = request.POST.get("action")

        if action == "match_selected":
            stmt_line_id = request.POST.get("statement_line_id")
            journal_line_id = request.POST.get("journal_line_id")
            allocated_amount = request.POST.get("allocated_amount")
            try:
                alloc = BankReconciliationService.create_allocation(
                    stmt_line_id=int(stmt_line_id),
                    journal_line_id=int(journal_line_id),
                    allocated_amount=Decimal(allocated_amount) if allocated_amount else None,
                    user=request.user
                )
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'status': 'success', 'message': _("تم تخصيص المطابقة بنجاح."), 'allocation_id': alloc.id})
                messages.success(request, _("تم تخصيص المطابقة بنجاح."))
            except Exception as e:
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
                messages.error(request, str(e))
            return redirect("financial:bank_reconciliation_detail", pk=batch.id)

        elif action == "remove_allocation":
            allocation_id = request.POST.get("allocation_id")
            try:
                BankReconciliationService.remove_allocation(int(allocation_id), user=request.user)
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'status': 'success', 'message': _("تم فك التخصيص وإعادة البند بنجاح.")})
                messages.success(request, _("تم فك التخصيص وإعادة البند بنجاح."))
            except Exception as e:
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
                messages.error(request, str(e))
            return redirect("financial:bank_reconciliation_detail", pk=batch.id)

        elif action == "create_direct_entry":
            stmt_line_id = request.POST.get("statement_line_id")
            expense_acc_id = request.POST.get("expense_account_id")
            amount = request.POST.get("amount")
            desc = request.POST.get("description")
            cc_id = request.POST.get("cost_center_id")
            try:
                alloc = BankReconciliationService.create_direct_bank_adjustment(
                    batch_id=batch.id,
                    stmt_line_id=int(stmt_line_id),
                    expense_account_id=int(expense_acc_id),
                    amount=Decimal(amount),
                    description=desc,
                    user=request.user,
                    cost_center_id=int(cc_id) if cc_id else None
                )
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'status': 'success', 'message': _("تم إنشاء قيد المصروفات وتأكيد المطابقة الفورية بنجاح."), 'allocation_id': alloc.id})
                messages.success(request, _("تم إنشاء قيد المصروفات وتأكيد المطابقة الفورية بنجاح."))
            except Exception as e:
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
                messages.error(request, str(e))
            return redirect("financial:bank_reconciliation_detail", pk=batch.id)

        elif action == "upload_lines":
            statement_file = request.FILES.get("statement_file")
            if statement_file:
                file_content = statement_file.read()
                from financial.services.bank_reconciliation_service import SmartBankStatementParser
                import hashlib

                col_map = {
                    'date_col': request.POST.get('col_date'),
                    'ref_col': request.POST.get('col_ref'),
                    'desc_col': request.POST.get('col_desc'),
                    'debit_col': request.POST.get('col_debit'),
                    'credit_col': request.POST.get('col_credit'),
                    'invert_directions': bool(request.POST.get('invert_directions')),
                }

                raw_lines = SmartBankStatementParser.parse(file_content, column_mapping=col_map)
                
                # مسح البنود غير المطابقة القديمة لعدم تكرار البنود عند إعادة رفع كشف الحساب
                batch.lines.filter(is_matched=False).delete()

                added_count = 0
                for idx, line_data in enumerate(raw_lines, start=1):
                    deb = Decimal(str(line_data.get('debit', '0.00')))
                    cred = Decimal(str(line_data.get('credit', '0.00')))
                    raw_hash = f"{batch.id}_{batch.bank_account_id}_{idx}_{line_data.get('transaction_date', batch.statement_date)}_{line_data.get('reference_number', '')}_{deb}_{cred}_{line_data.get('description', '')[:30]}"
                    l_hash = hashlib.sha256(raw_hash.encode('utf-8')).hexdigest()
                    BankStatementLine.objects.create(
                        batch=batch,
                        transaction_date=line_data.get('transaction_date', batch.statement_date),
                        reference_number=line_data.get('reference_number', ''),
                        description=line_data.get('description', ''),
                        debit=deb,
                        credit=cred,
                        line_hash=l_hash,
                        is_matched=False
                    )
                    added_count += 1
                if added_count > 0:
                    messages.success(request, _("تم استخراج وتحديث {} بنود كشف حساب بنجاح.").format(added_count))
                else:
                    messages.warning(request, _("لم يتم استخراج بنود جديدة من الملف المرفوع. تأكد من احتواء الملف على معاملات بنكية."))
            return redirect("financial:bank_reconciliation_detail", pk=batch.id)

    # حساب ملخص معادلة التسوية البنكية الرسمية
    reconcil_summary = BankReconciliationService.calculate_reconciliation_summary(batch.id)

    # جلب سطور البنك المرفوعة
    lines_qs = list(batch.lines.prefetch_related('allocations__journal_line__journal_entry').all())

    # فحص واكتشاف اشتباه المعاملات المسواة مسبقاً بنفس الرقم المرجعي والمبلغ (Smart Audit Duplicate Suspicion Guard)
    for line in lines_qs:
        line.is_duplicate_suspicion = False
        line.suspicion_batch_number = None
        if not line.is_matched and line.reference_number and line.reference_number.strip():
            ref = line.reference_number.strip()
            amt = line.debit if line.debit > 0 else line.credit
            prev_match = BankStatementLine.objects.filter(
                batch__bank_account=batch.bank_account,
                is_matched=True,
                reference_number__iexact=ref
            ).filter(
                Q(debit=amt) | Q(credit=amt)
            ).exclude(id=line.id).select_related('batch').first()

            if prev_match:
                line.is_duplicate_suspicion = True
                line.suspicion_batch_number = prev_match.batch.batch_number

    # جلب كافة حركات الشركة المعلقة الخاصة بهذا الحساب البنكي (مدين ودائن غير مطابقة)
    company_uncleared_lines = BankCandidateEngine.get_all_uncleared_candidates(batch.bank_account, limit=300)

    # تصفية وتحجيم الحسابات المقابلة المتاحة للتسويات المباشرة (مصروفات، إيرادات، عمولات، وفوائد)
    expense_accounts = ChartOfAccounts.objects.filter(
        is_active=True,
        is_leaf=True
    ).filter(
        Q(account_type__category__in=['expense', 'revenue']) |
        Q(account_type__name__icontains='مصروف') |
        Q(account_type__name__icontains='إيراد') |
        Q(account_type__name__icontains='Expense') |
        Q(account_type__name__icontains='Revenue') |
        Q(code__startswith='5') |
        Q(code__startswith='4') |
        Q(name__icontains='مصاريف') |
        Q(name__icontains='مصروف') |
        Q(name__icontains='عمول') |
        Q(name__icontains='فائدة') |
        Q(name__icontains='فوائد') |
        Q(name__icontains='فروق') |
        Q(name__icontains='رسوم') |
        Q(name__icontains='خدمات')
    ).order_by('code').distinct()[:300]

    cost_centers = CostCenter.objects.filter(is_active=True).order_by('code') if hasattr(CostCenter, 'is_active') else CostCenter.objects.all()[:50]

    context = {
        'batch': batch,
        'lines': lines_qs,
        'company_lines': company_uncleared_lines,
        'summary': reconcil_summary,
        'expense_accounts': expense_accounts,
        'cost_centers': cost_centers,
        'page_title': _("تفاصيل التسوية البنكية - {}").format(batch.batch_number),
        'page_subtitle': _("مراجعة ومطابقة سطور كشف البنك مع حركات الدفتر العام"),
        'page_icon': "fas fa-file-invoice-dollar",
        'breadcrumb_items': [
            {'title': _("الرئيسية"), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _("الخزينة والمالية"), 'url': reverse('financial:cash_accounts_list'), 'icon': 'fa-landmark'},
            {'title': _("التسويات البنكية"), 'url': reverse('financial:bank_reconciliation_list'), 'icon': 'fa-university'},
            {'title': batch.bank_account.name, 'url': f"{reverse('financial:bank_reconciliation_list')}?bank_account={batch.bank_account.id}", 'icon': 'fa-building-columns'},
            {'title': batch.batch_number, 'active': True}
        ],
        'header_buttons': [
            {
                'toggle': 'modal',
                'target': '#uploadLinesModal',
                'icon': 'fa-file-upload',
                'text': _("رفع كشف حساب (CSV/Excel)"),
                'class': 'btn-primary',
            }
        ]
    }
    return render(request, 'financial/banking/bank_reconciliation_detail.html', context)



@login_required
def enhanced_balances_list(request):
    """
    عرض قائمة الأرصدة المحسنة
    """
    try:
        from financial.services.enhanced_balance_service import EnhancedBalanceService

        service = EnhancedBalanceService()
        balances = service.get_all_balances()
    except ImportError as e:
        balances = []
        messages.warning(request, f"خدمة الأرصدة المحسنة غير متاحة حالياً: {str(e)}")

    # حساب الإحصائيات
    bank_accounts_count = sum(1 for b in balances if b.get("is_bank_account", False))
    cash_accounts_count = sum(1 for b in balances if b.get("is_cash_account", False))
    other_accounts_count = len(balances) - bank_accounts_count - cash_accounts_count

    context = {
        "balances": balances,
        "bank_accounts_count": bank_accounts_count,
        "cash_accounts_count": cash_accounts_count,
        "other_accounts_count": other_accounts_count,
        "page_title": "الأرصدة المحسنة",
        "page_subtitle": "عرض وإدارة أرصدة الحسابات المالية المحسنة",
        "page_icon": "fas fa-balance-scale",
        "header_buttons": [
            {
                "form_id": "refresh-form",
                "icon": "fa-sync-alt",
                "text": "تحديث الأرصدة",
                "class": "btn-primary",
            },
            {
                "url": reverse("financial:enhanced_balances_audit"),
                "icon": "fa-search",
                "text": "مراجعة الأرصدة",
                "class": "btn-outline-info",
            },
        ],
        "breadcrumb_items": [
            {"title": "الرئيسية", "url": reverse("core:dashboard"), "icon": "fas fa-home"},
            {"title": "الإدارة المالية", "url": "#", "icon": "fas fa-money-bill-wave"},
            {"title": "الأرصدة المحسنة", "active": True},
        ],
    }
    return render(request, "financial/accounts/enhanced_balances_list.html", context)


@login_required
def enhanced_balances_refresh(request):
    """
    تحديث الأرصدة المحسنة
    """
    if request.method == "POST":
        try:
            from financial.services.enhanced_balance_service import EnhancedBalanceService

            service = EnhancedBalanceService()
            results = service.bulk_refresh_balances()

            messages.success(request, f'تم تحديث {results["success"]} رصيد بنجاح.')
            if results["failed"] > 0:
                messages.warning(request, f'فشل في تحديث {results["failed"]} رصيد.')

        except ImportError as e:
            messages.error(request, f"خدمة الأرصدة المحسنة غير متاحة حالياً: {str(e)}")
        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء تحديث الأرصدة: {str(e)}")

    return redirect("financial:enhanced_balances_list")


@login_required
def enhanced_balances_audit(request):
    """
    مراجعة الأرصدة المحسنة
    """
    try:
        from financial.services.enhanced_balance_service import EnhancedBalanceService

        service = EnhancedBalanceService()
        audit_results = []  # يمكن إضافة منطق المراجعة هنا لاحقاً

        messages.info(request, "ميزة مراجعة الأرصدة تحت التطوير.")

    except ImportError as e:
        messages.error(request, f"خدمة الأرصدة المحسنة غير متاحة حالياً: {str(e)}")
    except Exception as e:
        messages.error(request, f"حدث خطأ أثناء مراجعة الأرصدة: {str(e)}")

    return redirect("financial:enhanced_balances_list")


@login_required
def cash_account_movements(request, pk):
    """
    عرض حركات حساب خزن معين من القيود المحاسبية
    """
    account = get_object_or_404(ChartOfAccounts, pk=pk)

    # فحص السرية التامة والحجب (Stealth 404)
    if not request.user.is_superuser and not getattr(request.user, "is_admin", False):
        from financial.services.treasury_security_service import TreasurySecurityService
        if not TreasurySecurityService.get_user_accessible_treasuries(request.user, action="any").filter(id=account.id).exists():
            from django.http import Http404
            raise Http404("الحساب غير موجود أو غير مصرح لك بالوصول إليه.")

    # التحقق من أن الحساب نقدي أو بنكي
    if not (account.is_cash_account or account.is_bank_account):
        messages.error(request, "هذا الحساب ليس حساباً نقدياً أو بنكياً")
        return redirect("financial:cash_and_bank_accounts_list")

    # جلب حركات الحساب من القيود المحاسبية المرحلة فقط (من الأقدم للأحدث لحساب الرصيد)
    movements = (
        JournalEntryLine.objects.filter(account=account, journal_entry__status='posted')
        .select_related(
            "journal_entry", 
            "journal_entry__financial_category",
            "journal_entry__financial_subcategory",
            "journal_entry__financial_subcategory__parent_category"
        )
        .order_by("journal_entry__date", "id")  # من الأقدم للأحدث
    )

    # الفلترة
    date_from = request.GET.get("date_from")
    date_to = request.GET.get("date_to")
    search = request.GET.get("search", "").strip()
    category_filter = request.GET.get("category")
    cashier_filter = request.GET.get("cashier")

    if cashier_filter:
        movements = movements.filter(journal_entry__created_by_id=cashier_filter)

    if date_from:
        movements = movements.filter(journal_entry__date__gte=date_from)
    if date_to:
        movements = movements.filter(journal_entry__date__lte=date_to)
    if search:
        from django.db import models

        movements = movements.filter(
            models.Q(journal_entry__description__icontains=search)
            | models.Q(journal_entry__reference__icontains=search)
            | models.Q(description__icontains=search)
        )
    if category_filter:
        movements = movements.filter(journal_entry__financial_category_id=category_filter)

    # حساب الرصيد الافتتاحي (قبل الفلترة)
    opening_balance = Decimal("0.00")
    opening_foreign_balance = Decimal("0.00")
    if date_from:
        # حساب الرصيد من بداية الحساب حتى تاريخ البداية
        from django.db.models import Sum
        opening_movements = JournalEntryLine.objects.filter(
            account=account,
            journal_entry__status='posted',
            journal_entry__date__lt=date_from
        )
        opening_debit = opening_movements.aggregate(Sum("debit"))["debit__sum"] or Decimal("0.00")
        opening_credit = opening_movements.aggregate(Sum("credit"))["credit__sum"] or Decimal("0.00")
        opening_balance = opening_debit - opening_credit

        if account.is_foreign_currency:
            op_f_deb = opening_movements.aggregate(Sum("foreign_debit"))["foreign_debit__sum"] or Decimal("0.00")
            op_tx_deb = opening_movements.aggregate(Sum("transaction_debit"))["transaction_debit__sum"] or Decimal("0.00")
            eff_op_f_deb = op_f_deb if op_f_deb != Decimal("0.00") else op_tx_deb

            op_f_crd = opening_movements.aggregate(Sum("foreign_credit"))["foreign_credit__sum"] or Decimal("0.00")
            op_tx_crd = opening_movements.aggregate(Sum("transaction_credit"))["transaction_credit__sum"] or Decimal("0.00")
            eff_op_f_crd = op_f_crd if op_f_crd != Decimal("0.00") else op_tx_crd

            opening_foreign_balance = eff_op_f_deb - eff_op_f_crd
        else:
            opening_foreign_balance = opening_balance

    from financial.services.exchange_rate_service import ExchangeRateService
    if account.is_foreign_currency:
        try:
            spot_rate = ExchangeRateService.get_rate(account.currency_code, "EGP")
        except Exception:
            spot_rate = Decimal("1.000000")
    else:
        spot_rate = Decimal("1.000000")

    # حساب الرصيد التراكمي لكل حركة (من الأقدم للأحدث)
    running_balance = opening_balance
    running_foreign_balance = opening_foreign_balance
    movements_with_balance = []

    for movement in movements:
        movement_effect = (movement.debit or 0) - (movement.credit or 0)
        running_balance += movement_effect
        movement.running_balance = running_balance

        f_deb = movement.foreign_debit or movement.transaction_debit or 0
        f_crd = movement.foreign_credit or movement.transaction_credit or 0
        movement_f_effect = f_deb - f_crd
        running_foreign_balance += movement_f_effect
        movement.running_foreign_balance = running_foreign_balance

        if account.is_foreign_currency:
            if f_deb > 0:
                if movement.debit and movement.debit != f_deb:
                    movement.base_debit_eq = movement.debit
                else:
                    movement.base_debit_eq = (Decimal(str(f_deb)) * spot_rate).quantize(Decimal("0.01"))
            else:
                movement.base_debit_eq = Decimal("0.00")

            if f_crd > 0:
                if movement.credit and movement.credit != f_crd:
                    movement.base_credit_eq = movement.credit
                else:
                    movement.base_credit_eq = (Decimal(str(f_crd)) * spot_rate).quantize(Decimal("0.01"))
            else:
                movement.base_credit_eq = Decimal("0.00")

        movements_with_balance.append(movement)
    
    movements_with_balance.reverse()

    # التصدير الموحد لحركات الخزينة/الحساب البنكي إلى ملف Excel
    if request.GET.get('export') == 'excel':
        from utils.export import export_queryset_to_excel
        from core.utils import get_default_currency

        curr_symbol = account.currency_symbol if account.is_foreign_currency else get_default_currency()

        return export_queryset_to_excel(
            movements_with_balance,
            filename="treasury_movements_export.xlsx",
            fields=["date", "reference", "description", "category", "debit", "credit", "balance", "status"],
            headers=["التاريخ", "المرجع", "الوصف", "التصنيف", f"مدين ({curr_symbol})", f"دائن ({curr_symbol})", f"الرصيد ({curr_symbol})", "الحالة"],
            annotations={
                "date": lambda obj: obj.journal_entry.date if obj.journal_entry else "",
                "reference": lambda obj: (obj.journal_entry.reference or obj.journal_entry.number) if obj.journal_entry else "",
                "description": lambda obj: obj.journal_entry.description if obj.journal_entry else "",
                "category": lambda obj: (
                    obj.journal_entry.financial_subcategory.name if obj.journal_entry.financial_subcategory
                    else (obj.journal_entry.financial_category.name if obj.journal_entry.financial_category else "-")
                ) if obj.journal_entry else "-",
                "debit": lambda obj: float(obj.foreign_debit or obj.transaction_debit or 0) if account.is_foreign_currency else float(obj.debit or 0),
                "credit": lambda obj: float(obj.foreign_credit or obj.transaction_credit or 0) if account.is_foreign_currency else float(obj.credit or 0),
                "balance": lambda obj: float(getattr(obj, 'running_foreign_balance', 0) or 0) if account.is_foreign_currency else float(getattr(obj, 'running_balance', 0) or 0),
                "status": lambda obj: "مرحل" if (obj.journal_entry and obj.journal_entry.status == 'posted') else ("مسودة" if (obj.journal_entry and obj.journal_entry.status == 'draft') else (obj.journal_entry.get_status_display() if obj.journal_entry else "مرحل")),
            }
        )

    from core.utils import paginate_queryset
    pagination_context = paginate_queryset(movements_with_balance, request, default_per_page=25)
    page_obj = pagination_context["page_obj"]

    from django.db.models import Sum

    all_account_lines = JournalEntryLine.objects.filter(account=account, journal_entry__status='posted')
    all_debit = all_account_lines.aggregate(Sum("debit"))["debit__sum"] or Decimal("0.00")
    all_credit = all_account_lines.aggregate(Sum("credit"))["credit__sum"] or Decimal("0.00")

    all_f_debit = all_account_lines.aggregate(Sum("foreign_debit"))["foreign_debit__sum"] or Decimal("0.00")
    all_tx_debit = all_account_lines.aggregate(Sum("transaction_debit"))["transaction_debit__sum"] or Decimal("0.00")
    effective_f_debit = all_f_debit if all_f_debit != Decimal("0.00") else all_tx_debit

    all_f_credit = all_account_lines.aggregate(Sum("foreign_credit"))["foreign_credit__sum"] or Decimal("0.00")
    all_tx_credit = all_account_lines.aggregate(Sum("transaction_credit"))["transaction_credit__sum"] or Decimal("0.00")
    effective_f_credit = all_f_credit if all_f_credit != Decimal("0.00") else all_tx_credit

    current_base_balance = all_debit - all_credit
    if account.is_foreign_currency:
        current_foreign_balance = effective_f_debit - effective_f_credit
        calculated_base_eq = (current_foreign_balance * spot_rate).quantize(Decimal("0.01"))
    else:
        current_foreign_balance = current_base_balance
        calculated_base_eq = current_base_balance

    import datetime
    from financial.models.fiscal_year import FiscalYear

    current_fy = FiscalYear.objects.filter(status='open').order_by('-start_date').first()
    if not current_fy:
        current_fy = FiscalYear.objects.order_by('-start_date').first()

    # إذا لم يحدد المستخدم فلتراً للتاريخ، نقوم بحساب مقبوضات ومدفوعات السنة المالية الحالية افتراضياً للكروت
    if not date_from:
        if current_fy:
            card_movements = movements.filter(
                journal_entry__date__gte=current_fy.start_date,
                journal_entry__date__lte=current_fy.end_date
            )
            card_fy_name = current_fy.name or current_fy.year_code
        else:
            today = datetime.date.today()
            year_start = datetime.date(today.year, 1, 1)
            card_movements = movements.filter(journal_entry__date__gte=year_start)
            card_fy_name = f"سنة {today.year}"
    else:
        card_movements = movements
        card_fy_name = None

    if account.is_foreign_currency:
        f_debit_sum = card_movements.aggregate(Sum("foreign_debit"))["foreign_debit__sum"] or 0
        f_tx_debit_sum = card_movements.aggregate(Sum("transaction_debit"))["transaction_debit__sum"] or 0
        total_debit = f_debit_sum or f_tx_debit_sum or 0

        f_credit_sum = card_movements.aggregate(Sum("foreign_credit"))["foreign_credit__sum"] or 0
        f_tx_credit_sum = card_movements.aggregate(Sum("transaction_credit"))["transaction_credit__sum"] or 0
        total_credit = f_credit_sum or f_tx_credit_sum or 0
    else:
        total_debit = card_movements.aggregate(Sum("debit"))["debit__sum"] or 0
        total_credit = card_movements.aggregate(Sum("credit"))["credit__sum"] or 0

    from financial.models import FinancialCategory
    categories = FinancialCategory.objects.filter(is_active=True).order_by('display_order', 'name')
    
    from core.utils import get_default_currency
    currency_symbol = get_default_currency()
    
    if account.is_cash_account:
        account_icon = "fas fa-money-bill-wave"
        account_type = "حساب نقدي"
    elif account.is_bank_account:
        account_icon = "fas fa-university"
        account_type = "حساب بنكي"
    else:
        account_icon = "fas fa-landmark"
        account_type = "حساب آخر"
    
    # جلب أحدث دفعة تسوية بنكية للحساب إن وجدت
    latest_reconciliation = None
    if account.is_bank_account:
        from financial.models.bank_reconciliation import BankStatementBatch
        latest_reconciliation = BankStatementBatch.objects.filter(bank_account=account).order_by('-statement_date', '-id').first()

    header_buttons = []

    can_manage_treasury = request.user.is_superuser or getattr(request.user, "is_admin", False) or request.user.has_perm('financial.change_chartofaccounts')
    can_delete_treasury = request.user.is_superuser or getattr(request.user, "is_admin", False) or request.user.has_perm('financial.delete_chartofaccounts')
    can_transfer = can_manage_treasury or request.user.has_perm('financial.add_journalentry')

    from financial.services.treasury_security_service import TreasurySecurityService
    can_deposit = (
        request.user.is_superuser
        or request.user.has_perm('financial.add_income')
        or TreasurySecurityService.can_user_deposit(request.user, account.id)
    )
    can_disburse = (
        request.user.is_superuser
        or request.user.has_perm('financial.add_expense')
        or TreasurySecurityService.can_user_disburse(request.user, account.id)[0]
    )

    current_bal_val = current_foreign_balance if account.is_foreign_currency else current_base_balance
    is_zero_balance = abs(current_bal_val) <= Decimal("0.005")

    # إذا كانت الخزينة نشطة: تظهر كافة أزرار الإجراءات والمعاملات المالية المصرح بها
    if account.is_active:
        if account.is_bank_account and (request.user.is_superuser or request.user.has_perm('financial.view_bankreconciliation')):
            if latest_reconciliation:
                header_buttons.append({
                    "url": reverse("financial:bank_reconciliation_detail", args=[latest_reconciliation.id]),
                    "icon": "fa-sliders",
                    "text": "التسوية البنكية الحالية",
                    "class": "btn-primary me-2"
                })
            header_buttons.append({
                "url": f"{reverse('financial:bank_reconciliation_list')}?bank_account={account.id}",
                "icon": "fa-building-columns",
                "text": "التسويات البنكية",
                "class": "btn-outline-primary me-2"
            })

        if can_deposit:
            header_buttons.append({
                "onclick": "openIncomeModal()",
                "icon": "fa-plus-circle",
                "text": "إيراد",
                "class": "btn-success me-2"
            })

        if can_disburse:
            header_buttons.append({
                "onclick": "openExpenseModal()",
                "icon": "fa-minus-circle",
                "text": "مصروف",
                "class": "btn-danger me-2"
            })

        if can_transfer:
            header_buttons.append({
                "onclick": "openTransferModal()",
                "icon": "fa-exchange-alt",
                "text": "تحويل مبلغ",
                "class": "btn-info me-2"
            })

        if can_manage_treasury:
            header_buttons.append({
                "url": "#",
                "icon": "fa-ellipsis-v",
                "text": "",
                "class": "btn-outline-secondary",
                "id": "actions-menu-btn",
                "toggle": "modal",
                "target": "#actionsModal",
                "title": "خيارات وإجراءات إضافية",
            })

        header_badges = [
            {
                "icon": "fa-check-circle",
                "text": "نشطة",
                "class": "bg-success text-white px-3 py-2 fw-bold"
            }
        ]
    else:
        if can_manage_treasury:
            header_buttons.append({
                "url": "#",
                "icon": "fa-ellipsis-v",
                "text": "",
                "class": "btn-outline-secondary",
                "id": "actions-menu-btn",
                "toggle": "modal",
                "target": "#actionsModal",
                "title": "خيارات وإجراءات إضافية",
            })

        header_badges = [
            {
                "icon": "fa-ban",
                "text": "معطلة",
                "class": "bg-danger text-white px-3 py-2 fw-bold"
            }
        ]

    is_filtered = bool(date_from or date_to or search or category_filter)

    context = {
        "account": account,
        "movements": page_obj,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "current_balance": current_foreign_balance if account.is_foreign_currency else current_base_balance,
        "current_base_balance": current_base_balance,
        "calculated_base_eq": calculated_base_eq,
        "spot_rate": spot_rate,
        "account_currency_symbol": account.currency_symbol,
        "account_currency_code": account.currency_code,
        "opening_balance": opening_balance,
        "date_from": date_from,
        "date_to": date_to,
        "search": search,
        "category_filter": category_filter,
        "is_filtered": is_filtered,
        "card_fy_name": card_fy_name,
        "categories": categories,
        "currency_symbol": currency_symbol,
        "can_deposit": can_deposit,
        "can_disburse": can_disburse,
        "can_transfer": can_transfer,
        "accounts": TreasurySecurityService.get_user_accessible_treasuries(request.user, action="any"),
        "can_manage_treasury": can_manage_treasury,
        "can_delete_treasury": can_delete_treasury,
        "is_zero_balance": is_zero_balance,
        "can_view_journal_entry": (request.user.is_superuser or getattr(request.user, "is_admin", False) or request.user.has_perm('financial.view_journalentry')),
        "title": f"حركات {account.name}",
        "subtitle": f"{account_type} - {'نشطة' if account.is_active else 'معطلة'}",
        "icon": account_icon,
        "latest_reconciliation": latest_reconciliation,
        "header_buttons": header_buttons,
        "header_badges": header_badges,
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {"title": "الإدارة المالية", "url": "#", "icon": "fas fa-money-bill-wave"},
            {
                "title": "الحسابات النقدية",
                "url": reverse("financial:cash_and_bank_accounts_list"),
                "icon": "fas fa-money-bill-wave",
            },
            {"title": f"حركات {account.name}", "active": True},
        ],
    }

    return render(request, "financial/banking/cash_account_movements.html", context)


@login_required
@require_permission('financial.change_chartofaccounts')
def cash_account_edit(request, pk):
    """
    تعديل بيانات الخزينة أو الحساب البنكي بشاشة مخصصة وهادئة
    """
    from decimal import Decimal
    from django.core.cache import cache
    from financial.models import Currency, JournalEntryLine

    account = get_object_or_404(ChartOfAccounts, pk=pk)

    # التحقق من أن الحساب نقدي أو بنكي
    if not (account.is_cash_account or account.is_bank_account):
        messages.error(request, "هذا الحساب ليس خزينة أو حساباً بنكياً.")
        return redirect("financial:cash_and_bank_accounts_list")

    # التحقق من وجود قيود مرحلة لمنع التلاعب في الرصيد الافتتاحي والعملة
    has_transactions = JournalEntryLine.objects.filter(
        account=account, 
        journal_entry__status='posted'
    ).exists()

    if request.method == "POST":
        try:
            name = request.POST.get("name", "").strip()
            code = request.POST.get("code", "").strip()
            account_type_choice = request.POST.get("account_type_choice", "cash")
            description = request.POST.get("description", "").strip()
            notes = request.POST.get("notes", "").strip()
            is_active = request.POST.get("is_active") == "on"

            if not name:
                messages.error(request, "يرجى إدخال اسم الخزينة / الحساب البنكي.")
                return redirect("financial:cash_account_edit", pk=account.pk)

            # التحقق من عدم تكرار اسم الخزنة أو الحساب البنكي
            if account_type_choice == "bank":
                if ChartOfAccounts.objects.exclude(pk=account.pk).filter(is_bank_account=True, name__iexact=name).exists():
                    messages.error(request, f"اسم الحساب البنكي '{name}' مستخدم بالفعل لحساب آخر. يرجى اختيار اسم فريد.")
                    return redirect("financial:cash_account_edit", pk=account.pk)
            else:
                if ChartOfAccounts.objects.exclude(pk=account.pk).filter(is_cash_account=True, name__iexact=name).exists():
                    messages.error(request, f"اسم الخزنة '{name}' مستخدم بالفعل لخزينة أخرى. يرجى اختيار اسم فريد.")
                    return redirect("financial:cash_account_edit", pk=account.pk)

            # التحقق من تكرار الكود
            if code and ChartOfAccounts.objects.exclude(pk=account.pk).filter(code=code).exists():
                messages.error(request, f"كود الحساب '{code}' مستخدم بالفعل لحساب آخر.")
                return redirect("financial:cash_account_edit", pk=account.pk)

            account.name = name
            if code:
                account.code = code
            account.description = description
            account.notes = notes
            account.is_active = is_active

            # نوع الحساب
            if account_type_choice == "bank":
                account.is_bank_account = True
                account.is_cash_account = False
                account.bank_name = request.POST.get("bank_name", "").strip()
                account.account_number = request.POST.get("account_number", "").strip()
                account.iban = request.POST.get("iban", "").strip()
                account.swift_code = request.POST.get("swift_code", "").strip()
            else:
                account.is_cash_account = True
                account.is_bank_account = False
                account.bank_name = ""
                account.account_number = ""
                account.iban = ""
                account.swift_code = ""

            # العملة والرصيد الافتتاحي (يُسمح بتعديلها فقط إذا لم توجد قيود مسجلة)
            if not has_transactions:
                currency_id = request.POST.get("currency")
                if currency_id:
                    account.currency = Currency.objects.get(id=currency_id)
                else:
                    account.currency = None

                opening_bal_str = request.POST.get("opening_balance", "0").strip()
                account.opening_balance = Decimal(opening_bal_str) if opening_bal_str else Decimal("0.00")

                opening_date = request.POST.get("opening_balance_date")
                account.opening_balance_date = opening_date if opening_date else None

            account.save()

            # تفريغ الكاش المالي لتحديث كافة القوائم المنسدلة
            cache.delete('payment_accounts_data_v4')
            cache.delete('payment_accounts_data_v2')
            cache.delete('payment_accounts_data_v3')

            messages.success(request, f"تم تحديث بيانات '{account.name}' بنجاح.")
            return redirect("financial:cash_account_movements", pk=account.pk)

        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء حفظ البيانات: {str(e)}")

    currencies = Currency.objects.filter(is_active=True).order_by("code")

    account_type_label = "خزينة نقدية" if account.is_cash_account else "حساب بنكي"
    account_icon = "fas fa-money-bill-wave" if account.is_cash_account else "fas fa-university"

    context = {
        "account": account,
        "currencies": currencies,
        "has_transactions": has_transactions,
        "title": f"تعديل {account.name}",
        "subtitle": f"إدارة وتعديل بيانات {account_type_label}",
        "icon": account_icon,
        "header_buttons": [
            {
                "url": reverse("financial:cash_account_movements", args=[account.pk]),
                "icon": "fa-arrow-right",
                "text": "العودة للحركات",
                "class": "btn-secondary me-2",
            },
            {
                "url": f"{reverse('financial:treasury_assignments_list')}?treasury={account.id}",
                "icon": "fa-user-shield",
                "text": "إسناد الخزينة",
                "class": "btn-outline-info",
            }
        ],
        "breadcrumb_items": [
            {
                "title": "الرئيسية",
                "url": reverse("core:dashboard"),
                "icon": "fas fa-home",
            },
            {"title": "الإدارة المالية", "url": "#", "icon": "fas fa-money-bill-wave"},
            {
                "title": "الحسابات النقدية",
                "url": reverse("financial:cash_and_bank_accounts_list"),
                "icon": "fas fa-money-bill-wave",
            },
            {
                "title": f"حركات {account.name}",
                "url": reverse("financial:cash_account_movements", args=[account.pk]),
                "icon": account_icon,
            },
            {"title": f"تعديل {account.name}", "active": True},
        ],
    }

    return render(request, "financial/banking/cash_account_edit.html", context)


@login_required
@require_POST
@require_permission('financial.change_chartofaccounts')
def cash_account_toggle_active(request, pk):
    """
    تعطيل أو إعادة تفعيل الخزينة / الحساب البنكي مع معالجة قيود النموذج
    """
    from django.core.cache import cache
    from django.core.exceptions import ValidationError
    account = get_object_or_404(ChartOfAccounts, pk=pk)

    account.is_active = not account.is_active
    try:
        account.save(update_fields=['is_active'])

        # تفريغ كاش حسابات الدفع لتحديث القوائم المنسدلة فوراً
        cache.delete('payment_accounts_data_v4')
        cache.delete('payment_accounts_data_v2')
        cache.delete('payment_accounts_data_v3')

        status_text = "تفعيل" if account.is_active else "تعطيل"
        msg = f"تم {status_text} حساب/خزينة '{account.name}' بنجاح."
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"success": True, "message": msg, "is_active": account.is_active})
        messages.success(request, msg)
    except ValidationError as e:
        error_msg = e.messages[0] if hasattr(e, 'messages') and e.messages else str(e)
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"success": False, "error": error_msg, "message": error_msg}, status=400)
        messages.error(request, error_msg)
    except Exception as e:
        error_msg = str(e)
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"success": False, "error": error_msg, "message": error_msg}, status=400)
        messages.error(request, f"حدث خطأ أثناء تعديل حالة الحساب: {error_msg}")

    return redirect("financial:cash_account_movements", pk=account.pk)


@login_required
@require_http_methods(["GET", "POST"])
@require_permission('financial.delete_chartofaccounts')
def cash_account_delete(request, pk):
    """
    فحص التبعيات وحذف/أرشفة الخزينة أو الحساب البنكي أو صندوق العهدة
    متوافق 100% مع المودال الموحد entity_delete_archive_modal.html
    """
    from decimal import Decimal
    from django.db.models import Sum, Q
    from django.core.cache import cache
    from financial.models.cash_transfer import CashTransfer, TransferStatus
    from financial.models.treasury_access import UserTreasuryAccess
    from financial.services.treasury_security_service import TreasurySecurityService

    account = get_object_or_404(ChartOfAccounts, pk=pk)

    # 1. فحص التحويلات المعلقة
    pending_transfers_qs = CashTransfer.objects.filter(
        Q(from_account=account) | Q(to_account=account),
        status__in=[TransferStatus.IN_TRANSIT, TransferStatus.PENDING_APPROVAL]
    )
    pending_transfers_count = pending_transfers_qs.count()
    has_pending_transfers = pending_transfers_count > 0

    # 2. حساب الرصيد الفعلي اللحظي من واقع دفتر الأستاذ العام (GL SSOT)
    lines_qs = JournalEntryLine.objects.filter(account=account, journal_entry__status='posted')
    lines_count = lines_qs.count()
    base_balance = account.get_balance(currency_type="local")

    if account.is_foreign_currency:
        current_balance = account.get_balance(currency_type="foreign")
        # فحص رصيد العملة الأصلية والتعامل الآلي مع فروق التقريب بالجنيه (<= 0.05 ج.م)
        has_non_zero_balance = abs(current_balance) > Decimal("0.005") or abs(base_balance) > Decimal("0.05")
    else:
        current_balance = base_balance
        has_non_zero_balance = abs(current_balance) > Decimal("0.005")

    # فحص مسار الإلغاء الآمن للتأسيس الخاطئ (Safe Setup Void)
    # الحساب مؤهل إذا كانت كافة قيوده قيود افتتاحية فقط (OPB/MIG-OPB) دون أي حركات تشغيلية
    opening_lines_qs = lines_qs.filter(
        Q(journal_entry__entry_type="opening") |
        Q(journal_entry__reference__startswith="OPB-") |
        Q(journal_entry__reference__startswith="MIG-OPB-")
    )
    operational_lines_count = lines_qs.exclude(
        id__in=opening_lines_qs.values_list("id", flat=True)
    ).count()

    can_void_setup = (
        not has_pending_transfers and
        operational_lines_count == 0 and
        opening_lines_qs.exists() and
        has_non_zero_balance
    )
    can_hard_delete = (lines_count == 0)

    # موانع التعطيل / الأرشفة
    blockers = []
    if has_pending_transfers:
        blockers.append(f"يوجد ({pending_transfers_count}) تحويل مالي معلق في الطريق/بانتظار الاعتماد مرتبطة بهذا الحساب.")
    if has_non_zero_balance and not can_void_setup:
        curr_sym = account.currency_symbol or "ج.م"
        blockers.append(f"الرصيد المالي للحساب غير مصفّى! الرصيد الحالي: {current_balance:,.2f} {curr_sym}.")

    is_blocked = len(blockers) > 0

    # معالجة طلب الفحص المسبق (Pre-check) للمودال الموحد
    if request.GET.get("precheck") == "1" or request.method == "GET":
        access_count = UserTreasuryAccess.objects.filter(treasury=account).count()
        trans_summary = [
            {"label": "قيود أستاذ عام", "count": lines_count, "badge_class": "bg-primary-subtle text-primary"},
            {"label": "تحويلات معلقة", "count": pending_transfers_count, "badge_class": "bg-danger-subtle text-danger" if has_pending_transfers else "bg-secondary-subtle text-secondary"},
            {"label": "إسنادات مستخدمين نشطة", "count": access_count, "badge_class": "bg-info-subtle text-info"}
        ]

        if can_void_setup:
            msg = f"الحساب يحتوي فقط على قيد تأسيسي افتتاحي بمبلغ {current_balance:,.2f} {account.currency_symbol or 'ج.م'} دون أي حركات تشغيلية. يمكنك استخدام مسار 'إلغاء التأسيس الخاطئ' لعكس القيد وأرشفة الحساب بأمان."
            action_type = "void_setup"
        elif can_hard_delete:
            msg = "يمكن حذف الحساب نهائياً لعدم وجود أي حركات أو قيود سابقة عليه."
            action_type = "delete"
        elif not is_blocked:
            msg = "يمكن تعطيل وأرشفة الحساب بأمان لحفظ سجل الحسابات التاريخي."
            action_type = "archive"
        else:
            msg = " ".join(blockers)
            action_type = "blocked"

        return JsonResponse({
            "success": True,
            "can_delete": can_hard_delete,
            "can_void_setup": can_void_setup,
            "action_type": action_type,
            "name": account.name,
            "code": account.code,
            "debt": float(current_balance),
            "currency_symbol": account.currency_symbol or "ج.م",
            "has_pending_transfers": has_pending_transfers,
            "transactions_count": lines_count + pending_transfers_count,
            "transactions_summary": trans_summary,
            "message": msg,
            "block_action": is_blocked
        })

    # معالجة مسار الإلغاء الآمن للتأسيس الخاطئ (Safe Setup Void via Reversal)
    if request.POST.get("action") == "void_setup" or request.POST.get("void_setup") == "1":
        if not can_void_setup:
            return JsonResponse({
                "success": False,
                "message": "لا يمكن إلغاء التأسيس لوجود حركات تشغيلية أو تحويلات معلقة على الحساب."
            }, status=400)

        from financial.services.ledger_core_service import LedgerCoreService
        active_opening_entries = JournalEntry.objects.filter(
            lines__account=account,
            status="posted"
        ).filter(
            Q(entry_type="opening") |
            Q(reference__startswith="OPB-") |
            Q(reference__startswith="MIG-OPB-")
        ).exclude(reversal_entries__status="posted").distinct()

        with transaction.atomic():
            for je in active_opening_entries:
                LedgerCoreService.reverse_entry(
                    entry_id=je.id,
                    user=request.user,
                    reversal_reason=f"إلغاء تأسيس خاطئ للخزينة/الحساب {account.code} - {account.name}"
                )

            account.is_active = False
            account.notes = (account.notes or "") + f"\n[تم إلغاء التأسيس وعكس القيود التأسيسية بواسطة {request.user.username} بتاريخ {timezone.now().strftime('%Y-%m-%d %H:%M')}]"
            account.save(update_fields=["is_active", "notes"])

            UserTreasuryAccess.objects.filter(treasury=account).update(can_deposit=False, can_disburse=False)
            TreasurySecurityService.invalidate_all_users_cache()
            cache.delete('payment_accounts_data_v4')
            cache.delete('payment_accounts_data_v2')
            cache.delete('payment_accounts_data_v3')

        return JsonResponse({
            "success": True,
            "message": f"تم إلغاء تأسيس الحساب '{account.name}' وعكس القيد الافتتاحي دفترياً وأرشفته بنجاح.",
            "action": "voided"
        })

    # معالجة طلب الحذف أو الأرشفة الفعلي (POST)
    if is_blocked:
        return JsonResponse({
            "success": False,
            "message": "لا يمكن تنفيذ الإجراء: " + " ".join(blockers)
        }, status=400)

    if can_hard_delete:
        account_name = account.name
        account.delete()
        TreasurySecurityService.invalidate_all_users_cache()
        cache.delete('payment_accounts_data_v4')
        cache.delete('payment_accounts_data_v2')
        cache.delete('payment_accounts_data_v3')
        return JsonResponse({
            "success": True,
            "message": f"تم حذف الخزينة/الحساب '{account_name}' نهائياً بنجاح.",
            "action": "deleted"
        })
    else:
        # تعطيل وأرشفة آمنة
        account.is_active = False
        account.save(update_fields=['is_active'])

        # تعطيل كافة إسنادات المستخدمين المرتبطة بهذه الخزينة
        UserTreasuryAccess.objects.filter(treasury=account).update(can_deposit=False, can_disburse=False)
        TreasurySecurityService.invalidate_all_users_cache()
        cache.delete('payment_accounts_data_v4')
        cache.delete('payment_accounts_data_v2')
        cache.delete('payment_accounts_data_v3')

        return JsonResponse({
            "success": True,
            "message": f"تم تعطيل وأرشفة الخزينة/الحساب '{account.name}' بنجاح.",
            "action": "archived"
        })


@login_required

def partner_dashboard(request):
    """
    لوحة تحكم معاملات الشريك
    """
    from ..utils.partner_integration import PartnerFinancialIntegration
    from ..models.partner_transactions import PartnerTransaction, PartnerBalance
    from django.db import models
    from decimal import Decimal
    
    # الحصول على حساب الشريك باستخدام أدوات التكامل
    try:
        partner_account = PartnerFinancialIntegration.find_or_create_partner_account()
    except Exception as e:
        messages.error(request, f"خطأ في الوصول لحساب الشريك: {str(e)}")
        return redirect('financial:chart_of_accounts_list')
    
    # الحصول على أو إنشاء رصيد الشريك
    partner_balance, created = PartnerBalance.objects.get_or_create(
        partner_account=partner_account
    )
    
    if created:
        partner_balance.update_balance()
    
    # إحصائيات سريعة
    recent_transactions = PartnerTransaction.objects.filter(
        partner_account=partner_account
    ).order_by('-created_at')[:10]
    
    # إحصائيات شهرية
    thirty_days_ago = timezone.localdate() - timedelta(days=30)
    
    monthly_stats = {
        'contributions': PartnerTransaction.objects.filter(
            partner_account=partner_account,
            transaction_type='contribution',
            transaction_date__gte=thirty_days_ago,
            status='completed'
        ).aggregate(total=models.Sum('amount'))['total'] or Decimal('0'),
        
        'withdrawals': PartnerTransaction.objects.filter(
            partner_account=partner_account,
            transaction_type='withdrawal',
            transaction_date__gte=thirty_days_ago,
            status='completed'
        ).aggregate(total=models.Sum('amount'))['total'] or Decimal('0'),
    }
    
    # Note: payment_accounts متاح تلقائياً من context processor
    
    context = {
        'active_menu': 'financial',
        'partner_account': partner_account,
        'partner_balance': partner_balance,
        'recent_transactions': recent_transactions,
        'monthly_stats': monthly_stats,
        'title': 'لوحة تحكم الشريك',
        'header_buttons': [
            {
                'onclick': 'openContributionModal()',
                'icon': 'fa-plus-circle',
                'text': 'مساهمة جديدة',
                'class': 'btn-success'
            },
            {
                'onclick': 'openWithdrawalModal()',
                'icon': 'fa-minus-circle',
                'text': 'سحب',
                'class': 'btn-warning'
            },
            {
                'url': reverse('financial:partner_transactions_list'),
                'icon': 'fa-list',
                'text': 'جميع المعاملات',
                'class': 'btn-outline-primary'
            },
        ],
        'breadcrumb_items': [
            {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
            {'title': 'المالية', 'url': reverse('financial:chart_of_accounts_list'), 'icon': 'fas fa-coins'},
            {'title': 'لوحة تحكم الشريك', 'active': True}
        ],
    }
    
    return render(request, 'financial/partner/dashboard.html', context)


# ============== الخدمات المحسنة لدليل الحسابات ==============

def get_accounts_optimized(filters=None, use_cache=True):
    """
    جلب الحسابات مع الأداء المحسن
    
    Args:
        filters (dict): فلاتر البحث والتصفية
        use_cache (bool): استخدام التخزين المؤقت
    
    Returns:
        QuerySet: الحسابات المفلترة مع التحسينات
    """
    from django.core.cache import cache
    from django.db.models import Prefetch, Q
    
    # إنشاء مفتاح التخزين المؤقت
    cache_key = f"accounts_optimized_{hash(str(filters))}" if filters else "accounts_optimized_all"
    
    # محاولة الحصول على البيانات من التخزين المؤقت
    if use_cache:
        cached_result = cache.get(cache_key)
        if cached_result:
            return cached_result
    
    # بناء الاستعلام المحسن
    queryset = ChartOfAccounts.objects.select_related(
        'account_type',
        'parent',
        'created_by'
    ).prefetch_related(
        Prefetch(
            'children',
            queryset=ChartOfAccounts.objects.select_related('account_type')
        ),
        'journal_lines'  # تصحيح اسم العلاقة
    )
    
    # تطبيق الفلاتر
    if filters:
        # فلتر الحالة
        if 'is_active' in filters:
            queryset = queryset.filter(is_active=filters['is_active'])
        
        # فلتر النوع
        if 'account_type' in filters:
            queryset = queryset.filter(account_type=filters['account_type'])
        
        # فلتر التصنيف
        if 'category' in filters:
            queryset = queryset.filter(account_type__category=filters['category'])
        
        # فلتر الحسابات النقدية/البنكية
        if 'is_cash_account' in filters:
            queryset = queryset.filter(is_cash_account=filters['is_cash_account'])
        if 'is_bank_account' in filters:
            queryset = queryset.filter(is_bank_account=filters['is_bank_account'])
        
        # فلتر الحسابات النهائية
        if 'is_leaf' in filters:
            queryset = queryset.filter(is_leaf=filters['is_leaf'])
        
        # البحث النصي
        if 'search' in filters and filters['search']:
            search_terms = filters['search'].split()
            search_q = Q()
            for term in search_terms:
                search_q |= (
                    Q(name__icontains=term) |
                    Q(code__icontains=term) |
                    Q(name_en__icontains=term) |
                    Q(description__icontains=term)
                )
            queryset = queryset.filter(search_q)
        
        # فلتر التاريخ
        if 'created_after' in filters:
            queryset = queryset.filter(created_at__gte=filters['created_after'])
        if 'created_before' in filters:
            queryset = queryset.filter(created_at__lte=filters['created_before'])
    
    # ترتيب محسن
    queryset = queryset.order_by('code', 'name')
    
    # حفظ في التخزين المؤقت لمدة 15 دقيقة
    if use_cache:
        cache.set(cache_key, queryset, 900)
    
    return queryset


def calculate_balances_batch(account_ids, date_range=None, use_cache=True):
    """
    حساب الأرصدة بشكل مجمع للأداء المحسن
    
    Args:
        account_ids (list): قائمة معرفات الحسابات
        date_range (dict): نطاق التاريخ {'from': date, 'to': date}
        use_cache (bool): استخدام التخزين المؤقت
    
    Returns:
        dict: الأرصدة المحسوبة {account_id: balance}
    """
    from django.core.cache import cache
    from django.db.models import Sum, Q
    from decimal import Decimal
    
    if not account_ids:
        return {}
    
    # إنشاء مفتاح التخزين المؤقت
    cache_key = f"balances_batch_{hash(str(sorted(account_ids)))}"
    if date_range:
        cache_key += f"_{hash(str(date_range))}"
    
    # محاولة الحصول على البيانات من التخزين المؤقت
    if use_cache:
        cached_result = cache.get(cache_key)
        if cached_result:
            return cached_result
    
    balances = {}
    
    # جلب الحسابات مع الرصيد الافتتاحي
    accounts = ChartOfAccounts.objects.filter(
        id__in=account_ids
    ).select_related('account_type')
    
    # إنشاء قاموس للحسابات للوصول السريع
    accounts_dict = {acc.id: acc for acc in accounts}
    
    # بناء استعلام القيود المحاسبية المحسن
    lines_query = JournalEntryLine.objects.filter(
        account_id__in=account_ids,
        journal_entry__status='posted'
    ).select_related('journal_entry')
    
    # تطبيق فلتر التاريخ إذا وُجد
    if date_range:
        if 'from' in date_range and date_range['from']:
            lines_query = lines_query.filter(journal_entry__date__gte=date_range['from'])
        if 'to' in date_range and date_range['to']:
            lines_query = lines_query.filter(journal_entry__date__lte=date_range['to'])
    
    # حساب الأرصدة بشكل مجمع
    balance_data = lines_query.values('account_id').annotate(
        total_debit=Sum('debit'),
        total_credit=Sum('credit')
    )
    
    # تحويل النتائج إلى قاموس
    balance_dict = {
        item['account_id']: {
            'debit': item['total_debit'] or Decimal('0'),
            'credit': item['total_credit'] or Decimal('0')
        }
        for item in balance_data
    }
    
    # حساب الرصيد النهائي لكل حساب
    for account_id in account_ids:
        account = accounts_dict.get(account_id)
        if not account:
            balances[account_id] = Decimal('0')
            continue
        
        # الرصيد الافتتاحي
        opening_balance = account.opening_balance or Decimal('0')
        
        # حركات القيود
        movements = balance_dict.get(account_id, {'debit': Decimal('0'), 'credit': Decimal('0')})
        
        # حساب الرصيد حسب طبيعة الحساب
        if account.account_type.nature == 'debit':
            # حسابات مدينة: الرصيد = الافتتاحي + المدين - الدائن
            balance = opening_balance + movements['debit'] - movements['credit']
        else:
            # حسابات دائنة: الرصيد = الافتتاحي + الدائن - المدين
            balance = opening_balance + movements['credit'] - movements['debit']
        
        balances[account_id] = balance
    
    # حفظ في التخزين المؤقت لمدة 10 دقائق
    if use_cache:
        cache.set(cache_key, balances, 600)
    
    return balances


def get_account_hierarchy_optimized(root_account_id=None, max_depth=5):
    """
    جلب التسلسل الهرمي للحسابات بشكل محسن
    
    Args:
        root_account_id (int): معرف الحساب الجذر (None للجميع)
        max_depth (int): أقصى عمق للتسلسل الهرمي
    
    Returns:
        list: التسلسل الهرمي للحسابات
    """
    from django.core.cache import cache
    
    # إنشاء مفتاح التخزين المؤقت
    cache_key = f"account_hierarchy_{root_account_id}_{max_depth}"
    
    # محاولة الحصول على البيانات من التخزين المؤقت
    cached_result = cache.get(cache_key)
    if cached_result:
        return cached_result
    
    def build_hierarchy(parent_id=None, current_depth=0):
        """بناء التسلسل الهرمي بشكل تكراري"""
        if current_depth >= max_depth:
            return []
        
        # جلب الحسابات الفرعية
        accounts = ChartOfAccounts.objects.filter(
            parent_id=parent_id,
            is_active=True
        ).select_related('account_type').order_by('code')
        
        hierarchy = []
        for account in accounts:
            # حساب الرصيد
            balance = account.get_balance() or Decimal('0')
            
            # بناء عقدة الحساب
            node = {
                'id': account.id,
                'code': account.code,
                'name': account.name,
                'account_type': account.account_type.name,
                'category': account.account_type.category,
                'balance': balance,
                'is_leaf': account.is_leaf,
                'level': current_depth,
                'children': []
            }
            
            # إضافة الأطفال إذا لم يكن حساباً نهائياً
            if not account.is_leaf:
                node['children'] = build_hierarchy(account.id, current_depth + 1)
            
            hierarchy.append(node)
        
        return hierarchy
    
    # بناء التسلسل الهرمي
    hierarchy = build_hierarchy(root_account_id)
    
    # حفظ في التخزين المؤقت لمدة 20 دقيقة
    cache.set(cache_key, hierarchy, 1200)
    
    return hierarchy


def get_accounts_summary_optimized(filters=None):
    """
    الحصول على ملخص محسن للحسابات مع الإحصائيات
    
    Args:
        filters (dict): فلاتر التصفية
    
    Returns:
        dict: ملخص شامل للحسابات
    """
    from django.db.models import Count, Sum, Q
    from django.core.cache import cache
    from decimal import Decimal
    
    # إنشاء مفتاح التخزين المؤقت
    cache_key = f"accounts_summary_{hash(str(filters))}" if filters else "accounts_summary_all"
    
    # محاولة الحصول على البيانات من التخزين المؤقت
    cached_result = cache.get(cache_key)
    if cached_result:
        return cached_result
    
    # الاستعلام الأساسي
    base_query = ChartOfAccounts.objects.select_related('account_type')
    
    # تطبيق الفلاتر
    if filters:
        if 'is_active' in filters:
            base_query = base_query.filter(is_active=filters['is_active'])
        if 'category' in filters:
            base_query = base_query.filter(account_type__category=filters['category'])
    
    # إحصائيات أساسية
    total_accounts = base_query.count()
    active_accounts = base_query.filter(is_active=True).count()
    leaf_accounts = base_query.filter(is_leaf=True).count()
    parent_accounts = base_query.filter(is_leaf=False).count()
    
    # إحصائيات حسب النوع
    cash_accounts = base_query.filter(is_cash_account=True).count()
    bank_accounts = base_query.filter(is_bank_account=True).count()
    
    # إحصائيات حسب التصنيف
    category_stats = base_query.values('account_type__category').annotate(
        count=Count('id')
    ).order_by('account_type__category')
    
    # إحصائيات حسب طبيعة الحساب
    nature_stats = base_query.values('account_type__nature').annotate(
        count=Count('id')
    ).order_by('account_type__nature')
    
    # حساب الأرصدة الإجمالية (للحسابات النشطة النهائية فقط)
    active_leaf_accounts = base_query.filter(is_active=True, is_leaf=True)
    account_ids = list(active_leaf_accounts.values_list('id', flat=True))
    
    # حساب الأرصدة بشكل مجمع
    balances = calculate_balances_batch(account_ids, use_cache=True)
    
    # تجميع الأرصدة حسب التصنيف
    category_balances = {}
    for account in active_leaf_accounts:
        category = account.account_type.category
        balance = balances.get(account.id, Decimal('0'))
        
        if category not in category_balances:
            category_balances[category] = Decimal('0')
        category_balances[category] += balance
    
    # إنشاء الملخص
    summary = {
        'total_accounts': total_accounts,
        'active_accounts': active_accounts,
        'inactive_accounts': total_accounts - active_accounts,
        'leaf_accounts': leaf_accounts,
        'parent_accounts': parent_accounts,
        'cash_accounts': cash_accounts,
        'bank_accounts': bank_accounts,
        'category_stats': {item['account_type__category']: item['count'] for item in category_stats},
        'nature_stats': {item['account_type__nature']: item['count'] for item in nature_stats},
        'category_balances': category_balances,
        'total_assets': category_balances.get('asset', Decimal('0')),
        'total_liabilities': category_balances.get('liability', Decimal('0')),
        'total_equity': category_balances.get('equity', Decimal('0')),
        'total_revenue': category_balances.get('revenue', Decimal('0')),
        'total_expenses': category_balances.get('expense', Decimal('0')),
        'net_worth': category_balances.get('asset', Decimal('0')) - category_balances.get('liability', Decimal('0')),
        'net_income': category_balances.get('revenue', Decimal('0')) - category_balances.get('expense', Decimal('0'))
    }
    
    # حفظ في التخزين المؤقت لمدة 30 دقيقة
    cache.set(cache_key, summary, 1800)
    
    return summary


def refresh_accounts_cache():
    """
    تحديث التخزين المؤقت للحسابات
    """
    from django.core.cache import cache
    
    # قائمة مفاتيح التخزين المؤقت المرتبطة بالحسابات
    cache_patterns = [
        'accounts_optimized_',
        'balances_batch_',
        'account_hierarchy_',
        'accounts_summary_'
    ]
    
    # حذف جميع البيانات المخزنة مؤقتاً المرتبطة بالحسابات
    # ملاحظة: هذا يتطلب تنفيذ أكثر تعقيداً في بيئة الإنتاج
    # يمكن استخدام cache versioning أو cache tagging
    
    try:
        # محاولة حذف المفاتيح المعروفة
        cache.delete_many([
            'accounts_optimized_all',
            'accounts_summary_all'
        ])
        
        return True
    except Exception:
        return False
    
    # الحسابات النقدية المتاحة باستخدام أدوات التكامل
    cash_accounts = PartnerFinancialIntegration.get_available_cash_accounts()
    
    # إكمال المعاملات المعلقة (الموافق عليها لكن غير مكتملة)
    pending_approved = PartnerTransaction.objects.filter(
        partner_account=partner_account,
        status='approved',
        journal_entry__isnull=True
    )
    for trans in pending_approved:
        trans.complete()
    
    # تحديث الرصيد للتأكد من أحدث البيانات
    partner_balance.update_balance()
    
    context = {
        'partner_account': partner_account,
        'partner_balance': partner_balance,
        'recent_transactions': recent_transactions,
        'monthly_stats': monthly_stats,
        'cash_accounts': cash_accounts,
        'page_title': 'معاملات الشريك',
        'page_subtitle': 'إدارة مساهمات وسحوبات الشريك في النظام',
        'page_icon': 'fas fa-handshake',
        'header_buttons': [
            {
                'onclick': 'openContributionModal()',
                'icon': 'fa-plus-circle',
                'text': 'مساهمة جديدة',
                'class': 'btn-success',
            },
            {
                'onclick': 'openWithdrawalModal()',
                'icon': 'fa-minus-circle',
                'text': 'سحب مبلغ',
                'class': 'btn-warning',
            },
            {
                'url': reverse('financial:partner_transactions_list'),
                'icon': 'fa-list',
                'text': 'جميع المعاملات',
                'class': 'btn-primary',
            },
        ],
        'breadcrumb_items': [
            {
                'title': 'الرئيسية',
                'url': reverse('core:dashboard'),
                'icon': 'fas fa-home',
            },
            {
                'title': 'الإدارة المالية',
                'icon': 'fas fa-money-bill-wave',
            },
            {
                'title': 'معاملات الشريك',
                'active': True
            },
        ],
    }
    
    return render(request, 'financial/partner/dashboard.html', context)


@login_required
@require_http_methods(["POST"])
def create_contribution(request):
    """
    إنشاء مساهمة جديدة للشريك
    """
    from ..utils.partner_integration import PartnerFinancialIntegration
    from ..models.partner_transactions import PartnerTransaction, PartnerBalance
    
    try:
        # الحصول على البيانات
        partner_account_id = request.POST.get('partner_account')
        cash_account_id = request.POST.get('cash_account')
        amount = Decimal(request.POST.get('amount', '0'))
        contribution_type = request.POST.get('contribution_type')
        description = request.POST.get('description', '')
        transaction_date = request.POST.get('transaction_date')
        
        # التحقق من صحة البيانات الأساسية فقط
        if amount <= 0:
            raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
        
        # الحصول على الحسابات
        partner_account = get_object_or_404(ChartOfAccounts, id=partner_account_id)
        cash_account = get_object_or_404(ChartOfAccounts, id=cash_account_id)
        
        # إنشاء المعاملة باستخدام أدوات التكامل المبسطة
        with transaction.atomic():
            partner_transaction = PartnerFinancialIntegration.create_partner_transaction(
                transaction_type='contribution',
                partner_account=partner_account,
                cash_account=cash_account,
                amount=amount,
                description=description,
                created_by=request.user,
                contribution_type=contribution_type,
                transaction_date=transaction_date
            )
            
            # الحصول على الرصيد المحدث
            partner_balance = PartnerBalance.objects.get(partner_account=partner_account)
            
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': 'تم إضافة المساهمة بنجاح',
                    'transaction_id': partner_transaction.id,
                    'new_balance': str(partner_balance.current_balance)
                })
            else:
                messages.success(request, 'تم إضافة المساهمة بنجاح')
    
    except Exception as e:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({
                'success': False,
                'error': str(e)
            })
        else:
            messages.error(request, f"خطأ في إضافة المساهمة: {str(e)}")
    
    return redirect('financial:partner_dashboard')


@login_required
def payment_list(request):
    """
    قائمة الدفعات
    """
    try:
        payments = []

        # جلب دفعات المبيعات - تم إزالة Sale module

        # جلب دفعات المشتريات
        try:
            from purchase.models import PurchasePayment
            purchase_payments = PurchasePayment.objects.select_related(
                "purchase", "purchase__supplier"
            ).all()
            for payment in purchase_payments:
                payments.append(
                    {
                        "id": payment.id,
                        "type": "purchase",
                        "type_display": "مشتريات",
                        "amount": payment.amount,
                        "date": payment.payment_date,
                        "method": payment.get_payment_method_display(),
                        "status": payment.financial_status,
                        "invoice_number": payment.purchase.number
                        if payment.purchase
                        else "غير محدد",
                        "party_name": payment.purchase.supplier.name
                        if payment.purchase and payment.purchase.supplier
                        else "غير محدد",
                        "url": reverse("purchase:purchase_detail", args=[payment.purchase.id])
                        if payment.purchase
                        else "#",
                        "payment_type": "purchase",
                        "payment_id": payment.id,
                    }
                )
        except ImportError:
            pass

        # ترتيب الدفعات حسب التاريخ
        payments.sort(key=lambda x: x["date"], reverse=True)

        # حساب الإحصائيات
        total_count = len(payments)
        synced_count = len([p for p in payments if p.get('status') == 'synced'])
        pending_count = len([p for p in payments if p.get('status') == 'pending'])
        total_amount = sum([p.get('amount', 0) for p in payments])
        
        # تعريف رؤوس الأعمدة
        payment_headers = [
            {"key": "type_display", "label": "النوع", "sortable": True, "width": "10%"},
            {"key": "invoice_number", "label": "رقم الفاتورة", "sortable": True, "width": "12%", "template": "components/cells/invoice_link.html"},
            {"key": "party_name", "label": "ولي الأمر/المورد", "sortable": True, "width": "20%"},
            {"key": "amount", "label": "المبلغ", "sortable": True, "template": "components/cells/payment_amount.html", "class": "text-end", "width": "12%"},
            {"key": "date", "label": "التاريخ", "sortable": True, "format": "date", "class": "text-center", "width": "12%"},
            {"key": "method", "label": "طريقة الدفع", "sortable": False, "width": "12%"},
            {"key": "status", "label": "الحالة", "sortable": False, "template": "components/cells/payment_status.html", "class": "text-center", "width": "10%"},
        ]
        
        # تعريف أزرار الإجراءات - معطلة مؤقتاً
        payment_actions = []
        
        # الترقيم SSR
        from core.utils import paginate_queryset
        pagination_context = paginate_queryset(payments, request, default_per_page=25)
        page_obj = pagination_context["page_obj"]

        context = {
            "payments": page_obj,
            "page_obj": page_obj,
            **pagination_context,
            "payment_headers": payment_headers,
            "payment_actions": payment_actions,
            "summary": {
                "total_count": total_count,
                "synced_count": synced_count,
                "pending_count": pending_count,
                "total_amount": total_amount,
            },
            "page_title": "قائمة الدفعات",
            "page_subtitle": "عرض وإدارة جميع دفعات المبيعات والمشتريات",
            "page_icon": "fas fa-credit-card",
            "breadcrumb_items": [
                {
                    "title": "الرئيسية",
                    "url": reverse("core:dashboard"),
                    "icon": "fas fa-home",
                },
                {
                    "title": "الإدارة المالية",
                    "url": "#",
                    "icon": "fas fa-money-bill-wave",
                },
                {"title": "المدفوعات", "active": True},
            ],
        }

        return render(request, "financial/banking/payment_list.html", context)

    except Exception as e:
        messages.error(request, f"خطأ في تحميل قائمة الدفعات: {str(e)}")
        return render(request, "financial/banking/payment_list.html", {
            "payments": None,
            "payment_headers": [],
            "payment_actions": [],
            "summary": {
                "total_count": 0,
                "synced_count": 0,
                "pending_count": 0,
                "total_amount": 0,
            },
            "page_title": "قائمة الدفعات",
            "page_icon": "fas fa-credit-card",
            "breadcrumb_items": [
                {
                    "title": "الرئيسية",
                    "url": reverse("core:dashboard"),
                    "icon": "fas fa-home",
                },
                {
                    "title": "الإدارة المالية",
                    "url": "#",
                    "icon": "fas fa-money-bill-wave",
                },
                {"title": "المدفوعات", "active": True},
            ],
        })


@login_required
def payment_detail(request, payment_type, payment_id):
    """
    تفاصيل الدفعة
    """
    try:
        payment = None

        if payment_type == "sale":
            # Sale module removed - redirect to payment list
            messages.error(request, "نماذج المبيعات غير متاحة")
            return redirect("financial:dashboard")
        elif payment_type == "purchase":
            try:
                from purchase.models import PurchasePayment
                try:
                    payment = PurchasePayment.objects.select_related(
                        "purchase", "purchase__supplier"
                    ).get(pk=payment_id)
                except PurchasePayment.DoesNotExist:
                    messages.error(request, f"دفعة المشتريات #{payment_id} غير موجودة أو تم حذفها")
                    return redirect("financial:dashboard")
            except ImportError:
                messages.error(request, "نماذج المشتريات غير متاحة")
                return redirect("financial:dashboard")
        else:
            messages.error(request, "نوع الدفعة غير صحيح")
            return redirect("financial:dashboard")

        # التحقق من وجود الدفعة
        if not payment:
            messages.error(request, f"الدفعة #{payment_id} غير موجودة")
            return redirect("financial:dashboard")

        context = {
            "payment": payment,
            "payment_type": payment_type,
            "page_title": f"تفاصيل الدفعة #{payment.id}",
            "page_icon": "fas fa-info-circle",
        }

        return render(request, "financial/banking/payment_detail.html", context)

    except Exception as e:
        messages.error(request, f"خطأ في تحميل تفاصيل الدفعة: {str(e)}")
        return redirect("financial:dashboard")


# ============== الدوال المساعدة المتقدمة ==============


def get_account_transactions(account, limit=50, transaction_type="all"):
    """
    جلب حركات الحساب بطريقة ذكية حسب نوع الحساب
    """
    transactions = []

    if account.is_leaf:
        # جلب جميع القيود للحساب النهائي
        all_journal_lines = JournalEntryLine.objects.filter(account=account)

        # جلب جميع القيود بغض النظر عن الحالة
        transactions = list(
            all_journal_lines.select_related("journal_entry").order_by(
                "-journal_entry__date", "-id"
            )[:limit]
        )

        # إضافة حركات الخزن إذا كان حساب نقدي/بنكي (تم إزالة CashMovement)
        if account.is_cash_account or account.is_bank_account:
            try:
                # البحث في القيود المحاسبية المرتبطة بالحساب
                from ..models.journal_entry import JournalEntry

                journal_entries = (
                    JournalEntry.objects.filter(lines__account=account, status="posted")
                    .distinct()
                    .order_by("-date")[: limit // 2]
                )

                # دمج الحركات (سيتم تطويرها لاحقاً)
                # transactions = merge_transactions(journal_lines, cash_movements)
            except ImportError:
                pass

    else:
        # حساب أب: جلب حركات جميع الأحفاد النهائيين
        leaf_accounts = account.get_leaf_descendants(include_self=True)

        if leaf_accounts:
            # جلب جميع القيود للأحفاد
            all_lines = JournalEntryLine.objects.filter(account__in=leaf_accounts)

            # جلب جميع القيود بغض النظر عن الحالة
            transactions = list(
                all_lines.select_related("journal_entry", "account").order_by(
                    "-journal_entry__date", "-id"
                )[:limit]
            )

    return transactions


def get_account_analytics(account, period_days=30):
    """
    تحليلات متقدمة للحساب
    """
    from datetime import datetime, timedelta
    from decimal import Decimal

    end_date = datetime.now().date()
    start_date = end_date - timedelta(days=period_days)

    # جلب ملخص المعاملات
    try:
        summary = account.get_transactions_summary(date_from=start_date, date_to=end_date)
    except AttributeError:
        # إذا لم تكن الدالة موجودة، استخدم حساب بديل
        summary = {
            "total_debit": 0,
            "total_credit": 0,
            "transaction_count": 0,
            "accounts_included": 1,
        }

    # حساب الرصيد الحالي
    current_balance = account.get_balance() if hasattr(account, 'get_balance') else 0

    # حساب الرصيد في بداية الفترة
    try:
        previous_balance = account.get_balance(date_to=start_date) if hasattr(account, 'get_balance') else 0
    except:
        previous_balance = 0

    analytics = {
        "current_balance": current_balance,
        "previous_balance": previous_balance,
        "balance_change": current_balance - previous_balance,
        "total_debit": summary["total_debit"],
        "total_credit": summary["total_credit"],
        "transaction_count": summary["transaction_count"],
        "accounts_included": summary["accounts_included"],
        "period_days": period_days,
        "avg_daily_transactions": summary["transaction_count"] / period_days
        if period_days > 0
        else 0,
    }

    # تحديد اتجاه التغيير
    if analytics["balance_change"] > 0:
        analytics["trend"] = "positive"
        analytics["trend_icon"] = "fa-arrow-up"
        analytics["trend_color"] = "success"
    elif analytics["balance_change"] < 0:
        analytics["trend"] = "negative"
        analytics["trend_icon"] = "fa-arrow-down"
        analytics["trend_color"] = "danger"
    else:
        analytics["trend"] = "stable"
        analytics["trend_icon"] = "fa-minus"
        analytics["trend_color"] = "secondary"

    return analytics


# ============== دوال الشراكة المفقودة ==============


@login_required
@require_http_methods(["POST"])
def create_withdrawal(request):
    """
    إنشاء سحب جديد للشريك
    """
    from ..utils.partner_integration import PartnerFinancialIntegration
    from ..models.partner_transactions import PartnerTransaction, PartnerBalance
    
    try:
        # الحصول على البيانات
        partner_account_id = request.POST.get('partner_account')
        cash_account_id = request.POST.get('cash_account')
        amount = Decimal(request.POST.get('amount', '0'))
        withdrawal_type = request.POST.get('withdrawal_type')
        description = request.POST.get('description', '')
        transaction_date = request.POST.get('transaction_date')
        
        # التحقق من صحة البيانات الأساسية فقط
        if amount <= 0:
            raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
        
        # الحصول على الحسابات
        partner_account = get_object_or_404(ChartOfAccounts, id=partner_account_id)
        cash_account = get_object_or_404(ChartOfAccounts, id=cash_account_id)
        
        # إنشاء المعاملة باستخدام أدوات التكامل المبسطة
        with transaction.atomic():
            partner_transaction = PartnerFinancialIntegration.create_partner_transaction(
                transaction_type='withdrawal',
                partner_account=partner_account,
                cash_account=cash_account,
                amount=amount,
                description=description,
                created_by=request.user,
                withdrawal_type=withdrawal_type,
                transaction_date=transaction_date
            )
            
            # الحصول على الرصيد المحدث
            partner_balance = PartnerBalance.objects.get(partner_account=partner_account)
            
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'message': 'تم إضافة السحب بنجاح',
                    'transaction_id': partner_transaction.id,
                    'new_balance': str(partner_balance.current_balance)
                })
            else:
                messages.success(request, 'تم إضافة السحب بنجاح')
    
    except Exception as e:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({
                'success': False,
                'error': str(e)
            })
        else:
            messages.error(request, f"خطأ في إضافة السحب: {str(e)}")
    
    return redirect('financial:partner_dashboard')


@login_required
def partner_transactions_list(request):
    """
    قائمة معاملات الشريك
    """
    from ..models.partner_transactions import PartnerTransaction, PartnerBalance
    
    # الحصول على حساب الشريك
    try:
        partner_account = ChartOfAccounts.objects.get(
            name__icontains="جاري الشريك",
            is_active=True
        )
    except ChartOfAccounts.DoesNotExist:
        messages.error(request, "لم يتم العثور على حساب الشريك")
        return redirect('financial:chart_of_accounts_list')
    
    # جلب معاملات الشريك
    transactions_queryset = PartnerTransaction.objects.filter(
        partner_account=partner_account
    ).order_by('-created_at')
    
    # الفلترة
    date_from = request.GET.get('date_from')
    date_to = request.GET.get('date_to')
    transaction_type = request.GET.get('transaction_type')
    status_filter = request.GET.get('status')
    
    if date_from:
        date_from = datetime.strptime(date_from, '%Y-%m-%d').date()
        transactions_queryset = transactions_queryset.filter(transaction_date__gte=date_from)
    
    if date_to:
        date_to = datetime.strptime(date_to, '%Y-%m-%d').date()
        transactions_queryset = transactions_queryset.filter(transaction_date__lte=date_to)
    
    if transaction_type:
        transactions_queryset = transactions_queryset.filter(transaction_type=transaction_type)
    
    if status_filter:
        transactions_queryset = transactions_queryset.filter(status=status_filter)
    
    # حساب الإحصائيات
    total_contributions = transactions_queryset.filter(
        transaction_type='contribution',
        status='completed'
    ).aggregate(total=models.Sum('amount'))['total'] or Decimal('0')
    
    total_withdrawals = transactions_queryset.filter(
        transaction_type='withdrawal',
        status='completed'
    ).aggregate(total=models.Sum('amount'))['total'] or Decimal('0')
    
    # الترقيم الصفحي SSR
    from core.utils import paginate_queryset
    pagination_context = paginate_queryset(transactions_queryset, request, default_per_page=25)
    page_obj = pagination_context["page_obj"]
    
    # حساب صافي الرصيد
    net_balance = total_contributions - total_withdrawals
    
    context = {
        'partner_account': partner_account,
        'transactions': page_obj,
        'page_obj': page_obj,
        **pagination_context,
        'total_contributions': total_contributions,
        'total_withdrawals': total_withdrawals,
        'net_balance': net_balance,
        'filters': {
            'type': transaction_type,
            'status': status_filter,
        },
        'page_title': 'قائمة معاملات الشريك',
        'page_subtitle': 'قائمة شاملة بجميع معاملات الشريك في النظام',
        'page_icon': 'fas fa-list',
        'header_buttons': [
            {
                'url': reverse('financial:partner_dashboard'),
                'icon': 'fa-arrow-left',
                'text': 'العودة للوحة التحكم',
                'class': 'btn-primary',
            },
        ],
        'breadcrumb_items': [
            {
                'title': 'الرئيسية',
                'url': reverse('core:dashboard'),
                'icon': 'fas fa-home'
            },
            {
                'title': 'الإدارة المالية',
                'icon': 'fas fa-money-bill-wave'
            },
            {
                'title': 'معاملات الشريك',
                'url': reverse('financial:partner_dashboard'),
                'icon': 'fas fa-handshake'
            },
            {'title': 'قائمة المعاملات', 'active': True}
        ]
    }
    
    return render(request, 'financial/partner/transactions_list.html', context)


@login_required
def partner_transaction_detail(request, pk):
    """
    تفاصيل معاملة شريك
    """
    journal_entry = get_object_or_404(JournalEntry, pk=pk)
    
    # التحقق من أن القيد مرتبط بحساب الشريك
    partner_lines = journal_entry.lines.filter(
        account__name__icontains="جاري الشريك"
    )
    
    if not partner_lines.exists():
        messages.error(request, "هذا القيد غير مرتبط بحساب الشريك")
        return redirect('financial:partner_transactions_list')
    
    context = {
        'journal_entry': journal_entry,
        'partner_lines': partner_lines,
        'page_title': f'تفاصيل معاملة الشريك #{journal_entry.number}',
        'page_icon': 'fas fa-info-circle',
        'breadcrumb_items': [
            {
                'title': 'الرئيسية',
                'url': reverse('core:dashboard'),
                'icon': 'fas fa-home'
            },
            {
                'title': 'الإدارة المالية',
                'url': '#',
                'icon': 'fas fa-money-bill-wave'
            },
            {
                'title': 'معاملات الشريك',
                'url': reverse('financial:partner_transactions_list'),
                'icon': 'fas fa-handshake'
            },
            {'title': f'معاملة #{journal_entry.number}', 'active': True}
        ]
    }
    
    return render(request, 'financial/partner/transaction_detail.html', context)


@login_required
@require_permission('financial.view_chartofaccounts')
def get_partner_balance(request):
    """
    API لجلب رصيد الشريك
    """
    try:
        partner_account = ChartOfAccounts.objects.get(
            name__icontains="جاري الشريك",
            is_active=True
        )
        
        # حساب الرصيد من القيود المحاسبية
        partner_lines = JournalEntryLine.objects.filter(
            account=partner_account,
            journal_entry__status='posted'
        )
        
        total_debit = partner_lines.aggregate(Sum('debit'))['debit__sum'] or 0
        total_credit = partner_lines.aggregate(Sum('credit'))['credit__sum'] or 0
        
        # رصيد الشريك = المدين - الدائن (حيث المدين هو المساهمات والدائن هو السحوبات)
        balance = total_debit - total_credit
        
        return JsonResponse({
            'success': True,
            'balance': float(balance),
            'total_contributions': float(total_debit),
            'total_withdrawals': float(total_credit),
            'account_name': partner_account.name
        })
        
    except ChartOfAccounts.DoesNotExist:
        return JsonResponse({
            'success': False,
            'error': 'لم يتم العثور على حساب الشريك'
        })
    except Exception as e:
        return JsonResponse({
            'success': False,
            'error': str(e)
        })


# ============== دوال الدفعات المفقودة ==============


@login_required
def payment_edit(request, payment_type, payment_id):
    """
    تعديل دفعة
    """
    try:
        payment = None
        
        if payment_type == "sale":
            # Sale module removed - redirect to payment list
            messages.error(request, "نماذج المبيعات غير متاحة")
            return redirect("financial:dashboard")
        elif payment_type == "purchase":
            try:
                from purchase.models import PurchasePayment
                payment = get_object_or_404(PurchasePayment, pk=payment_id)
            except ImportError:
                messages.error(request, "نماذج المشتريات غير متاحة")
                return redirect("financial:dashboard")
        else:
            messages.error(request, "نوع الدفعة غير صحيح")
            return redirect("financial:dashboard")
        
        if request.method == "POST":
            # تحديث بيانات الدفعة
            payment.amount = Decimal(request.POST.get('amount', payment.amount))
            payment.payment_date = request.POST.get('payment_date', payment.payment_date)
            payment.payment_method = request.POST.get('payment_method', payment.payment_method)
            payment.notes = request.POST.get('notes', payment.notes or '')
            payment.save()
            
            messages.success(request, "تم تحديث الدفعة بنجاح")
            return redirect("financial:payment_detail", payment_type=payment_type, payment_id=payment_id)
        
        context = {
            "payment": payment,
            "payment_type": payment_type,
            "page_title": f"تعديل الدفعة #{payment.id}",
            "page_icon": "fas fa-edit",
        }
        
        return render(request, "financial/banking/payment_edit.html", context)
        
    except Exception as e:
        messages.error(request, f"خطأ في تعديل الدفعة: {str(e)}")
        return redirect("financial:dashboard")


@login_required
def payment_unpost(request, payment_type, payment_id):
    """
    إلغاء ترحيل دفعة
    """
    try:
        payment = None
        
        if payment_type == "sale":
            # Sale module removed - redirect to payment list
            messages.error(request, "نماذج المبيعات غير متاحة")
            return redirect("financial:dashboard")
        elif payment_type == "purchase":
            try:
                from purchase.models import PurchasePayment
                payment = get_object_or_404(PurchasePayment, pk=payment_id)
            except ImportError:
                messages.error(request, "نماذج المشتريات غير متاحة")
                return redirect("financial:dashboard")
        else:
            messages.error(request, "نوع الدفعة غير صحيح")
            return redirect("financial:dashboard")
        
        if request.method == "POST":
            # إلغاء ترحيل الدفعة
            if hasattr(payment, 'financial_status'):
                payment.financial_status = 'pending'
                payment.save()
                messages.success(request, "تم إلغاء ترحيل الدفعة بنجاح")
            else:
                messages.warning(request, "لا يمكن إلغاء ترحيل هذه الدفعة")
            
            return redirect("financial:payment_detail", payment_type=payment_type, payment_id=payment_id)
        
        context = {
            "payment": payment,
            "payment_type": payment_type,
            "page_title": f"إلغاء ترحيل الدفعة #{payment.id}",
            "page_icon": "fas fa-undo",
        }
        
        return render(request, "financial/banking/payment_unpost.html", context)
        
    except Exception as e:
        messages.error(request, f"خطأ في إلغاء ترحيل الدفعة: {str(e)}")
        return redirect("financial:dashboard")


@login_required
def payment_delete(request, payment_type, payment_id):
    """
    حذف دفعة
    """
    try:
        payment = None
        
        if payment_type == "sale":
            # Sale module removed - redirect to payment list
            messages.error(request, "نماذج المبيعات غير متاحة")
            return redirect("financial:dashboard")
        elif payment_type == "purchase":
            try:
                from purchase.models import PurchasePayment
                payment = get_object_or_404(PurchasePayment, pk=payment_id)
            except ImportError:
                messages.error(request, "نماذج المشتريات غير متاحة")
                return redirect("financial:dashboard")
        else:
            messages.error(request, "نوع الدفعة غير صحيح")
            return redirect("financial:dashboard")
        
        if request.method == "POST":
            payment_info = f"#{payment.id} - {payment.amount}"
            from financial.services.payment_management_service import PaymentManagementService
            PaymentManagementService.delete_payment(payment, user=request.user)
            messages.success(request, f"تم حذف الدفعة {payment_info} بنجاح")
            return redirect("financial:dashboard")
        
        context = {
            "payment": payment,
            "payment_type": payment_type,
            "page_title": f"حذف الدفعة #{payment.id}",
            "page_icon": "fas fa-trash",
        }
        
        return render(request, "financial/banking/payment_delete.html", context)
        
    except Exception as e:
        messages.error(request, f"خطأ في حذف الدفعة: {str(e)}")
        return redirect("financial:dashboard")


@login_required
def payment_history(request, payment_type, payment_id):
    """
    تاريخ الدفعة
    """
    try:
        payment = None
        
        if payment_type == "sale":
            # Sale module removed - redirect to payment list
            messages.error(request, "نماذج المبيعات غير متاحة")
            return redirect("financial:dashboard")
        elif payment_type == "purchase":
            try:
                from purchase.models import PurchasePayment
                payment = get_object_or_404(PurchasePayment, pk=payment_id)
            except ImportError:
                messages.error(request, "نماذج المشتريات غير متاحة")
                return redirect("financial:dashboard")
        else:
            messages.error(request, "نوع الدفعة غير صحيح")
            return redirect("financial:dashboard")
        
        # جلب تاريخ التغييرات (إذا كان متاحاً)
        history = []
        if hasattr(payment, 'history'):
            history = payment.history.all()
        
        context = {
            "payment": payment,
            "payment_type": payment_type,
            "history": history,
            "page_title": f"تاريخ الدفعة #{payment.id}",
            "page_icon": "fas fa-history",
        }
        
        return render(request, "financial/banking/payment_history.html", context)
        
    except Exception as e:
        messages.error(request, f"خطأ في عرض تاريخ الدفعة: {str(e)}")
        return redirect("financial:dashboard")


# ============== اكتمل ملف account_views.py بالكامل ==============
# تم نقل جميع دوال الحسابات والتسويات البنكية بنجاح



@login_required
@require_http_methods(["GET"])
@require_permission('financial.view_chartofaccounts')
def get_cash_bank_accounts_api(request):
    """
    API endpoint للحصول على قائمة الحسابات النقدية والبنكية
    """
    try:
        accounts = ChartOfAccounts.objects.filter(
            Q(is_cash_account=True) | Q(is_bank_account=True),
            is_active=True,
            is_leaf=True
        ).order_by('code')
        
        accounts_data = [
            {
                "id": account.id,
                "code": account.code,
                "name": account.name,
                "is_cash": account.is_cash_account,
                "is_bank": account.is_bank_account,
                "balance": float(account.get_balance() or 0)
            }
            for account in accounts
        ]
        
        return JsonResponse({
            "success": True,
            "accounts": accounts_data
        })
        
    except Exception as e:
        return JsonResponse({
            "success": False,
            "error": str(e)
        }, status=500)


@login_required
@require_http_methods(["POST"])
@require_permission('financial.add_journalentry')
def transfer_between_accounts(request):
    """
    API endpoint لتحويل مالي بين الخزائن والحسابات البنكية لدعم العملات المتعددة وفروق العملة
    """
    try:
        from datetime import datetime
        from decimal import Decimal
        from financial.models.currency import Currency
        from financial.models.cost_center import CostCenter
        from financial.services.exchange_rate_service import ExchangeRateService
        from financial.services.exchange_rate_sync_service import ExchangeRateSyncService
        from financial.services.ledger_core_service import LedgerCoreService

        from_account_id = request.POST.get("from_account")
        to_account_id = request.POST.get("to_account")
        source_amount_raw = request.POST.get("amount")
        destination_amount_raw = request.POST.get("destination_amount")
        custom_rate_raw = request.POST.get("exchange_rate")
        transfer_date_str = request.POST.get("transfer_date")
        cost_center_id = request.POST.get("cost_center_id")
        transfer_fee_raw = request.POST.get("transfer_fee", "0")
        fee_account_id = request.POST.get("fee_account_id")
        description = request.POST.get("description", "").strip()

        if not from_account_id or not to_account_id:
            return JsonResponse({"success": False, "error": "يجب تحديد الحساب المصدر والحساب المستهدف"}, status=400)
        if str(from_account_id) == str(to_account_id):
            return JsonResponse({"success": False, "error": "لا يمكن التحويل لنفس الحساب"}, status=400)
        if not source_amount_raw:
            return JsonResponse({"success": False, "error": "يجب تحديد المبلغ المسحوب"}, status=400)

        try:
            source_amount = Decimal(str(source_amount_raw))
            if source_amount <= 0:
                return JsonResponse({"success": False, "error": "المبلغ يجب أن يكون أكبر من صفر"}, status=400)
        except (ValueError, TypeError):
            return JsonResponse({"success": False, "error": "المبلغ غير صحيح"}, status=400)

        from_account = ChartOfAccounts.objects.get(pk=from_account_id)
        to_account = ChartOfAccounts.objects.get(pk=to_account_id)

        from financial.services.treasury_security_service import TreasurySecurityService
        if not request.user.is_superuser and not getattr(request.user, "is_admin", False) and not request.user.has_perm("financial.change_chartofaccounts"):
            can_disb, err = TreasurySecurityService.can_user_disburse(request.user, from_account.id, amount=source_amount)
            if not can_disb:
                return JsonResponse({"success": False, "error": f"غير مصرح لك بالتحويل من هذا الحساب: {err}"}, status=403)
            if not TreasurySecurityService.can_user_deposit(request.user, to_account.id):
                return JsonResponse({"success": False, "error": "غير مصرح لك بالإيداع أو التحويل إلى الحساب المستهدف"}, status=403)

        current_balance = from_account.get_balance() or Decimal("0")
        if source_amount > current_balance:
            return JsonResponse({
                "success": False,
                "error": f"الرصيد المتاح في {from_account.name} ({current_balance} {from_account.currency_symbol}) غير كافٍ"
            }, status=400)

        if transfer_date_str:
            try:
                transfer_date = datetime.strptime(transfer_date_str, "%Y-%m-%d").date()
            except ValueError:
                transfer_date = timezone.localdate()
        else:
            transfer_date = timezone.localdate()

        cost_center_obj = None
        if cost_center_id:
            try:
                cost_center_obj = CostCenter.objects.get(pk=cost_center_id)
            except CostCenter.DoesNotExist:
                pass

        func_curr = ExchangeRateService.get_functional_currency()
        base_code = func_curr.code if func_curr else "EGP"

        from_code = from_account.currency_code
        to_code = to_account.currency_code

        # Rates lookup
        try:
            from_rate = ExchangeRateService.get_rate(from_code, base_code, date=transfer_date)
        except Exception:
            if from_code != base_code:
                raise ValidationError(f"سعر الصرف للعملة ({from_code}) غير مسجل بتاريخ {transfer_date}. يرجى إضافة سعر الصرف أولاً.")
            from_rate = Decimal("1.000000")

        try:
            to_rate = ExchangeRateService.get_rate(to_code, base_code, date=transfer_date)
        except Exception:
            if to_code != base_code:
                raise ValidationError(f"سعر الصرف للعملة ({to_code}) غير مسجل بتاريخ {transfer_date}. يرجى إضافة سعر الصرف أولاً.")
            to_rate = Decimal("1.000000")

        # Base value withdrawn
        source_base_value = (source_amount * from_rate).quantize(Decimal("0.01"))

        # Destination amount calculation
        if destination_amount_raw and Decimal(str(destination_amount_raw)) > 0:
            dest_amount = Decimal(str(destination_amount_raw))
        elif custom_rate_raw and Decimal(str(custom_rate_raw)) > 0:
            custom_rate = Decimal(str(custom_rate_raw))
            dest_amount = (source_amount * custom_rate).quantize(Decimal("0.01"))
        else:
            if from_code == to_code:
                dest_amount = source_amount
            else:
                dest_amount = (source_base_value / to_rate).quantize(Decimal("0.01"))

        dest_base_value = (dest_amount * to_rate).quantize(Decimal("0.01"))

        # Check for Realized FX Gain/Loss
        fx_diff_base = dest_base_value - source_base_value

        # Fees
        try:
            fee_amount = Decimal(str(transfer_fee_raw)) if transfer_fee_raw else Decimal("0.00")
        except Exception:
            fee_amount = Decimal("0.00")

        fee_account = None
        if fee_amount > 0 and fee_account_id:
            try:
                fee_account = ChartOfAccounts.objects.get(pk=fee_account_id)
            except ChartOfAccounts.DoesNotExist:
                pass
        if fee_amount > 0 and not fee_account:
            fee_account = ChartOfAccounts.objects.filter(
                Q(code="50200") | Q(account_type__category="expense"), is_active=True, is_leaf=True
            ).first()

        lines_data = []

        # Line 1: Credit Source Account (Withdrawn)
        lines_data.append({
            "account": from_account,
            "debit": Decimal("0.00"),
            "credit": source_base_value,
            "foreign_debit": Decimal("0.00"),
            "foreign_credit": source_amount,
            "currency": from_code,
            "exchange_rate": from_rate,
            "cost_center": cost_center_obj,
            "description": description or f"تحويل مالي إلى {to_account.name}"
        })

        # Line 2: Debit Destination Account (Deposited)
        lines_data.append({
            "account": to_account,
            "debit": dest_base_value,
            "credit": Decimal("0.00"),
            "foreign_debit": dest_amount,
            "foreign_credit": Decimal("0.00"),
            "currency": to_code,
            "exchange_rate": to_rate,
            "cost_center": cost_center_obj,
            "description": description or f"تحويل مالي من {from_account.name}"
        })

        # Realized FX Gain / Loss adjustment line if needed
        if fx_diff_base != Decimal("0.00"):
            if fx_diff_base > Decimal("0.00"):
                fx_gain_account = ChartOfAccounts.objects.filter(
                    Q(code="71010") | Q(account_type__category="revenue"), is_active=True, is_leaf=True
                ).first()
                if fx_gain_account:
                    lines_data.append({
                        "account": fx_gain_account,
                        "debit": Decimal("0.00"),
                        "credit": fx_diff_base,
                        "foreign_debit": Decimal("0.00"),
                        "foreign_credit": fx_diff_base,
                        "currency": base_code,
                        "exchange_rate": Decimal("1.000000"),
                        "description": f"أرباح فروق عملة محققة عن تحويل {from_account.name} إلى {to_account.name}"
                    })
            else:
                fx_loss_account = ChartOfAccounts.objects.filter(
                    Q(code="71020") | Q(account_type__category="expense"), is_active=True, is_leaf=True
                ).first()
                if fx_loss_account:
                    lines_data.append({
                        "account": fx_loss_account,
                        "debit": abs(fx_diff_base),
                        "credit": Decimal("0.00"),
                        "foreign_debit": abs(fx_diff_base),
                        "foreign_credit": Decimal("0.00"),
                        "currency": base_code,
                        "exchange_rate": Decimal("1.000000"),
                        "description": f"خسائر فروق عملة محققة عن تحويل {from_account.name} إلى {to_account.name}"
                    })

        # Transfer Fee Line
        if fee_amount > 0 and fee_account:
            lines_data.append({
                "account": fee_account,
                "debit": fee_amount,
                "credit": Decimal("0.00"),
                "foreign_debit": fee_amount,
                "foreign_credit": Decimal("0.00"),
                "currency": base_code,
                "exchange_rate": Decimal("1.000000"),
                "description": f"رسوم وعمولات تحويل مالي بين الخزائن"
            })
            lines_data[0]["credit"] += fee_amount

        entry_desc = description or f"تحويل مالي بين {from_account.name} و {to_account.name}"
        draft_entry = LedgerCoreService.create_draft_entry(
            date=transfer_date,
            description=entry_desc,
            reference=f"TRANS-{datetime.now().strftime('%Y%m%d%H%M%S')}",
            entry_type="transfer",
            created_by=request.user,
            lines_data=lines_data
        )
        draft_entry.status = "posted"
        draft_entry.posted_at = timezone.now()
        draft_entry.posted_by = request.user
        draft_entry.save()

        return JsonResponse({
            "success": True,
            "message": f"تم تحويل {source_amount} {from_account.currency_symbol} من {from_account.name} إلى {to_account.name} بنجاح",
            "journal_entry_id": draft_entry.id
        })
    except Exception as e:
        return JsonResponse({"success": False, "error": str(e)}, status=500)


# ==========================================
# إسناد الخزن والحسابات البنكية للمستخدمين
# Granular Zero-Trust Treasury Assignment System
# ==========================================

@login_required
@require_permission('financial.change_chartofaccounts')
def treasury_assignments_list(request):
    """
    شاشة إسناد الخزن والحسابات البنكية للمستخدمين مع الرقابة والسرية التامة
    """
    from django.contrib.auth import get_user_model
    from financial.models.treasury_access import UserTreasuryAccess, TreasuryAccessAuditLog
    from financial.services.treasury_security_service import TreasurySecurityService

    User = get_user_model()

    # جلب جميع الخزن والحسابات النقدية والبنكية
    treasuries = AccountHelperService.get_cash_and_bank_accounts()
    
    # جلب المستخدمين النشطين
    users_qs = User.objects.filter(is_active=True).order_by('username')
    
    # الفلاتر
    user_filter = request.GET.get('user')
    treasury_filter = request.GET.get('treasury')
    perm_type_filter = request.GET.get('perm_type')  # 'deposit', 'disburse', 'both'

    assignments = UserTreasuryAccess.objects.select_related('user', 'treasury', 'assigned_by', 'treasury__currency').order_by('user__username', 'treasury__code')

    if user_filter:
        assignments = assignments.filter(user_id=user_filter)
    if treasury_filter:
        assignments = assignments.filter(treasury_id=treasury_filter)
    if perm_type_filter == 'deposit':
        assignments = assignments.filter(can_deposit=True)
    elif perm_type_filter == 'disburse':
        assignments = assignments.filter(can_disburse=True)
    elif perm_type_filter == 'both':
        assignments = assignments.filter(can_deposit=True, can_disburse=True)

    # إحصائيات سريعة
    total_assignments_count = UserTreasuryAccess.objects.count()
    users_with_access_count = UserTreasuryAccess.objects.values('user').distinct().count()
    deposit_perms_count = UserTreasuryAccess.objects.filter(can_deposit=True).count()
    disburse_perms_count = UserTreasuryAccess.objects.filter(can_disburse=True).count()

    # سجلات التدقيق الأخيرة
    recent_audits = TreasuryAccessAuditLog.objects.select_related('user', 'treasury', 'performed_by').order_by('-created_at')[:10]

    from core.utils import paginate_queryset
    pagination_context = paginate_queryset(assignments, request, default_per_page=25)
    page_obj = pagination_context["page_obj"]

    header_buttons = [
        {
            "url": reverse("financial:cash_and_bank_accounts_list"),
            "icon": "fas fa-money-bill-wave",
            "text": _("الحسابات النقدية والبنكية"),
            "class": "btn-outline-secondary me-2",
        },
        {
            "toggle": "modal",
            "target": "#bulkAssignmentModal",
            "icon": "fas fa-plus-circle",
            "text": _("إسناد خزينة جديد / جماعي"),
            "class": "btn-primary fw-bold",
        }
    ]

    breadcrumb_items = [
        {"title": _("الرئيسية"), "url": reverse("core:dashboard"), "icon": "fas fa-home"},
        {"title": _("الإدارة المالية"), "url": reverse("financial:chart_of_accounts_list"), "icon": "fas fa-calculator"},
        {"title": _("الحسابات النقدية"), "url": reverse("financial:cash_and_bank_accounts_list"), "icon": "fas fa-money-bill-wave"},
        {"title": _("إسناد الخزن والبنوك"), "active": True},
    ]

    context = {
        "assignments": page_obj,
        "page_obj": page_obj,
        **pagination_context,
        "treasuries": treasuries,
        "users": users_qs,
        "total_assignments_count": total_assignments_count,
        "users_with_access_count": users_with_access_count,
        "deposit_perms_count": deposit_perms_count,
        "disburse_perms_count": disburse_perms_count,
        "recent_audits": recent_audits,
        "title": _("إسناد الخزن والحسابات البنكية"),
        "page_title": _("إسناد الخزن والحسابات البنكية"),
        "subtitle": _("حوكمة مالية ورقابة شاملة على صلاحيات الإيداع والصرف للمستخدمين"),
        "page_subtitle": _("حوكمة مالية ورقابة شاملة على صلاحيات الإيداع والصرف للمستخدمين"),
        "icon": "fas fa-user-shield",
        "page_icon": "fas fa-user-shield",
        "header_buttons": header_buttons,
        "breadcrumb_items": breadcrumb_items,
        "selected_user": user_filter,
        "selected_treasury": treasury_filter,
        "selected_perm_type": perm_type_filter,
    }

    return render(request, "financial/treasury/treasury_assignments.html", context)


@login_required
@require_permission('financial.change_usertreasuryaccess')
@require_http_methods(["POST"])
def treasury_assignment_toggle_api(request):
    """
    تعديل فوري لصلاحية إيداع أو صرف عبر AJAX مع تسجيل التدقيق
    """
    try:
        from financial.models.treasury_access import UserTreasuryAccess, TreasuryAccessAuditLog
        from financial.services.treasury_security_service import TreasurySecurityService

        data = json.loads(request.body)
        assignment_id = data.get('assignment_id')
        field = data.get('field')  # 'can_deposit' or 'can_disburse' or 'is_default'
        value = bool(data.get('value'))

        assignment = get_object_or_404(UserTreasuryAccess, id=assignment_id)
        if not request.user.is_superuser and assignment.user_id == request.user.id:
            return JsonResponse({'success': False, 'error': 'لا يمكنك تعديل صلاحياتك الشخصية على الخزينة.'}, status=403)
        
        old_perms = {
            'can_deposit': assignment.can_deposit,
            'can_disburse': assignment.can_disburse,
            'is_default': assignment.is_default
        }

        if field == 'can_deposit':
            assignment.can_deposit = value
        elif field == 'can_disburse':
            assignment.can_disburse = value
        elif field == 'is_default':
            if value:
                # إلغاء الافتراضي عن باقي خزن هذا المستخدم بنفس العملة
                UserTreasuryAccess.objects.filter(
                    user=assignment.user,
                    treasury__currency=assignment.treasury.currency
                ).exclude(id=assignment.id).update(is_default=False)
            assignment.is_default = value
        else:
            return JsonResponse({'success': False, 'error': 'حقل غير معروف'}, status=400)

        # التحقق من وجود صلاحية واحدة على الأقل
        if not assignment.can_deposit and not assignment.can_disburse:
            return JsonResponse({'success': False, 'error': 'يجب منح المستخدم صلاحية واحدة على الأقل (إيداع أو صرف).'}, status=400)

        assignment.save()

        # تسجيل التدقيق
        TreasuryAccessAuditLog.objects.create(
            user=assignment.user,
            treasury=assignment.treasury,
            action="UPDATED",
            old_permissions=old_perms,
            new_permissions={
                'can_deposit': assignment.can_deposit,
                'can_disburse': assignment.can_disburse,
                'is_default': assignment.is_default
            },
            performed_by=request.user,
            ip_address=request.META.get('REMOTE_ADDR'),
            notes=f"تعديل صلاحية {field} إلى {value} من مصفوفة الإسناد"
        )

        TreasurySecurityService.invalidate_user_cache(assignment.user_id)

        return JsonResponse({
            'success': True,
            'message': 'تم تحديث الصلاحية بنجاح.',
            'can_deposit': assignment.can_deposit,
            'can_disburse': assignment.can_disburse,
            'is_default': assignment.is_default
        })
    except Http404:
        return JsonResponse({'success': False, 'error': 'السجل المطلوب غير موجود.'}, status=404)
    except Exception:
        logger.exception("Error in treasury_assignment_toggle_api")
        return JsonResponse({'success': False, 'error': 'حدث خطأ أثناء تحديث صلاحية الخزينة.'}, status=500)


@login_required
@require_permission('financial.add_usertreasuryaccess')
@require_http_methods(["POST"])
def treasury_assignment_bulk_save_api(request):
    """
    إسناد جماعي لخزينة أو عدة مستخدمين مع تحديد الأسقف المالية والصلاحيات
    """
    try:
        from django.contrib.auth import get_user_model
        from financial.models.treasury_access import UserTreasuryAccess, TreasuryAccessAuditLog
        from financial.services.treasury_security_service import TreasurySecurityService

        User = get_user_model()
        data = json.loads(request.body)

        user_ids = data.get('user_ids', [])
        treasury_id = data.get('treasury_id')
        can_deposit = bool(data.get('can_deposit', True))
        can_disburse = bool(data.get('can_disburse', False))
        valid_from = data.get('valid_from') or None
        valid_until = data.get('valid_until') or None
        max_single_limit = data.get('max_single_disbursement_limit') or None
        daily_limit = data.get('daily_disbursement_limit') or None
        is_default = bool(data.get('is_default', False))
        notes = data.get('notes', '')

        if not user_ids or not treasury_id:
            return JsonResponse({'success': False, 'error': 'يرجى اختيار المستخدمين والخزينة المستهدفة.'}, status=400)

        if not can_deposit and not can_disburse:
            return JsonResponse({'success': False, 'error': 'يجب تحديد صلاحية واحدة على الأقل (إيداع أو صرف).'}, status=400)

        if not request.user.is_superuser:
            try:
                parsed_user_ids = [int(u_id) for u_id in user_ids]
            except (TypeError, ValueError):
                return JsonResponse({'success': False, 'error': 'معرفات المستخدمين غير صالحة.'}, status=400)
            if request.user.id in parsed_user_ids:
                return JsonResponse({'success': False, 'error': 'لا يمكنك منح أو تعديل صلاحياتك الشخصية على الخزينة.'}, status=403)

        treasury = get_object_or_404(ChartOfAccounts, id=treasury_id)
        current_balance = treasury.get_balance() if hasattr(treasury, 'get_balance') else Decimal('0.00')

        created_count = 0
        updated_count = 0

        with transaction.atomic():
            for u_id in user_ids:
                user_obj = get_object_or_404(User, id=u_id)
                access, created = UserTreasuryAccess.objects.get_or_create(
                    user=user_obj,
                    treasury=treasury,
                    defaults={
                        'can_deposit': can_deposit,
                        'can_disburse': can_disburse,
                        'valid_from': valid_from,
                        'valid_until': valid_until,
                        'max_single_disbursement_limit': max_single_limit,
                        'daily_disbursement_limit': daily_limit,
                        'is_default': is_default,
                        'assigned_by': request.user,
                        'notes': notes,
                    }
                )

                if not created:
                    old_p = {'can_deposit': access.can_deposit, 'can_disburse': access.can_disburse}
                    access.can_deposit = can_deposit
                    access.can_disburse = can_disburse
                    access.valid_from = valid_from
                    access.valid_until = valid_until
                    access.max_single_disbursement_limit = max_single_limit
                    access.daily_disbursement_limit = daily_limit
                    if is_default:
                        access.is_default = True
                    access.assigned_by = request.user
                    if notes:
                        access.notes = notes
                    access.save()
                    updated_count += 1
                else:
                    old_p = {}
                    created_count += 1

                TreasuryAccessAuditLog.objects.create(
                    user=user_obj,
                    treasury=treasury,
                    action="ASSIGNED" if created else "UPDATED",
                    old_permissions=old_p,
                    new_permissions={'can_deposit': can_deposit, 'can_disburse': can_disburse},
                    book_balance_at_change=current_balance,
                    performed_by=request.user,
                    ip_address=request.META.get('REMOTE_ADDR'),
                    notes=notes or "إسناد من نافذة الإسناد الجماعي"
                )

                TreasurySecurityService.invalidate_user_cache(user_obj.id)

        return JsonResponse({
            'success': True,
            'message': f'تمت العملية بنجاح! تم إنشاء {created_count} إسناد وتحديث {updated_count} إسناد.'
        })
    except Http404:
        return JsonResponse({'success': False, 'error': 'السجل المطلوب غير موجود.'}, status=404)
    except Exception:
        logger.exception("Error in treasury_assignment_bulk_save_api")
        return JsonResponse({'success': False, 'error': 'حدث خطأ أثناء حفظ إسناد الخزينة.'}, status=500)


@login_required
@require_permission('financial.delete_usertreasuryaccess')
@require_http_methods(["POST"])
def treasury_assignment_delete_api(request, pk):
    """
    إلغاء إسناد خزينة لمستخدم مع توثيق الرصيد الدفتري في سجل التدقيق
    """
    try:
        from financial.models.treasury_access import UserTreasuryAccess, TreasuryAccessAuditLog
        from financial.services.treasury_security_service import TreasurySecurityService

        assignment = get_object_or_404(UserTreasuryAccess, id=pk)
        if not request.user.is_superuser and assignment.user_id == request.user.id:
            return JsonResponse({'success': False, 'error': 'لا يمكنك إلغاء إسنادك الشخصي على الخزينة.'}, status=403)
        user_obj = assignment.user
        treasury = assignment.treasury
        current_balance = treasury.get_balance() if hasattr(treasury, 'get_balance') else Decimal('0.00')

        TreasuryAccessAuditLog.objects.create(
            user=user_obj,
            treasury=treasury,
            action="REVOKED",
            old_permissions={'can_deposit': assignment.can_deposit, 'can_disburse': assignment.can_disburse},
            new_permissions={},
            book_balance_at_change=current_balance,
            performed_by=request.user,
            ip_address=request.META.get('REMOTE_ADDR'),
            notes="إلغاء الإسناد وسحب الصلاحيات بالكامل"
        )

        user_id = assignment.user_id
        assignment.delete()

        TreasurySecurityService.invalidate_user_cache(user_id)

        return JsonResponse({'success': True, 'message': 'تم إلغاء إسناد الخزينة بنجاح.'})
    except Http404:
        return JsonResponse({'success': False, 'error': 'السجل المطلوب غير موجود.'}, status=404)
    except Exception:
        logger.exception("Error in treasury_assignment_delete_api")
        return JsonResponse({'success': False, 'error': 'حدث خطأ أثناء إلغاء إسناد الخزينة.'}, status=500)

