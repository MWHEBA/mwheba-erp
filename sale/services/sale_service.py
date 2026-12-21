"""
Sale Service - خدمة موحدة لإدارة المبيعات

هذه الخدمة تستخدم:
- AccountingGateway للقيود المحاسبية (مع الحوكمة الكاملة)
- MovementService لحركات المخزون (مع الحوكمة الكاملة)
- CustomerService للتعامل مع العملاء

الهدف: ضمان الالتزام الكامل بمعايير الحوكمة والتدقيق
"""
from decimal import Decimal
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError, PermissionDenied
import logging

from utils.text_sanitizer import normalize_line_details
from core.models import SystemSetting
from sale.services.pricing_validator import PricingSecurityValidator

from sale.models import Sale, SaleItem, SalePayment, SaleReturn, SaleReturnItem
from product.models import Product
from governance.services.accounting_gateway import AccountingGateway
from governance.services.movement_service import MovementService
from customer.services.customer_service import CustomerService

User = get_user_model()
logger = logging.getLogger(__name__)


class SaleService:
    """
    خدمة موحدة لإدارة المبيعات مع الالتزام الكامل بالحوكمة
    """

    @staticmethod
    @transaction.atomic
    def create_sale(data, user):
        """
        إنشاء فاتورة مبيعات جديدة مع القيود المحاسبية وحركات المخزون
        
        Args:
            data: dict يحتوي على بيانات الفاتورة والبنود
            user: المستخدم الذي ينشئ الفاتورة
            
        Returns:
            Sale: الفاتورة المنشأة
            
        Raises:
            Exception: في حالة فشل أي عملية
        """
        try:
            # Validation: التحقق من صحة البيانات
            items_data = data.get('items', [])
            for item in items_data:
                if Decimal(str(item.get('quantity', 0))) <= Decimal('0'):
                    raise ValidationError('لا يمكن بيع البند بكمية صفر أو أقل (Negative/Zero quantity is rejected)')
                if Decimal(str(item.get('unit_price', 0))) <= Decimal('0'):
                    raise ValidationError('لا يمكن بيع البند بسعر صفر أو أقل (Zero price is rejected)')
            # 0. قفل المنتجات والمخزون والعميل بترتيب تصاعدي حتمي لمنع الـ Deadlocks وسباق التزامن
            product_ids = sorted(list({int(item['product_id']) for item in items_data if item.get('product_id')}))
            if product_ids:
                from product.models import Product, Stock
                list(Product.objects.filter(id__in=product_ids).order_by('id').select_for_update())
                
                stock_pairs = set()
                for it in items_data:
                    p_id = it.get('product_id')
                    w_id = it.get('warehouse_id') or it.get('warehouse') or data.get('warehouse_id') or data.get('warehouse')
                    if p_id and w_id:
                        stock_pairs.add((int(p_id), int(w_id)))
                
                sorted_stock_pairs = sorted(list(stock_pairs), key=lambda x: (x[0], x[1]))
                for p_id, w_id in sorted_stock_pairs:
                    list(Stock.objects.filter(product_id=p_id, warehouse_id=w_id).select_for_update())
            
            if data.get('customer_id'):
                from customer.models import Customer
                list(Customer.objects.filter(id=data['customer_id']).select_for_update())

            # 1. إنشاء الفاتورة
            currency_id = data.get('currency_id') or data.get('currency')
            currency_obj = None
            if currency_id:
                from financial.models import Currency
                currency_obj = Currency.objects.filter(id=currency_id).first() if str(currency_id).isdigit() else Currency.objects.filter(code=currency_id).first()

            sys_rate = Decimal("1.000000")
            if currency_obj and not currency_obj.is_functional:
                from financial.services.exchange_rate_service import ExchangeRateService
                sale_date = data.get('date')
                sys_rate = Decimal(str(ExchangeRateService.get_exchange_rate(currency_obj, date=sale_date) or 1.0))

            # التدقيق السعري والائتماني والحوكمة في طبقة الخدمات
            from customer.models import Customer
            customer_obj = Customer.objects.filter(id=data.get('customer_id')).first() if data.get('customer_id') else None
            subtotal_approx = sum(
                (Decimal(str(it.get('quantity', 0))) * Decimal(str(it.get('unit_price', 0)))) - Decimal(str(it.get('discount', 0)))
                for it in items_data
            )
            header_disc = Decimal(str(data.get('discount', 0) or 0))
            header_disc_type = data.get('discount_type', 'fixed')
            if header_disc_type == 'percentage':
                net_total_approx = max(Decimal("0.00"), subtotal_approx - (subtotal_approx * header_disc / Decimal("100.00")))
            else:
                net_total_approx = max(Decimal("0.00"), subtotal_approx - header_disc)

            PricingSecurityValidator.validate_document_pricing(
                user=user,
                items_data=items_data,
                customer=customer_obj,
                price_list=data.get('price_list_id') or data.get('price_list'),
                currency=currency_obj,
                exchange_rate=sys_rate,
                discount=header_disc,
                discount_type=header_disc_type,
                payment_method=data.get('payment_method', 'credit'),
                subtotal=subtotal_approx,
                total_amount=net_total_approx,
            )
            # التحقق من أمر الشغل وقفله تشاؤمياً لمنع race conditions
            work_order_id = data.get('work_order_id')
            if work_order_id:
                from work_order.models import WorkOrder
                try:
                    wo = WorkOrder.objects.select_for_update().get(id=work_order_id)
                    if wo.status == 'cancelled':
                        raise ValidationError(f"لا يمكن إصدار فاتورة مبيعات لأمر شغل ملغي ({wo.number}).")
                    if str(wo.customer_id) != str(data.get('customer_id')):
                        raise ValidationError(f"أمر الشغل ({wo.number}) لا يتبع العميل المحدد.")
                except WorkOrder.DoesNotExist:
                    raise ValidationError(f"أمر الشغل المحدد برقم {work_order_id} غير موجود.")

            sale = Sale.objects.create(
                date=data.get('date', timezone.localdate()),
                customer_id=data['customer_id'],
                warehouse_id=data.get('warehouse_id') or data.get('warehouse'),
                price_list_id=data.get('price_list_id') or data.get('price_list'),
                currency=currency_obj,
                exchange_rate=sys_rate,
                payment_method=data.get('payment_method', 'credit'),
                cost_center_id=data.get('cost_center_id') or data.get('cost_center'),
                sales_order_id=data.get('sales_order_id'),
                delivery_note_id=data.get('delivery_note_id'),
                subtotal=Decimal('0'),
                discount=Decimal(data.get('discount', 0)),
                discount_type=data.get('discount_type', 'fixed'),
                adjustment_name=data.get('adjustment_name'),
                adjustment_amount=Decimal(data.get('adjustment_amount', 0)),
                tax=Decimal(data.get('tax', 0)),
                tax_active=data.get('tax_active', True) if ('vat_active' in data or 'tax' not in data or Decimal(str(data.get('tax', 0) or 0)) > 0) else False,
                vat_active=data.get('vat_active', True) if ('vat_active' in data or 'tax' not in data or Decimal(str(data.get('tax', 0) or 0)) > 0) else False,
                vat_rate=Decimal(str(data.get('vat_rate', 14.00))),
                wht_active=data.get('wht_active', False),
                wht_rate=Decimal(str(data.get('wht_rate', 1.00))),
                wht_amount=Decimal(str(data.get('wht_amount', 0))),
                total=Decimal('0'),
                notes=data.get('notes', ''),
                status='confirmed',
                show_line_details=data.get('show_line_details') if 'show_line_details' in data else SystemSetting.get_bool("show_sale_line_details", False),
                created_by=user,
                salesman=data.get('salesman') or user,
                financial_category_id=data.get('financial_category_id'),
                work_order_id=data.get('work_order_id'),
                custom_fields=SaleService.parse_custom_fields(data.get('custom_fields') or data.get('custom_fields_json')),
            )
            
            logger.info(f"✅ تم إنشاء فاتورة المبيعات: {sale.number}")
            
            # 2. إضافة البنود
            items_data = data.get('items', [])
            for item_data in items_data:
                SaleService._add_sale_item(sale, item_data, user)
            
            # إنشاء السعر الاسترشادي المبدئي للمنتجات بالعملة الأجنبية
            if sale.currency and not sale.currency.is_functional:
                from product.services.indicative_price_service import IndicativePriceService
                for item in sale.items.all():
                    if item.unit_price > Decimal("0"):
                        IndicativePriceService.create_if_missing(
                            product=item.product,
                            currency=sale.currency,
                            price=item.unit_price,
                            price_type='selling',
                            user=user
                        )
            
            # 3. حساب الإجماليات
            sale.refresh_from_db()
            SaleService._calculate_totals(sale)

            # معالجة وتوليد خطة التقسيط ذرياً قبل إنشاء القيد المحاسبي
            if data.get('is_installment_sale'):
                sale.is_installment_sale = True
                sale.save(update_fields=['is_installment_sale'])
                from sale.services.installment_engine import InstallmentEngine
                num_inst = int(data.get('number_of_installments', 1) or 1)
                m_rate = Decimal(str(data.get('markup_rate', '0') or '0'))
                p_type = data.get('plan_type') or 'ASSET_FINANCING'
                freq = data.get('frequency', 'MONTHLY')
                st_date = data.get('first_installment_date')
                down_payment = Decimal(str(data.get('fresh_down_payment') or data.get('down_payment') or '0.00'))
                try:
                    if not hasattr(sale, 'installment_plan') or not sale.installment_plan:
                        InstallmentEngine.generate_installment_plan(
                            sale=sale,
                            user=user,
                            number_of_installments=num_inst,
                            markup_rate=m_rate,
                            fresh_down_payment=down_payment,
                            plan_type=p_type,
                            frequency=freq,
                            start_date=st_date,
                        )
                        sale.refresh_from_db()
                except Exception as inst_err:
                    logger.warning(f"ملاحظة أثناء إنشاء خطة التقسيط في create_sale: {inst_err}")

            # 4. إنشاء القيد المحاسبي عبر AccountingGateway
            journal_entry = SaleService._create_sale_journal_entry(sale, user)
            if journal_entry:
                sale.journal_entry = journal_entry
                sale.save(update_fields=['journal_entry'])
                logger.info(f"✅ تم ربط القيد المحاسبي: {journal_entry.number} بالفاتورة: {sale.number}")
            
            # 5. إنشاء حركات المخزون عبر MovementService (فقط إذا لم تكن البضاعة مسلمة مسبقاً بإذن تسليم)
            is_supply_contract = getattr(sale, 'is_installment_sale', False) and (
                getattr(sale, 'plan_type', '') == 'SUPPLY_CONTRACT' or
                (hasattr(sale, 'installment_plan') and getattr(sale.installment_plan, 'plan_type', '') == 'SUPPLY_CONTRACT')
            )
            if not sale.delivery_note_id and not is_supply_contract:
                SaleService._create_stock_movements(sale, user)

            # 6. تحديث رصيد العميل دفترياً والأستاذ المساعد
            if sale.customer:
                from financial.services.partner_subledger_service import PartnerSubledgerService
                from financial.services.partner_balance_service import PartnerBalanceService
                PartnerSubledgerService.record_sale_invoice(sale, user)
                target_amount = sale.contract_total_functional if (getattr(sale, 'is_installment_sale', False) and sale.contract_total_functional) else sale.total_functional
                PartnerBalanceService.apply_document_delta("customer", sale.customer.id, target_amount, is_addition=True)
            
            logger.info(f"✅ تم إنشاء فاتورة المبيعات بنجاح: {sale.number}")
            return sale
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء فاتورة المبيعات: {str(e)}")
            raise

    @staticmethod
    def _add_sale_item(sale, item_data, user):
        """
        إضافة بند لفاتورة المبيعات مع تخصيص مركز التكلفة والضرائب
        """
        cc_id = item_data.get('cost_center_id') or item_data.get('cost_center') or sale.cost_center_id
        price_snapshot = item_data.get('price_snapshot')
        prod = None
        try:
            prod = Product.objects.select_related('tax_code').get(id=item_data['product_id'])
        except Exception:
            pass

        if not price_snapshot and prod:
            from sale.services.pricing_service import PricingService
            try:
                curr_code = getattr(sale.currency, 'code', str(sale.currency)) if sale.currency else "EGP"
                res = PricingService.get_sales_price(
                    product_id=prod.id,
                    customer_id=sale.customer_id if sale.customer else None,
                    quantity=Decimal(str(item_data.get('quantity', 1))),
                    price_list_id=getattr(sale, 'price_list_id', None),
                    unit_id=getattr(prod, 'unit_id', None),
                    as_of_date=sale.date,
                    currency=curr_code,
                    exchange_rate=sale.exchange_rate,
                )
                price_snapshot = res.get('price_snapshot')
            except Exception:
                price_snapshot = {}

        # استنتاج نسبة الضريبة وحالة الإعفاء للبند
        tax_rate = None
        if item_data.get('tax_rate') is not None and str(item_data.get('tax_rate')).strip() != '':
            tax_rate = Decimal(str(item_data['tax_rate']).replace('%', '').replace(',', '').strip())
        elif prod:
            tax_rate = Decimal(str(getattr(prod, 'effective_tax_rate', 14.0) or 0.0))
        else:
            tax_rate = Decimal("14.00")

        is_exempt = bool(getattr(prod, 'is_tax_exempt', False)) if prod else False
        is_taxable = item_data.get('is_taxable', (not is_exempt) and (tax_rate > Decimal("0.00")))
        table_tax_rate = Decimal(str(item_data.get('table_tax_rate', 0.0) or 0.0))
        table_tax_amount = Decimal(str(item_data.get('table_tax_amount', 0.0) or 0.0))

        qty = Decimal(str(item_data['quantity']))
        unit_p = Decimal(str(item_data['unit_price']))
        disc = Decimal(str(item_data.get('discount', 0)))
        if qty <= Decimal("0"):
            raise ValidationError("كمية البند يجب أن تكون أكبر من الصفر.")
        if unit_p < Decimal("0"):
            raise ValidationError("سعر الوحدة لا يمكن أن يكون سالباً.")
        if disc < Decimal("0") or disc > (qty * unit_p):
            raise ValidationError("خصم البند لا يمكن أن يكون سالباً أو أكبر من إجمالي البند.")

        # تحديد مخزن البند الفعلي
        item_warehouse_id = item_data.get('warehouse_id') or item_data.get('warehouse')
        if not item_warehouse_id and prod and not prod.is_service:
            from product.services.stock_allocation_service import StockAllocationService
            best_wh = StockAllocationService.get_best_warehouse_for_product(
                product_id=prod.id,
                quantity=qty,
                preferred_warehouse_id=getattr(sale, 'warehouse_id', None)
            )
            if best_wh:
                item_warehouse_id = best_wh.id
        elif not item_warehouse_id and getattr(sale, 'warehouse_id', None):
            item_warehouse_id = sale.warehouse_id

        line_details = normalize_line_details(item_data.get('details', ''))

        item = SaleItem.objects.create(
            sale=sale,
            product_id=item_data['product_id'],
            warehouse_id=item_warehouse_id,
            quantity=qty,
            unit_price=unit_p,
            discount=disc,
            tax_rate=tax_rate,
            tax_amount=Decimal(str(item_data.get('tax_amount', 0.0) or 0.0)),
            is_taxable=is_taxable,
            table_tax_rate=table_tax_rate,
            table_tax_amount=table_tax_amount,
            price_snapshot=price_snapshot or {},
            cost_center_id=cc_id if cc_id else None,
            total=(qty * unit_p) - disc,
            details=line_details,
        )
        logger.info(f"✅ تم إضافة بند: {item.product.name} للفاتورة: {sale.number}")
        return item

    @staticmethod
    def _calculate_totals(sale):
        """
        حساب إجماليات الفاتورة باستخدام TaxMathEngine الموحد
        """
        items = list(sale.items.all().select_related('product', 'product__tax_code'))
        
        # فحص إعفاء العميل
        customer_is_exempt = False
        if sale.customer:
            from financial.models import TaxExemptionCertificate
            customer_is_exempt = TaxExemptionCertificate.objects.filter(
                customer=sale.customer,
                status="ACTIVE",
                valid_from__lte=sale.date,
                valid_to__gte=sale.date
            ).exists()

        tax_calc_items = []
        for it in items:
            prod_tax_rate = it.tax_rate
            if (prod_tax_rate is None or prod_tax_rate == 0) and it.is_taxable:
                prod_tax_rate = getattr(it.product, 'effective_tax_rate', Decimal('14.00'))

            tax_calc_items.append({
                "product_id": it.product_id,
                "name": it.product.name,
                "code": it.product.sku,
                "quantity": it.quantity,
                "unit_price": it.unit_price,
                "discount": it.discount,
                "tax_rate": prod_tax_rate,
                "is_taxable": it.is_taxable,
                "table_tax_rate": it.table_tax_rate,
                "is_service": it.product.is_service,
            })

        from utils.tax_calculator import TaxMathEngine
        tax_results = TaxMathEngine.compute_document_taxes(
            items=tax_calc_items,
            global_discount=sale.discount,
            adjustment_amount=getattr(sale, 'adjustment_amount', Decimal("0.00")),
            tax_active=getattr(sale, 'tax_active', True) and getattr(sale, 'vat_active', True),
            customer_exempt=customer_is_exempt,
            wht_rate=getattr(sale, 'wht_rate', Decimal("1.00")) if getattr(sale, 'wht_active', False) else Decimal("0.00"),
            document_number=sale.number
        )

        # تحديث نتائج الضرائب بالسطور
        for it, res_it in zip(items, tax_results["items"]):
            it.tax_rate = res_it["effective_tax_rate"]
            it.tax_amount = res_it["line_tax_amount"]
            it.table_tax_rate = res_it["effective_table_rate"]
            it.table_tax_amount = res_it["line_table_tax"]
            it.total = res_it["line_total"]
            it.save(update_fields=['tax_rate', 'tax_amount', 'table_tax_rate', 'table_tax_amount', 'total'])

        sale.subtotal = tax_results["subtotal"]
        sale.tax = tax_results["total_tax"]
        sale.wht_amount = tax_results["total_wht"]
        sale.total = tax_results["total"]
        
        if sale.currency and not sale.currency.is_functional:
            sale.total_foreign = sale.total
            sale.total_functional = (sale.total * sale.exchange_rate).quantize(Decimal("0.01"))
        else:
            sale.total_foreign = Decimal("0.00")
            sale.total_functional = sale.total

        sale.save(update_fields=['subtotal', 'tax', 'wht_amount', 'total', 'total_foreign', 'total_functional'])
        
        logger.info(f"✅ تم حساب إجماليات الفاتورة: {sale.number} - الإجمالي: {sale.total}")

    @staticmethod
    @transaction.atomic
    def update_sale(sale, data, user):
        """
        تعديل فاتورة مبيعات مع إعادة تسوية حركات المخزن والقيد المحاسبي بالحوكمة
        """
        if sale.status == 'cancelled':
            raise ValidationError("لا يمكن تعديل فاتورة ملغية")
        
        if sale.is_fully_paid:
            raise ValidationError("لا يمكن تعديل فاتورة مدفوعة بالكامل")
            
        if sale.returns.filter(status='confirmed').exists():
            raise ValidationError("لا يمكن تعديل فاتورة تمت عليها عمليات مرتجع مؤكدة")

        # 0.1 قفل الملكية الصارم في طبقة الخدمات (Strict Mutation Lock)
        is_owner = (sale.created_by_id == user.id) or (sale.salesman_id == user.id)
        has_all_perms = user.is_superuser or getattr(user, 'is_admin', False) or user.has_perm('sale.view_all_sales')
        if not is_owner and not has_all_perms:
            raise PermissionDenied("غير مصرح لك بتعديل فاتورة مسجلة بواسطة مستخدم آخر.")

        # 0.2 حراسة مسار الإنتاج (Production In-Progress Lock)
        if sale.work_order_id and sale.work_order:
            wo_status = getattr(sale.work_order, 'status', None)
            if wo_status in ['in_progress', 'completed']:
                has_prod_override = user.is_superuser or getattr(user, 'is_admin', False) or user.has_perm('sale.override_production_lock')
                if not has_prod_override:
                    raise ValidationError(
                        f"لا يمكن تعديل الفاتورة رقم {sale.number} لأن أمر الشغل المرتبط ({sale.work_order.number}) في مرحلة التشغيل الفعلي ({sale.work_order.get_status_display()}). "
                        "أي زيادة في الكميات أو التكاليف تتطلب إصدار أمر شغل ملحق (Addendum) أو اعتماد مدير الإنتاج."
                    )

        items_data = data.get('items', [])
        if not items_data:
            raise ValidationError("يجب أن تحتوي الفاتورة على بند واحد على الأقل")

        # 0.2 مسار التعديل المقتصر على تفاصيل البنود والملاحظات (Details-Only In-Place Guard)
        existing_items = list(sale.items.all())
        existing_items_by_id = {item.id: item for item in existing_items}

        is_details_only = False
        if len(items_data) == len(existing_items) and all(it.get('item_id') and int(it['item_id']) in existing_items_by_id for it in items_data):
            header_financial_unchanged = (
                (data.get('customer_id') is None or int(data['customer_id']) == (sale.customer_id or 0)) and
                (data.get('warehouse_id') is None or int(data['warehouse_id']) == (sale.warehouse_id or 0)) and
                (data.get('payment_method') is None or str(data['payment_method']) == str(sale.payment_method)) and
                (Decimal(str(data.get('discount', sale.discount))) == sale.discount) and
                (str(data.get('discount_type', sale.discount_type)) == str(sale.discount_type)) and
                (Decimal(str(data.get('adjustment_amount', sale.adjustment_amount))) == sale.adjustment_amount) and
                (Decimal(str(data.get('tax', sale.tax))) == sale.tax) and
                (data.get('cost_center_id') is None or str(data.get('cost_center_id')) == str(sale.cost_center_id or '')) and
                (data.get('price_list_id') is None or str(data.get('price_list_id')) == str(sale.price_list_id or '')) and
                (data.get('financial_category_id') is None or str(data.get('financial_category_id')) == str(sale.financial_category_id or '')) and
                (data.get('work_order_id') is None or str(data.get('work_order_id')) == str(sale.work_order_id or ''))
            )

            if header_financial_unchanged:
                lines_financial_unchanged = True
                for it in items_data:
                    orig_item = existing_items_by_id[int(it['item_id'])]
                    if int(it.get('product_id', orig_item.product_id)) != orig_item.product_id:
                        lines_financial_unchanged = False
                        break
                    if Decimal(str(it.get('quantity', orig_item.quantity))) != orig_item.quantity:
                        lines_financial_unchanged = False
                        break
                    if Decimal(str(it.get('unit_price', orig_item.unit_price))) != orig_item.unit_price:
                        lines_financial_unchanged = False
                        break
                    if Decimal(str(it.get('discount', orig_item.discount))) != orig_item.discount:
                        lines_financial_unchanged = False
                        break
                    it_wh = it.get('warehouse_id') or it.get('warehouse') or sale.warehouse_id
                    orig_wh = orig_item.warehouse_id or sale.warehouse_id
                    if it_wh and orig_wh and int(it_wh) != int(orig_wh):
                        lines_financial_unchanged = False
                        break

                if lines_financial_unchanged:
                    is_details_only = True

        if is_details_only:
            # قفل الفاتورة وتحديث التفاصيل في مكانها دون أي حركات مخزنية أو قيود محاسبية إضافية
            locked_sale = Sale.objects.select_for_update().get(id=sale.id)
            for it in items_data:
                clean_details = normalize_line_details(it.get('details', ''))
                SaleItem.objects.filter(id=it['item_id'], sale=locked_sale).update(details=clean_details)

            # تحديث الملاحظات إن وجدت دون التأثير على الحسابات
            if 'notes' in data and data['notes'] != locked_sale.notes:
                locked_sale.notes = data['notes']
                locked_sale.save(update_fields=['notes'])

            from core.services.document_dispatcher import DocumentDispatcher
            DocumentDispatcher.invalidate_attachment_cache(locked_sale)
            logger.info(f"✅ تم تحديث تفاصيل بنود الفاتورة {locked_sale.number} بنجاح في مكانها بدون أي تأثيرات مالية أو مخزنية")
            return locked_sale

        # درع حفظ التفاصيل قبل الحذف (Pre-Delete Snapshot Shield for Standard Updates)
        existing_items_details = {item.id: item.details for item in existing_items if item.details}
        fallback_details_by_product = {item.product_id: item.details for item in existing_items if item.details}

        # 0.3 قفل المنتجات والمخزون والعميل تصاعدياً لمنع الـ Deadlocks
        product_ids = sorted(list({int(it['product_id']) for it in items_data if it.get('product_id')}))
        if product_ids:
            from product.models import Product, Stock
            list(Product.objects.filter(id__in=product_ids).order_by('id').select_for_update())
            
            stock_pairs = set()
            for it in items_data:
                p_id = it.get('product_id')
                w_id = it.get('warehouse_id') or it.get('warehouse') or data.get('warehouse_id') or data.get('warehouse') or sale.warehouse_id
                if p_id and w_id:
                    stock_pairs.add((int(p_id), int(w_id)))
            
            sorted_stock_pairs = sorted(list(stock_pairs), key=lambda x: (x[0], x[1]))
            for p_id, w_id in sorted_stock_pairs:
                list(Stock.objects.filter(product_id=p_id, warehouse_id=w_id).select_for_update())

        # 0.3 التدقيق السعري وحوكمة الخصومات في التعديل
        subtotal_approx = sum(
            (Decimal(str(it.get('quantity', 0))) * Decimal(str(it.get('unit_price', 0)))) - Decimal(str(it.get('discount', 0)))
            for it in items_data
        )
        PricingSecurityValidator.validate_document_pricing(
            user=user,
            items_data=items_data,
            customer=sale.customer,
            price_list=data.get('price_list_id') or sale.price_list_id,
            currency=sale.currency,
            exchange_rate=sale.exchange_rate,
            discount=Decimal(str(data.get('discount', sale.discount))),
            discount_type=data.get('discount_type', sale.discount_type),
            payment_method=data.get('payment_method', sale.payment_method),
            subtotal=subtotal_approx,
            doc_type='sale'
        )

        # 1. إلغاء حركات المخزن القديمة للبنود الفيزيائية بدقة على مخزن كل بند
        restored_mv_ids = []
        movement_service = MovementService()
        for item in sale.items.all():
            if not item.product.is_service:
                wh_id = item.warehouse_id or sale.warehouse_id
                item_unit_cost = None
                if wh_id:
                    from product.models import Stock
                    st = Stock.objects.filter(product_id=item.product_id, warehouse_id=wh_id).first()
                    if st and st.average_cost and st.average_cost > Decimal('0.00'):
                        item_unit_cost = st.average_cost
                if item_unit_cost is None:
                    item_unit_cost = item.product.cost_price

                try:
                    restored_mv = movement_service.process_movement(
                        product_id=item.product.id,
                        quantity_change=item.quantity,  # موجب لاستعادة الكمية المصروفة
                        movement_type='in',
                        source_reference=f"SALE_EDIT_RESTORE_{item.id}",
                        idempotency_key=f'sale_{sale.id}_item_{item.id}_restore_{int(timezone.now().timestamp())}',
                        user=user,
                        unit_cost=item_unit_cost,
                        notes=f'تعديل فاتورة رقم {sale.number} - استرجاع كمية سابقة',
                        movement_date=sale.date,
                        warehouse_id=wh_id,
                        skip_accounting=True,
                    )
                    restored_mv_ids.append(restored_mv.id)
                except Exception as e:
                    logger.warning(f"⚠️ يتعذر استرجاع حركات مخزن البند {item.id}: {e}")

        # 2. تحديث بيانات الفاتورة الأساسية
        sale.date = data.get('date', sale.date)
        if 'customer_id' in data:
            sale.customer_id = data['customer_id']
        if 'warehouse_id' in data:
            sale.warehouse_id = data['warehouse_id']
        if 'payment_method' in data:
            sale.payment_method = data['payment_method']
        if 'discount' in data:
            sale.discount = Decimal(str(data['discount']))
        if 'discount_type' in data:
            sale.discount_type = data['discount_type']
        if 'adjustment_name' in data:
            sale.adjustment_name = data['adjustment_name']
        if 'adjustment_amount' in data:
            sale.adjustment_amount = Decimal(str(data['adjustment_amount']))
        if 'tax' in data:
            sale.tax = Decimal(str(data['tax']))
        if 'notes' in data:
            sale.notes = data['notes']
        if 'cost_center_id' in data or 'cost_center' in data:
            sale.cost_center_id = data.get('cost_center_id') or data.get('cost_center')
        if 'price_list_id' in data or 'price_list' in data:
            sale.price_list_id = data.get('price_list_id') or data.get('price_list')
        if 'financial_category_id' in data:
            sale.financial_category_id = data['financial_category_id']
        if 'work_order_id' in data:
            work_order_id = data['work_order_id']
            if work_order_id:
                from work_order.models import WorkOrder
                try:
                    wo = WorkOrder.objects.select_for_update().get(id=work_order_id)
                    if wo.status == 'cancelled':
                        raise ValidationError(f"لا يمكن ربط الفاتورة بأمر شغل ملغي ({wo.number}).")
                    if str(wo.customer_id) != str(sale.customer_id):
                        raise ValidationError(f"أمر الشغل ({wo.number}) لا يتبع العميل المحدد.")
                    sale.work_order_id = wo.id
                except WorkOrder.DoesNotExist:
                    raise ValidationError(f"أمر الشغل المحدد برقم {work_order_id} غير موجود.")
            else:
                sale.work_order_id = None
        sale.save()

        # 3. إزالة البنود القديمة وإضافة البنود الجديدة (مع استعادة التفاصيل من الدرع إن تم إغفالها)
        sale.items.all().delete()
        for item_data in items_data:
            line_id = int(item_data['item_id']) if item_data.get('item_id') and str(item_data['item_id']).isdigit() else None
            p_id = int(item_data.get('product_id', 0))
            if 'details' not in item_data or item_data.get('details') is None or item_data.get('details') == '':
                restored_details = existing_items_details.get(line_id) or fallback_details_by_product.get(p_id, '')
                if restored_details:
                    item_data['details'] = restored_details
            SaleService._add_sale_item(sale, item_data, user)

        # 4. إعادة حساب الإجماليات
        sale.refresh_from_db()
        SaleService._calculate_totals(sale)

        # 5. التحقق من ألا يقل الإجمالي الجديد عن الدفعات المرحّلة
        if sale.total < sale.amount_paid:
            raise ValidationError(f"إجمالي الفاتورة الجديد ({sale.total}) أقل من المبالغ المسددة سلفاً ({sale.amount_paid}). يرجى تسوية الدفعات أولاً.")

        # 6. تحديث حالة الدفع
        sale.update_payment_status()

        # 7. توليد قيد جديد بمفتاح تحديث فريد
        version_stamp = int(timezone.now().timestamp())
        try:
            update_key = AccountingGateway.generate_idempotency_key('sale', 'Sale', sale.id, f'update_v{version_stamp}')
            journal_entry = SaleService._create_sale_journal_entry(
                sale, user, idempotency_key=update_key
            )
            if journal_entry:
                sale.journal_entry = journal_entry
                sale.save(update_fields=['journal_entry'])
                if restored_mv_ids:
                    from product.models import StockMovement
                    StockMovement.objects.filter(id__in=restored_mv_ids).update(journal_entry=journal_entry)
        except Exception as e:
            logger.error(f"❌ فشل إنشاء القيد المحاسبي المعدل للفاتورة {sale.number}: {e}")
            raise ValidationError(f"فشل إنشاء القيد المحاسبي التعديلي: {e}")

        # 8. إنشاء حركات المخزون الجديدة
        try:
            SaleService._create_stock_movements(sale, user, version_stamp=version_stamp)
        except Exception as e:
            logger.error(f"❌ فشل إنشاء حركات المخزون المعدلة للفاتورة {sale.number}: {e}")
            raise ValidationError(f"فشل تحديث حركات المخزون المعدلة: {e}")

        # 9. تحديث حركة الأستاذ المساعد للعميل بالرقم والقيمة والقيد المحدّث
        if sale.customer:
            from financial.services.partner_subledger_service import PartnerSubledgerService
            PartnerSubledgerService.record_sale_invoice(sale, user)

        logger.info(f"✅ تم تعديل الفاتورة بنجاح: {sale.number}")
        return sale

    @staticmethod
    def _create_sale_journal_entry(sale, user, idempotency_key=None):
        """
        إنشاء القيد المحاسبي للفاتورة عبر AccountingGateway
        
        القيد:
        - مدين: العملاء (أو الخزينة/البنك إذا نقدي)
        - دائن: إيرادات المبيعات
        - مدين: تكلفة البضاعة المباعة
        - دائن: المخزون
        """
        try:
            from governance.services.accounting_gateway import JournalEntryLineData
            from financial.models import ChartOfAccounts
            from django.core.exceptions import ValidationError
            
            logger.info(f"🔍 بدء إنشاء القيد المحاسبي للفاتورة: {sale.number}")
            logger.info(f"   - العميل: {sale.customer.name} (ID: {sale.customer.id})")
            logger.info(f"   - طريقة الدفع: {sale.payment_method}")
            logger.info(f"   - الإجمالي: {sale.total}")
            
            # تحديد حساب المدين: يجب دائماً مدين حساب العميل في قيد الفاتورة
            # لضمان عدم حدوث تكرار لمديونية الخزينة (Double-Debit) وتكامل الحسابات
            if not sale.customer.financial_account:
                logger.info(
                    f"ℹ️ العميل '{sale.customer.name}' (ID: {sale.customer.id}) ليس لديه حساب محاسبي. "
                    f"سيتم إنشاؤه عبر CustomerService مباشرة."
                )
                try:
                    CustomerService.create_financial_account_for_customer(sale.customer)
                    sale.customer.refresh_from_db()
                except Exception as e:
                    logger.warning(f"⚠️ يتعذر إنشاء حساب العميل عبر الخدمة: {e}")
                    sale.customer.save()
                    sale.customer.refresh_from_db()
                
                # التحقق من نجاح الإنشاء
                if not sale.customer.financial_account:
                    from django.core.exceptions import ValidationError
                    error_msg = (
                        f"❌ فشل إنشاء حساب محاسبي للعميل '{sale.customer.name}' (ID: {sale.customer.id}). "
                        f"يرجى التأكد من:\n"
                        f"1. وجود حساب العملاء الرئيسي (10300)\n"
                        f"2. تفعيل AUTO_CREATE_CUSTOMER_ACCOUNTS في settings\n"
                        f"3. عدم وجود أخطاء في CustomerService.create_financial_account_for_customer()"
                    )
                    logger.error(error_msg)
                    raise ValidationError(error_msg)
            
            debit_account = sale.customer.financial_account
            logger.info(f"✅ استخدام حساب العميل للمديونية: {debit_account.code} - {debit_account.name}")

            
            # حساب تكلفة البضاعة المباعة (فقط للمنتجات المادية) بناءً على متوسط تكلفة مخزن كل سطر
            cost_of_goods_sold = Decimal('0')
            for item in sale.items.all():
                if item.product.is_service:
                    continue
                item_unit_cost = None
                wh_id = item.warehouse_id or sale.warehouse_id
                if wh_id:
                    from product.models import Stock
                    st = Stock.objects.filter(product_id=item.product_id, warehouse_id=wh_id).first()
                    if st and st.average_cost and st.average_cost > Decimal('0.00'):
                        item_unit_cost = st.average_cost
                if item_unit_cost is None:
                    item_unit_cost = item.product.cost_price or Decimal('0')
                if item_unit_cost == Decimal('0'):
                    logger.warning(f"⚠️ المنتج '{item.product.name}' ليس له سعر تكلفة - سيتم استخدام 0")
                cost_of_goods_sold += item_unit_cost * item.quantity
            
            logger.info(f"   - تكلفة البضاعة المباعة: {cost_of_goods_sold}")
            
            from financial.services.role_registry import AccountRoleRegistry

            # الحصول على الحسابات المطلوبة عبر سجل الأدوار المركزي
            sales_revenue_account = None
            try:
                sales_revenue_account = AccountRoleRegistry.get_account("SALES_REVENUE")
            except Exception:
                sales_revenue_account = ChartOfAccounts.objects.filter(code__in=['41100', '40100'], is_active=True).first()
            if not sales_revenue_account:
                error_msg = "❌ حساب إيرادات المبيعات غير موجود في دليل الحسابات. يرجى إنشاؤه أولاً."
                logger.error(error_msg)
                raise ValidationError(error_msg)

            # محاولة جلب حساب إيرادات الخدمات (41200 / 40200) - والارتداد لحساب المبيعات لو مش موجود
            services_revenue_account = ChartOfAccounts.objects.filter(code__in=['41200', '40200'], is_active=True).first() or sales_revenue_account

            cogs_account = None
            try:
                cogs_account = AccountRoleRegistry.get_account("COGS_EXPENSE")
            except Exception:
                cogs_account = ChartOfAccounts.objects.filter(code__in=['51100', '50100'], is_active=True).first()
            if not cogs_account:
                error_msg = "❌ حساب تكلفة البضاعة المباعة غير موجود في دليل الحسابات. يرجى إنشاؤه أولاً."
                logger.error(error_msg)
                raise ValidationError(error_msg)

            inventory_account = None
            try:
                inventory_account = AccountRoleRegistry.get_account("INVENTORY_GENERAL")
            except Exception:
                inventory_account = ChartOfAccounts.objects.filter(code__in=['11310', '10400'], is_active=True).first()
            if not inventory_account:
                error_msg = "❌ حساب المخزون غير موجود في دليل الحسابات. يرجى إنشاؤه أولاً."
                logger.error(error_msg)
                raise ValidationError(error_msg)

            # 1. جلب قائمة البنود وحساب الإجماليات الفرعية
            items_list = list(sale.items.select_related('product', 'cost_center').all())
            total_items_subtotal = sum(item.total for item in items_list)
            
            # صافي الإيراد الحقيقي (المجموع الفرعي مطروحاً منه الخصم)
            net_revenue_total = max(Decimal('0'), sale.subtotal - sale.discount)
            
            # نسبة توزيع الخصم العام بالتناسب مع كل بند لمنع تضخيم إيرادات مراكز التكلفة
            discount_ratio = (net_revenue_total / total_items_subtotal) if total_items_subtotal > Decimal('0') else Decimal('1')
            
            # 2. تجميع الإيرادات وتكلفة المبيعات حسب (حساب الإيراد / التكلفة، مركز التكلفة)
            revenue_groups = {}  # key: (account_code, cost_center_id) -> Decimal amount
            cogs_groups = {}     # key: (cogs_account_code, cost_center_id) -> Decimal amount
            total_cogs = Decimal('0')
            
            for item in items_list:
                effective_cc_id = item.cost_center_id or sale.cost_center_id
                item_net_rev = (item.total * discount_ratio).quantize(Decimal('0.01'))
                
                if item.product.is_service:
                    rev_code = services_revenue_account.code
                else:
                    rev_code = sales_revenue_account.code
                    # حساب تكلفة البضاعة المباعة للبند بناءً على مخزن البند الفعلي
                    item_unit_cost = None
                    wh_id = item.warehouse_id or sale.warehouse_id
                    if wh_id:
                        from product.models import Stock
                        st = Stock.objects.filter(product_id=item.product_id, warehouse_id=wh_id).first()
                        if st and st.average_cost and st.average_cost > Decimal('0.00'):
                            item_unit_cost = st.average_cost
                    if item_unit_cost is None:
                        item_unit_cost = item.product.cost_price or Decimal('0')

                    if item_unit_cost > Decimal('0'):
                        item_cogs = (item_unit_cost * item.quantity).quantize(Decimal('0.01'))
                        cogs_groups[effective_cc_id] = cogs_groups.get(effective_cc_id, Decimal('0')) + item_cogs
                        total_cogs += item_cogs
                
                group_key = (rev_code, effective_cc_id)
                revenue_groups[group_key] = revenue_groups.get(group_key, Decimal('0')) + item_net_rev
            
            # ضبط فروق التقريب في صافي الإيرادات
            sum_allocated_rev = sum(revenue_groups.values())
            rev_diff = net_revenue_total - sum_allocated_rev
            if rev_diff != Decimal('0') and revenue_groups:
                first_key = next(iter(revenue_groups))
                revenue_groups[first_key] += rev_diff
            
            # إعداد بيانات القيد باستخدام JournalEntryLineData
            lines = []
            customer_name = getattr(sale.customer, 'name', '')
            cust_suffix = f" - {customer_name}" if customer_name else ""

            from financial.services.accounting_integration_service import AccountingIntegrationService
            curr_code, rate, is_foreign = AccountingIntegrationService._get_document_currency_context(sale)
            to_func = AccountingIntegrationService._to_functional
            fx_kw = AccountingIntegrationService._fx_line_kwargs

            commercial_debit_total = Decimal('0.00')
            commercial_credit_total = Decimal('0.00')
            
            # مدين: العملاء / الخزينة / البنك (مثبّت على صافي المستحق بعد خصم WHT بالعملة الوظيفية)
            is_inst = getattr(sale, 'is_installment_sale', False)
            raw_target_foreign = Decimal(str((sale.contract_total if (is_inst and sale.contract_total) else sale.total) or 0))
            wht_active_flag = bool(getattr(sale, 'wht_active', False) and sale.wht_amount and sale.wht_amount > Decimal('0'))
            wht_foreign = Decimal(str(sale.wht_amount)) if wht_active_flag else Decimal('0.00')

            target_debit_foreign = max(Decimal('0.00'), raw_target_foreign - wht_foreign)
            stored_func_total = getattr(sale, 'contract_total_functional', None) if is_inst else getattr(sale, 'total_functional', None)
            if stored_func_total and Decimal(str(stored_func_total)) > Decimal('0.00') and not wht_active_flag:
                target_debit_func = Decimal(str(stored_func_total)).quantize(Decimal('0.01'))
            else:
                target_debit_func = to_func(target_debit_foreign, rate)

            if target_debit_func > Decimal('0'):
                lines.append(
                    JournalEntryLineData(
                        account_code=debit_account.code,
                        debit=target_debit_func,
                        credit=Decimal('0'),
                        description=f'مبيعات - فاتورة {sale.number}{cust_suffix}',
                        **fx_kw(curr_code, rate, is_foreign, foreign_debit=target_debit_foreign)
                    )
                )
                commercial_debit_total += target_debit_func
            
            # مدين: ضريبة الخصم والإضافة (WHT 1% محجوزة لدى العميل) إذا كانت مفعلة
            if getattr(sale, 'wht_active', False) and sale.wht_amount and sale.wht_amount > Decimal('0'):
                wht_account = None
                try:
                    wht_account = AccountRoleRegistry.get_account("CUSTOMER_WHT_RECEIVABLE")
                except Exception:
                    wht_account = ChartOfAccounts.objects.filter(code__in=['11520', '11500', '1150'], is_active=True).first()
                
                if not wht_account:
                    try:
                        wht_account = ChartOfAccounts.objects.create(
                            code='11520',
                            name='ضريبة أ.ت.ص مدينة (WHT)',
                            account_type='asset',
                            is_active=True
                        )
                    except Exception:
                        wht_account = None

                if wht_account:
                    wht_foreign = Decimal(str(sale.wht_amount))
                    wht_func = to_func(wht_foreign, rate)
                    lines.append(
                        JournalEntryLineData(
                            account_code=wht_account.code,
                            debit=wht_func,
                            credit=Decimal('0'),
                            description=f'ضريبة مخصومة ومحجوزة لدى الغير (WHT) - فاتورة {sale.number}{cust_suffix}',
                            **fx_kw(curr_code, rate, is_foreign, foreign_debit=wht_foreign)
                        )
                    )
                    commercial_debit_total += wht_func

            # دائن: ضريبة القيمة المضافة (VAT 14% مخرجات) إذا كانت مفعلة
            if getattr(sale, 'vat_active', False) and sale.tax and sale.tax > Decimal('0'):
                vat_account = None
                try:
                    vat_account = AccountRoleRegistry.get_account("VAT_OUTPUT")
                except Exception:
                    vat_account = ChartOfAccounts.objects.filter(code__in=['21310', '21300', '2130'], is_active=True).first()
                
                if not vat_account:
                    try:
                        vat_account = ChartOfAccounts.objects.create(
                            code='21310',
                            name='ضريبة القيمة المضافة مخرجات',
                            account_type='liability',
                            is_active=True
                        )
                    except Exception:
                        vat_account = None

                if vat_account:
                    vat_foreign = Decimal(str(sale.tax))
                    vat_func = to_func(vat_foreign, rate)
                    lines.append(
                        JournalEntryLineData(
                            account_code=vat_account.code,
                            debit=Decimal('0'),
                            credit=vat_func,
                            description=f'ضريبة القيمة المضافة مخرجات - فاتورة {sale.number}{cust_suffix}',
                            **fx_kw(curr_code, rate, is_foreign, foreign_credit=vat_foreign)
                        )
                    )
                    commercial_credit_total += vat_func
                else:
                    # في حالة تعذر إيجاد حساب الضريبة تضاف لأول سطر إيراد لضمان توازن القيد التام
                    if revenue_groups:
                        first_k = next(iter(revenue_groups))
                        revenue_groups[first_k] += sale.tax

            # دائن: فوائد تقسيط غير محققة (21400) في حالة البيع بالتقسيط
            if getattr(sale, 'is_installment_sale', False) and getattr(sale, 'markup_amount', Decimal('0.00')) > Decimal('0'):
                unearned_account = None
                try:
                    unearned_account = AccountRoleRegistry.get_account("INSTALLMENT_UNEARNED_INTEREST")
                except Exception:
                    unearned_account = ChartOfAccounts.objects.filter(code__in=['21400', '2140'], is_active=True).first()

                if not unearned_account:
                    try:
                        unearned_account = ChartOfAccounts.objects.create(
                            code='21400',
                            name='فوائد تقسيط غير محققة',
                            account_type='liability',
                            is_active=True
                        )
                    except Exception:
                        unearned_account = None

                if unearned_account:
                    markup_foreign = Decimal(str(sale.markup_amount))
                    markup_func = to_func(markup_foreign, rate)
                    lines.append(
                        JournalEntryLineData(
                            account_code=unearned_account.code,
                            debit=Decimal('0'),
                            credit=markup_func,
                            description=f'فوائد تقسيط غير محققة مؤجلة - فاتورة {sale.number}{cust_suffix}',
                            **fx_kw(curr_code, rate, is_foreign, foreign_credit=markup_foreign)
                        )
                    )
                    commercial_credit_total += markup_func

            # تجهيز سطور الإيرادات بالعملة الوظيفية ومواءمة فروق التقريب مع سطر العميل المثبّت
            adj_amt_foreign = Decimal(str(getattr(sale, 'adjustment_amount', 0) or 0))
            adj_func = to_func(abs(adj_amt_foreign), rate) if adj_amt_foreign != Decimal('0') else Decimal('0.00')

            revenue_entries = []
            for (rev_code, cc_id), rev_foreign in revenue_groups.items():
                if rev_foreign > Decimal('0'):
                    rev_func = to_func(rev_foreign, rate)
                    revenue_entries.append({
                        'rev_code': rev_code,
                        'cc_id': cc_id,
                        'foreign': rev_foreign,
                        'func': rev_func,
                    })
                    commercial_credit_total += rev_func

            # احتساب أثر التسوية المتوقع على توازن السطور التجارية قبل الإضافة
            expected_adj_credit = adj_func if adj_amt_foreign > Decimal('0') else Decimal('0.00')
            expected_adj_debit = adj_func if adj_amt_foreign < Decimal('0') else Decimal('0.00')
            imbalance = (commercial_debit_total + expected_adj_debit) - (commercial_credit_total + expected_adj_credit)
            if imbalance != Decimal('0.00') and abs(imbalance) <= Decimal('0.05') and revenue_entries:
                revenue_entries[0]['func'] += imbalance

            # دائن: سطور الإيرادات المفككة حسب كل مركز تكلفة
            for rev_item in revenue_entries:
                if rev_item['func'] > Decimal('0'):
                    is_srv = (rev_item['rev_code'] == services_revenue_account.code)
                    desc_type = 'مبيعات خدمات' if is_srv else 'مبيعات منتجات'
                    lines.append(
                        JournalEntryLineData(
                            account_code=rev_item['rev_code'],
                            debit=Decimal('0'),
                            credit=rev_item['func'],
                            description=f'{desc_type} - فاتورة {sale.number}{cust_suffix}',
                            cost_center=str(rev_item['cc_id']) if rev_item['cc_id'] else None,
                            **fx_kw(curr_code, rate, is_foreign, foreign_credit=rev_item['foreign'])
                        )
                    )
            
            # معالجة مبلغ التسوية (Adjustment Amount) إذا وجد
            if hasattr(sale, 'adjustment_amount') and sale.adjustment_amount and sale.adjustment_amount != Decimal('0'):
                adj_account = None
                try:
                    adj_account = AccountRoleRegistry.get_account("OTHER_INCOME_ACCOUNT" if sale.adjustment_amount > 0 else "OTHER_EXPENSE_ACCOUNT")
                except Exception:
                    adj_account = ChartOfAccounts.objects.filter(code__in=['42000', '52000'], is_active=True).first()
                
                if adj_account:
                    if sale.adjustment_amount > 0:
                        lines.append(JournalEntryLineData(
                            account_code=adj_account.code,
                            debit=Decimal('0'),
                            credit=adj_func,
                            description=f'{sale.adjustment_name or "تسوية مضافة"} - فاتورة {sale.number}{cust_suffix}',
                            **fx_kw(curr_code, rate, is_foreign, foreign_credit=abs(adj_amt_foreign))
                        ))
                    else:
                        lines.append(JournalEntryLineData(
                            account_code=adj_account.code,
                            debit=adj_func,
                            credit=Decimal('0'),
                            description=f'{sale.adjustment_name or "تسوية مخصومة"} - فاتورة {sale.number}{cust_suffix}',
                            **fx_kw(curr_code, rate, is_foreign, foreign_debit=abs(adj_amt_foreign))
                        ))

            # حماية Double-COGS Guard: مدين ودائن قيد التكلفة فقط إذا لم تكن البضاعة مسلمة مسبقاً بإذن تسليم
            is_pre_delivered = bool(sale.delivery_note_id or (sale.sales_order and sale.sales_order.delivery_notes.filter(status='DELIVERED').exists()))
            is_supply_contract = getattr(sale, 'is_installment_sale', False) and (
                getattr(sale, 'plan_type', '') == 'SUPPLY_CONTRACT' or
                (hasattr(sale, 'installment_plan') and getattr(sale.installment_plan, 'plan_type', '') == 'SUPPLY_CONTRACT')
            )
            if not is_pre_delivered and not is_supply_contract and total_cogs > Decimal('0'):
                for cc_id, cogs_amt in cogs_groups.items():
                    if cogs_amt > Decimal('0'):
                        lines.append(
                            JournalEntryLineData(
                                account_code=cogs_account.code,
                                debit=cogs_amt,
                                credit=Decimal('0'),
                                description=f'تكلفة مبيعات - فاتورة {sale.number}{cust_suffix}',
                                cost_center=str(cc_id) if cc_id else None
                            )
                        )
                lines.append(
                    JournalEntryLineData(
                        account_code=inventory_account.code,
                        debit=Decimal('0'),
                        credit=total_cogs,
                        description=f'تكلفة مبيعات مخزون - فاتورة {sale.number}{cust_suffix}'
                    )
                )
            
            if not lines:
                logger.info(f"الفاتورة {sale.number} بقيمة صفري، لا يتطلب قيد محاسبي.")
                return None
            
            # إنشاء القيد عبر AccountingGateway (مع الحوكمة الكاملة)
            gateway = AccountingGateway()
            entry_idem_key = idempotency_key if idempotency_key else AccountingGateway.generate_idempotency_key('sale', 'Sale', sale.id, 'create')
            journal_entry = gateway.create_journal_entry(
                source_module='sale',
                source_model='Sale',
                source_id=sale.id,
                lines=lines,
                idempotency_key=entry_idem_key,
                user=user,
                entry_type='sales_invoice',
                description=f'فاتورة مبيعات رقم {sale.number} - {sale.customer.name}',
                reference=sale.number,
                date=sale.date
            )
            
            logger.info(f"✅ تم إنشاء القيد المحاسبي: {journal_entry.number} للفاتورة: {sale.number}")
            return journal_entry
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء القيد المحاسبي للفاتورة {sale.number}: {str(e)}")
            raise

    @staticmethod
    def _create_stock_movements(sale, user, version_stamp=None):
        """
        إنشاء حركات المخزون للفاتورة عبر MovementService
        
        ملاحظة: لا نستخدم document_number هنا لأن AccountingGateway يفترض أن أي
        حركة لها document_number هي فاتورة مشتريات ويحاول البحث عن المورد
        """
        try:
            movement_service = MovementService()
            
            for item in sale.items.all():
                # تخطي الخدمات - لا تولد حركات مخزنية
                if item.product.is_service:
                    logger.info(f"ℹ️ تخطي بند الخدمة: {item.product.name} من حركة المخزون")
                    continue
                wh_id = item.warehouse_id or sale.warehouse_id
                item_unit_cost = None
                if wh_id:
                    from product.models import Stock
                    st = Stock.objects.filter(product_id=item.product_id, warehouse_id=wh_id).first()
                    if st and st.average_cost and st.average_cost > Decimal('0.00'):
                        item_unit_cost = st.average_cost
                if item_unit_cost is None:
                    item_unit_cost = item.product.cost_price

                # إنشاء الحركة عبر MovementService (مع الحوكمة الكاملة)
                item_idem_key = AccountingGateway.generate_idempotency_key('product', 'StockMovement', item.id, f'sale_{sale.id}_out' if not version_stamp else f'sale_{sale.id}_v{version_stamp}')
                movement = movement_service.process_movement(
                    product_id=item.product.id,
                    quantity_change=-item.quantity,  # Negative for outbound
                    movement_type='out',
                    source_reference=f"SALE_ITEM_{item.id}",
                    idempotency_key=item_idem_key,
                    user=user,
                    unit_cost=item_unit_cost,
                    document_number=sale.number,
                    notes=f'مبيعات - فاتورة رقم {sale.number}',
                    movement_date=sale.date,
                    warehouse_id=wh_id if wh_id else None,
                    skip_accounting=True,
                    existing_journal_entry=getattr(sale, 'journal_entry', None),
                )
                
                logger.info(f"✅ تم إنشاء حركة مخزون: {movement.id} للبند: {item.product.name}")
                
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء حركات المخزون للفاتورة {sale.number}: {str(e)}")
            raise

    @staticmethod
    @transaction.atomic
    def process_payment(sale, payment_data, user):
        """
        معالجة دفعة على فاتورة مبيعات
        
        Args:
            sale: الفاتورة
            payment_data: بيانات الدفعة
            user: المستخدم
            
        Returns:
            SalePayment: الدفعة المنشأة
        """
        try:
            # 0. قفل صف الفاتورة في قاعدة البيانات والتحقق من المتبقي للتزامن
            locked_sale = Sale.objects.select_for_update().get(pk=sale.pk)
            amount = Decimal(payment_data['amount'])

            if amount <= Decimal('0'):
                raise ValidationError("مبلغ الدفعة يجب أن يكون أكبر من صفر")

            remaining = locked_sale.amount_due
            if remaining <= Decimal('0'):
                raise ValidationError(f"الفاتورة {locked_sale.number} مسددة بالكامل بالفعل ولا توجد مبالغ متبقية للدفع.")

            if amount > remaining:
                raise ValidationError(f"مبلغ الدفعة ({amount} ج.م) يتجاوز المبلغ المتبقي على الفاتورة ({remaining:.2f} ج.م).")

            sale = locked_sale
            pm = payment_data.get('payment_method', 'cash')

            # معالجة خاصة للخصم المباشر من الرصيد المسبق للعميل
            if pm == 'PREPAID_BALANCE':
                from customer.services.customer_allocation_audit_service import CustomerAllocationAuditService
                audit = CustomerAllocationAuditService.allocate_customer_prepaid_balance_to_sale(
                    sale=sale,
                    amount_to_allocate=amount,
                    user=user
                )
                sale.update_payment_status()
                prepaid_payment = sale.payments.filter(source_type='PREPAID_BALANCE').order_by('-created_at').first()
                if prepaid_payment:
                    return prepaid_payment

            # البحث عن الحساب المالي كـ ForeignKey
            fin_acc = None
            if pm and str(pm).isdigit():
                from financial.models import ChartOfAccounts
                fin_acc = ChartOfAccounts.objects.filter(code=str(pm), is_active=True).first()

            if not fin_acc:
                from financial.services.account_helper import AccountHelperService
                fin_acc = AccountHelperService.get_default_cash_account()

            # العملات المتعددة
            from financial.models import Currency
            from financial.services.exchange_rate_service import ExchangeRateService

            pmt_curr = fin_acc.currency if (fin_acc and fin_acc.currency) else (sale.currency or None)
            if not pmt_curr:
                func_curr_obj = ExchangeRateService.get_functional_currency()
                if isinstance(func_curr_obj, Currency):
                    pmt_curr = func_curr_obj
                else:
                    curr_code = getattr(func_curr_obj, 'code', 'EGP')
                    pmt_curr = Currency.objects.filter(code=curr_code).first()
            elif not isinstance(pmt_curr, Currency):
                curr_code = getattr(pmt_curr, 'code', 'EGP')
                pmt_curr = Currency.objects.filter(code=curr_code).first()
            
            inv_curr_obj = sale.currency
            inv_code = inv_curr_obj.code if (inv_curr_obj and inv_curr_obj.code) else 'EGP'
            inv_rate = getattr(sale, 'exchange_rate', Decimal('1.000000')) or Decimal('1.000000')
            treasury_code = fin_acc.currency_code if fin_acc else 'EGP'

            raw_rate = payment_data.get('payment_exchange_rate')
            if raw_rate:
                try:
                    pmt_rate = Decimal(str(raw_rate))
                except Exception:
                    pmt_rate = Decimal('1.000000')
            elif pmt_curr and not getattr(pmt_curr, 'is_functional', True):
                pmt_rate = Decimal(str(ExchangeRateService.get_rate(pmt_curr) or 1.0))
            elif inv_curr_obj and not getattr(inv_curr_obj, 'is_functional', True):
                # When settling a foreign-currency invoice from a functional-currency treasury
                # without an explicit settlement rate, use the invoice exchange rate (or current market rate)
                pmt_rate = Decimal(str(inv_rate if inv_rate > Decimal('0') else (ExchangeRateService.get_rate(inv_curr_obj) or 1.0)))
            else:
                pmt_rate = Decimal('1.000000')

            settlement = ExchangeRateService.calculate_payment_settlement(
                invoice_amount=amount,
                invoice_currency_code=inv_code,
                invoice_rate=inv_rate,
                payment_currency_code=treasury_code,
                settlement_rate=pmt_rate,
            )

            paid_curr_amt = settlement['amount_paid_currency']
            func_amt = settlement['amount_functional']

            idem_key = payment_data.get('idempotency_key')
            if idem_key:
                existing = SalePayment.objects.filter(idempotency_key=idem_key).first()
                if existing:
                    logger.warning(f"⚠️ تم رصد طلب دفع مكرر بنفس المفتاح {idem_key} - إعادة الدفعة القائمة #{existing.id}")
                    return existing

            # 1. إنشاء الدفعة
            payment = SalePayment.objects.create(
                sale=sale,
                amount=amount,
                payment_method=pm if pm else (fin_acc.code if fin_acc else 'cash'),
                financial_account=fin_acc,
                payment_currency=pmt_curr,
                payment_exchange_rate=pmt_rate,
                amount_paid_currency=paid_curr_amt,
                amount_functional=func_amt,
                amount_settled_invoice_currency=settlement['settled_invoice_amt'],
                realized_fx_difference=settlement['realized_fx_difference'],
                idempotency_key=idem_key,
                payment_date=payment_data.get('payment_date', timezone.localdate()),
                notes=payment_data.get('notes', ''),
                status='draft',
                created_by=user
            )
            
            logger.info(f"✅ تم إنشاء دفعة: {payment.id} للفاتورة: {sale.number}")
            
            # فحص حوكمة الإيداع في الخزينة (Zero-Trust Treasury RBAC)
            can_post_deposit = True
            if fin_acc and (getattr(fin_acc, 'is_cash_account', False) or getattr(fin_acc, 'is_bank_account', False)):
                from financial.services.treasury_security_service import TreasurySecurityService
                if not TreasurySecurityService.can_user_deposit(user, fin_acc.id):
                    can_post_deposit = False
                    logger.warning(f"⚠️ تعذر الترحيل التلقائي لدفعة المبيعات {sale.number} لعدم توفر صلاحية الإيداع في الحساب {fin_acc.code}")

            # 2. إنشاء القيد المحاسبي للدفعة عبر AccountingIntegrationService
            if can_post_deposit:
                journal_entry = SaleService._create_payment_journal_entry(payment, user)
                if journal_entry:
                    payment.financial_transaction = journal_entry
                    payment.financial_status = "synced"
                    payment.status = 'posted'
                    payment.posted_at = timezone.now()
                    payment.posted_by = user
                    payment.save(update_fields=['financial_transaction', 'financial_status', 'status', 'posted_at', 'posted_by'])
                    logger.info(f"✅ تم ترحيل الدفعة: {payment.id}")

                # 3. تسجيل في الأستاذ المساعد
                from financial.services.partner_subledger_service import PartnerSubledgerService
                PartnerSubledgerService.record_payment_settlement(payment, "customer", user)

                # 4. تطبيق التعديل التفاضلي لرصيد العميل
                if sale.customer:
                    from financial.services.partner_balance_service import PartnerBalanceService
                    PartnerBalanceService.apply_settlement_delta(
                        partner_type="customer",
                        partner_id=sale.customer.id,
                        settled_invoice_amount=payment.amount_settled_invoice_currency,
                        invoice_rate=getattr(sale, "exchange_rate", Decimal("1.000000")) or Decimal("1.000000"),
                        is_addition=False
                    )
            
            # 5. تحديث حالة الدفع للفاتورة
            sale.update_payment_status()
            
            return payment
            
        except Exception as e:
            logger.error(f"❌ خطأ في معالجة الدفعة للفاتورة {sale.number}: {str(e)}")
            raise

    @staticmethod
    def _create_payment_journal_entry(payment, user):
        """
        إنشاء القيد المحاسبي للدفعة عبر AccountingIntegrationService (Single Source of Truth)
        """
        try:
            # الدفعات المخصومة من الرصيد المسبق يتم ترحيل قيودها عبر خدمة التخصيص
            if payment.source_type == 'PREPAID_BALANCE' or payment.payment_method == 'PREPAID_BALANCE':
                return None

            from financial.services.accounting_integration_service import AccountingIntegrationService
            journal_entry = AccountingIntegrationService.create_payment_journal_entry(
                payment=payment,
                payment_type='sale_payment',
                user=user
            )
            return journal_entry
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء القيد المحاسبي لدفعة المبيعات {payment.id}: {str(e)}")
            raise
            
            logger.info(f"✅ تم إنشاء القيد المحاسبي: {journal_entry.number} للدفعة: {payment.id}")
            return journal_entry
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء القيد المحاسبي للدفعة {payment.id}: {str(e)}")
            raise

    @staticmethod
    @transaction.atomic
    def create_return(sale, return_data, user):
        """
        إنشاء مرتجع مبيعات
        
        Args:
            sale: الفاتورة الأصلية
            return_data: بيانات المرتجع
            user: المستخدم
            
        Returns:
            SaleReturn: المرتجع المنشأ
        """
        try:
            # 1. إنشاء المرتجع
            # Support both 'date' and 'return_date' for backward compatibility
            return_date = return_data.get('date') or return_data.get('return_date', timezone.localdate())
            
            return_wh = return_data.get('warehouse') or return_data.get('warehouse_id') or getattr(sale, 'warehouse', None)
            if isinstance(return_wh, (int, str)) and str(return_wh).isdigit():
                from product.models import Warehouse
                return_wh = Warehouse.objects.filter(id=int(return_wh)).first()

            sale_return = SaleReturn.objects.create(
                sale=sale,
                date=return_date,
                warehouse=return_wh,
                subtotal=Decimal('0'),
                discount=Decimal('0'),
                tax=Decimal('0'),
                total=Decimal('0'),
                status='confirmed',
                notes=return_data.get('notes', ''),
                created_by=user
            )
            
            logger.info(f"✅ تم إنشاء مرتجع: {sale_return.number} للفاتورة: {sale.number}")
            
            # 2. إضافة بنود المرتجع
            items_data = return_data.get('items', [])
            for item_data in items_data:
                SaleService._add_return_item(sale_return, item_data, user)
            
            # 3. حساب الإجمالي
            sale_return.refresh_from_db()
            total = sum(item.total for item in sale_return.items.all())
            sale_return.total = total
            sale_return.subtotal = total
            sale_return.save(update_fields=['total', 'subtotal'])
            
            # 4. إنشاء القيد المحاسبي للمرتجع
            journal_entry = SaleService._create_return_journal_entry(sale_return, user)
            if journal_entry:
                sale_return.journal_entry = journal_entry
                sale_return.save(update_fields=['journal_entry'])
            
            # 5. إنشاء حركات المخزون (إرجاع)
            SaleService._create_return_stock_movements(sale_return, user)
            
            # 6. تحديث حالة الدفع للفاتورة
            sale.update_payment_status()
            
            logger.info(f"✅ تم إنشاء المرتجع بنجاح: {sale_return.number}")
            return sale_return
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء المرتجع للفاتورة {sale.number}: {str(e)}")
            raise

    @staticmethod
    def _add_return_item(sale_return, item_data, user):
        """
        إضافة بند للمرتجع
        """
        from sale.models import SaleItem

        sale_item = SaleItem.objects.select_for_update().get(
            id=item_data['sale_item_id'],
            sale=sale_return.sale,
        )
        qty = Decimal(str(item_data['quantity']))
        if qty <= 0:
            raise ValidationError("الكمية المرتجعة يجب أن تكون أكبر من الصفر.")

        already_returned = (
            SaleReturnItem.objects.filter(sale_item=sale_item)
            .exclude(sale_return__status='cancelled')
            .exclude(sale_return=sale_return)
            .aggregate(total=Sum('quantity'))['total']
            or Decimal('0')
        )
        remaining_qty = Decimal(str(sale_item.quantity)) - Decimal(str(already_returned))
        if qty > remaining_qty:
            raise ValidationError(
                f"الكمية المرتجعة ({qty}) تتجاوز الكمية المتبقية القابلة للإرجاع ({remaining_qty}) للصنف {sale_item.product.name}."
            )
        item_tax_rate = sale_item.tax_rate or Decimal('0')
        item_is_taxable = sale_item.is_taxable
        item_tax_amount = (qty * (sale_item.tax_amount / sale_item.quantity)) if (sale_item.quantity and sale_item.quantity > 0) else Decimal('0')
        
        # استنتاج مخزن بند الإرجاع
        item_warehouse_id = item_data.get('warehouse_id') or item_data.get('warehouse')
        if not item_warehouse_id:
            item_warehouse_id = getattr(sale_item, 'warehouse_id', None) or getattr(sale_return, 'warehouse_id', None) or getattr(sale_return.sale, 'warehouse_id', None)

        item = SaleReturnItem.objects.create(
            sale_return=sale_return,
            sale_item=sale_item,
            product=sale_item.product,
            warehouse_id=item_warehouse_id,
            quantity=qty,
            unit_price=Decimal(str(item_data['unit_price'])),
            discount=Decimal(str(item_data.get('discount', 0))),
            tax_rate=item_tax_rate,
            tax_amount=item_tax_amount.quantize(Decimal('0.01')),
            is_taxable=item_is_taxable,
            total=qty * Decimal(str(item_data['unit_price'])) - Decimal(str(item_data.get('discount', 0))),
            reason=item_data.get('reason', 'مرتجع')
        )
        logger.info(f"✅ تم إضافة بند مرتجع: {item.product.name}")
        return item

    @staticmethod
    def _create_return_journal_entry(sale_return, user):
        """
        إنشاء القيد المحاسبي للمرتجع (عكس قيد المبيعات)
        """
        try:
            from governance.services.accounting_gateway import JournalEntryLineData
            from financial.models import ChartOfAccounts
            from financial.services.role_registry import AccountRoleRegistry, AccountRoleNames
            
            sale = sale_return.sale
            
            # تحديد حساب الدائن حسب طريقة الدفع الأصلية
            if sale.payment_method == 'cash':
                credit_account_code = AccountRoleRegistry.get_account_code("DEFAULT_CASH_DRAWER")
            elif sale.payment_method == 'bank_transfer':
                credit_account_code = AccountRoleRegistry.get_account_code("DEFAULT_BANK_ACCOUNT")
            else:
                # حساب العميل - التأكد من وجود الحساب المحاسبي
                if not sale.customer.financial_account:
                    # استدعاء الـ signal لإنشاء الحساب (Single Source of Truth)
                    logger.warning(
                        f"العميل '{sale.customer.name}' ليس لديه حساب محاسبي. "
                        f"سيتم إنشاؤه تلقائياً عبر signal."
                    )
                    sale.customer.save()  # Trigger post_save signal
                    sale.customer.refresh_from_db()
                    
                    # التحقق من نجاح الإنشاء
                    if not sale.customer.financial_account:
                        raise ValidationError(
                            f"فشل إنشاء حساب محاسبي للعميل '{sale.customer.name}'. "
                            f"يرجى التواصل مع الدعم الفني."
                        )
                
                if sale.customer.financial_account:
                    credit_account_code = sale.customer.financial_account.code
                else:
                    credit_account_code = '10300'  # حساب العملاء الرئيسي
                    logger.warning(f"استخدام حساب العملاء الرئيسي للعميل {sale.customer.name}")
            
            # حساب تكلفة البضاعة المرتجعة (فقط للمنتجات المادية) بناءً على متوسط تكلفة مخزن كل بند
            cost_of_goods_returned = Decimal('0')
            for item in sale_return.items.all():
                if item.product.is_service:
                    continue
                wh_id = item.warehouse_id or (item.sale_item.warehouse_id if item.sale_item else None) or sale_return.warehouse_id or (sale_return.sale.warehouse_id if sale_return.sale else None)
                item_unit_cost = None
                if wh_id:
                    from product.models import Stock
                    st = Stock.objects.filter(product_id=item.product_id, warehouse_id=wh_id).first()
                    if st and st.average_cost and st.average_cost > Decimal('0.00'):
                        item_unit_cost = st.average_cost
                if item_unit_cost is None:
                    item_unit_cost = item.product.cost_price or Decimal('0')
                cost_of_goods_returned += item_unit_cost * item.quantity
            
            # تقسيم الإرجاع بالتناسب بين المنتجات والخدمات
            physical_return = Decimal('0')
            service_return = Decimal('0')
            for item in sale_return.items.all():
                if item.product.is_service:
                    service_return += item.total
                else:
                    physical_return += item.total
                    
            total_items_return = physical_return + service_return
            if total_items_return > 0:
                physical_ratio = physical_return / total_items_return
                service_ratio = service_return / total_items_return
            else:
                physical_ratio = Decimal('1')
                service_ratio = Decimal('0')
                
            from financial.services.accounting_integration_service import AccountingIntegrationService
            curr_code, rate, is_foreign = AccountingIntegrationService._get_document_currency_context(sale)
            to_func = AccountingIntegrationService._to_functional
            fx_kw = AccountingIntegrationService._fx_line_kwargs

            return_total_foreign = Decimal(str(sale_return.total or 0))
            return_total_func = to_func(return_total_foreign, rate)
            physical_return_total = (return_total_foreign * physical_ratio).quantize(Decimal('0.01'))
            service_return_total = (return_total_foreign - physical_return_total).quantize(Decimal('0.01'))
            physical_return_func = (return_total_func * physical_ratio).quantize(Decimal('0.01'))
            service_return_func = (return_total_func - physical_return_func).quantize(Decimal('0.01'))
            
            # إعداد بيانات القيد باستخدام JournalEntryLineData
            lines = []

            sales_rev_code = AccountRoleRegistry.get_account_code("SALES_REVENUE_ACCOUNT")

            # مدين: إيرادات المبيعات (عكس) للرصيد المادي
            if physical_return_func > 0:
                lines.append(
                    JournalEntryLineData(
                        account_code=sales_rev_code,
                        debit=physical_return_func,
                        credit=Decimal('0'),
                        description=f'عكس مبيعات منتجات - مرتجع {sale_return.number}',
                        **fx_kw(curr_code, rate, is_foreign, foreign_debit=physical_return_total)
                    )
                )

            # مدين: إيرادات الخدمات (عكس) للرصيد الخدمي
            if service_return_func > 0:
                try:
                    services_revenue_account_code = ChartOfAccounts.objects.get(code='40200', is_active=True).code
                except ChartOfAccounts.DoesNotExist:
                    services_revenue_account_code = '40100'
                
                lines.append(
                    JournalEntryLineData(
                        account_code=services_revenue_account_code,
                        debit=service_return_func,
                        credit=Decimal('0'),
                        description=f'عكس مبيعات خدمات - مرتجع {sale_return.number}',
                        **fx_kw(curr_code, rate, is_foreign, foreign_debit=service_return_total)
                    )
                )

            # دائن: العملاء/الخزينة/البنك (عكس)
            lines.append(
                JournalEntryLineData(
                    account_code=credit_account_code,
                    debit=Decimal('0'),
                    credit=return_total_func,
                    description=f'مرتجع - فاتورة {sale.number}',
                    **fx_kw(curr_code, rate, is_foreign, foreign_credit=return_total_foreign)
                )
            )

            # قيد تكلفة ومخزون للمرتجع (فقط للمنتجات المادية وعند وجود تكلفة بضاعة مرتجعة)
            if cost_of_goods_returned > 0:
                inv_code = AccountRoleRegistry.get_account_code("INVENTORY_CONTROL_ACCOUNT")
                cogs_code = AccountRoleRegistry.get_account_code("COGS_EXPENSE_ACCOUNT")
                lines.append(
                    JournalEntryLineData(
                        account_code=inv_code,
                        debit=cost_of_goods_returned,
                        credit=Decimal('0'),
                        description=f'إرجاع مخزون - مرتجع {sale_return.number}'
                    )
                )
                lines.append(
                    JournalEntryLineData(
                        account_code=cogs_code,
                        debit=Decimal('0'),
                        credit=cost_of_goods_returned,
                        description=f'عكس تكلفة البضاعة - مرتجع {sale_return.number}'
                    )
                )
            
            # إنشاء القيد عبر AccountingGateway
            gateway = AccountingGateway()
            journal_entry = gateway.create_journal_entry(
                source_module='sale',
                source_model='SaleReturn',
                source_id=sale_return.id,
                lines=lines,
                idempotency_key=f'sale_return_{sale_return.id}_journal_entry',
                user=user,
                entry_type='sales_return',
                description=f'مرتجع مبيعات رقم {sale_return.number} - فاتورة {sale.number}',
                reference=sale_return.number,
                date=sale_return.date
            )
            
            logger.info(f"✅ تم إنشاء القيد المحاسبي: {journal_entry.number} للمرتجع: {sale_return.number}")
            return journal_entry
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء القيد المحاسبي للمرتجع {sale_return.number}: {str(e)}")
            raise

    @staticmethod
    def _create_return_stock_movements(sale_return, user):
        """
        إنشاء حركات المخزون للمرتجع (إرجاع للمخزن)
        
        ملاحظة: لا نستخدم document_number هنا لأن AccountingGateway يفترض أن أي
        حركة لها document_number هي فاتورة مشتريات ويحاول البحث عن المورد
        """
        try:
            movement_service = MovementService()
            
            for item in sale_return.items.all():
                # تخطي الخدمات - لا تولد حركات إرجاع مخزنية
                if item.product.is_service:
                    logger.info(f"ℹ️ تخطي بند الخدمة: {item.product.name} من حركة إرجاع المخزون")
                    continue
                
                # تحديد المخزن المستهدف للإرجاع
                target_wh_id = item.warehouse_id or (item.sale_item.warehouse_id if item.sale_item else None) or sale_return.warehouse_id or (sale_return.sale.warehouse_id if sale_return.sale else None)
                
                # إنشاء الحركة عبر MovementService (مع الحوكمة الكاملة)
                movement = movement_service.process_movement(
                    product_id=item.product.id,
                    quantity_change=item.quantity,  # Positive for inbound
                    movement_type='in',
                    source_reference=f"RETURN_ITEM_{item.id}",
                    idempotency_key=f'sale_return_{sale_return.id}_item_{item.id}_movement',
                    user=user,
                    unit_cost=item.product.cost_price,
                    document_number=None,
                    notes=f'مرتجع مبيعات - فاتورة {sale_return.sale.number}',
                    movement_date=sale_return.date,
                    warehouse_id=target_wh_id,
                    skip_accounting=True,
                    existing_journal_entry=getattr(sale_return, 'journal_entry', None),
                )
                
                logger.info(f"✅ تم إنشاء حركة مخزون (إرجاع): {movement.id}")
                
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء حركات المخزون للمرتجع {sale_return.number}: {str(e)}")
            raise

    @staticmethod
    @transaction.atomic
    def delete_sale(sale, user):
        """
        حذف فاتورة مبيعات مع التراجع عن جميع العمليات
        
        Args:
            sale: الفاتورة المراد حذفها
            user: المستخدم
        """
        # 0.1 قفل الملكية الصارم في الحذف (Strict Mutation Lock)
        is_owner = (sale.created_by_id == user.id) or (sale.salesman_id == user.id)
        has_all_perms = user.is_superuser or getattr(user, 'is_admin', False) or user.has_perm('sale.view_all_sales')
        if not is_owner and not has_all_perms:
            raise PermissionDenied("غير مصرح لك بحذف فاتورة مسجلة بواسطة مستخدم آخر.")

        # 0.2 حراسة مسار الإنتاج (Production In-Progress Lock)
        if sale.work_order_id and sale.work_order:
            wo_status = getattr(sale.work_order, 'status', None)
            if wo_status in ['in_progress', 'completed']:
                has_prod_override = user.is_superuser or getattr(user, 'is_admin', False) or user.has_perm('sale.override_production_lock')
                if not has_prod_override:
                    raise ValidationError(
                        f"لا يمكن حذف الفاتورة رقم {sale.number} لأن أمر الشغل المرتبط ({sale.work_order.number}) في مرحلة التشغيل الفعلي ({sale.work_order.get_status_display()})."
                    )

        # 0.3 حراسة المدفوعات والمرتجعات
        if sale.payments.filter(status='posted').exists():
            raise ValidationError("عفواً، لا يمكن حذف هذه الفاتورة لوجود مدفوعات مرحلة مرتبطة بها. يرجى إلغاء المدفوعات أولاً.")

        if sale.returns.filter(status='confirmed').exists():
            raise ValidationError("عفواً، لا يمكن حذف هذه الفاتورة لوجود مرتجعات مبيعات مؤكدة مرتبطة بها.")

        try:
            customer = sale.customer
            # 1. حذف القيد المحاسبي بأسرع طريقة وفك الارتباط
            if sale.journal_entry_id:
                try:
                    from financial.models import JournalEntry, FinancialPostingReference
                    je_id = sale.journal_entry_id
                    # فك ارتباط القيد بالفاتورة لتجنب الفحص الدائري
                    Sale.objects.filter(pk=sale.pk).update(journal_entry=None)
                    sale.journal_entry = None
                    
                    FinancialPostingReference.objects.filter(journal_entry_id=je_id).delete()
                    je = JournalEntry.objects.filter(pk=je_id).first()
                    if je:
                        je._allow_lock_operation = True
                        JournalEntry.objects.filter(pk=je_id).update(status='draft', is_locked=False)
                        je.status = 'draft'
                        # حذف بنود القيد دفعة واحدة لتسريع الحذف
                        je.lines.all().delete()
                        je.delete()
                    logger.info(f"✅ تم حذف القيد المحاسبي للفاتورة: {sale.number}")
                except Exception as e:
                    logger.warning(f"فشل حذف القيد المحاسبي: {str(e)}")
            
            # 2. استعادة رصيد المخزون بحذف حركات الصرف (الـ signal تعيد المخزون تلقائياً)
            is_supply_contract = getattr(sale, 'is_installment_sale', False) and (
                getattr(sale, 'plan_type', '') == 'SUPPLY_CONTRACT' or
                (hasattr(sale, 'installment_plan') and getattr(sale.installment_plan, 'plan_type', '') == 'SUPPLY_CONTRACT')
            )
            if not sale.delivery_note_id and not is_supply_contract:
                from product.models import StockMovement
                # استخدام الفهرس المزدوج السريع (document_type, document_number)
                movements = list(StockMovement.objects.filter(
                    document_type='sale',
                    document_number=sale.number
                ).select_related('product', 'warehouse'))
                
                if not movements:
                    item_ids = list(sale.items.values_list('id', flat=True))
                    movements = list(StockMovement.objects.filter(
                        reference_number__in=[f"SALE_ITEM_{item_id}" for item_id in item_ids]
                    ).select_related('product', 'warehouse'))
                
                for movement in movements:
                    movement.delete()
                
                if movements:
                    logger.info(f"✅ تم حذف {len(movements)} حركة مخزون واستعادة رصيد المخزون للفاتورة: {sale.number}")

            # 3. تسوية الكميات المفوترة على أمر البيع المرتبط إن وجد
            if sale.sales_order_id:
                from sale.services.sales_service import SalesService
                billed_items = []
                for it in sale.items.all():
                    so_item = sale.sales_order.items.filter(product_id=it.product_id).first()
                    if so_item:
                        billed_items.append({
                            'so_item_id': so_item.id,
                            'billed_qty': it.quantity
                        })
                if billed_items:
                    SalesService.rollback_invoice_quantities(sale.sales_order_id, billed_items, user)
            
            # 4. حذف الفاتورة (الـ signal update_customer_balance_on_sale_delete ستحدث رصيد العميل تلقائياً)
            sale_number = sale.number
            sale.delete()
            logger.info(f"✅ تم حذف الفاتورة بنجاح: {sale_number}")

            return True

        except Exception as e:
            logger.error(f"❌ خطأ في حذف الفاتورة {sale.number}: {str(e)}")
            raise

    @staticmethod
    def get_sale_statistics(sale, items=None, returns=None):
        """
        الحصول على إحصائيات الفاتورة بأسلوب عالي الأداء يعتمد على القوائم المسحوبة بالذاكرة إن وُجدت
        """
        if items is not None:
            items_count = len(items)
        else:
            items_count = sale.items.count()

        if returns is not None:
            confirmed_returns = [r for r in returns if getattr(r, 'status', None) == 'confirmed']
            returns_count = len(confirmed_returns)
        else:
            returns_count = sale.returns.filter(status='confirmed').count()

        return {
            'total': sale.total,
            'amount_paid': sale.amount_paid,
            'amount_due': sale.amount_due,
            'is_fully_paid': sale.is_fully_paid,
            'payment_status': sale.get_payment_status_display(),
            'items_count': items_count,
            'returns_count': returns_count,
            'is_returned': sale.is_returned,
            'return_status': sale.return_status,
        }

    @staticmethod
    def parse_custom_fields(raw_data):
        """
        فك وتسطيح الحقول الإضافية بأمان تام (Defensive JSON Parsing)
        """
        import json
        if not raw_data:
            return []
        
        if isinstance(raw_data, list):
            data_list = raw_data
        elif isinstance(raw_data, str):
            try:
                data_list = json.loads(raw_data)
                if not isinstance(data_list, list):
                    data_list = []
            except (json.JSONDecodeError, TypeError):
                data_list = []
        else:
            data_list = []

        cleaned = []
        for item in data_list:
            if isinstance(item, dict):
                key = str(item.get('key', '')).strip()
                name = str(item.get('name', '')).strip()
                name_en = str(item.get('name_en', '') if item.get('name_en') else '').strip()
                val = str(item.get('value', '') if item.get('value') is not None else '').strip()
                if key and name:
                    cleaned.append({
                        'key': key,
                        'name': name,
                        'name_en': name_en,
                        'value': val,
                        'show_in_header': bool(item.get('show_in_header', False)),
                        'show_on_print': bool(item.get('show_on_print', True)),
                        'show_on_thermal': bool(item.get('show_on_thermal', False))
                    })
        return cleaned

    @staticmethod
    def smart_merge_custom_fields(module, existing_fields):
        """
        دمج الحقول المخزنة سابقاً مع التعاريف النشطة في الإعدادات باستخدام Caching عالي الأداء
        """
        from django.core.cache import cache
        from django.conf import settings

        client_name = getattr(settings, 'CLIENT_NAME', 'mwheba')
        cache_key = f"custom_field_defs_{module}_{client_name}"
        active_defs = cache.get(cache_key)

        if active_defs is None:
            from sale.models import CustomFieldDefinition
            active_defs = list(CustomFieldDefinition.objects.filter(
                is_active=True,
                module__in=[module, 'both']
            ).order_by('sort_order', 'id'))
            cache.set(cache_key, active_defs, timeout=300)

        existing_list = SaleService.parse_custom_fields(existing_fields)
        existing_keys = {f['key']: f for f in existing_list}

        merged = []
        for defn in active_defs:
            if defn.key in existing_keys:
                field_data = dict(existing_keys[defn.key])
                field_data['name'] = defn.name  # تحديث الاسم العربي المعروض إذا تغير في الإعدادات
                field_data['name_en'] = defn.name_en or ''
                field_data['field_type'] = defn.field_type
                field_data['select_options'] = defn.get_options_list()
                field_data['is_required'] = defn.is_required
                field_data['show_in_header'] = defn.show_in_header
                merged.append(field_data)
            else:
                merged.append({
                    'key': defn.key,
                    'name': defn.name,
                    'name_en': defn.name_en or '',
                    'value': '',
                    'field_type': defn.field_type,
                    'select_options': defn.get_options_list(),
                    'is_required': defn.is_required,
                    'show_in_header': defn.show_in_header,
                    'show_on_print': defn.show_on_print,
                    'show_on_thermal': defn.show_on_thermal
                })
        
        # إضافة أي حقول قديمة مخزنة لم تعد نشطة في التعاريف
        active_keys = {d.key for d in active_defs}
        for old_field in existing_list:
            if old_field['key'] not in active_keys:
                merged.append(old_field)
                
        return merged

    @staticmethod
    @transaction.atomic
    def void_sale(sale, user, reason: str = ""):
        """
        إلغاء فاتورة مبيعات معتمدة (Void) بشروط حوكمة صارمة:
        - صلاحية الإلغاء (cancel_approved_sale)
        - الفاتورة بحالة confirmed
        - لا توجد دفعات مرحلة أو مدفوعة
        - لا توجد مرتجعات مرتبطة
        - غير مرتبطة بإذن تسليم أو خطة تقسيط نشطة
        - الفترة المحاسبية مفتوحة
        يعكس القيد المحاسبي وحركة المخزون ورصيد العميل ويحول الحالة إلى cancelled.
        """
        from django.core.exceptions import ValidationError, PermissionDenied
        from financial.services.period_control_service import PeriodControlService
        from financial.services.ledger_core_service import LedgerCoreService
        from financial.services.partner_balance_service import PartnerBalanceService
        from product.models import Stock

        if not (
            user.is_superuser
            or getattr(user, 'is_admin', False)
            or user.has_perm('sale.cancel_approved_sale')
        ):
            raise PermissionDenied("غير مصرح لك بإلغاء فواتير المبيعات المعتمدة.")

        reason_clean = (reason or "").strip()
        if not reason_clean:
            raise ValidationError("يلزم إدخال سبب إلغاء الفاتورة.")

        locked_sale = Sale.objects.select_for_update().get(pk=sale.pk)

        if locked_sale.status != "confirmed":
            raise ValidationError("يمكن إلغاء فواتير المبيعات المعتمدة فقط.")

        if locked_sale.payments.filter(status="posted").exists() or locked_sale.amount_paid > Decimal("0.00"):
            raise ValidationError("لا يمكن إلغاء الفاتورة لوجود دفعات مسجلة أو مرحلة عليها. يرجى إلغاء الدفعات أولاً.")

        if locked_sale.returns.exclude(status="cancelled").exists():
            raise ValidationError("لا يمكن إلغاء الفاتورة لوجود مرتجعات مرتبطة بها.")

        if getattr(locked_sale, "delivery_note_id", None):
            raise ValidationError("لا يمكن إلغاء فاتورة مرتبطة بإذن تسليم مباشرة. يرجى إلغاء إذن التسليم أو استخدام مسار المرتجعات.")

        if getattr(locked_sale, "is_installment_sale", False):
            raise ValidationError("لا يمكن إلغاء فاتورة تقسيط مباشرة. يرجى استخدام مسار التسوية/المرتجع المخصص للأقساط.")

        # التحقق من أن الفترة المحاسبية مفتوحة
        is_open, _period = PeriodControlService.validate_period_open(locked_sale.date)
        if not is_open:
            raise ValidationError(
                f"لا يمكن إلغاء الفاتورة لأن الفترة المحاسبية لتاريخ {locked_sale.date} مغلقة. يرجى استخدام مسار مرتجعات المبيعات."
            )

        # 1. عكس حركات المخزون (إرجاع البضاعة للمخزن)
        void_mv_ids = []
        movement_service = MovementService()
        for item in locked_sale.items.select_related('product').all():
            if not item.product or getattr(item.product, 'is_service', False):
                continue
            wh_id = item.warehouse_id or locked_sale.warehouse_id
            if not wh_id:
                raise ValidationError("لا يمكن عكس حركة المخزون لعدم تحديد المخزن على الفاتورة.")
            st = Stock.objects.filter(product_id=item.product_id, warehouse_id=wh_id).first()
            unit_cost = (
                st.average_cost
                if (st and st.average_cost and st.average_cost > Decimal('0.00'))
                else (
                    item.product.cost_price
                    if (item.product.cost_price and item.product.cost_price > Decimal('0.00'))
                    else Decimal('0.01')
                )
            )
            void_mv = movement_service.process_movement(
                product_id=item.product_id,
                quantity_change=item.quantity,
                movement_type='in',
                source_reference=f"SALE-VOID-{locked_sale.number}-ITEM-{item.id}",
                idempotency_key=f"sale_void_{locked_sale.id}_item_{item.id}_movement",
                user=user,
                unit_cost=unit_cost,
                document_number=f"VOID-{locked_sale.number}",
                notes=f"إلغاء فاتورة مبيعات رقم {locked_sale.number} - السبب: {reason_clean}",
                movement_date=locked_sale.date,
                warehouse_id=wh_id,
                skip_accounting=True,
            )
            void_mv_ids.append(void_mv.id)

        # 2. عكس القيد المحاسبي
        if locked_sale.journal_entry_id:
            rev_entry = LedgerCoreService.reverse_entry(
                entry_id=locked_sale.journal_entry_id,
                user=user,
                reversal_reason=f"إلغاء فاتورة مبيعات {locked_sale.number}: {reason_clean}",
                reversal_date=locked_sale.date,
            )
            if rev_entry and void_mv_ids:
                from product.models import StockMovement
                StockMovement.objects.filter(id__in=void_mv_ids).update(journal_entry=rev_entry)

        # 3. إغلاق حركة الأستاذ المساعد وعكس رصيد العميل
        if locked_sale.customer_id:
            from customer.models import CustomerTransaction
            CustomerTransaction.objects.filter(
                customer=locked_sale.customer,
                transaction_type="INVOICE",
                reference_id=str(locked_sale.id),
            ).update(
                status="CLOSED",
                open_amount=Decimal("0.00"),
                open_amount_functional=Decimal("0.00"),
                open_amount_foreign=Decimal("0.00"),
            )
            rate = getattr(locked_sale, "exchange_rate", Decimal("1.000000")) or Decimal("1.000000")
            func_tot = getattr(locked_sale, "total_functional", None)
            if not func_tot or func_tot == Decimal("0.00"):
                func_tot = (locked_sale.total * rate).quantize(Decimal("0.01"))
            PartnerBalanceService.apply_document_delta(
                "customer", locked_sale.customer_id, func_tot, is_addition=False
            )

        # 4. تحديث حالة الفاتورة وتوثيق السبب
        actor_name = user.get_full_name() or user.username
        audit_note = f"[ملغية بواسطة {actor_name} بتاريخ {timezone.localdate()}]: {reason_clean}"
        locked_sale.status = "cancelled"
        locked_sale.notes = f"{locked_sale.notes}\n{audit_note}".strip() if locked_sale.notes else audit_note
        locked_sale.save(update_fields=["status", "notes", "updated_at"])

        logger.info(f"✅ تم إلغاء (Void) فاتورة المبيعات {locked_sale.number} بواسطة {user.username}")
        return locked_sale

