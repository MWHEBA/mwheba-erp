# -*- coding: utf-8 -*-
"""
Contractor Base Mixin - الدوال الأساسية المشتركة لمحرك مستخلصات مقاولي الباطن
"""
from decimal import Decimal
from typing import Tuple

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from financial.models import ChartOfAccounts
from financial.services.role_registry import AccountRoleRegistry
from real_estate.models import ContractorProgressCertificate


class ContractorBaseMixin:
    """الأساس المشترك لحل الحسابات المحاسبية واحتساب سقف الأعمال المعتمدة هندسياً."""

    @classmethod
    def get_or_resolve_account(cls, role_name: str, fallback_code: str) -> ChartOfAccounts:
        """جلب الحساب المحاسبي عبر سجل الأدوار الموحد مع استخدام الحساب الاحتياطي"""
        try:
            account = AccountRoleRegistry.get_account(role_name)
        except Exception:
            account = None
        if not account:
            account = ChartOfAccounts.objects.filter(code=fallback_code).first()
        if not account or not account.is_active:
            if account and not account.can_post_entries() and account.children.filter(is_active=True, is_leaf=True).exists():
                return account.children.filter(is_active=True, is_leaf=True).first()
            raise ValidationError(
                _("الحساب المحاسبي للدور '%(role)s' (كود %(code)s) غير مهيأ أو غير نشط في دليل الحسابات.") % {
                    'role': role_name,
                    'code': fallback_code
                }
            )
        return account

    @classmethod
    def calculate_engineering_scope_ceiling(
        cls,
        cert: ContractorProgressCertificate
    ) -> Tuple[Decimal, Decimal, bool, int]:
        """
        حساب سقف الأعمال المعتمدة هندسياً وميدانياً لنطاق عقد المقاولة والمستخلص بدقة:
        - يراعي العمارة/البلوك المخصص للعقد أو المستخلص (Subcontract Scope Isolation).
        - يمنع تسرب أو احتساب إنجاز عمارات أخرى لا تخص نطاق العقد.
        - يحسب نسبة الإنجاز الموزونة للأعمال المعتمدة استشارياً (PASSED_AND_VERIFIED).
        يرجع: (max_cumulative_ceiling, verified_scope_ratio, has_assigned_trades, max_stage_pct)
        """
        if not cert.contractor_id or not cert.project_id:
            return Decimal('0.00'), Decimal('1.00'), False, 0

        from real_estate.models import UnitSiteProgressRecord
        from real_estate.services.site_progress_service import ProjectProgressCalculationService
        from django.db.models import Max

        # تحديد نطاق العمارة المستهدفة بالعقد أو المستخلص (Subcontract Scope Isolation)
        if cert.contract and cert.contract.block_id:
            if cert.block_id and cert.block_id != cert.contract.block_id:
                raise ValidationError(
                    _("لا يمكن معالجة المستخلص: عمارة المستخلص (%(cert_b)s) تتعارض مع العمارة المحددة بنطاق العقد (%(cnt_b)s).") % {
                        'cert_b': cert.block_id,
                        'cnt_b': cert.contract.block_id
                    }
                )
            target_block_id = cert.contract.block_id
        else:
            target_block_id = cert.block_id

        assigned_trades = UnitSiteProgressRecord.objects.filter(
            contractor_id=cert.contractor_id,
            unit__project_id=cert.project_id,
            is_applicable=True
        )
        if target_block_id:
            assigned_trades = assigned_trades.filter(unit__block_id=target_block_id)

        if not assigned_trades.exists():
            return Decimal('0.00'), Decimal('1.00'), False, 0

        verified_trades = assigned_trades.filter(
            status=UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED,
            completion_percentage__gt=0
        )
        max_stage_pct = int(verified_trades.aggregate(m=Max('completion_percentage'))['m'] or 0)

        total_assigned_weight = Decimal('0.00')
        verified_weighted_progress = Decimal('0.00')
        for trade in assigned_trades:
            w = ProjectProgressCalculationService.STAGE_WEIGHTS.get(trade.trade_stage, Decimal('1.00'))
            total_assigned_weight += w
            if trade.status == UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED and trade.completion_percentage > 0:
                verified_weighted_progress += (Decimal(str(trade.completion_percentage)) / Decimal('100.00')) * w

        if total_assigned_weight > Decimal('0.00'):
            verified_scope_ratio = (verified_weighted_progress / total_assigned_weight)
        else:
            verified_scope_ratio = Decimal('0.00')

        contract_val = (
            cert.contract.revised_contract_value
            if (cert.contract and cert.contract.revised_contract_value > 0)
            else (cert.contract.initial_contract_value if cert.contract else cert.gross_certified_work)
        )
        max_cumulative_ceiling = (contract_val * verified_scope_ratio).quantize(Decimal('0.01'))

        return max_cumulative_ceiling, verified_scope_ratio, True, max_stage_pct
