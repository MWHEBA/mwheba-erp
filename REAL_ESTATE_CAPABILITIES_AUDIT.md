# جرد وتقييم إمكانيات العقارات في MWHEBA ERP

> **تاريخ المراجعة:** 2026-12-27  
> **نطاق الفحص:** موديول `real_estate/` بالكامل، وجميع نقاط التكامل المباشرة وغير المباشرة المرتبطة به في `core/` و`financial/` و`governance/` و`sale/` و`cheques/` و`customer/` و`product/` و`supplier/` و`work_order/` و`corporate_erp/` و`templates/`.  
> **طبيعة التقرير:** جرد فعلي من الكود المصدر (Source Code) فقط، دون افتراضات أو مبالغة، مع توضيح الفارق بين ما يملك واجهات مستخدم فعلية وما هو نماذج/خدمات/Admin فقط.

---

## 1. ملخص الأرقام الفعلية لموديول `real_estate`

| البند | العدد الفعلي | المسار |
|---|---:|---|
| ملفات الموديلات (Model files) | 19 | `real_estate/models/` (بخلاف `__init__.py`) |
| إجمالي الموديلات المصدّرة (Exported models) | 120 | `real_estate/models/__init__.py` |
| ملفات الخدمات (Service files) | 46 | `real_estate/services/` (شاملة حزمتي `accounting/` [6 ملفات + Facade] و`contractor/` [6 ملفات + Facade]) |
| ملفات العروض (View modules) | 24 | `real_estate/views/` (شاملة `assignment_views.py` و`infrastructure_views.py` وحزمة `engineering/` [6 وحدات + Facade]) |
| مسارات الويب والـ API (`urlpatterns`) | 159 | `real_estate/urls.py` (تحت البادئة `/real-estate/`) |
| قوالب الواجهة (HTML Templates) | 112 | `templates/real_estate/` (شاملة الصفحات والـ modals والـ partials والطباعة والتقارير) |
| ملفات الاختبارات (Test files) | 74 | `real_estate/tests/test_*.py` + `2` بوابات حوكمة في `governance/tests/` |
| ملفات الترحيل (Migrations) | 34 | `real_estate/migrations/` |
| أوامر الإدارة (Management commands) | 4 | `real_estate/management/commands/` |
| تسجيلات لوحة الإدارة (Django Admin) | 62 | `real_estate/admin.py` (737 سطر) |
| إجمالي أسطر Python (باستثناء migrations) | 71,128 | `real_estate/` |
| الأدوار المحاسبية العقارية والتشطيبية (Account Roles) | 23 | `financial/services/role_registry.py` (18 `REAL_ESTATE_*` أساسية + 5 `REAL_ESTATE_FINISHING_*`) |
| المصادر العقارية المسجلة في حوكمة القيود | 24 | `governance/services/source_linkage_service.py` (`ALLOWED_SOURCES`) |
| أنواع المستندات والتسلسلات العقارية | 11 | `core/enums/document_types.py` |
| ملفات `static/` مخصصة للعقارات | 0 | JS/CSS مضمّنة داخل قوالب `templates/real_estate/` |

**توزيع الموديول في الروت:**
- مفعّل/معطّل ديناميكياً عبر `SystemModule` بكود `real_estate` ومحمي بـ `ModuleAccessMiddleware` في `core/middleware/module_control.py` (سياسة Fail-Closed لصفحات `/real-estate/` و`/real-estate/api/` و`/api/real-estate/`).
- مسجّل في `corporate_erp/urls.py` تحت المسار `/real-estate/`.
- مسجّل في `corporate_erp/settings.py` (`INSTALLED_APPS` + جدولة Celery Beat).

---

## 2. جرد الإمكانيات التفصيلي حسب المجال

### 2.1 المشروعات والهيكل المعماري والوحدات والتسوية الختامية
- **الموديلات:** `RealEstateProject`, `PropertyBlock`, `PropertyFloor`, `PropertyUnit` (`project.py`, `topology.py`, `unit.py`).
- **الخدمات:**
  - `ProjectArchivingService` (`archiving_service.py`).
  - `BlueprintMediaService` (`blueprint_service.py` — توليد صور مصغرة WebP للمخططات).
  - `ProrataLandShareService` (`prorata_land_share_service.py` — توزيع حصة الأرض على الوحدات).
  - `ProjectCostTrueUpService` (`true_up_service.py` — التسوية الختامية لتكلفة المشروع).
- **الواجهات والمسارات:**
  - لوحة المؤشرات العقارية (`RealEstateDashboardView` — `/real-estate/`): إجماليات المشروعات والوحدات (متاح/محجوز/متعاقد) وقيمة المحفظة والمقدمات والحجوزات النشطة.
  - CRUD للمشروعات (`/projects/`, `/projects/create/`, `/projects/<pk>/`, `/projects/<pk>/edit/`).
  - التسوية الختامية لتكلفة المشروع داخل `project_detail.html`: معاينة (`/projects/<pk>/cost-true-up/preview/`) وتنفيذ (`/projects/<pk>/cost-true-up/execute/`).
  - CRUD للوحدات (`/units/`, `/units/create/`, `/units/<pk>/`, `/units/<pk>/edit/`).
  - **المصفوفة المعمارية التفاعلية** (`/projects/<project_id>/matrix/` — `matrix_views.py`): عرض الأدوار والوحدات كشبكة بصرية مع عرض سريع للتفاصيل (`unit_quick_view_modal.html`) وربط مباشر بالحجز والإلغاء والاسترداد عبر AJAX.

### 2.2 التسعير الآلي والحجوزات ومكافحة التزامن
- **الموديلات:** `UnitPricingMatrixConfig`, `UnitBooking`, `BookingCancellationSettlement`, `RefundDisbursementPayment` (`pricing.py`, `booking.py`, `refund.py`).
- **الخدمات:**
  - `BulkPricingGeneratorService` (`pricing_service.py`): تسعير جماعي للوحدات بمعاملات الأدوار والواجهات والتشطيب مع معاينة قبل التطبيق (`dry-run`).
  - `UnitBookingService` (`booking_service.py` — 1,264 سطر): حجز محمي بأقفال تزامن (`ConcurrencyBookingConflictError`)، دعم تعدد العملات وسعر الصرف، جمع جدية الحجز، تحويل الحجز إلى عقد، الإلغاء، تسوية الإلغاء وصرف الاسترداد.
  - `UnitBookingSweepService` (`booking_sweep_service.py`): كنس الحجوزات المنتهية مهلتها تلقائياً وإعادة طرح الوحدات للبيع (`AVAILABLE`).
- **الواجهات والمسارات:**
  - محرك مصفوفة التسعير (`/projects/<project_id>/pricing/` + API للمعاينة والتطبيق).
  - قائمة وتفاصيل الحجوزات (`/bookings/`, `/bookings/<pk>/`)، شاشة استرداد/استعادة الحجوزات (`/bookings/recovery/`).
  - طباعة استمارة الحجز (`/bookings/<pk>/print/`).
  - **تحقق عام برمز UUID** (`/verify-booking/<uuid:token>/` — `BookingPublicVerificationView`).
  - APIs للحجز والإلغاء والاسترداد: `/api/units/<unit_id>/`, `/api/units/<unit_id>/book/`, `/api/bookings/<booking_id>/cancel/`, `/api/bookings/<booking_id>/refund/`.
- **أوامر إدارة:** `apply_unit_pricing_matrix` و`sweep_expired_unit_bookings`.

### 2.3 عقود البيع والملكية والتنازلات والاستبدال وفروق المساحة وإعادة الطرح
- **الموديلات:** `PropertyContract`, `ContractCoOwner`, `ContractPaymentReceipt`, `MilestoneInstallmentLink`, `MilestoneCollectionAlert`, `UnitSwapRecord`, `ContractAssignmentEndorsement`, `AsBuiltSurveyAdjustment`, `ResaleContingentRefund`.
- **الخدمات:**
  - `PropertyContractService` (`contract_service.py`): دورة حياة عقد البيع والإنهاء/الفسخ.
  - `ContractAssignmentService` (`assignment_service.py`): التنازل ونقل الملكية مع نقل الحساب الفرعي (subledger).
  - `UnitSwapService` (`swap_service.py`): استبدال وترقية وحدة بأخرى مع تسوية الفروق.
  - `SurveyVarianceService` (`survey_variance_service.py`): تسوية فروق المساحة بعد الرفع المساحي الفعلي (As-Built).
  - `ResaleContingentRefundService` (`resale_refund_service.py`): تسوية مستحقات الإلغاء المشروطة بإعادة بيع الوحدة.
  - `ContractDebtClearanceService` (`clearance_service.py`): فحص براءة الذمة وإصدار شهادة خلو طرف.
- **الواجهات والمسارات:**
  - قائمة وإنشاء وتفاصيل العقود (`/contracts/`, `/contracts/create/`, `/contracts/<pk>/`).
  - فسخ العقد (`/contracts/<pk>/terminate/`)، تسوية فروق المساحة (`/contracts/<pk>/survey-adjustment/`).
  - مطبوعات العقد: طباعة العقد الرسمي (`/print/`)، كشف حساب العقد (`/statement/print/`)، شهادة براءة الذمة (`/clearance/print/`).
  - **التنازل عن العقود ونقل الملكية** (`assignment_views.py`): `/assignments/`, `/assignments/create/`, `/assignments/<pk>/`, `/assignments/<pk>/approve/`, `/assignments/<pk>/execute/`, `/assignments/<pk>/print/` (مع حارس `APPROVED` واختيار حساب التحصيل).
  - الاستبدال (`/swaps/`, `/swaps/create/`, `/swaps/<pk>/`, `/swaps/<pk>/execute/`, `/swaps/<pk>/print/`).
  - تسويات مستحقات إعادة الطرح (`ResaleContingentRefund`) لها مسارات نشطة ضمن `real_estate/urls.py`.

### 2.4 الوسطاء والعمولات العقارية
- **الموديلات:** `RealEstateBroker`, `BrokerCommission`, `BrokerAttributionAudit` (`broker.py`).
- **الخدمات:** `BrokerCommissionService` (`broker_service.py`): حساب وتقييم وصرف العمولات وتتبع مصدر البيع (Attribution Audit) ودور استرداد العمولة (`REAL_ESTATE_BROKER_CLAWBACK_ASSET`).
- **الواجهات والمسارات:**
  - CRUD للوسطاء (`/brokers/`, `/brokers/create/`, `/brokers/<pk>/`, `/brokers/<pk>/edit/`).
  - العمولات: القائمة (`/commissions/`)، التقييم (`/commissions/<pk>/evaluate/`)، الصرف (`/commissions/<pk>/payout/`).
  - ربط وسيط بعقد (`/contracts/<contract_id>/assign-broker/`).

### 2.5 مقاولي الباطن والمقايسات والمستخلصات
- **الموديلات (27 موديلاً في `contractor.py`):**
  - *مستخدمة مباشرة في الواجهات (12 موديلاً):* `ContractorContract`, `SectionalHandoverRecord`, `ContractorContractItem`, `ContractVariationOrder`, `ContractorDefaultNotice`, `ContractorProgressCertificate`, `ContractorCertificateItem`, `ContractorScaffoldingLog`, `DewateringPumpingLog`, `JointTerminationSurveyProtocol`, `ConcreteBatchDelivery`, `CertificatePaymentInstallmentSchedule`.
  - *موجودة كموديلات/خدمات/Admin دون شاشات CRUD أمامية مباشرة (15 موديلاً):* `ProjectMasterBOQItem`, `ContractVariationOrderItem`, `EquipmentHoistingLog`, `SiteDebrisClearanceLog`, `ContractorMaterialOnSite`, `ContractorMOSCustodyReceipt`, `ContractorBackcharge`, `ConcreteBatchReconciliation`, `ContractorMaterialDeduction`, `RebarConsumptionLog`, `ContractorSupplierLienAssignment`, `ThirdPartyLabTestLog`, `ContractorSuspensionClaim`, `RockExcavationSurveyLog`, `HydrostaticTestFailureLog`.
- **الخدمات:**
  - `ContractorContractService` (`contractor_contract_service.py` — 725 سطر): إنشاء وتفعيل عقود المقاولين، صرف الدفعة المقدمة، أوامر التغيير، الإنهاء المشترك، إفراج محجوز الضمان.
  - `ContractorProgressService` — تم تفكيكها إلى حزمة `real_estate/services/contractor/` (`exceptions.py` + 5 Mixins: `base`, `certificate_posting`, `certificate_workflow`, `retention_and_settlement`, `backcharges`) مع Facade في `contractor_service.py` للحفاظ على التوافق العكسي الكامل: المستخلصات التراكمية المتتابعة (`SequentialOrderError`)، الحماية من التلاعب (`MutationTamperError`)، الترحيل المحاسبي (`post-gl`)، العكس العكسي (Storno)، الاستيراد من Excel، مطابقة الخرسانة الجاهزة، جدولة دفعات الشيكات للمستخلصات.
- **الواجهات والمسارات:**
  - عقود المقاولين (`/contractors/contracts/` + إنشاء/تعديل/تفاصيل/تفعيل/دفعة مقدمة/أمر تغيير/إنهاء/إفراج محجوز/API بنود العقد).
  - مستخلصات المقاولين (`/contractors/certificates/` + إنشاء/تعديل/تفاصيل/إرسال/ترحيل GL/عكس Storno/استيراد Excel/طباعة/تسوية قسط شيك).
  - توريدات ومطابقة الخرسانة (`/contractors/concrete-batches/`, `/contractors/certificates/<id>/concrete-reconciliation/`).

### 2.6 التنفيذ الميداني والهندسة (WBS / Site Matrix / EVM / Snags)
- **الموديلات:** `ClientVariationOrder`, `UnitSnagItem`, `ProjectActivity`, `SiteDailyLog`, `UnitSiteProgressRecord`, `SiteProgressAuditLog` (`engineering.py`).
- **الخدمات:**
  - `WbsTreeGovernanceService` و`UnitToWbsBridgeService` (`wbs_service.py`).
  - `SiteProgressInitializationService`, `SiteProgressExecutionService`, `ProjectProgressCalculationService`, `StageRecordSpecPreviewService` (`site_progress_service.py` — مصفوفة تنفيذ 32 بند/حرفة).
  - `EarnedValueManagementService` (`evm_service.py` — مؤشرات القيمة المكتسبة EVM).
  - `MilestoneCollectionBridgeService` (`milestone_service.py` — ربط الإنجاز الميداني بتنبيهات تحصيل الأقساط).
  - `VariationOrderService` (`variation_service.py`).
  - `OfflineSnaggingSyncService` (`snagging_service.py` — مزامنة ملاحظات الفحص غير المتصلة).
- **الواجهات والمسارات:** تم تفكيك `engineering_views.py` إلى حزمة `real_estate/views/engineering/` (6 وحدات: `variations`, `snags`, `site_matrix`, `site_reports`, `wbs_and_evm`, `milestone_alerts`) مع Facade في `engineering_views.py`:
  - أوامر التعديلات للعملاء (`/engineering/variations/` + موافقة/رفض).
  - بنود الفحص والملاحظات (`/engineering/snags/` + معالجة + تحويل إلى خصم مقاول Backcharge + API مزامنة).
  - بوابة تقارير الموقع (`/site-reports/`), مصفوفة الموقع (`/projects/<id>/site-matrix/` و`site-report/` + تصدير Excel), شجرة WBS (`/projects/<id>/wbs/` + CRUD AJAX ومزامنة تقدم الوحدات), لوحة EVM (`/projects/<id>/evm/` + API).
  - اليومية الميدانية (`/projects/<id>/site-log/create/`), دوسيه فحص الدور (`/floors/<id>/site-dossier/`).
  - APIs لتحديث المراحل السريع والجماعي وRFI ومزامنة الدفعات.
  - تنبيهات تحصيل المراحل الإنشائية (`/milestones/alerts/` + تحديث الحالة).
- **أمر إدارة:** `init_site_stages`.

### 2.7 التشطيبات والباقات (Finishing & Specs)
- **الخدمات:**
  - `FinishingPricingService`, `FinishingWorkflowEngine`, `FinishingBulkPricingSyncService`, `FinishingPreContractBookingStudyService` (`finishing_service.py`).
  - `FinishingHoldPointEngine`, `FinishingInspectionService` (`finishing_inspection_service.py`).
  - `FinishingEscrowAccountSyncService`, `FinishingFinancialService`, `FinishingSubcontractorPenaltyNettingService`, `FinishingCancellationService`, `FinishingAsBuiltTrueUpService`, `FinishingStoreRequisitionService`, `FinishingMaterialReturnService` (`finishing_financial_service.py`) — خاضعة بالكامل لكل من `AccountingGateway` و`role_registry` (الأدوار الخمسة `REAL_ESTATE_FINISHING_*`) و`MovementService` (`out` / `return_in`) في موديول `product`.
- **الواجهات والمسارات:**
  - قائمة أوامر التشطيب (`/finishing/orders/`), إنشاء، كانبان (`/kanban/`), تفاصيل، معالج متعدد الخطوات (`/wizard/`), طباعة (`/print/`), كتالوج التشطيب (`/finishing/catalog/`).
  - APIs تشغيلية: انتقال المرحلة (`/transition/`)، اختبار الضغط الهيدروستاتيكي (`/hydrostatic-test/`)، إضافة/حذف بنود (`/items/add/`, `/items/<item_id>/delete/`)، توليد أقساط التشطيب (`/generate-installments/`).
  - APIs مالية داخل `#finance-pane` في `finishing_order_detail.html`: قيد الاستحقاق IFRS 15 (`/post-accrual/`)، الدفعة المقدمة (`/record-deposit/`)، تسوية As-Built (`/reconcile-as-built/`)، تسوية الإلغاء بحارس منع التكرار (`/cancel-settlement/`).
  - جميع الـ AJAX endpoints في `finishing_views.py` محمية بصلاحيات `SmartPermissionRequiredMixin` (RBAC).
  - ربط أوامر الشغل الميدانية مع موديول أوامر الشغل العام عبر `enterprise_work_order` (`work_order.WorkOrder`).
- **نطاق النماذج الفرعية:**
  - `real_estate/models/finishing.py` يحتوي على **59 موديلاً** (1,678 سطر / ~136 KB).
  - **13 موديلاً** مستخدمة مباشرة في الواجهات الأمامية، بينما **46 موديلاً** فنياً وفحصياً (مثل فحوصات رطوبة المحارة، النمل الأبيض، ميل البلكونة، باركود السيراميك، استمرارية الفايبر، عزل الأسطح، ضغط النيتروجين للتكييف، مقاومة التأريض، كلورة المياه، إلخ) مسجلة في **Django Admin والخدمات** فقط بدون شاشات CRUD أمامية مخصصة.

### 2.8 التسليم والضمان والمرافق والشؤون القانونية والشراكات والبنية التحتية المشتركة
- **التسليم والضمان:**
  - الموديلات: `PropertyHandoverReceipt` (`handover.py`), `WarrantyTicket` (`warranty.py`).
  - الخدمات: `HandoverExecutionService` (`handover_service.py` — يشمل التسليم الفعلي والحكمي/الاعتباري وإثبات الإيراد)، `WarrantyDefectService` (`warranty_service.py` — إسناد وحل وخصم من محجوز ضمان المقاول).
  - الواجهات: `/handovers/` (CRUD + تنفيذ + طباعة)، `/warranties/` (CRUD + إسناد + حل + خصم محجوز ضمان).
- **صندوق الصيانة وإدارة المرافق:**
  - الموديلات: `BuildingFacilitySubledger`, `MaintenanceFundOperation`, `SupplementalLevyApportionment` (`facility.py`).
  - الخدمة: `BuildingFacilityService` (`facility_service.py`).
  - الواجهات: `/facilities/operations/` + إيداع + عائد استثماري + مصروف صيانة.
- **الإنذارات القانونية والتصعيد الآلي:**
  - الموديل: `LegalNotice` (`legal.py`).
  - الخدمة: `LegalEscalationPipeline` (`legal_escalation_service.py` — يبني حمولة Meta WhatsApp عبر `MetaWhatsAppPayloadBuilder` ويرسلها فعلياً عبر `core.services.whatsapp_service.WhatsAppService.send_template_message` مع fallback تلقائي لـ SMS عند أخطاء Meta مثل `131026` و`131047`).
  - الواجهات: `/legal/notices/` (قائمة + إنشاء + تنفيذ إجراء).
- **شراكات ملاك الأراضي (Joint Ventures):**
  - الموديلات: `LandownerPartnership`, `LandownerUnitAllocation`, `LandownerRevenueShareAccrual` (`partnership.py`).
  - الخدمة: `LandownerPartnershipService` (`landowner_service.py`).
  - الواجهات: `/partnerships/` (قائمة + إنشاء + تفاصيل + تخصيص وحدة + تفعيل).
- **البنية التحتية المشتركة وتوزيع التكاليف:**
  - الموديلات: `SharedInfrastructureAsset`, `SharedInfrastructureApportionment`, `InfrastructureApportionmentLine` (`infrastructure.py`).
  - الخدمة: `InfrastructureApportionmentService` (`infrastructure_service.py`).
  - **الواجهات والمسارات (`infrastructure_views.py`):** `/infrastructure/`, `/infrastructure/assets/create/`, `/infrastructure/apportionments/create/`, `/infrastructure/apportionments/<pk>/`, `/infrastructure/apportionments/<pk>/post/`.

### 2.9 المحاسبة العقارية والتقارير والطباعة
- **المحرك المحاسبي المركزي:** `RealEstateAccountingService` — تم تفكيكها إلى حزمة `real_estate/services/accounting/` (6 Mixins: `base`, `booking_accounting`, `refund_accounting`, `contract_installment_accounting`, `revenue_and_costing_accounting`, `resale_and_infra_accounting`) مع Facade في `accounting_service.py` للحفاظ على التوافق العكسي الكامل.
- **التقارير والتحليلات** (`reporting_service.py` — 966 سطر، `report_views.py`):
  - تقرير الحساب الفرعي المزدوج (`/reports/dual-subledger/`).
  - تقرير التدفقات النقدية والسيولة (`/reports/cash-flow/`).
  - تقرير الأعمال تحت التنفيذ والإيرادات WIP (`/reports/wip-revenue/`).
  - تقرير عمولات الوسطاء (`/reports/broker-commissions/`).
  - **الملخص البيعي للأبراج (Tower Sales Brief):** عرض (`/reports/tower-sales-brief/`) + طباعة (`/print/`) + تصدير (`/export/`).

### 2.10 الأتمتة الخلفية (Celery Beat) وأوامر الإدارة
- **إعدادات الجدولة (SSOT):** `corporate_erp/settings.py` هو مصدر الحقيقة الوحيد لـ `CELERY_BROKER_URL` و`CELERY_RESULT_BACKEND` و`CELERY_TASK_ALWAYS_EAGER` و`CELERY_TASK_ROUTES` و`CELERY_BEAT_SCHEDULE`، مع تحذير نشر (`governance.W001`) في `manage.py check --deploy`.
- **المهام المجدولة:**
  - `real_estate.tasks.sweep_expired_unit_bookings_task` — يومياً.
  - `real_estate.tasks.dispatch_installment_escalation_radar_task` — يومياً.
  - كل مهمة محمية بحارس `_is_real_estate_module_enabled()` لتخطي التنفيذ إذا كان موديول العقارات معطلاً.
- **أوامر الإدارة (`real_estate/management/commands/`):**
  - `apply_unit_pricing_matrix` — تطبيق مصفوفة التسعير الآلي (`--project-code`, `--block-code`, `--dry-run`).
  - `init_site_stages` — تهيئة مراحل الفحص الميداني (`--project-code`, `--all`).
  - `run_real_estate_escalation_radar` — تشغيل رادار تنبيهات الأقساط والتصعيد القانوني يدوياً.
  - `sweep_expired_unit_bookings` — كنس الحجوزات المنتهية يدوياً.

---

## 3. التكاملات مع باقي موديولات MWHEBA ERP (من قريب ومن بعيد)

| الموديول | نوع التكامل الفعلي | الملفات |
|---|---|---|
| `financial` | **23 دور محاسبي**: 18 دور أساسي (`REAL_ESTATE_BOOKING_ADVANCE`, `REAL_ESTATE_CONTRACT_LIABILITY`, `REAL_ESTATE_REVENUE`, `REAL_ESTATE_FORFEITED_INCOME`, `REAL_ESTATE_FORFEITED_BALANCES`, `REAL_ESTATE_BROKER_CLAWBACK_ASSET`, `REAL_ESTATE_BROKER_COMMISSION_EXPENSE`, `REAL_ESTATE_BROKER_PAYABLE`, `REAL_ESTATE_WIP_CONSTRUCTION`, `REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE`, `REAL_ESTATE_CONTRACTOR_ADVANCE`, `REAL_ESTATE_LANDOWNER_PAYABLE`, `REAL_ESTATE_LAND_COST`, `REAL_ESTATE_RESTRICTED_CASH`, `REAL_ESTATE_MAINTENANCE_ESCROW_LIABILITY`, `REAL_ESTATE_MAINTENANCE_LEVY_RECEIVABLE`, `REAL_ESTATE_TRANSFER_FEE_INCOME`, `REAL_ESTATE_INFRASTRUCTURE_ASSET`) + **5 أدوار تشطيبات** (`REAL_ESTATE_FINISHING_ADVANCE_LIABILITY`, `REAL_ESTATE_FINISHING_ESCROW_BANK`, `REAL_ESTATE_FINISHING_RECEIVABLE`, `REAL_ESTATE_FINISHING_REVENUE`, `REAL_ESTATE_FINISHING_TABLE_TAX_PAYABLE`) + تهيئة شجرة الحسابات + موافقات `enterpriseapprovalrequest` | `financial/services/role_registry.py`, `financial/management/commands/setup_accounting_system.py`, `financial/models/approval.py`, `financial/services/partner_advance_service.py` |
| `governance` | تسجيل **24 مصدر عقاري** في `SourceLinkageService.ALLOWED_SOURCES` كمصدر حقيقة وحيد (`frozenset`) واشتقاق `AccountingGateway.ALLOWED_SOURCES` منه برمجياً + فحص `check_governance_allowlist_integrity` + بوابة AST دائمة لمنع تجاوز البوابة المحاسبية | `governance/services/source_linkage_service.py`, `governance/tests/test_governance_allowlist_integrity.py`, `governance/tests/test_real_estate_gateway_ast_gate.py` |
| `sale` | ربط خطط الأقساط المفككة بعقود البيع العقارية والتحصيل وتوليد إيصالات `ContractPaymentReceipt` بمصدر `REAL_ESTATE` + عرض العقود العقارية داخل رادار الأقساط | `sale/services/installment_engine.py`, `sale/services/contract_installment_binding_service.py`, `sale/models/installments.py`, `templates/sale/installments/partials/radar_table.html` |
| `cheques` | غرض شيك `CUSTOMER_REFUND` + Signal مزامنة ثنائية الاتجاه (`sync_refund_cheque_lifecycle`) لتحديث `RefundDisbursementPayment` و`BookingCancellationSettlement` وحالة `UnitBooking` عند `CLEARED` / `BOUNCED` / `CANCELLED` (محمي بحارس `_is_real_estate_module_enabled()`) | `cheques/models/cheque.py`, `cheques/services/accounting_service.py`, `cheques/services/allocation_service.py`, `real_estate/receivers.py` |
| `customer` | نوع مصدر دفع `REAL_ESTATE` + خدمات تقادم المديونيات وتدقيق التخصيص + تبويب مخصص في صفحة تفاصيل العميل يعرض عقود البيع واستمارات الحجز | `customer/models.py`, `customer/views.py`, `customer/services/customer_aging_service.py`, `customer/services/customer_allocation_audit_service.py`, `templates/customer/partials/customer_real_estate_tab.html`, `templates/customer/customer_detail.html` |
| `product` | ربط خامات التشطيب والسيراميك بأصناف ومخازن النظام (`Product`, `Warehouse`, `StockMovement`, `InventoryCostConsumption`) + صرف ومرتجع الخامات عبر `MovementService` (`out` / `return_in`) في `finishing_financial_service.py` | `real_estate/models/finishing.py`, `real_estate/services/finishing_financial_service.py` |
| `supplier` | ربط مقاولي الباطن والموردين والجهات المنفّذة في عقود المقاولين والتنفيذ الميداني والتشطيبات والشراكات والضمان | `real_estate/models/contractor.py`, `real_estate/models/engineering.py`, `real_estate/models/finishing.py`, `real_estate/models/partnership.py`, `real_estate/models/warranty.py` |
| `work_order` | ربط أوامر التشطيب بأوامر الشغل العامة عبر الحقل `enterprise_work_order` (`work_order.WorkOrder`) | `real_estate/models/finishing.py` |
| `core` | **11 نوع مستند عقاري** (`PROPERTY_CONTRACT`, `UNIT_BOOKING`, `UNIT_HANDOVER`, `CONTRACT_ASSIGNMENT`, `UNIT_SWAP`, `LEGAL_NOTICE`, `INFRASTRUCTURE_APPORTIONMENT`, `SURVEY_ADJUSTMENT`, `RESALE_REFUND`, `BOOKING_REFUND_PAYMENT`, `BOOKING_CANCELLATION_SETTLEMENT`) + `SequenceService` + `ModuleAccessMiddleware` + `data_retention_service.py` + `WhatsAppService` | `core/enums/document_types.py`, `core/services/sequence_service.py`, `core/middleware/module_control.py`, `core/services/data_retention_service.py`, `core/services/whatsapp_service.py` |
| `corporate_erp` | تسجيل التطبيق وجدولة Celery Beat (SSOT) وتوجيه `/real-estate/` | `corporate_erp/settings.py`, `corporate_erp/urls.py` |
| `templates` | قائمة جانبية كاملة محمية بالصلاحيات ومفتاح تفعيل الموديول + مؤشرات لوحة التحكم الرئيسية + تبويب العقارات للعميل + رادار الأقساط | `templates/partials/sidebar.html`, `templates/core/dashboard.html`, `templates/customer/customer_detail.html`, `templates/customer/partials/customer_real_estate_tab.html`, `templates/sale/installments/partials/radar_table.html` |

---

## 4. ملاحظات نقدية ومخاطر وفجوات فعلية

### أ) الفجوات والملاحظات المفتوحة حالياً

1. **عدم وجود طبقة REST/OpenAPI (DRF) مخصصة للعقارات خارج مسارات الـ AJAX الداخلية:**
   مسارات `/real-estate/api/...` الموجودة داخل `real_estate/urls.py` هي نقاط AJAX مخصصة لقوالب النظام (مثل الحجز السريع، التسعير، المراحل، التشطيب، التسوية الختامية، EVM)، ولا يوجد فصل أو طبقة DRF مخصصة خارجها ضمن موديول `api/`.
2. **فجوة واجهات أمامية للنماذج الفرعية التخصصية (بدون شاشات CRUD مستقلة):**
   - في `finishing.py`: **46 موديلاً** فنياً/فحصياً من أصل 59 تعمل عبر Django Admin والخدمات فقط بدون شاشات CRUD أمامية منفصلة.
   - في `contractor.py`: **15 موديلاً** فرعياً من أصل 27 تعمل عبر Django Admin والخدمات فقط بدون شاشات CRUD أمامية منفصلة.
3. **تضخم حجم ملفي الموديلات وخدمة الحجوزات (Maintainability Risk):**
   تم إبقاء `real_estate/models/finishing.py` (~136 KB / 59 موديل) و`real_estate/models/contractor.py` (~119 KB / 27 موديل) بدون تقسيم لحماية `obj.__module__` (المستخدم في `real_estate/admin.py`) ومسارات Django Migrations، وكذلك `real_estate/services/booking_service.py` (1,264 سطر) لأنه دورة حياة واحدة متماسكة؛ إلا أن هذا الحجم يظل عبئاً على الصيانة والمراجعة المستقبلية.
4. **عدم وجود ملفات `static/` مخصصة للعقارات:**
   لا توجد ملفات JS/CSS مفصولة تحت `static/` خاصة بـ `real_estate`؛ معظم منطق الواجهة الأمامية والتنسيقات مضمّنة داخل قوالب `templates/real_estate/`، ما يصعّب التخزين المؤقت (Caching) وإعادة الاستخدام.

### ب) البنود التي تمت معالجتها وإغلاقها (2026-12-27)

1. **تنظيف `governance` وتأمين البوابة المحاسبية:** حذف المراجع الوهمية/المكررة، توحيد `ALLOWED_SOURCES` في `SourceLinkageService` (`24` مصدر عقاري)، تفعيل Django System Check (`check_governance_allowlist_integrity`) وبوابة AST (`test_real_estate_gateway_ast_gate.py`)، وإخضاع `finishing_financial_service.py` بالكامل لكل من `AccountingGateway` و`role_registry` و`MovementService`.
2. **استكمال الواجهات المعزولة وRBAC:** بناء واجهات ومسارات وروابط القائمة الجانبية للتنازلات (`assignment_views.py`)، والبنية التحتية المشتركة (`infrastructure_views.py`)، والتسوية الختامية لتكلفة المشروع (`ProjectCostTrueUpService` داخل `project_detail.html`)، وإجراءات `#finance-pane` في `finishing_order_detail.html` مع حماية `SmartPermissionRequiredMixin`، وتسجيل `62` تسجيلاً في `real_estate/admin.py`.
3. **توحيد إعدادات Celery (SSOT):** نقل كامل الإعدادات والجدولة إلى `corporate_erp/settings.py` مع تحذير نشر (`governance.W001`).
4. **تفكيك الملفات المتضخمة في الخدمات والعروض:** تفكيك `engineering_views.py` → `views/engineering/`، و`contractor_service.py` → `services/contractor/`، و`accounting_service.py` → `services/accounting/` مع Facades صريحة وتوافق عكسي 100%.
5. **تأمين وضع تعطيل الموديول:** إضافة حارس `_is_real_estate_module_enabled()` في `real_estate/receivers.py` (`sync_refund_cheque_lifecycle`) لتخطي استعلامات العقارات عند التعطيل دون التأثير على `cheques` أو `sale`.
