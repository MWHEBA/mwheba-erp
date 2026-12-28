# -*- coding: utf-8 -*-
"""
Contractor Certificate Posting Mixin - محرك الترحيل المحاسبي للمستخلصات (Legacy & Track 1)
"""
from decimal import Decimal
import logging
from typing import List, Optional

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from financial.models import JournalEntry
from financial.services.role_registry import AccountRoleNames
from governance.services.accounting_gateway import AccountingGateway, JournalEntryLineData
from real_estate.models import ContractorContract, ContractorProgressCertificate

from .base import ContractorBaseMixin

logger = logging.getLogger(__name__)


class ContractorCertificatePostingMixin(ContractorBaseMixin):
    """ترحيل قيود اليومية لمستخلصات مقاولي الباطن (المسار القديم + المسار الأول الموسع)."""

    @classmethod
    def _post_legacy_certificate(
        cls,
        cert: ContractorProgressCertificate,
        user,
        currency_str: str,
        proj_code: Optional[str]
    ) -> JournalEntry:
        """إصدار قيد المستخلص القديم بدقة تامة للحفاظ على التوافقية الرجعية الكاملة"""
        wip_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_WIP_CONSTRUCTION.value, fallback_code="12101")
        retention_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE.value, fallback_code="21250")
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
        wht_account = cls.get_or_resolve_account(AccountRoleNames.WITHHOLDING_TAX_PAYABLE.value, fallback_code="21330")
        advance_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_CONTRACTOR_ADVANCE.value, fallback_code="11460")

        gross_addition = cert.current_period_work + cert.materials_on_site

        lines = [
            JournalEntryLineData(
                account_code=wip_account.code,
                debit=gross_addition,
                credit=Decimal("0.00"),
                currency=currency_str,
                description=f"إثبات تكلفة أعمال مقاولة مستخلص {cert.certificate_number} - {cert.contractor.name}",
                project=proj_code
            )
        ]

        if cert.retention_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=retention_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.retention_amount,
                    currency=currency_str,
                    description=f"استقطاع تأمين حسن تنفيذ ({cert.retention_rate}%) مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.advance_payment_recovery > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=advance_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.advance_payment_recovery,
                    currency=currency_str,
                    description=f"استرداد دفعة مقدمة مقاول مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.wht_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=wht_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.wht_amount,
                    currency=currency_str,
                    description=f"ضريبة خصم وإضافة ({cert.wht_rate}%) مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        # صافي المستحق للمقاول
        if cert.net_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=payable_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.net_amount,
                    currency=currency_str,
                    description=f"صافي استحقاق المقاول {cert.contractor.name} - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )
        elif cert.net_amount < Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=payable_account.code,
                    debit=abs(cert.net_amount),
                    credit=Decimal("0.00"),
                    currency=currency_str,
                    description=f"صافي استحقاق المقاول {cert.contractor.name} - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='ContractorProgressCertificate',
            object_id=cert.id,
            operation='accrual'
        )

        gateway = AccountingGateway()
        journal_entry = gateway.create_journal_entry(
            source_module='real_estate',
            source_model='ContractorProgressCertificate',
            source_id=cert.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='general_ledger',
            description=f"استحقاق مستخلص مقاول الباطن {cert.certificate_number} - {cert.contractor.name}",
            reference=f"CERT-{cert.certificate_number}",
            date=timezone.localdate()
        )

        cert.journal_entry = journal_entry
        cert.status = ContractorProgressCertificate.CertificateStatus.APPROVED
        cert.save(update_fields=['journal_entry', 'status', 'updated_at'])

        logger.info(f"Contractor certificate {cert.certificate_number} posted to GL. Entry ID: {journal_entry.id}")
        return journal_entry

    @classmethod
    @transaction.atomic
    def _post_track1_contract_certificate(
        cls,
        cert: ContractorProgressCertificate,
        user,
        currency_str: str,
        proj_code: Optional[str]
    ) -> JournalEntry:
        """
        إصدار القيد المحاسبي المتكامل للمسار الأول مع تفصيل الاستقطاعات الـ 14 والضرائب المتوافقة
        """
        cert.refresh_from_db()
        contract = ContractorContract.objects.select_for_update().get(id=cert.contract_id)

        # الحسابات المدينة
        wip_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_WIP_CONSTRUCTION.value, fallback_code="12101")
        vat_input_account = cls.get_or_resolve_account(AccountRoleNames.VAT_INPUT.value, fallback_code="11510")

        # الحسابات الدائنة
        retention_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE.value, fallback_code="21250")
        cube_hold_account = cls.get_or_resolve_account("cube_test_hold", fallback_code="21315")
        syndicate_account = cls.get_or_resolve_account("syndicate_stamp", fallback_code="21345")
        car_ins_account = cls.get_or_resolve_account("car_insurance", fallback_code="21360")
        advance_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_CONTRACTOR_ADVANCE.value, fallback_code="11460")
        wht_account = cls.get_or_resolve_account(AccountRoleNames.WITHHOLDING_TAX_PAYABLE.value, fallback_code="21330")
        social_ins_account = cls.get_or_resolve_account("social_insurance_payable", fallback_code="21340")
        utilities_account = cls.get_or_resolve_account("site_utilities_recovery", fallback_code="42301")
        debris_account = cls.get_or_resolve_account("debris_clearance_recovery", fallback_code="42304")
        hoisting_account = cls.get_or_resolve_account("equipment_hoisting_recovery", fallback_code="42302")
        labor_advance_account = cls.get_or_resolve_account("labor_advance", fallback_code="11355")
        hse_medical_account = cls.get_or_resolve_account("hse_medical_recovery", fallback_code="42303")
        store_account = cls.get_or_resolve_account("store_inventory", fallback_code="11201")
        penalties_account = cls.get_or_resolve_account("delay_penalties_income", fallback_code="42101")

        # حساب المقاول أو الحساب البنكي المتنازل له أو حساب الحجز القضائي
        if contract.is_garnished_by_court:
            payable_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_JUDICIAL_GARNISHMENT_ESCROW.value, fallback_code="21355")
            payout_desc = f"تجنيب مستحقات المقاول بحساب الأمانات القضائية (قضية {contract.garnishment_case_number}) - مستخلص {cert.certificate_number}"
        else:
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
            if contract.is_assigned_to_bank:
                payout_desc = f"صافي مستحق لصالح {contract.assigned_bank_name} (IBAN: {contract.assigned_bank_iban}) - مستخلص {cert.certificate_number}"
            else:
                payout_desc = f"صافي استحقاق المقاول {cert.contractor.name} - مستخلص {cert.certificate_number}"

        lines: List[JournalEntryLineData] = []

        # 1. إثبات تكلفة الأعمال والتشوينات وفروق الأسعار والتعويضات المعتمدة (مدين)
        gross_wip_period = (
            cert.current_period_work +
            cert.net_materials_on_site +
            cert.price_escalation_amount +
            cert.approved_suspension_standby_claims
        )
        if gross_wip_period > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=wip_account.code,
                    debit=gross_wip_period,
                    credit=Decimal("0.00"),
                    currency=currency_str,
                    description=f"إثبات تكلفة أعمال وتشوينات وفروق أسعار مستخلص {cert.certificate_number} - {cert.contractor.name}",
                    project=proj_code
                )
            )

        # 2. إثبات ضريبة الجدول (5%) أو ضريبة القيمة المضافة (14%) المصرية (مدين)
        if contract.tax_regime == ContractorContract.TaxRegime.TABLE_TAX_5:
            cert.vat_schedule_rate = Decimal("5.00")
            cert.vat_schedule_amount = (cert.current_period_work * Decimal("0.05")).quantize(Decimal("0.01"))
            if cert.vat_schedule_amount > Decimal("0.00"):
                lines.append(
                    JournalEntryLineData(
                        account_code=vat_input_account.code,
                        debit=cert.vat_schedule_amount,
                        credit=Decimal("0.00"),
                        currency=currency_str,
                        description=f"ضريبة جدول مقاولات 5% (كود T2) - مستخلص {cert.certificate_number}",
                        project=proj_code
                    )
                )
        elif contract.tax_regime == ContractorContract.TaxRegime.STANDARD_VAT_14:
            cert.vat_schedule_rate = Decimal("14.00")
            cert.vat_schedule_amount = (cert.current_period_work * Decimal("0.14")).quantize(Decimal("0.01"))
            if cert.vat_schedule_amount > Decimal("0.00"):
                lines.append(
                    JournalEntryLineData(
                        account_code=vat_input_account.code,
                        debit=cert.vat_schedule_amount,
                        credit=Decimal("0.00"),
                        currency=currency_str,
                        description=f"ضريبة قيمة مضافة مدخلات 14% (كود T1) - مستخلص {cert.certificate_number}",
                        project=proj_code
                    )
                )

        # 3. إثبات الاستقطاعات الدائنة
        if cert.retention_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=retention_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.retention_amount,
                    currency=currency_str,
                    description=f"استقطاع تأمين حسن تنفيذ ({cert.retention_rate}%) - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.pending_cube_test_hold_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=cube_hold_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.pending_cube_test_hold_amount,
                    currency=currency_str,
                    description=f"أمانة نتائج كسر مكعبات خرسانة 28 يوم معلقة - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.released_cube_test_hold_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=cube_hold_account.code,
                    debit=cert.released_cube_test_hold_amount,
                    credit=Decimal("0.00"),
                    currency=currency_str,
                    description=f"رد أمانة كسر مكعبات خرسانة 28 يوم ناجحة - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.released_retention_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=retention_account.code,
                    debit=cert.released_retention_amount,
                    credit=Decimal("0.00"),
                    currency=currency_str,
                    description=f"رد تأمين حسن تنفيذ بموجب المستخلص - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.syndicate_stamp_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=syndicate_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.syndicate_stamp_amount,
                    currency=currency_str,
                    description=f"استقطاع دمغة نقابة المهندسين والتطبيقيين ({cert.syndicate_stamp_rate}%) - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.car_insurance_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=car_ins_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.car_insurance_amount,
                    currency=currency_str,
                    description=f"استقطاع قسط وثيقة تأمين أخطار المقاولين CAR - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.advance_payment_recovery > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=advance_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.advance_payment_recovery,
                    currency=currency_str,
                    description=f"استرداد دفعة مقدمة مقاول ({cert.advance_payment_recovery}) - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.wht_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=wht_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.wht_amount,
                    currency=currency_str,
                    description=f"ضريبة الخصم والإضافة ({cert.wht_rate}%) على الوعاء {cert.taxable_base_form41} - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.social_insurance_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=social_ins_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.social_insurance_amount,
                    currency=currency_str,
                    description=f"تأمينات اجتماعية مقاولات استمارة 19 ({cert.social_insurance_rate}%) - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.site_utilities_deduction_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=utilities_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.site_utilities_deduction_amount,
                    currency=currency_str,
                    description=f"استقطاع استهلاك مياه وإنارة الموقع ({cert.site_utilities_deduction_rate}%) - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.debris_clearance_charges > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=debris_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.debris_clearance_charges,
                    currency=currency_str,
                    description=f"استقطاع تكاليف رفع الرتش ومخلفات التكسير - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.equipment_hoisting_charges > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=hoisting_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.equipment_hoisting_charges,
                    currency=currency_str,
                    description=f"استقطاع ساعات تشغيل أوناش الأبراج - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        emergency_labor_total = cert.direct_labor_advances_deduction + cert.interim_on_account_payments
        if emergency_labor_total > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=labor_advance_account.code,
                    debit=Decimal("0.00"),
                    credit=emergency_labor_total,
                    currency=currency_str,
                    description=f"استرداد سلف العمالة والدفعات تحت الحساب بالفترة - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.hse_medical_and_incident_costs > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=hse_medical_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.hse_medical_and_incident_costs,
                    currency=currency_str,
                    description=f"استرداد نفقات علاج وإسعاف حوادث السلامة - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.store_materials_deduction > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=store_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.store_materials_deduction,
                    currency=currency_str,
                    description=f"استقطاع مسحوبات الخامات من مخزن المشروع - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        total_operational_penalties = (
            cert.delay_penalties +
            cert.concrete_quality_penalties +
            cert.hse_safety_penalties +
            cert.excess_material_waste_penalties +
            cert.punch_list_penalties +
            cert.penalty_deductions
        )
        if total_operational_penalties > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=penalties_account.code,
                    debit=Decimal("0.00"),
                    credit=total_operational_penalties,
                    currency=currency_str,
                    description=f"إيرادات غرامات تأخير وجودة وهالك زائد - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.disputed_items_holdback_total > Decimal("0.00"):
            disputed_hold_account = cls.get_or_resolve_account("disputed_items_hold", fallback_code="21315")
            lines.append(
                JournalEntryLineData(
                    account_code=disputed_hold_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.disputed_items_holdback_total,
                    currency=currency_str,
                    description=f"أمانة مبالغ بنود متنازع عليها فنياً ومحجوزة مؤقتاً - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.unverified_work_holdback > Decimal("0.00"):
            unverified_hold_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_UNVERIFIED_WORK_HOLD.value, fallback_code="21318")
            lines.append(
                JournalEntryLineData(
                    account_code=unverified_hold_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.unverified_work_holdback,
                    currency=currency_str,
                    description=f"استقطاع أعمال غير معتمدة استشارياً لحين اكتمال RFI - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.total_backcharges > Decimal("0.00"):
            backcharges_account = cls.get_or_resolve_account("backcharges_recovery", fallback_code="42201")
            lines.append(
                JournalEntryLineData(
                    account_code=backcharges_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.total_backcharges,
                    currency=currency_str,
                    description=f"استقطاع أوامر خصم ومصاريف محملة على المقاول (Backcharges) - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.defect_rectification_costs > Decimal("0.00"):
            defect_rect_account = cls.get_or_resolve_account("defect_rectification_recovery", fallback_code="42201")
            lines.append(
                JournalEntryLineData(
                    account_code=defect_rect_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.defect_rectification_costs,
                    currency=currency_str,
                    description=f"استقطاع تكاليف إصلاح عيوب مصنعيات - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.nominated_subcontractor_setoff > Decimal("0.00"):
            subcontractor_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_NOMINATED_SUBCONTRACTOR_PAYABLE.value, fallback_code="21115")
            lines.append(
                JournalEntryLineData(
                    account_code=subcontractor_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.nominated_subcontractor_setoff,
                    currency=currency_str,
                    description=f"مقاصة سداد مباشر لمقاول باطن معين - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.scaffolding_damage_deduction > Decimal("0.00"):
            scaffolding_account = cls.get_or_resolve_account("scaffolding_damage_recovery", fallback_code="42201")
            lines.append(
                JournalEntryLineData(
                    account_code=scaffolding_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.scaffolding_damage_deduction,
                    currency=currency_str,
                    description=f"استقطاع تلفيات وهوالك شدات معدنية وسقالات - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.tripartite_supplier_liens_deduction > Decimal("0.00"):
            lien_account = cls.get_or_resolve_account(AccountRoleNames.REAL_ESTATE_TRIPARTITE_SUPPLIER_LIEN_PAYABLE.value, fallback_code="21250")
            lines.append(
                JournalEntryLineData(
                    account_code=lien_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.tripartite_supplier_liens_deduction,
                    currency=currency_str,
                    description=f"حجز وتجنيب مستحقات مورد خامات بموجب اتفاق ثلاثي - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.dewatering_fuel_and_stoppage_charges > Decimal("0.00"):
            dewatering_account = cls.get_or_resolve_account("dewatering_recovery", fallback_code="42301")
            lines.append(
                JournalEntryLineData(
                    account_code=dewatering_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.dewatering_fuel_and_stoppage_charges,
                    currency=currency_str,
                    description=f"استقطاع تكاليف ديزل وتشغيل طلمبات النزح الجوفي - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        if cert.third_party_lab_charges > Decimal("0.00"):
            lab_account = cls.get_or_resolve_account("third_party_lab_recovery", fallback_code="42201")
            lines.append(
                JournalEntryLineData(
                    account_code=lab_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.third_party_lab_charges,
                    currency=currency_str,
                    description=f"استقطاع تكاليف اختبارات معامل ضبط الجودة الخارجية - مستخلص {cert.certificate_number}",
                    project=proj_code
                )
            )

        # 4. خط صافي استحقاق المقاول القابل للصرف المطابق تماماً لصافي المستخلص المعتمد
        if cert.net_amount > Decimal("0.00"):
            lines.append(
                JournalEntryLineData(
                    account_code=payable_account.code,
                    debit=Decimal("0.00"),
                    credit=cert.net_amount,
                    currency=currency_str,
                    description=payout_desc,
                    project=proj_code
                )
            )
        elif cert.net_amount < Decimal("0.00"):
            # في حالة تجاوز الاستقطاعات لقيمة الأعمال المعتمدة يصبح صافي المستخلص مديناً على المقاول
            lines.append(
                JournalEntryLineData(
                    account_code=payable_account.code,
                    debit=abs(cert.net_amount),
                    credit=Decimal("0.00"),
                    currency=currency_str,
                    description=payout_desc,
                    project=proj_code
                )
            )

        total_debits = sum((line.debit for line in lines), Decimal("0.00"))
        total_credits = sum((line.credit for line in lines), Decimal("0.00"))
        rounding_diff = (total_debits - total_credits).quantize(Decimal("0.01"))
        if rounding_diff != Decimal("0.00"):
            if abs(rounding_diff) <= Decimal("0.05"):
                rounding_account = cls.get_or_resolve_account(AccountRoleNames.ROUNDING_DIFFERENCE_ACCOUNT.value, fallback_code="54400")
                if rounding_diff > Decimal("0.00"):
                    lines.append(
                        JournalEntryLineData(
                            account_code=rounding_account.code,
                            debit=Decimal("0.00"),
                            credit=rounding_diff,
                            currency=currency_str,
                            description=f"فروق تقريب قيد مستخلص {cert.certificate_number}",
                            project=proj_code
                        )
                    )
                else:
                    lines.append(
                        JournalEntryLineData(
                            account_code=rounding_account.code,
                            debit=-rounding_diff,
                            credit=Decimal("0.00"),
                            currency=currency_str,
                            description=f"فروق تقريب قيد مستخلص {cert.certificate_number}",
                            project=proj_code
                        )
                    )
            else:
                raise ValidationError(
                    _("عدم تطابق توازن القيد المحاسبي المولد للمستخلص: مدين (%(deb)s) مقابل دائن (%(cred)s).") % {
                        'deb': total_debits,
                        'cred': total_credits
                    }
                )

        idempotency_key = AccountingGateway.generate_idempotency_key(
            module='real_estate',
            model='ContractorProgressCertificate',
            object_id=cert.id,
            operation='track1_accrual'
        )

        gateway = AccountingGateway()
        journal_entry = gateway.create_journal_entry(
            source_module='real_estate',
            source_model='ContractorProgressCertificate',
            source_id=cert.id,
            lines=lines,
            idempotency_key=idempotency_key,
            user=user,
            entry_type='general_ledger',
            description=f"استحقاق مستخلص مقاول الباطن {cert.certificate_number} - {cert.contractor.name}",
            reference=f"CERT-{cert.certificate_number}",
            date=timezone.localdate()
        )

        # تحديث أرقام العقد التراكمية
        contract.total_certified_work += cert.current_period_work
        contract.advance_payment_recovered += cert.advance_payment_recovery
        contract.total_retention_retained += cert.retention_amount
        contract.save(update_fields=[
            "total_certified_work",
            "advance_payment_recovered",
            "total_retention_retained",
            "updated_at"
        ])

        cert.journal_entry = journal_entry
        cert.status = ContractorProgressCertificate.CertificateStatus.APPROVED
        cert.save()

        # تسوية أوامر الخصم المرتبطة بالمستخلص عبر الاستقطاع المباشر
        from real_estate.models import ContractorBackcharge
        for bc in cert.backcharges.filter(is_settled=False):
            bc.is_settled = True
            bc.settlement_method = ContractorBackcharge.SettlementMethod.CERTIFICATE
            bc.settlement_journal_entry = journal_entry
            bc.save(update_fields=['is_settled', 'settlement_method', 'settlement_journal_entry'])

        # تسوية الخصومات البينية المرتبطة بالمستخلص
        cert.backcharges.filter(is_settled=False).update(
            is_settled=True,
            settlement_method=ContractorBackcharge.SettlementMethod.CERTIFICATE
        )

        logger.info(f"Contractor certificate {cert.certificate_number} posted to GL via Track 1. Entry ID: {journal_entry.id}")
        return journal_entry
