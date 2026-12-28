# -*- coding: utf-8 -*-
"""
WBS & EVM Views - شجرة مقايسة المشروع WBS ولوحة إدارة القيمة المكتسبة EVM
"""
from decimal import Decimal

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View

from real_estate.forms.engineering_forms import ProjectActivityForm
from real_estate.models import ProjectActivity, RealEstateProject
from real_estate.services.wbs_service import (
    UnitToWbsBridgeService,
    WbsTreeGovernanceService,
)
from users.mixins import SmartPermissionRequiredMixin


class ProjectWbsTreeView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    استعراض وإدارة شجرة مقايسة المشروع الهرمية WBS:
    - فحص ومطابقة الأوزان وتوزيع النسب حتى 100%.
    - ربط الحزم بمراحل تنفيذ الوحدات (Unit-to-WBS Bridge).
    - متابعة محطات الإنجاز Milestones وخط الأساس الزمني.
    """
    permission_required = 'real_estate.can_manage_wbs'

    def get(self, request, project_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)
        tree_hierarchy = WbsTreeGovernanceService.build_wbs_tree_hierarchy(project)
        validation_report = WbsTreeGovernanceService.validate_tree_weights(project)

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
            {'title': project.name, 'url': reverse('real_estate:project_detail', kwargs={'pk': project.id})},
            {'title': _('شجرة مقايسة المشروع (WBS)'), 'active': True},
        ]

        header_buttons = [
            {
                'text': _('مصفوفة التنفيذ الميداني'),
                'url': reverse('real_estate:site_project_report', kwargs={'project_id': project.id}),
                'icon': 'fas fa-th',
                'class': 'btn-outline-primary',
            },
            {
                'text': _('تفاصيل المشروع'),
                'url': reverse('real_estate:project_detail', kwargs={'pk': project.id}),
                'icon': 'fas fa-arrow-right',
                'class': 'btn-outline-secondary',
            }
        ]

        form = ProjectActivityForm(initial={'project': project})

        from real_estate.services.evm_service import EarnedValueManagementService
        project_evm = EarnedValueManagementService.calculate_project_evm(project)
        s_curve_data = EarnedValueManagementService.generate_s_curve_data(project)

        context = {
            'title': f"{_('شجرة المقايسة والأعمال (WBS)')} — {project.name}",
            'icon': 'fas fa-project-diagram',
            'project': project,
            'tree_hierarchy': tree_hierarchy,
            'validation_report': validation_report,
            'project_evm': project_evm,
            's_curve_data': s_curve_data,
            'form': form,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
        }
        return render(request, 'real_estate/wbs_tree.html', context)


class ProjectWbsSyncUnitProgressAjaxView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    نقطة AJAX لمزامنة شجرة WBS مع سجلات الموقع الميدانية وإعادة تصعيد النسب فورياً:
    """
    permission_required = 'real_estate.can_manage_wbs'

    def post(self, request, project_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)
        synced_count = UnitToWbsBridgeService.sync_unit_progress_to_wbs(project)
        new_progress = WbsTreeGovernanceService.recalculate_tree_rollup(project)

        return JsonResponse({
            'success': True,
            'message': _('تمت مزامنة أنشطة المقايسة المربوطة بالموقع وتحديث نسبة المشروع إلى %(pct)s%% بنجاح.') % {
                'pct': new_progress
            },
            'project_progress': str(new_progress),
            'synced_activities_count': synced_count,
        })


class ProjectWbsActivitySaveAjaxView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    نقطة AJAX لحفظ أو تعديل نشاط WBS مع التحقق الصارم من الحوكمة والأوزان:
    """
    permission_required = 'real_estate.can_manage_wbs'

    def post(self, request, project_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)
        activity_id = request.POST.get('activity_id')
        instance = None
        if activity_id:
            instance = get_object_or_404(ProjectActivity, pk=activity_id, project=project)

        form = ProjectActivityForm(request.POST, instance=instance)
        if form.is_valid():
            activity = form.save(commit=False)
            activity.project = project
            try:
                activity.full_clean()
                activity.save()
                # إعادة تصعيد النسب
                WbsTreeGovernanceService.recalculate_tree_rollup(project)
                return JsonResponse({
                    'success': True,
                    'message': _('تم حفظ نشاط المقايسة بنجاح.'),
                    'activity_id': activity.id,
                })
            except ValidationError as e:
                return JsonResponse({
                    'success': False,
                    'message': ' / '.join(e.messages) if hasattr(e, 'messages') else str(e),
                }, status=400)

        errors_dict = {f: [str(e) for e in errs] for f, errs in form.errors.items()}
        return JsonResponse({
            'success': False,
            'message': _('يرجى تصحيح أخطاء الإدخال الموضحة.'),
            'errors': errors_dict,
        }, status=400)


class ProjectWbsActivityDeleteAjaxView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    نقطة AJAX لحذف نشاط WBS مع التحقق من عدم وجود أنشطة فرعية أو قيود حماية:
    """
    permission_required = 'real_estate.can_manage_wbs'

    def post(self, request, project_id, activity_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)
        activity = get_object_or_404(ProjectActivity, pk=activity_id, project=project)

        if activity.sub_activities.exists():
            return JsonResponse({
                'success': False,
                'message': _('لا يمكن حذف هذا النشاط لوجود أنشطة فرعية تابعة له. يرجى حذف الأنشطة الفرعية أولاً.'),
            }, status=400)

        try:
            activity.delete()
            WbsTreeGovernanceService.recalculate_tree_rollup(project)
            return JsonResponse({
                'success': True,
                'message': _('تم حذف نشاط المقايسة وإعادة احتساب توازن الشجرة بنجاح.'),
            })
        except Exception as e:
            return JsonResponse({
                'success': False,
                'message': _('تعذر حذف النشاط لارتباطه بسجلات تشغيلية أخرى: %(err)s') % {'err': str(e)},
            }, status=400)


class ProjectEvmDashboardView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    لوحة تحكم إدارة القيمة المكتسبة ومؤشرات الأداء EVM (CPI / SPI / CV / SV / S-Curve):
    """
    permission_required = 'real_estate.can_manage_wbs'

    def get(self, request, project_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)
        from real_estate.services.evm_service import EarnedValueManagementService

        project_evm = EarnedValueManagementService.calculate_project_evm(project)
        s_curve_data = EarnedValueManagementService.generate_s_curve_data(project)

        # حساب EVM لكافة أنشطة المقايسة
        activities = list(project.wbs_activities.order_by('code'))
        activities_evm = [EarnedValueManagementService.calculate_activity_evm(act) for act in activities]

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
            {'title': project.name, 'url': reverse('real_estate:project_detail', kwargs={'pk': project.id})},
            {'title': _('إدارة القيمة المكتسبة (EVM)'), 'active': True},
        ]

        header_buttons = [
            {
                'text': _('شجرة المقايسة WBS'),
                'url': reverse('real_estate:project_wbs_tree', kwargs={'project_id': project.id}),
                'icon': 'fas fa-sitemap',
                'class': 'btn-outline-primary',
            },
            {
                'text': _('مصفوفة الموقع'),
                'url': reverse('real_estate:site_project_report', kwargs={'project_id': project.id}),
                'icon': 'fas fa-th',
                'class': 'btn-outline-secondary',
            }
        ]

        context = {
            'title': f"{_('إدارة القيمة المكتسبة (EVM)')} — {project.name}",
            'icon': 'fas fa-chart-area',
            'project': project,
            'project_evm': project_evm,
            'activities_evm': activities_evm,
            's_curve_data': s_curve_data,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
        }
        return render(request, 'real_estate/evm_dashboard.html', context)


class ProjectEvmApiView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    نقطة API لاسترجاع مؤشرات EVM ومنحنى S-Curve بتنسيق JSON:
    """
    permission_required = 'real_estate.can_manage_wbs'

    def get(self, request, project_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)
        from real_estate.services.evm_service import EarnedValueManagementService

        project_evm = EarnedValueManagementService.calculate_project_evm(project)
        s_curve_data = EarnedValueManagementService.generate_s_curve_data(project)

        # تحويل القيم المالية لعرضها كـ float/str لتجنب مشاكل Decimal serialization
        serializable_evm = {k: (str(v) if isinstance(v, Decimal) else (v.strftime('%Y-%m-%d') if hasattr(v, 'strftime') else v)) for k, v in project_evm.items()}

        return JsonResponse({
            'success': True,
            'evm': serializable_evm,
            's_curve': s_curve_data,
        })
