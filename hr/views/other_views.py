"""
Views متنوعة للموارد البشرية
"""
from .base_imports import *
from ..decorators import hr_manager_required, require_hr
from ..models import Employee, Department, JobTitle, LeaveType, LeaveBalance, Shift, BiometricDevice
from ..models import SalaryComponentTemplate
from core.models import SystemSetting
from datetime import date, timedelta

__all__ = [
    'organization_chart',
    'hr_settings',
    'leave_policy_settings',
    'employee_create_user',
    'employee_link_user',
    'employee_unlink_user',
    'check_employee_email',
    'check_employee_mobile',
    'check_employee_national_id',
    'salary_component_templates_list',
    'salary_component_template_form',
    'salary_component_template_delete',
    'employee_detail_api',
    'contract_check_overlap',
]


# ==================== الهيكل التنظيمي ====================

@login_required
@require_hr
def organization_chart(request):
    """عرض الهيكل التنظيمي"""
    root_departments = Department.objects.filter(parent=None, is_active=True).prefetch_related('sub_departments')
    
    context = {
        'root_departments': root_departments,
        'total_departments': Department.objects.filter(is_active=True).count(),
        'total_employees': Employee.objects.filter(status='active', is_insurance_only=False).count(),
        'total_job_titles': JobTitle.objects.filter(is_active=True).count(),
        
        # بيانات الهيدر الموحد
        'page_title': 'الهيكل التنظيمي',
        'page_subtitle': 'عرض الهيكل التنظيمي للشركة',
        'page_icon': 'fas fa-sitemap',
        'breadcrumb_items': [
            {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
            {'title': 'الموارد البشرية', 'url': reverse('hr:employee_list'), 'icon': 'fas fa-users-cog'},
            {'title': 'الإعدادات', 'url': reverse('hr:hr_settings'), 'icon': 'fas fa-cog'},
            {'title': 'الهيكل التنظيمي', 'active': True},
        ],
    }
    return render(request, 'hr/organization/chart.html', context)


# ==================== إعدادات الموارد البشرية ====================

@login_required
@hr_manager_required
def hr_settings(request):
    """صفحة إعدادات الموارد البشرية"""
    if request.method == 'POST':
        action = request.POST.get('action', 'leave_settings')

        if action == 'insurance_settings':
            for key in ['hr_insurance_employee_share', 'hr_insurance_employer_share']:
                if key in request.POST:
                    SystemSetting.objects.update_or_create(
                        key=key,
                        defaults={
                            'value': request.POST.get(key),
                            'data_type': 'decimal',
                            'group': 'hr',
                            'is_active': True,
                        }
                    )
            messages.success(request, 'تم حفظ إعدادات التأمينات بنجاح')
            return redirect('hr:hr_settings')

        if action == 'attendance_settings':
            # حفظ إعدادات الحضور والعمل الإضافي والسياسات
            import json

            # أيام الإجازة الأسبوعية (checkboxes متعددة)
            off_days = request.POST.getlist('hr_weekly_off_days')
            off_days_int = [int(d) for d in off_days if d.isdigit()]
            SystemSetting.objects.update_or_create(
                key='hr_weekly_off_days',
                defaults={'value': json.dumps(off_days_int), 'data_type': 'json', 'group': 'hr', 'is_active': True}
            )

            # دقائق السماح الشهري
            grace = request.POST.get('hr_monthly_grace_minutes', '0')
            SystemSetting.objects.update_or_create(
                key='hr_monthly_grace_minutes',
                defaults={'value': grace, 'data_type': 'integer', 'group': 'hr', 'is_active': True}
            )

            # فلسفة فترة السماح
            grace_mode = request.POST.get('hr_grace_period_mode', 'hard_threshold')
            SystemSetting.objects.update_or_create(
                key='hr_grace_period_mode',
                defaults={'value': grace_mode, 'data_type': 'string', 'group': 'hr', 'is_active': True}
            )

            # تفعيل العمل الإضافي
            overtime = 'true' if 'hr_overtime_enabled' in request.POST else 'false'
            SystemSetting.objects.update_or_create(
                key='hr_overtime_enabled',
                defaults={'value': overtime, 'data_type': 'boolean', 'group': 'hr', 'is_active': True}
            )

            # معاملات وضوابط الإضافي
            for key, dt in [
                ('hr_overtime_rate_regular', 'decimal'),
                ('hr_overtime_rate_holiday', 'decimal'),
                ('hr_overtime_min_minutes', 'integer'),
                ('hr_overtime_max_daily_hours', 'decimal'),
                ('hr_overtime_late_offset_policy', 'string'),
                ('hr_overtime_late_offset_ratio', 'decimal'),
                ('hr_daily_wage_divisor', 'string'),
                ('hr_missing_checkout_policy', 'string'),
                ('hr_default_shift_id', 'integer'),
                ('hr_max_monthly_late_penalty_days', 'integer'),
            ]:
                if key in request.POST:
                    val = request.POST.get(key, '').strip()
                    SystemSetting.objects.update_or_create(
                        key=key,
                        defaults={'value': val, 'data_type': dt, 'group': 'hr', 'is_active': True}
                    )

            # يوم بداية دورة الرواتب
            start_day = request.POST.get('payroll_cycle_start_day', '1').strip()
            if start_day.isdigit() and 1 <= int(start_day) <= 28:
                SystemSetting.objects.update_or_create(
                    key='payroll_cycle_start_day',
                    defaults={'value': start_day, 'data_type': 'integer', 'group': 'hr', 'is_active': True}
                )

            messages.success(request, 'تم حفظ إعدادات الحضور والعمل الإضافي بنجاح')
            return redirect('hr:hr_settings')
            
        if action == 'permission_settings':
            # حفظ إعدادات الأذونات
            permission_settings = [
                'hr_permission_max_count_monthly',
                'hr_permission_max_hours_monthly',
            ]
            
            for setting_key in permission_settings:
                if setting_key in request.POST:
                    value = request.POST.get(setting_key)
                    SystemSetting.objects.filter(key=setting_key).update(value=value)
                    
            messages.success(request, 'تم حفظ إعدادات الأذونات بنجاح')
            return redirect('hr:hr_settings')

        # حفظ إعدادات الإجازات (الـ action الافتراضي)
        numeric_settings = [
            'leave_accrual_probation_months',
            'leave_accrual_partial_percentage',
            'leave_accrual_full_months',
            'leave_rollover_max_days',
            'leave_partial_after_months',
            'leave_annual_partial_days',
            'leave_emergency_partial_days',
            'leave_annual_full_days',
            'leave_emergency_full_days',
            'leave_senior_age_threshold',
            'leave_senior_service_years',
            'leave_senior_annual_days',
            'leave_senior_emergency_days',
        ]

        for setting_key in numeric_settings:
            if setting_key in request.POST:
                value = request.POST.get(setting_key)
                SystemSetting.objects.filter(key=setting_key).update(value=value)

        # الـ checkboxes
        checkbox_settings = [
            'leave_auto_create_balances',
            'leave_rollover_enabled',
            'leave_encashment_enabled',
        ]

        for setting_key in checkbox_settings:
            value = 'true' if setting_key in request.POST else 'false'
            SystemSetting.objects.filter(key=setting_key).update(value=value)

        if 'leave_year_reference' in request.POST:
            SystemSetting.objects.filter(key='leave_year_reference').update(
                value=request.POST.get('leave_year_reference')
            )

        messages.success(request, 'تم حفظ إعدادات الإجازات بنجاح')
        return redirect('hr:hr_settings')    
    # جلب إعدادات التأمينات
    insurance_settings = {
        'employee_share': SystemSetting.get_setting('hr_insurance_employee_share', 0),
        'employer_share': SystemSetting.get_setting('hr_insurance_employer_share', 0),
    }

    # جلب إعدادات الإجازات
    leave_settings = {
        'probation_months':    SystemSetting.get_setting('leave_accrual_probation_months', 3),
        'partial_percentage':  SystemSetting.get_setting('leave_accrual_partial_percentage', 25),
        'full_months':         SystemSetting.get_setting('leave_accrual_full_months', 6),
        'auto_create':         SystemSetting.get_setting('leave_auto_create_balances', True),
        'rollover_enabled':    SystemSetting.get_setting('leave_rollover_enabled', False),
        'rollover_max_days':   SystemSetting.get_setting('leave_rollover_max_days', 7),
        'partial_after_months':    SystemSetting.get_setting('leave_partial_after_months', 6),
        'annual_partial_days':     SystemSetting.get_setting('leave_annual_partial_days', 7),
        'emergency_partial_days':  SystemSetting.get_setting('leave_emergency_partial_days', 3),
        'annual_full_days':        SystemSetting.get_setting('leave_annual_full_days', 21),
        'emergency_full_days':     SystemSetting.get_setting('leave_emergency_full_days', 7),
        'senior_age_threshold':    SystemSetting.get_setting('leave_senior_age_threshold', 50),
        'senior_service_years':    SystemSetting.get_setting('leave_senior_service_years', 10),
        'senior_annual_days':      SystemSetting.get_setting('leave_senior_annual_days', 30),
        'senior_emergency_days':   SystemSetting.get_setting('leave_senior_emergency_days', 10),
        'year_reference':          SystemSetting.get_setting('leave_year_reference', 'calendar_year'),
        'encashment_enabled':      SystemSetting.get_setting('leave_encashment_enabled', False),
    }

    leave_types = LeaveType.objects.filter(is_active=True).order_by('code')

    # جلب إعدادات الحضور والعمل الإضافي
    attendance_settings = {
        'weekly_off_days': SystemSetting.get_setting('hr_weekly_off_days', [4]),
        'monthly_grace_minutes': SystemSetting.get_setting('hr_monthly_grace_minutes', 0),
        'grace_period_mode': SystemSetting.get_setting('hr_grace_period_mode', 'hard_threshold'),
        'overtime_enabled': SystemSetting.get_setting('hr_overtime_enabled', True),
        'overtime_rate_regular': SystemSetting.get_setting('hr_overtime_rate_regular', '1.5'),
        'overtime_rate_holiday': SystemSetting.get_setting('hr_overtime_rate_holiday', '2.0'),
        'overtime_min_minutes': SystemSetting.get_setting('hr_overtime_min_minutes', 30),
        'overtime_max_daily_hours': SystemSetting.get_setting('hr_overtime_max_daily_hours', '4.0'),
        'overtime_late_offset_policy': SystemSetting.get_setting('hr_overtime_late_offset_policy', 'independent'),
        'overtime_late_offset_ratio': SystemSetting.get_setting('hr_overtime_late_offset_ratio', '1.0'),
        'daily_wage_divisor': SystemSetting.get_setting('hr_daily_wage_divisor', '30'),
        'missing_checkout_policy': SystemSetting.get_setting('hr_missing_checkout_policy', 'notify_hr'),
        'default_shift_id': SystemSetting.get_setting('hr_default_shift_id', ''),
        'max_monthly_late_penalty_days': SystemSetting.get_setting('hr_max_monthly_late_penalty_days', ''),
        'payroll_cycle_start_day': SystemSetting.get_setting('payroll_cycle_start_day', 1),
    }
    
    # جلب إعدادات الأذونات
    permission_settings = {
        'max_count_monthly': SystemSetting.get_setting('hr_permission_max_count_monthly', 2),
        'max_hours_monthly': SystemSetting.get_setting('hr_permission_max_hours_monthly', 2),
    }
    
    # إحصائيات قوالب مكونات الراتب
    salary_templates_earnings = SalaryComponentTemplate.objects.filter(component_type='earning', is_active=True).count()
    salary_templates_deductions = SalaryComponentTemplate.objects.filter(component_type='deduction', is_active=True).count()
    
    context = {
        'active_menu': 'hr',
        'leave_settings': leave_settings,
        'leave_types': leave_types,
        'attendance_settings': attendance_settings,
        'permission_settings': permission_settings,
        'departments_count': Department.objects.filter(is_active=True).count(),
        'total_departments': Department.objects.count(),
        'job_titles_count': JobTitle.objects.filter(is_active=True).count(),
        'total_job_titles': JobTitle.objects.count(),
        'shifts_count': Shift.objects.filter(is_active=True).count(),
        'total_shifts': Shift.objects.count(),
        'all_shifts': Shift.objects.filter(is_active=True),
        'biometric_devices_count': BiometricDevice.objects.filter(is_active=True).count(),
        'total_biometric_devices': BiometricDevice.objects.count(),
        'leave_balances_count': LeaveBalance.objects.count(),
        'employees_with_balance': LeaveBalance.objects.values('employee').distinct().count(),
        'salary_templates_earnings': salary_templates_earnings,
        'salary_templates_deductions': salary_templates_deductions,
        'insurance_settings': insurance_settings,
        
        # بيانات الهيدر الموحد
        'page_title': 'إعدادات الموارد البشرية',
        'page_subtitle': 'إدارة وتكوين إعدادات نظام الموارد البشرية',
        'page_icon': 'fas fa-cog',
        'header_buttons': [
            {
                'url': reverse('hr:employee_list'),
                'icon': 'fa-arrow-right',
                'text': 'العودة للوحة التحكم',
                'class': 'btn-outline-secondary',
            }
        ],
        'breadcrumb_items': [
            {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
            {'title': 'الموارد البشرية', 'url': reverse('hr:employee_list'), 'icon': 'fas fa-users-cog'},
            {'title': 'الإعدادات', 'active': True},
        ],
    }
    return render(request, 'hr/settings.html', context)


# ==================== إعدادات سياسة الإجازات ====================

@login_required
@hr_manager_required
def leave_policy_settings(request):
    """صفحة إعدادات سياسة الإجازات المتكاملة"""

    if request.method == 'POST':
        # الأرقام
        numeric_settings = [
            'leave_accrual_probation_months',
            'leave_accrual_partial_percentage',
            'leave_accrual_full_months',
            'leave_rollover_max_days',
            'leave_partial_after_months',
            'leave_annual_partial_days',
            'leave_emergency_partial_days',
            'leave_annual_full_days',
            'leave_emergency_full_days',
            'leave_senior_age_threshold',
            'leave_senior_service_years',
            'leave_senior_annual_days',
            'leave_senior_emergency_days',
        ]
        for key in numeric_settings:
            if key in request.POST:
                SystemSetting.objects.filter(key=key).update(value=request.POST.get(key))

        # الـ checkboxes
        for key in ['leave_auto_create_balances', 'leave_rollover_enabled', 'leave_encashment_enabled']:
            SystemSetting.objects.filter(key=key).update(
                value='true' if key in request.POST else 'false'
            )

        # مرجع دورة الإجازات
        if 'leave_year_reference' in request.POST:
            SystemSetting.objects.filter(key='leave_year_reference').update(
                value=request.POST.get('leave_year_reference')
            )

        messages.success(request, 'تم حفظ إعدادات سياسة الإجازات بنجاح')
        return redirect('hr:leave_policy_settings')

    # جلب الإعدادات
    s = SystemSetting.get_setting
    leave_settings = {
        'probation_months':       s('leave_accrual_probation_months', 3),
        'partial_percentage':     s('leave_accrual_partial_percentage', 25),
        'full_months':            s('leave_accrual_full_months', 6),
        'auto_create':            s('leave_auto_create_balances', True),
        'rollover_enabled':       s('leave_rollover_enabled', False),
        'rollover_max_days':      s('leave_rollover_max_days', 7),
        'partial_after_months':   s('leave_partial_after_months', 6),
        'annual_partial_days':    s('leave_annual_partial_days', 7),
        'emergency_partial_days': s('leave_emergency_partial_days', 3),
        'annual_full_days':       s('leave_annual_full_days', 21),
        'emergency_full_days':    s('leave_emergency_full_days', 7),
        'senior_age_threshold':   s('leave_senior_age_threshold', 50),
        'senior_service_years':   s('leave_senior_service_years', 10),
        'senior_annual_days':     s('leave_senior_annual_days', 30),
        'senior_emergency_days':  s('leave_senior_emergency_days', 10),
        'year_reference':         s('leave_year_reference', 'calendar_year'),
        'encashment_enabled':     s('leave_encashment_enabled', False),
    }

    leave_types = LeaveType.objects.filter(is_active=True).order_by('category', 'code')

    context = {
        'leave_settings': leave_settings,
        'leave_types':    leave_types,
        'page_title':     'إعدادات سياسة الإجازات',
        'page_subtitle':  'تكوين قواعد الاستحقاق والترحيل والتحويل المالي',
        'page_icon':      'fas fa-sliders-h',
        'header_buttons': [
            {
                'form_id': 'leave-policy-form',
                'icon':    'fa-save',
                'text':    'حفظ الإعدادات',
                'class':   'btn-primary',
            },
            {
                'url':   reverse('hr:hr_settings'),
                'icon':  'fa-arrow-right',
                'text':  'رجوع',
                'class': 'btn-outline-secondary',
            },
        ],
        'breadcrumb_items': [
            {'title': 'الرئيسية',       'url': reverse('core:dashboard'),   'icon': 'fas fa-home'},
            {'title': 'الموارد البشرية', 'url': reverse('hr:employee_list'), 'icon': 'fas fa-users-cog'},
            {'title': 'الإعدادات',       'url': reverse('hr:hr_settings'),   'icon': 'fas fa-cog'},
            {'title': 'سياسة الإجازات', 'active': True},
        ],
    }
    return render(request, 'hr/leave_policy_settings.html', context)


# ==================== ربط الموظفين بالمستخدمين ====================

@login_required
@hr_manager_required
@require_POST
def employee_create_user(request, pk):
    """إنشاء حساب مستخدم لموظف"""
    from ..services.user_employee_service import UserEmployeeService
    
    employee = get_object_or_404(Employee, pk=pk)
    
    if employee.user:
        messages.warning(request, 'الموظف مرتبط بمستخدم بالفعل')
        return redirect('hr:employee_detail', pk=pk)
    
    username = request.POST.get('username')
    password = request.POST.get('password')
    send_email = request.POST.get('send_email') == 'on'
    
    try:
        user, created_password = UserEmployeeService.create_user_for_employee(
            employee=employee,
            username=username,
            password=password,
            send_email=send_email
        )
        
        if send_email:
            messages.success(request, f'تم إنشاء الحساب بنجاح وإرسال البيانات للبريد: {employee.work_email}')
        else:
            messages.success(request, f'تم إنشاء الحساب بنجاح - اسم المستخدم: {username}')
        
    except Exception as e:
        messages.error(request, f'خطأ: {str(e)}')
    
    return redirect('hr:employee_detail', pk=pk)


@login_required
@hr_manager_required
@require_POST
def employee_link_user(request, pk):
    """ربط موظف بمستخدم موجود"""
    from ..services.user_employee_service import UserEmployeeService
    from django.contrib.auth import get_user_model
    
    User = get_user_model()
    employee = get_object_or_404(Employee, pk=pk)
    
    if employee.user:
        messages.warning(request, 'الموظف مرتبط بمستخدم بالفعل')
        return redirect('hr:employee_detail', pk=pk)
    
    user_id = request.POST.get('user_id')
    if not user_id or not str(user_id).isdigit():
        messages.error(request, 'معرف المستخدم غير صالح')
        return redirect('hr:employee_detail', pk=pk)
    
    try:
        user = User.objects.get(pk=int(user_id))
        if (user.is_superuser or getattr(user, 'is_admin', False)) and not request.user.is_superuser:
            messages.error(request, 'غير مصرح لك بربط حساب مدير نظام أو مسؤول رئيسي')
            return redirect('hr:employee_detail', pk=pk)
        UserEmployeeService.link_existing_user_to_employee(employee, user)
        messages.success(request, f'تم ربط الموظف بالمستخدم: {user.username}')
    except User.DoesNotExist:
        messages.error(request, 'المستخدم غير موجود')
    except Exception as e:
        messages.error(request, f'خطأ: {str(e)}')
    
    return redirect('hr:employee_detail', pk=pk)


@login_required
@hr_manager_required
@require_POST
def employee_unlink_user(request, pk):
    """فك ربط موظف من مستخدم"""
    employee = get_object_or_404(Employee, pk=pk)
    
    if not employee.user:
        messages.warning(request, 'الموظف غير مرتبط بمستخدم')
        return redirect('hr:employee_detail', pk=pk)
    
    if (employee.user.is_superuser or getattr(employee.user, 'is_admin', False)) and not request.user.is_superuser:
        messages.error(request, 'غير مصرح لك بفك ربط حساب مدير نظام أو مسؤول رئيسي')
        return redirect('hr:employee_detail', pk=pk)
    
    username = employee.user.username
    employee.user = None
    employee.save()
    messages.success(request, f'تم فك الربط من المستخدم: {username}')
    
    return redirect('hr:employee_detail', pk=pk)


# ==================== API للتحقق من التكرار ====================

@login_required
def check_employee_email(request):
    """التحقق من تكرار البريد الإلكتروني"""
    if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.has_perm('hr.view_employee') or request.user.has_perm('hr.add_employee') or request.user.has_perm('hr.can_manage_employees')):
        return JsonResponse({'available': False, 'message': 'غير مصرح لك بالتحقق'}, status=403)
    email = request.GET.get('email', '')
    employee_id = request.GET.get('employee_id', None)
    
    if not email:
        return JsonResponse({'available': True})
    
    query = Employee.objects.filter(work_email=email)
    if employee_id:
        query = query.exclude(pk=employee_id)
    
    exists = query.exists()
    
    return JsonResponse({
        'available': not exists,
        'message': 'هذا البريد الإلكتروني مستخدم بالفعل' if exists else 'البريد الإلكتروني متاح'
    })


@login_required
def check_employee_mobile(request):
    """التحقق من تكرار رقم الموبايل"""
    if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.has_perm('hr.view_employee') or request.user.has_perm('hr.add_employee') or request.user.has_perm('hr.can_manage_employees')):
        return JsonResponse({'available': False, 'message': 'غير مصرح لك بالتحقق'}, status=403)
    mobile = request.GET.get('mobile', '')
    employee_id = request.GET.get('employee_id', None)
    
    if not mobile:
        return JsonResponse({'available': True})
    
    query = Employee.objects.filter(mobile_phone=mobile)
    if employee_id:
        query = query.exclude(pk=employee_id)
    
    exists = query.exists()
    
    return JsonResponse({
        'available': not exists,
        'message': 'رقم الموبايل مستخدم بالفعل' if exists else 'رقم الموبايل متاح'
    })


@login_required
def check_employee_national_id(request):
    """التحقق من تكرار الرقم القومي"""
    if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.has_perm('hr.view_employee') or request.user.has_perm('hr.add_employee') or request.user.has_perm('hr.can_manage_employees')):
        return JsonResponse({'available': False, 'message': 'غير مصرح لك بالتحقق'}, status=403)
    national_id = request.GET.get('national_id', '')
    employee_id = request.GET.get('employee_id', None)
    
    if not national_id:
        return JsonResponse({'available': True})
    
    query = Employee.objects.filter(national_id=national_id)
    if employee_id:
        query = query.exclude(pk=employee_id)
    
    exists = query.exists()
    
    return JsonResponse({
        'available': not exists,
        'message': 'هذا الرقم القومي مستخدم بالفعل' if exists else 'الرقم القومي متاح'
    })


# ==================== Salary Component Templates ====================

@login_required
@hr_manager_required
def salary_component_templates_list(request):
    """قائمة قوالب مكونات الراتب"""
    from django.urls import reverse
    
    templates = SalaryComponentTemplate.objects.all().order_by('component_type', 'order', 'name')
    
    context = {
        'templates': templates,
        'earnings': templates.filter(component_type='earning'),
        'deductions': templates.filter(component_type='deduction'),
        'page_title': 'قوالب مكونات الراتب',
        'page_subtitle': 'إدارة بنود المستحقات والاستقطاعات',
        'page_icon': 'fas fa-clipboard-list',
        'header_buttons': [
            {
                'url': reverse('hr:salary_component_template_form'),
                'icon': 'fa-plus',
                'text': 'إضافة قالب جديد',
                'class': 'btn-primary',
            },
        ],
        'breadcrumb_items': [
            {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
            {'title': 'الموارد البشرية', 'url': reverse('hr:employee_list'), 'icon': 'fas fa-users'},
            {'title': 'الإعدادات', 'url': reverse('hr:hr_settings'), 'icon': 'fas fa-cog'},
            {'title': 'قوالب مكونات الراتب', 'active': True},
        ],
    }
    return render(request, 'hr/salary_component_templates/list.html', context)


@login_required
@hr_manager_required
def salary_component_template_form(request, pk=None):
    """نموذج إضافة/تعديل قالب مكون الراتب"""
    from django.urls import reverse
    from ..forms.salary_component_template_forms import SalaryComponentTemplateForm
    
    template = None
    if pk:
        template = get_object_or_404(SalaryComponentTemplate, pk=pk)
    
    if request.method == 'POST':
        form = SalaryComponentTemplateForm(request.POST, instance=template)
        if form.is_valid():
            template = form.save()
            messages.success(request, f'تم {"تعديل" if pk else "إضافة"} القالب بنجاح')
            return redirect('hr:salary_component_templates_list')
    else:
        form = SalaryComponentTemplateForm(instance=template)
    
    is_edit = pk is not None
    context = {
        'form': form,
        'template': template,
        'is_edit': is_edit,
        'page_title': f'{"تعديل" if is_edit else "إضافة"} قالب مكون الراتب',
        'page_subtitle': f'{"تعديل بيانات القالب" if is_edit else "إضافة قالب جديد للمستحقات أو الاستقطاعات"}',
        'page_icon': f'fas fa-{"edit" if is_edit else "plus"}',
        'header_buttons': [
            {
                'url': reverse('hr:salary_component_templates_list'),
                'icon': 'fa-arrow-right',
                'text': 'رجوع',
                'class': 'btn-secondary',
            },
        ],
        'breadcrumb_items': [
            {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
            {'title': 'الموارد البشرية', 'url': reverse('hr:employee_list'), 'icon': 'fas fa-users'},
            {'title': 'الإعدادات', 'url': reverse('hr:hr_settings'), 'icon': 'fas fa-cog'},
            {'title': 'قوالب مكونات الراتب', 'url': reverse('hr:salary_component_templates_list'), 'icon': 'fas fa-clipboard-list'},
            {'title': 'تعديل' if is_edit else 'إضافة', 'active': True},
        ],
    }
    return render(request, 'hr/salary_component_templates/form.html', context)


@login_required
@hr_manager_required
def salary_component_template_delete(request, pk):
    """حذف قالب مكون الراتب"""
    template = get_object_or_404(SalaryComponentTemplate, pk=pk)
    
    if request.method == 'POST':
        template_name = template.name
        template.delete()
        messages.success(request, f'تم حذف القالب "{template_name}" بنجاح')
        return redirect('hr:salary_component_templates_list')
    
    item_fields = [
        {'label': 'الاسم', 'value': template.name},
        {'label': 'النوع', 'value': template.get_component_type_display()},
    ]
    
    if template.formula:
        item_fields.append({'label': 'الصيغة', 'value': template.formula})
    if template.default_amount:
        item_fields.append({'label': 'المبلغ', 'value': template.default_amount})
    
    context = {
        'template': template,
        'item_fields': item_fields,
    }
    return render(request, 'hr/salary_component_templates/delete_modal.html', context)


# ==================== APIs متنوعة ====================

def _can_view_employee_record(user, employee_pk):
    """التحقق من صلاحية عرض بيانات موظف (فريق HR أو صاحب الملف نفسه)."""
    if (
        user.is_superuser
        or getattr(user, 'is_admin', False)
        or user.has_perm('hr.view_employee')
        or user.has_perm('hr.add_employee')
        or user.has_perm('hr.change_employee')
        or user.has_perm('hr.can_manage_employees')
    ):
        return True
    own_emp = getattr(user, 'employee_profile', None) or getattr(user, 'employee', None)
    return bool(own_emp and own_emp.pk == employee_pk)


@login_required
@require_http_methods(["GET"])
def employee_detail_api(request, pk):
    """API لجلب بيانات الموظف"""
    if not _can_view_employee_record(request.user, pk):
        return JsonResponse({'error': 'غير مصرح لك بالوصول لبيانات هذا الموظف'}, status=403)
    import logging
    logger = logging.getLogger(__name__)
    
    try:
        employee = Employee.objects.select_related('job_title', 'department', 'shift').get(pk=pk)
        
        data = {
            'id': employee.id,
            'employee_number': employee.employee_number,
            'name': employee.name,
        }
        
        # جلب رقم البصمة
        from ..models import BiometricUserMapping
        biometric_mapping = BiometricUserMapping.objects.filter(employee=employee, is_active=True).first()
        data['biometric_user_id'] = biometric_mapping.biometric_user_id if biometric_mapping else None
        
        # الوظيفة
        data['job_title'] = employee.job_title.id if employee.job_title else None
        data['job_title_name'] = str(employee.job_title) if employee.job_title else None
        
        # القسم
        data['department'] = employee.department.id if employee.department else None
        data['department_name'] = str(employee.department) if employee.department else None
        
        # الوردية
        if employee.shift:
            from hr.models.attendance import RamadanSettings
            from datetime import date as date_cls, datetime
            # استخدام perm_date من الـ query params إن وُجد
            perm_date_str = request.GET.get('perm_date')
            if perm_date_str:
                try:
                    target_date = datetime.strptime(perm_date_str, '%Y-%m-%d').date()
                except ValueError:
                    target_date = date_cls.today()
            else:
                target_date = date_cls.today()

            ramadan = RamadanSettings.objects.filter(
                start_date__lte=target_date,
                end_date__gte=target_date
            ).first()
            if ramadan and employee.shift.ramadan_start_time and employee.shift.ramadan_end_time:
                shift_start = employee.shift.ramadan_start_time.strftime('%H:%M')
                shift_end = employee.shift.ramadan_end_time.strftime('%H:%M')
            else:
                shift_start = employee.shift.start_time.strftime('%H:%M')
                shift_end = employee.shift.end_time.strftime('%H:%M')
            data['shift'] = {
                'id': employee.shift.id,
                'name': employee.shift.name,
                'start_time': shift_start,
                'end_time': shift_end,
            }
        else:
            data['shift'] = None
        
        return JsonResponse(data)
        
    except Employee.DoesNotExist:
        return JsonResponse({'error': 'الموظف غير موجود'}, status=404)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def employee_shift_api(request, pk):
    """API مخصص لجلب بيانات وردية الموظف لصفحة طلب الإذن"""
    if not _can_view_employee_record(request.user, pk):
        return JsonResponse({'success': False, 'error': 'غير مصرح لك بالوصول لبيانات هذا الموظف'}, status=403)
    try:
        employee = Employee.objects.select_related('shift').get(pk=pk, status='active')

        if not employee.shift:
            return JsonResponse({'success': True, 'shift': None})

        from hr.models.attendance import RamadanSettings
        from datetime import date as date_cls, datetime

        perm_date_str = request.GET.get('perm_date')
        if perm_date_str:
            try:
                target_date = datetime.strptime(perm_date_str, '%Y-%m-%d').date()
            except ValueError:
                target_date = date_cls.today()
        else:
            target_date = date_cls.today()

        ramadan = RamadanSettings.objects.filter(
            start_date__lte=target_date,
            end_date__gte=target_date
        ).first()

        if ramadan and employee.shift.ramadan_start_time and employee.shift.ramadan_end_time:
            shift_start = employee.shift.ramadan_start_time.strftime('%H:%M')
            shift_end = employee.shift.ramadan_end_time.strftime('%H:%M')
        else:
            shift_start = employee.shift.start_time.strftime('%H:%M')
            shift_end = employee.shift.end_time.strftime('%H:%M')

        return JsonResponse({
            'success': True,
            'shift': {
                'id': employee.shift.id,
                'name': employee.shift.name,
                'start_time': shift_start,
                'end_time': shift_end,
            }
        })

    except Employee.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'الموظف غير موجود'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@hr_manager_required
@require_http_methods(["POST"])
def contract_check_overlap(request):
    """التحقق من تداخل العقود عبر AJAX"""
    from datetime import datetime
    from ..models import Contract
    
    try:
        employee_id = request.POST.get('employee_id')
        start_date_str = request.POST.get('start_date')
        end_date_str = request.POST.get('end_date')
        contract_id = request.POST.get('contract_id')
        old_contract_id = request.POST.get('old_contract_id')  # للتجديد
        
        if not employee_id or not start_date_str:
            return JsonResponse({'has_overlap': False, 'message': ''})
        
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = None
        if end_date_str:
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
        
        # إضافة "renewed" للحالات المسموح بها
        allowed_statuses = ['expired', 'terminated', 'suspended', 'renewed', 'draft']
        overlapping_contracts = Contract.objects.filter(
            employee_id=employee_id
        ).exclude(status__in=allowed_statuses)
        
        if contract_id:
            overlapping_contracts = overlapping_contracts.exclude(pk=contract_id)
        
        # استثناء العقد القديم في حالة التجديد
        if old_contract_id:
            overlapping_contracts = overlapping_contracts.exclude(pk=old_contract_id)
        
        for contract in overlapping_contracts:
            if not contract.end_date:
                return JsonResponse({
                    'has_overlap': True,
                    'message': f'يوجد عقد ساري للموظف بدون تاريخ نهاية: {contract.contract_number}'
                })
            
            if not end_date:
                return JsonResponse({
                    'has_overlap': True,
                    'message': f'يوجد عقد ساري للموظف: {contract.contract_number}'
                })
            
            if start_date <= contract.end_date and end_date >= contract.start_date:
                return JsonResponse({
                    'has_overlap': True,
                    'message': f'يوجد تداخل مع عقد ساري: {contract.contract_number}'
                })
        
        return JsonResponse({'has_overlap': False, 'message': ''})
    
    except Exception as e:
        return JsonResponse({'has_overlap': False, 'message': '', 'error': str(e)}, status=500)
