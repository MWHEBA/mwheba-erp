# -*- coding: utf-8 -*-
from decimal import Decimal
from django.shortcuts import render, get_object_or_404, redirect
from django.views import View
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.http import JsonResponse
from django.template.loader import render_to_string
from django.core.paginator import Paginator
from django.contrib import messages
from django.db.models import Q, Count, Sum

from users.mixins import SmartPermissionRequiredMixin
from real_estate.models import RealEstateProject, PropertyBlock, PropertyFloor, PropertyUnit
from real_estate.views.validation_helpers import parse_decimal_input
from financial.models.chart_of_accounts import ChartOfAccounts
from financial.models.currency import Currency


class ProjectListView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    قائمة المشروعات العقارية مع فلاتر البحث والترقيم والتبديل الحركي AJAX
    """
    permission_required = 'real_estate.view_realestateproject'

    def get(self, request):
        search_query = request.GET.get('q', '').strip()
        status_filter = request.GET.get('status', '').strip()
        type_filter = request.GET.get('project_type', '').strip()

        projects_qs = RealEstateProject.objects.filter(is_archived=False).annotate(
            units_count=Count('units', filter=Q(units__is_active=True)),
            available_units_count=Count('units', filter=Q(units__is_active=True, units__status='AVAILABLE')),
            contracted_units_count=Count('units', filter=Q(units__is_active=True, units__status='CONTRACTED')),
        ).order_by('-id')

        if search_query:
            projects_qs = projects_qs.filter(
                Q(name__icontains=search_query) |
                Q(code__icontains=search_query)
            )

        if status_filter:
            projects_qs = projects_qs.filter(status=status_filter)

        if type_filter:
            projects_qs = projects_qs.filter(project_type=type_filter)

        paginator = Paginator(projects_qs, 12)
        page_number = request.GET.get('page', 1)
        page_obj = paginator.get_page(page_number)

        # استجابة AJAX السريعة للبحث الحركي
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.GET.get('ajax') == '1':
            table_html = render_to_string(
                'real_estate/partials/project_table.html',
                {'page_obj': page_obj, 'projects': page_obj.object_list},
                request=request
            )
            pagination_html = render_to_string(
                'partials/pagination.html',
                {'page_obj': page_obj},
                request=request
            )
            return JsonResponse({
                'success': True,
                'table_html': table_html,
                'pagination_html': pagination_html,
                'total_count': paginator.count
            })

        total_projects = RealEstateProject.objects.filter(is_archived=False).count()
        under_construction = RealEstateProject.objects.filter(is_archived=False, status='UNDER_CONSTRUCTION').count()
        completed = RealEstateProject.objects.filter(is_archived=False, status='COMPLETED').count()
        planning = RealEstateProject.objects.filter(is_archived=False, status='PLANNING').count()

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('المشروعات العقارية'), 'active': True}
        ]

        header_buttons = []
        if request.user.has_perm('real_estate.add_realestateproject') or request.user.is_superuser:
            header_buttons.append({
                'url': reverse('real_estate:project_create'),
                'text': _('مشروع جديد'),
                'icon': 'fa-plus',
                'class': 'btn-primary'
            })

        context = {
            'title': _('المشروعات العقارية'),
            'icon': 'fas fa-city',
            'page_obj': page_obj,
            'projects': page_obj.object_list,
            'total_projects': total_projects,
            'under_construction': under_construction,
            'completed': completed,
            'planning': planning,
            'status_choices': RealEstateProject.ProjectStatus.choices,
            'type_choices': RealEstateProject.ProjectType.choices,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
            'active_menu': 'real_estate',
            'active_submenu': 'projects',
        }
        return render(request, 'real_estate/project_list.html', context)


class ProjectDetailView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تفاصيل المشروع العقاري والمباني وإحصاءات الوحدات
    """
    permission_required = 'real_estate.view_realestateproject'

    def get(self, request, pk):
        project = get_object_or_404(RealEstateProject, pk=pk, is_archived=False)
        blocks = project.blocks.filter(is_active=True).prefetch_related('floors')
        units = project.units.filter(is_active=True)

        total_units = units.count()
        available_units = units.filter(status='AVAILABLE').count()
        reserved_units = units.filter(status='RESERVED').count()
        contracted_units = units.filter(status='CONTRACTED').count()

        absorption_rate = (contracted_units / total_units * 100) if total_units > 0 else 0

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('المشروعات العقارية'), 'url': reverse('real_estate:project_list'), 'icon': 'fa-city'},
            {'title': project.name, 'active': True}
        ]

        action_items = [
            {
                'url': reverse('real_estate:project_pricing', kwargs={'project_id': project.id}),
                'text': _('مصفوفة التسعير'),
                'icon': 'fa-tags',
            }
        ]

        if request.user.has_perm('real_estate.add_propertyblock') or request.user.is_superuser:
            action_items.append({
                'url': 'javascript:void(0)',
                'data_toggle': 'modal',
                'data_target': '#addBlockModal',
                'text': _('إضافة بلوك'),
                'icon': 'fa-building',
            })

        if (request.user.has_perm('real_estate.add_propertyfloor') or request.user.is_superuser) and blocks.exists():
            action_items.append({
                'url': 'javascript:void(0)',
                'data_toggle': 'modal',
                'data_target': '#addFloorModal',
                'text': _('إضافة دور'),
                'icon': 'fa-layer-group',
            })

        if request.user.has_perm('real_estate.change_realestateproject') or request.user.is_superuser:
            action_items.append({'divider': True})
            action_items.append({
                'url': 'javascript:void(0)',
                'data_toggle': 'modal',
                'data_target': '#projectCostTrueUpModal',
                'text': _('تسوية تكلفة المشروع'),
                'icon': 'fa-balance-scale',
            })
            action_items.append({
                'url': reverse('real_estate:project_update', kwargs={'pk': project.id}),
                'text': _('تعديل المشروع'),
                'icon': 'fa-edit',
            })

        header_buttons = [
            {
                'url': reverse('real_estate:project_matrix', kwargs={'project_id': project.id}),
                'text': _('المصفوفة المعمارية'),
                'icon': 'fa-th',
                'class': 'btn-outline-primary'
            },
            {
                'dropdown': True,
                'text': _('إجراءات المشروع'),
                'icon': 'fa-cogs',
                'class': 'btn-primary',
                'items': action_items,
            }
        ]

        context = {
            'title': project.name,
            'subtitle': project.code,
            'icon': 'fas fa-city',
            'project': project,
            'blocks': blocks,
            'total_units': total_units,
            'available_units': available_units,
            'reserved_units': reserved_units,
            'contracted_units': contracted_units,
            'absorption_rate': round(absorption_rate, 1),
            'recent_units': units.select_related('block', 'floor')[:10],
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
            'active_menu': 'real_estate',
            'active_submenu': 'projects',
        }
        return render(request, 'real_estate/project_detail.html', context)


class ProjectCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    إنشاء مشروع عقاري جديد
    """
    permission_required = 'real_estate.add_realestateproject'

    def get(self, request):
        currencies = Currency.objects.all()
        escrow_accounts = ChartOfAccounts.objects.filter(is_active=True, is_leaf=True)

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('المشروعات العقارية'), 'url': reverse('real_estate:project_list'), 'icon': 'fa-city'},
            {'title': _('مشروع جديد'), 'active': True}
        ]

        context = {
            'title': _('إنشاء مشروع عقاري جديد'),
            'icon': 'fas fa-city',
            'currencies': currencies,
            'escrow_accounts': escrow_accounts,
            'status_choices': RealEstateProject.ProjectStatus.choices,
            'type_choices': RealEstateProject.ProjectType.choices,
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 'real_estate',
            'active_submenu': 'projects',
            'is_edit': False
        }
        return render(request, 'real_estate/project_form.html', context)

    def post(self, request):
        code = request.POST.get('code', '').strip().upper()
        name = request.POST.get('name', '').strip()
        project_type = request.POST.get('project_type', RealEstateProject.ProjectType.RESIDENTIAL)
        status = request.POST.get('status', RealEstateProject.ProjectStatus.PLANNING)
        start_date = request.POST.get('start_date') or None
        expected_completion_date = request.POST.get('expected_completion_date') or None
        escrow_account_id = request.POST.get('escrow_account') or None

        if not code or not name:
            messages.error(request, _('يرجى إدخال كود واسم المشروع.'))
            return redirect('real_estate:project_create')

        if RealEstateProject.objects.filter(code=code).exists():
            messages.error(request, _('كود المشروع مسجل مسبقاً، يرجى اختيار كود آخر.'))
            return redirect('real_estate:project_create')

        try:
            total_land_area = parse_decimal_input(request.POST.get('total_land_area'), default='0.00', min_val=Decimal('0.00'))
            gross_built_area = parse_decimal_input(request.POST.get('gross_built_area'), default='0.00', min_val=Decimal('0.00'))
        except ValueError:
            messages.error(request, _('قيم المساحات يجب أن تكون أرقاماً صالحة وغير سالبة.'))
            return redirect('real_estate:project_create')

        escrow_account = ChartOfAccounts.objects.filter(pk=escrow_account_id).first() if escrow_account_id else None

        project = RealEstateProject.objects.create(
            code=code,
            name=name,
            project_type=project_type,
            status=status,
            total_land_area=total_land_area,
            gross_built_area=gross_built_area,
            start_date=start_date or '2026-01-01',
            expected_completion_date=expected_completion_date or '2027-01-01',
            escrow_account=escrow_account,
            created_by=request.user
        )
        messages.success(request, _('تم إنشاء المشروع العقاري بنجاح.'))
        return redirect('real_estate:project_detail', pk=project.pk)


class ProjectUpdateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تعديل مشروع عقاري قائم
    """
    permission_required = 'real_estate.change_realestateproject'

    def get(self, request, pk):
        project = get_object_or_404(RealEstateProject, pk=pk, is_archived=False)
        currencies = Currency.objects.all()
        escrow_accounts = ChartOfAccounts.objects.filter(is_active=True, is_leaf=True)

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('المشروعات العقارية'), 'url': reverse('real_estate:project_list'), 'icon': 'fa-city'},
            {'title': project.name, 'url': reverse('real_estate:project_detail', kwargs={'pk': project.pk})},
            {'title': _('تعديل'), 'active': True}
        ]

        context = {
            'title': f"{_('تعديل مشروع')} — {project.name}",
            'icon': 'fas fa-edit',
            'project': project,
            'currencies': currencies,
            'escrow_accounts': escrow_accounts,
            'status_choices': RealEstateProject.ProjectStatus.choices,
            'type_choices': RealEstateProject.ProjectType.choices,
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 'real_estate',
            'active_submenu': 'projects',
            'is_edit': True
        }
        return render(request, 'real_estate/project_form.html', context)

    def post(self, request, pk):
        project = get_object_or_404(RealEstateProject, pk=pk, is_archived=False)
        project.name = request.POST.get('name', '').strip() or project.name
        project.project_type = request.POST.get('project_type', project.project_type)
        project.status = request.POST.get('status', project.status)
        try:
            project.total_land_area = parse_decimal_input(request.POST.get('total_land_area'), default='0.00', min_val=Decimal('0.00'))
            project.gross_built_area = parse_decimal_input(request.POST.get('gross_built_area'), default='0.00', min_val=Decimal('0.00'))
        except ValueError:
            messages.error(request, _('قيم المساحات يجب أن تكون أرقاماً صالحة وغير سالبة.'))
            return redirect('real_estate:project_update', pk=project.pk)

        project.start_date = request.POST.get('start_date') or project.start_date
        project.expected_completion_date = request.POST.get('expected_completion_date') or project.expected_completion_date

        escrow_id = request.POST.get('escrow_account') or None
        project.escrow_account = ChartOfAccounts.objects.filter(pk=escrow_id).first() if escrow_id else None

        project.save()
        messages.success(request, _('تم تحديث بيانات المشروع بنجاح.'))
        return redirect('real_estate:project_detail', pk=project.pk)


class ApiProjectCostTrueUpPreviewView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """معاينة فروق التسوية الختامية لتكلفة المشروع قبل الترحيل"""
    permission_required = 'real_estate.change_realestateproject'

    def _extract_actual_wip(self, request):
        import json
        raw_val = request.GET.get('actual_wip_incurred') or request.POST.get('actual_wip_incurred')
        if raw_val is None and request.body:
            try:
                payload = json.loads(request.body.decode('utf-8'))
                raw_val = payload.get('actual_wip_incurred')
            except Exception:
                raw_val = None
        if raw_val is None or str(raw_val).strip() == '':
            raise ValueError(_('يرجى إدخال إجمالي التكاليف الفعلية المنفذة (WIP).'))
        return Decimal(str(raw_val).strip())

    def _handle(self, request, pk):
        from decimal import InvalidOperation
        from django.core.exceptions import ValidationError
        from real_estate.services.true_up_service import ProjectCostTrueUpService

        project = get_object_or_404(RealEstateProject, pk=pk, is_archived=False)
        try:
            actual_wip = self._extract_actual_wip(request)
            analysis = ProjectCostTrueUpService.calculate_project_cost_variance(
                project=project,
                actual_wip_incurred=actual_wip,
            )
            return JsonResponse({
                'success': True,
                'project_code': analysis['project_code'],
                'actual_wip_incurred': str(analysis['actual_wip_incurred']),
                'total_interim_cogs_recognized': str(analysis['total_interim_cogs_recognized']),
                'variance_amount': str(analysis['variance_amount']),
                'delivered_units_count': analysis['delivered_units_count'],
                'is_overrun': analysis['is_overrun'],
                'is_saving': analysis['is_saving'],
                'is_balanced': analysis['is_balanced'],
            })
        except (ValidationError, InvalidOperation, ValueError) as exc:
            msg = exc.messages[0] if isinstance(exc, ValidationError) and exc.messages else str(exc)
            return JsonResponse({'success': False, 'error': msg}, status=400)

    def get(self, request, pk):
        return self._handle(request, pk)

    def post(self, request, pk):
        return self._handle(request, pk)


class ProjectCostTrueUpExecuteView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """تنفيذ وترحيل قيد التسوية الختامية لفروق تكلفة المشروع"""
    permission_required = 'real_estate.change_realestateproject'

    def post(self, request, pk):
        import json
        from decimal import InvalidOperation
        from django.core.exceptions import ValidationError
        from real_estate.services.true_up_service import ProjectCostTrueUpService

        project = get_object_or_404(RealEstateProject, pk=pk, is_archived=False)
        raw_val = request.POST.get('actual_wip_incurred')
        if raw_val is None and request.body:
            try:
                payload = json.loads(request.body.decode('utf-8'))
                raw_val = payload.get('actual_wip_incurred')
            except Exception:
                raw_val = None
        try:
            if raw_val is None or str(raw_val).strip() == '':
                raise ValueError(_('يرجى إدخال إجمالي التكاليف الفعلية المنفذة (WIP).'))
            actual_wip = Decimal(str(raw_val).strip())
            result = ProjectCostTrueUpService.execute_project_cost_true_up(
                project=project,
                actual_wip_incurred=actual_wip,
                user=request.user,
            )
            return JsonResponse({
                'success': True,
                'variance_amount': str(result['variance_amount']),
                'journal_entry_number': result['journal_entry_number'],
                'message': _('تم تنفيذ التسوية الختامية لتكلفة المشروع بنجاح.'),
            })
        except (ValidationError, InvalidOperation, ValueError) as exc:
            msg = exc.messages[0] if isinstance(exc, ValidationError) and exc.messages else str(exc)
            return JsonResponse({'success': False, 'error': msg}, status=400)


class ProjectBlockCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """إضافة مبنى/بلوك جديد داخل مشروع عقاري من شاشة تفاصيل المشروع"""
    permission_required = 'real_estate.add_propertyblock'

    def post(self, request, pk):
        from real_estate.models import PropertyBlock

        project = get_object_or_404(RealEstateProject, pk=pk)
        code = request.POST.get('code', '').strip().upper()
        name = request.POST.get('name', '').strip()
        try:
            total_floors = int(request.POST.get('total_floors') or 1)
        except (ValueError, TypeError):
            total_floors = 1

        if not code or not name:
            messages.error(request, _('يرجى إدخال كود المبنى/البلوك واسمه.'))
            return redirect('real_estate:project_detail', pk=project.pk)

        if total_floors < 1:
            messages.error(request, _('عدد الطوابق يجب أن يكون 1 على الأقل.'))
            return redirect('real_estate:project_detail', pk=project.pk)

        if PropertyBlock.objects.filter(project=project, code=code).exists():
            messages.error(request, _('كود البلوك "%(code)s" مسجل مسبقاً في هذا المشروع.') % {'code': code})
            return redirect('real_estate:project_detail', pk=project.pk)

        PropertyBlock.objects.create(
            project=project,
            code=code,
            name=name,
            total_floors=total_floors,
        )
        messages.success(request, _('تمت إضافة البلوك "%(name)s" بنجاح.') % {'name': name})
        return redirect('real_estate:project_detail', pk=project.pk)


class ProjectFloorCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """إضافة دور/طابق جديد تحت بلوك محدد من شاشة تفاصيل المشروع"""
    permission_required = 'real_estate.add_propertyfloor'

    def post(self, request, pk):
        from real_estate.models import PropertyBlock, PropertyFloor

        project = get_object_or_404(RealEstateProject, pk=pk)
        block_id = request.POST.get('block')
        floor_name = request.POST.get('name', '').strip()
        floor_type = request.POST.get('floor_type', PropertyFloor.FloorType.TYPICAL)
        try:
            floor_number = int(request.POST.get('floor_number'))
        except (ValueError, TypeError):
            messages.error(request, _('يرجى إدخال رقم دور صحيح.'))
            return redirect('real_estate:project_detail', pk=project.pk)

        block = PropertyBlock.objects.filter(pk=block_id, project=project).first()
        if not block:
            messages.error(request, _('يرجى اختيار بلوك صحيح تابع للمشروع.'))
            return redirect('real_estate:project_detail', pk=project.pk)

        if PropertyFloor.objects.filter(block=block, floor_number=floor_number).exists():
            messages.error(
                request,
                _('الدور رقم %(num)s مسجل مسبقاً داخل البلوك "%(blk)s".') % {'num': floor_number, 'blk': block.name}
            )
            return redirect('real_estate:project_detail', pk=project.pk)

        if not floor_name:
            floor_name = _('الدور %(num)s') % {'num': floor_number}

        PropertyFloor.objects.create(
            block=block,
            floor_number=floor_number,
            floor_type=floor_type,
            name=floor_name,
        )
        messages.success(request, _('تمت إضافة الدور "%(name)s" داخل "%(blk)s" بنجاح.') % {'name': floor_name, 'blk': block.name})
        return redirect('real_estate:project_detail', pk=project.pk)
