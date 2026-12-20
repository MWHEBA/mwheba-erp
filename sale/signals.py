"""
Sale Signals - Updated
⚠️ معظم الـ Signals تم تعطيلها لأن SaleService يتولى كل شيء

الـ Signals المتبقية:
- update_payment_status_and_balance_on_payment: تحديث حالة الدفع والرصيد عند الدفع
- update_customer_balance_on_payment_delete: تحديث الرصيد عند حذف الدفعة
- update_customer_balance_on_sale_save: تحديث الرصيد عند حفظ الفاتورة
- update_customer_balance_on_sale_delete: تحديث الرصيد عند حذف الفاتورة
"""
from django.db import transaction as db_transaction
from django.db.models import Sum
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from decimal import Decimal
from customer.models import Customer
from .models import SalePayment, Sale, SaleReturn, CustomFieldDefinition, InstallmentSettlement
from django.core.cache import cache
from django.conf import settings


def recalculate_customer_balance(customer):
    """
    إعادة حساب رصيد العميل الفعلي وتحديثه بحماية كاملة للتزامن (Atomic Transaction & Row Locking)
    الحسبة الشاملة بالمعادل الوظيفي: (إجمالي الفواتير الوظيفية - إجمالي المرتجعات الوظيفية - إجمالي المدفوعات الوظيفية)
    مع مراعاة فواتير التقسيط والمبلغ التعاقدي الشامل شاملاً الفوائد
    """
    if not customer or not customer.pk:
        return
    
    with db_transaction.atomic():
        try:
            locked_customer = Customer.objects.select_for_update().get(pk=customer.pk)
        except Customer.DoesNotExist:
            return

        # مجموع كل فواتير المبيعات للعميل بالمعادل الوظيفي (المؤكدة وغير الملغاة)
        # مع مراعاة المبلغ التعاقدي الشامل في حالة فواتير التقسيط
        sales_data = Sale.objects.filter(customer=locked_customer).exclude(status='cancelled').values_list(
            'is_installment_sale', 'contract_total_functional', 'contract_total', 'total_functional', 'total', 'exchange_rate'
        )
        total_sales = sum(
            (
                (ctf if ctf is not None else (ct * (rate or Decimal('1.000000'))))
                if (is_inst and (ctf is not None or ct is not None))
                else (tf if tf is not None else (tot * (rate or Decimal('1.000000'))))
            ).quantize(Decimal('0.01'))
            for is_inst, ctf, ct, tf, tot, rate in sales_data
        ) if sales_data else Decimal('0.00')
        
        # مجموع كل المرتجعات المؤكدة للعميل بالمعادل الوظيفي
        returns_data = SaleReturn.objects.filter(sale__customer=locked_customer, status='confirmed').values_list('total', 'sale__exchange_rate')
        total_returns = sum(
            (tot * (rate or Decimal('1.000000'))).quantize(Decimal('0.01'))
            for tot, rate in returns_data
        ) if returns_data else Decimal('0.00')

        # مجموع كل الدفعات المرحلة للعميل بالمعادل الوظيفي
        payments_data = SalePayment.objects.filter(sale__customer=locked_customer, status='posted').values_list('amount', 'amount_settled_invoice_currency', 'sale__exchange_rate')
        total_payments = Decimal('0.00')
        for amt, settled, rate in payments_data:
            s_val = settled if settled is not None else amt
            r_val = rate or Decimal('1.000000')
            func_amt = (Decimal(str(s_val)) * Decimal(str(r_val))).quantize(Decimal('0.01'))
            total_payments += func_amt

        # مجموع كل التسويات الدائمة السارية المؤثرة على المديونية بالمعادل الوظيفي
        from sale.models.installments import InstallmentSettlement
        settlements_data = InstallmentSettlement.objects.filter(
            sale__customer=locked_customer,
            affects_invoice_due=True,
            status='POSTED',
            is_reversed=False
        ).values_list('amount', 'sale__exchange_rate')
        total_settlements = sum(
            (Decimal(str(amt)) * Decimal(str(rate or '1.000000'))).quantize(Decimal('0.01'))
            for amt, rate in settlements_data
        ) if settlements_data else Decimal('0.00')
        
        # تحديث الحقل المخزن بالرصيد الفعلي بحماية ضد الـ Race Conditions
        new_balance = (total_sales - total_returns - total_payments - total_settlements).quantize(Decimal('0.01'))
        locked_customer.balance = new_balance
        locked_customer.save(update_fields=['balance'])
        customer.balance = new_balance

        # مزامنة لقطة انكشاف عملة العميل
        try:
            from financial.services.partner_balance_snapshot_service import PartnerBalanceSnapshotService
            PartnerBalanceSnapshotService.update_snapshot("customer", locked_customer.id)
        except Exception:
            pass


@receiver(post_save, sender=CustomFieldDefinition)
@receiver(post_delete, sender=CustomFieldDefinition)
def invalidate_custom_fields_cache(sender, instance, **kwargs):
    """
    إبطال كاش تعاريف الحقول المخصصة فور تعديلها أو حذفها
    """
    client_name = getattr(settings, 'CLIENT_NAME', 'mwheba')
    for module in ['sale', 'quotation', 'both']:
        cache.delete(f"custom_field_defs_{module}_{client_name}")


@receiver(post_delete, sender=SalePayment)
def update_customer_balance_on_payment_delete(sender, instance, **kwargs):
    """
    تحديث رصيد العميل عند حذف دفعة (Safety Net)
    """
    if instance.sale and instance.sale.customer:
        recalculate_customer_balance(instance.sale.customer)
        from financial.services.partner_subledger_service import PartnerSubledgerService
        PartnerSubledgerService.record_sale_invoice(instance.sale)
        instance.sale.update_payment_status()


@receiver(post_delete, sender=Sale)
def update_customer_balance_on_sale_delete(sender, instance, **kwargs):
    """
    تحديث رصيد العميل وإغلاق حركة الأستاذ المساعد عند حذف فاتورة مبيعات (Safety Net)
    """
    if instance.customer:
        try:
            from decimal import Decimal
            from django.db.models import Q
            from customer.models import CustomerTransaction
            CustomerTransaction.objects.filter(
                customer_id=instance.customer_id,
                transaction_type="INVOICE",
            ).filter(
                Q(reference_id=str(instance.id)) | Q(transaction_number=instance.number)
            ).update(
                status="CLOSED",
                open_amount=Decimal("0.00"),
                open_amount_functional=Decimal("0.00"),
                open_amount_foreign=Decimal("0.00"),
            )
        except Exception as e:
            logger.warning(f"Could not close CustomerTransaction on Sale delete {instance.number}: {e}")
        recalculate_customer_balance(instance.customer)



# ❌ Signals معطلة - يتم التعامل معها عبر SaleService

# @receiver(post_save, sender=SaleItem)
# def create_stock_movement_for_sale_item(sender, instance, created, **kwargs):
#     """
#     ❌ معطل: حركات المخزون تُنشأ عبر MovementService في SaleService
#     """
#     pass


# @receiver(post_delete, sender=SaleItem)
# def handle_deleted_sale_item(sender, instance, **kwargs):
#     """
#     ❌ معطل: يتم التعامل مع الحذف عبر SaleService
#     """
#     pass


# @receiver(post_save, sender=SalePayment)
# def create_financial_transaction_for_payment(sender, instance, created, **kwargs):
#     """
#     ❌ معطل: القيود المحاسبية تُنشأ عبر AccountingGateway في SaleService
#     """
#     pass


# @receiver(post_save, sender=SaleReturn)
# def create_financial_transaction_for_return(sender, instance, created, **kwargs):
#     """
#     ❌ معطل: القيود المحاسبية تُنشأ عبر AccountingGateway في SaleService
#     """
#     pass


# @receiver(pre_delete, sender=Sale)
# def handle_deleted_sale(sender, instance, **kwargs):
#     """
#     ❌ معطل: الحذف يتم عبر SaleService.delete_sale()
#     """
#     pass
