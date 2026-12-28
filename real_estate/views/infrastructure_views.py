# -*- coding: utf-8 -*-
"""
Shared Infrastructure Assets & Apportionment Views (البنية التحتية المشتركة وتوزيع تكاليفها)
MWHEBA ERP — Real Estate Phase 1 UI Hardening
"""
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View

from real_estate.models.infrastructure import (
    SharedInfrastructureApportionment,
    SharedInfrastructureAsset,
)
from real_estate.models.project import RealEstateProject
from real_estate.services.infrastructure_service import InfrastructureApportionmentService
from users.mixins import SmartPermissionRequiredMixin


class InfrastructureAssetListView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """قائمة أصول البنية التحتية المركزية المشتركة ومحاضر التوزيع"""
    permission_required = 'real_estate.view_sharedinfrastructureasset'

    def get(self, request):
        search_query = (request.GET.get('q') or '').strip()
        selected_type = (request.GET.get('infrastructure_type') or '').strip()

        assets_qs = SharedInfrastructureAsset.objects.all().order_by('code')
        if search_query:
            assets_qs = assets_qs.filter(
                Q(code__icontains=search_query) |
                Q(name__icontains=search_query) |
                Q(compound_name__icontains=search_query)
            )
        if selected_type:
            assets_qs = assets_qs.filter(infrastructure_type=selected_type)

        all_assets = SharedInfrastructureAsset.objects.all()
        totals = all_assets.aggregate(
            accumulated=Sum('accumulated_wip_cost'),
            apportioned=Sum('apportioned_wip_cost'),
        )
        total_accumulated = totals['accumulated'] or Decimal('0.00')
        total_apportioned = totals['apportioned'] or Decimal('0.00')
        total_remaining = max(Decimal('0.00'), total_accumulated - total_apportioned)

        paginator = Paginator(assets_qs, 15)
        page_obj = paginator.get_page(request.GET.get('page', 1))

        recent_apportionments = SharedInfrastructureApportionment.objects.select_related(
            'infrastructure_asset'
        ).order_by('-apportionment_date', '-id')[:20]

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('البنية التحتية المشتركة'), 'active': True},
        ]

        header_buttons = []
        if request.user.has_perm('real_estate.add_sharedinfrastructureapportionment') or request.user.is_superuser:
            header_buttons.append({
                'url': reverse('real_estate:infrastructure_apportionment_create'),
                'text': _('محضر توزيع جديد'),
                'icon': 'fa-sitemap',
                'class': 'btn-outline-primary',
            })
        if request.user.has_perm('real_estate.add_sharedinfrastructureasset') or request.user.is_superuser:
            header_buttons.append({
                'url': reverse('real_estate:infrastructure_asset_create'),
                'text': _('أصل بنية تحتية جديد'),
                'icon': 'fa-plus',
                'class': 'btn-primary',
            })

        context = {
            'title': _('البنية التحتية المشتركة'),
            'icon': 'fas fa-network-wired',
            'page_obj': page_obj,
            'assets': page_obj.object_list,
            'recent_apportionments': recent_apportionments,
            'total_assets': all_assets.count(),
            'total_accumulated': total_accumulated,
            'total_apportioned': total_apportioned,
            'total_remaining': total_remaining,
            'search_query': search_query,
            'selected_type': selected_type,
            'type_choices': SharedInfrastructureAsset.InfrastructureType.choices,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
            'active_menu': 'real_estate',
            'active_submenu': 'infrastructure',
        }
        return render(request, 'real_estate/infrastructure_list.html', context)


class InfrastructureAssetCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """إنشاء أصل بنية تحتية مركزية مشترك جديد"""
    permission_required = 'real_estate.add_sharedinfrastructureasset'

    def _build_context(self, form_data=None):
        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('البنية التحتية المشتركة'), 'url': reverse('real_estate:infrastructure_list'), 'icon': 'fa-network-wired'},
            {'title': _('أصل جديد'), 'active': True},
        ]
        return {
            'title': _('إضافة أصل بنية تحتية مشترك'),
            'icon': 'fas fa-network-wired',
            'type_choices': SharedInfrastructureAsset.InfrastructureType.choices,
            'form_data': form_data or {},
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 'real_estate',
            'active_submenu': 'infrastructure',
        }

    def get(self, request):
        return render(request, 'real_estate/infrastructure_asset_form.html', self._build_context())

    def post(self, request):
        code = (request.POST.get('code') or '').strip()
        name = (request.POST.get('name') or '').strip()
        compound_name = (request.POST.get('compound_name') or '').strip()
        infra_type = (request.POST.get('infrastructure_type') or SharedInfrastructureAsset.InfrastructureType.CENTRAL_CHILLERS).strip()
        capacity_unit = (request.POST.get('capacity_unit') or 'TR').strip()
        form_data = request.POST.dict()

        try:
            if not code or not name:
                raise ValidationError(_("كود واسم المحطة المركزية مطلوبان."))
            if SharedInfrastructureAsset.objects.filter(code=code).exists():
                raise ValidationError(_(f"كود المحطة '{code}' مسجل مسبقاً."))

            total_capacity_load = Decimal(str(request.POST.get('total_capacity_load') or '0.00'))
            accumulated_wip_cost = Decimal(str(request.POST.get('accumulated_wip_cost') or '0.00'))
            if total_capacity_load < Decimal('0.00') or accumulated_wip_cost < Decimal('0.00'):
                raise ValidationError(_("الحمل التصميمي وتكلفة WIP لا يمكن أن تكون سالبة."))

            asset = SharedInfrastructureAsset.objects.create(
                code=code,
                name=name,
                compound_name=compound_name,
                infrastructure_type=infra_type,
                total_capacity_load=total_capacity_load,
                capacity_unit=capacity_unit,
                accumulated_wip_cost=accumulated_wip_cost,
                created_by=request.user,
            )
            messages.success(request, _(f"تم إضافة أصل البنية التحتية '{asset.name}' بنجاح."))
            return redirect('real_estate:infrastructure_list')
        except (ValidationError, InvalidOperation, ValueError) as exc:
            error_msg = exc.messages[0] if isinstance(exc, ValidationError) and exc.messages else str(exc)
            messages.error(request, error_msg)
            return render(request, 'real_estate/infrastructure_asset_form.html', self._build_context(form_data), status=400)


class InfrastructureApportionmentCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """إنشاء محضر توزيع تكاليف بنية تحتية مشتركة على المشروعات المستفيدة"""
    permission_required = 'real_estate.add_sharedinfrastructureapportionment'

    def _build_context(self, form_data=None):
        assets = SharedInfrastructureAsset.objects.filter(is_active=True).order_by('code')
        projects = RealEstateProject.objects.filter(is_archived=False).order_by('code')
        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('البنية التحتية المشتركة'), 'url': reverse('real_estate:infrastructure_list'), 'icon': 'fa-network-wired'},
            {'title': _('محضر توزيع جديد'), 'active': True},
        ]
        return {
            'title': _('إنشاء محضر توزيع تكاليف البنية التحتية'),
            'icon': 'fas fa-sitemap',
            'assets': assets,
            'projects': projects,
            'allocation_basis_choices': SharedInfrastructureApportionment.AllocationBasis.choices,
            'form_data': form_data or {},
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 'real_estate',
            'active_submenu': 'infrastructure',
        }

    def get(self, request):
        return render(request, 'real_estate/infrastructure_apportionment_form.html', self._build_context())

    def post(self, request):
        asset_id = request.POST.get('infrastructure_asset_id')
        total_amount_raw = request.POST.get('total_amount') or '0.00'
        allocation_basis = request.POST.get('allocation_basis') or SharedInfrastructureApportionment.AllocationBasis.SELLABLE_AREA
        notes = (request.POST.get('notes') or '').strip()
        project_ids = request.POST.getlist('project_ids[]')
        metric_values = request.POST.getlist('metric_values[]')

        try:
            asset = get_object_or_404(SharedInfrastructureAsset, pk=asset_id)
            total_amount = Decimal(str(total_amount_raw))

            beneficiary_metrics = []
            seen_projects = set()
            for pid, mval in zip(project_ids, metric_values):
                pid = (pid or '').strip()
                mval = (mval or '').strip()
                if not pid or not mval:
                    continue
                if pid in seen_projects:
                    raise ValidationError(_("لا يمكن تكرار نفس المشروع المستفيد داخل محضر التوزيع."))
                seen_projects.add(pid)
                project = get_object_or_404(RealEstateProject, pk=pid)
                beneficiary_metrics.append({
                    'project': project,
                    'metric_value': Decimal(str(mval)),
                })

            apportionment = InfrastructureApportionmentService.create_apportionment(
                infrastructure_asset=asset,
                total_amount=total_amount,
                beneficiary_metrics=beneficiary_metrics,
                allocation_basis=allocation_basis,
                notes=notes,
                user=request.user,
            )
            messages.success(request, _(f"تم إنشاء محضر التوزيع {apportionment.apportionment_number} بنجاح."))
            return redirect('real_estate:infrastructure_apportionment_detail', pk=apportionment.pk)
        except (ValidationError, InvalidOperation, ValueError) as exc:
            error_msg = exc.messages[0] if isinstance(exc, ValidationError) and exc.messages else str(exc)
            messages.error(request, error_msg)
            return render(
                request,
                'real_estate/infrastructure_apportionment_form.html',
                self._build_context(request.POST.dict()),
                status=400,
            )


class InfrastructureApportionmentDetailView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """تفاصيل محضر توزيع تكاليف البنية التحتية المشتركة"""
    permission_required = 'real_estate.view_sharedinfrastructureapportionment'

    def get(self, request, pk):
        apportionment = get_object_or_404(
            SharedInfrastructureApportionment.objects.select_related('infrastructure_asset', 'created_by'),
            pk=pk,
        )
        lines = apportionment.lines.select_related('beneficiary_project').order_by('beneficiary_project__code')
        can_post = (
            apportionment.status == SharedInfrastructureApportionment.ApportionmentStatus.DRAFT
            and (request.user.has_perm('real_estate.change_sharedinfrastructureapportionment') or request.user.is_superuser)
        )

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('البنية التحتية المشتركة'), 'url': reverse('real_estate:infrastructure_list'), 'icon': 'fa-network-wired'},
            {'title': apportionment.apportionment_number, 'active': True},
        ]

        context = {
            'title': f"{_('محضر توزيع')} {apportionment.apportionment_number}",
            'icon': 'fas fa-sitemap',
            'apportionment': apportionment,
            'lines': lines,
            'can_post': can_post,
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 'real_estate',
            'active_submenu': 'infrastructure',
        }
        return render(request, 'real_estate/infrastructure_apportionment_detail.html', context)


class InfrastructureApportionmentPostView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """ترحيل محضر توزيع البنية التحتية محاسبياً عبر البوابة الموحدة"""
    permission_required = 'real_estate.change_sharedinfrastructureapportionment'

    def post(self, request, pk):
        apportionment = get_object_or_404(SharedInfrastructureApportionment, pk=pk)
        try:
            InfrastructureApportionmentService.post_apportionment(apportionment, user=request.user)
            messages.success(request, _(f"تم ترحيل محضر التوزيع {apportionment.apportionment_number} بالدفاتر بنجاح."))
        except ValidationError as exc:
            error_msg = exc.messages[0] if exc.messages else str(exc)
            messages.error(request, error_msg)
        return redirect('real_estate:infrastructure_apportionment_detail', pk=apportionment.pk)
