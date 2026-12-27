# -*- coding: utf-8 -*-
"""
Contractor Progress Service Facade (Track 1 & Wave 2 - Phase 6)
واجهة التوافق العكسي لمحرك مستخلصات مقاولي الباطن والاعتمادات المؤسسية.
تم تقسيم التنفيذ إلى حزمة real_estate.services.contractor مع إبقاء نفس التوقيعات والسلوك 100%.
"""
from real_estate.services.contractor import (
    ContractorBackchargeMixin,
    ContractorCertificateWorkflowMixin,
    ContractorRetentionAndSettlementMixin,
    FinalSettlementComplianceError,
    MissingApprovalRuleError,
    MutationTamperError,
    SequentialOrderError,
)


class ContractorProgressService(
    ContractorCertificateWorkflowMixin,
    ContractorRetentionAndSettlementMixin,
    ContractorBackchargeMixin,
):
    """محرك خدمة مستخلصات مقاولي الباطن والاعتمادات المؤسسية (Facade)"""


__all__ = [
    'ContractorProgressService',
    'MissingApprovalRuleError',
    'MutationTamperError',
    'SequentialOrderError',
    'FinalSettlementComplianceError',
]
