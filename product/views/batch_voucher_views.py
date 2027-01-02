"""
Views للأذون الجماعية (Batch Vouchers)
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import PermissionDenied
from django.views.generic import ListView, CreateView, UpdateView, DetailView, View
from django.shortcuts import get_object_or_404, redirect
from django.contrib import messages
from django.urls import reverse, reverse_lazy
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from core.utils import UnifiedPaginationMixin
from product.models import BatchVoucher, BatchVoucherItem, Product, Category, Warehouse
from users.services.data_scoping_service import DataScopingService
import logging
from product.forms import BatchVoucherForm
from product.services.batch_voucher_service import BatchVoucherService

logger = logging.getLogger(__name__)


def _can_edit_batch_unit_cost(user):
    """التحقق من صلاحية تعديل تكلفة الوحدة يدوياً في الأذون الجماعية (للأدمن فقط)."""
    return bool(
        getattr(user, 'is_authenticated', False)
        and (getattr(user, 'is_superuser', False) or getattr(user, 'is_admin', False))
    )


def _parse_batch_voucher_items(request, allow_cost_override=False, existing_costs=None):
    """استخراج بنود الإذن الجماعي مع التحقق من صحة الكميات والتكاليف غير السالبة."""
    product_ids = request.POST.getlist('product[]')
    quantities = request.POST.getlist('quantity[]')
    unit_costs = request.POST.getlist('unit_cost[]')
    if not unit_costs:
        unit_costs = request.POST.getlist('unit_price[]')

    # تعبئة قائمة التكاليف إن كانت فارغة لتفادي فقدان بنود عند عدم إرسال الحقل
    if len(unit_costs) < len(product_ids):
        unit_costs = unit_costs + ['0'] * (len(product_ids) - len(unit_costs))

    existing_costs = existing_costs or {}
    parsed_rows = []
    for pid, qty, cost in zip(product_ids, quantities, unit_costs):
        if not (pid and qty and str(pid).isdigit()):
            continue
        try:
            qty_dec = Decimal(str(qty).replace(',', '').strip())
        except (ValueError, TypeError, InvalidOperation):
            continue
        if not qty_dec.is_finite() or qty_dec <= 0:
            continue

        cost_val = Decimal('0')
        if allow_cost_override:
            cost_raw = str(cost).replace(',', '').strip() if cost is not None else ''
            if cost_raw:
                try:
                    cost_val = Decimal(cost_raw)
                except (ValueError, TypeError, InvalidOperation):
                    return None, 'تكلفة الوحدة يجب أن تكون رقماً موجباً أو صفراً'
                if not cost_val.is_finite() or cost_val < Decimal('0'):
                    return None, 'تكلفة الوحدة يجب أن تكون رقماً موجباً أو صفراً'
        parsed_rows.append((int(pid), int(qty_dec), cost_val))

    if not parsed_rows:
        return None, 'يرجى إضافة بند واحد على الأقل مع تحديد المنتج والكمية'

    product_cost_map = {}
    if not allow_cost_override:
        pids = list({row[0] for row in parsed_rows})
        product_cost_map = dict(
            Product.objects.filter(id__in=pids).values_list('id', 'cost_price')
        )

    valid_items = []
    for pid, qty_int, cost_val in parsed_rows:
        if allow_cost_override:
            final_cost = cost_val
        elif pid in existing_costs:
            final_cost = existing_costs[pid]
        else:
            final_cost = product_cost_map.get(pid) or Decimal('0')
        final_cost = Decimal(str(final_cost)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        valid_items.append({
            'product_id': pid,
            'quantity': qty_int,
            'unit_cost': final_cost,
        })
    return valid_items, None


class BatchVoucherListView(UnifiedPaginationMixin, LoginRequiredMixin, PermissionRequiredMixin, ListView):
    """قائمة الأذون الجماعية"""
    model = BatchVoucher
    template_name = 'product/batch_vouchers/batch_voucher_list.html'
    context_object_name = 'vouchers'
    default_per_page = 25
    permission_required = 'product.view_batchvoucher'
    
    def get_queryset(self):
        queryset = BatchVoucher.objects.select_related(
            'warehouse', 'target_warehouse', 'created_by', 'approved_by'
        ).prefetch_related('items')
        
        # عزل المخازن المسندة لأمين المخزن
        from users.services.data_scoping_service import DataScopingService
        from django.db.models import Q
        managed_warehouses = DataScopingService.get_managed_warehouses(self.request.user)
        if managed_warehouses is not None:
            queryset = queryset.filter(Q(warehouse__in=managed_warehouses) | Q(target_warehouse__in=managed_warehouses))

        # الفلاتر
        voucher_type = self.request.GET.get('voucher_type')
        status = self.request.GET.get('status')
        warehouse_id = self.request.GET.get('warehouse')
        
        if voucher_type:
            queryset = queryset.filter(voucher_type=voucher_type)
        if status:
            queryset = queryset.filter(status=status)
        if warehouse_id and str(warehouse_id).isdigit():
            queryset = queryset.filter(warehouse_id=int(warehouse_id))
        
        return queryset
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        
        # إضافة المخازن للفلاتر
        from product.models import Warehouse
        from users.services.data_scoping_service import DataScopingService
        managed_warehouses = DataScopingService.get_managed_warehouses(self.request.user)
        warehouses_qs = Warehouse.objects.filter(is_active=True)
        if managed_warehouses is not None:
            warehouses_qs = warehouses_qs.filter(id__in=[w.id for w in managed_warehouses])
        context['warehouses'] = warehouses_qs
        
        context.update({
            'active_menu': 'product',
            'title': 'الأذون الجماعية',
            'page_icon': 'fas fa-layer-group',
            'icon': 'fas fa-layer-group',
            'breadcrumb_items': [
                {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
                {'title': 'المنتجات', 'url': reverse('product:product_list'), 'icon': 'fas fa-box'},
                {'title': 'الأذون الجماعية', 'active': True}
            ],
            'header_buttons': [
                {'url': reverse('product:batch_voucher_create'), 'icon': 'fa-plus', 'text': 'إذن جماعي جديد', 'class': 'btn-primary'}
            ] if self.request.user.has_perm('product.add_batchvoucher') else []
        })
        return context


class BatchVoucherCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    """إنشاء إذن جماعي جديد"""
    model = BatchVoucher
    form_class = BatchVoucherForm
    template_name = 'product/batch_vouchers/batch_voucher_form.html'
    permission_required = 'product.add_batchvoucher'

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        managed_warehouses = DataScopingService.get_managed_warehouses(self.request.user)
        if 'warehouse' in form.fields:
            form.fields['warehouse'].queryset = managed_warehouses
        return form

    def get_initial(self):
        initial = super().get_initial()
        from product.models.stock_management import Warehouse

        managed_warehouses = DataScopingService.get_managed_warehouses(self.request.user)
        available_warehouses = (
            managed_warehouses
            if managed_warehouses is not None
            else Warehouse.objects.filter(is_active=True)
        )

        warehouse_id = self.request.GET.get('warehouse')
        if warehouse_id:
            try:
                initial['warehouse'] = available_warehouses.get(id=warehouse_id, is_active=True)
            except (Warehouse.DoesNotExist, ValueError):
                pass

        if 'warehouse' not in initial or not initial['warehouse']:
            default_warehouse = (
                available_warehouses.filter(name__icontains='رئيس').first()
                or available_warehouses.first()
            )
            if default_warehouse:
                initial['warehouse'] = default_warehouse

        available_warehouses_count = available_warehouses.count()
        default_voucher_type = 'receipt' if available_warehouses_count <= 1 else 'transfer'
        initial['voucher_type'] = self.request.GET.get('voucher_type') or default_voucher_type
        if self.request.GET.get('target_warehouse'):
            initial['target_warehouse'] = self.request.GET.get('target_warehouse')
        if self.request.GET.get('purpose_type'):
            initial['purpose_type'] = self.request.GET.get('purpose_type')
        initial['voucher_date'] = timezone.now()
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from product.models.stock_management import Warehouse
        from core.models import SystemSetting

        warehouses = Warehouse.objects.filter(is_active=True).order_by('name')
        from users.services.data_scoping_service import DataScopingService
        managed_warehouses = DataScopingService.get_managed_warehouses(self.request.user)
        if managed_warehouses is not None:
            warehouses = warehouses.filter(id__in=[w.id for w in managed_warehouses])
        currency_symbol = SystemSetting.get_currency_symbol()
        product_categories = Category.objects.filter(
            is_active=True, products__is_active=True, products__is_service=False, products__is_bundle=False
        ).distinct().order_by('name')
        context.update({
            'active_menu': 'product',
            'title': 'إذن جماعي جديد',
            'page_icon': 'fas fa-layer-group',
            'icon': 'fas fa-layer-group',
            'warehouses': warehouses,
            'currency_symbol': currency_symbol,
            'product_categories': product_categories,
            'can_edit_unit_cost': _can_edit_batch_unit_cost(self.request.user),
            'breadcrumb_items': [
                {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
                {'title': 'الأذون الجماعية', 'url': reverse('product:batch_voucher_list'), 'icon': 'fas fa-layer-group'},
                {'title': 'إذن جديد', 'active': True}
            ],
            'header_buttons': [
                {'url': reverse('product:batch_voucher_list'), 'icon': 'fa-arrow-right', 'text': 'العودة للأذون', 'class': 'btn-outline-secondary'}
            ]
        })
        return context

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = None
        form = self.get_form()
        if not form.is_valid():
            return self.form_invalid(form)

        valid_items, error_msg = _parse_batch_voucher_items(
            request,
            allow_cost_override=_can_edit_batch_unit_cost(request.user),
        )
        if error_msg:
            form.add_error(None, error_msg)
            return self.form_invalid(form)

        voucher = form.save(commit=False)
        voucher.created_by = request.user
        if not voucher.voucher_date:
            voucher.voucher_date = timezone.now()
        voucher.save()

        for item in valid_items:
            BatchVoucherItem.objects.create(
                batch_voucher=voucher,
                product_id=item['product_id'],
                quantity=item['quantity'],
                unit_cost=item['unit_cost'],
                total_cost=item['quantity'] * item['unit_cost'],
            )

        voucher.calculate_totals()
        messages.success(request, f'تم إنشاء الإذن {voucher.voucher_number} بنجاح')
        return redirect('product:batch_voucher_detail', pk=voucher.pk)


class BatchVoucherUpdateView(LoginRequiredMixin, PermissionRequiredMixin, UpdateView):
    """تعديل إذن جماعي"""
    model = BatchVoucher
    form_class = BatchVoucherForm
    template_name = 'product/batch_vouchers/batch_voucher_form.html'
    permission_required = 'product.change_batchvoucher'

    def get_queryset(self):
        managed_warehouses = DataScopingService.get_managed_warehouses(self.request.user)
        return BatchVoucher.objects.filter(warehouse__in=managed_warehouses)

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        managed_warehouses = DataScopingService.get_managed_warehouses(self.request.user)
        if 'warehouse' in form.fields:
            form.fields['warehouse'].queryset = managed_warehouses
        return form

    def dispatch(self, request, *args, **kwargs):
        obj = self.get_object()
        if not obj.can_edit():
            messages.error(request, 'لا يمكن تعديل إذن معتمد')
            return redirect('product:batch_voucher_detail', pk=obj.pk)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from core.models import SystemSetting

        warehouses = Warehouse.objects.filter(is_active=True).order_by('name')
        currency_symbol = SystemSetting.get_currency_symbol()
        product_categories = Category.objects.filter(
            is_active=True, products__is_active=True, products__is_service=False, products__is_bundle=False
        ).distinct().order_by('name')
        # البنود الحالية للتعديل
        existing_items = self.object.items.select_related('product').all()
        context.update({
            'active_menu': 'product',
            'title': f'تعديل الإذن {self.object.voucher_number}',
            'page_icon': 'fas fa-layer-group',
            'icon': 'fas fa-layer-group',
            'warehouses': warehouses,
            'currency_symbol': currency_symbol,
            'product_categories': product_categories,
            'existing_items': existing_items,
            'can_edit_unit_cost': _can_edit_batch_unit_cost(self.request.user),
            'breadcrumb_items': [
                {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
                {'title': 'الأذون الجماعية', 'url': reverse('product:batch_voucher_list'), 'icon': 'fas fa-layer-group'},
                {'title': self.object.voucher_number, 'url': reverse('product:batch_voucher_detail', args=[self.object.pk])},
                {'title': 'تعديل', 'active': True}
            ],
            'header_buttons': [
                {'url': reverse('product:batch_voucher_detail', args=[self.object.pk]), 'icon': 'fa-eye', 'text': 'عرض الإذن', 'class': 'btn-outline-primary'},
                {'url': reverse('product:batch_voucher_list'), 'icon': 'fa-arrow-right', 'text': 'العودة للأذون', 'class': 'btn-outline-secondary'}
            ]
        })
        return context

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = self.get_form()
        if not form.is_valid():
            return self.form_invalid(form)

        existing_costs = dict(
            self.object.items.values_list('product_id', 'unit_cost')
        )
        valid_items, error_msg = _parse_batch_voucher_items(
            request,
            allow_cost_override=_can_edit_batch_unit_cost(request.user),
            existing_costs=existing_costs,
        )
        if error_msg:
            form.add_error(None, error_msg)
            return self.form_invalid(form)

        voucher = form.save(commit=False)
        voucher.updated_by = request.user
        voucher.save()

        # حذف البنود القديمة وإعادة إنشاؤها
        voucher.items.all().delete()
        for item in valid_items:
            BatchVoucherItem.objects.create(
                batch_voucher=voucher,
                product_id=item['product_id'],
                quantity=item['quantity'],
                unit_cost=item['unit_cost'],
                total_cost=item['quantity'] * item['unit_cost'],
            )

        voucher.calculate_totals()
        messages.success(request, f'تم تحديث الإذن {voucher.voucher_number} بنجاح')
        return redirect('product:batch_voucher_detail', pk=voucher.pk)


class BatchVoucherDetailView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    """تفاصيل الإذن الجماعي"""
    model = BatchVoucher
    template_name = 'product/batch_vouchers/batch_voucher_detail.html'
    context_object_name = 'voucher'
    permission_required = 'product.view_batchvoucher'
    
    def get_queryset(self):
        managed_warehouses = DataScopingService.get_managed_warehouses(self.request.user)
        return BatchVoucher.objects.filter(warehouse__in=managed_warehouses).select_related(
            'warehouse', 'target_warehouse', 'created_by', 'updated_by', 'approved_by', 'journal_entry'
        ).prefetch_related('items__product', 'items__inventory_movement')
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from core.models import SystemSetting
        
        # جلب الحركات الفردية المرتبطة بالإذن الجماعي
        inventory_movements = self.object.inventory_movements.select_related(
            'product', 'warehouse', 'created_by', 'approved_by'
        ).order_by('created_at')
        
        # إعداد الأزرار
        header_buttons = []
        
        if self.object.can_edit() and self.request.user.has_perm('product.change_batchvoucher'):
            header_buttons.append({
                'url': reverse('product:batch_voucher_update', args=[self.object.pk]),
                'icon': 'fa-edit',
                'text': 'تعديل',
                'class': 'btn-primary'
            })
        
        if self.object.can_approve() and self.request.user.has_perm('product.approve_batchvoucher'):
            header_buttons.append({
                'onclick': f'approveBatchVoucher({self.object.pk})',
                'icon': 'fa-check',
                'text': 'اعتماد',
                'class': 'btn-success'
            })
        
        if self.object.can_delete() and self.request.user.has_perm('product.delete_batchvoucher'):
            header_buttons.append({
                'onclick': f'deleteBatchVoucher({self.object.pk})',
                'icon': 'fa-trash',
                'text': 'حذف',
                'class': 'btn-danger'
            })
        
        header_buttons.append({
            'onclick': 'window.print()',
            'icon': 'fa-print',
            'text': 'طباعة',
            'class': 'btn-outline-secondary'
        })

        header_buttons.append({
            'url': reverse('product:batch_voucher_list'),
            'icon': 'fa-arrow-right',
            'text': 'العودة',
            'class': 'btn-outline-secondary'
        })
        
        context.update({
            'active_menu': 'product',
            'title': f'تفاصيل الإذن {self.object.voucher_number}',
            'page_icon': 'fas fa-layer-group',
            'icon': 'fas fa-layer-group',
            'currency_symbol': SystemSetting.get_currency_symbol(),
            'breadcrumb_items': [
                {'title': 'الرئيسية', 'url': reverse('core:dashboard'), 'icon': 'fas fa-home'},
                {'title': 'الأذون الجماعية', 'url': reverse('product:batch_voucher_list'), 'icon': 'fas fa-layer-group'},
                {'title': self.object.voucher_number, 'active': True}
            ],
            'header_buttons': header_buttons,
            'inventory_movements': inventory_movements
        })
        return context


class BatchVoucherApproveView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """اعتماد الإذن الجماعي"""
    permission_required = 'product.approve_batchvoucher'
    
    def post(self, request, pk):
        voucher = get_object_or_404(BatchVoucher, pk=pk)
        is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.headers.get('Accept') == 'application/json'
        
        managed_warehouses = DataScopingService.get_managed_warehouses(request.user)
        if not managed_warehouses.filter(pk=voucher.warehouse_id).exists():
            err_msg = 'غير مصرح لك باعتماد أذون لمخزن غير مسند إليك'
            if is_ajax:
                return JsonResponse({'success': False, 'error': err_msg}, status=403)
            messages.error(request, err_msg)
            return redirect('product:batch_voucher_detail', pk=pk)

        service = BatchVoucherService()
        
        try:
            service.approve_batch_voucher(voucher, request.user)
            msg = f'تم اعتماد الإذن {voucher.voucher_number} بنجاح'
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg})
            messages.success(request, msg)
            return redirect('product:batch_voucher_detail', pk=pk)
        except ValueError as e:
            logger.error(f"BatchVoucher approval failed with ValueError: {str(e)}", exc_info=True)
            err_msg = f'فشل الاعتماد: {str(e)}'
            if is_ajax:
                return JsonResponse({'success': False, 'error': err_msg}, status=400)
            messages.error(request, err_msg)
            return redirect('product:batch_voucher_detail', pk=pk)
        except Exception as e:
            logger.error(f"BatchVoucher approval failed with unexpected Exception: {str(e)}", exc_info=True)
            err_msg = f'حدث خطأ غير متوقع: {str(e)}'
            if is_ajax:
                return JsonResponse({'success': False, 'error': err_msg}, status=500)
            messages.error(request, err_msg)
            return redirect('product:batch_voucher_detail', pk=pk)


class BatchVoucherDeleteView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """حذف الإذن الجماعي"""
    permission_required = 'product.delete_batchvoucher'
    
    def post(self, request, pk):
        voucher = get_object_or_404(BatchVoucher, pk=pk)
        service = BatchVoucherService()
        is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'
        managed_warehouses = DataScopingService.get_managed_warehouses(request.user)
        if not managed_warehouses.filter(pk=voucher.warehouse_id).exists():
            err_msg = 'غير مصرح لك بحذف أذون لمخزن غير مسند إليك'
            if is_ajax:
                return JsonResponse({'success': False, 'error': err_msg}, status=403)
            raise PermissionDenied(err_msg)
        
        try:
            voucher_number = voucher.voucher_number
            service.delete_batch_voucher(voucher)
            msg = f'تم حذف الإذن {voucher_number} بنجاح'
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg, 'redirect_url': reverse('product:batch_voucher_list')})
            messages.success(request, msg)
            return redirect('product:batch_voucher_list')
        except ValueError as e:
            err_msg = f'فشل الحذف: {str(e)}'
            if is_ajax:
                return JsonResponse({'success': False, 'error': err_msg}, status=400)
            messages.error(request, err_msg)
            return redirect('product:batch_voucher_detail', pk=pk)


class GetProductCostView(LoginRequiredMixin, View):
    """API للحصول على تكلفة المنتج"""
    
    def get(self, request):
        from .main_views import _can_view_cost_data, _has_any_perm

        if not (
            _can_view_cost_data(request.user)
            and _has_any_perm(request.user, ('product.view_product',))
        ):
            return JsonResponse({'error': 'غير مصرح لك بالاطلاع على تكلفة المنتج'}, status=403)

        product_id = request.GET.get('product_id')
        if not product_id or not str(product_id).isdigit():
            return JsonResponse({'error': 'product_id مطلوب ويجب أن يكون رقماً صحيحاً'}, status=400)
        
        try:
            product = Product.objects.get(id=int(product_id))
            return JsonResponse({
                'unit_cost': float(product.cost_price),
                'product_name': product.name,
                'unit_name': product.unit.name if product.unit else ''
            })
        except Product.DoesNotExist:
            return JsonResponse({'error': 'المنتج غير موجود'}, status=404)
