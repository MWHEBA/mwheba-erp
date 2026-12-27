# -*- coding: utf-8 -*-
"""
Contractor Certificate Workflow Mixin - دورة تقديم واعتماد وعكس المستخلصات (Storno)
"""
from decimal import Decimal
import logging
from typing import List

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from financial.models import JournalEntry
from financial.services.approval_service import ApprovalService
from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData
from real_estate.models import ContractorContract, ContractorProgressCertificate
from real_estate.services.contractor_contract_service import ContractorContractService

from .certificate_posting import ContractorCertificatePostingMixin
from .exceptions import (
    FinalSettlementComplianceError,
    MissingApprovalRuleError,
    MutationTamperError,
    SequentialOrderError,
)

logger = logging.getLogger(__name__)


class ContractorCertificateWorkflowMixin(ContractorCertificatePostingMixin):
    """تقديم المستخلصات للاعتماد والتحقق من البصمة التشفيرية والإلغاء العكسي المعياري."""

    @classmethod
    @transaction.atomic
    def submit_certificate_for_approval(cls, certificate: ContractorProgressCertificate, user) -> ContractorProgressCertificate:
        """
        تقديم المستخلص لدورة الاعتماد المالي المؤسسية
        يتحقق من الحسابات والتسلسل الزمني ويثبت البصمة الرقمية المشفرة (Merkle Tree Snapshot)
        """
        cert = ContractorProgressCertificate.objects.select_for_update().get(id=certificate.id)

        # 1. التحقق من الترتيب التسلسلي الصارم ومنع فتح مستخلصين في آن واحد لذات العقد
        if cert.contract_id:
            same_seq_certs = ContractorProgressCertificate.objects.filter(
                contract=cert.contract,
                sequence_order=cert.sequence_order
            ).exclude(id=cert.id).exclude(
                status=ContractorProgressCertificate.CertificateStatus.CANCELLED
            )
            if same_seq_certs.exists():
                raise ValidationError(
                    _("لا يمكن تقديم المستخلص رقم %(num)s للاعتماد: يوجد مستخلص آخر بنفس الرقم التسلسلي (%(seq)s) لهذا العقد.") % {
                        'num': cert.certificate_number,
                        'seq': cert.sequence_order
                    }
                )

            prior_open_certs = ContractorProgressCertificate.objects.filter(
                contract=cert.contract,
                sequence_order__lt=cert.sequence_order,
                status__in=[
                    ContractorProgressCertificate.CertificateStatus.DRAFT,
                    ContractorProgressCertificate.CertificateStatus.PENDING_APPROVAL
                ]
            ).exclude(id=cert.id)

            if prior_open_certs.exists():
                raise SequentialOrderError(
                    _("لا يمكن تقديم المستخلص رقم %(num)s للاعتماد في وجود مستخلصات سابقة قيد الإعداد أو المراجعة لذات العقد.") % {
                        'num': cert.certificate_number
                    }
                )

        # 2. فحص متطلبات المستخلص الختامي ومخالصة الضمان (Final Settlement Guard)
        if cert.certificate_type == ContractorProgressCertificate.CertificateType.FINAL_SETTLEMENT:
            contract = ContractorContract.objects.select_for_update().get(id=cert.contract_id)
            decennial_pol = cert.decennial_liability_insurance_policy or (contract.decennial_liability_insurance_policy if contract else '')
            occupancy_num = cert.certificate_of_occupancy_number or (contract.certificate_of_occupancy_number if contract else '')
            syndicate_clear = cert.syndicate_supervision_clearance or (contract.syndicate_supervision_clearance if contract else False)

            if not decennial_pol or not occupancy_num or not syndicate_clear:
                raise FinalSettlementComplianceError(
                    _("لا يمكن اعتماد المستخلص الختامي قبل إرفاق: وثيقة تأمين المجمعة العشرية، شهادة صلاحية المبنى للإشغال، وشهادة الإشراف الهندسي المعتمدة من نقابة المهندسين.")
                )

        # 3. عزل وحجر البنود المتنازع عليها (Disputed Line Items Quarantine)
        if cert.contract_id:
            disputed_items = cert.items.filter(is_disputed_holdback=True)
            if disputed_items.exists():
                cert.disputed_items_holdback_total = sum(item.current_work_value for item in disputed_items)

        # 4. التحقق الهندسي المسبق وسقف المطالبة ومنع القص الصامت
        max_ceiling, verified_ratio, has_assigned, max_stage_pct = cls.calculate_engineering_scope_ceiling(cert)
        if has_assigned and cert.gross_certified_work > Decimal('0.00') and max_ceiling > Decimal('0.00'):
            if cert.gross_certified_work > max_ceiling:
                # Anti-silent-clipping: Do NOT mutate gross_certified_work!
                cert.unverified_work_holdback = (cert.gross_certified_work - max_ceiling).quantize(Decimal('0.01'))
            else:
                cert.unverified_work_holdback = Decimal('0.00')

        # فحص جودة المقاول والعيوب المانعة للتسليم (Critical Snag Blocker Guard)
        if cert.contractor_id and cert.project_id:
            from real_estate.models import UnitSnagItem
            critical_snags = UnitSnagItem.objects.filter(
                contractor_id=cert.contractor_id,
                unit__project_id=cert.project_id,
                severity=UnitSnagItem.SnagSeverity.CRITICAL_BLOCKER,
                status__in=[UnitSnagItem.SnagStatus.OPEN, UnitSnagItem.SnagStatus.IN_PROGRESS]
            )
            if critical_snags.exists():
                is_waiver_valid = bool(
                    getattr(cert, 'consultant_waiver_approved', False) and
                    str(getattr(cert, 'consultant_waiver_reference', '') or '').strip()
                )

                if not is_waiver_valid:
                    raise ValidationError(
                        _("لا يمكن تقديم المستخلص للاعتماد: توجد عيوب حرجة مانعة للتسليم (%(count)d ملاحظة) مسجلة على المقاول لم يتم إصلاحها أو تسويتها.") % {
                            'count': critical_snags.count()
                        }
                    )

        # 5. تشغيل فحص النزاهة والحسابات للمستخلص (Clean & Amount Calculation)
        cert.clean()
        cert.compute_amounts()

        # 6. توليد وتثبيت البصمة الرقمية المشفرة لحماية البيانات من التعديل (Cryptographic Financial Snapshot)
        cert.approval_snapshot_hash = cert.compute_financial_hash()

        # 7. استدعاء خدمة الاعتماد المؤسسية
        currency_code = getattr(cert.currency, 'code', 'EGP')
        approval_req = ApprovalService.check_and_create_approval_request(
            module='REAL_ESTATE',
            reference_id=f"CERT-{cert.id}",
            amount=cert.net_amount,
            currency=currency_code,
            user=user
        )

        if approval_req is None:
            raise MissingApprovalRuleError(
                _("لا توجد قاعدة اعتماد مالي مطابقة لمستخلص المقاول بمبلغ %(amount)s %(currency)s. يرجى مراجعة إعدادات الاعتمادات.") % {
                    'amount': cert.net_amount,
                    'currency': currency_code
                }
            )

        cert.approval_request = approval_req
        cert.status = ContractorProgressCertificate.CertificateStatus.PENDING_APPROVAL
        cert.save()

        logger.info(f"Contractor certificate {cert.certificate_number} submitted for approval. Request ID: {approval_req.id}")
        return cert

    @classmethod
    def verify_and_post_certificate(cls, certificate: ContractorProgressCertificate, user) -> JournalEntry:
        """
        التحقق من اكتمال الاعتماد والقفل التشفيري، ثم إصدار قيد استحقاق المستخلص عبر AccountingGateway:
        دعم منظومة الاستقطاعات الـ 14 كاملة مع تمييز ضرائب الجدول (5%) والقيمة المضافة (14%) والحجز القضائي والتنازل البنكي
        """
        cert = ContractorProgressCertificate.objects.select_for_update().get(id=certificate.id)

        # التحقق من عدم الترحيل المزدوج (Idempotent Guard)
        if cert.status == ContractorProgressCertificate.CertificateStatus.APPROVED and cert.journal_entry_id:
            return cert.journal_entry

        # 1. الحارس المالي الصارم (Hard Payment Guard): التحقق من اكتمال الاعتماد المؤسسي
        if not cert.approval_request or cert.approval_request.status != 'APPROVED':
            curr_status = cert.approval_request.status if cert.approval_request else 'NO_REQUEST'
            raise ValidationError(
                _("لا يمكن إصدار القيد المالي أو الصرف: المستخلص لم يستوفِ دورة الاعتمادات المالية المطلوبة (الحالة الحالية: %(status)s).") % {
                    'status': curr_status
                }
            )

        # التحقق الرقابي من تطابق مقاول المستخلص مع مقاول العقد الأصلي
        if cert.contract_id and cert.contractor_id != cert.contract.contractor_id:
            raise ValidationError(
                _("لا يمكن ترحيل المستخلص: مقاول المستخلص (%(cert_c)s) غير مطابق للمقاول المسند إليه العقد (%(cnt_c)s).") % {
                    'cert_c': cert.contractor.name if cert.contractor else cert.contractor_id,
                    'cnt_c': cert.contract.contractor.name if cert.contract.contractor else cert.contract.contractor_id
                }
            )

        # 2. القفل التشفيري للبيانات المالية (Cryptographic Mutation Lock)
        current_hash = cert.compute_financial_hash()
        if cert.approval_snapshot_hash and current_hash != cert.approval_snapshot_hash:
            # إلغاء الاعتماد فوراً وحفظ المسودة بسبب التلاعب بالبيانات المالية
            with transaction.atomic():
                cert.approval_request.status = 'CANCELLED'
                cert.approval_request.save(update_fields=['status'])

                cert.status = ContractorProgressCertificate.CertificateStatus.DRAFT
                cert.approval_snapshot_hash = ""
                cert.save(update_fields=['status', 'approval_snapshot_hash', 'updated_at'])

            logger.critical(
                f"SECURITY ALERT: Financial mutation detected on approved certificate {cert.certificate_number}. Approval revoked."
            )
            raise MutationTamperError(
                _("تم اكتشاف تعديل في الأرقام المالية للمستخلص بعد الاعتماد. تم إلغاء الاعتماد تلقائياً وإعادة المستخلص للمسودة.")
            )

        # 3. التحقق الرقابي من أهلية الصرف للعقد (Pay or Extend / Bank LG / Garnishment)
        if cert.contract_id:
            eligibility = ContractorContractService.check_contract_payout_eligibility(cert.contract, cert.period_end)
            if eligibility["pay_or_extend_triggered"]:
                raise ValidationError(
                    _("تم تجميد صرف المستخلص لتفعيل صمام المطالبة بتمديد أو تسييل خطاب الضمان البنكي (Pay or Extend).")
                )

        # 3b. التحقق الرقابي من خلو المقاول من العيوب الحرجة المانعة للصرف لحظة الترحيل المالي (Critical Snag Posting Guard)
        if cert.contractor_id and cert.project_id:
            from real_estate.models import UnitSnagItem
            critical_snags = UnitSnagItem.objects.filter(
                contractor_id=cert.contractor_id,
                unit__project_id=cert.project_id,
                severity=UnitSnagItem.SnagSeverity.CRITICAL_BLOCKER,
                status__in=[UnitSnagItem.SnagStatus.OPEN, UnitSnagItem.SnagStatus.IN_PROGRESS]
            )
            if critical_snags.exists():
                is_waiver_valid = bool(
                    getattr(cert, 'consultant_waiver_approved', False) and
                    str(getattr(cert, 'consultant_waiver_reference', '') or '').strip()
                )
                if not is_waiver_valid:
                    raise ValidationError(
                        _("لا يمكن ترحيل أو صرف المستخلص المالي: توجد عيوب حرجة مانعة للتسليم (%(count)d ملاحظة) مسجلة على المقاول لم يتم إصلاحها أو تسويتها.") % {
                            'count': critical_snags.count()
                        }
                    )

        # 4. التحقق الهندسي الميداني وسقف المطالبة المعتمدة (Site Progress & Claim Ceiling Verification):
        # يراعي نطاق العقد والعمارة بدقة، ويمنع خلط الأعمال بين العمارات، ويحظر تعديل البيانات المالية بعد الاعتماد
        max_ceiling, verified_ratio, has_assigned, max_stage_pct = cls.calculate_engineering_scope_ceiling(cert)
        if has_assigned and cert.gross_certified_work > Decimal('0.00'):
            if verified_ratio <= Decimal('0.00'):
                raise ValidationError(
                    _("لا يمكن ترحيل أو اعتماد المستخلص المالي للمقاول (%(contractor)s): توجد بنود تنفيذ ميدانية مسندة له بنطاق العقد ولكن لم يتم اعتماد أي بند منها استشارياً بنسبة إنجاز موجبة (PASSED_AND_VERIFIED).") % {
                        'contractor': cert.contractor.name if cert.contractor else cert.contractor_id
                    }
                )
            effective_gross = cert.gross_certified_work - cert.unverified_work_holdback
            if effective_gross > max_ceiling:
                raise ValidationError(
                    _("لا يمكن ترحيل المستخلص: إجمالي الأعمال المطالب بها بعد الاستقطاع غير المعتمد (%(gross)s) يتجاوز سقف الأعمال المعتمدة هندسياً لنطاق العقد (%(ceiling)s). يرجى تعديل المستخلص وإعادة اعتماده.") % {
                        'gross': effective_gross,
                        'ceiling': max_ceiling
                    }
                )

        # 5. إعداد القيد المحاسبي المزدوج عبر AccountingGateway
        currency_str = getattr(cert.currency, 'code', 'EGP')
        proj_code = cert.project.code if cert.project else None

        # مسار التوافق الرجعي 100% للمستخلصات السابقة (بدون عقد جديد)
        if not cert.contract_id:
            entry = cls._post_legacy_certificate(cert, user, currency_str, proj_code)
        else:
            # مسار العقود والتشييد الموسع للمسار الأول (Track 1)
            entry = cls._post_track1_contract_certificate(cert, user, currency_str, proj_code)

        # قفل البنود المستلمة كمفوترة (is_billed) لنطاق العقد والعمارة المحددة فقط
        if cert.contractor_id and cert.project_id:
            from real_estate.models import UnitSiteProgressRecord
            target_block_id = cert.block_id or (cert.contract.block_id if cert.contract else None)
            billed_qs = UnitSiteProgressRecord.objects.filter(
                contractor_id=cert.contractor_id,
                unit__project_id=cert.project_id,
                is_applicable=True,
                status=UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED
            )
            if target_block_id:
                billed_qs = billed_qs.filter(unit__block_id=target_block_id)
            billed_qs.update(is_billed=True)

        return entry

    @classmethod
    @transaction.atomic
    def reverse_certificate(
        cls,
        certificate: ContractorProgressCertificate,
        reason: str,
        user=None
    ) -> JournalEntry:
        """
        دورة الإلغاء العكسي المعياري (Storno Reversal Workflow):
        توليد قيد عكسي مطابق يعكس الحسابات المدينة والدائنة مع رد المبالغ المطفأة للعقد
        """
        cert = ContractorProgressCertificate.objects.select_for_update().get(id=certificate.id)

        if not cert.journal_entry:
            raise ValidationError(_("لا يمكن إلغاء المستخلص: لا يوجد قيد يومية مسجل للمستخلص."))

        if cert.status == ContractorProgressCertificate.CertificateStatus.CANCELLED:
            raise ValidationError(_("المستخلص ملغي بالفعل."))

        orig_entry = cert.journal_entry
        currency_str = getattr(cert.currency, 'code', 'EGP')
        proj_code = cert.project.code if cert.project else None

        # إنشاء الأسطر العكسية المتطابقة تماماً (Storno)
        storno_lines: List[JournalEntryLineData] = []
        for line in orig_entry.lines.all():
            storno_lines.append(
                JournalEntryLineData(
                    account_code=line.account.code,
                    debit=line.credit,  # عكس الدائن إلى مدين
                    credit=line.debit,  # عكس المدين إلى دائن
                    currency=currency_str,
                    description=f"قيد عكسي لإلغاء مستخلص {cert.certificate_number} ({reason})",
                    project=proj_code
                )
            )

        gateway = AccountingGateway()
        idemp_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='ContractorProgressCertificate',
            object_id=cert.id,
            operation='storno_reversal'
        )

        storno_entry = gateway.create_journal_entry(
            source_module='real_estate',
            source_model='ContractorProgressCertificate',
            source_id=cert.id,
            lines=storno_lines,
            idempotency_key=idemp_key,
            user=user,
            entry_type='storno',
            description=f"قيد عكسي لإلغاء استحقاق مستخلص {cert.certificate_number} - {cert.contractor.name} ({reason})",
            reference=f"REV-CERT-{cert.certificate_number}",
            date=timezone.localdate()
        )

        # رد أرقام العقد التراكمية
        if cert.contract_id:
            contract = ContractorContract.objects.select_for_update().get(id=cert.contract_id)
            contract.total_certified_work = max(Decimal("0.00"), contract.total_certified_work - cert.current_period_work)
            contract.advance_payment_recovered = max(Decimal("0.00"), contract.advance_payment_recovered - cert.advance_payment_recovery)
            contract.total_retention_retained = max(Decimal("0.00"), contract.total_retention_retained - cert.retention_amount)
            contract.save(update_fields=[
                "total_certified_work",
                "advance_payment_recovered",
                "total_retention_retained",
                "updated_at"
            ])

        cert.reversal_entry = storno_entry
        cert.status = ContractorProgressCertificate.CertificateStatus.CANCELLED
        cert.save(update_fields=["reversal_entry", "status", "updated_at"])

        # فك قفل الفوترة عن بنود الموقع الميدانية لنطاق العقد والعمارة المحددة إذا لم يعد هناك مستخلصات سارية معتمدة لنفس النطاق
        if cert.contractor_id and cert.project_id:
            from real_estate.models import UnitSiteProgressRecord
            from django.db.models import Q

            target_block_id = cert.block_id or (cert.contract.block_id if cert.contract else None)
            other_certs_qs = ContractorProgressCertificate.objects.filter(
                contractor_id=cert.contractor_id,
                project_id=cert.project_id,
                status=ContractorProgressCertificate.CertificateStatus.APPROVED
            ).exclude(pk=cert.pk)

            if target_block_id:
                other_certs_covering_block = other_certs_qs.filter(
                    Q(block_id=target_block_id) |
                    Q(contract__block_id=target_block_id) |
                    (Q(block_id__isnull=True) & Q(contract__block_id__isnull=True))
                )
                if not other_certs_covering_block.exists():
                    UnitSiteProgressRecord.objects.filter(
                        contractor_id=cert.contractor_id,
                        unit__project_id=cert.project_id,
                        unit__block_id=target_block_id,
                        is_billed=True
                    ).update(is_billed=False)
            else:
                active_blocks = set(
                    other_certs_qs.exclude(block_id__isnull=True).values_list('block_id', flat=True)
                ) | set(
                    other_certs_qs.exclude(contract__block_id__isnull=True).values_list('contract__block_id', flat=True)
                )
                has_active_project_wide = other_certs_qs.filter(
                    block_id__isnull=True, contract__block_id__isnull=True
                ).exists()

                if not has_active_project_wide:
                    records_to_release = UnitSiteProgressRecord.objects.filter(
                        contractor_id=cert.contractor_id,
                        unit__project_id=cert.project_id,
                        is_billed=True
                    )
                    if active_blocks:
                        records_to_release = records_to_release.exclude(unit__block_id__in=active_blocks)
                    records_to_release.update(is_billed=False)

        logger.info(f"Certificate {cert.certificate_number} reversed. Storno Entry ID: {storno_entry.id}")
        return storno_entry

    reverse_posted_certificate_storno = reverse_certificate
