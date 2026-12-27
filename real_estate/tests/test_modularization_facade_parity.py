# -*- coding: utf-8 -*-
"""
Permanent Facade Parity Tests (Point 4 — Real Estate Modularization)
Pure unit tests (no database access required) verifying 100% backward compatibility
and explicit Mixin inheritance across the 3 refactored Facade modules.
"""
from django.core.exceptions import ValidationError
from django.views import View

from real_estate.services import accounting_service, contractor_service
from real_estate.services.accounting import (
    BookingAccountingMixin,
    ContractInstallmentAccountingMixin,
    RealEstateAccountingBaseMixin,
    RefundAccountingMixin,
    ResaleAndInfraAccountingMixin,
    RevenueAndCostingAccountingMixin,
)
from real_estate.services.accounting_service import RealEstateAccountingService
from real_estate.services.contractor import (
    ContractorBackchargeMixin,
    ContractorBaseMixin,
    ContractorCertificatePostingMixin,
    ContractorCertificateWorkflowMixin,
    ContractorRetentionAndSettlementMixin,
)
from real_estate.services.contractor_service import (
    ContractorProgressService,
    FinalSettlementComplianceError,
    MissingApprovalRuleError,
    MutationTamperError,
    SequentialOrderError,
)
from real_estate.views import engineering_views


def test_engineering_views_facade_parity():
    expected_views = {
        'VariationOrderListView',
        'VariationOrderCreateView',
        'VariationOrderUpdateView',
        'VariationOrderDetailView',
        'VariationOrderApproveView',
        'VariationOrderRejectView',
        'SnagItemListView',
        'SnagItemCreateView',
        'SnagItemResolveView',
        'SnagItemConvertBackchargeView',
        'ApiSnagSyncView',
        'SiteProjectReportView',
        'QuickUpdateStageAjaxView',
        'StageRecordSpecPreviewAjaxView',
        'BulkUpdateFloorStageAjaxView',
        'BulkUpdateRfiAjaxView',
        'ApiSiteProgressBatchSyncView',
        'SiteReportsLandingView',
        'SiteDailyLogCreateView',
        'SiteFloorInspectionPrintView',
        'ExportSiteProgressExcelView',
        'ProjectWbsTreeView',
        'ProjectWbsSyncUnitProgressAjaxView',
        'ProjectWbsActivitySaveAjaxView',
        'ProjectWbsActivityDeleteAjaxView',
        'ProjectEvmDashboardView',
        'ProjectEvmApiView',
        'MilestoneCollectionAlertsListView',
        'MilestoneAlertUpdateStatusAjaxView',
    }
    assert len(expected_views) == 29
    assert set(engineering_views.__all__) == expected_views
    for name in expected_views:
        view_cls = getattr(engineering_views, name)
        assert issubclass(view_cls, View), f"{name} is not a Django View subclass"


def test_contractor_service_facade_and_mixin_parity():
    expected_exceptions = [
        MissingApprovalRuleError,
        MutationTamperError,
        SequentialOrderError,
        FinalSettlementComplianceError,
    ]
    for exc in expected_exceptions:
        assert issubclass(exc, ValidationError)
        assert hasattr(contractor_service, exc.__name__)

    expected_methods = [
        'get_or_resolve_account',
        'calculate_engineering_scope_ceiling',
        'submit_certificate_for_approval',
        'verify_and_post_certificate',
        '_post_legacy_certificate',
        '_post_track1_contract_certificate',
        'reverse_certificate',
        'reverse_posted_certificate_storno',
        'release_retention',
        'release_retention_guarantee',
        'settle_installment_with_cheque',
        'absorb_pending_backcharges',
        'liquidate_backcharge_against_retention',
    ]
    for name in expected_methods:
        method = getattr(ContractorProgressService, name)
        assert callable(method), f"ContractorProgressService.{name} is not callable"

    # التحقق الصريح من سلسلة وراثة الـ Mixins
    assert issubclass(ContractorCertificatePostingMixin, ContractorBaseMixin)
    assert issubclass(ContractorCertificateWorkflowMixin, ContractorCertificatePostingMixin)
    assert issubclass(ContractorCertificateWorkflowMixin, ContractorBaseMixin)
    assert issubclass(ContractorRetentionAndSettlementMixin, ContractorBaseMixin)
    assert issubclass(ContractorBackchargeMixin, ContractorBaseMixin)
    assert ContractorProgressService.reverse_posted_certificate_storno.__func__ is ContractorProgressService.reverse_certificate.__func__


def test_accounting_service_facade_and_mixin_parity():
    expected_methods = [
        'get_or_resolve_account',
        '_verify_idempotency_fingerprint',
        'post_booking_holding_fee',
        'post_booking_conversion',
        'post_booking_forfeiture',
        'post_booking_refund',
        'disburse_refund',
        'post_resale_contingent_refund_disbursement',
        'post_direct_contract_down_payment',
        'post_contract_execution_cheques',
        'post_direct_cash_installment',
        'post_cheque_replacement_cash',
        'post_revenue_recognition',
        'post_contract_cancellation',
        'post_revenue_reversal',
        'post_handover_interim_cogs',
        'post_project_cost_true_up',
        'post_unit_swap_administrative_fee',
        'post_contract_assignment_subledger_transfer',
        'post_contract_assignment_administrative_fee',
        'post_infrastructure_cost_apportionment',
    ]
    assert len(expected_methods) == 21
    assert 'RealEstateAccountingService' in accounting_service.__all__
    for name in expected_methods:
        method = getattr(RealEstateAccountingService, name)
        assert callable(method), f"RealEstateAccountingService.{name} is not callable"

    # التحقق الصريح من وراثة كل Domain Mixin من BaseMixin
    domain_mixins = [
        BookingAccountingMixin,
        RefundAccountingMixin,
        ContractInstallmentAccountingMixin,
        RevenueAndCostingAccountingMixin,
        ResaleAndInfraAccountingMixin,
    ]
    for mixin in domain_mixins:
        assert issubclass(mixin, RealEstateAccountingBaseMixin), (
            f"{mixin.__name__} must inherit from RealEstateAccountingBaseMixin"
        )
