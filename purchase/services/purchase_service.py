"""
Purchase Service - خدمة موحدة لإدارة المشتريات

هذه الخدمة تستخدم:
- AccountingIntegrationService للقيود المحاسبية (Single Source of Truth)
- MovementService لحركات المخزون (مع الحوكمة الكاملة)

الهدف: ضمان الالتزام الكامل بمعايير الحوكمة والتدقيق
"""
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.contrib.auth import get_user_model
import logging

from purchase.models import Purchase, PurchaseItem, PurchasePayment, PurchaseReturn, PurchaseReturnItem
from governance.services.movement_service import MovementService
from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData

User = get_user_model()
logger = logging.getLogger(__name__)


class PurchaseService:
    """
    خدمة موحدة لإدارة المشتريات مع الالتزام الكامل بالحوكمة
    """

    @staticmethod
    @transaction.atomic
    def create_purchase(data, user):
        """
        إنشاء فاتورة مشتريات جديدة مع القيود المحاسبية وحركات المخزون
        
        Args:
            data: dict يحتوي على بيانات الفاتورة والبنود
            user: المستخدم الذي ينشئ الفاتورة
            
        Returns:
            Purchase: الفاتورة المنشأة
            
        Raises:
            Exception: في حالة فشل أي عملية
        """
        try:
            # 1. تجهيز العملة وسعر الصرف
            currency_id = data.get('currency_id') or data.get('currency')
            currency_obj = None
            if currency_id:
                from financial.models import Currency
                if isinstance(currency_id, Currency):
                    currency_obj = currency_id
                elif str(currency_id).isdigit():
                    currency_obj = Currency.objects.filter(id=int(currency_id)).first()
                else:
                    currency_obj = Currency.objects.filter(code=str(currency_id).upper()).first()

            from financial.services.exchange_rate_service import ExchangeRateService
            if not currency_obj:
                func_curr = ExchangeRateService.get_functional_currency()
                if hasattr(func_curr, 'pk'):
                    currency_obj = func_curr

            raw_rate = data.get('exchange_rate')
            if raw_rate is not None and Decimal(str(raw_rate)) > Decimal('0'):
                sys_rate = Decimal(str(raw_rate)).quantize(Decimal('0.000001'))
            elif currency_obj and not getattr(currency_obj, 'is_functional', True):
                sys_rate = Decimal(str(ExchangeRateService.get_exchange_rate(currency_obj, date=data.get('date')) or 1.0)).quantize(Decimal('0.000001'))
            else:
                sys_rate = Decimal('1.000000')

            if currency_obj and getattr(currency_obj, 'is_functional', True):
                sys_rate = Decimal('1.000000')

            # إنشاء الفاتورة
            purchase = Purchase.objects.create(
                date=data.get('date', timezone.localdate()),
                supplier_id=data['supplier_id'],
                warehouse_id=data.get('warehouse_id'),
                currency=currency_obj,
                exchange_rate=sys_rate,
                payment_method=data.get('payment_method', 'credit'),
                subtotal=Decimal('0'),
                discount=Decimal(data.get('discount', 0)),
                tax=Decimal(data.get('tax', 0)),
                total=Decimal('0'),
                vat_active=data.get('vat_active', False),
                wht_active=data.get('wht_active', False),
                wht_rate=Decimal(str(data.get('wht_rate', 1.00))),
                wht_amount=Decimal(str(data.get('wht_amount', 0))),
                notes=data.get('notes', ''),
                status='confirmed',
                is_service=data.get('is_service', False),
                service_type=data.get('service_type'),
                financial_category_id=data.get('financial_category_id'),
                created_by=user
            )
            
            logger.info(f"✅ تم إنشاء فاتورة المشتريات: {purchase.number}")
            
            # 2. إضافة البنود
            items_data = data.get('items', [])
            for item_data in items_data:
                PurchaseService._add_purchase_item(purchase, item_data, user)
            
            # 3. حساب الإجماليات
            purchase.refresh_from_db()
            PurchaseService._calculate_totals(purchase)
            
            # 4. إنشاء القيد المحاسبي عبر AccountingGateway
            journal_entry = PurchaseService._create_purchase_journal_entry(purchase, user)
            if journal_entry:
                purchase.journal_entry = journal_entry
                purchase.save(update_fields=['journal_entry'])
                logger.info(f"✅ تم ربط القيد المحاسبي: {journal_entry.number} بالفاتورة: {purchase.number}")
            
            # 5. إنشاء حركات المخزون عبر MovementService (للمنتجات فقط)
            if not purchase.is_service:
                PurchaseService._create_stock_movements(purchase, user)

            # 6. تحديث رصيد المورد دفترياً والأستاذ المساعد
            if purchase.supplier:
                from financial.services.partner_subledger_service import PartnerSubledgerService
                from financial.services.partner_balance_service import PartnerBalanceService
                PartnerSubledgerService.record_purchase_bill(purchase, user)
                func_tot = getattr(purchase, "total_functional", None) or (purchase.total * (getattr(purchase, "exchange_rate", Decimal("1.000000")) or Decimal("1.000000"))).quantize(Decimal("0.01"))
                PartnerBalanceService.apply_document_delta("supplier", purchase.supplier.id, func_tot, is_addition=True)

            # 7. توثيق التدقيق والحدث الضريبي (FIN-TAX-001)
            try:
                from financial.services.tax_service import TaxDeterminationService
                tax_lines = [{"line_id": item.id, "amount": item.total, "product_id": item.product_id} for item in purchase.items.all()]
                TaxDeterminationService.apply_tax_posting(
                    document_type="PurchaseInvoice",
                    document_id=purchase.id,
                    document_number=purchase.number,
                    supplier=purchase.supplier,
                    lines=tax_lines,
                    currency=getattr(purchase, "currency", "EGP") or "EGP",
                    exchange_rate=getattr(purchase, "exchange_rate", Decimal("1.000000")) or Decimal("1.000000"),
                    user=user,
                    journal_entry=journal_entry
                )
            except Exception as tax_err:
                logger.warning(f"Could not apply tax posting for purchase invoice {purchase.number}: {tax_err}")
            
            logger.info(f"✅ تم إنشاء فاتورة المشتريات بنجاح: {purchase.number}")
            return purchase
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء فاتورة المشتريات: {str(e)}")
            raise

    @staticmethod
    def _add_purchase_item(purchase, item_data, user):
        """
        إضافة بند لفاتورة المشتريات
        """
        item = PurchaseItem.objects.create(
            purchase=purchase,
            product_id=item_data['product_id'],
            quantity=Decimal(item_data['quantity']),
            unit_price=Decimal(item_data['unit_price']),
            discount=Decimal(item_data.get('discount', 0)),
            total=Decimal(item_data['quantity']) * Decimal(item_data['unit_price']) - Decimal(item_data.get('discount', 0))
        )
        logger.info(f"✅ تم إضافة بند: {item.product.name} للفاتورة: {purchase.number}")
        return item

    @staticmethod
    def _calculate_totals(purchase):
        """
        حساب إجماليات الفاتورة وتوحيد معادلة ضريبة الخصم من المنبع (WHT) والمعادل الوظيفي
        """
        items = purchase.items.all()
        subtotal = sum((item.total for item in items), Decimal('0.00'))

        net_base = max(Decimal('0.00'), subtotal - Decimal(str(purchase.discount or 0)))
        tax_amt = Decimal(str(purchase.tax or 0))
        if getattr(purchase, 'wht_active', False):
            wht_amt = Decimal(str(purchase.wht_amount or 0))
            wht_rate = Decimal(str(purchase.wht_rate or 0))
            if wht_amt == Decimal('0.00') and wht_rate > Decimal('0.00'):
                wht_amt = (net_base * wht_rate / Decimal('100.00')).quantize(Decimal('0.01'))
                purchase.wht_amount = wht_amt
        else:
            wht_amt = Decimal('0.00')

        gross_total = net_base + tax_amt
        purchase.subtotal = subtotal
        purchase.total = max(Decimal('0.00'), gross_total - wht_amt)

        from financial.services.accounting_integration_service import AccountingIntegrationService
        _, rate, is_foreign = AccountingIntegrationService._get_document_currency_context(purchase)
        if is_foreign:
            purchase.total_foreign = purchase.total
            purchase.total_functional = AccountingIntegrationService._to_functional(purchase.total, rate)
        else:
            purchase.total_foreign = Decimal('0.00')
            purchase.total_functional = purchase.total

        purchase.save(update_fields=['subtotal', 'wht_amount', 'total', 'total_foreign', 'total_functional'])
        
        logger.info(f"✅ تم حساب إجماليات الفاتورة: {purchase.number} - الإجمالي: {purchase.total}")

    @staticmethod
    def _create_purchase_journal_entry(purchase, user):
        """
        إنشاء القيد المحاسبي للفاتورة
        
        ملاحظة: هذه الدالة تستدعي AccountingIntegrationService (Single Source of Truth)
        """
        try:
            from financial.services.accounting_integration_service import AccountingIntegrationService
            
            journal_entry = AccountingIntegrationService.create_purchase_journal_entry(
                purchase=purchase,
                user=user
            )
            
            if journal_entry:
                logger.info(f"✅ تم إنشاء القيد المحاسبي: {journal_entry.number} للفاتورة: {purchase.number}")
            
            return journal_entry
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء القيد المحاسبي للفاتورة {purchase.number}: {str(e)}")
            raise

    @staticmethod
    def _create_stock_movements(purchase, user):
        """
        إنشاء حركات المخزون للفاتورة عبر MovementService
        """
        try:
            movement_service = MovementService()
            created_movements = []
            from financial.services.accounting_integration_service import AccountingIntegrationService
            _, rate, _ = AccountingIntegrationService._get_document_currency_context(purchase)
            
            for item in purchase.items.all():
                if getattr(item.product, 'is_service', False):
                    continue
                if item.unit_price and item.unit_price > 0:
                    unit_cost_func = (Decimal(str(item.unit_price)) * rate).quantize(Decimal('0.0001'))
                elif item.product and item.product.cost_price and item.product.cost_price > 0:
                    unit_cost_func = Decimal(str(item.product.cost_price)).quantize(Decimal('0.0001'))
                else:
                    unit_cost_func = Decimal('0.01')

                # إنشاء الحركة عبر MovementService (مع الحوكمة الكاملة)
                movement = movement_service.process_movement(
                    product_id=item.product.id,
                    quantity_change=item.quantity,  # Positive for inbound
                    movement_type='in',
                    source_reference=f"PURCHASE-{purchase.number}-ITEM-{item.id}",
                    idempotency_key=f'purchase_{purchase.id}_item_{item.id}_movement',
                    user=user,
                    unit_cost=unit_cost_func,
                    document_number=purchase.number,
                    notes=f'مشتريات - فاتورة رقم {purchase.number}',
                    movement_date=purchase.date,
                    warehouse_id=purchase.warehouse_id if purchase.warehouse_id else None,
                    skip_accounting=True,
                    existing_journal_entry=getattr(purchase, 'journal_entry', None),
                )
                created_movements.append(movement)
                
                logger.info(f"✅ تم إنشاء حركة مخزون: {movement.id} للبند: {item.product.name}")

            return created_movements
                
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء حركات المخزون للفاتورة {purchase.number}: {str(e)}")
            raise

    @staticmethod
    @transaction.atomic
    def process_payment(purchase, payment_data, user, auto_post=True):
        """
        معالجة دفعة على فاتورة مشتريات
        
        Args:
            purchase: الفاتورة
            payment_data: بيانات الدفعة
            user: المستخدم
            auto_post: هل يتم ترحيل الدفعة تلقائياً (default: True)
            
        Returns:
            PurchasePayment: الدفعة المنشأة
        """
        try:
            # قفل الفاتورة تشاؤمياً في بداية المعاملة لمنع السداد الزائد المتزامن في جميع المسارات
            purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
            amount = Decimal(str(payment_data['amount']))
            if amount <= Decimal('0.00'):
                raise ValidationError("مبلغ الدفعة يجب أن يكون أكبر من الصفر.")
            if amount > purchase.amount_due:
                raise ValidationError(
                    f"مبلغ الدفعة ({amount}) يتجاوز المبلغ المستحق على الفاتورة ({purchase.amount_due})."
                )
            pm = payment_data.get('payment_method', 'cash')

            # معالجة خاصة للخصم المباشر من الرصيد المسبق للمورد
            if pm == 'PREPAID_BALANCE':
                from supplier.services.supplier_allocation_service import SupplierAllocationService
                audit = SupplierAllocationService.allocate_advance_to_purchase_bill(
                    purchase=purchase,
                    amount_to_allocate=amount,
                    user=user
                )
                purchase.update_payment_status()
                prepaid_payment = purchase.payments.filter(source_type='PREPAID_BALANCE').order_by('-created_at').first()
                if prepaid_payment:
                    return prepaid_payment

            # البحث عن الحساب المالي كـ ForeignKey
            fin_acc = None
            if pm and str(pm).isdigit():
                from financial.models import ChartOfAccounts
                fin_acc = ChartOfAccounts.objects.filter(code=str(pm), is_active=True).first()
                if not fin_acc:
                    fin_acc = ChartOfAccounts.objects.filter(id=int(pm), is_active=True).first()

            if not fin_acc:
                from financial.services.account_helper import AccountHelperService
                fin_acc = AccountHelperService.get_default_cash_account()

            # العملات المتعددة وفروق أسعار الصرف
            from financial.models import Currency
            from financial.services.exchange_rate_service import ExchangeRateService

            pmt_curr = fin_acc.currency if (fin_acc and fin_acc.currency) else (purchase.currency or None)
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

            inv_curr_obj = purchase.currency
            inv_code = inv_curr_obj.code if (inv_curr_obj and inv_curr_obj.code) else 'EGP'
            inv_rate = getattr(purchase, 'exchange_rate', Decimal('1.000000')) or Decimal('1.000000')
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
                existing = PurchasePayment.objects.filter(idempotency_key=idem_key).first()
                if existing:
                    logger.warning(f"⚠️ تم رصد طلب دفع مكرر بنفس المفتاح {idem_key} - إعادة الدفعة القائمة #{existing.id}")
                    return existing

            # 1. إنشاء الدفعة
            payment = PurchasePayment.objects.create(
                purchase=purchase,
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
            
            logger.info(f"✅ تم إنشاء دفعة: {payment.id} للفاتورة: {purchase.number}")
            
            # فحص حوكمة وسقف الصرف للخزينة (Zero-Trust Treasury RBAC)
            can_post_now = auto_post
            if can_post_now and fin_acc and (getattr(fin_acc, 'is_cash_account', False) or getattr(fin_acc, 'is_bank_account', False)):
                from financial.services.treasury_security_service import TreasurySecurityService
                can_disb, disb_err = TreasurySecurityService.can_user_disburse(user, fin_acc.id, amount=amount)
                if not can_disb:
                    can_post_now = False
                    logger.warning(f"⚠️ تعذر الترحيل التلقائي لدفعة المشتريات {purchase.number} بسبب حوكمة الصرف: {disb_err}")

            # 2. إنشاء القيد المحاسبي وترحيل الدفعة (إذا كان مصرحاً به)
            if can_post_now:
                journal_entry = PurchaseService._create_payment_journal_entry(payment, user)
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
                    PartnerSubledgerService.record_payment_settlement(payment, "supplier", user)

                    # 4. تطبيق التعديل التفاضلي لرصيد المورد
                    if purchase.supplier:
                        from financial.services.partner_balance_service import PartnerBalanceService
                        PartnerBalanceService.apply_settlement_delta(
                            partner_type="supplier",
                            partner_id=purchase.supplier.id,
                            settled_invoice_amount=getattr(payment, "amount_settled_invoice_currency", payment.amount) or payment.amount,
                            invoice_rate=getattr(purchase, "exchange_rate", Decimal("1.000000")) or Decimal("1.000000"),
                            is_addition=False
                        )
            else:
                logger.info(f"ℹ️ الدفعة {payment.id} في حالة مسودة - تحتاج للترحيل اليدوي")
            
            # 5. تحديث حالة الدفع للفاتورة دائماً
            purchase.update_payment_status()
            
            return payment
            
        except Exception as e:
            logger.error(f"❌ خطأ في معالجة الدفعة للفاتورة {purchase.number}: {str(e)}")
            raise

    @staticmethod
    def _create_payment_journal_entry(payment, user):
        """
        إنشاء القيد المحاسبي للدفعة
        
        ملاحظة: هذه الدالة تستدعي AccountingIntegrationService (Single Source of Truth)
        """
        try:
            from financial.services.accounting_integration_service import AccountingIntegrationService
            
            journal_entry = AccountingIntegrationService.create_payment_journal_entry(
                payment=payment,
                payment_type='purchase_payment',
                user=user
            )
            
            if journal_entry:
                logger.info(f"✅ تم إنشاء القيد المحاسبي: {journal_entry.number} للدفعة: {payment.id}")
            else:
                logger.error(f"❌ Failed to create journal entry for payment {payment.id}")
            
            return journal_entry
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء القيد المحاسبي للدفعة {payment.id}: {str(e)}")
            raise

    @staticmethod
    @transaction.atomic
    def create_return(purchase, return_data, user):
        """
        مرتجع مشتريات
        
        Args:
            purchase: الفاتورة الأصلية
            return_data: بيانات المرتجع
            user: المستخدم
            
        Returns:
            PurchaseReturn: المرتجع المنشأ
        """
        try:
            # 1. إنشاء المرتجع
            # Support both 'date' and 'return_date' for backward compatibility
            return_date = return_data.get('date') or return_data.get('return_date', timezone.localdate())
            
            purchase_return = PurchaseReturn.objects.create(
                purchase=purchase,
                date=return_date,
                warehouse=purchase.warehouse,
                subtotal=Decimal('0'),
                discount=Decimal('0'),
                tax=Decimal('0'),
                total=Decimal('0'),
                status='confirmed',
                notes=return_data.get('notes', ''),
                created_by=user
            )
            
            logger.info(f"✅ تم إنشاء مرتجع: {purchase_return.number} للفاتورة: {purchase.number}")
            
            # 2. إضافة بنود المرتجع
            items_data = return_data.get('items', [])
            for item_data in items_data:
                PurchaseService._add_return_item(purchase_return, item_data, user)
            
            # 3. حساب الإجمالي
            purchase_return.refresh_from_db()
            total = sum(item.total for item in purchase_return.items.all())
            purchase_return.total = total
            purchase_return.subtotal = total
            purchase_return.save(update_fields=['total', 'subtotal'])
            
            # 4. إنشاء القيد المحاسبي للمرتجع
            journal_entry = PurchaseService._create_return_journal_entry(purchase_return, user)
            if journal_entry:
                # ملاحظة: PurchaseReturn model لا يحتوي على حقل journal_entry
                # يمكن إضافته لاحقاً إذا لزم الأمر
                logger.info(f"✅ تم إنشاء القيد المحاسبي: {journal_entry.number} للمرتجع: {purchase_return.number}")
            
            # 5. إنشاء حركات المخزون (إرجاع من المخزن) - للمنتجات فقط
            if not purchase.is_service:
                PurchaseService._create_return_stock_movements(purchase_return, user)
            
            # 6. تحديث حالة الدفع للفاتورة
            purchase.update_payment_status()
            
            logger.info(f"✅ تم إنشاء المرتجع بنجاح: {purchase_return.number}")
            return purchase_return
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء المرتجع للفاتورة {purchase.number}: {str(e)}")
            raise

    @staticmethod
    def _add_return_item(purchase_return, item_data, user):
        """
        إضافة بند للمرتجع
        """
        purchase_item = PurchaseItem.objects.get(id=item_data['purchase_item_id'])
        qty = Decimal(str(item_data['quantity']))
        item_tax_rate = purchase_item.tax_rate or Decimal('0')
        item_is_taxable = purchase_item.is_taxable
        item_tax_amount = (qty * (purchase_item.tax_amount / purchase_item.quantity)) if (purchase_item.quantity and purchase_item.quantity > 0) else Decimal('0')
        
        item = PurchaseReturnItem.objects.create(
            purchase_return=purchase_return,
            purchase_item=purchase_item,
            product=purchase_item.product,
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
    def _create_return_journal_entry(purchase_return, user):
        """
        إنشاء القيد المحاسبي للمرتجع (عكس قيد المشتريات)
        """
        try:
            purchase = purchase_return.purchase
            from financial.services.role_registry import AccountRoleRegistry
            from financial.models import ChartOfAccounts

            def _resolve_acc(role_name, fallback_codes):
                try:
                    code = AccountRoleRegistry.resolve_role_code(role_name)
                    if code and ChartOfAccounts.objects.filter(code=code, is_active=True).exists():
                        return code
                except Exception:
                    pass
                acc = ChartOfAccounts.objects.filter(code__in=fallback_codes, is_active=True).first()
                return acc.code if acc else fallback_codes[0]

            # تحديد حساب المدين حسب طريقة الدفع الأصلية
            payment_method = purchase.payment_method

            if payment_method == 'cash' or payment_method == '10100':
                debit_account_code = _resolve_acc('DEFAULT_CASH_DRAWER', ['11110', '10100'])
            elif payment_method == 'bank_transfer' or payment_method == '10200':
                debit_account_code = _resolve_acc('DEFAULT_BANK_ACCOUNT', ['11160001', '10200'])
            elif payment_method and str(payment_method).isdigit():
                debit_account_code = str(payment_method)
            else:
                # حساب المورد
                if not purchase.supplier.financial_account:
                    try:
                        from supplier.services.supplier_service import SupplierService
                        supplier_service = SupplierService()
                        supplier_service.create_financial_account_for_supplier(purchase.supplier, user)
                        purchase.supplier.refresh_from_db()
                    except Exception as e:
                        logger.warning(f"فشل إنشاء حساب مالي للمورد {purchase.supplier.name}: {str(e)}")

                if purchase.supplier.financial_account:
                    debit_account_code = purchase.supplier.financial_account.code
                else:
                    debit_account_code = _resolve_acc('AP_CONTROL_ACCOUNT', ['21110', '20100'])
                    logger.warning(f"استخدام حساب الموردين الرئيسي للمورد {purchase.supplier.name}")

            # تحديد حساب الدائن حسب نوع الفاتورة
            if purchase.is_service:
                # للخدمات: استخدام حساب المصروفات
                if purchase.financial_category and getattr(purchase.financial_category, 'default_expense_account', None):
                    credit_account_code = purchase.financial_category.default_expense_account.code
                elif purchase.financial_category and getattr(purchase.financial_category, 'expense_account', None):
                    credit_account_code = purchase.financial_category.expense_account.code
                else:
                    credit_account_code = _resolve_acc('COGS_EXPENSE', ['51100', '50200'])
            else:
                # للمنتجات: حساب المخزون
                credit_account_code = _resolve_acc('INVENTORY_GENERAL', ['11310', '10400'])
            
            raw_rate = getattr(purchase, 'exchange_rate', Decimal('1.000000')) or Decimal('1.000000')
            inv_rate = Decimal(str(raw_rate))
            curr_code = purchase.currency.code if (purchase.currency and purchase.currency.code) else "EGP"
            func_total = (purchase_return.total * inv_rate).quantize(Decimal('0.01'))

            # إعداد بيانات القيد باستخدام JournalEntryLineData
            lines = [
                # مدين: الموردين/الخزينة/البنك (عكس)
                JournalEntryLineData(
                    account_code=debit_account_code,
                    debit=func_total,
                    credit=Decimal('0'),
                    description=f'مرتجع - فاتورة {purchase.number}',
                    currency=curr_code,
                    exchange_rate=inv_rate,
                    foreign_debit=purchase_return.total if curr_code != 'EGP' else Decimal('0.00'),
                    foreign_credit=Decimal('0.00')
                ),
                # دائن: المخزون/المصروفات (عكس)
                JournalEntryLineData(
                    account_code=credit_account_code,
                    debit=Decimal('0'),
                    credit=func_total,
                    description=f'مرتجع - فاتورة {purchase.number}',
                    currency=curr_code,
                    exchange_rate=inv_rate,
                    foreign_debit=Decimal('0.00'),
                    foreign_credit=purchase_return.total if curr_code != 'EGP' else Decimal('0.00')
                )
            ]
            
            # إنشاء القيد عبر AccountingGateway
            gateway = AccountingGateway()
            journal_entry = gateway.create_journal_entry(
                source_module='purchase',
                source_model='PurchaseReturn',
                source_id=purchase_return.id,
                lines=lines,
                idempotency_key=f'purchase_return_{purchase_return.id}_journal_entry',
                user=user,
                entry_type='purchase_return',
                description=f'مرتجع مشتريات رقم {purchase_return.number} - فاتورة {purchase.number}',
                reference=purchase_return.number,
                date=purchase_return.date
            )
            
            logger.info(f"✅ تم إنشاء القيد المحاسبي: {journal_entry.number} للمرتجع: {purchase_return.number}")
            return journal_entry
            
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء القيد المحاسبي للمرتجع {purchase_return.number}: {str(e)}")
            raise

    @staticmethod
    def _create_return_stock_movements(purchase_return, user):
        """
        إنشاء حركات المخزون للمرتجع (إخراج من المخزن)
        """
        try:
            movement_service = MovementService()
            from financial.services.accounting_integration_service import AccountingIntegrationService
            _, rate, _ = AccountingIntegrationService._get_document_currency_context(purchase_return.purchase)
            
            for item in purchase_return.items.all():
                unit_cost_func = (Decimal(str(item.unit_price or 0)) * rate).quantize(Decimal('0.0001'))
                # إنشاء الحركة عبر MovementService (مع الحوكمة الكاملة)
                movement = movement_service.process_movement(
                    product_id=item.product.id,
                    quantity_change=-item.quantity,  # Negative for outbound
                    movement_type='out',
                    source_reference=f"RETURN-{purchase_return.number}-ITEM-{item.id}",
                    idempotency_key=f'purchase_return_{purchase_return.id}_item_{item.id}_movement',
                    user=user,
                    unit_cost=unit_cost_func,
                    document_number=purchase_return.number,
                    notes=f'مرتجع مشتريات - فاتورة {purchase_return.purchase.number}',
                    movement_date=purchase_return.date,
                    warehouse_id=purchase_return.purchase.warehouse_id if purchase_return.purchase.warehouse_id else None,
                    skip_accounting=True,
                    existing_journal_entry=getattr(purchase_return, 'journal_entry', None),
                )
                
                logger.info(f"✅ تم إنشاء حركة مخزون (إرجاع): {movement.id}")
                
        except Exception as e:
            logger.error(f"❌ خطأ في إنشاء حركات المخزون للمرتجع {purchase_return.number}: {str(e)}")
            raise

    @staticmethod
    @transaction.atomic
    def delete_purchase(purchase, user):
        """
        حذف فاتورة مشتريات مع التراجع عن جميع العمليات
        
        Args:
            purchase: الفاتورة المراد حذفها
            user: المستخدم
        """
        try:
            # 1. حذف القيد المحاسبي
            if purchase.journal_entry:
                try:
                    # فك قفل القيد وتغيير الحالة قبل الحذف
                    journal_entry = purchase.journal_entry
                    journal_entry._allow_lock_operation = True
                    from financial.models import JournalEntry, FinancialPostingReference
                    FinancialPostingReference.objects.filter(journal_entry_id=journal_entry.pk).delete()
                    JournalEntry.objects.filter(pk=journal_entry.pk).update(status='draft', is_locked=False)
                    journal_entry.status = 'draft'
                    journal_entry.delete()
                    logger.info(f"✅ تم حذف القيد المحاسبي للفاتورة: {purchase.number}")
                except Exception as e:
                    logger.warning(f"فشل حذف القيد المحاسبي: {str(e)}")
            
            # 2. حذف حركات المخزون (للمنتجات فقط)
            if not purchase.is_service:
                from product.models import StockMovement
                movements = StockMovement.objects.filter(
                    reference_number__contains=f'PURCHASE-{purchase.number}'
                )
                movements_count = movements.count()
                movements.delete()
                
                if movements_count > 0:
                    logger.info(f"✅ تم حذف {movements_count} حركة مخزون للفاتورة: {purchase.number}")
            
            # 3. تحديث رصيد المورد
            if purchase.payment_method == 'credit':
                supplier = purchase.supplier
                supplier.balance -= purchase.total
                supplier.save(update_fields=['balance'])
                logger.info(f"✅ تم تحديث رصيد المورد: {supplier.name}")
            
            # 4. حذف الفاتورة
            purchase_number = purchase.number
            purchase.delete()
            
            logger.info(f"✅ تم حذف الفاتورة بنجاح: {purchase_number}")
            
        except Exception as e:
            logger.error(f"❌ خطأ في حذف الفاتورة {purchase.number}: {str(e)}")
            raise

    @staticmethod
    def get_purchase_statistics(purchase):
        """
        الحصول على إحصائيات الفاتورة
        """
        return {
            'total': purchase.total,
            'amount_paid': purchase.amount_paid,
            'amount_due': purchase.amount_due,
            'is_fully_paid': purchase.is_fully_paid,
            'payment_status': purchase.get_payment_status_display(),
            'items_count': purchase.items.count(),
            'returns_count': purchase.returns.filter(status='confirmed').count(),
            'is_returned': purchase.is_returned,
            'return_status': purchase.return_status,
            'is_service': purchase.is_service,
            'service_type_display': purchase.service_type_display if purchase.is_service else None,
        }

    @staticmethod
    @transaction.atomic
    def void_purchase(purchase, user, reason: str = ""):
        """
        إلغاء فاتورة مشتريات معتمدة (Void) بشروط حوكمة صارمة:
        - صلاحية الإلغاء (cancel_approved_purchase)
        - الفاتورة بحالة confirmed
        - لا توجد دفعات مرحلة أو مدفوعة
        - لا توجد مرتجعات مرتبطة
        - الفترة المحاسبية مفتوحة
        - الكمية كاملة متوفرة في المخزن (للمنتجات المخزنية)
        يعكس القيد المحاسبي وحركة المخزون ورصيد المورد ويحول الحالة إلى cancelled.
        """
        from django.core.exceptions import ValidationError, PermissionDenied
        from financial.services.period_control_service import PeriodControlService
        from financial.services.ledger_core_service import LedgerCoreService
        from financial.services.partner_balance_service import PartnerBalanceService
        from product.models import Stock

        if not (
            user.is_superuser
            or getattr(user, 'is_admin', False)
            or user.has_perm('purchase.cancel_approved_purchase')
        ):
            raise PermissionDenied("غير مصرح لك بإلغاء فواتير المشتريات المعتمدة.")

        reason_clean = (reason or "").strip()
        if not reason_clean:
            raise ValidationError("يلزم إدخال سبب إلغاء الفاتورة.")

        locked_purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)

        if locked_purchase.status != "confirmed":
            raise ValidationError("يمكن إلغاء فواتير المشتريات المعتمدة فقط.")

        if locked_purchase.payments.filter(status="posted").exists() or locked_purchase.amount_paid > Decimal("0.00"):
            raise ValidationError("لا يمكن إلغاء الفاتورة لوجود دفعات مسجلة أو مرحلة عليها. يرجى إلغاء الدفعات أولاً.")

        if locked_purchase.returns.exclude(status="cancelled").exists():
            raise ValidationError("لا يمكن إلغاء الفاتورة لوجود مرتجعات مرتبطة بها.")

        # التحقق من أن الفترة المحاسبية مفتوحة
        is_open, _period = PeriodControlService.validate_period_open(locked_purchase.date)
        if not is_open:
            raise ValidationError(
                f"لا يمكن إلغاء الفاتورة لأن الفترة المحاسبية لتاريخ {locked_purchase.date} مغلقة. يرجى استخدام مسار مرتجعات المشتريات."
            )

        # التحقق من توفر الكميات كاملة في المخزن قبل أي عكس
        items_to_reverse = []
        if not locked_purchase.is_service:
            for item in locked_purchase.items.select_related('product').all():
                if not item.product or getattr(item.product, 'is_service', False):
                    continue
                wh_id = locked_purchase.warehouse_id
                if not wh_id:
                    raise ValidationError("لا يمكن عكس حركة المخزون لعدم تحديد المخزن على الفاتورة.")
                stock = Stock.objects.select_for_update().filter(
                    product_id=item.product_id, warehouse_id=wh_id
                ).first()
                available_qty = stock.quantity if stock else Decimal("0")
                if available_qty < item.quantity:
                    raise ValidationError(
                        f"لا يمكن إلغاء الفاتورة لأن الكمية المتاحة من '{item.product.name}' في المخزن ({available_qty}) أقل من كمية الفاتورة ({item.quantity}). يرجى استخدام مسار مرتجعات المشتريات."
                    )
                items_to_reverse.append((item, wh_id))

        # 1. عكس حركات المخزون
        void_mv_ids = []
        if items_to_reverse:
            from financial.services.accounting_integration_service import AccountingIntegrationService
            _, rate, _ = AccountingIntegrationService._get_document_currency_context(locked_purchase)
            movement_service = MovementService()
            for item, wh_id in items_to_reverse:
                unit_cost = (
                    (Decimal(str(item.unit_price)) * rate).quantize(Decimal('0.0001'))
                    if (item.unit_price and item.unit_price > 0)
                    else (
                        Decimal(str(item.product.cost_price)).quantize(Decimal('0.0001'))
                        if (item.product and item.product.cost_price and item.product.cost_price > 0)
                        else Decimal('0.01')
                    )
                )
                void_mv = movement_service.process_movement(
                    product_id=item.product_id,
                    quantity_change=-item.quantity,
                    movement_type='out',
                    source_reference=f"PURCHASE-VOID-{locked_purchase.number}-ITEM-{item.id}",
                    idempotency_key=f"purchase_void_{locked_purchase.id}_item_{item.id}_movement",
                    user=user,
                    unit_cost=unit_cost,
                    document_number=f"VOID-{locked_purchase.number}",
                    notes=f"إلغاء فاتورة مشتريات رقم {locked_purchase.number} - السبب: {reason_clean}",
                    movement_date=locked_purchase.date,
                    warehouse_id=wh_id,
                    skip_accounting=True,
                )
                void_mv_ids.append(void_mv.id)

        # 2. عكس القيد المحاسبي
        if locked_purchase.journal_entry_id:
            rev_entry = LedgerCoreService.reverse_entry(
                entry_id=locked_purchase.journal_entry_id,
                user=user,
                reversal_reason=f"إلغاء فاتورة مشتريات {locked_purchase.number}: {reason_clean}",
                reversal_date=locked_purchase.date,
            )
            if rev_entry and void_mv_ids:
                from product.models import StockMovement
                StockMovement.objects.filter(id__in=void_mv_ids).update(journal_entry=rev_entry)

        # 3. إغلاق حركة الأستاذ المساعد وعكس رصيد المورد
        if locked_purchase.supplier_id:
            from supplier.models import SupplierTransaction
            SupplierTransaction.objects.filter(
                supplier=locked_purchase.supplier,
                transaction_type="BILL",
                transaction_number=locked_purchase.number,
            ).update(
                status="CLOSED",
                open_amount=Decimal("0.00"),
                open_amount_functional=Decimal("0.00"),
                open_amount_foreign=Decimal("0.00"),
            )
            rate = getattr(locked_purchase, "exchange_rate", Decimal("1.000000")) or Decimal("1.000000")
            func_tot = getattr(locked_purchase, "total_functional", None)
            if not func_tot or func_tot == Decimal("0.00"):
                func_tot = (locked_purchase.total * rate).quantize(Decimal("0.01"))
            PartnerBalanceService.apply_document_delta(
                "supplier", locked_purchase.supplier_id, func_tot, is_addition=False
            )

        # 4. تحديث حالة الفاتورة وتوثيق السبب
        actor_name = user.get_full_name() or user.username
        audit_note = f"[ملغية بواسطة {actor_name} بتاريخ {timezone.localdate()}]: {reason_clean}"
        locked_purchase.status = "cancelled"
        locked_purchase.notes = f"{locked_purchase.notes}\n{audit_note}".strip() if locked_purchase.notes else audit_note
        locked_purchase.save(update_fields=["status", "notes", "updated_at"])

        logger.info(f"✅ تم إلغاء (Void) فاتورة المشتريات {locked_purchase.number} بواسطة {user.username}")
        return locked_purchase
