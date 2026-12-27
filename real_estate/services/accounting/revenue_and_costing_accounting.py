# -*- coding: utf-8 -*-
"""
Revenue & Costing Accounting Mixin - قيود الاعتراف بالإيراد IFRS 15 وفسخ العقود وتكلفة المبيعات والتسوية الختامية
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


class RevenueAndCostingAccountingMixin(RealEstateAccountingBaseMixin):
    """قيود الاعتراف بالإيراد وعكسه، فسخ العقود، تكلفة المبيعات المقدرة، وتسوية فروق التكلفة."""

    @classmethod
    def post_revenue_recognition(
        cls,
        contract,
        amount: Decimal,
        user,
        is_handover: bool = False,
        poc_percentage: Optional[Decimal] = None,
        reference: str = ""
    ) -> JournalEntry:
        """
        Event 4: الاعتراف بالإيراد وفق معيار IFRS 15 (Revenue Recognition Gate)
        Dr: Real Estate Contract Liability (21102)
        Cr: Realized Real Estate Revenue (41101)

        بوابة التقييم المحاسبي لمعيار IFRS 15:
        1. Point in Time (POINT_IN_TIME): يستلزم التسليم الفعلي أو الحكمي للوحدة (Handover Protocol).
        2. Over Time (OVER_TIME): يستلزم نسبة إنجاز معتمدة بمستخلص فني (Percentage of Completion).
        """
        amount_dec = Decimal(str(amount))
        if amount_dec <= Decimal("0.00"):
            raise ValidationError(_("مبلغ الإيراد المعترف به يجب أن يكون أكبر من الصفر."))

        # التحقق من بوابة IFRS 15
        if contract.revenue_recognition_method == contract.RevenueMethod.POINT_IN_TIME:
            has_executed_receipt = hasattr(contract, 'handover_receipts') and contract.handover_receipts.filter(
                status='EXECUTED'
            ).exists()
            is_unit_delivered = contract.unit.status in [
                contract.unit.UnitStatus.DELIVERED,
                contract.unit.UnitStatus.DELIVERED_DEEMED
            ]
            if not (is_handover or (has_executed_receipt and is_unit_delivered)):
                raise ValidationError(
                    _("لا يجوز الاعتراف بالإيراد لطريقة (Point in Time) إلا عند التسليم الفعلي أو الحكمي للوحدة بموجب محضر تسليم معتمد.")
                )
            op_tag = f"handover_{reference or 'final'}"
        else:
            if poc_percentage is None or poc_percentage <= Decimal("0.00") or poc_percentage > Decimal("100.00"):
                raise ValidationError(
                    _("طريقة نسبة الإنجاز (Over Time) تتطلب تحديد نسبة إنجاز معتمدة بين 0% و 100%.")
                )
            prior_rec_tag = getattr(contract, 'recognized_revenue_amount', Decimal('0.00')) or Decimal('0.00')
            op_tag = f"poc_{poc_percentage}_from_{prior_rec_tag}_amt_{amount_dec}"

        contract_liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value,
            fallback_code="21102"
        )
        realized_revenue_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_REVENUE.value,
            fallback_code="41101"
        )

        curr_code = getattr(contract, 'currency', None)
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
                account_code=contract_liability_account.code,
                debit=functional_amount,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_amount if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"تسوية التزامات العقد وتحويلها لإيراد محقق - العقد {contract.contract_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=realized_revenue_account.code,
                debit=Decimal("0.00"),
                credit=functional_amount,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_amount if is_foreign else Decimal('0.00'),
                description=f"إيراد بيع عقاري محقق وفق IFRS 15 ({contract.revenue_recognition_method}) - العقد {contract.contract_number}",
                project=proj_code
            )
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyContract',
            object_id=contract.id,
            operation=f"rev_rec_{op_tag}"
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
            description=f"الاعتراف بإيراد العقد العقاري {contract.contract_number}",
            reference=reference or f"REV-REC-{contract.contract_number}",
            date=timezone.localdate()
        )

    @classmethod
    def post_contract_cancellation(
        cls,
        contract,
        penalty_amount: Decimal,
        refund_amount: Decimal,
        uncashed_cheques_amount: Decimal,
        refund_account: Optional[ChartOfAccounts] = None,
        forfeited_pending_resale: Decimal = Decimal("0.00"),
        user=None,
        reference: str = ""
    ) -> JournalEntry:
        """
        Event 5: فسخ وإلغاء العقد العقاري (Contract Rescission & Cancellation)
        Dr: Real Estate Contract Liability (21102) [بإجمالي الالتزام الملغى بالكامل]
        Cr: Undeposited Cheques in Vault (11220) [بمبلغ الشيكات غير المحصلة المعاد تسليمها للعميل]
        Cr: Penalty Income / Forfeited Fee (42201) [بمبلغ الغرامة الإدارية المحتجزة لصالح الشركة]
        Cr: Bank / Cash (111xx) [بمبلغ المسترد الفعلي للعميل بشيك أو تحويل]
        Cr: Forfeited Contract Balances Pending Resale (21701) [بالمبالغ المحتجزة المعلقة لحين إعادة بيع الوحدة]
        """
        penalty_dec = Decimal(str(penalty_amount or Decimal("0.00")))
        refund_dec = Decimal(str(refund_amount or Decimal("0.00")))
        uncashed_dec = Decimal(str(uncashed_cheques_amount or Decimal("0.00")))
        forfeited_dec = Decimal(str(forfeited_pending_resale or Decimal("0.00")))

        total_liability_cleared = penalty_dec + refund_dec + uncashed_dec + forfeited_dec
        if total_liability_cleared <= Decimal("0.00"):
            raise ValidationError(_("إجمالي مبالغ تسوية الفسخ يجب أن يكون أكبر من الصفر."))

        if refund_dec > Decimal("0.00") and not refund_account:
            raise ValidationError(_("يجب تحديد حساب بنكي أو خزينة لصرف المبلغ المسترد للعميل."))

        contract_liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value,
            fallback_code="21102"
        )
        vault_cheques_account = cls.get_or_resolve_account(
            AccountRoleNames.NOTES_RECEIVABLE_CONTROL.value,
            fallback_code="11220"
        )
        penalty_income_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_FORFEITED_INCOME.value,
            fallback_code="42201"
        )
        forfeited_balances_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_FORFEITED_BALANCES.value,
            fallback_code="21701"
        )

        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        proj_code = contract.project.code if contract.project else None
        is_foreign = (currency_str != 'EGP')

        def to_functional(val):
            if is_foreign and rate > Decimal("0.00"):
                return (val * rate).quantize(Decimal('0.01'))
            return val

        func_penalty = to_functional(penalty_dec)
        func_refund = to_functional(refund_dec)
        func_uncashed = to_functional(uncashed_dec)
        func_forfeited = to_functional(forfeited_dec)
        func_total = func_penalty + func_refund + func_uncashed + func_forfeited

        lines = [
            JournalEntryLineData(
                account_code=contract_liability_account.code,
                debit=func_total,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=total_liability_cleared if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"إلغاء وتصفية التزامات العقد العقاري المفسوخ {contract.contract_number}",
                project=proj_code
            )
        ]

        if uncashed_dec > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=vault_cheques_account.code,
                    debit=Decimal("0.00"),
                    credit=func_uncashed,
                    currency=currency_str,
                    exchange_rate=rate,
                    foreign_debit=Decimal("0.00"),
                    foreign_credit=uncashed_dec if is_foreign else Decimal('0.00'),
                    description=f"رد وإلغاء شيكات آجلة غير محصلة بالخزينة للعقد {contract.contract_number}",
                    project=proj_code
                )
            )

        if penalty_dec > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=penalty_income_account.code,
                    debit=Decimal("0.00"),
                    credit=func_penalty,
                    currency=currency_str,
                    exchange_rate=rate,
                    foreign_debit=Decimal("0.00"),
                    foreign_credit=penalty_dec if is_foreign else Decimal('0.00'),
                    description=f"إثبات إيرادات غرامات ومصاريف إدارية ناتجة عن فسخ العقد {contract.contract_number}",
                    project=proj_code
                )
            )

        if refund_dec > Decimal("0.00") and refund_account:
            lines.append(
                JournalEntryLineData(
                    account_code=refund_account.code,
                    debit=Decimal("0.00"),
                    credit=func_refund,
                    currency=currency_str,
                    exchange_rate=rate,
                    foreign_debit=Decimal("0.00"),
                    foreign_credit=refund_dec if is_foreign else Decimal('0.00'),
                    description=f"صرف المبلغ المسترد للعميل {contract.customer.name} بعد فسخ العقد {contract.contract_number}",
                    project=proj_code
                )
            )

        if forfeited_dec > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=forfeited_balances_account.code,
                    debit=Decimal("0.00"),
                    credit=func_forfeited,
                    currency=currency_str,
                    exchange_rate=rate,
                    foreign_debit=Decimal("0.00"),
                    foreign_credit=forfeited_dec if is_foreign else Decimal('0.00'),
                    description=f"أمانات محتجزة معلقة لحين إعادة بيع الوحدة للعقد {contract.contract_number}",
                    project=proj_code
                )
            )

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyContract',
            object_id=contract.id,
            operation='cancellation'
        )

        gateway = AccountingGateway()
        cancel_entry = gateway.create_journal_entry(
            source_module='real_estate',
            source_model='PropertyContract',
            source_id=contract.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='sales_return',
            description=f"تصفية وإلغاء قيود العقد العقاري المفسوخ {contract.contract_number}",
            reference=reference or f"CAN-{contract.contract_number}",
            date=timezone.localdate()
        )

        # استرداد عمولات الوسطاء آلياً (Commission Clawback) إن وُجدت
        from real_estate.services.broker_service import BrokerCommissionService
        BrokerCommissionService.execute_commission_clawback(
            contract=contract,
            reason=f"فسخ العقد العقاري {contract.contract_number}",
            user=user
        )

        return cancel_entry

    @classmethod
    def post_revenue_reversal(
        cls,
        contract,
        amount: Decimal,
        user=None,
        reference: str = ""
    ) -> Optional[JournalEntry]:
        """
        عكس الاعتراف بالإيراد وفق معيار IFRS 15 عند فسخ العقد (Revenue Recognition Reversal)
        Dr: Realized Real Estate Revenue (41101) [عكس الإيراد]
        Cr: Real Estate Contract Liability (21102) [إعادة إثبات الالتزام لفسخه لاحقاً]
        """
        amount_dec = Decimal(str(amount or Decimal("0.00")))
        if amount_dec <= Decimal("0.00"):
            return None

        contract_liability_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value,
            fallback_code="21102"
        )
        revenue_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_REVENUE.value,
            fallback_code="41101"
        )

        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'
        rate = Decimal(str(getattr(contract, 'exchange_rate', '1.000000') or '1.000000'))
        is_foreign = (currency_str != 'EGP')

        if is_foreign and rate > Decimal("0.00"):
            functional_rev = (amount_dec * rate).quantize(Decimal('0.01'))
            foreign_rev = amount_dec
        else:
            functional_rev = amount_dec
            foreign_rev = Decimal('0.00')

        proj_code = contract.unit.project.code if contract.unit and contract.unit.project else None

        lines = [
            JournalEntryLineData(
                account_code=revenue_account.code,
                debit=functional_rev,
                credit=Decimal("0.00"),
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=foreign_rev if is_foreign else Decimal('0.00'),
                foreign_credit=Decimal("0.00"),
                description=f"عكس إيراد مبيعات عقارية مفسوخ - عقد {contract.contract_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=contract_liability_account.code,
                debit=Decimal("0.00"),
                credit=functional_rev,
                currency=currency_str,
                exchange_rate=rate,
                foreign_debit=Decimal("0.00"),
                foreign_credit=foreign_rev if is_foreign else Decimal('0.00'),
                description=f"إعادة إثبات التزام عقد مفسوخ - عقد {contract.contract_number}",
                project=proj_code
            ),
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyContract',
            object_id=contract.id,
            operation='revenue_reversal'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='PropertyContract',
            source_id=contract.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='journal_voucher',
            description=f"عكس الاعتراف بالإيراد لفسخ العقد {contract.contract_number}",
            reference=reference or f"REV-REV-{contract.contract_number}",
            date=timezone.localdate()
        )

    @classmethod
    def post_handover_interim_cogs(
        cls,
        receipt,
        cogs_amount: Decimal,
        user=None,
        reference: str = ""
    ) -> JournalEntry:
        """
        Event 4b: إثبات تكلفة المبيعات المقدرة عند تسليم الوحدة (Interim COGS Allocation)
        Dr: Cost of Real Estate Sold (COGS_EXPENSE / 51100)
        Cr: Work in Progress / Project Asset (REAL_ESTATE_WIP_CONSTRUCTION / 12101)
        """
        amount_dec = Decimal(str(cogs_amount))
        if amount_dec <= Decimal("0.00"):
            raise ValidationError(_("مبلغ تكلفة مبيعات الوحدة المقدرة يجب أن يكون أكبر من الصفر."))

        cogs_account = cls.get_or_resolve_account(
            AccountRoleNames.COGS_EXPENSE.value,
            fallback_code="51100"
        )
        wip_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_WIP_CONSTRUCTION.value,
            fallback_code="12101"
        )

        contract = receipt.contract
        unit = receipt.unit
        project = contract.project if contract else getattr(unit, 'project', None)
        proj_code = project.code if project else None

        curr_code = getattr(contract, 'currency', None)
        currency_str = getattr(curr_code, 'code', 'EGP') if curr_code else 'EGP'

        lines = [
            JournalEntryLineData(
                account_code=cogs_account.code,
                debit=amount_dec,
                credit=Decimal("0.00"),
                currency=currency_str,
                description=f"تكلفة مبيعات تقديرية لتسليم الوحدة {unit.unit_code} - محضر {receipt.receipt_number}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=wip_account.code,
                debit=Decimal("0.00"),
                credit=amount_dec,
                currency=currency_str,
                description=f"تخفيض مشروعات تحت التنفيذ بتسليم الوحدة {unit.unit_code} - مشروع {proj_code}",
                project=proj_code
            )
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='PropertyHandoverReceipt',
            object_id=receipt.id,
            operation='interim_cogs'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='PropertyHandoverReceipt',
            source_id=receipt.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='inventory_operation',
            description=f"إثبات تكلفة مبيعات تسليم الوحدة {unit.unit_code}",
            reference=reference or f"COGS-{receipt.receipt_number}",
            date=timezone.localdate()
        )

    @classmethod
    def post_project_cost_true_up(
        cls,
        project,
        variance_amount: Decimal,
        user=None,
        reference: str = ""
    ) -> Optional[JournalEntry]:
        """
        Event 4c: تسوية فروق التكلفة الختامية للمشروع (Project Completion Cost True-Up)
        Variance = Actual Total WIP Incurred - Sum(Recognized Interim COGS)
        - إذا كان هناك عجز/تجاوز تكلفة (variance > 0):
          Dr: Cost of Real Estate Sold (COGS_EXPENSE / 51100)
          Cr: Work in Progress (REAL_ESTATE_WIP_CONSTRUCTION / 12101)
        - إذا كان هناك وفر/توفير (variance < 0):
          Dr: Work in Progress (REAL_ESTATE_WIP_CONSTRUCTION / 12101)
          Cr: Cost of Real Estate Sold (COGS_EXPENSE / 51100)
        """
        variance_dec = Decimal(str(variance_amount))
        if variance_dec == Decimal("0.00"):
            return None

        cogs_account = cls.get_or_resolve_account(
            AccountRoleNames.COGS_EXPENSE.value,
            fallback_code="51100"
        )
        wip_account = cls.get_or_resolve_account(
            AccountRoleNames.REAL_ESTATE_WIP_CONSTRUCTION.value,
            fallback_code="12101"
        )

        proj_code = project.code
        currency_str = 'EGP'
        abs_variance = abs(variance_dec)

        if variance_dec > Decimal("0.00"):
            # تجاوز تكلفة: زيادة في تكلفة المبيعات وتخفيض الـ WIP
            lines = [
                JournalEntryLineData(
                    account_code=cogs_account.code,
                    debit=abs_variance,
                    credit=Decimal("0.00"),
                    currency=currency_str,
                    description=f"تسوية ختامية - زيادة تكاليف فعلية عن التقديري للمشروع {project.name}",
                    project=proj_code
                ),
                JournalEntryLineData(
                    account_code=wip_account.code,
                    debit=Decimal("0.00"),
                    credit=abs_variance,
                    currency=currency_str,
                    description=f"إقفال رصيد مشروعات تحت التنفيذ للمشروع المكتمل {project.name}",
                    project=proj_code
                )
            ]
        else:
            # وفر في التكاليف: تخفيض تكلفة المبيعات وزيادة رصيد الـ WIP للتسوية
            lines = [
                JournalEntryLineData(
                    account_code=wip_account.code,
                    debit=abs_variance,
                    credit=Decimal("0.00"),
                    currency=currency_str,
                    description=f"تسوية ختامية - وفر في تكاليف الإنشاء للمشروع {project.name}",
                    project=proj_code
                ),
                JournalEntryLineData(
                    account_code=cogs_account.code,
                    debit=Decimal("0.00"),
                    credit=abs_variance,
                    currency=currency_str,
                    description=f"تسوية وفر التكاليف لصالح تكلفة المبيعات للمشروع {project.name}",
                    project=proj_code
                )
            ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='RealEstateProject',
            object_id=project.id,
            operation='cost_true_up'
        )

        gateway = AccountingGateway()
        return gateway.create_journal_entry(
            source_module='real_estate',
            source_model='RealEstateProject',
            source_id=project.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='closing_entry',
            description=f"تسوية فروق التكلفة الختامية لمشروع {project.name}",
            reference=reference or f"TRUEUP-{project.code}",
            date=timezone.localdate()
        )
