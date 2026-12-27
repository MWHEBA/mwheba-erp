# -*- coding: utf-8 -*-
"""
Engineering Views Package - حزمة شاشات وعمليات الإدارة الهندسية وضبط الجودة
"""
from .milestone_alerts import (
    MilestoneAlertUpdateStatusAjaxView,
    MilestoneCollectionAlertsListView,
)
from .site_matrix import (
    ApiSiteProgressBatchSyncView,
    BulkUpdateFloorStageAjaxView,
    BulkUpdateRfiAjaxView,
    QuickUpdateStageAjaxView,
    SiteProjectReportView,
    StageRecordSpecPreviewAjaxView,
)
from .site_reports import (
    ExportSiteProgressExcelView,
    SiteDailyLogCreateView,
    SiteFloorInspectionPrintView,
    SiteReportsLandingView,
)
from .snags import (
    ApiSnagSyncView,
    SnagItemConvertBackchargeView,
    SnagItemCreateView,
    SnagItemListView,
    SnagItemResolveView,
)
from .variations import (
    VariationOrderApproveView,
    VariationOrderCreateView,
    VariationOrderDetailView,
    VariationOrderListView,
    VariationOrderRejectView,
    VariationOrderUpdateView,
)
from .wbs_and_evm import (
    ProjectEvmApiView,
    ProjectEvmDashboardView,
    ProjectWbsActivityDeleteAjaxView,
    ProjectWbsActivitySaveAjaxView,
    ProjectWbsSyncUnitProgressAjaxView,
    ProjectWbsTreeView,
)

__all__ = [
    # Variations
    'VariationOrderListView',
    'VariationOrderCreateView',
    'VariationOrderUpdateView',
    'VariationOrderDetailView',
    'VariationOrderApproveView',
    'VariationOrderRejectView',
    # Snags
    'SnagItemListView',
    'SnagItemCreateView',
    'SnagItemResolveView',
    'SnagItemConvertBackchargeView',
    'ApiSnagSyncView',
    # Site Matrix
    'SiteProjectReportView',
    'QuickUpdateStageAjaxView',
    'StageRecordSpecPreviewAjaxView',
    'BulkUpdateFloorStageAjaxView',
    'BulkUpdateRfiAjaxView',
    'ApiSiteProgressBatchSyncView',
    # Site Reports
    'SiteReportsLandingView',
    'SiteDailyLogCreateView',
    'SiteFloorInspectionPrintView',
    'ExportSiteProgressExcelView',
    # WBS & EVM
    'ProjectWbsTreeView',
    'ProjectWbsSyncUnitProgressAjaxView',
    'ProjectWbsActivitySaveAjaxView',
    'ProjectWbsActivityDeleteAjaxView',
    'ProjectEvmDashboardView',
    'ProjectEvmApiView',
    # Milestone Alerts
    'MilestoneCollectionAlertsListView',
    'MilestoneAlertUpdateStatusAjaxView',
]
