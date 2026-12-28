# -*- coding: utf-8 -*-
"""
Contractor Retention & Settlement Mixin - الإفراج عن الضمان وسداد الأقساط بالشيكات الآجلة
"""
from decimal import Decimal
import json
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from financial.models import JournalEntry
from financial.services.role_registry import AccountRoleNames
from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData
from real_estate.models import (
    CertificatePaymentInstallmentSchedule,
    ContractorContract,
    ContractorProgressCertificate,
)
from real_estate.services.contractor_contract_service import ContractorContractService

from .base import ContractorBaseMixin

logger = logging.getLogger(__name__)


class ContractorRetentionAndSettlementMixin(ContractorBaseMixin):
    """الإفراج المرحلي/النهائي عن تأمين حسن التنفيذ وجدولة السداد بالشيكات الآجلة PDC."""

    @classmethod
    @transaction.atomic
    def release_retention(
        cls,
        contract: ContractorContract,
        release_type: str,
        amount: Decimal,
        defect_deductions: Decimal = Decimal("0.00"),
        user=None,
        operation_id: str = None,
        idempotency_key: str = None
    ) -> JournalEntry:
        """
        الإفراج عن تأمين حسن التنفيذ (50% استلام ابتدائي و50% استلام نهائي بعد سنة الصيانة)
        Dr: Contractor Retentions Payable (21250)
        Cr: Defect Rectification Recovery (42201 - إن وجدت خصومات عيوب)
        Cr: Contractor / Assigned Bank Payable (21110)
        """
        contract = ContractorContract.objects.select_for_update().get(id=contract.id)

        SUBSTANTIAL_TYPES = {'SUBSTANTIAL', 'SUBSTANTIAL_HANDOVER'}
        FINAL_TYPES = {'FINAL', 'FINAL_SETTLEMENT', 'FINAL_HANDOVER', 'FINAL_WARRANTY_CLEARANCE'}
        ALL_SUPPORTED_TYPES = SUBSTANTIAL_TYPES | FINAL_TYPES

        if release_type not in ALL_SUPPORTED_TYPES:
            raise ValidationError(
                _("نوع الإفراج عن التأمين غير صالح أو غير معتمد: %(t)s") % {'t': release_type}
            )

        amount_norm = Decimal(str(amount)).quantize(Decimal("0.01"))
        defect_norm = Decimal(str(defect_deductions or 0)).quantize(Decimal("0.01"))

        if defect_norm < Decimal("0.00") or defect_norm > amount_norm:
            raise ValidationError(
                _("قيمة استقطاعات إصلاح العيوب (%(ded)s) غير صالحة ولا يمكن أن تتجاوز مبلغ الإفراج (%(amt)s).") % {
                    'ded': defect_norm,
                    'amt': amount_norm
                }
            )

        # صمام أمان الاعتماد الميداني وخلو المقاول من العيوب المفتوحة
        from real_estate.services.site_progress_service import ProjectProgressCalculationService
        can_release, reason, stats = ProjectProgressCalculationService.validate_subcontractor_retention_release(contract)
        if not can_release:
            raise ValidationError(reason)

        normalized_stage = 'SUBSTANTIAL' if release_type in SUBSTANTIAL_TYPES else 'FINAL'
        gateway = AccountingGateway()

        op_name = operation_id or f'retention_release_{normalized_stage}_{amount_norm}_{defect_norm}'
        if not idempotency_key:
            idemp_key = AccountingGateway.generate_idempotency_key(
                module='real_estate',
                model='ContractorContract',
                object_id=contract.id,
                operation=op_name
            )
        else:
            idemp_key = idempotency_key

        # البحث عن العملية المكتملة قبل شروط الطلب الجديد، بصرف النظر عن الرصيد المتبقي (Idempotent Retry Guard)
        existing_entry = JournalEntry.objects.filter(idempotency_key=idemp_key).first()
        if existing_entry:
            saved_stage = None
            if existing_entry.notes:
                try:
                    payload = json.loads(existing_entry.notes)
                    if isinstance(payload, dict):
                        saved_stage = payload.get('stage')
                        if payload.get('contract_id') and payload['contract_id'] != contract.id:
                            raise ValidationError(_("تعارض في بيانات إعادة طلب الإفراج: العقد المسجل بالقيد غير مطابق للعقد الحالي."))
                except (ValueError, TypeError):
                    saved_stage = None

            if not saved_stage:
                desc_text = existing_entry.description or ''
                ref_text = existing_entry.reference or ''
                if any(st in desc_text or st in ref_text for st in ['(FINAL', 'FINAL_', 'FINAL-']):
                    saved_stage = 'FINAL'
                elif any(st in desc_text or st in ref_text for st in ['(SUBSTANTIAL', 'SUBSTANTIAL_', 'SUBSTANTIAL-']):
                    saved_stage = 'SUBSTANTIAL'

            if saved_stage and saved_stage != normalized_stage:
                raise ValidationError(
                    _("تعارض في مرحلة الإفراج: العملية السابقة لنفس المعرف تخص مرحلة (%(prev)s) بينما الطلب الحالي يخص مرحلة (%(curr)s).") % {
                        'prev': saved_stage,
                        'curr': normalized_stage
                    }
                )

            retention_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE.value, fallback_code="21250")
            defect_account = cls.get_or_resolve_account("defect_rectification_recovery", fallback_code="42201")

            ret_line = existing_entry.lines.filter(account=retention_account).first()
            def_line = existing_entry.lines.filter(account=defect_account).first()

            existing_debit = ret_line.debit.quantize(Decimal("0.01")) if ret_line else Decimal("0.00")
            existing_defect = def_line.credit.quantize(Decimal("0.01")) if def_line else Decimal("0.00")

            if existing_debit != amount_norm or existing_defect != defect_norm:
                raise ValidationError(
                    _("تعارض في بيانات إعادة طلب الإفراج: البيانات المالية للطلب الحالي غير مطابقة للقيد المسجل مسبقاً بنفس المعرف.")
                )
            return existing_entry

        is_substantial = release_type in SUBSTANTIAL_TYPES
        max_substantial = (contract.total_retention_retained * Decimal("0.50")).quantize(Decimal("0.01")) if is_substantial else Decimal("0.00")

        available_retention = contract.total_retention_retained - contract.total_retention_released
        if amount > available_retention:
            raise ValidationError(
                _("مبلغ التأمين المطلوب الإفراج عنه (%(amount)s) يتجاوز رصيد التأمين المحتجز المتاح (%(avail)s).") % {
                    'amount': amount,
                    'avail': available_retention
                }
            )

        # 2. التحقق من سقف الإفراج المرحلي التراكمي (Cumulative Substantial Cap)
        if is_substantial:
            if (contract.total_retention_released + amount) > max_substantial:
                raise ValidationError(
                    _("إجمالي المبالغ المفرج عنها من تأمين الاستلام الابتدائي (%(tot)s) يتجاوز الحد الأقصى المسموح به 50%% من إجمالي التأمين المحتجز (%(max)s).") % {
                        'tot': contract.total_retention_released + amount,
                        'max': max_substantial
                    }
                )

        # 3. التحقق من مستندات ومحاضر الاستلام للمرحلة
        has_evidence = bool(
            contract.actual_completion_date or
            contract.sectional_handovers.exists() or
            contract.certificate_of_occupancy_number or
            contract.syndicate_supervision_clearance
        )
        if not has_evidence:
            raise ValidationError(_("يلزم تقديم محضر استلام معتمد أو مستندات مرحلية رسمية للإفراج عن التأمين."))

        # 4. التحقق من انقضاء فترة الضمان والصيانة للإفراج النهائي
        if release_type in FINAL_TYPES:
            if not contract.actual_completion_date:
                raise ValidationError(_("لا يمكن الإفراج عن التأمين النهائي بدون إثبات تاريخ الاستلام الابتدائي والأعمال."))
            warranty_months = contract.defect_liability_period_months or 12
            from dateutil.relativedelta import relativedelta
            warranty_end = contract.actual_completion_date + relativedelta(months=warranty_months)
            if timezone.localdate() < warranty_end:
                raise ValidationError(
                    _("لا يمكن الإفراج عن التأمين النهائي قبل انقضاء فترة الضمان والصيانة (تاريخ انتهاء الضمان: %(end)s).") % {
                        'end': warranty_end
                    }
                )

        retention_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE.value, fallback_code="21250")
        defect_account = cls.get_or_resolve_account("defect_rectification_recovery", fallback_code="42201")

        if contract.is_garnished_by_court:
            payable_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_JUDICIAL_GARNISHMENT_ESCROW.value, fallback_code="21355")
        else:
            payable_account = getattr(contract.contractor, 'financial_account', None)
            if not payable_account or not payable_account.can_post_entries():
                payable_account = cls.get_or_resolve_account(AccountRoleNames.SUPPLIER_PAYABLE_CONTROL.value, fallback_code="21110")
                if not payable_account.can_post_entries():
                    raise ValidationError(
                        _("المقاول '%(name)s' غير مربوط بحساب مالي فرعي نشط في دليل الحسابات، ولا يمكن الترحيل على حساب المراقبة الرئيسي (%(code)s).") % {
                            'name': contract.contractor.name,
                            'code': payable_account.code,
                        }
                    )

        currency_str = getattr(contract.currency, 'code', 'EGP')
        proj_code = contract.project.code if contract.project else None
        net_released_payout = (amount - defect_deductions).quantize(Decimal("0.01"))

        desc = f"الإفراج عن تأمين حسن التنفيذ ({release_type}) - عقد {contract.contract_number} - {contract.contractor.name}"

        lines = [
            JournalEntryLineData(
                account_code=retention_account.code,
                debit=amount,
                credit=Decimal("0.00"),
                currency=currency_str,
                description=desc,
                project=proj_code
            )
        ]

        if defect_deductions > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=defect_account.code,
                    debit=Decimal("0.00"),
                    credit=defect_deductions,
                    currency=currency_str,
                    description=f"استقطاع تكاليف إصلاح العيوب من التأمين المفرج عنه - عقد {contract.contract_number}",
                    project=proj_code
                )
            )

        lines.append(
            JournalEntryLineData(
                account_code=payable_account.code,
                debit=Decimal("0.00"),
                credit=net_released_payout,
                currency=currency_str,
                description=f"صافي التأمين المفرج عنه للصرف - عقد {contract.contract_number}",
                project=proj_code
            )
        )

        journal_entry = gateway.create_journal_entry(
            source_module='real_estate',
            source_model='ContractorContract',
            source_id=contract.id,
            lines=lines,
            idempotency_key=idemp_key,
            user=user,
            entry_type='general_ledger',
            description=desc,
            reference=f"RET-REL-{normalized_stage}-{contract.contract_number}",
            date=timezone.localdate()
        )

        payload_data = {
            'stage': normalized_stage,
            'release_type': release_type,
            'amount': str(amount_norm),
            'defect_deductions': str(defect_norm),
            'contract_id': contract.id,
            'contract_number': contract.contract_number,
            'contractor_id': contract.contractor_id,
            'currency': currency_str,
            'operation_id': operation_id or '',
        }
        journal_entry.notes = json.dumps(payload_data)
        journal_entry.save(update_fields=["notes"])

        contract.total_retention_released += amount
        contract.save(update_fields=["total_retention_released", "updated_at"])

        logger.info(f"Retention released for contract {contract.contract_number}: {amount} {currency_str}. Entry ID: {journal_entry.id}")
        return journal_entry

    @classmethod
    def release_retention_guarantee(cls, *args, **kwargs):
        """توافقية مع شاشات الإفراج عن تأمين حسن التنفيذ"""
        return cls.release_retention(*args, **kwargs)

    @classmethod
    @transaction.atomic
    def settle_installment_with_cheque(
        cls,
        installment: CertificatePaymentInstallmentSchedule,
        cheque,
        user=None
    ) -> JournalEntry:
        """
        سداد دفعة مجدولة من المستخلص بشيك بنكي آجل (PDC Cheque)
        Dr: Contractor Payable (21110)
        Cr: Notes Payable - Cheques (21120)
        """
        inst = CertificatePaymentInstallmentSchedule.objects.select_for_update().get(id=installment.id)
        cert = inst.certificate
        contract = ContractorContract.objects.select_for_update().get(id=cert.contract_id) if cert.contract_id else None

        if cert.status != ContractorProgressCertificate.CertificateStatus.APPROVED:
            raise ValidationError(_("لا يمكن سداد دفعة لمستخلص غير معتمد رسمياً."))

        if contract:
            eligibility = ContractorContractService.check_contract_payout_eligibility(contract)
            if not eligibility.get("is_eligible_for_direct_payout", True) or eligibility.get("freeze_payout", False):
                reasons = "; ".join(eligibility.get("blocking_reasons", []))
                raise ValidationError(_("تم تجميد صرف المستخلص: %(reasons)s") % {'reasons': reasons})

        if inst.is_settled:
            raise ValidationError(_("الدفعة مسددة بالفعل."))

        locked_cheque = None
        if hasattr(cheque, 'id') and cheque.id and hasattr(cheque, '_meta'):
            from cheques.models import Cheque
            locked_cheque = Cheque.objects.select_for_update().get(id=cheque.id)
        else:
            locked_cheque = cheque

        # 1. التحقق من صلاحية حالة الشيك (يجب أن يكون صادر ومسلم للمستفيد)
        cheque_status = getattr(locked_cheque, 'status', None)
        if cheque_status:
            from cheques.models.cheque import ChequeStatus
            if cheque_status != ChequeStatus.ISSUED and str(cheque_status).upper() != "ISSUED":
                raise ValidationError(
                    _("لا يمكن سداد دفعة المستخلص إلا بشيك في حالة 'صادر ومسلم' (الحالة الحالية: %(st)s).") % {
                        'st': cheque_status
                    }
                )

        # فحص غرض الشيك (حظر شيكات الضمان)
        cheque_purpose = getattr(locked_cheque, 'purpose', None)
        if cheque_purpose:
            from cheques.models.cheque import ChequePurpose
            if cheque_purpose == ChequePurpose.SECURITY_GUARANTEE or str(cheque_purpose).upper() == "SECURITY_GUARANTEE":
                raise ValidationError(_("لا يمكن سداد دفعة تشغيلية لمستخلص باستخدام شيك ضمان / تأمين حسن تنفيذ."))

        # 2. التحقق من المستفيد والمورد
        cheque_supplier_id = getattr(locked_cheque, 'supplier_id', None)
        cheque_payee = getattr(locked_cheque, 'payee_name', '').strip()
        contractor_name = cert.contractor.name.strip() if cert.contractor else ''

        if cheque_supplier_id:
            expected_supplier_id = cert.contractor_id
            if contract and contract.is_assigned_to_bank and getattr(contract, 'assigned_bank_supplier_id', None):
                expected_supplier_id = contract.assigned_bank_supplier_id or cert.contractor_id
            if cheque_supplier_id != expected_supplier_id:
                raise ValidationError(_("الشيك صادر لمورد آخر مختلف عن مقاول المستخلص."))

        # التحقق من تطابق اسم المستفيد المسجل على الشيك في جميع الأحوال
        is_bank_assigned_match = bool(
            contract and contract.is_assigned_to_bank and contract.assigned_bank_name and
            contract.assigned_bank_name in cheque_payee
        )
        if not cheque_payee or (contractor_name and cheque_payee != contractor_name and not is_bank_assigned_match):
            raise ValidationError(
                _("اسم المستفيد المسجل على الشيك (%(payee)s) غير مطابق لمقاول المستخلص (%(contractor)s).") % {
                    'payee': cheque_payee,
                    'contractor': contractor_name
                }
            )

        # 3. التحقق من العملة
        cheque_curr_id = getattr(locked_cheque, 'currency_id', None)
        if cheque_curr_id and cert.currency_id and cheque_curr_id != cert.currency_id:
            raise ValidationError(_("عملة الشيك غير متطابقة مع عملة المستخلص."))

        # التحقق من أن إجمالي المدفوعات المسددة للمستخلص لا تتجاوز صافي الاستحقاق المعتمد
        from django.db.models import Sum
        already_settled_for_cert = CertificatePaymentInstallmentSchedule.objects.filter(
            certificate=cert,
            is_settled=True
        ).exclude(id=inst.id).aggregate(
            total=Sum('amount')
        )['total'] or Decimal('0.00')

        remaining_cert_liability = max(Decimal('0.00'), cert.net_amount - already_settled_for_cert)
        if inst.amount > remaining_cert_liability:
            raise ValidationError(
                _("مبلغ الدفعة المطلوب سدادها (%(inst_amt)s) يتجاوز صافي الاستحقاق المتبقي للمستخلص (%(rem)s).") % {
                    'inst_amt': inst.amount,
                    'rem': remaining_cert_liability
                }
            )

        # 4. حساب الرصيد المتاح للتخصيص دون تصفير رصيد الصرف البنكي
        if hasattr(locked_cheque, 'amount'):
            cheque_total_amount = locked_cheque.amount or Decimal('0.00')
            cheque_filter_kwargs = {'pdc_cheque': locked_cheque} if hasattr(locked_cheque, '_meta') else {'pdc_cheque_id': getattr(locked_cheque, 'id', 0)}
            allocated_to_installments = CertificatePaymentInstallmentSchedule.objects.filter(
                is_settled=True,
                **cheque_filter_kwargs
            ).exclude(id=inst.id).aggregate(
                total=Sum('amount')
            )['total'] or Decimal('0.00')

            allocated_to_invoices = Decimal('0.00')
            if hasattr(locked_cheque, 'invoice_allocations'):
                from cheques.models.allocation import AllocationStatus
                allocated_to_invoices = locked_cheque.invoice_allocations.filter(
                    allocation_status=AllocationStatus.APPLIED
                ).aggregate(
                    total=Sum('allocated_amount')
                )['total'] or Decimal('0.00')

            prepaid_alloc = getattr(locked_cheque, 'prepaid_allocated_amount', Decimal('0.00')) or Decimal('0.00')
            total_allocated = allocated_to_installments + allocated_to_invoices + prepaid_alloc
            available_for_allocation = max(Decimal('0.00'), cheque_total_amount - total_allocated)

            if inst.amount > available_for_allocation:
                raise ValidationError(
                    _("مبلغ الدفعة المطلوب سدادها (%(inst_amt)s) يتجاوز الرصيد المتاح للتخصيص بالشيك (%(rem)s).") % {
                        'inst_amt': inst.amount,
                        'rem': available_for_allocation
                    }
                )

        payable_account = getattr(cert.contractor, 'financial_account', None)
        if not payable_account or not payable_account.can_post_entries():
            payable_account = cls.get_or_resolve_account(AccountRoleNames.SUPPLIER_PAYABLE_CONTROL.value, fallback_code="21110")
            if not payable_account.can_post_entries():
                raise ValidationError(
                    _("المقاول '%(name)s' غير مربوط بحساب مالي فرعي نشط في دليل الحسابات، ولا يمكن الترحيل على حساب المراقبة الرئيسي (%(code)s).") % {
                        'name': cert.contractor.name,
                        'code': payable_account.code,
                    }
                )
        notes_payable_account = cls.get_or_resolve_account(AccountRoleNames.NOTES_PAYABLE_CONTROL.value, fallback_code="21120")

        currency_str = getattr(cert.currency, 'code', 'EGP')
        proj_code = cert.project.code if cert.project else None
        cheque_num = getattr(cheque, 'cheque_number', str(cheque.id) if hasattr(cheque, 'id') else '')

        desc = f"سداد الدفعة المجدولة رقم {inst.installment_number} بشيك آجل رقم {cheque_num} - مستخلص {cert.certificate_number}"

        lines = [
            JournalEntryLineData(
                account_code=payable_account.code,
                debit=inst.amount,
                credit=Decimal("0.00"),
                currency=currency_str,
                description=desc,
                project=proj_code
            ),
            JournalEntryLineData(
                account_code=notes_payable_account.code,
                debit=Decimal("0.00"),
                credit=inst.amount,
                currency=currency_str,
                description=desc,
                project=proj_code
            )
        ]

        gateway = AccountingGateway()
        idemp_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='CertificatePaymentInstallmentSchedule',
            object_id=inst.id,
            operation='cheque_payout'
        )

        journal_entry = gateway.create_journal_entry(
            source_module='real_estate',
            source_model='CertificatePaymentInstallmentSchedule',
            source_id=inst.id,
            lines=lines,
            idempotency_key=idemp_key,
            user=user,
            entry_type='general_ledger',
            description=desc,
            reference=f"PDC-INST-{inst.id}",
            date=timezone.localdate()
        )

        if hasattr(cheque, '_meta'):
            inst.pdc_cheque = cheque
            inst.is_settled = True
            inst.save(update_fields=["pdc_cheque", "is_settled"])
        else:
            inst.is_settled = True
            inst.save(update_fields=["is_settled"])

        logger.info(f"Installment {inst.installment_number} settled with PDC cheque {cheque_num}. Entry ID: {journal_entry.id}")
        return journal_entry
