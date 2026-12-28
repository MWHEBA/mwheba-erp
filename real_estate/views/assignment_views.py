# -*- coding: utf-8 -*-
"""
Contract Assignment & Resale Views (ملاحق التنازل عن العقود ونقل الملكية)
MWHEBA ERP — Real Estate Phase 1 UI Hardening
"""
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View

from customer.models import Customer
from financial.models.chart_of_accounts import ChartOfAccounts
from real_estate.models.contract import PropertyContract
from real_estate.models.resale import ContractAssignmentEndorsement
from real_estate.services.assignment_service import ContractAssignmentService
from users.mixins import SmartPermissionRequiredMixin


class ContractAssignmentListView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """قائمة ملاحق التنازل عن العقود ونقل الملكية"""
    permission_required = 'real_estate.view_contractassignmentendorsement'

    def get(self, request):
        search_query = (request.GET.get('q') or '').strip()
        selected_status = (request.GET.get('status') or '').strip()

        qs = ContractAssignmentEndorsement.objects.select_related(
            'contract', 'contract__unit', 'contract__project',
            'assignor_customer', 'assignee_customer'
        ).order_by('-assignment_date', '-id')

        if search_query:
            qs = qs.filter(
                Q(assignment_number__icontains=search_query) |
                Q(contract__contract_number__icontains=search_query) |
                Q(assignor_customer__name__icontains=search_query) |
                Q(assignee_customer__name__icontains=search_query) |
                Q(contract__unit__unit_code__icontains=search_query)
            )
        if selected_status:
            qs = qs.filter(status=selected_status)

        all_qs = ContractAssignmentEndorsement.objects.all()
        total_assignments = all_qs.count()
        executed_count = all_qs.filter(status=ContractAssignmentEndorsement.AssignmentStatus.EXECUTED).count()
        approved_count = all_qs.filter(status=ContractAssignmentEndorsement.AssignmentStatus.APPROVED).count()
        draft_count = all_qs.filter(
            status__in=[
                ContractAssignmentEndorsement.AssignmentStatus.DRAFT,
                ContractAssignmentEndorsement.AssignmentStatus.UNDER_APPROVAL,
            ]
        ).count()

        paginator = Paginator(qs, 15)
        page_obj = paginator.get_page(request.GET.get('page', 1))

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('التنازلات ونقل الملكية'), 'active': True},
        ]

        header_buttons = []
        if request.user.has_perm('real_estate.add_contractassignmentendorsement') or request.user.is_superuser:
            header_buttons.append({
                'url': reverse('real_estate:assignment_create'),
                'text': _('ملحق تنازل جديد'),
                'icon': 'fa-plus',
                'class': 'btn-primary',
            })

        context = {
            'title': _('التنازلات ونقل الملكية'),
            'icon': 'fas fa-user-check',
            'page_obj': page_obj,
            'assignments': page_obj.object_list,
            'search_query': search_query,
            'selected_status': selected_status,
            'status_choices': ContractAssignmentEndorsement.AssignmentStatus.choices,
            'total_assignments': total_assignments,
            'executed_count': executed_count,
            'approved_count': approved_count,
            'draft_count': draft_count,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
            'active_menu': 'real_estate',
            'active_submenu': 'assignments',
        }
        return render(request, 'real_estate/assignment_list.html', context)


class ContractAssignmentCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """إنشاء ملحق تنازل ونقل ملكية جديد لعقد سارٍ"""
    permission_required = 'real_estate.add_contractassignmentendorsement'

    def _build_context(self, request, form_data=None):
        contracts = PropertyContract.objects.filter(
            status=PropertyContract.ContractStatus.ACTIVE
        ).select_related('customer', 'unit', 'project').order_by('-contract_date', '-id')
        customers = Customer.objects.filter(is_active=True).order_by('name')
        selected_contract_id = (form_data or {}).get('contract_id') or request.GET.get('contract') or ''

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('التنازلات ونقل الملكية'), 'url': reverse('real_estate:assignment_list'), 'icon': 'fa-user-check'},
            {'title': _('ملحق تنازل جديد'), 'active': True},
        ]
        return {
            'title': _('إنشاء ملحق تنازل ونقل ملكية'),
            'icon': 'fas fa-user-check',
            'contracts': contracts,
            'customers': customers,
            'fee_payer_choices': ContractAssignmentEndorsement.FeePayer.choices,
            'selected_contract_id': str(selected_contract_id),
            'form_data': form_data or {},
            'breadcrumb_items': breadcrumb_items,
            'active_menu': 'real_estate',
            'active_submenu': 'assignments',
        }

    def get(self, request):
        return render(request, 'real_estate/assignment_form.html', self._build_context(request))

    def post(self, request):
        contract_id = request.POST.get('contract_id')
        assignee_id = request.POST.get('assignee_customer_id')
        fee_pct_raw = request.POST.get('administrative_fee_percentage', '2.50') or '2.50'
        resale_price_raw = (request.POST.get('resale_price') or '').strip()
        fee_payer = request.POST.get('fee_payer') or ContractAssignmentEndorsement.FeePayer.ASSIGNOR
        min_paid_raw = request.POST.get('min_paid_percentage', '10.00') or '10.00'
        notes = (request.POST.get('notes') or '').strip()

        form_data = request.POST.dict()
        try:
            contract = get_object_or_404(PropertyContract, pk=contract_id)
            assignee = get_object_or_404(Customer, pk=assignee_id)
            fee_pct = Decimal(str(fee_pct_raw))
            min_paid_pct = Decimal(str(min_paid_raw))
            resale_price = Decimal(str(resale_price_raw)) if resale_price_raw else None

            endorsement = ContractAssignmentService.create_assignment_endorsement(
                contract=contract,
                assignee_customer=assignee,
                administrative_fee_percentage=fee_pct,
                resale_price=resale_price,
                fee_payer=fee_payer,
                min_paid_percentage=min_paid_pct,
                notes=notes,
                user=request.user,
            )
            messages.success(request, _(f"تم إنشاء ملحق التنازل رقم {endorsement.assignment_number} بنجاح."))
            return redirect('real_estate:assignment_detail', pk=endorsement.pk)
        except (ValidationError, InvalidOperation, ValueError) as exc:
            error_msg = exc.messages[0] if isinstance(exc, ValidationError) and exc.messages else str(exc)
            messages.error(request, error_msg)
            return render(request, 'real_estate/assignment_form.html', self._build_context(request, form_data), status=400)


class ContractAssignmentDetailView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """تفاصيل ملحق التنازل مع إجراءات الاعتماد والتنفيذ والطباعة"""
    permission_required = 'real_estate.view_contractassignmentendorsement'

    def get(self, request, pk):
        endorsement = get_object_or_404(
            ContractAssignmentEndorsement.objects.select_related(
                'contract', 'contract__unit', 'contract__project',
                'assignor_customer', 'assignee_customer',
                'created_by', 'approved_by'
            ),
            pk=pk,
        )
        payment_accounts = ChartOfAccounts.objects.filter(is_active=True, is_leaf=True).filter(
            Q(code__startswith='111') | Q(is_cash_account=True) | Q(is_bank_account=True)
        ).order_by('code')

        can_approve = endorsement.status in [
            ContractAssignmentEndorsement.AssignmentStatus.DRAFT,
            ContractAssignmentEndorsement.AssignmentStatus.UNDER_APPROVAL,
        ] and (request.user.has_perm('real_estate.change_contractassignmentendorsement') or request.user.is_superuser)

        can_execute = (
            endorsement.status == ContractAssignmentEndorsement.AssignmentStatus.APPROVED
            and (request.user.has_perm('real_estate.change_contractassignmentendorsement') or request.user.is_superuser)
        )

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('القطاع العقاري'), 'url': reverse('real_estate:dashboard'), 'icon': 'fa-building'},
            {'title': _('التنازلات ونقل الملكية'), 'url': reverse('real_estate:assignment_list'), 'icon': 'fa-user-check'},
            {'title': endorsement.assignment_number, 'active': True},
        ]

        header_buttons = [
            {
                'url': reverse('real_estate:contract_detail', kwargs={'pk': endorsement.contract_id}),
                'text': _('عرض العقد الأصلي'),
                'icon': 'fa-file-contract',
                'class': 'btn-outline-secondary',
            },
            {
                'url': reverse('real_estate:assignment_print', kwargs={'pk': endorsement.pk}),
                'text': _('طباعة ملحق التنازل'),
                'icon': 'fa-print',
                'class': 'btn-outline-primary',
                'target': '_blank',
            },
        ]

        context = {
            'title': f"{_('ملحق تنازل')} — {endorsement.endorsement_number}",
            'icon': 'fas fa-user-check',
            'endorsement': endorsement,
            'payment_accounts': payment_accounts,
            'can_approve': can_approve,
            'can_execute': can_execute,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
            'active_menu': 'real_estate',
            'active_submenu': 'assignments',
        }
        return render(request, 'real_estate/assignment_detail.html', context)


class ContractAssignmentApproveView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """اعتماد ملحق التنازل إدارياً وقانونياً"""
    permission_required = 'real_estate.change_contractassignmentendorsement'

    def post(self, request, pk):
        endorsement = get_object_or_404(ContractAssignmentEndorsement, pk=pk)
        try:
            ContractAssignmentService.approve_assignment(endorsement, approver_user=request.user)
            messages.success(request, _(f"تم اعتماد ملحق التنازل {endorsement.assignment_number} بنجاح."))
        except ValidationError as exc:
            error_msg = exc.messages[0] if exc.messages else str(exc)
            messages.error(request, error_msg)
        except Exception as exc:
            messages.error(request, _("تعذر تنفيذ وترحيل ملحق التنازل: %(err)s") % {'err': str(exc)})
        return redirect('real_estate:assignment_detail', pk=endorsement.pk)


class ContractAssignmentExecuteView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """تنفيذ وترحيل ملحق التنازل (يشترط حالة APPROVED وحساب تحصيل عند وجود رسوم إدارية)"""
    permission_required = 'real_estate.change_contractassignmentendorsement'

    def post(self, request, pk):
        endorsement = get_object_or_404(ContractAssignmentEndorsement, pk=pk)

        # حارس إلزامي لمنع تجاوز الاعتماد القانوني/المالي عبر POST مباشر
        if endorsement.status != ContractAssignmentEndorsement.AssignmentStatus.APPROVED:
            messages.error(request, _("يجب اعتماد ملحق التنازل إدارياً وقانونياً قبل التنفيذ والترحيل."))
            return redirect('real_estate:assignment_detail', pk=endorsement.pk)

        payment_account = None
        if endorsement.administrative_fee > Decimal('0.00'):
            payment_account_id = request.POST.get('payment_account_id')
            payment_account = ChartOfAccounts.objects.filter(pk=payment_account_id, is_active=True).first()
            if not payment_account:
                messages.error(request, _("يجب اختيار حساب الخزينة/البنك لتحصيل الرسوم الإدارية قبل تنفيذ التنازل."))
                return redirect('real_estate:assignment_detail', pk=endorsement.pk)

        try:
            ContractAssignmentService.execute_contract_assignment(
                endorsement=endorsement,
                user=request.user,
                payment_account=payment_account,
            )
            messages.success(request, _(f"تم تنفيذ وترحيل ملحق التنازل {endorsement.assignment_number} بنجاح."))
        except ValidationError as exc:
            error_msg = exc.messages[0] if exc.messages else str(exc)
            messages.error(request, error_msg)
        except Exception as exc:
            messages.error(request, _("تعذر تنفيذ وترحيل ملحق التنازل: %(err)s") % {'err': str(exc)})

        return redirect('real_estate:assignment_detail', pk=endorsement.pk)


class ContractAssignmentOfficialPrintView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """الطباعة الرسمية لملحق التنازل ونقل الملكية مع البصمة الرقمية SHA-256"""
    permission_required = 'real_estate.view_contractassignmentendorsement'

    def get(self, request, pk):
        endorsement = get_object_or_404(
            ContractAssignmentEndorsement.objects.select_related(
                'contract', 'contract__unit', 'contract__project',
                'assignor_customer', 'assignee_customer',
                'created_by', 'approved_by'
            ),
            pk=pk,
        )
        return render(request, 'real_estate/assignment_print.html', {'endorsement': endorsement})
