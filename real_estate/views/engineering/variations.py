# -*- coding: utf-8 -*-
"""
Engineering Variations Views - أوامر التعديلات المعمارية والتشطيبية للعملاء
"""
from datetime import datetime
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View

from real_estate.models import (
    ClientVariationOrder,
    PropertyContract,
    RealEstateProject,
)
from real_estate.services.variation_service import VariationOrderService
from users.mixins import SmartPermissionRequiredMixin


class VariationOrderListView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    أوامر التعديلات المعمارية والتشطيبية للعملاء
    """
    permission_required = 'real_estate.view_clientvariationorder'

    def get(self, request):
        search_query = request.GET.get('q', '').strip()
        status_filter = request.GET.get('status', '').strip()
        type_filter = request.GET.get('type', '').strip()
        project_id = request.GET.get('project', '').strip()

        qs = ClientVariationOrder.objects.select_related(
            'contract__customer', 'contract__unit__project'
        ).order_by('-created_at')

        if search_query:
            qs = qs.filter(
                Q(order_number__icontains=search_query) |
                Q(title__icontains=search_query) |
                Q(contract__customer__name__icontains=search_query) |
                Q(contract__unit__unit_code__icontains=search_query)
            )

        if status_filter:
            qs = qs.filter(status=status_filter)

        if type_filter:
            qs = qs.filter(variation_type=type_filter)

        if project_id:
            qs = qs.filter(contract__unit__project_id=project_id)

        paginator = Paginator(qs, 20)
        page_number = request.GET.get('page', 1)
        page_obj = paginator.get_page(page_number)

        total_orders = ClientVariationOrder.objects.count()
        total_cost = ClientVariationOrder.objects.aggregate(s=Sum('total_cost'))['s'] or Decimal('0.00')
        approved_count = ClientVariationOrder.objects.filter(
            status=ClientVariationOrder.OrderStatus.APPROVED
        ).count()

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
            {'title': _('أوامر تعديلات العملاء'), 'active': True}
        ]

        header_buttons = []
        if request.user.has_perm('real_estate.add_clientvariationorder') or request.user.is_superuser:
            header_buttons.append({
                'url': reverse('real_estate:variation_create'),
                'text': _('أمر تعديل جديد'),
                'icon': 'fa-plus',
                'class': 'btn-primary'
            })

        projects = RealEstateProject.objects.filter(is_archived=False).order_by('name')

        context = {
            'title': _('أوامر تعديلات العملاء المعمارية'),
            'icon': 'fas fa-sliders-h',
            'page_obj': page_obj,
            'orders': page_obj.object_list,
            'projects': projects,
            'search_query': search_query,
            'selected_status': status_filter,
            'selected_type': type_filter,
            'selected_project': project_id,
            'status_choices': ClientVariationOrder.OrderStatus.choices,
            'type_choices': ClientVariationOrder.VariationType.choices,
            'total_orders': total_orders,
            'total_cost': total_cost,
            'approved_count': approved_count,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
            'active_menu': 're_engineering',
            'active_submenu': 'variation_orders',
        }
        return render(request, 'real_estate/variation_list.html', context)


class VariationOrderCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    إنشاء أمر تعديل معماري جديد مع مقايسة التكاليف وتطبيق فرملة مراحل التنفيذ
    """
    permission_required = 'real_estate.add_clientvariationorder'

    def get(self, request):
        contracts = PropertyContract.objects.filter(
            status__in=[
                PropertyContract.ContractStatus.ACTIVE,
                PropertyContract.ContractStatus.UNDER_APPROVAL
            ]
        ).select_related('customer', 'unit__project').order_by('-contract_date')

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
            {'title': _('أوامر تعديلات العملاء'), 'url': reverse('real_estate:variation_list')},
            {'title': _('أمر تعديل جديد'), 'active': True}
        ]

        context = {
            'title': _('إنشاء أمر تعديل معماري جديد'),
            'icon': 'fas fa-sliders-h',
            'contracts': contracts,
            'variation_types': ClientVariationOrder.VariationType.choices,
            'project_stages': ClientVariationOrder.ProjectStage.choices,
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 're_engineering',
            'active_submenu': 'variation_orders',
        }
        return render(request, 'real_estate/variation_form.html', context)

    def post(self, request):
        contract_id = request.POST.get('contract')
        variation_type = request.POST.get('variation_type')
        stage_at_request = request.POST.get('stage_at_request')
        title = request.POST.get('title', '').strip()
        description = request.POST.get('description', '').strip()

        try:
            demolition_rework_cost = Decimal(request.POST.get('demolition_rework_cost', '0') or '0')
            material_cost = Decimal(request.POST.get('material_cost', '0') or '0')
            labor_cost = Decimal(request.POST.get('labor_cost', '0') or '0')
            supervision_fee = Decimal(request.POST.get('supervision_fee', '0') or '0')
        except Exception:
            messages.error(request, _('يرجى التأكد من صحة المبالغ وتكاليف المقايسة الهندسية.'))
            return redirect('real_estate:variation_create')

        contract = get_object_or_404(PropertyContract, pk=contract_id)

        try:
            order = VariationOrderService.validate_and_create_variation_order(
                contract=contract,
                variation_type=variation_type,
                stage_at_request=stage_at_request,
                title=title,
                description=description,
                demolition_rework_cost=demolition_rework_cost,
                material_cost=material_cost,
                labor_cost=labor_cost,
                supervision_fee=supervision_fee,
                user=request.user
            )
            messages.success(request, _(f'تم تسجيل أمر التعديل {order.order_number} بنجاح وقيده تحت المراجعة الهندسية.'))
            return redirect('real_estate:variation_detail', pk=order.pk)
        except ValidationError as e:
            error_msg = e.message if hasattr(e, 'message') else str(e)
            messages.error(request, error_msg)
            contracts = PropertyContract.objects.filter(
                status__in=[
                    PropertyContract.ContractStatus.ACTIVE,
                    PropertyContract.ContractStatus.UNDER_APPROVAL
                ]
            ).select_related('customer', 'unit__project').order_by('-contract_date')

            breadcrumb_items = [
                {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
                {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
                {'title': _('أوامر تعديلات العملاء'), 'url': reverse('real_estate:variation_list')},
                {'title': _('أمر تعديل جديد'), 'active': True}
            ]

            context = {
                'contracts': contracts,
                'variation_types': ClientVariationOrder.VariationType.choices,
                'project_stages': ClientVariationOrder.ProjectStage.choices,
                'form_data': request.POST,
                'breadcrumb_items': breadcrumb_items,
                'active_menu': 're_engineering',
                'active_submenu': 'variation_orders',
            }
            return render(request, 'real_estate/variation_form.html', context)


class VariationOrderUpdateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تعديل أمر تعديل معماري قيد المراجعة قبل الاعتماد
    """
    permission_required = 'real_estate.change_clientvariationorder'

    def get(self, request, pk):
        order = get_object_or_404(
            ClientVariationOrder.objects.select_related('contract__customer', 'contract__unit__project'),
            pk=pk
        )
        if order.status not in [ClientVariationOrder.OrderStatus.DRAFT, ClientVariationOrder.OrderStatus.ENGINEERING_REVIEW]:
            messages.error(request, _('لا يمكن تعديل أمر التعديل بعد اعتماده أو بدء تنفيذه.'))
            return redirect('real_estate:variation_detail', pk=order.pk)

        contracts = PropertyContract.objects.filter(pk=order.contract_id).select_related('customer', 'unit__project')
        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
            {'title': _('أوامر تعديلات العملاء'), 'url': reverse('real_estate:variation_list')},
            {'title': order.order_number, 'url': reverse('real_estate:variation_detail', kwargs={'pk': order.pk})},
            {'title': _('تعديل أمر التعديل'), 'active': True}
        ]

        context = {
            'title': f"{_('تعديل أمر التعديل')} {order.order_number}",
            'icon': 'fas fa-sliders-h',
            'order': order,
            'contracts': contracts,
            'variation_types': ClientVariationOrder.VariationType.choices,
            'project_stages': ClientVariationOrder.ProjectStage.choices,
            'is_edit': True,
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 're_engineering',
            'active_submenu': 'variation_orders',
        }
        return render(request, 'real_estate/variation_form.html', context)

    def post(self, request, pk):
        order = get_object_or_404(ClientVariationOrder, pk=pk)
        if order.status not in [ClientVariationOrder.OrderStatus.DRAFT, ClientVariationOrder.OrderStatus.ENGINEERING_REVIEW]:
            messages.error(request, _('لا يمكن تعديل أمر التعديل بعد اعتماده أو بدء تنفيذه.'))
            return redirect('real_estate:variation_detail', pk=order.pk)

        order.variation_type = request.POST.get('variation_type', order.variation_type)
        order.stage_at_request = request.POST.get('stage_at_request', order.stage_at_request)
        order.title = request.POST.get('title', order.title).strip()
        order.description = request.POST.get('description', order.description).strip()

        try:
            order.demolition_rework_cost = Decimal(request.POST.get('demolition_rework_cost', '0') or '0')
            order.material_cost = Decimal(request.POST.get('material_cost', '0') or '0')
            order.labor_cost = Decimal(request.POST.get('labor_cost', '0') or '0')
            order.supervision_fee = Decimal(request.POST.get('supervision_fee', '0') or '0')
            order.clean()
            order.save()
            messages.success(request, _('تم تحديث أمر التعديل بنجاح.'))
            return redirect('real_estate:variation_detail', pk=order.pk)
        except ValidationError as e:
            error_msg = e.message if hasattr(e, 'message') else str(e)
            messages.error(request, error_msg)
            contracts = PropertyContract.objects.filter(pk=order.contract_id).select_related('customer', 'unit__project')
            breadcrumb_items = [
                {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
                {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
                {'title': _('أوامر تعديلات العملاء'), 'url': reverse('real_estate:variation_list')},
                {'title': order.order_number, 'url': reverse('real_estate:variation_detail', kwargs={'pk': order.pk})},
                {'title': _('تعديل أمر التعديل'), 'active': True}
            ]
            context = {
                'order': order,
                'contracts': contracts,
                'variation_types': ClientVariationOrder.VariationType.choices,
                'project_stages': ClientVariationOrder.ProjectStage.choices,
                'is_edit': True,
                'breadcrumb_items': breadcrumb_items,
                'active_menu': 're_engineering',
                'active_submenu': 'variation_orders',
            }
            return render(request, 'real_estate/variation_form.html', context)


class VariationOrderDetailView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تفاصيل أمر التعديل المعماري ومقايسة التكاليف والاعتماد وجدولة الملحق المالي
    """
    permission_required = 'real_estate.view_clientvariationorder'

    def get(self, request, pk):
        order = get_object_or_404(
            ClientVariationOrder.objects.select_related(
                'contract__customer',
                'contract__unit__project',
                'approved_by',
                'created_by',
                'supplemental_installment_item'
            ),
            pk=pk
        )

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('الإدارة الهندسية'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-hard-hat'},
            {'title': _('أوامر تعديلات العملاء'), 'url': reverse('real_estate:variation_list')},
            {'title': order.order_number, 'active': True}
        ]

        # فحص مطابقة مرحلة البناء هندسياً (Structural Milestone Cut-off Guard)
        is_milestone_restricted = (
            order.stage_at_request in [
                ClientVariationOrder.ProjectStage.POST_ROUGH_IN,
                ClientVariationOrder.ProjectStage.FINAL_FINISHING
            ]
            and order.variation_type in [
                ClientVariationOrder.VariationType.STRUCTURAL,
                ClientVariationOrder.VariationType.PLUMBING_HVAC
            ]
        )

        context = {
            'title': f"{_('أمر تعديل معماري')} {order.order_number}",
            'icon': 'fas fa-sliders-h',
            'order': order,
            'breadcrumb_items': breadcrumb_items,
            'is_milestone_restricted': is_milestone_restricted,
            'active_menu': 're_engineering',
            'active_submenu': 'variation_orders',
        }
        return render(request, 'real_estate/variation_detail.html', context)


class VariationOrderApproveView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    اعتماد أمر التعديل وجدولة قيمته كقسط ملحق إضافي في خطة أقساط العقد
    """
    permission_required = 'real_estate.change_clientvariationorder'

    def post(self, request, pk):
        order = get_object_or_404(
            ClientVariationOrder.objects.select_related('contract__installment_plan'),
            pk=pk
        )
        due_date_str = request.POST.get('due_date', '').strip()
        due_date = None
        if due_date_str:
            try:
                due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass

        try:
            item = VariationOrderService.approve_and_schedule_variation_order(
                order=order,
                approver_user=request.user,
                due_date=due_date
            )
            messages.success(
                request,
                _(f'تم اعتماد أمر التعديل {order.order_number} بنجاح، وتوليد القسط الملحق رقم {item.installment_number} '
                  f'بمبلغ {order.total_cost:,.2f} مستحق بتاريخ {item.due_date}.')
            )
        except ValidationError as e:
            error_msg = e.message if hasattr(e, 'message') else str(e)
            messages.error(request, error_msg)
        except Exception as e:
            messages.error(request, str(e))

        return redirect('real_estate:variation_detail', pk=order.pk)


class VariationOrderRejectView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    رفض أمر التعديل المعماري لمخالفته المعايير الهندسية
    """
    permission_required = 'real_estate.change_clientvariationorder'

    def post(self, request, pk):
        order = get_object_or_404(ClientVariationOrder, pk=pk)
        if order.status not in [ClientVariationOrder.OrderStatus.DRAFT, ClientVariationOrder.OrderStatus.ENGINEERING_REVIEW]:
            messages.error(request, _('لا يمكن رفض أمر التعديل في حالته الحالية.'))
            return redirect('real_estate:variation_detail', pk=order.pk)

        rejection_reason = request.POST.get('rejection_reason', '').strip()
        if not rejection_reason:
            messages.error(request, _('يرجى توضيح سبب الرفض الهندسي.'))
            return redirect('real_estate:variation_detail', pk=order.pk)

        order.status = ClientVariationOrder.OrderStatus.REJECTED
        order.rejection_reason = rejection_reason
        order.save(update_fields=['status', 'rejection_reason', 'updated_at'])
        messages.warning(request, _(f'تم رفض أمر التعديل {order.order_number}.'))
        return redirect('real_estate:variation_detail', pk=order.pk)
