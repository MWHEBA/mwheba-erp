# -*- coding: utf-8 -*-
"""
Resale & Infrastructure Accounting Mixin - قيود الاستبدال والتنازل وتوزيع البنية التحتية المشتركة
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


class ResaleAndInfraAccountingMixin(RealEstateAccountingBaseMixin):
    """قيود رسوم الاستبدال، نقل الملكية بالتنازل، وتوزيع تكاليف البنية التحتية."""

    @classmethod
    def post_unit_swap_administrative_fee(
        cls,
        swap_record,
        payment_account: ChartOfAccounts,
        user,
        reference: str = ""
    ) -> Optional[JournalEntry]:
        """
        إثبات تحصيل رسوم الاستبدال الإدارية (Unit Swap Administrative Fee):
        Dr: Cash / Bank (111xx)
        Cr: Other Income / Administrative Fees (42202 / 42200)
        """
        fee_amount = Decimal(str(swap_record.administrative_fee or Decimal("0.00")))
        if fee_amount <= Decimal("0.00"):
            return None

        fee_income_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_TRANSFER_FEE_INCOME.value,
            fallback_code="42202"
        )

        contract = swap_record.contract
        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        project = getattr(swap_record.new_unit, 'project', None)
        proj_code = project.code if project else None
        is_foreign = (currency_str != 'EGP')

        if is_foreign and rate > Decimal("0.00"):
            functional_fee = (fee_amount * rate).quantize(Decimal('0.01'))
            foreign_fee = fee_amount
        else:
            functional_fee = fee_amount
            foreign_fee = Decimal('0.00')

        lines = [
            JournalEntryLineData(
                account_code=payment_account.code,
                debit=functional_fee,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_fee if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"تحصيل رسوم استبدال الوحدة {swap_record.old_unit.unit_code} بالوحدة {swap_record.new_unit.unit_code} - محضر {swap_record.swap_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=fee_income_account.code,
                debit=Decimal("0.00"),
                credit=functional_fee,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_fee if is_foreign else Decimal('0.00'),
                description=f"إيرادات إدارية - رسوم استبدال وحدة العميل {swap_record.customer.name}",
                project=proj_code
            ),
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='UnitSwapRecord',
            object_id=swap_record.id,
            operation='admin_fee'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='UnitSwapRecord',
            source_id=swap_record.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='transaction',
            description=f"إثبات رسوم استبدال الوحدة {swap_record.old_unit.unit_code} بالوحدة {swap_record.new_unit.unit_code}",
            reference=reference or swap_record.swap_number,
            date=swap_record.swap_date or timezone.localdate()
        )

    @classmethod
    def post_contract_assignment_subledger_transfer(
        cls,
        endorsement,
        user,
        reference: str = ""
    ) -> Optional[JournalEntry]:
        """
        نقل التزام العقد العقاري للمتنازل إليه في دفتر الأستاذ المساعد:
        Dr: Contract Liabilities 21102 (Partner: Assignor)
        Cr: Contract Liabilities 21102 (Partner: Assignee)
        """
        paid_amount = Decimal(str(endorsement.paid_amount_at_assignment or Decimal("0.00")))
        if paid_amount <= Decimal("0.00"):
            return None

        liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value,
            fallback_code="21102"
        )

        contract = endorsement.contract
        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        project = getattr(contract, 'project', None)
        proj_code = project.code if project else None
        is_foreign = (currency_str != 'EGP')

        if is_foreign and rate > Decimal("0.00"):
            functional_paid = (paid_amount * rate).quantize(Decimal('0.01'))
            foreign_paid = paid_amount
        else:
            functional_paid = paid_amount
            foreign_paid = Decimal('0.00')

        lines = [
            JournalEntryLineData(
                account_code=liability_account.code,
                debit=functional_paid,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_paid if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"نقل التزام تعاقدي للمتنازل إليه - العميل المتنازل: {endorsement.assignor_customer.name}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=liability_account.code,
                debit=Decimal("0.00"),
                credit=functional_paid,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_paid if is_foreign else Decimal('0.00'),
                description=f"إثبات التزام تعاقدي منقول للمتنازل إليه: {endorsement.assignee_customer.name}",
                project=proj_code
            ),
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='ContractAssignmentEndorsement',
            object_id=endorsement.id,
            operation='subledger_transfer'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='ContractAssignmentEndorsement',
            source_id=endorsement.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='transaction',
            description=f"نقل التزام تعاقدي - تنازل عن العقد {contract.contract_number} من {endorsement.assignor_customer.name} إلى {endorsement.assignee_customer.name}",
            reference=reference or endorsement.assignment_number,
            date=endorsement.assignment_date or timezone.localdate()
        )

    @classmethod
    def post_contract_assignment_administrative_fee(
        cls,
        endorsement,
        payment_account: ChartOfAccounts,
        user,
        reference: str = ""
    ) -> Optional[JournalEntry]:
        """
        إثبات تحصيل رسوم التنازل الإدارية (Contract Assignment Fee):
        Dr: Cash / Bank (111xx)
        Cr: Other Income / Administrative Fees (42202 / 42200)
        """
        fee_amount = Decimal(str(endorsement.administrative_fee or Decimal("0.00")))
        if fee_amount <= Decimal("0.00"):
            return None

        fee_income_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_TRANSFER_FEE_INCOME.value,
            fallback_code="42202"
        )

        contract = endorsement.contract
        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        project = getattr(contract, 'project', None)
        proj_code = project.code if project else None
        is_foreign = (currency_str != 'EGP')

        if is_foreign and rate > Decimal("0.00"):
            functional_fee = (fee_amount * rate).quantize(Decimal('0.01'))
            foreign_fee = fee_amount
        else:
            functional_fee = fee_amount
            foreign_fee = Decimal('0.00')

        lines = [
            JournalEntryLineData(
                account_code=payment_account.code,
                debit=functional_fee,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_fee if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"تحصيل رسوم التنازل عن العقد {contract.contract_number} - ملحق {endorsement.assignment_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=fee_income_account.code,
                debit=Decimal("0.00"),
                credit=functional_fee,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_fee if is_foreign else Decimal('0.00'),
                description=f"إيرادات إدارية - رسوم تنازل الوحدة {contract.unit.unit_code} للعميل {endorsement.assignee_customer.name}",
                project=proj_code
            ),
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='ContractAssignmentEndorsement',
            object_id=endorsement.id,
            operation='admin_fee'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='ContractAssignmentEndorsement',
            source_id=endorsement.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='transaction',
            description=f"إثبات رسوم التنازل الإدارية للعقد {contract.contract_number} - ملحق {endorsement.assignment_number}",
            reference=reference or endorsement.assignment_number,
            date=endorsement.assignment_date or timezone.localdate()
        )

    @classmethod
    def post_infrastructure_cost_apportionment(
        cls,
        apportionment,
        user,
        reference: str = ""
    ) -> JournalEntry:
        """
        توزيع تكاليف البنية التحتية المركزية المشتركة على المشروعات المستفيدة:
        Dr: Real Estate WIP Construction (12101) - لكل مشروع مستفيد بحصته
        Cr: Infrastructure Asset Account (12390 / 12101) - بإجمالي المبلغ الموزع
        """
        total_amount = Decimal(str(apportionment.total_apportioned_amount or Decimal("0.00")))
        if total_amount <= Decimal("0.00"):
            raise ValidationError(_("إجمالي المبلغ المراد توزيعه يجب أن يكون أكبر من الصفر."))

        wip_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_WIP_CONSTRUCTION.value,
            fallback_code="12101"
        )
        infra_asset_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_INFRASTRUCTURE_ASSET.value,
            fallback_code="12390"
        )

        lines = []
        for line in apportionment.lines.all():
            proj_code = line.beneficiary_project.code if line.beneficiary_project else None
            lines.append(
                JournalEntryLineData(
                    account_code=wip_account.code,
                    debit=line.allocated_amount,
                    credit=Decimal("0.00"),
                    currency="EGP",
                    description=f"تحميل حصة إنشاءات البنية التحتية ({apportionment.infrastructure_asset.name}) للمشروع {line.beneficiary_project.name}",
                    project=proj_code
                )
            )

        # سطر دائن بإجمالي تكلفة البنية التحتية المنقولة
        lines.append(
            JournalEntryLineData(
                account_code=infra_asset_account.code,
                debit=Decimal("0.00"),
                credit=total_amount,
                currency="EGP",
                description=f"توزيع وتخفيض تكاليف محطة {apportionment.infrastructure_asset.name} الدفترية",
                project=None
            )
        )

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='SharedInfrastructureApportionment',
            object_id=apportionment.id,
            operation='apportionment'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='SharedInfrastructureApportionment',
            source_id=apportionment.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='transaction',
            description=f"توزيع تكاليف البنية التحتية المركزية ({apportionment.infrastructure_asset.name})",
            reference=reference or apportionment.apportionment_number,
            date=apportionment.apportionment_date or timezone.localdate()
        )
