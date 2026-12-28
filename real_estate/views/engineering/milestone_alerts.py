# -*- coding: utf-8 -*-
"""
Milestone Alerts Views - لوحة متابعة وتحديث تنبيهات تحصيل محطات الإنجاز
"""
import logging
from decimal import Decimal

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View

from real_estate.models import MilestoneCollectionAlert, RealEstateProject
from users.mixins import SmartPermissionRequiredMixin

logger = logging.getLogger(__name__)


class MilestoneCollectionAlertsListView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    لوحة متابعة تحصيل أقساط محطات الإنجاز الميدانية (Milestone Collection Alerts Dashboard):
    تعرض للأقسام المالية والتحصيل كافة الأقساط المستحقة بإنجاز محطات WBS بنسبة 100%.
    """
    permission_required = 'real_estate.view_propertycontract'

    def get(self, request):
        alerts_qs = MilestoneCollectionAlert.objects.select_related(
            'contract__customer',
            'contract__project',
            'milestone_activity',
            'milestone_link__installment_item'
        ).order_by('-notified_at')

        # Filters
        project_id = request.GET.get('project')
        if project_id and str(project_id).isdigit():
            alerts_qs = alerts_qs.filter(contract__project_id=int(project_id))

        status_filter = request.GET.get('status')
        if status_filter:
            alerts_qs = alerts_qs.filter(status=status_filter)

        search_query = request.GET.get('q', '').strip()
        if search_query:
            alerts_qs = alerts_qs.filter(
                Q(contract__contract_number__icontains=search_query) |
                Q(customer__name__icontains=search_query) |
                Q(milestone_activity__name__icontains=search_query) |
                Q(milestone_activity__code__icontains=search_query)
            )

        # KPIs Calculation
        base_qs = MilestoneCollectionAlert.objects.all()
        if project_id and str(project_id).isdigit():
            base_qs = base_qs.filter(contract__project_id=int(project_id))

        total_pending = base_qs.filter(status=MilestoneCollectionAlert.AlertStatus.PENDING)
        total_pending_count = total_pending.count()
        total_pending_amount = total_pending.aggregate(total=Sum('installment_amount'))['total'] or Decimal('0.00')

        total_contacted = base_qs.filter(status=MilestoneCollectionAlert.AlertStatus.CONTACTED)
        total_contacted_count = total_contacted.count()
        total_contacted_amount = total_contacted.aggregate(total=Sum('installment_amount'))['total'] or Decimal('0.00')

        total_collected = base_qs.filter(status=MilestoneCollectionAlert.AlertStatus.COLLECTED)
        total_collected_count = total_collected.count()
        total_collected_amount = total_collected.aggregate(total=Sum('installment_amount'))['total'] or Decimal('0.00')

        total_disputed = base_qs.filter(status=MilestoneCollectionAlert.AlertStatus.DISPUTED)
        total_disputed_count = total_disputed.count()
        total_disputed_amount = total_disputed.aggregate(total=Sum('installment_amount'))['total'] or Decimal('0.00')

        # Pagination
        paginator = Paginator(alerts_qs, 25)
        page_number = request.GET.get('page')
        page_obj = paginator.get_page(page_number)

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('إشعارات تحصيل محطات الإنجاز'), 'active': True},
        ]

        context = {
            'title': _('تنبيهات الأقساط الهندسية'),
            'icon': 'fas fa-bell',
            'page_obj': page_obj,
            'alerts': page_obj.object_list,
            'projects': RealEstateProject.objects.filter(is_archived=False),
            'selected_project': int(project_id) if project_id and project_id.isdigit() else '',
            'selected_status': status_filter or '',
            'search_query': search_query,
            'status_choices': MilestoneCollectionAlert.AlertStatus.choices,
            'total_pending_count': total_pending_count,
            'total_pending_amount': total_pending_amount,
            'total_contacted_count': total_contacted_count,
            'total_contacted_amount': total_contacted_amount,
            'total_collected_count': total_collected_count,
            'total_collected_amount': total_collected_amount,
            'total_disputed_count': total_disputed_count,
            'total_disputed_amount': total_disputed_amount,
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 'real_estate',
            'active_submenu': 'milestone_alerts',
        }
        return render(request, 'real_estate/milestone_alerts_list.html', context)


class MilestoneAlertUpdateStatusAjaxView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    نقطة AJAX لتحديث حالة إشعار التحصيل وتدوين إجراءات المتابعة:
    """
    permission_required = 'real_estate.change_propertycontract'

    def post(self, request, alert_id):
        new_status = request.POST.get('status')
        notes = request.POST.get('action_notes', '').strip()

        if not new_status:
            return JsonResponse({'success': False, 'message': _('يرجى تحديد الحالة الجديدة.')}, status=400)

        from real_estate.services.milestone_service import MilestoneCollectionBridgeService
        try:
            alert = MilestoneCollectionBridgeService.update_alert_status(
                alert_id=alert_id,
                new_status=new_status,
                notes=notes,
                user=request.user
            )
            return JsonResponse({
                'success': True,
                'message': _('تم تحديث حالة تنبيه التحصيل بنجاح.'),
                'alert_id': alert.id,
                'new_status': alert.status,
                'new_status_display': alert.get_status_display(),
            })
        except ValidationError as e:
            return JsonResponse({'success': False, 'message': ' / '.join(e.messages) if hasattr(e, 'messages') else str(e)}, status=400)
        except Exception as e:
            logger.error("Failed to update milestone alert %s: %s", alert_id, e)
            return JsonResponse({'success': False, 'message': str(e)}, status=500)
