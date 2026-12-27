# -*- coding: utf-8 -*-
"""
RealEstateAccountingService Facade - محرك المعالجة المحاسبية العقارية المتوافق مع معيار IFRS 15
(Wave 1 Phase 3 - Day-1 Event Accounting Engine)
تم تقسيم التنفيذ إلى حزمة real_estate.services.accounting مع إبقاء نفس التوقيعات والسلوك 100%.
"""
from real_estate.services.accounting import (
    BookingAccountingMixin,
    ContractInstallmentAccountingMixin,
    RefundAccountingMixin,
    ResaleAndInfraAccountingMixin,
    RevenueAndCostingAccountingMixin,
)


class RealEstateAccountingService(
    BookingAccountingMixin,
    RefundAccountingMixin,
    ContractInstallmentAccountingMixin,
    RevenueAndCostingAccountingMixin,
    ResaleAndInfraAccountingMixin,
):
    """
    الخدمة المركزية لإصدار قيود اليومية للقطاع العقاري وفق معيار IFRS 15 (Facade).
    تمرر جميع المعاملات حصراً عبر AccountingGateway وتضمن حماية Idempotency وبصمة البيانات المالية.
    """


__all__ = [
    'RealEstateAccountingService',
]
