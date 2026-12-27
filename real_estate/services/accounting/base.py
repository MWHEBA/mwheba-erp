# -*- coding: utf-8 -*-
"""
Real Estate Accounting Base Mixin - الدوال الأساسية المشتركة لمحرك المحاسبة العقارية
"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from financial.models.chart_of_accounts import ChartOfAccounts
from financial.services.role_registry import AccountRoleRegistry


class RealEstateAccountingBaseMixin:
    """الأساس المشترك لحل الحسابات المحاسبية والتحقق من بصمة منع التكرار."""

    @classmethod
    def get_or_resolve_account(cls, role_name: str, fallback_code: str = "11110") -> ChartOfAccounts:
        """
        جلب الحساب المحاسبي عبر سجل الأدوار الموحد مع إنشاء الحساب الافتراضي إذا لم يكن موجوداً
        """
        account = AccountRoleRegistry.get_account(role_name)
        if not account:
            account = ChartOfAccounts.objects.filter(code=fallback_code).first()
        if not account or not account.is_active:
            raise ValidationError(
                _("الحساب المحاسبي للدور '%(role)s' غير مهيأ أو غير نشط في دليل الحسابات.") % {'role': role_name}
            )
        return account

    @classmethod
    def _verify_idempotency_fingerprint(
        cls,
        payment,
        settlement_id: int,
        requested_amount: Decimal,
        payout_currency,
        method: str,
        payment_account,
        cheque_data: dict = None
    ) -> bool:
        """مطابقة البصمة الشاملة للمعلمات المالية والتشغيلية لمنع التكرار"""
        if payment.settlement_id != settlement_id:
            return False
        if payment.amount != requested_amount:
            return False
        if payment.payout_currency_id != payout_currency.id:
            return False
        if payment.method != method:
            return False
        if payment_account and payment.payment_account_id != payment_account.id:
            return False
        from real_estate.models.refund import RefundDisbursementPayment
        if method == RefundDisbursementPayment.DisbursementMethod.CHEQUE and cheque_data:
            req_chq_num = (cheque_data.get('cheque_number') or '').strip()
            if payment.cheque and payment.cheque.cheque_number != req_chq_num:
                return False
        return True
