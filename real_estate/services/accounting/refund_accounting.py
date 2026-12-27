# -*- coding: utf-8 -*-
"""
Refund Accounting Mixin - قيود رد وصرف استردادات الحجوزات والتسويات المشروطة بإعادة البيع
"""
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from financial.models.chart_of_accounts import ChartOfAccounts
from financial.models.journal_entry import JournalEntry
from financial.services.role_registry import AccountRoleNames
from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData

from .base import RealEstateAccountingBaseMixin


class RefundAccountingMixin(RealEstateAccountingBaseMixin):
    """قيود رد جدية الحجز وصرف تسويات الإلغاء ومستحقات إعادة البيع."""

    @classmethod
    def post_booking_refund(
        cls,
        booking,
        payment_account: ChartOfAccounts,
        user,
        reference: str = ""
    ) -> JournalEntry:
        """
        Event 1c: إثبات رد وصرف جدية الحجز للعميل عند إلغاء الحجز (Booking Holding Fee Refund)
        Dr: Customer Booking Advances (21101) [إقفال الأمانات]
        Cr: Cash / Bank (111xx) [صرف المبلغ للعميل]
        """
        deposit_amt = getattr(booking, 'holding_deposit', Decimal('0.00'))
        deposit_dec = Decimal(str(deposit_amt))
        if deposit_dec <= Decimal("0.00"):
            raise ValidationError(_("مبلغ جدية الحجز المطلوب رده يجب أن يكون أكبر من الصفر."))

        booking_advance_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_BOOKING_ADVANCE.value,
            fallback_code="21101"
        )

        curr_code = getattr(booking, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(booking, 'exchange_rate', '1.000000') or '1.000000'))
        is_foreign = (currency_str != 'EGP')

        if is_foreign and rate > Decimal("0.00"):
            functional_deposit = (deposit_dec * rate).quantize(Decimal('0.01'))
            foreign_deposit = deposit_dec
        else:
            functional_deposit = deposit_dec
            foreign_deposit = Decimal('0.00')

        proj_code = booking.unit.project.code if booking.unit and booking.unit.project else None

        lines = [
            JournalEntryLineData(
                account_code=booking_advance_account.code,
                debit=functional_deposit,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_deposit if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"رد أمانات جدية حجز الوحدة {booking.unit.unit_code} للعميل {booking.customer.name}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=payment_account.code,
                debit=Decimal("0.00"),
                credit=functional_deposit,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_deposit if is_foreign else Decimal('0.00'),
                description=f"صرف واسترداد جدية حجز الوحدة {booking.unit.unit_code} - استمارة {booking.booking_number}",
                project=proj_code
            ),
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='UnitBooking',
            object_id=booking.id,
            operation='holding_fee_refund'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='UnitBooking',
            source_id=booking.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='payment_voucher',
            description=f"رد واسترداد جدية حجز الوحدة {booking.unit.unit_code} للعميل {booking.customer.name}",
            reference=reference or f"REF-{booking.booking_number}",
            date=timezone.localdate()
        )

    @classmethod
    def disburse_refund(
        cls,
        settlement_id: int,
        requested_amount: Decimal,
        payout_currency,
        method: str,
        payment_account=None,
        cheque_data: dict = None,
        idempotency_key: str = None,
        payment_date=None,
        is_full_sweep: bool = False,
        user=None
    ):
        """
        صرف استرداد الحجز (نقداً، بنكياً، أو بشيك) بالخوارزمية الدقيقة V14:
        1. التحقق الاستباقي الصارم من وسيلة الصرف وإيجابية المبلغ.
        2. الفحص السريع قبل الأقفال (Pre-Lock Fast Path) لمفتاح منع التكرار.
        3. حيازة الأقفال بالترتيب الهرمي الصارم (Level 1: payment_account, Level 2: settlement).
        4. فحص اتساق المؤشر النشط.
        5. فحص مفتاح التكرار فوراً بعد القفل (Post-Lock Idempotency First).
        6. حراسة الرصيد الصفري للطلبات الجديدة حصراً.
        7. حل أسعار الصرف الثنائية والحساب بدقة كاملة وتأجيل التقريب.
        8. الحصر الصارم لسماحية التقريب باشتراط التصفية الكاملة صراحة (is_full_sweep=True).
        9. التفكيك الرياضي المتوازن للانحراف المحاسبي (pure_fx_diff + rounding_amount_func).
        10. التنفيذ المحاسبي والتشغيلي (محرك الشيكات أو قيود النقد/البنك مع مطابقة الأستاذ المساعد).
        11. إنشاء سجل الصرف وتحديث أرصدة وحالة التسوية.
        """
        from real_estate.models.refund import BookingCancellationSettlement, RefundDisbursementPayment
        from cheques.models.cheque import Cheque, ChequeType, ChequeStatus, ChequePurpose
        from cheques.services.accounting_service import ChequeAccountingService
        from financial.services.exchange_rate_service import ExchangeRateService

        # 1. التحقق الاستباقي الصارم من وسيلة الصرف وإيجابية المبلغ المطلوب
        if method not in RefundDisbursementPayment.DisbursementMethod.values:
            raise ValidationError(
                _("وسيلة الصرف '%(m)s' غير مقبولة. الوسائل المعتمدة: نقد، تحويل بنكي، شيك.") % {'m': method}
            )

        idempotency_key = (idempotency_key or '').strip()
        if not idempotency_key:
            raise ValidationError(_("مفتاح منع التكرار (idempotency_key) إلزامي لكافة عمليات الصرف."))

        if requested_amount <= Decimal('0.00'):
            raise ValidationError(_("يجب أن يكون مبلغ الصرف أكبر من الصفر."))

        if payment_date is None:
            payment_date = timezone.localdate()

        # 2. الفحص السريع قبل الأقفال (Pre-Lock Fast Path)
        existing = RefundDisbursementPayment.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            if cls._verify_idempotency_fingerprint(existing, settlement_id, requested_amount, payout_currency, method, payment_account, cheque_data):
                return existing
            raise ValidationError(_("تعارض في مفتاح منع التكرار: المفتاح مستخدم مسبقاً لعملية صرف بمعلمات مختلفة."))

        # 3. حيازة الأقفال بالترتيب الهرمي الصارم (Hierarchical Lock Acquisition)
        with transaction.atomic():
            # المستوى الأول: قفل حساب البنك/الخزينة إن وُجد
            locked_account = None
            if payment_account:
                locked_account = ChartOfAccounts.objects.select_for_update().get(pk=payment_account.pk)
                if not locked_account.is_active or not locked_account.is_leaf:
                    raise ValidationError(_("حساب الصرف المحدد يجب أن يكون حساباً تحليلياً نشطاً."))
                if locked_account.account_type.category != 'asset':
                    raise ValidationError(_("حساب الصرف المحدد ليس حساب أصول نقدية أو بنكية صالحاً."))

                is_cash_or_bank = (
                    getattr(locked_account, 'is_cash_account', False)
                    or getattr(locked_account, 'is_bank_account', False)
                    or (locked_account.code and (
                        (str(locked_account.code).startswith('111') and not str(locked_account.code).startswith('1119'))
                        or str(locked_account.code).startswith('1020')
                    ))
                )
                if not is_cash_or_bank:
                    raise ValidationError(_("حساب الصرف المحدد ليس حساب خزينة نقدية أو بنك معتمداً للصرف."))
            elif method in [RefundDisbursementPayment.DisbursementMethod.CASH, RefundDisbursementPayment.DisbursementMethod.BANK_TRANSFER]:
                raise ValidationError(_("يجب تحديد حساب الخزينة أو البنك المنصرف منه."))

            # المستوى الثاني: قفل صف التسوية
            try:
                locked_settlement = BookingCancellationSettlement.objects.select_for_update().get(pk=settlement_id)
            except BookingCancellationSettlement.DoesNotExist:
                raise ValidationError(_("قرار تسوية الإلغاء المطلوب غير موجود."))

            # فحص اتساق المؤشر النشط
            if not locked_settlement.is_active or (locked_settlement.booking and locked_settlement.booking.active_cancellation_settlement_id != locked_settlement.id):
                raise ValidationError(_("التسوية المحددة ليست التسوية السارية لهذا الحجز."))

            # 4. إعادة فحص مفتاح التكرار فوراً بعد القفل (Post-Lock Idempotency First)
            existing_locked = RefundDisbursementPayment.objects.filter(idempotency_key=idempotency_key).first()
            if existing_locked:
                if cls._verify_idempotency_fingerprint(existing_locked, settlement_id, requested_amount, payout_currency, method, payment_account, cheque_data):
                    return existing_locked
                raise ValidationError(_("تعارض في مفتاح منع التكرار: المفتاح مستخدم مسبقاً لعملية صرف بمعلمات مختلفة."))

            # 5. حراسة الرصيد الصفري الصارمة للطلبات الجديدة حصراً
            if locked_settlement.remaining_disbursable_amount <= Decimal('0.00'):
                raise ValidationError(
                    _("لا يوجد رصيد متبقٍ متاح للصرف في قرار التسوية (المتبقي: %(rem)s %(curr)s).") % {
                        'rem': locked_settlement.remaining_disbursable_amount,
                        'curr': locked_settlement.currency.code
                    }
                )

            # 6. حل أسعار الصرف الثنائية والحساب بدقة كاملة
            func_curr = ExchangeRateService.get_functional_currency()

            payout_to_func_rate = ExchangeRateService.get_rate(
                from_code=payout_currency.code,
                to_code=func_curr.code,
                date=payment_date
            ) if payout_currency.code != func_curr.code else Decimal('1.000000')

            settlement_to_func_rate = ExchangeRateService.get_rate(
                from_code=locked_settlement.currency.code,
                to_code=func_curr.code,
                date=payment_date
            ) if locked_settlement.currency.code != func_curr.code else Decimal('1.000000')

            # احتساب المعادل بدقة كاملة وتأجيل التقريب
            penny_rounding_diff = Decimal('0.0000')
            if payout_currency.id == locked_settlement.currency_id:
                settlement_currency_equivalent = requested_amount
            else:
                raw_equivalent = (requested_amount * payout_to_func_rate) / settlement_to_func_rate
                prec = Decimal('10') ** -getattr(locked_settlement.currency, 'decimal_places', 2)
                settlement_currency_equivalent = raw_equivalent.quantize(prec, rounding=ROUND_HALF_UP)

                if settlement_currency_equivalent <= Decimal('0.00'):
                    raise ValidationError(_("المعادل بعملة التسوية المحسوب غير صالح (أقل من أو يساوي الصفر)."))

                # الحصر الصارم لسماحية التقريب باشتراط التصفية الكاملة صراحة (is_full_sweep=True)
                tolerance = getattr(locked_settlement.currency, 'rounding_tolerance', Decimal('0.05'))
                diff_from_rem = settlement_currency_equivalent - locked_settlement.remaining_disbursable_amount
                if Decimal('0.00') < diff_from_rem <= tolerance and is_full_sweep:
                    penny_rounding_diff = diff_from_rem
                    settlement_currency_equivalent = locked_settlement.remaining_disbursable_amount

            if settlement_currency_equivalent > locked_settlement.remaining_disbursable_amount:
                raise ValidationError(
                    _("المعادل بعملة التسوية (%(equiv)s %(curr)s) يتجاوز الرصيد المتبقي المتاح للصرف (%(rem)s %(curr)s).") % {
                        'equiv': settlement_currency_equivalent,
                        'rem': locked_settlement.remaining_disbursable_amount,
                        'curr': locked_settlement.currency.code
                    }
                )

            # 7. التفكيك الرياضي المتوازن للانحراف المحاسبي
            functional_payout = (requested_amount * payout_to_func_rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            functional_advance_settled = (settlement_currency_equivalent * locked_settlement.exchange_rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            total_variance = functional_payout - functional_advance_settled

            rounding_amount_func = Decimal('0.00')
            if penny_rounding_diff > Decimal('0.0000'):
                rounding_amount_func = (penny_rounding_diff * locked_settlement.exchange_rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

            pure_fx_diff = total_variance - rounding_amount_func

            # 8. التنفيذ المحاسبي والتشغيلي بحسب وسيلة الصرف
            cheque_obj = None
            journal_entry_obj = None
            clearing_entry_obj = None
            payment_status = RefundDisbursementPayment.PaymentStatus.ISSUED

            booking_advance_account = cls.get_or_resolve_account(
                AccountRoleNames.REAL_ESTATE_BOOKING_ADVANCE.value,
                fallback_code="21101"
            )

            # حساب المبلغ والعملة الأجنبية للأمانات المستردة
            advance_foreign_amount = settlement_currency_equivalent if not locked_settlement.currency.is_functional else Decimal('0.00')

            if method == RefundDisbursementPayment.DisbursementMethod.CHEQUE:
                if not cheque_data or not cheque_data.get('cheque_number'):
                    raise ValidationError(_("بيانات الشيك ورقم الشيك إلزامية للصرف بشيك."))

                # أ. إنشاء الشيك بحالة مسودة DRAFT بالحقول الفعلية
                cheque_obj = Cheque.objects.create(
                    cheque_type=ChequeType.PAYABLE,
                    purpose=ChequePurpose.CUSTOMER_REFUND,
                    status=ChequeStatus.DRAFT,
                    customer=locked_settlement.booking.customer,
                    amount=requested_amount,
                    currency=payout_currency,
                    original_exchange_rate=payout_to_func_rate,
                    issue_date=payment_date,
                    due_date=cheque_data.get('due_date', payment_date),
                    cheque_number=str(cheque_data.get('cheque_number')).strip(),
                    drawer_bank_name=cheque_data.get('drawer_bank_name') or (locked_account.name if locked_account else ''),
                    payee_name=cheque_data.get('payee_name') or locked_settlement.booking.customer.name,
                    deposit_bank_account=locked_account,
                    created_by=user,
                )

                # ب. استدعاء حركة الإصدار مع تمرير بيانات الأمانات الأجنبية الكاملة لمطابقة الأستاذ المساعد
                issue_result = ChequeAccountingService.issue_cheque(
                    cheque_or_id=cheque_obj.id,
                    user=user,
                    idempotency_key=f"ISS-REFUND-{idempotency_key}",
                    bank_account_id=locked_account.id if locked_account else None,
                    booking_advance_account_id=booking_advance_account.id,
                    advance_currency_code=locked_settlement.currency.code,
                    advance_exchange_rate=locked_settlement.exchange_rate,
                    advance_foreign_amount=advance_foreign_amount,
                    advance_book_value_functional=functional_advance_settled,
                    pure_fx_diff=pure_fx_diff,
                    rounding_amount_func=rounding_amount_func
                )
                cheque_obj = issue_result["cheque"]
                journal_entry_obj = issue_result.get("journal_entry")
                payment_status = RefundDisbursementPayment.PaymentStatus.ISSUED

            elif method in [RefundDisbursementPayment.DisbursementMethod.CASH, RefundDisbursementPayment.DisbursementMethod.BANK_TRANSFER]:
                # إعداد أسطر القيد المحاسبي المتوازن تماماً
                proj_code = (
                    locked_settlement.booking.unit.project.code
                    if locked_settlement.booking and locked_settlement.booking.unit and locked_settlement.booking.unit.project
                    else None
                )
                lines = [
                    JournalEntryLineData(
                        account_code=booking_advance_account.code,
                        debit=functional_advance_settled,
                        credit=Decimal("0.00"),
                        currency=locked_settlement.currency.code,
                        exchange_rate=locked_settlement.exchange_rate,
                        foreign_debit=advance_foreign_amount,
                        foreign_credit=Decimal("0.00"),
                        description=f"رد جدية حجز - حجز {locked_settlement.booking.booking_number} - تسوية {locked_settlement.settlement_number}",
                        project=proj_code
                    ),
                    JournalEntryLineData(
                        account_code=locked_account.code,
                        debit=Decimal("0.00"),
                        credit=functional_payout,
                        currency=payout_currency.code,
                        exchange_rate=payout_to_func_rate,
                        foreign_debit=Decimal("0.00"),
                        foreign_credit=requested_amount if not payout_currency.is_functional else Decimal('0.00'),
                        description=f"صرف استرداد حجز نقد/بنك - تسوية {locked_settlement.settlement_number}",
                        project=proj_code
                    )
                ]

                if pure_fx_diff > Decimal('0.00'):
                    fx_loss_acc = cls.get_or_resolve_account(AccountRoleNames.FX_REALIZED_LOSS.value, fallback_code="54300")
                    lines.append(JournalEntryLineData(
                        account_code=fx_loss_acc.code,
                        debit=pure_fx_diff,
                        credit=Decimal("0.00"),
                        currency=func_curr.code,
                        exchange_rate=Decimal("1.000000"),
                        description=f"خسائر فروق عملة محققة - تسوية {locked_settlement.settlement_number}"
                    ))
                elif pure_fx_diff < Decimal('0.00'):
                    fx_gain_acc = cls.get_or_resolve_account(AccountRoleNames.FX_REALIZED_GAIN.value, fallback_code="43100")
                    lines.append(JournalEntryLineData(
                        account_code=fx_gain_acc.code,
                        debit=Decimal("0.00"),
                        credit=abs(pure_fx_diff),
                        currency=func_curr.code,
                        exchange_rate=Decimal("1.000000"),
                        description=f"أرباح فروق عملة محققة - تسوية {locked_settlement.settlement_number}"
                    ))

                if rounding_amount_func > Decimal('0.00'):
                    round_acc = cls.get_or_resolve_account(AccountRoleNames.ROUNDING_DIFFERENCE_ACCOUNT.value, fallback_code="54400")
                    lines.append(JournalEntryLineData(
                        account_code=round_acc.code,
                        debit=rounding_amount_func,
                        credit=Decimal("0.00"),
                        currency=func_curr.code,
                        exchange_rate=Decimal("1.000000"),
                        description=f"فروق تقريب كسور العملة عند تصفية الاسترداد - تسوية {locked_settlement.settlement_number}"
                    ))

                gateway = AccountingGateway()
                src_model = 'UnitBooking' if locked_settlement.booking_id else 'BookingCancellationSettlement'
                src_id = locked_settlement.booking_id if locked_settlement.booking_id else locked_settlement.id
                journal_entry_obj = gateway.create_journal_entry(
                    source_module='real_estate',
                    source_model=src_model,
                    source_id=src_id,
                    lines=lines,
                    idempotency_key=f"JE:real_estate:{src_model}:{src_id}:refund_{idempotency_key}",
                    user=user,
                    entry_type='payment_voucher',
                    description=f"صرف رد حجز {locked_settlement.booking.booking_number} عبر {locked_account.name}",
                    reference=f"REFUND-{locked_settlement.settlement_number}",
                    date=payment_date
                )
                clearing_entry_obj = journal_entry_obj
                payment_status = RefundDisbursementPayment.PaymentStatus.CLEARED

            # 9. إنشاء سجل الصرف
            payment = RefundDisbursementPayment.objects.create(
                idempotency_key=idempotency_key,
                settlement=locked_settlement,
                method=method,
                status=payment_status,
                payment_date=payment_date,
                amount=requested_amount,
                payout_currency=payout_currency,
                payout_exchange_rate=payout_to_func_rate,
                settlement_currency_equivalent=settlement_currency_equivalent,
                functional_amount=functional_payout,
                realized_fx_gain_loss=pure_fx_diff,
                rounding_difference=penny_rounding_diff,
                cheque=cheque_obj,
                payment_account=locked_account,
                journal_entry=journal_entry_obj,
                clearing_journal_entry=clearing_entry_obj,
                processed_by=user
            )

            # 10. تحديث أرصدة وحالة التسوية
            locked_settlement.recalculate_balances()
            locked_settlement.save(update_fields=['committed_amount', 'cleared_amount', 'remaining_disbursable_amount', 'status'])

            if locked_settlement.cleared_amount >= locked_settlement.net_refundable_amount and locked_settlement.net_refundable_amount > Decimal('0.00'):
                from real_estate.models.booking import UnitBooking
                if locked_settlement.booking and locked_settlement.booking.status != UnitBooking.BookingStatus.CANCELLED_REFUNDED:
                    locked_settlement.booking.status = UnitBooking.BookingStatus.CANCELLED_REFUNDED
                    locked_settlement.booking.save(update_fields=['status', 'updated_at'])

            return payment

    @classmethod
    def post_resale_contingent_refund_disbursement(
        cls,
        refund_record,
        payment_account: ChartOfAccounts,
        user,
        reference: str = ""
    ) -> JournalEntry:
        """
        صرف مستحقات العميل المفسوخ عقده بعد إعادة طرح الوحدة وتوافر السيولة من المشتري الجديد:
        Dr: Forfeited Contract Balances Payable (21701)
        Cr: Cash / Bank (111xx)
        """
        amount = Decimal(str(refund_record.net_refundable_amount or Decimal("0.00")))
        if amount <= Decimal("0.00"):
            raise ValidationError(_("مبلغ المستحقات المصرح بصرفه يجب أن يكون أكبر من الصفر."))

        liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_FORFEITED_BALANCES.value,
            fallback_code="21701"
        )

        unit = refund_record.unit
        proj_code = unit.project.code if unit and unit.project else None

        lines = [
            JournalEntryLineData(
                account_code=liability_account.code,
                debit=amount,
                credit=Decimal("0.00"),
                currency="EGP",
                description=f"صرف مستحقات عميل عقد مفسوخ بعد إعادة البيع - العميل: {refund_record.customer.name}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=payment_account.code,
                debit=Decimal("0.00"),
                credit=amount,
                currency="EGP",
                description=f"سداد مستحقات فسخ الوحدة {unit.unit_code} للعميل {refund_record.customer.name}",
                project=proj_code
            ),
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='ResaleContingentRefund',
            object_id=refund_record.id,
            operation='disbursement'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='ResaleContingentRefund',
            source_id=refund_record.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='transaction',
            description=f"صرف مستحقات فسخ وإعادة بيع الوحدة {unit.unit_code}",
            reference=reference or refund_record.refund_number,
            date=timezone.localdate()
        )
