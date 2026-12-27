# -*- coding: utf-8 -*-
"""
Contract & Installment Accounting Mixin - قيود مقدم التعاقد المباشر والشيكات والأقساط النقدية
"""
from decimal import Decimal
from typing import Optional

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from financial.models.chart_of_accounts import ChartOfAccounts
from financial.models.journal_entry import JournalEntry
from financial.services.role_registry import AccountRoleNames
from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData

from .base import RealEstateAccountingBaseMixin


class ContractInstallmentAccountingMixin(RealEstateAccountingBaseMixin):
    """قيود المقدم المباشر واستلام الشيكات وتحصيل الأقساط النقدية واستبدال الشيكات."""

    @classmethod
    def post_direct_contract_down_payment(
        cls,
        contract,
        payment_account: ChartOfAccounts,
        user,
        down_payment: Optional[Decimal] = None,
        reference: str = ""
    ) -> Optional[JournalEntry]:
        """
        إثبات تحصيل سداد مقدم التعاقد المباشر نقداً أو بالبنك (Direct Contract Down Payment)
        Dr: Cash / Bank (111xx) [بمبلغ مقدم التعاقد المسدد]
        Cr: Real Estate Contract Liability - Down Payment (21102) [بمقدم التعاقد المعتمد]
        """
        dp = down_payment if down_payment is not None else (contract.down_payment or Decimal("0.00"))
        dp = Decimal(str(dp))
        if dp <= Decimal("0.00") or not payment_account:
            return None

        contract_liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value,
            fallback_code="21102"
        )

        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        proj_code = contract.project.code if contract.project else None
        is_foreign = (currency_str != 'EGP')

        if is_foreign and rate > Decimal("0.00"):
            func_val = (dp * rate).quantize(Decimal('0.01'))
            foreign_val = dp
        else:
            func_val = dp
            foreign_val = Decimal('0.00')

        lines = [
            JournalEntryLineData(
                account_code=payment_account.code,
                debit=func_val,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_val if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"تحصيل مقدم التعاقد المباشر للعقد {contract.contract_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=contract_liability_account.code,
                debit=Decimal("0.00"),
                credit=func_val,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_val if is_foreign else Decimal('0.00'),
                description=f"التزامات عقد بيع وحدة - مقدم العقد المباشر {contract.contract_number}",
                project=proj_code
            )
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyContract',
            object_id=contract.id,
            operation='direct_down_payment'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='PropertyContract',
            source_id=contract.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='receipt_voucher',
            description=f"تحصيل مقدم التعاقد المباشر للعقد {contract.contract_number} للعميل {contract.customer.name}",
            reference=reference or contract.contract_number,
            date=contract.contract_date
        )

    @classmethod
    def post_contract_execution_cheques(
        cls,
        contract,
        cheques: list,
        user,
        reference: str = ""
    ) -> JournalEntry:
        """
        Event 2: إثبات استلام شيكات أقساط العقد المؤجلة بالخزينة (Contract Execution & Cheque Draw)
        Dr: Undeposited Cheques in Vault (11220 / 11301)
        Cr: Real Estate Contract Liability - Deferred Installments (21102)

        يطبق بروتوكول عزل حساب الضمان (Escrow Isolation Protocol):
        إذا كان للمشروع حساب ضمان escrow_account، تقيد الشيكات بحساب الضمان الخاص بالمشروع.
        """
        if not cheques:
            raise ValidationError(_("يجب تمرير قائمة الشيكات المستلمة الخاصة بالعقد."))

        total_cheques_amount = sum(Decimal(str(c.amount)) for c in cheques)
        if total_cheques_amount <= Decimal("0.00"):
            raise ValidationError(_("إجمالي مبالغ الشيكات يجب أن يكون أكبر من الصفر."))

        # بروتوكول عزل حساب الضمان البنكي للشيكات
        if contract.project and contract.project.escrow_account:
            escrow_acc = contract.project.escrow_account
            for chq in cheques:
                if getattr(chq, 'deposit_bank_account_id', None) != escrow_acc.id:
                    chq.deposit_bank_account = escrow_acc
                    chq.save(update_fields=['deposit_bank_account'])

        vault_cheques_account = cls.get_or_resolve_account(
            AccountRoleNames.NOTES_RECEIVABLE_CONTROL.value,
            fallback_code="11220"
        )
        contract_liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value,
            fallback_code="21102"
        )

        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        proj_code = contract.project.code if contract.project else None
        is_foreign = (currency_str != 'EGP')

        if is_foreign and rate > Decimal("0.00"):
            functional_cheques = (total_cheques_amount * rate).quantize(Decimal('0.01'))
            foreign_cheques = total_cheques_amount
        else:
            functional_cheques = total_cheques_amount
            foreign_cheques = Decimal('0.00')

        lines = [
            JournalEntryLineData(
                account_code=vault_cheques_account.code,
                debit=functional_cheques,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_cheques if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"استلام حافظة شيكات آجلة ({len(cheques)} شيك) للعقد {contract.contract_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=contract_liability_account.code,
                debit=Decimal("0.00"),
                credit=functional_cheques,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_cheques if is_foreign else Decimal('0.00'),
                description=f"التزامات تعاقدية مؤجلة مقابل شيكات بالخزينة - العقد {contract.contract_number}",
                project=proj_code
            )
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyContract',
            object_id=contract.id,
            operation='contract_cheques'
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
            description=f"إثبات شيكات الأقساط المؤجلة للعقد {contract.contract_number}",
            reference=reference or contract.contract_number,
            date=contract.contract_date
        )

    @classmethod
    def post_direct_cash_installment(
        cls,
        contract,
        installment_item,
        amount: Decimal,
        payment_account: ChartOfAccounts,
        user,
        reference: str = "",
        payment_date=None,
        payment_id=None,
        surplus_amount: Decimal = Decimal('0.00')
    ) -> JournalEntry:
        """
        Event 3a: تحصيل قسط نقدي مباشر في حساب الضمان أو الخزينة (Direct Cash Installment)
        مع دعم العملات الأجنبية والتحويل للعملة الوظيفية، وعزل فائض السداد في حساب أمانات مستقل.
        Dr: Bank Escrow Account / Cash Drawer (111xx) [بالمبلغ الوظيفي EGP]
        Cr: Real Estate Contract Liability (21102) [بالمبلغ الوظيفي لأصل القسط]
        Cr: Customer Booking Advances / Overpayment Escrow (21101) [بفائض السداد إن وُجد]
        """
        amount_dec = Decimal(str(amount))
        if amount_dec <= Decimal("0.00"):
            raise ValidationError(_("مبلغ القسط المحصل يجب أن يكون أكبر من الصفر."))

        contract_liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value,
            fallback_code="21102"
        )
        booking_advance_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_BOOKING_ADVANCE.value,
            fallback_code="21101"
        )

        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        proj_code = contract.project.code if contract.project else None

        # حساب المبلغ الوظيفي (EGP) والمبلغ الأجنبي
        is_foreign = (currency_str != 'EGP')
        if is_foreign and rate > Decimal("0.00"):
            functional_total = (amount_dec * rate).quantize(Decimal('0.01'))
            foreign_total = amount_dec
        else:
            functional_total = amount_dec
            foreign_total = Decimal('0.00')

        surplus_dec = Decimal(str(surplus_amount or '0.00'))
        allocated_principal = amount_dec - surplus_dec
        if allocated_principal < Decimal('0.00'):
            allocated_principal = amount_dec
            surplus_dec = Decimal('0.00')

        if is_foreign and rate > Decimal("0.00"):
            functional_allocated = (allocated_principal * rate).quantize(Decimal('0.01'))
            functional_surplus = functional_total - functional_allocated
            foreign_allocated = allocated_principal
            foreign_surplus = surplus_dec
        else:
            functional_allocated = allocated_principal
            functional_surplus = surplus_dec
            foreign_allocated = Decimal('0.00')
            foreign_surplus = Decimal('0.00')

        lines = [
            JournalEntryLineData(
                account_code=payment_account.code,
                debit=functional_total,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_total if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"تحصيل نقدي مباشر للقسط {installment_item.installment_number} - العقد {contract.contract_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=contract_liability_account.code,
                debit=Decimal("0.00"),
                credit=functional_allocated,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_allocated if is_foreign else Decimal('0.00'),
                description=f"سداد التزام تعاقدي نقدي - قسط {installment_item.installment_number} العقد {contract.contract_number}",
                project=proj_code
            )
        ]

        if surplus_dec > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=booking_advance_account.code,
                    debit=Decimal("0.00"),
                    credit=functional_surplus,
                    currency=currency_str,
                    exchange_rate=rate,
                    foreign_debit=Decimal("0.00"),
                    foreign_credit=foreign_surplus if is_foreign else Decimal('0.00'),
                    description=f"أمانات وفائض سداد معزول للقسط الأخير - العقد {contract.contract_number}",
                    project=proj_code
                )
            )

        # مفتاح فريد وثابت لطلب التحصيل لمنع الازدواج
        op_suffix = f"_{reference}" if reference else (f"_{payment_id}" if payment_id else "")
        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyContract',
            object_id=contract.id,
            operation=f"cash_installment_{installment_item.id}{op_suffix}"
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='PropertyContract',
            source_id=contract.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='receipt_voucher',
            description=f"تحصيل القسط {installment_item.installment_number} للعقد {contract.contract_number}",
            reference=reference or f"INST-{installment_item.id}",
            date=payment_date or timezone.localdate()
        )

    @classmethod
    def post_cheque_replacement_cash(
        cls,
        contract,
        cheque,
        amount: Decimal,
        payment_account: ChartOfAccounts,
        user,
        reference: str = ""
    ) -> JournalEntry:
        """
        Event 3c: استبدال شيك نقداً (Cheque Replacement by Cash - Anti-Duplication Rule)
        Dr: Bank Escrow / Cash Drawer (111xx)
        Cr: Undeposited Cheques in Vault (11220 / 11301)

        قاعدة منع الازدواج الصارمة (Anti-Duplication Rule):
        بما أن التزامات العقد 21102 تم إثباتها بالفعل عند استلام الشيك (Event 2)،
        فإن استبدال الشيك بنقدية يُلغي الأصل الورقي (تخفيض شيكات بالخزينة 11220)
        ولا يجوز إطلاقاً إعادة إضافة دائنية جديدة لحساب التزامات العقد 21102 منعاً لتضخيم الالتزامات!
        """
        amount_dec = Decimal(str(amount))
        if amount_dec <= Decimal("0.00"):
            raise ValidationError(_("مبلغ الاستبدال النقدي يجب أن يكون أكبر من الصفر."))

        vault_cheques_account = cls.get_or_resolve_account(
            AccountRoleNames.NOTES_RECEIVABLE_CONTROL.value,
            fallback_code="11220"
        )

        curr_code = getattr(cheque, 'currency', None) or getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        proj_code = contract.project.code if contract.project else None
        is_foreign = (currency_str != 'EGP')

        if is_foreign and rate > Decimal("0.00"):
            functional_amount = (amount_dec * rate).quantize(Decimal('0.01'))
            foreign_amount = amount_dec
        else:
            functional_amount = amount_dec
            foreign_amount = Decimal('0.00')

        lines = [
            JournalEntryLineData(
                account_code=payment_account.code,
                debit=functional_amount,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_amount if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"تحصيل نقدي بدل استرداد شيك ورقي رقم {cheque.cheque_number} - العقد {contract.contract_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=vault_cheques_account.code,
                debit=Decimal("0.00"),
                credit=functional_amount,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_amount if is_foreign else Decimal('0.00'),
                description=f"إلغاء وخروج الشيك الورقي {cheque.cheque_number} من الخزينة مقابل السداد النقدي",
                project=proj_code
            )
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyContract',
            object_id=contract.id,
            operation=f"cheque_replace_{cheque.id}"
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='PropertyContract',
            source_id=contract.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='receipt_voucher',
            description=f"استبدال نقدي للشيك {cheque.cheque_number} للعقد {contract.contract_number}",
            reference=reference or f"REPL-CHQ-{cheque.id}",
            date=timezone.localdate()
        )
