# -*- coding: utf-8 -*-
"""
Booking Accounting Mixin - قيود جدية الحجز وتحويلها ومصادرتها
"""
from decimal import Decimal
from typing import List, Optional

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from financial.models.chart_of_accounts import ChartOfAccounts
from financial.models.journal_entry import JournalEntry
from financial.services.role_registry import AccountRoleNames
from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData

from .base import RealEstateAccountingBaseMixin


class BookingAccountingMixin(RealEstateAccountingBaseMixin):
    """قيود تحصيل وتحويل ومصادرة جدية حجز الوحدات العقارية."""

    @classmethod
    def post_booking_holding_fee(
        cls,
        booking,
        payment_account: ChartOfAccounts,
        user,
        reference: str = ""
    ) -> JournalEntry:
        """
        Event 1: إثبات تحصيل جدية الحجز (Booking Holding Fee)
        Dr: Cash / Bank (111xx)
        Cr: Customer Booking Advances (21101)
        """
        deposit_amt = getattr(booking, 'holding_deposit', None)
        if deposit_amt is None:
            deposit_amt = getattr(booking, 'deposit_amount', Decimal('0.00'))
        deposit_dec = Decimal(str(deposit_amt))

        if deposit_dec <= Decimal("0.00"):
            raise ValidationError(_("مبلغ جدية الحجز يجب أن يكون أكبر من الصفر."))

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

        lines = [
            JournalEntryLineData(
                account_code=payment_account.code,
                debit=functional_deposit,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_deposit if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"تحصيل جدية حجز الوحدة {booking.unit.unit_code} - إيصال {booking.booking_number}",
                project=booking.unit.project.code if booking.unit and booking.unit.project else None
            ),
            JournalEntryLineData(
                account_code=booking_advance_account.code,
                debit=Decimal("0.00"),
                credit=functional_deposit,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_deposit if is_foreign else Decimal('0.00'),
                description=f"أمانات جدية حجز معلقة - العميل {booking.customer.name}",
                project=booking.unit.project.code if booking.unit and booking.unit.project else None
            ),
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='UnitBooking',
            object_id=booking.id,
            operation='holding_fee'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='UnitBooking',
            source_id=booking.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='receipt_voucher',
            description=f"تحصيل جدية حجز الوحدة {booking.unit.unit_code} للعميل {booking.customer.name}",
            reference=reference or booking.booking_number,
            date=booking.booking_date
        )

    @classmethod
    def post_booking_conversion(
        cls,
        booking,
        contract,
        user,
        additional_down_payment: Decimal = Decimal("0.00"),
        payment_account: Optional[ChartOfAccounts] = None,
        reference: str = "",
        converted_holding_deposit: Optional[Decimal] = None
    ) -> JournalEntry:
        """
        Event 1b: تحويل جدية الحجز إلى دفعة مقدمة تعاقدية رسمية (Booking Conversion to Down Payment)
        Dr: Customer Booking Advances (21101) [بمبلغ جدية الحجز المحول]
        Dr: Cash / Bank (111xx) [بالمبلغ الإضافي لمقدم التعاقد إن وُجد]
        Cr: Real Estate Contract Liability - Down Payment (21102) [بإجمالي مقدم التعاقد]
        """
        booking_advance_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_BOOKING_ADVANCE.value,
            fallback_code="21101"
        )
        contract_liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value,
            fallback_code="21102"
        )

        if converted_holding_deposit is not None:
            holding_fee = Decimal(str(converted_holding_deposit))
        else:
            dep_val = getattr(booking, 'holding_deposit', None)
            if dep_val is None:
                dep_val = getattr(booking, 'deposit_amount', Decimal('0.00'))
            holding_fee = Decimal(str(dep_val))
        extra_down = Decimal(str(additional_down_payment or Decimal("0.00")))
        total_down_payment = holding_fee + extra_down

        if total_down_payment <= Decimal("0.00"):
            raise ValidationError(_("إجمالي مقدم التعاقد المحول يجب أن يكون أكبر من الصفر."))

        if extra_down > Decimal("0.00") and not payment_account:
            raise ValidationError(_("يجب تحديد حساب الخزينة أو البنك لتحصيل الدفعة النقدية الإضافية."))

        # استخراج بيانات عملة وسعر صرف جدية الحجز الأصلية
        booking_curr = getattr(booking, 'currency', None)
        booking_curr_str = getattr(booking_curr, 'code', 'EGP') if booking_curr else 'EGP'
        booking_rate = Decimal(str(getattr(booking, 'exchange_rate', '1.000000') or '1.000000'))
        booking_is_foreign = (booking_curr_str != 'EGP')

        # القيمة الوظيفية الدقيقة لجدية الحجز المسجلة بحساب أمانات الحجز 21101 لإقفاله تماماً دون أي تشويه
        if booking_is_foreign and booking_rate > Decimal("0.00"):
            func_holding = (holding_fee * booking_rate).quantize(Decimal('0.01'))
            foreign_holding = holding_fee
        else:
            func_holding = holding_fee
            foreign_holding = Decimal('0.00')

        # استخراج بيانات عملة وسعر صرف العقد النهائي
        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        proj_code = contract.project.code if contract.project else None
        is_foreign = (currency_str != 'EGP')

        # احتساب معادل جدية الحجز بعملة العقد
        if currency_str == booking_curr_str:
            contract_holding_fee = holding_fee
        else:
            if is_foreign and rate > Decimal("0.00"):
                contract_holding_fee = (func_holding / rate).quantize(Decimal('0.01'))
            else:
                contract_holding_fee = func_holding

        # احتساب القيمة الوظيفية والمحلية للدفعة الإضافية
        if is_foreign and rate > Decimal("0.00"):
            func_extra = (extra_down * rate).quantize(Decimal('0.01'))
            foreign_extra = extra_down
        else:
            func_extra = extra_down
            foreign_extra = Decimal('0.00')

        func_total = func_holding + func_extra
        foreign_total_down = (contract_holding_fee + foreign_extra) if is_foreign else Decimal('0.00')

        lines: List[JournalEntryLineData] = []
        if holding_fee > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=booking_advance_account.code,
                    debit=func_holding,
                    credit=Decimal("0.00"),
                    currency=booking_curr_str,
                    exchange_rate=booking_rate,
                    foreign_debit=foreign_holding if booking_is_foreign else Decimal('0.00'),
                    foreign_credit=Decimal("0.00"),
                    description=f"تحويل جدية الحجز {booking.booking_number} لمقدم تعاقد العقد {contract.contract_number}",
                    project=proj_code
                )
            )

        if extra_down > Decimal("0.00") and payment_account:
            lines.append(
                JournalEntryLineData(
                    account_code=payment_account.code,
                    debit=func_extra,
                    credit=Decimal("0.00"),
                    currency=currency_str,
                    exchange_rate=rate,
                    foreign_debit=foreign_extra if is_foreign else Decimal('0.00'),
                    foreign_credit=Decimal("0.00"),
                    description=f"سداد استكمال مقدم التعاقد للعقد {contract.contract_number}",
                    project=proj_code
                )
            )

        lines.append(
            JournalEntryLineData(
                account_code=contract_liability_account.code,
                debit=Decimal("0.00"),
                credit=func_total,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_total_down if is_foreign else Decimal('0.00'),
                description=f"التزامات عقد بيع وحدة - مقدم تعاقد العقد {contract.contract_number}",
                project=proj_code
            )
        )

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyContract',
            object_id=contract.id,
            operation='booking_conversion'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='PropertyContract',
            source_id=contract.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='sales_invoice',
            description=f"تسوية مقدم التعاقد للعقد {contract.contract_number} للعميل {contract.customer.name}",
            reference=reference or contract.contract_number,
            date=contract.contract_date
        )

    @classmethod
    def post_booking_forfeiture(
        cls,
        booking,
        user,
        amount: Optional[Decimal] = None,
        reference: str = ""
    ) -> JournalEntry:
        """
        Event 1d: إثبات مصادرة جدية الحجز أو خصم المصاريف الإدارية كإيرادات عند إلغاء الحجز (Booking Holding Fee Forfeiture)
        Dr: Customer Booking Advances (21101) [إقفال الأمانات]
        Cr: Penalty Income / Forfeited Fee (42201) [إيرادات غرامات ومصادرات]
        """
        if amount is not None:
            deposit_dec = Decimal(str(amount))
        else:
            deposit_amt = getattr(booking, 'holding_deposit', Decimal('0.00'))
            deposit_dec = Decimal(str(deposit_amt))

        if deposit_dec <= Decimal("0.00"):
            raise ValidationError(_("مبلغ جدية الحجز المطلوب مصادرته يجب أن يكون أكبر من الصفر."))

        booking_advance_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_BOOKING_ADVANCE.value,
            fallback_code="21101"
        )
        penalty_income_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_FORFEITED_INCOME.value,
            fallback_code="42201"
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
                description=f"مصادرة أو خصم أمانة حجز الوحدة {booking.unit.unit_code} للعميل {booking.customer.name}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=penalty_income_account.code,
                debit=Decimal("0.00"),
                credit=functional_deposit,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_deposit if is_foreign else Decimal('0.00'),
                description=f"إيرادات مصادرة أو خصم جدية حجز - استمارة {booking.booking_number}",
                project=proj_code
            ),
        ]

        op_suffix = f"forfeiture_{deposit_dec}" if amount is not None else "holding_fee_forfeiture"
        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='UnitBooking',
            object_id=booking.id,
            operation=op_suffix
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='UnitBooking',
            source_id=booking.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='journal_voucher',
            description=f"مصادرة أو خصم مصاريف جدية حجز الوحدة {booking.unit.unit_code} للعميل {booking.customer.name}",
            reference=reference or f"FORF-{booking.booking_number}",
            date=timezone.localdate()
        )
