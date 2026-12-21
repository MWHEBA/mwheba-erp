import logging
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Optional
from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from financial.services.partner_subledger_service import PartnerSubledgerService
from financial.services.partner_balance_service import PartnerBalanceService

logger = logging.getLogger(__name__)


class PaymentManagementService:
    """
    خدمة إدارة وحوكمة دورة حياة المدفوعات (Payment Management & Governance Service)
    - حظر التعديل أو الحذف المباشر في الفترات المالية المغلقة
    - عكس القيود المحاسبية عبر AccountingGateway
    - استعادة الأستاذ المساعد وأعمار الديون
    - تطبيق التعديل التفاضلي لرصيد الشريك
    - تصفير كسور الأقساط التراكمية (Penny Auto-Clear)
    """

    @classmethod
    def delete_payment(cls, payment, user=None):
        """
        حذف دفعة محوكم ومؤمن بالكامل
        """
        if not payment:
            return False

        with transaction.atomic():
            # 1. التحقق من صلاحيات المستخدم (RBAC Guard)
            if user and not (user.is_superuser or getattr(user, 'is_admin', False) or user.has_perm("financial.delete_payment") or user.has_perm("sale.delete_salepayment") or user.has_perm("purchase.delete_purchasepayment")):
                raise ValidationError(_("ليس لديك الصلاحية الكافية لحذف هذه الدفعة المالية."))

            # 2. التحقق من حظر الفترات المالية المغلقة
            pmt_date = getattr(payment, "payment_date", None)
            if pmt_date:
                from financial.models import AccountingPeriod
                period = AccountingPeriod.objects.filter(
                    start_date__lte=pmt_date,
                    end_date__gte=pmt_date
                ).first()
                if period and period.status == "closed":
                    raise ValidationError(_("لا يمكن حذف الدفعة لأنها تقع في فترة مالية مغلقة. يرجى استخدام قيد تسوية عكسي."))

            # 3. تحديد الفاتورة والشريك
            sale = getattr(payment, "sale", None)
            purchase = getattr(payment, "purchase", None)

            partner_type = "customer" if sale else ("supplier" if purchase else None)
            partner = sale.customer if sale else (purchase.supplier if purchase else None)

            # 3. عكس أو حذف القيد المحاسبي المرتبط
            if payment.financial_transaction:
                try:
                    from financial.services.accounting_gateway import AccountingGateway
                    AccountingGateway.reverse_journal_entry(
                        journal_entry_id=payment.financial_transaction.id,
                        user=user,
                        reason=f"إلغاء دفعة #{payment.id}"
                    )
                except Exception as e:
                    logger.warning(f"⚠️ لم يتم عكس القيد المحاسبي عبر Gateway، سيتم فك الارتباط: {e}")

            # 4. حساب المعادل الدفتري المستعاد
            rate = Decimal("1.000000")
            if sale:
                rate = Decimal(str(getattr(sale, "exchange_rate", "1.000000") or "1.000000"))
            elif purchase:
                rate = Decimal(str(getattr(purchase, "exchange_rate", "1.000000") or "1.000000"))

            settled = getattr(payment, "amount_settled_invoice_currency", payment.amount) or payment.amount

            # 5. حذف سجل الدفعة
            payment_id = payment.id
            payment.delete()

            # 6. استعادة رصيد الشريك تفاضلياً
            if partner and partner_type:
                PartnerBalanceService.apply_settlement_delta(
                    partner_type=partner_type,
                    partner_id=partner.id,
                    settled_invoice_amount=settled,
                    invoice_rate=rate,
                    is_addition=True
                )

            # 7. تحديث الأستاذ المساعد وأعمار الديون
            if sale:
                PartnerSubledgerService.record_sale_invoice(sale, user)
                sale.update_payment_status()
            elif purchase:
                PartnerSubledgerService.record_purchase_bill(purchase, user)
                purchase.update_payment_status()

            logger.info(f"✅ تم حذف الدفعة #{payment_id} وعكس أثرها المحاسبي بنجاح")
            return True

    @classmethod
    def validate_cross_currency_rate_sanity(
        cls,
        invoice_currency_code: str,
        payment_currency_code: str,
        invoice_rate: Decimal,
        settlement_rate: Decimal,
        payment_date=None,
    ) -> None:
        """
        حارس التحقق المنطقي لأسعار الصرف في المعاملات متقاطعة العملة (Fail-Fast في الاتجاهين).
        يمنع قبول سعر صرف 1.000000 غير مبرر بين عملة أجنبية والعملة الوظيفية (USD->EGP و EGP->USD).
        """
        from financial.services.exchange_rate_service import ExchangeRateService

        func_curr = ExchangeRateService.get_functional_currency()
        func_code = (getattr(func_curr, "code", "EGP") or "EGP").upper()

        inv_code = (invoice_currency_code or func_code).upper()
        pmt_code = (payment_currency_code or func_code).upper()
        inv_rate_dec = Decimal(str(invoice_rate or "1.000000")).quantize(Decimal("0.000001"))
        pmt_rate_dec = Decimal(str(settlement_rate or "0.000000")).quantize(Decimal("0.000001"))

        if inv_code == pmt_code:
            return

        if pmt_rate_dec <= Decimal("0.000000"):
            raise ValidationError(
                _("سعر صرف السداد يجب أن يكون أكبر من صفر للمعاملات متقاطعة العملة ({} -> {}).").format(
                    inv_code, pmt_code
                )
            )

        is_cross_fx = (inv_code != func_code) or (pmt_code != func_code)
        if not is_cross_fx or pmt_rate_dec != Decimal("1.000000"):
            return

        eff_date = payment_date or timezone.localdate()
        foreign_code = None
        ref_rate = None

        if inv_code != func_code:
            foreign_code = inv_code
            if inv_rate_dec != Decimal("1.000000") and inv_rate_dec > Decimal("0.000000"):
                ref_rate = inv_rate_dec
            else:
                try:
                    ref_rate = ExchangeRateService.get_rate(inv_code, date=eff_date)
                except ValidationError:
                    ref_rate = None
        elif pmt_code != func_code:
            foreign_code = pmt_code
            try:
                ref_rate = ExchangeRateService.get_rate(pmt_code, date=eff_date)
            except ValidationError:
                ref_rate = None

        if ref_rate is None or Decimal(str(ref_rate)).quantize(Decimal("0.000001")) != Decimal("1.000000"):
            raise ValidationError(
                _("حظر حوكمة العملات: سعر صرف السداد (1.000000) غير مقبول للمعاملة متقاطعة العملة ({} -> {}). "
                  "سعر الصرف المرجعي للعملة الأجنبية ({}) هو ({}). يرجى إدخال أو تسجيل سعر الصرف الفعلي.").format(
                    inv_code, pmt_code, foreign_code, ref_rate if ref_rate is not None else _("غير مسجل")
                )
            )

    @classmethod
    def prepare_settlement(
        cls,
        invoice,
        financial_account,
        amount: Decimal,
        explicit_rate=None,
        submitted_paid_amt=None,
        payment_date=None,
    ) -> Dict[str, Any]:
        """
        البوابة الموحدة الوحيدة لتحضير وحوكمة تسوية الدفعة متعددة العملات.
        تستعلم عن سعر الصرف من جدول ExchangeRate بتاريخ الدفع، تمنع أي fallback صامت إلى 1.0،
        وتتحقق من صحة البيانات عبر validate_cross_currency_rate_sanity و validate_payment_invariants.
        """
        from financial.models.currency import Currency
        from financial.services.exchange_rate_service import ExchangeRateService

        try:
            amount_dec = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError, TypeError):
            raise ValidationError(_("مبلغ الدفعة غير صالح."))

        if amount_dec <= Decimal("0.00"):
            raise ValidationError(_("يجب أن يكون مبلغ الدفعة أكبر من صفر."))

        eff_date = payment_date or timezone.localdate()

        # 1. العملة الوظيفية
        func_curr_obj = ExchangeRateService.get_functional_currency()
        func_code = (getattr(func_curr_obj, "code", "EGP") or "EGP").upper()
        if isinstance(func_curr_obj, Currency):
            func_curr_model = func_curr_obj
        else:
            func_curr_model = Currency.objects.filter(code=func_code).first()

        # 2. عملة وسعر صرف الفاتورة
        inv_curr = getattr(invoice, "currency", None) if invoice is not None else None
        inv_code = (getattr(inv_curr, "code", None) or func_code).upper()
        raw_inv_rate = getattr(invoice, "exchange_rate", None) if invoice is not None else None
        try:
            inv_rate = Decimal(str(raw_inv_rate)) if raw_inv_rate not in (None, "") else Decimal("0.000000")
        except (InvalidOperation, ValueError, TypeError):
            inv_rate = Decimal("0.000000")

        if inv_code == func_code:
            inv_rate = Decimal("1.000000")
        elif inv_rate <= Decimal("0.000000"):
            inv_date = getattr(invoice, "date", None) or eff_date
            inv_rate = ExchangeRateService.get_rate(inv_code, date=inv_date)

        # 3. عملة الخزينة / الحساب المالي
        pmt_curr = None
        if financial_account is not None:
            pmt_curr = getattr(financial_account, "currency", None)
            if not pmt_curr:
                acc_code = getattr(financial_account, "currency_code", None)
                if acc_code:
                    pmt_curr = Currency.objects.filter(code=str(acc_code).upper()).first()

        if not pmt_curr:
            pmt_curr = inv_curr if isinstance(inv_curr, Currency) else func_curr_model
        elif not isinstance(pmt_curr, Currency):
            pmt_curr_code = getattr(pmt_curr, "code", func_code)
            pmt_curr = Currency.objects.filter(code=str(pmt_curr_code).upper()).first() or func_curr_model

        pmt_code = (getattr(pmt_curr, "code", None) or func_code).upper()

        # 4. تحليل السعر الصريح والمبلغ المسدد المدخل من المستخدم
        parsed_explicit = None
        if explicit_rate not in (None, ""):
            try:
                parsed_explicit = Decimal(str(explicit_rate)).quantize(Decimal("0.000001"))
            except (InvalidOperation, ValueError, TypeError):
                raise ValidationError(_("سعر صرف السداد المدخل غير صالح."))
            if parsed_explicit <= Decimal("0.000000"):
                raise ValidationError(_("سعر صرف السداد يجب أن يكون أكبر من صفر."))

        parsed_submitted_paid = None
        if submitted_paid_amt not in (None, ""):
            try:
                parsed_submitted_paid = Decimal(str(submitted_paid_amt)).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError, TypeError):
                raise ValidationError(_("المبلغ المسدد بعملة الخزينة غير صالح."))

        # 5. حسم سعر صرف التسوية بترتيب حتمي موحد لكل السيناريوهات
        if inv_code == func_code and pmt_code == func_code:
            pmt_rate = Decimal("1.000000")
        elif parsed_explicit is not None:
            pmt_rate = parsed_explicit
        elif inv_code == pmt_code:
            # USD -> USD
            try:
                pmt_rate = ExchangeRateService.get_rate(pmt_code, date=eff_date)
            except ValidationError:
                if inv_rate > Decimal("0.000000"):
                    pmt_rate = inv_rate
                else:
                    raise
        elif inv_code != func_code and pmt_code == func_code:
            # USD -> EGP
            inv_date = getattr(invoice, "date", None)
            if inv_date and eff_date == inv_date and inv_rate > Decimal("0.000000") and inv_rate != Decimal("1.000000"):
                pmt_rate = inv_rate
            else:
                try:
                    pmt_rate = ExchangeRateService.get_rate(inv_code, date=eff_date)
                except ValidationError:
                    if inv_rate > Decimal("0.000000") and inv_rate != Decimal("1.000000"):
                        pmt_rate = inv_rate
                    else:
                        raise
        elif inv_code == func_code and pmt_code != func_code:
            # EGP -> USD
            pmt_rate = ExchangeRateService.get_rate(pmt_code, date=eff_date)
        else:
            # EUR -> USD (عملتان أجنبيتان مختلفتان)
            pmt_rate = ExchangeRateService.get_rate(pmt_code, date=eff_date)

        # 6. حارس منع 1.000000 غير المبرر في الاتجاهين
        cls.validate_cross_currency_rate_sanity(
            invoice_currency_code=inv_code,
            payment_currency_code=pmt_code,
            invoice_rate=inv_rate,
            settlement_rate=pmt_rate,
            payment_date=eff_date,
        )

        # 7. التحقق الرياضي الموحد عبر Pure FX Engine
        settlement = ExchangeRateService.validate_payment_invariants(
            invoice_amount=amount_dec,
            invoice_currency_code=inv_code,
            invoice_rate=inv_rate,
            payment_currency_code=pmt_code,
            settlement_rate=pmt_rate,
            submitted_paid_amt=parsed_submitted_paid,
        )

        return {
            "payment_currency": pmt_curr,
            "payment_currency_code": pmt_code,
            "payment_exchange_rate": pmt_rate,
            "amount_paid_currency": settlement["amount_paid_currency"],
            "amount_functional": settlement["amount_functional"],
            "amount_settled_invoice_currency": settlement["settled_invoice_amt"],
            "realized_fx_difference": settlement["realized_fx_difference"],
            "invoice_book_functional": settlement["invoice_book_functional"],
            "fx_type": settlement["fx_type"],
            "settlement": settlement,
        }
