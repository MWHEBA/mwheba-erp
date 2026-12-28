# -*- coding: utf-8 -*-
"""
Contractor Backcharge Mixin - امتصاص وتسييل الخصومات البينية للمقاولين
"""
from decimal import Decimal
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from financial.models import JournalEntry
from financial.services.role_registry import AccountRoleNames
from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData
from real_estate.models import ContractorProgressCertificate

from .base import ContractorBaseMixin

logger = logging.getLogger(__name__)


class ContractorBackchargeMixin(ContractorBaseMixin):
    """إدارة الخصومات المعلقة وتسييل أوامر الخصم مقابل تأمين حسن التنفيذ."""

    @classmethod
    @transaction.atomic
    def absorb_pending_backcharges(cls, certificate: ContractorProgressCertificate) -> int:
        """
        امتصاص الخصومات المعلقة للمقاول في مسودة المستخلص
        """
        from real_estate.models import ContractorBackcharge
        from django.db.models import Q
        if certificate.status != ContractorProgressCertificate.CertificateStatus.DRAFT:
            return 0
        qs = ContractorBackcharge.objects.filter(
            contractor_id=certificate.contractor_id,
            is_settled=False,
            certificate__isnull=True
        )
        if certificate.contract_id:
            qs = qs.filter(Q(contract_id=certificate.contract_id) | Q(contract__isnull=True))

        count = 0
        for bc in qs:
            bc.certificate = certificate
            bc.settlement_method = ContractorBackcharge.SettlementMethod.CERTIFICATE
            if not bc.contract_id and certificate.contract_id:
                bc.contract_id = certificate.contract_id
            bc.save()
            count += 1

        if count > 0:
            certificate.total_backcharges = sum(b.amount for b in certificate.backcharges.all())
            certificate.compute_amounts()
            certificate.save()

        return count

    @classmethod
    @transaction.atomic
    def liquidate_backcharge_against_retention(cls, backcharge_id: int, user=None) -> JournalEntry:
        """
        تسييل خصم بيني أو تكلفة إصلاح عيب مباشرة من حساب تأمين حسن التنفيذ للمقاول (21250)
        Dr: Contractor Retentions Payable (21250)
        Cr: Backcharges Recovery / Defect Rectification Income (42201)
        """
        from real_estate.models import ContractorBackcharge, UnitSnagItem
        backcharge = ContractorBackcharge.objects.select_for_update().get(id=backcharge_id)
        if backcharge.is_settled:
            raise ValidationError(_("هذا الخصم تمت تسويته مسبقاً."))

        if backcharge.certificate:
            if backcharge.certificate.status == ContractorProgressCertificate.CertificateStatus.APPROVED:
                raise ValidationError(_("لا يمكن تسييل خصم تم ترحيل مستخلصه واعتماده نهائياً."))
            # تعديل مبالغ المستخلص المرتبط لمنع التكرار المحاسبي للاسترداد
            cert = backcharge.certificate
            cert.total_backcharges = max(Decimal('0.00'), cert.total_backcharges - backcharge.amount)
            cert.compute_amounts()
            if cert.approval_snapshot_hash:
                cert.approval_snapshot_hash = cert.compute_financial_hash()
            cert.save(update_fields=['total_backcharges', 'net_amount', 'approval_snapshot_hash'])

        contract = backcharge.contract
        contractor = backcharge.contractor or (contract.contractor if contract else None)
        if not contractor:
            raise ValidationError(_("يجب تحديد المقاول لتسييل الخصم من حسابه."))

        currency_str = getattr(contract.currency if contract else None, 'code', 'EGP')
        proj_code = contract.project.code if (contract and contract.project) else None

        retention_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE.value, fallback_code="21250")
        recovery_account = cls.get_or_resolve_account("backcharges_recovery", fallback_code="42201")

        amount = backcharge.amount
        if amount <= Decimal('0.00'):
            raise ValidationError(_("مبلغ الخصم يجب أن يكون أكبر من الصفر."))

        if contract:
            available_retention = contract.total_retention_retained - contract.total_retention_released
            if amount > available_retention:
                raise ValidationError(
                    _("مبلغ الخصم المراد تسييله (%(amt)s) يتجاوز رصيد التأمين المتاح بالعقد (%(avail)s).") % {
                        'amt': amount,
                        'avail': available_retention
                    }
                )

        lines = [
            JournalEntryLineData(
                account_code=retention_account.code,
                debit=amount,
                credit=Decimal("0.00"),
                currency=currency_str,
                description=f"تسييل مباشر من تأمين المقاول {contractor.name} لتسوية خصم/عيب {backcharge.memo_reference or backcharge.id}",
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=recovery_account.code,
                debit=Decimal("0.00"),
                credit=amount,
                currency=currency_str,
                description=f"استرداد تكاليف إصلاح عيوب / خصم بيني على المقاول {contractor.name}",
                project=proj_code
            )
        ]

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='ContractorBackcharge',
            object_id=backcharge.id,
            operation='retention_liquidation'
        )

        gateway = AccountingGateway()
        journal_entry = gateway.create_journal_entry(
            source_module='real_estate',
            source_model='ContractorBackcharge',
            source_id=backcharge.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='general_ledger',
            description=f"تسييل تأمين مقاول لتغطية خصم إصلاح عيوب - {contractor.name}",
            reference=f"BC-LIQ-{backcharge.id}",
            date=timezone.localdate()
        )

        backcharge.is_settled = True
        backcharge.settlement_method = ContractorBackcharge.SettlementMethod.RETENTION_LIQUIDATION
        backcharge.settlement_journal_entry = journal_entry
        backcharge.save()

        if contract:
            contract.total_retention_released += amount
            contract.save(update_fields=['total_retention_released', 'updated_at'])

        if backcharge.snag_item:
            backcharge.snag_item.status = UnitSnagItem.SnagStatus.RESOLVED
            backcharge.snag_item.resolution_notes = f"تمت التسوية بتسييل {amount} {currency_str} من تأمين المقاول بقيد {journal_entry.number}"
            backcharge.snag_item.resolved_at = timezone.now()
            backcharge.snag_item.save(update_fields=['status', 'resolution_notes', 'resolved_at'])

        logger.info(f"Backcharge {backcharge.id} liquidated against retention. Journal entry: {journal_entry.id}")
        return journal_entry
