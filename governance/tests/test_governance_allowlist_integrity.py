# -*- coding: utf-8 -*-
"""
Governance Allowlist & Real Estate Role Registry Integrity Tests
"""
from financial.services.role_registry import AccountRoleNames, LEGACY_ROLE_FALLBACKS
from governance.apps import check_governance_allowlist_integrity
from governance.services.accounting_gateway import AccountingGateway
from governance.services.source_linkage_service import SourceLinkageService


def test_allowlist_models_all_resolve_in_django():
    assert SourceLinkageService.validate_allowlist_models() == []


def test_accounting_gateway_matches_source_linkage_ssot():
    expected = SourceLinkageService.ALLOWED_SOURCES | SourceLinkageService.VIRTUAL_SOURCES
    assert AccountingGateway.ALLOWED_SOURCES == expected


def test_allowed_and_virtual_sources_are_disjoint():
    assert (SourceLinkageService.ALLOWED_SOURCES & SourceLinkageService.VIRTUAL_SOURCES) == frozenset()


def test_phantom_real_estate_models_removed_and_finishing_models_present():
    phantom_models = {
        'real_estate.InstallmentPaymentTransaction',
        'real_estate.AdvancePaymentGuaranteeBond',
        'real_estate.ContractorJudicialGarnishment',
        'real_estate.ContractorBankAssignment',
        'real_estate.ContractorBackToBackSupplyOrder',
    }
    for model_key in phantom_models:
        assert model_key not in SourceLinkageService.ALLOWED_SOURCES
        assert model_key not in AccountingGateway.ALLOWED_SOURCES

    for finishing_model in ('real_estate.UnitFinishingOrder', 'real_estate.FinishingAdvanceDeposit'):
        assert finishing_model in SourceLinkageService.ALLOWED_SOURCES
        assert finishing_model in AccountingGateway.ALLOWED_SOURCES


def test_virtual_sources_pass_validate_linkage():
    assert SourceLinkageService.validate_linkage('financial', 'ManualJournalEntry', 1) is True
    assert SourceLinkageService.validate_linkage('hr', 'PayrollRun', 10) is True
    assert SourceLinkageService.validate_linkage('hr', 'PayrollRun', 0) is False


def test_governance_django_system_check_passes():
    assert check_governance_allowlist_integrity(None) == []


def test_real_estate_role_registry_has_no_fallback_code_collisions():
    seen_codes = {}
    for role in AccountRoleNames:
        if not role.name.startswith('REAL_ESTATE_'):
            continue
        code = LEGACY_ROLE_FALLBACKS.get(role.value)
        assert code is not None, f"Missing fallback code for {role.name}"
        assert code not in seen_codes, (
            f"Account code collision in REAL_ESTATE roles: {role.name} and {seen_codes[code]} both map to {code}"
        )
        seen_codes[code] = role.name
