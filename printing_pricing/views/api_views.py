from django.http import JsonResponse
from django.views import View
from django.contrib.auth.mixins import LoginRequiredMixin
from django.utils.translation import gettext_lazy as _
from django.shortcuts import get_object_or_404
from django.db import models
from decimal import Decimal, InvalidOperation
import json

from ..models import PrintingOrder, CostCalculation, OrderSummary, CalculationType
from ..services import PrintingCalculationEngine

from supplier.models import Supplier
from printing_pricing.models import PaperOrigin, PieceSize, PaperWeight, PaperType, PaperSize

# تحميل نماذج خدمات الموردين — متاحة بعد المرحلة الأولى
try:
    from supplier.models import ServiceType, SupplierService as SupplierServiceModel
    HAS_SUPPLIER_SERVICES = True
except ImportError:
    ServiceType = None
    SupplierServiceModel = None
    HAS_SUPPLIER_SERVICES = False




class BaseAPIView(LoginRequiredMixin, View):
    """
    الفئة الأساسية لجميع APIs مع معالجة محسنة للأخطاء
    """
    required_any_perms = ('printing_pricing.view_printingorder',)

    def dispatch(self, request, *args, **kwargs):
        """معالجة الطلبات مع التحقق من الصلاحيات"""
        if not request.user.is_authenticated:
            return JsonResponse({
                'success': False,
                'error': _('يجب تسجيل الدخول أولاً'),
                'error_code': 'AUTHENTICATION_REQUIRED'
            }, status=401)

        if self.required_any_perms and not (
            request.user.is_superuser
            or getattr(request.user, 'is_admin', False)
            or any(request.user.has_perm(p) for p in self.required_any_perms)
        ):
            return JsonResponse({
                'success': False,
                'error': _('غير مصرح لك بالوصول إلى واجهة التسعير'),
                'error_code': 'FORBIDDEN'
            }, status=403)

        return super().dispatch(request, *args, **kwargs)
    
    def has_order_permission(self, request, order):
        """التحقق من صلاحية الوصول لطلب معين لمنع ثغرات IDOR مع دعم التحقق الهيكلي"""
        if (
            request.user.is_superuser or
            getattr(request.user, 'is_admin', False) or
            request.user.has_perm('printing_pricing.view_all_orders') or
            request.user.has_perm('printing_pricing.manage_pricing_settings')
        ):
            return True
        if order.created_by == request.user:
            return True
        # إذا كانت الطلبية يتيمة (created_by is None)، يُتاح الوصول لمن يحمل صلاحية استعراض أوامر الطباعة
        if order.created_by is None and request.user.has_perm('printing_pricing.view_printingorder'):
            return True
        return False
    
    def handle_exception(self, e, context=""):
        """معالجة موحدة للأخطاء مع رسائل مفصلة"""
        error_message = str(e)
        
        if isinstance(e, ValueError):
            return JsonResponse({
                'success': False,
                'error': _('خطأ في البيانات المرسلة'),
                'details': error_message,
                'suggestion': _('تأكد من صحة جميع القيم المدخلة'),
                'error_code': 'VALIDATION_ERROR',
                'context': context
            }, status=400)
        
        elif isinstance(e, KeyError):
            return JsonResponse({
                'success': False,
                'error': _('معاملات مطلوبة مفقودة'),
                'details': _('المعامل المفقود: {}').format(error_message),
                'suggestion': _('تأكد من إرسال جميع المعاملات المطلوبة'),
                'error_code': 'MISSING_PARAMETERS',
                'context': context
            }, status=400)
        
        elif hasattr(e, '__class__') and 'DoesNotExist' in e.__class__.__name__:
            return JsonResponse({
                'success': False,
                'error': _('البيانات المطلوبة غير موجودة'),
                'details': error_message,
                'suggestion': _('تأكد من صحة معرف الطلب'),
                'error_code': 'NOT_FOUND',
                'context': context
            }, status=404)
        
        else:
            return JsonResponse({
                'success': False,
                'error': _('حدث خطأ غير متوقع'),
                'details': error_message,
                'suggestion': _('يرجى المحاولة مرة أخرى أو الاتصال بالدعم الفني'),
                'error_code': 'INTERNAL_ERROR',
                'context': context
            }, status=500)


class LivePricingCalculateAPIView(BaseAPIView):
    """
    API الحساب اللحظي الموحد لتسعير المطبوعات (Single Source of Truth)
    يستدعي PrintingCalculationEngine ويرجع هيكل النتائج الكامل بالجنيه المصري في أقل من 3ms.
    """
    def post(self, request):
        try:
            if request.content_type and 'application/json' in request.content_type:
                try:
                    payload = json.loads(request.body)
                except Exception:
                    payload = {}
            else:
                payload = request.POST.dict()

            from ..services import PrintingCalculationEngine
            if payload.get('currency_id') and not payload.get('currency'):
                curr_id = str(payload['currency_id']).strip()
                if curr_id.isdigit():
                    from financial.models import Currency
                    payload['currency'] = Currency.objects.filter(id=int(curr_id)).first()

            result = PrintingCalculationEngine.calculate(payload)
            return JsonResponse(result)
        except Exception as e:
            return self.handle_exception(e, "LivePricingCalculateAPIView.post")




class OrderSummaryAPIView(BaseAPIView):
    """
    API ملخص الطلب
    """
    
    def get(self, request, order_id):
        """جلب ملخص شامل للطلب"""
        try:
            order = get_object_or_404(PrintingOrder, pk=order_id, is_active=True)
            
            # التحقق من الصلاحية (IDOR)
            if not self.has_order_permission(request, order):
                return JsonResponse({
                    'success': False,
                    'error': _('غير مصرح لك بإجراء هذه العملية على هذا الطلب'),
                    'error_code': 'FORBIDDEN'
                }, status=403)

            can_view_costs = (
                request.user.is_superuser or
                getattr(request.user, 'is_admin', False) or
                request.user.has_perm('printing_pricing.view_cost_breakdown')
            )
            
            # معلومات أساسية مع تأمين العملاء النقديين (Null Customer Guard)
            customer_dict = {
                'id': order.customer.id if order.customer else None,
                'name': order.customer.name if order.customer else (order.customer_name or _('عميل نقدي')),
                'company': getattr(order.customer, 'company_name', '') if order.customer else ''
            }
            order_info = {
                'id': order.id,
                'order_number': order.order_number,
                'title': order.title,
                'customer': customer_dict,
                'status': order.status,
                'order_type': order.order_type,
                'quantity': order.quantity,
                'created_at': order.created_at.isoformat(),
                'updated_at': order.updated_at.isoformat()
            }
            if can_view_costs:
                order_info['estimated_cost'] = float(order.estimated_cost or 0)
            
            # المواد والخدمات
            materials = []
            for material in order.materials.filter(is_active=True):
                mat_dict = {
                    'id': material.id,
                    'type': material.material_type,
                    'name': material.material_name,
                    'quantity': float(material.quantity),
                    'unit': material.unit,
                }
                if can_view_costs:
                    mat_dict['unit_cost'] = float(material.unit_cost)
                    mat_dict['total_cost'] = float(material.total_cost)
                materials.append(mat_dict)
            
            services = []
            for service in order.services.filter(is_active=True):
                srv_dict = {
                    'id': service.id,
                    'category': service.service_category,
                    'name': service.service_name,
                    'quantity': float(service.quantity),
                    'unit': service.unit,
                    'is_optional': service.is_optional
                }
                if can_view_costs:
                    srv_dict['unit_price'] = float(service.unit_price)
                if can_view_costs:
                    srv_dict['total_cost'] = float(service.total_cost)
                services.append(srv_dict)
            
            # الحسابات الحالية
            calculations = {}
            if can_view_costs:
                for calc in order.calculations.filter(is_current=True):
                    calculations[calc.calculation_type] = {
                        'base_cost': float(calc.base_cost),
                        'additional_costs': float(calc.additional_costs),
                        'total_cost': float(calc.total_cost),
                        'calculation_date': calc.calculation_date.isoformat()
                    }
            
            # ملخص التكاليف
            try:
                summary = order.summary
                if can_view_costs:
                    cost_summary = {
                        'material_cost': float(summary.material_cost),
                        'printing_cost': float(summary.printing_cost),
                        'finishing_cost': float(summary.finishing_cost),
                        'design_cost': float(summary.design_cost),
                        'subtotal': float(summary.subtotal),
                        'total_cost': float(summary.total_cost),
                        'profit_margin': float(summary.profit_margin_percentage),
                        'profit_amount': float(summary.net_profit),
                        'final_price': float(summary.final_price)
                    }
                else:
                    cost_summary = {
                        'subtotal': float(summary.final_price),
                        'final_price': float(summary.final_price)
                    }
            except OrderSummary.DoesNotExist:
                cost_summary = None
            
            return JsonResponse({
                'success': True,
                'order_info': order_info,
                'materials': materials,
                'services': services,
                'calculations': calculations,
                'cost_summary': cost_summary,
                'totals': {
                    'materials_count': len(materials),
                    'services_count': len(services),
                    'calculations_count': len(calculations)
                }
            })
            
        except Exception as e:
            return self.handle_exception(e, "OrderSummaryAPIView.get")


class GetCustomersAPIView(BaseAPIView):
    """
    API لجلب قائمة العملاء للـ Select2
    """
    
    def get(self, request):
        try:
            from customer.models import Customer
            
            # الحصول على معامل البحث
            search = request.GET.get('search', '').strip()
            page = int(request.GET.get('page', 1))
            page_size = 20  # عدد النتائج في كل صفحة
            
            # بناء الاستعلام
            queryset = Customer.objects.filter(is_active=True)
            
            if search:
                queryset = queryset.filter(
                    models.Q(name__icontains=search) |
                    models.Q(company_name__icontains=search) |
                    models.Q(code__icontains=search)
                ).distinct()
            
            # ترقيم الصفحات
            total_count = queryset.count()
            start = (page - 1) * page_size
            end = start + page_size
            customers = queryset[start:end]
            
            # تحويل البيانات لصيغة Select2
            results = []
            for customer in customers:
                # بناء النص المعروض بطريقة واضحة ومنظمة
                display_parts = []
                
                # إضافة الكود إذا وُجد
                if customer.code:
                    display_parts.append(f"[{customer.code}]")
                
                # إضافة اسم العميل
                display_parts.append(customer.name)
                
                # إضافة اسم الشركة إذا وُجد ومختلف عن اسم العميل
                if customer.company_name and customer.company_name != customer.name:
                    display_parts.append(f"- {customer.company_name}")
                
                # دمج الأجزاء
                display_name = " ".join(display_parts)
                
                results.append({
                    'id': customer.id,
                    'text': display_name,
                    'name': customer.name,
                    'company_name': customer.company_name or '',
                    'code': customer.code,
                    'phone': customer.phone_primary or customer.phone or '',
                    'email': customer.email or ''
                })
            
            return JsonResponse({
                'success': True,
                'results': results,
                'pagination': {
                    'more': end < total_count,
                    'total_count': total_count,
                    'page': page,
                    'page_size': page_size
                }
            })
            
        except Exception as e:
            return self.handle_exception(e, "GetCustomersAPIView.get")


class GetProductTypesAPIView(BaseAPIView):
    """
    API لجلب أنواع المنتجات
    """
    
    def get(self, request):
        try:
            from printing_pricing.models import ProductType
            
            # جلب أنواع المنتجات النشطة
            product_types = ProductType.objects.filter(is_active=True).order_by('name')
            
            results = []
            for product_type in product_types:
                results.append({
                    'id': product_type.id,
                    'text': product_type.name,
                    'name': product_type.name,
                    'description': product_type.description or '',
                    'is_default': product_type.is_default
                })
            
            return JsonResponse({
                'success': True,
                'results': results,
                'total_count': len(results)
            })
            
        except Exception as e:
            return self.handle_exception(e, "GetProductTypesAPIView.get")


class GetProductSizesAPIView(BaseAPIView):
    """
    API لجلب أحجام المنتجات
    """
    
    def get(self, request):
        try:
            from printing_pricing.models import ProductSize
            
            # جلب أحجام المنتجات النشطة
            product_sizes = ProductSize.objects.filter(is_active=True).order_by('name')
            
            results = []
            for product_size in product_sizes:
                # تنسيق الأبعاد
                dimensions = f"{product_size.width} × {product_size.height} سم"
                display_text = f"{product_size.name} ({dimensions})"
                
                results.append({
                    'id': product_size.id,
                    'text': display_text,
                    'name': product_size.name,
                    'width': float(product_size.width),
                    'height': float(product_size.height),
                    'dimensions': dimensions,
                    'description': product_size.description or '',
                    'is_default': product_size.is_default
                })
            
            return JsonResponse({
                'success': True,
                'results': results,
                'total_count': len(results)
            })
            
        except Exception as e:
            return self.handle_exception(e, "GetProductSizesAPIView.get")



class GetPressesAPIView(BaseAPIView):
    """
    API لجلب الماكينات المتاحة لدى المطبعة — يستخدم SupplierService
    """
    
    def get(self, request):
        try:
            supplier_id = request.GET.get('supplier_id')
            order_type  = request.GET.get('order_type', '')

            if not supplier_id:
                return JsonResponse({'success': False, 'error': _('معرف المطبعة مطلوب'), 'missing_params': ['supplier_id']}, status=400)

            try:
                supplier = Supplier.objects.get(id=supplier_id, is_active=True)
            except Supplier.DoesNotExist:
                return JsonResponse({'success': False, 'error': _('المطبعة غير موجودة أو غير نشطة')}, status=404)

            if not HAS_SUPPLIER_SERVICES:
                return JsonResponse({'success': True, 'presses': [], 'supplier_info': {'id': supplier.id, 'name': supplier.name}, 'total_count': 0})

            from supplier.services.supplier_service import SupplierService as SvcClass

            if order_type == 'offset':
                codes = ['offset_printing']
            elif order_type == 'digital':
                codes = ['digital_printing']
            elif order_type == 'ctp':
                codes = ['ctp_plates']
            else:
                codes = ['offset_printing', 'digital_printing']

            presses = []
            for code in codes:
                for svc in SvcClass.get_supplier_services(supplier_id, code):
                    if code == 'offset_printing':
                        svc_type = 'offset'
                    elif code == 'digital_printing':
                        svc_type = 'digital'
                    else:
                        svc_type = 'ctp'
                    price = float(svc.get_price_for_quantity(1) or svc.base_price)
                    attrs = svc.attributes or {}
                    
                    # استخراج مقاس الماكينة ومقاس السلندر / الزنك
                    sheet_size = None
                    if getattr(svc, 'dimension', None) and svc.dimension:
                        w = int(svc.dimension.width) if svc.dimension.width == int(svc.dimension.width) else float(svc.dimension.width)
                        h = int(svc.dimension.height) if svc.dimension.height == int(svc.dimension.height) else float(svc.dimension.height)
                        sheet_size = f"{w}x{h}"
                    elif getattr(svc, 'plate_size', None) and svc.plate_size:
                        w = int(svc.plate_size.width) if svc.plate_size.width == int(svc.plate_size.width) else float(svc.plate_size.width)
                        h = int(svc.plate_size.height) if svc.plate_size.height == int(svc.plate_size.height) else float(svc.plate_size.height)
                        sheet_size = f"{w}x{h}"
                    
                    def _normalize_bed(val, name):
                        combined = f"{val or ''} {name or ''}".lower()
                        if any(k in combined for k in ['100', '102', '103', '79x103', 'فرخ كامل']):
                            return '70x100'
                        if any(k in combined for k in ['70', '74', '60.5x74.5', 'نصف فرخ', 'نص فرخ']):
                            return '50x70'
                        if any(k in combined for k in ['50', '52', '35', '45.9x52.5', 'ربع فرخ']):
                            return '35x50'
                        return '50x70'

                    std_bed_size = _normalize_bed(sheet_size, svc.name)
                    if not sheet_size:
                        sheet_size = std_bed_size

                    max_colors = int(attrs.get('max_colors') or (4 if '4' in svc.name else 2))
                    setup_cost = float(svc.setup_cost) if svc.setup_cost else 0.0
                    price_bw = float(attrs.get('price_per_page_bw') or (0.0 if svc_type == 'digital' else 0.0))
                    price_color = float(attrs.get('price_per_page_color') or (price if price > 0 else 0.0))

                    price_date_str = svc.price_updated_at.strftime('%Y-%m-%d') if getattr(svc, 'price_updated_at', None) else (svc.updated_at.strftime('%Y-%m-%d') if getattr(svc, 'updated_at', None) else '')
                    valid_until_str = svc.price_valid_until.strftime('%Y-%m-%d') if getattr(svc, 'price_valid_until', None) else None

                    presses.append({
                        'id':                   f'{svc_type}_{svc.id}',
                        'name':                 svc.name,
                        'type':                 svc_type,
                        'bed_size':             sheet_size,
                        'standard_bed_size':    std_bed_size,
                        'sheet_size':           sheet_size,
                        'max_colors':           max_colors,
                        'price_per_1000':       price,
                        'set_price':            float(svc.set_price) if getattr(svc, 'set_price', None) else 0.0,
                        'set_included_tirages': int(svc.set_included_tirages) if getattr(svc, 'set_included_tirages', None) else 1,
                        'setup_cost':           setup_cost,
                        'price_per_page_bw':    price_bw,
                        'price_per_page_color': price_color,
                        'attributes':           attrs,
                        'service_id':           svc.id,
                        'price_updated_at':     price_date_str,
                        'price_age_days':       getattr(svc, 'price_age_days', 0),
                        'price_staleness_status': getattr(svc, 'price_staleness_status', 'fresh'),
                        'price_valid_until':    valid_until_str,
                    })

            return JsonResponse({
                'success': True, 
                'presses': presses,
                'supplier_info': {'id': supplier.id, 'name': supplier.name}, 
                'total_count': len(presses)
            })
        except Exception as e:
            return self.handle_exception(e, "GetPressesAPIView.get")



# ==================== APIs الورق ====================

class GetPaperTypesAPIView(BaseAPIView):
    """
    API لجلب أنواع الورق — يدعم الفلترة حسب مورد الورق (supplier_id) مع إرجاع معرفات نموذج PaperType الحقيقية
    """
    
    def get(self, request):
        try:
            supplier_id = request.GET.get('supplier_id')
            only_available = request.GET.get('only_available') or request.GET.get('available_only')
            
            from .order_views import get_active_paper_types
            available_types_qs = get_active_paper_types(supplier_id=supplier_id if supplier_id else None)
            available_ids = set(available_types_qs.values_list('id', flat=True))

            supplier_paper_type_names = set()
            if supplier_id and HAS_SUPPLIER_SERVICES:
                for svc in SupplierServiceModel.objects.filter(
                    service_type__code='paper', supplier_id=supplier_id, is_active=True
                ):
                    if svc.paper_type_ref_id:
                        available_ids.add(svc.paper_type_ref_id)
                    if isinstance(svc.attributes, dict):
                        pt = svc.attributes.get('paper_type')
                        if pt:
                            supplier_paper_type_names.add(str(pt).strip())

            # إذا طُلبت الخامات المتاحة فقط يتم قصر القائمة عليها
            if only_available in ['1', 'true', 'True']:
                target_types = available_types_qs
            else:
                target_types = PaperType.objects.filter(is_active=True).order_by('sort_order', 'name')

            types_data = []
            for pt in target_types:
                # التحقق من توفر هذا النوع لدى المورد المختار
                is_available = True
                if supplier_id:
                    is_available = (pt.id in available_ids) or any(
                        s_name.lower() in pt.name.lower() or pt.name.lower() in s_name.lower()
                        for s_name in supplier_paper_type_names
                    )

                types_data.append({
                    'id': pt.id,
                    'name': pt.name,
                    'description': pt.description or f'نوع ورق {pt.name}',
                    'override_sheets_per_pack': pt.override_sheets_per_pack or '',
                    'is_default': pt.is_default,
                    'is_available_with_supplier': is_available,
                })

            # ترتيب القائمة بحيث تظهر الخامات المتوفرة لدى المورد في البداية
            if supplier_id and not (only_available in ['1', 'true', 'True']):
                types_data.sort(key=lambda x: (not x['is_available_with_supplier'], x['name']))

            return JsonResponse({
                'success': True,
                'paper_types': types_data,
                'total_count': len(types_data),
                'supplier_id': supplier_id
            })
        except Exception as e:
            return self.handle_exception(e, "GetPaperTypesAPIView.get")


class GetPaperSuppliersAPIView(BaseAPIView):
    """
    API لجلب موردي الورق — يدعم الفلترة حسب نوع الورق المختار وترشيح الموردين الذين يوفرونه
    """
    
    def get(self, request):
        try:
            paper_type_id = request.GET.get('paper_type_id')
            only_available = request.GET.get('only_available') or request.GET.get('available_only')

            from .order_views import get_active_paper_suppliers
            # إذا حُدد نوع ورق، يتم جلب الموردين الذين يوفرون هذه الخامة حصراً
            paper_suppliers = get_active_paper_suppliers(paper_type_id=paper_type_id if paper_type_id else None)
            
            if not paper_suppliers and not paper_type_id:
                paper_suppliers = Supplier.objects.filter(
                    is_active=True,
                    services__service_type__code='paper',
                    services__is_active=True
                ).distinct().order_by('-is_preferred', 'name')
                
                if not paper_suppliers.exists():
                    paper_suppliers = Supplier.objects.filter(
                        is_active=True,
                        is_pricing_supplier=True,
                        provided_services__code='paper'
                    ).distinct().order_by('-is_preferred', 'name')
                if not paper_suppliers.exists():
                    paper_suppliers = Supplier.objects.filter(
                        is_active=True,
                        is_pricing_supplier=True
                    ).distinct().order_by('-is_preferred', 'name')
                if not paper_suppliers.exists():
                    paper_suppliers = Supplier.objects.filter(is_active=True).order_by('-is_preferred', 'name')

            paper_type_name = ''
            if paper_type_id:
                try:
                    pt_obj = PaperType.objects.filter(id=int(paper_type_id)).first()
                    if pt_obj:
                        paper_type_name = pt_obj.name
                except (ValueError, TypeError):
                    paper_type_name = str(paper_type_id)

            suppliers_data = []
            for s in paper_suppliers:
                is_available = True
                if paper_type_name and HAS_SUPPLIER_SERVICES:
                    matched = SupplierServiceModel.objects.filter(
                        service_type__code='paper',
                        supplier_id=s.id,
                        is_active=True
                    )
                    has_type = False
                    for svc in matched:
                        if paper_type_id and str(paper_type_id).isdigit() and getattr(svc, 'paper_type_ref_id', None) == int(paper_type_id):
                            has_type = True
                            break
                        pt = getattr(svc, 'paper_type_ref', None) or (svc.attributes.get('paper_type') if isinstance(svc.attributes, dict) else None)
                        if pt and (paper_type_name.lower() in str(pt).lower() or str(pt).lower() in paper_type_name.lower()):
                            has_type = True
                            break
                        if paper_type_name.lower() in svc.name.lower():
                            has_type = True
                            break
                    is_available = has_type

                # إذا تم اختيار نوع ورق، لا تُرجع سوى الموردين الذين يوفرون هذه الخامة حصراً
                if paper_type_id and not is_available:
                    continue

                suppliers_data.append({
                    'id': s.id,
                    'name': s.name,
                    'contact_info': getattr(s, 'contact_person', '') or '',
                    'phone': getattr(s, 'phone', '') or '',
                    'email': getattr(s, 'email', '') or '',
                    'is_preferred': getattr(s, 'is_preferred', False),
                    'is_available_for_paper': is_available,
                })

            suppliers_data.sort(key=lambda x: (not x.get('is_preferred', False), x['name']))

            return JsonResponse({
                'success': True,
                'suppliers': suppliers_data,
                'total_count': len(suppliers_data),
                'paper_type': paper_type_name
            })
        except Exception as e:
            return self.handle_exception(e, "GetPaperSuppliersAPIView.get")


class GetPaperWeightsAPIView(BaseAPIView):
    """
    API لجلب أوزان الورق — فلترة شلالية بناءً على المورد ونوع الورق ومقاس الفرخ
    """
    
    def get(self, request):
        try:
            paper_type_id = request.GET.get('paper_type_id')
            supplier_id   = request.GET.get('supplier_id')
            sheet_size    = request.GET.get('sheet_size')

            all_weights = PaperWeight.objects.filter(is_active=True).order_by('gsm')

            def _format_weight_display(w):
                if w.name and "جم" not in w.name and "جرام" not in w.name and w.name != str(w.gsm):
                    return f"{w.gsm} جم ({w.name})"
                return f"{w.gsm} جم"

            if not paper_type_id and not supplier_id:
                weights_data = [{
                    'id': w.id,
                    'value': str(w.gsm),
                    'gsm': w.gsm,
                    'name': w.name,
                    'display_name': _format_weight_display(w),
                    'sheets_per_pack': w.sheets_per_pack,
                    'is_default': w.is_default,
                } for w in all_weights]
                return JsonResponse({'success': True, 'weights': weights_data, 'total_count': len(weights_data)})

            paper_type_name = ''
            if paper_type_id:
                try:
                    pt_obj = PaperType.objects.filter(id=int(paper_type_id)).first()
                    if pt_obj:
                        paper_type_name = pt_obj.name
                except (ValueError, TypeError):
                    paper_type_name = str(paper_type_id)

            available_gsms = set()
            if HAS_SUPPLIER_SERVICES and supplier_id:
                qs = SupplierServiceModel.objects.filter(
                    service_type__code='paper', supplier_id=supplier_id, is_active=True
                )
                for svc in qs:
                    attrs = svc.attributes if isinstance(svc.attributes, dict) else {}
                    pt = str(attrs.get('paper_type', ''))
                    if paper_type_name and not (paper_type_name.lower() in pt.lower() or pt.lower() in paper_type_name.lower()):
                        continue
                    if sheet_size:
                        svc_sheet = str(attrs.get('sheet_size', ''))
                        if sheet_size not in svc_sheet and svc_sheet not in sheet_size:
                            import re
                            req_dims = set(re.findall(r'\d+', sheet_size))
                            svc_dims = set(re.findall(r'\d+', svc_sheet))
                            if req_dims and svc_dims and not (req_dims & svc_dims):
                                continue
                    gsm_val = attrs.get('gsm')
                    if gsm_val:
                        try:
                            available_gsms.add(int(gsm_val))
                        except (ValueError, TypeError):
                            pass

            if available_gsms:
                filtered_weights = all_weights.filter(gsm__in=available_gsms)
                if not filtered_weights.exists():
                    filtered_weights = all_weights
            else:
                filtered_weights = all_weights

            weights_data = [{
                'id': w.id,
                'value': str(w.gsm),
                'gsm': w.gsm,
                'name': w.name,
                'display_name': _format_weight_display(w),
                'sheets_per_pack': w.sheets_per_pack,
                'is_default': w.is_default,
                'is_available_with_supplier': w.gsm in available_gsms if available_gsms else True
            } for w in filtered_weights]

            return JsonResponse({
                'success': True,
                'weights': weights_data,
                'total_count': len(weights_data)
            })
        except Exception as e:
            return self.handle_exception(e, "GetPaperWeightsAPIView.get")


class GetPaperSheetTypesAPIView(BaseAPIView):
    """
    API لجلب مقاسات الفرخ — مخصصة حصراً حسب المورد ونوع الورق المحددين
    """
    
    def get(self, request):
        try:
            supplier_id   = request.GET.get('supplier_id')
            paper_type_id = request.GET.get('paper_type_id')
            paper_source  = request.GET.get('paper_source')

            all_sizes = PaperSize.objects.filter(is_active=True).order_by('name')

            # لو مصدر الورق من المخزن أو توريد عميل، نرجع المقاسات القياسية فوراً
            if paper_source in ['warehouse', 'customer_supplied']:
                sheet_types_data = [{
                    'id': ps.id,
                    'sheet_type': ps.name,
                    'display_name': f"{ps.name} ({float(ps.width):.0f}×{float(ps.height):.0f} سم)",
                    'sheet_size': ps.name,
                    'width': float(ps.width),
                    'height': float(ps.height),
                } for ps in all_sizes]
                return JsonResponse({'success': True, 'sheet_types': sheet_types_data, 'total_count': len(sheet_types_data)})

            # شرط ملء المورد ونوع الورق معاً
            if not supplier_id or not paper_type_id:
                return JsonResponse({
                    'success': True,
                    'requires_supplier_and_paper': True,
                    'sheet_types': [],
                    'total_count': 0,
                    'message': 'يرجى اختيار نوع الورق ومورد الورق أولاً'
                })

            paper_type_name = ''
            try:
                pt_obj = PaperType.objects.filter(id=int(paper_type_id)).first()
                if pt_obj:
                    paper_type_name = pt_obj.name
            except (ValueError, TypeError):
                paper_type_name = str(paper_type_id)

            available_sheet_names = set()
            if HAS_SUPPLIER_SERVICES:
                qs = SupplierServiceModel.objects.filter(
                    service_type__code='paper', supplier_id=supplier_id, is_active=True
                )
                for svc in qs:
                    attrs = svc.attributes if isinstance(svc.attributes, dict) else {}
                    pt = str(attrs.get('paper_type', ''))
                    if paper_type_name and not (paper_type_name.lower() in pt.lower() or pt.lower() in paper_type_name.lower()):
                        continue
                    s_size = attrs.get('sheet_size')
                    if s_size:
                        available_sheet_names.add(str(s_size).strip())

            sheet_types_data = []
            if available_sheet_names:
                for s_name in sorted(available_sheet_names):
                    matched_size = all_sizes.filter(name__iexact=s_name.strip()).first()
                    if not matched_size:
                        matched_size = all_sizes.filter(name__icontains=s_name.strip()).first()
                    if not matched_size:
                        import re
                        dims = re.findall(r'\d+', s_name)
                        if len(dims) >= 2:
                            d1, d2 = float(dims[0]), float(dims[1])
                            matched_size = all_sizes.filter(
                                models.Q(width=d1, height=d2) | models.Q(width=d2, height=d1)
                            ).first()

                    if matched_size:
                        w = float(matched_size.width)
                        h = float(matched_size.height)
                        disp_name = matched_size.name
                    else:
                        if 'طبع' in s_name or '85' in s_name or '60' in s_name:
                            w, h = 60.0, 85.0
                        elif 'جاير' in s_name or '66' in s_name or '88' in s_name:
                            w, h = 66.0, 88.0
                        else:
                            w, h = 70.0, 100.0
                        disp_name = s_name

                    sheet_types_data.append({
                        'id': matched_size.id if matched_size else s_name,
                        'sheet_type': s_name,
                        'display_name': f"{disp_name} ({w:.0f}×{h:.0f} سم)",
                        'sheet_size': s_name,
                        'width': w,
                        'height': h,
                    })

            # Fallback لو المورد مسجل بدون مقاسات تفصيلية
            if not sheet_types_data:
                sheet_types_data = [{
                    'id': ps.id,
                    'sheet_type': ps.name,
                    'display_name': f"{ps.name} ({float(ps.width):.0f}×{float(ps.height):.0f} سم)",
                    'sheet_size': ps.name,
                    'width': float(ps.width),
                    'height': float(ps.height),
                } for ps in all_sizes]

            return JsonResponse({
                'success': True,
                'sheet_types': sheet_types_data,
                'total_count': len(sheet_types_data)
            })
        except Exception as e:
            return self.handle_exception(e, "GetPaperSheetTypesAPIView.get")



class GetPaperOriginsAPIView(BaseAPIView):
    """
    API لجلب بلاد المنشأ المتاحة فقط بناءً على كافة متغيرات الورق
    (المورد، نوع الورق، مقاس الفرخ، الجراماج)
    """
    
    def get(self, request):
        try:
            supplier_id   = request.GET.get('supplier_id')
            paper_type_id = request.GET.get('paper_type_id')
            sheet_size    = request.GET.get('sheet_size') or request.GET.get('sheet_type')
            weight        = request.GET.get('weight') or request.GET.get('gsm')
            paper_source  = request.GET.get('paper_source')

            all_origins = PaperOrigin.objects.filter(is_active=True).order_by('sort_order', 'name')
            origins_by_name = {o.name.strip().lower(): o for o in all_origins}

            # 1. إذا كان مصدر الورق من المخزن أو توريد عميل، أو لم يتم إدخال أي متغيرات (التهيئة المبدئية)
            if paper_source in ['warehouse', 'customer_supplied'] or (not supplier_id and not paper_type_id and not sheet_size and not weight):
                origins_data = [{
                    'id': o.id,
                    'name': o.name,
                    'display_name': o.name,
                    'code': o.code or '',
                    'value': o.name,
                } for o in all_origins]
                return JsonResponse({
                    'success': True,
                    'origins': origins_data,
                    'total_count': len(origins_data)
                })

            if not HAS_SUPPLIER_SERVICES:
                origins_data = [{
                    'id': o.id,
                    'name': o.name,
                    'display_name': o.name,
                    'code': o.code or '',
                    'value': o.name,
                } for o in all_origins]
                return JsonResponse({'success': True, 'origins': origins_data, 'total_count': len(origins_data)})

            # استنتاج اسم نوع الورق إن وجد
            paper_type_name = ''
            if paper_type_id:
                try:
                    pt_obj = PaperType.objects.filter(id=int(paper_type_id)).first()
                    if pt_obj:
                        paper_type_name = pt_obj.name
                except (ValueError, TypeError):
                    paper_type_name = str(paper_type_id)

            qs = SupplierServiceModel.objects.filter(
                service_type__code='paper', is_active=True
            ).select_related('paper_origin', 'paper_type_ref', 'paper_size', 'paper_weight')

            if supplier_id:
                qs = qs.filter(supplier_id=supplier_id)

            available_origins_dict = {}
            has_null_origin_service = False

            for svc in qs:
                attrs = svc.attributes if isinstance(svc.attributes, dict) else {}

                # 1. مطابقة نوع الورق
                if paper_type_id or paper_type_name:
                    is_type_match = False
                    if paper_type_id and str(paper_type_id).isdigit() and getattr(svc, 'paper_type_ref_id', None) == int(paper_type_id):
                        is_type_match = True
                    elif paper_type_name:
                        pt_attr = str(attrs.get('paper_type', ''))
                        svc_title = svc.name or ''
                        p_lower = paper_type_name.lower()
                        if (p_lower in pt_attr.lower() or pt_attr.lower() in p_lower or p_lower in svc_title.lower()):
                            is_type_match = True
                    if not is_type_match:
                        continue

                # 2. مطابقة مقاس الفرخ
                if sheet_size:
                    svc_sheet = str(attrs.get('sheet_size', ''))
                    if not svc_sheet and getattr(svc, 'paper_size', None):
                        w_p = int(svc.paper_size.width) if svc.paper_size.width == int(svc.paper_size.width) else float(svc.paper_size.width)
                        h_p = int(svc.paper_size.height) if svc.paper_size.height == int(svc.paper_size.height) else float(svc.paper_size.height)
                        svc_sheet = f"{w_p}x{h_p}"
                    if sheet_size not in svc_sheet and svc_sheet not in sheet_size:
                        import re
                        req_dims = set(re.findall(r'\d+', sheet_size))
                        svc_dims = set(re.findall(r'\d+', svc_sheet))
                        if req_dims and svc_dims and not (req_dims & svc_dims):
                            continue

                # 3. مطابقة الجراماج / الوزن
                if weight:
                    svc_gsm = None
                    if getattr(svc, 'paper_weight', None) and svc.paper_weight.gsm:
                        svc_gsm = str(svc.paper_weight.gsm)
                    elif getattr(svc, 'gsm', None):
                        svc_gsm = str(svc.gsm)
                    elif 'gsm' in attrs:
                        svc_gsm = str(attrs.get('gsm', ''))

                    if svc_gsm and str(svc_gsm).strip() != str(weight).strip():
                        continue

                # 4. استخراج المنشأ
                origin_obj = getattr(svc, 'paper_origin', None)
                origin_name = ''
                origin_code = ''
                origin_id = None

                if origin_obj:
                    origin_name = origin_obj.name.strip()
                    origin_code = origin_obj.code or ''
                    origin_id = origin_obj.id
                elif attrs.get('origin'):
                    raw_origin = str(attrs.get('origin')).strip()
                    matched_po = origins_by_name.get(raw_origin.lower())
                    if matched_po:
                        origin_name = matched_po.name
                        origin_code = matched_po.code or ''
                        origin_id = matched_po.id
                    else:
                        origin_name = raw_origin
                else:
                    has_null_origin_service = True

                if origin_name:
                    key = origin_name.lower()
                    if key not in available_origins_dict:
                        available_origins_dict[key] = {
                            'id': origin_id,
                            'name': origin_name,
                            'display_name': origin_name,
                            'code': origin_code,
                            'value': origin_name,
                        }

            origins_data = sorted(list(available_origins_dict.values()), key=lambda x: x['name'])

            # إذا توفرت خامة مطابقة للمورد لكن بدون منشأ محدد في الداتابيز
            if has_null_origin_service and not origins_data:
                origins_data.append({
                    'id': '',
                    'name': 'قياسي / غير محدد',
                    'display_name': 'قياسي / غير محدد',
                    'code': '',
                    'value': '',
                })

            return JsonResponse({
                'success': True,
                'origins': origins_data,
                'total_count': len(origins_data),
            })
        except Exception as e:
            return self.handle_exception(e, "GetPaperOriginsAPIView.get")


class GetPaperPriceAPIView(BaseAPIView):
    """
    API لجلب سعر الورق — يستخدم SupplierService.attributes مع مطابقة الأبعاد والمنشأ والعملة
    """
    
    def get(self, request):
        try:
            paper_type_id = request.GET.get('paper_type_id')
            supplier_id   = request.GET.get('supplier_id')
            sheet_type    = request.GET.get('sheet_type') or request.GET.get('sheet_size')
            weight        = request.GET.get('weight')
            origin        = request.GET.get('origin')

            missing = []
            if not paper_type_id: missing.append('paper_type_id')
            if not supplier_id: missing.append('supplier_id')
            if not sheet_type: missing.append('sheet_size')
            if not weight: missing.append('weight')
            if missing:
                return JsonResponse({'success': False, 'error': 'معاملات مطلوبة مفقودة',
                                     'missing_params': missing}, status=400)

            paper_type_name = ''
            pt_obj = None
            try:
                pt_obj = PaperType.objects.filter(id=int(paper_type_id)).first()
                if pt_obj:
                    paper_type_name = pt_obj.name
            except (ValueError, TypeError):
                paper_type_name = str(paper_type_id)

            if HAS_SUPPLIER_SERVICES:
                if not paper_type_name and paper_type_id:
                    # محاولة استخراج الاسم مباشرة من خدمات المورد بالمعرف
                    svc_by_id = SupplierServiceModel.objects.filter(id=paper_type_id).first()
                    if svc_by_id:
                        paper_type_name = svc_by_id.name

                # البحث عن الخدمة المطابقة في خامات المورد
                matched = None
                for svc in SupplierServiceModel.objects.filter(
                    service_type__code='paper', supplier_id=supplier_id, is_active=True
                ):
                    attrs = svc.attributes if isinstance(svc.attributes, dict) else {}
                    pt = str(attrs.get('paper_type', ''))
                    # مطابقة نوع الورق بالمعرف العلائقي أو الاسم
                    is_type_match = False
                    if paper_type_id and str(paper_type_id).isdigit() and getattr(svc, 'paper_type_ref_id', None) == int(paper_type_id):
                        is_type_match = True
                    elif paper_type_name:
                        p_lower = paper_type_name.lower()
                        if (p_lower in pt.lower() or pt.lower() in p_lower or p_lower in svc.name.lower()):
                            is_type_match = True
                    if not is_type_match:
                        continue

                    if sheet_type:
                        svc_sheet = str(attrs.get('sheet_size', ''))
                        if not svc_sheet and getattr(svc, 'paper_size', None):
                            w_p = int(svc.paper_size.width) if svc.paper_size.width == int(svc.paper_size.width) else float(svc.paper_size.width)
                            h_p = int(svc.paper_size.height) if svc.paper_size.height == int(svc.paper_size.height) else float(svc.paper_size.height)
                            svc_sheet = f"{w_p}x{h_p}"
                        if sheet_type not in svc_sheet and svc_sheet not in sheet_type:
                            import re
                            req_dims = set(re.findall(r'\d+', sheet_type))
                            svc_dims = set(re.findall(r'\d+', svc_sheet))
                            if req_dims and svc_dims and not (req_dims & svc_dims):
                                continue
                    if weight and str(attrs.get('gsm', '')) != str(weight):
                        continue
                    if origin and str(origin).strip() and str(origin).strip() not in ['قياسي / عام', 'قياسي / غير محدد', 'عام / غير محدد']:
                        origin_name = getattr(svc.paper_origin, 'name', None) if getattr(svc, 'paper_origin', None) else (attrs.get('origin') if isinstance(attrs, dict) else '')
                        if origin_name and str(origin_name).strip() != str(origin).strip():
                            continue
                    matched = svc
                    break

                if matched:
                    # حساب سعر الفرخ الفعلي بالمعادلة الصناعية (سواء كان التسعير بالفرخ، الرزمة، أو الطن)
                    width_val, height_val = None, None
                    if sheet_type:
                        import re
                        dims = re.findall(r'\d+', str(sheet_type))
                        if len(dims) >= 2:
                            width_val, height_val = float(dims[0]), float(dims[1])

                    sheet_price = float(matched.get_effective_sheet_price(
                        width_cm=width_val,
                        height_cm=height_val,
                        gsm=weight
                    ))
                    detected_origin = matched.paper_origin.name if getattr(matched, 'paper_origin', None) else (matched.attributes.get('origin', '') if isinstance(matched.attributes, dict) else '')
                    eff_curr = matched.effective_currency
                    curr_code = eff_curr.code if eff_curr else "EGP"
                    curr_symbol = eff_curr.symbol if eff_curr else "ج.م"

                    price_date_str = matched.price_updated_at.strftime('%Y-%m-%d') if matched.price_updated_at else (matched.updated_at.strftime('%Y-%m-%d') if matched.updated_at else '')
                    valid_until_str = matched.price_valid_until.strftime('%Y-%m-%d') if matched.price_valid_until else None

                    return JsonResponse({
                        'success':                True,
                        'price':                  sheet_price,
                        'unit_price':             sheet_price,
                        'price_per_sheet':        sheet_price,
                        'pricing_formula':        matched.pricing_formula,
                        'origin':                 detected_origin or origin or '',
                        'currency':               curr_code,
                        'currency_code':          curr_code,
                        'currency_symbol':        curr_symbol,
                        'service_id':             matched.id,
                        'price_updated_at':       price_date_str,
                        'price_age_days':         matched.price_age_days,
                        'price_staleness_status': matched.price_staleness_status,
                        'price_valid_until':      valid_until_str,
                        'service_info':           {
                            'id':                     matched.id,
                            'supplier_name':          matched.supplier.name,
                            'paper_type_name':        paper_type_name or matched.name,
                            'sheet_size':             sheet_type,
                            'weight_gsm':             weight,
                            'origin_name':            detected_origin or origin or '',
                            'attributes':             matched.attributes,
                            'price_updated_at':       price_date_str,
                            'price_age_days':         matched.price_age_days,
                            'price_staleness_status': matched.price_staleness_status,
                            'price_valid_until':      valid_until_str,
                        }
                    })

                return JsonResponse({'success': False, 'error': 'لا توجد خدمة ورق متاحة للمعايير المحددة',
                                     'suggestion': 'أضف خدمة ورق للمورد من صفحة تفاصيل المورد'}, status=404)


            return JsonResponse({'success': False, 'error': 'لا توجد بيانات أسعار ورق متاحة حالياً',
                                 'suggestion': 'يرجى إضافة خدمات الورق للموردين أولاً'}, status=404)
        except Exception as e:
            return self.handle_exception(e, "GetPaperPriceAPIView.get")


class GetPieceSizesAPIView(BaseAPIView):
    """
    API لجلب مقاسات القطع النشطة مع فلترة ذكية
    """
    
    def get(self, request):
        """جلب مقاسات القطع المتاحة مع إمكانية الفلترة حسب مقاس الورق الأساسي"""
        
        try:
            # الحصول على المعاملات
            paper_sheet_type = request.GET.get('paper_sheet_type') or request.GET.get('sheet_size')
            sheet_size_id = request.GET.get('sheet_size_id') or request.GET.get('paper_size_id')
            
            # بناء الاستعلام الأساسي
            piece_sizes = PieceSize.objects.filter(is_active=True).select_related('paper_type')
            
            # فلترة حسب مقاس الورق الأساسي إذا تم تحديده
            if sheet_size_id:
                try:
                    paper_size = PaperSize.objects.get(id=sheet_size_id)
                    w = float(paper_size.width)
                    h = float(paper_size.height)
                    piece_sizes = piece_sizes.filter(
                        models.Q(paper_type_id=paper_size.id) |
                        models.Q(paper_type__width=w, paper_type__height=h) |
                        models.Q(paper_type__width=h, paper_type__height=w) |
                        models.Q(paper_type__isnull=True)
                    )
                except (PaperSize.DoesNotExist, ValueError):
                    pass
            elif paper_sheet_type:
                cleaned = str(paper_sheet_type).replace('×', 'x').strip()
                import re
                match = re.search(r'(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)', cleaned)
                if match:
                    dim1 = float(match.group(1))
                    dim2 = float(match.group(2))
                    w, h = min(dim1, dim2), max(dim1, dim2)
                    piece_sizes = piece_sizes.filter(
                        models.Q(paper_type__width=w, paper_type__height=h) |
                        models.Q(paper_type__width=h, paper_type__height=w) |
                        models.Q(paper_type__isnull=True)
                    )
                else:
                    piece_sizes = piece_sizes.filter(
                        models.Q(paper_type__name__icontains=paper_sheet_type) |
                        models.Q(paper_type__isnull=True)
                    )
            
            # ترتيب النتائج بحيث تتصدر المقاسات الافتراضية أولاً ثم الترتيب والقطع
            piece_sizes = piece_sizes.order_by('-is_default', 'sort_order', 'pieces_per_sheet', 'name')
            
            # تنسيق الأرقام
            def format_number(value):
                if value == int(value):
                    return str(int(value))
                else:
                    return str(float(value))
            
            seen_combos = set()
            piece_sizes_data = []
            for piece_size in piece_sizes:
                width_val = float(piece_size.width)
                height_val = float(piece_size.height)
                combo_key = (min(width_val, height_val), max(width_val, height_val), piece_size.pieces_per_sheet)
                if combo_key in seen_combos:
                    continue
                seen_combos.add(combo_key)

                width_formatted = format_number(piece_size.width)
                height_formatted = format_number(piece_size.height)
                cuts_text = f"{piece_size.pieces_per_sheet} شيت بالفرخ" if piece_size.pieces_per_sheet else f"{width_formatted}×{height_formatted} سم"
                
                piece_sizes_data.append({
                    'id': piece_size.id,
                    'name': piece_size.name,
                    'width': width_val,
                    'height': height_val,
                    'width_formatted': width_formatted,
                    'height_formatted': height_formatted,
                    'display_name': f"{piece_size.name} ({cuts_text})",
                    'paper_type': piece_size.get_paper_type_display(),
                    'paper_type_id': piece_size.paper_type.id if piece_size.paper_type else None,
                    'pieces_per_sheet': piece_size.pieces_per_sheet or 1,
                    'pieces_per_sheet_display': piece_size.get_pieces_per_sheet_display(),
                    'is_default': piece_size.is_default
                })

            # في حال لم توجد مقاسات مسجلة للفرخ، توليد التقسيمات الهندسية القياسية تلقائياً
            if not piece_sizes_data and (sheet_size_id or paper_sheet_type):
                ref_w, ref_h = 70.0, 100.0
                if sheet_size_id:
                    try:
                        p_size = PaperSize.objects.get(id=sheet_size_id)
                        ref_w, ref_h = float(p_size.width), float(p_size.height)
                    except Exception:
                        pass
                elif paper_sheet_type:
                    cleaned = str(paper_sheet_type).replace('×', 'x').strip()
                    import re
                    m = re.search(r'(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)', cleaned)
                    if m:
                        ref_w, ref_h = float(m.group(1)), float(m.group(2))

                sw, sh = min(ref_w, ref_h), max(ref_w, ref_h)
                standard_divisions = [
                    {'name': _('فرخ كامل 1/1'), 'cuts': 1, 'w': sw, 'h': sh},
                    {'name': _('نصف فرخ 1/2'), 'cuts': 2, 'w': sh / 2.0, 'h': sw},
                    {'name': _('ربع فرخ 1/4'), 'cuts': 4, 'w': sw / 2.0, 'h': sh / 2.0},
                    {'name': _('تمن فرخ 1/8'), 'cuts': 8, 'w': (sh / 2.0) / 2.0, 'h': sw / 2.0},
                ]
                for idx, div in enumerate(standard_divisions, start=99000):
                    w_fmt = format_number(div['w'])
                    h_fmt = format_number(div['h'])
                    cuts_txt = f"{div['cuts']} شيت بالفرخ"
                    piece_sizes_data.append({
                        'id': idx,
                        'name': div['name'],
                        'width': div['w'],
                        'height': div['h'],
                        'width_formatted': w_fmt,
                        'height_formatted': h_fmt,
                        'display_name': f"{div['name']} ({cuts_txt})",
                        'paper_type': str(paper_sheet_type or f"{sw}×{sh}"),
                        'paper_type_id': sheet_size_id,
                        'pieces_per_sheet': div['cuts'],
                        'pieces_per_sheet_display': f"{div['cuts']} شيت بالفرخ",
                        'is_default': (div['cuts'] == 4)
                    })
            
            status_message = ""
            if not paper_sheet_type and not sheet_size_id:
                status_message = "جميع مقاسات القطع"
            else:
                status_message = f"مقاسات القطع المتماشية مع الفرخ"
            
            return JsonResponse({
                'success': True,
                'piece_sizes': piece_sizes_data,
                'total_count': len(piece_sizes_data),
                'filters_applied': {
                    'paper_sheet_type': paper_sheet_type,
                    'sheet_size_id': sheet_size_id
                },
                'status_message': status_message
            })
            
        except Exception as e:
            return JsonResponse({
                'success': False,
                'error': f'خطأ في جلب مقاسات القطع: {str(e)}'
            }, status=500)


__all__ = [
    'BaseAPIView', 'LivePricingCalculateAPIView',
    'OrderSummaryAPIView', 'GetCustomersAPIView', 'CustomerInfoAPIView',
    'GetProductTypesAPIView', 'GetProductSizesAPIView',
    'GetPressesAPIView',
    'GetPaperTypesAPIView', 'GetPaperSuppliersAPIView', 'GetPaperWeightsAPIView',
    'GetPaperSheetTypesAPIView', 'GetPaperOriginsAPIView', 'GetPaperPriceAPIView',
    'GetPieceSizesAPIView',
    'GetServiceTypesAPIView', 'GetSuppliersByServiceAPIView',
    'GetSupplierServicesAPIView', 'GetServicePriceByIdAPIView',
    'SaveOrderServiceSupplierAPIView',
    'BulkPriceUpdateAPIView', 'GenerateVendorPOsAPIView',
]


# ================================================================
# APIs خدمات الموردين — المرحلة الأولى
# ================================================================

class GetServiceTypesAPIView(BaseAPIView):
    """
    GET /api/printing/service-types/
    جلب جميع أنواع الخدمات النشطة مع attribute_schema الخاص بكل نوع.
    """

    def get(self, request):
        try:
            if not HAS_SUPPLIER_SERVICES:
                return JsonResponse({'success': True, 'service_types': [], 'total_count': 0})

            category = request.GET.get('category', '')
            qs = ServiceType.objects.filter(is_active=True)
            if category:
                qs = qs.filter(category=category)

            data = [
                {
                    'id':               st.id,
                    'code':             st.code,
                    'name':             st.name,
                    'category':         st.category,
                    'icon':             st.icon,
                    'attribute_schema': st.attribute_schema,
                }
                for st in qs.order_by('order', 'name')
            ]
            return JsonResponse({'success': True, 'service_types': data, 'total_count': len(data)})
        except Exception as e:
            return self.handle_exception(e, 'GetServiceTypesAPIView.get')


class GetSuppliersByServiceAPIView(BaseAPIView):
    """
    GET /api/printing/suppliers-by-service/?service_type=paper
    جلب الموردين الذين يقدمون خدمة من نوع معين.
    """

    def get(self, request):
        try:
            if not HAS_SUPPLIER_SERVICES:
                return JsonResponse({'success': True, 'suppliers': [], 'total_count': 0})

            service_type_code = request.GET.get('service_type', '')
            if not service_type_code:
                return JsonResponse(
                    {'success': False, 'error': _('معامل service_type مطلوب'), 'missing_params': ['service_type']},
                    status=400
                )

            from supplier.services.supplier_service import SupplierService
            suppliers = SupplierService.get_suppliers_by_service_type(service_type_code)

            data = [
                {
                    'id':             s.id,
                    'name':           s.name,
                    'text':           s.name,
                    'phone':          s.phone or '',
                    'contact_person': s.contact_person or '',
                    'is_preferred':   s.is_preferred,
                }
                for s in suppliers
            ]
            return JsonResponse({'success': True, 'suppliers': data, 'total_count': len(data)})
        except Exception as e:
            return self.handle_exception(e, 'GetSuppliersByServiceAPIView.get')


class GetSupplierServicesAPIView(BaseAPIView):
    """
    GET /api/printing/supplier-services/?supplier_id=5&service_type=paper
    جلب الخدمات المتاحة عند مورد معين (مع فلتر اختياري بنوع الخدمة).
    """

    def get(self, request):
        try:
            if not HAS_SUPPLIER_SERVICES:
                return JsonResponse({'success': True, 'services': [], 'total_count': 0})

            supplier_id = request.GET.get('supplier_id')
            if not supplier_id:
                return JsonResponse(
                    {'success': False, 'error': _('معامل supplier_id مطلوب'), 'missing_params': ['supplier_id']},
                    status=400
                )

            service_type_code = request.GET.get('service_type', '')

            from supplier.services.supplier_service import SupplierService
            services = SupplierService.get_supplier_services(supplier_id, service_type_code or None)

            data = []
            for svc in services:
                data.append({
                    'id':           svc.id,
                    'name':         svc.name,
                    'text':         svc.name,
                    'service_type': svc.service_type.code,
                    'base_price':   float(svc.base_price),
                    'setup_cost':   float(svc.setup_cost),
                    'attributes':   svc.attributes,
                })

            return JsonResponse({'success': True, 'services': data, 'total_count': len(data)})
        except Exception as e:
            return self.handle_exception(e, 'GetSupplierServicesAPIView.get')


class GetServicePriceByIdAPIView(BaseAPIView):
    """
    GET /api/printing/service-price/?service_id=12&quantity=1000
    جلب سعر خدمة معينة للكمية المطلوبة (مع دعم الشرائح السعرية).
    """

    def get(self, request):
        try:
            if not HAS_SUPPLIER_SERVICES:
                return JsonResponse(
                    {'success': False, 'error': _('نظام خدمات الموردين غير مفعل بعد')},
                    status=404
                )

            service_id = request.GET.get('service_id')
            if not service_id:
                return JsonResponse(
                    {'success': False, 'error': _('معامل service_id مطلوب'), 'missing_params': ['service_id']},
                    status=400
                )

            try:
                quantity = int(request.GET.get('quantity', 1))
            except (ValueError, TypeError):
                quantity = 1

            from supplier.services.supplier_service import SupplierService
            result = SupplierService.get_service_price(service_id, quantity)

            if result is None:
                return JsonResponse(
                    {'success': False, 'error': _('الخدمة غير موجودة أو غير نشطة')},
                    status=404
                )

            return JsonResponse({
                'success':       True,
                'service_id':    service_id,
                'quantity':      quantity,
                'price':         float(result['price']),
                'unit_price':    float(result['price']),
                'setup_cost':    float(result['setup_cost']),
                'service_name':  result['service_name'],
                'supplier_name': result['supplier_name'],
                'supplier_id':   result['supplier_id'],
                'service_type':  result['service_type'],
                'attributes':    result['attributes'],
                'is_fallback':   result['is_fallback'],
            })
        except Exception as e:
            return self.handle_exception(e, 'GetServicePriceByIdAPIView.get')


# ================================================================
# المرحلة الثالثة — ربط التسعير بخدمات الموردين
# ================================================================

class SaveOrderServiceSupplierAPIView(BaseAPIView):
    """
    POST /printing-pricing/api/save-order-service-supplier/
    يحفظ supplier_service FK وsnapshot في OrderService.supplier_info.

    Body JSON:
    {
        "order_service_id": 5,       # اختياري — لو موجود يحدّث
        "order_id": 12,              # مطلوب لو order_service_id غير موجود
        "service_category": "printing",
        "service_name": "طباعة أوفست",
        "supplier_service_id": 3,    # FK لـ SupplierService
        "quantity": 1000,
        "unit_price": 50.00,
        "setup_cost": 20.00
    }
    """
    required_any_perms = ('printing_pricing.change_printingorder',)

    def post(self, request):
        try:
            data = json.loads(request.body)

            supplier_service_id = data.get('supplier_service_id')
            if not supplier_service_id:
                return JsonResponse({'success': False, 'error': 'supplier_service_id مطلوب'}, status=400)

            if not HAS_SUPPLIER_SERVICES:
                return JsonResponse({'success': False, 'error': 'نظام خدمات الموردين غير مفعل'}, status=400)

            # التحقق من صحة الكمية والأسعار قبل أي تعديل
            try:
                quantity_dec = Decimal(str(data.get('quantity', 1)))
                if not quantity_dec.is_finite() or quantity_dec <= Decimal('0'):
                    raise ValueError("invalid quantity")
                quantity = int(quantity_dec)
                if quantity <= 0:
                    raise ValueError("invalid quantity")
            except (InvalidOperation, ValueError, TypeError):
                return JsonResponse({'success': False, 'error': 'الكمية يجب أن تكون رقماً موجباً أكبر من صفر'}, status=400)

            unit_price_override = None
            if data.get('unit_price') is not None:
                try:
                    unit_price_override = Decimal(str(data['unit_price']))
                    if not unit_price_override.is_finite() or unit_price_override < Decimal('0'):
                        raise ValueError("invalid unit_price")
                except (InvalidOperation, ValueError, TypeError):
                    return JsonResponse({'success': False, 'error': 'سعر الوحدة غير صالح أو سالب'}, status=400)

            setup_cost_override = None
            if data.get('setup_cost') is not None:
                try:
                    setup_cost_override = Decimal(str(data['setup_cost']))
                    if not setup_cost_override.is_finite() or setup_cost_override < Decimal('0'):
                        raise ValueError("invalid setup_cost")
                except (InvalidOperation, ValueError, TypeError):
                    return JsonResponse({'success': False, 'error': 'تكلفة التجهيز غير صالحة أو سالبة'}, status=400)

            # جلب SupplierService
            try:
                svc = SupplierServiceModel.objects.select_related('supplier', 'service_type').get(
                    id=supplier_service_id, is_active=True
                )
            except SupplierServiceModel.DoesNotExist:
                return JsonResponse({'success': False, 'error': 'خدمة المورد غير موجودة'}, status=404)

            # بناء snapshot
            price_used = float(svc.get_price_for_quantity(quantity))
            snapshot   = {
                'supplier_id':      svc.supplier_id,
                'supplier_name':    svc.supplier.name,
                'service_type':     svc.service_type.code,
                'service_name':     svc.name,
                'price_used':       price_used,
                'setup_cost':       float(svc.setup_cost),
                'attributes':       svc.attributes,
                'saved_at':         str(json.dumps(None)),  # placeholder
            }

            from ..models import OrderService, PrintingOrder

            order_service_id = data.get('order_service_id')
            if order_service_id:
                # تحديث OrderService موجود
                try:
                    order_svc = OrderService.objects.select_related('order').get(id=order_service_id)
                    # التحقق من الصلاحية (IDOR)
                    if not self.has_order_permission(request, order_svc.order):
                        return JsonResponse({
                            'success': False,
                            'error': _('غير مصرح لك بتعديل هذا الطلب'),
                            'error_code': 'FORBIDDEN'
                        }, status=403)
                    if order_svc.order.status in ('approved', 'completed', 'cancelled'):
                        return JsonResponse({
                            'success': False,
                            'error': _('لا يمكن تعديل خدمات طلب معتمد أو مكتمل'),
                            'error_code': 'ORDER_LOCKED'
                        }, status=409)
                    order_svc.supplier_service = svc
                    order_svc.supplier_info    = snapshot
                    if unit_price_override is not None:
                        order_svc.unit_price = unit_price_override
                    if setup_cost_override is not None:
                        order_svc.setup_cost = setup_cost_override
                    order_svc.save()
                    return JsonResponse({'success': True, 'order_service_id': order_svc.id,
                                         'message': 'تم تحديث خدمة الطلب بنجاح', 'snapshot': snapshot})
                except OrderService.DoesNotExist:
                    return JsonResponse({'success': False, 'error': 'OrderService غير موجود'}, status=404)
            else:
                # إنشاء OrderService جديد
                order_id = data.get('order_id')
                if not order_id:
                    return JsonResponse({'success': False, 'error': 'order_id أو order_service_id مطلوب'}, status=400)
                try:
                    order = PrintingOrder.objects.get(id=order_id)
                    # التحقق من الصلاحية (IDOR)
                    if not self.has_order_permission(request, order):
                        return JsonResponse({
                            'success': False,
                            'error': _('غير مصرح لك بإضافة خدمات لهذا الطلب'),
                            'error_code': 'FORBIDDEN'
                        }, status=403)
                    if order.status in ('approved', 'completed', 'cancelled'):
                        return JsonResponse({
                            'success': False,
                            'error': _('لا يمكن تعديل خدمات طلب معتمد أو مكتمل'),
                            'error_code': 'ORDER_LOCKED'
                        }, status=409)
                except PrintingOrder.DoesNotExist:
                    return JsonResponse({'success': False, 'error': 'الطلب غير موجود'}, status=404)

                from ..models.base import PriceUnit
                order_svc = OrderService.objects.create(
                    order            = order,
                    service_category = data.get('service_category', 'other'),
                    service_name     = data.get('service_name', svc.name),
                    quantity         = quantity_dec,
                    unit             = data.get('unit', PriceUnit.PIECE),
                    unit_price       = unit_price_override if unit_price_override is not None else Decimal(str(price_used)),
                    setup_cost       = setup_cost_override if setup_cost_override is not None else Decimal(str(float(svc.setup_cost))),
                    supplier_service = svc,
                    supplier_info    = snapshot,
                )
                return JsonResponse({'success': True, 'order_service_id': order_svc.id,
                                     'message': 'تم إنشاء خدمة الطلب بنجاح', 'snapshot': snapshot})

        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'error': 'JSON غير صحيح'}, status=400)
        except Exception as e:
            return self.handle_exception(e, 'SaveOrderServiceSupplierAPIView.post')


class CustomerInfoAPIView(BaseAPIView):
    """
    API جلب معلومات العميل وتصنيفه وهامش ربحه والذاكرة السعرية فورياً (<15ms)
    """
    def get(self, request, customer_id):
        try:
            from customer.models import Customer
            customer = get_object_or_404(Customer, pk=customer_id, is_active=True)
            
            customer_type = getattr(customer, 'customer_type', 'individual')
            
            # تحديد فئة العميل وهامش الربح الافتراضي
            if customer_type == 'individual':
                category = 'retail'
                default_profit_margin = 35.0
            elif customer_type in ('company', 'government'):
                category = 'corporate'
                default_profit_margin = 25.0
            else:
                category = 'b2b_trade'
                default_profit_margin = 15.0
                
            # ذاكرة الأسعار لآخر 5 طلبات لهذا العميل
            past_orders = PrintingOrder.objects.filter(
                customer=customer,
                is_active=True
            ).exclude(final_price__isnull=True).order_by('-created_at')[:5]
            
            price_memory = []
            for po in past_orders:
                price_memory.append({
                    'order_number': po.order_number,
                    'title': po.title,
                    'order_type': po.get_order_type_display() if hasattr(po, 'get_order_type_display') else po.order_type,
                    'quantity': po.quantity,
                    'final_price': float(po.final_price or 0),
                    'unit_price': float(round((po.final_price or 0) / (po.quantity or 1), 2)),
                    'date': po.created_at.strftime('%Y-%m-%d')
                })
                
            # حجب نسبة هامش الربح إلا لمن يملك صلاحية عرض هوامش الربح
            can_view_margins = (
                request.user.is_superuser or
                getattr(request.user, 'is_admin', False) or
                request.user.has_perm('printing_pricing.view_profit_margins')
            )
            returned_margin = default_profit_margin if can_view_margins else None

            return JsonResponse({
                'success': True,
                'customer_id': customer.id,
                'customer_name': customer.name,
                'customer_type': customer_type,
                'category': category,
                'default_profit_margin': returned_margin,
                'credit_limit': float(getattr(customer, 'credit_limit', 0) or 0),
                'balance': float(getattr(customer, 'balance', 0) or 0),
                'currency_code': customer.default_currency.code if getattr(customer, 'default_currency', None) else 'EGP',
                'price_memory': price_memory
            })
        except Exception as e:
            return self.handle_exception(e, "CustomerInfoAPIView")


class BulkPriceUpdateAPIView(BaseAPIView):
    """
    API لتحديث أسعار خدمات الموردين بشكل مجمع
    """
    required_any_perms = ('supplier.change_supplierservice', 'printing_pricing.manage_pricing_settings')
    def post(self, request):
        if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.has_perm('supplier.change_supplierservice') or request.user.has_perm('printing_pricing.manage_pricing_settings')):
            return JsonResponse({'success': False, 'error': _('غير مصرح لك بتحديث أسعار الموردين')}, status=403)
        try:
            data = json.loads(request.body) if request.body else {}
            updates = data.get('updates', [])
            from ..services import BulkPriceUpdaterService
            res = BulkPriceUpdaterService.bulk_update_supplier_services(updates, user=request.user)
            return JsonResponse(res)
        except Exception as e:
            return self.handle_exception(e, "BulkPriceUpdateAPIView.post")


class GenerateVendorPOsAPIView(BaseAPIView):
    """
    API لتوليد أوامر الشراء المجمعة للموردين والورش
    """
    required_any_perms = ('purchase.add_purchase', 'purchase.add_purchaseorder', 'printing_pricing.change_printingorder')
    def post(self, request, order_id):
        try:
            order = get_object_or_404(PrintingOrder, pk=order_id, is_active=True)
            if not self.has_order_permission(request, order):
                return JsonResponse({'success': False, 'error': _('غير مصرح لك بالوصول لهذا الطلب')}, status=403)

            if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.has_perm('purchase.add_purchase') or request.user.has_perm('purchase.add_purchaseorder') or request.user.has_perm('printing_pricing.change_printingorder')):
                return JsonResponse({'success': False, 'error': _('غير مصرح لك بإصدار أوامر الشراء')}, status=403)

            data = json.loads(request.body) if request.body else {}
            override_reason = data.get('override_reason', '')
            
            from ..services import ProcurementBridgeService
            pos = ProcurementBridgeService.generate_vendor_purchase_orders(
                order=order,
                gated=True,
                override_reason=override_reason,
                user=request.user
            )

            return JsonResponse({
                'success': True,
                'message': _('تم إصدار أوامر الشراء بنجاح'),
                'pos_count': len(pos),
                'po_ids': [p.pk for p in pos]
            })
        except Exception as e:
            return self.handle_exception(e, "GenerateVendorPOsAPIView.post")


class ApprovedOrdersAPIView(BaseAPIView):
    """
    API جلب طلبات التسعير المعتمدة لربطها بشاشات المبيعات وعروض الأسعار
    """
    required_any_perms = ('printing_pricing.view_printingorder', 'sale.view_quotation', 'sale.add_sale')

    def get(self, request):
        if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.has_perm('printing_pricing.view_printingorder') or request.user.has_perm('sale.view_quotation') or request.user.has_perm('sale.add_sale')):
            return JsonResponse({'success': False, 'error': _('غير مصرح لك باستعراض طلبات التسعير المعتمدة')}, status=403)
        try:
            customer_id = request.GET.get('customer_id')
            qs = PrintingOrder.objects.filter(status='approved', is_active=True).select_related('customer', 'work_order')
            if customer_id and str(customer_id).isdigit():
                qs = qs.filter(customer_id=int(customer_id))

            from product.models import Product
            generic_prod = Product.objects.filter(type='service', is_active=True).first() if hasattr(Product, 'type') else Product.objects.filter(is_active=True).first()
            prod_id = generic_prod.id if generic_prod else ""

            orders_data = []
            for o in qs[:50]:
                d_fee = o.design_fee or Decimal('0.00')
                if o.design_service_type == 'CUSTOMER_READY':
                    d_fee = Decimal('0.00')
                has_design = d_fee > Decimal('0.00')
                print_selling_price = max(Decimal('0.00'), (o.final_price or Decimal('0.00')) - d_fee)
                pure_unit_price = round(print_selling_price / o.quantity, 4) if o.quantity else Decimal('0.00')
                u_price = round((o.final_price or Decimal('0.00')) / o.quantity, 4) if o.quantity else Decimal('0.00')

                orders_data.append({
                    'id': o.id,
                    'order_number': o.order_number,
                    'title': o.title or _("طلب مطبوعات"),
                    'customer_name': o.customer.name if o.customer else (o.customer_name or _("عميل نقدي")),
                    'quantity': o.quantity,
                    'final_price': str(o.final_price or 0),
                    'unit_price': str(u_price),
                    'print_unit_price': str(pure_unit_price),
                    'print_selling_price': str(print_selling_price),
                    'design_fee': str(d_fee),
                    'design_service_type': o.design_service_type or 'CUSTOMER_READY',
                    'design_service_name': o.get_design_service_type_display() if o.design_service_type else '',
                    'has_design': has_design,
                    'product_id': prod_id,
                    'work_order_id': o.work_order_id if o.work_order else None,
                    'work_order_number': o.work_order.number if o.work_order else '',
                })
            return JsonResponse({'success': True, 'orders': orders_data})
        except Exception as e:
            return self.handle_exception(e, "ApprovedOrdersAPIView.get")


class SyncOrderUnitPricesAPIView(BaseAPIView):
    """
    تحديث ومزامنة أسعار الوحدة الصافية للموردين من شاشة تسعير أمر الشغل (SweetAlert Option B).
    يطبق حصرياً على سعر الوحدة الصافي للخدمة/الخامة وليس إجمالي أمر الشغل.
    """
    required_any_perms = ('supplier.change_supplierservice', 'printing_pricing.manage_pricing_settings')
    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or getattr(request.user, 'is_admin', False) or request.user.has_perm('supplier.change_supplierservice') or request.user.has_perm('printing_pricing.manage_pricing_settings')):
            return JsonResponse({'success': False, 'error': _('غير مصرح لك بمزامنة أسعار الموردين')}, status=403)
        try:
            data = json.loads(request.body)
        except Exception:
            data = request.POST

        updates = data.get('updates', [])
        order_number = data.get('order_number', '')

        if not updates or not isinstance(updates, list):
            return JsonResponse({'success': False, 'error': _('لا توجد بنود لتحديثها')}, status=400)

        from supplier.models import SupplierService, ServicePriceHistory
        from django.utils import timezone
        from datetime import timedelta

        updated_count = 0
        from django.db import transaction
        with transaction.atomic():
            for item in updates:
                service_id = item.get('service_id')
                new_unit_price_raw = item.get('new_unit_price')
                st = item.get('service_type')
                # استبعاد خدمات التصميم الداخلية من مزامنة أسعار الموردين
                if st == 'design':
                    continue

                if new_unit_price_raw is None:
                    continue

                try:
                    new_unit_price = Decimal(str(new_unit_price_raw))
                    if not new_unit_price.is_finite() or new_unit_price < Decimal('0.00'):
                        continue

                    service = None
                    if service_id:
                        service = SupplierService.objects.select_for_update().filter(id=service_id).first()
                        if service and getattr(service, 'service_type', None) and getattr(service.service_type, 'code', None) == 'design':
                            continue
                    elif item.get('supplier_id') and st:
                        supp_id = item.get('supplier_id')
                        if st == 'paper':
                            qs = SupplierService.objects.select_for_update().filter(supplier_id=supp_id, service_type__code='paper', is_active=True)
                            if item.get('paper_type_id') and str(item.get('paper_type_id')).isdigit():
                                qs_pt = qs.filter(paper_type_ref_id=int(item.get('paper_type_id')))
                                if qs_pt.exists():
                                    qs = qs_pt
                            if item.get('gsm'):
                                qs_gsm = qs.filter(gsm=item.get('gsm'))
                                if qs_gsm.exists():
                                    qs = qs_gsm
                            service = qs.first()
                        elif st in ['offset', 'ctp', 'digital']:
                            code_filter = ['ctp', 'plates'] if st == 'ctp' else ([st] if st != 'digital' else ['digital', 'digital_click'])
                            service = SupplierService.objects.select_for_update().filter(
                                supplier_id=supp_id,
                                service_type__code__in=code_filter,
                                is_active=True
                            ).first()

                    if not service:
                        continue

                    old_snap = service.pricing_snapshot

                    # تحديث سعر الوحدة الصافي بحسب صيغة التسعير
                    if service.pricing_formula == 'PER_TON':
                        ton_price_raw = item.get('price_per_ton')
                        if ton_price_raw:
                            service.price_per_ton = Decimal(str(ton_price_raw)).quantize(Decimal('0.01'))
                        else:
                            # إعادة الحساب العكسي لسعر الطن من سعر الفرخ: ton_price = (sheet_price * 10,000,000) / (w * h * gsm)
                            w = item.get('width') or (service.paper_size.width if service.paper_size else None)
                            h = item.get('height') or (service.paper_size.height if service.paper_size else None)
                            g = item.get('gsm') or service.gsm or (service.paper_weight.gsm if service.paper_weight else None)
                            if w and h and g:
                                sheet_weight_kg = (Decimal(str(w)) * Decimal(str(h)) * Decimal(str(g))) / Decimal('10000000')
                                if sheet_weight_kg > 0:
                                    service.price_per_ton = ((new_unit_price / sheet_weight_kg) * Decimal('1000')).quantize(Decimal('0.01'))
                                else:
                                    service.base_price = new_unit_price
                            else:
                                service.base_price = new_unit_price
                    elif service.set_price and service.set_price > Decimal('0.00') and item.get('is_set_price'):
                        service.set_price = new_unit_price
                    else:
                        service.base_price = new_unit_price

                    service.price_updated_at = timezone.now()
                    validity_days = service.service_type.default_validity_days if service.service_type else 30
                    service.price_valid_until = timezone.localdate() + timedelta(days=validity_days)
                    service.save()

                    ref_text = f"أمر شغل {order_number}".strip() if order_number else "تسعير أمر شغل"
                    ServicePriceHistory.log_price_change(
                        service=service,
                        user=request.user,
                        source='ORDER_FLOW',
                        quote_reference=ref_text,
                        notes=f'تحديث سعر الوحدة الصافي أثناء تسعير {ref_text}',
                        old_snapshot=old_snap
                    )
                    updated_count += 1
                except Exception as e:
                    import logging
                    logging.getLogger(__name__).warning(f"Error updating service {service_id}: {e}")

        return JsonResponse({
            'success': True,
            'updated_count': updated_count,
            'message': _('تم تحديث أسعار {} خدمة للموردين بتاريخ اليوم بنجاح').format(updated_count)
        })


