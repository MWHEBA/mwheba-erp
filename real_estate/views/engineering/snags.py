# -*- coding: utf-8 -*-
"""
Engineering Snags Views - قوائم وبنود فحص الموقع وملاحظات الاستلام الميدانية
"""
import json
import logging
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View

from real_estate.models import (
    PropertyContract,
    PropertyUnit,
    RealEstateProject,
    UnitSnagItem,
)
from real_estate.services.snagging_service import OfflineSnaggingSyncService
from real_estate.views.validation_helpers import parse_decimal_input
from supplier.models import Supplier
from users.mixins import SmartPermissionRequiredMixin

logger = logging.getLogger(__name__)


class SnagItemListView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    قوائم وبنود فحص الموقع وملاحظات الاستلام الميدانية
    """
    permission_required = 'real_estate.view_unitsnagitem'

    def get(self, request):
        search_query = request.GET.get('q', '').strip()
        status_filter = request.GET.get('status', '').strip()
        severity_filter = request.GET.get('severity', '').strip()
        category_filter = request.GET.get('category', '').strip()
        project_id = request.GET.get('project', '').strip()

        qs = UnitSnagItem.objects.select_related(
            'unit__project', 'contract__customer', 'contractor', 'created_by'
        ).order_by('-created_at', '-id')

        if search_query:
            qs = qs.filter(
                Q(snag_code__icontains=search_query) |
                Q(unit__unit_code__icontains=search_query) |
                Q(room_location__icontains=search_query) |
                Q(description__icontains=search_query)
            )

        if status_filter:
            qs = qs.filter(status=status_filter)

        if severity_filter:
            qs = qs.filter(severity=severity_filter)

        if category_filter:
            qs = qs.filter(category=category_filter)

        if project_id:
            qs = qs.filter(unit__project_id=project_id)

        paginator = Paginator(qs, 20)
        page_number = request.GET.get('page', 1)
        page_obj = paginator.get_page(page_number)

        total_snags = UnitSnagItem.objects.count()
        open_snags = UnitSnagItem.objects.filter(
            status__in=[UnitSnagItem.SnagStatus.OPEN, UnitSnagItem.SnagStatus.IN_PROGRESS]
        ).count()
        resolved_snags = UnitSnagItem.objects.filter(
            status__in=[UnitSnagItem.SnagStatus.RESOLVED, UnitSnagItem.SnagStatus.VERIFIED_BY_ENGINEER]
        ).count()
        blockers_count = UnitSnagItem.objects.filter(
            severity=UnitSnagItem.SnagSeverity.CRITICAL_BLOCKER,
            status__in=[UnitSnagItem.SnagStatus.OPEN, UnitSnagItem.SnagStatus.IN_PROGRESS]
        ).count()

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
            {'title': _('بنود وملاحظات فحص الموقع'), 'active': True}
        ]

        header_buttons = []
        if request.user.has_perm('real_estate.add_unitsnagitem') or request.user.is_superuser:
            header_buttons.append({
                'url': '#',
                'text': _('تسجيل ملاحظة فحص'),
                'icon': 'fa-plus',
                'class': 'btn-primary',
                'toggle': 'modal',
                'target_modal': '#addSnagModal',
                'data_bs_target': '#addSnagModal',
            })

        units = PropertyUnit.objects.select_related('project').order_by('project__name', 'unit_code')
        contractors = Supplier.objects.filter(is_active=True).order_by('name')
        projects = RealEstateProject.objects.filter(is_archived=False).order_by('name')

        context = {
            'title': _('بنود وملاحظات فحص الموقع (Snag List)'),
            'icon': 'fas fa-clipboard-check',
            'page_obj': page_obj,
            'snags': page_obj.object_list,
            'units': units,
            'contractors': contractors,
            'projects': projects,
            'search_query': search_query,
            'selected_status': status_filter,
            'selected_severity': severity_filter,
            'selected_category': category_filter,
            'selected_project': project_id,
            'status_choices': UnitSnagItem.SnagStatus.choices,
            'severity_choices': UnitSnagItem.SnagSeverity.choices,
            'category_choices': UnitSnagItem.SnagCategory.choices,
            'total_snags': total_snags,
            'open_snags': open_snags,
            'resolved_snags': resolved_snags,
            'blockers_count': blockers_count,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
            'active_menu': 're_engineering',
            'active_submenu': 'snag_items',
        }
        return render(request, 'real_estate/snag_list.html', context)


class SnagItemCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تسجيل ملاحظة فحص موقع ميدانية جديدة
    """
    permission_required = 'real_estate.add_unitsnagitem'

    def post(self, request):
        unit_id = request.POST.get('unit')
        unit = get_object_or_404(PropertyUnit, pk=unit_id)
        room_location = request.POST.get('room_location', '').strip()
        category = request.POST.get('category', UnitSnagItem.SnagCategory.PAINTING)
        severity = request.POST.get('severity', UnitSnagItem.SnagSeverity.MINOR)
        description = request.POST.get('description', '').strip()
        contractor_id = request.POST.get('contractor')
        contractor = Supplier.objects.filter(pk=contractor_id).first() if contractor_id else None

        # ربط العقد العقاري الساري للوحدة إن وجد
        contract = PropertyContract.objects.filter(
            unit=unit,
            status__in=[
                PropertyContract.ContractStatus.ACTIVE,
                PropertyContract.ContractStatus.UNDER_APPROVAL
            ]
        ).first()

        photo_thumbnail_webp = request.POST.get('photo_thumbnail_webp', '').strip()

        snag = UnitSnagItem.objects.create(
            unit=unit,
            contract=contract,
            room_location=room_location or _('الموقع العام للوحدة'),
            category=category,
            severity=severity,
            description=description,
            contractor=contractor,
            photo_thumbnail_webp=photo_thumbnail_webp,
            status=UnitSnagItem.SnagStatus.OPEN,
            created_by=request.user
        )

        messages.success(request, _(f'تم تسجيل الملاحظة الفنية {snag.snag_code} بنجاح.'))
        return redirect('real_estate:snag_list')


class SnagItemResolveView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    اعتماد وإغلاق الملاحظة الميدانية رسمياً بعد إتمام الإصلاحات
    """
    permission_required = 'real_estate.change_unitsnagitem'

    def post(self, request, pk):
        snag = get_object_or_404(UnitSnagItem, pk=pk)
        resolution_notes = request.POST.get('resolution_notes', '').strip()

        OfflineSnaggingSyncService.verify_snag_resolution(
            snag_item=snag,
            engineer_user=request.user,
            resolution_notes=resolution_notes
        )

        messages.success(request, _(f'تم اعتماد وإغلاق الملاحظة الفنية {snag.snag_code} رسمياً.'))
        return redirect('real_estate:snag_list')


class SnagItemConvertBackchargeView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تحويل ملاحظة العيب الفني الميداني إلى أمر خصم مالي على المقاول (Contractor Backcharge)
    مع إمكانية وضعه في محفظة الخصومات المعلقة أو التسييل المباشر من حساب التأمين 21310
    """
    permission_required = 'real_estate.change_unitsnagitem'

    def post(self, request, pk):
        from real_estate.models import ContractorBackcharge, ContractorContract
        from real_estate.services.contractor_service import ContractorProgressService
        snag = get_object_or_404(UnitSnagItem, pk=pk)

        try:
            amount = parse_decimal_input(request.POST.get('amount'), default='0.00', min_val=Decimal('0.00'))
        except ValueError:
            messages.error(request, _('قيمة مبلغ الخصم المدخلة غير صالحة.'))
            return redirect('real_estate:snag_list')
        if amount <= Decimal('0.00'):
            messages.error(request, _('مبلغ الخصم يجب أن يكون أكبر من الصفر.'))
            return redirect('real_estate:snag_list')

        contractor_id = request.POST.get('contractor_id') or getattr(snag, 'contractor_id', None)
        contractor = Supplier.objects.filter(pk=contractor_id).first() if contractor_id else snag.contractor
        if not contractor:
            messages.error(request, _('يجب تحديد المقاول المحمل عليه الخصم.'))
            return redirect('real_estate:snag_list')

        contract_id = request.POST.get('contract_id')
        contract = ContractorContract.objects.filter(pk=contract_id).first() if contract_id else None
        if not contract and snag.unit and snag.unit.project_id:
            contract = ContractorContract.objects.filter(
                contractor=contractor,
                project=snag.unit.project,
                status=ContractorContract.ContractStatus.ACTIVE
            ).first()

        reason = request.POST.get('reason', '').strip() or f"خصم إصلاح العيب المعماري {snag.snag_code} بالوحدة {snag.unit.unit_code}"
        memo_ref = request.POST.get('memo_reference', '').strip() or f"MEMO-SNAG-{snag.snag_code}"
        settlement_method = request.POST.get('settlement_method', 'PENDING')

        # التحقق الاستباقي الصارم من عدم تكرار تحويل نفس الملاحظة (Idempotent Guard)
        existing_bc = ContractorBackcharge.objects.filter(snag_item=snag).first()
        if existing_bc:
            messages.info(
                request,
                _('تم تحويل هذه الملاحظة الفنية مسبقاً إلى أمر خصم برقم %(id)s.') % {'id': existing_bc.id}
            )
            return redirect('real_estate:snag_list')

        backcharge = ContractorBackcharge.objects.create(
            snag_item=snag,
            contractor=contractor,
            contract=contract,
            amount=amount,
            reason=reason,
            memo_reference=memo_ref,
            settlement_method=settlement_method,
            is_settled=False
        )

        # التسييل المباشر من حساب التأمين 21310 إن طُلب
        if settlement_method == 'RETENTION_LIQUIDATION':
            try:
                entry = ContractorProgressService.liquidate_backcharge_against_retention(backcharge.id, user=request.user)
                messages.success(
                    request,
                    _('تم تحويل الملاحظة بنجاح وتسييل %(amt)s ج.م مباشرة من تأمين المقاول بقيد رقم %(entry)s.') % {
                        'amt': amount,
                        'entry': entry.number
                    }
                )
            except Exception as e:
                logger.error(f"Error liquidating backcharge: {e}", exc_info=True)
                messages.warning(
                    request,
                    _('تم إنشاء الخصم برقم %(bc)s ولكن تعذر التسييل المباشر: %(err)s. تم حفظه في محفظة الخصومات المعلقة.') % {
                        'bc': backcharge.id,
                        'err': str(e)
                    }
                )
                backcharge.settlement_method = ContractorBackcharge.SettlementMethod.PENDING
                backcharge.save(update_fields=['settlement_method'])
        else:
            messages.success(
                request,
                _('تم تحويل الملاحظة الفنية %(code)s إلى خصم مالي بمبلغ %(amt)s ج.م وحفظه في محفظة خصومات المقاول.') % {
                    'code': snag.snag_code,
                    'amt': amount
                }
            )

        return redirect('real_estate:snag_list')


class ApiSnagSyncView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    واجهة برمجة التطبيقات (API) لمزامنة حزم الملاحظات الميدانية المسجلة دون اتصال (Offline-First Sync)
    """
    permission_required = 'real_estate.add_unitsnagitem'

    def post(self, request):
        try:
            payload = json.loads(request.body.decode('utf-8'))
            if isinstance(payload, dict) and 'snags' in payload:
                snags_data = payload['snags']
            elif isinstance(payload, list):
                snags_data = payload
            else:
                return JsonResponse({'error': 'Invalid payload format'}, status=400)

            result = OfflineSnaggingSyncService.sync_batch_snags(
                snags_payload=snags_data,
                user=request.user
            )
            return JsonResponse({'success': True, 'result': result})
        except Exception as e:
            logger.error(f"Sync batch error: {e}", exc_info=True)
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
