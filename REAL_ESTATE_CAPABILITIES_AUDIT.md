# جرد وتقييم إمكانيات العقارات في MWHEBA ERP

> **تاريخ المراجعة:** 2026-12-27  
> **نطاق الفحص:** موديول `real_estate/` بالكامل، وجميع نقاط التكامل المرتبطة به في `core/` و`financial/` و`governance/` و`sale/` و`cheques/` و`customer/` و`corporate_erp/` و`templates/`.  
> **طبيعة التقرير:** جرد فعلي من الكود المصدر (Source Code) فقط، دون افتراضات أو مبالغة، مع توضيح الفارق بين ما يملك واجهات مستخدم فعلية وما هو نماذج/خدمات خلفية فقط.

---

## 1. ملخص الأرقام الفعلية لموديول `real_estate`

| البند | العدد الفعلي | المسار |
|---|---:|---|
| ملفات الموديلات (Model files) | 19 | `real_estate/models/` (بخلاف `__init__.py`) |
| إجمالي الموديلات المصدّرة (Exported models) | 120 | `real_estate/models/__init__.py` |
| ملفات الخدمات (Service files) | 34 | `real_estate/services/` |
| وحدات العروض (View modules) | 16 | `real_estate/views/` (بخلاف `__init__.py`) |
| مسارات الويب والـ API (`urlpatterns`) | 142 | `real_estate/urls.py` (تحت البادئة `/real-estate/`) |
| قوالب الواجهة (HTML Templates) | 105 | `templates/real_estate/` (شاملة الصفحات والـ modals والـ partials والطباعة والتقارير) |
| ملفات الاختبارات (Test files) | 71 | `real_estate/tests/test_*.py` |
| ملفات الترحيل (Migrations) | 34 | `real_estate/migrations/` |
| أوامر الإدارة (Management commands) | 4 | `real_estate/management/commands/` |
| إجمالي أسطر Python (باستثناء migrations) | 68,924 | `real_estate/` |
| الأدوار المحاسبية العقارية (Account Roles) | 18 | `financial/services/role_registry.py` (`REAL_ESTATE_*`) |

**توزيع الموديول في الروت:**
- مفعّل/معطّل ديناميكياً عبر `SystemModule` بكود `real_estate` ومحمي بـ `ModuleAccessMiddleware` في `core/middleware/module_control.py` (سياسة Fail-Closed لصفحات `/real-estate/` و`/real-estate/api/` و`/api/real-estate/`).
- مسجّل في `corporate_erp/urls.py` تحت المسار `/real-estate/`.

---

## 2. جرد الإمكانيات التفصيلي حسب المجال

### 2.1 المشروعات والهيكل المعماري والوحدات
- **الموديلات:** `RealEstateProject`, `PropertyBlock`, `PropertyFloor`, `PropertyUnit` (`project.py`, `topology.py`, `unit.py`).
- **الخدمات:** `ProjectArchivingService` (`archiving_service.py`), `BlueprintMediaService` (`blueprint_service.py` — توليد صور مصغرة WebP للمخططات), `ProrataLandShareService` (`prorata_land_share_service.py` — توزيع حصة الأرض على الوحدات).
- **الواجهات والمسارات:**
  - لوحة المؤشرات العقارية (`RealEstateDashboardView` — `/real-estate/`): إجماليات المشروعات والوحدات (متاح/محجوز/متعاقد) وقيمة المحفظة والمقدمات والحجوزات النشطة.
  - CRUD للمشروعات (`/projects/`, `/projects/create/`, `/projects/<pk>/`, `/projects/<pk>/edit/`).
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
  - قائمة وتفاصيل الحجوزات (`/bookings/`, `/bookings/<pk>/`), شاشة استرداد/استعادة الحجوزات (`/bookings/recovery/`).
  - طباعة استمارة الحجز (`/bookings/<pk>/print/`).
  - **تحقق عام برمز UUID** (`/verify-booking/<uuid:token>/` — `BookingPublicVerificationView`).
  - APIs للحجز والإلغاء والاسترداد: `/api/units/<unit_id>/`, `/api/units/<unit_id>/book/`, `/api/bookings/<booking_id>/cancel/`, `/api/bookings/<booking_id>/refund/`.
- **أمر إدارة:** `apply_unit_pricing_matrix` و`sweep_expired_unit_bookings`.

### 2.3 عقود البيع والملكية والتنازلات والاستبدال وفروق المساحة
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
  - الاستبدال (`/swaps/`, `/swaps/create/`, `/swaps/<pk>/`, `/swaps/<pk>/execute/`, `/swaps/<pk>/print/`).
- **ملاحظة:** `ContractAssignmentEndorsement` له موديل وخدمة (`assignment_service.py`) وتسلسل مستندي (`CONTRACT_ASSIGNMENT`)، لكن لا يظهر له مسار URL مستقل في `real_estate/urls.py`.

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
  - *موجودة كموديلات/خدمات/أدمن دون إشارة مباشرة في `contractor_views.py` أو `contractor_contract_views.py` (15 موديلاً):* `ProjectMasterBOQItem`, `ContractVariationOrderItem`, `EquipmentHoistingLog`, `SiteDebrisClearanceLog`, `ContractorMaterialOnSite`, `ContractorMOSCustodyReceipt`, `ContractorBackcharge`, `ConcreteBatchReconciliation`, `ContractorMaterialDeduction`, `RebarConsumptionLog`, `ContractorSupplierLienAssignment`, `ThirdPartyLabTestLog`, `ContractorSuspensionClaim`, `RockExcavationSurveyLog`, `HydrostaticTestFailureLog`.
- **الخدمات:**
  - `ContractorContractService` (`contractor_contract_service.py` — 725 سطر): إنشاء وتفعيل عقود المقاولين، صرف الدفعة المقدمة، أوامر التغيير، الإنهاء المشترك، إفراج محجوز الضمان.
  - `ContractorProgressService` (`contractor_service.py` — 1,768 سطر): المستخلصات التراكمية المتتابعة (`SequentialOrderError`)، الحماية من التلاعب (`MutationTamperError`)، الترحيل المحاسبي (`post-gl`)، العكس العكسي (Storno)، الاستيراد من Excel، مطابقة الخرسانة الجاهزة، جدولة دفعات الشيكات للمستخلصات.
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
- **الواجهات والمسارات:**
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
  - `FinishingEscrowAccountSyncService`, `FinishingFinancialService`, `FinishingSubcontractorPenaltyNettingService`, `FinishingCancellationService`, `FinishingAsBuiltTrueUpService`, `FinishingStoreRequisitionService`, `FinishingMaterialReturnService` (`finishing_financial_service.py`).
- **الواجهات والمسارات:**
  - قائمة أوامر التشطيب (`/finishing/orders/`), إنشاء، كانبان (`/kanban/`), تفاصيل، معالج متعدد الخطوات (`/wizard/`), طباعة (`/print/`), كتالوج التشطيب (`/finishing/catalog/`).
  - APIs لانتقال المرحلة، اختبار الضغط الهيدروستاتيكي، إضافة/حذف بنود، توليد أقساط التشطيب.
- **فجوة مهمة بين حجم الموديلات والواجهات:**
  - `real_estate/models/finishing.py` يحتوي على **59 موديلاً** (1,678 سطر / 136 KB).
  - **13 موديلاً فقط** مشار إليها مباشرة داخل views (`finishing_views.py` وغيره).
  - **46 موديلاً** (مثل فحوصات رطوبة المحارة، النمل الأبيض، ميل البلكونة، باركود السيراميك، استمرارية الفايبر، عزل الأسطح، ضغط النيتروجين للتكييف، مقاومة التأريض، كلورة المياه، إلخ) غير مستدعاة مباشرة في الـ views — تعمل كنطاق Domain/Models/Services أو Admin فقط دون شاشات CRUD مخصصة لها في الواجهة الأمامية.

### 2.8 التسليم والضمان والمرافق والشؤون القانونية والشراكات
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
- **البنية التحتية المشتركة وتسوية التكاليف الفعلية (Backend فقط):**
  - الموديلات: `SharedInfrastructureAsset`, `SharedInfrastructureApportionment`, `InfrastructureApportionmentLine` (`infrastructure.py`).
  - الخدمات: `InfrastructureApportionmentService` (`infrastructure_service.py`), `ProjectCostTrueUpService` (`true_up_service.py`).
  - لا توجد مسارات URL مخصصة لهما في `real_estate/urls.py`.

### 2.9 المحاسبة العقارية والتقارير والطباعة
- **المحرك المحاسبي المركزي:** `RealEstateAccountingService` (`real_estate/services/accounting_service.py` — **2,132 سطر / 100 KB**).
- **التقارير والتحليلات** (`reporting_service.py` — 966 سطر، `report_views.py`):
  - تقرير الحساب الفرعي المزدوج (`/reports/dual-subledger/`).
  - تقرير التدفقات النقدية والسيولة (`/reports/cash-flow/`).
  - تقرير الأعمال تحت التنفيذ والإيرادات WIP (`/reports/wip-revenue/`).
  - تقرير عمولات الوسطاء (`/reports/broker-commissions/`).
  - **الملخص البيعي للأبراج (Tower Sales Brief):** عرض (`/reports/tower-sales-brief/`) + طباعة (`/print/`) + تصدير (`/export/`).

### 2.10 الأتمتة الخلفية (Celery Beat) وأوامر الإدارة
- **المهام المجدولة في `corporate_erp/celery.py`:**
  - `real_estate.tasks.sweep_expired_unit_bookings_task` — يومياً (`86400s`).
  - `real_estate.tasks.dispatch_installment_escalation_radar_task` — يومياً (`86400s`).
  - كل مهمة محمية بحارس `_is_real_estate_module_enabled()` لتخطي التنفيذ إذا كان موديول العقارات معطلاً.
- **أوامر الإدارة (`real_estate/management/commands/`):**
  - `apply_unit_pricing_matrix` — تطبيق مصفوفة التسعير الآلي (`--project-code`, `--block-code`, `--dry-run`).
  - `init_site_stages` — تهيئة مراحل الفحص الميداني (`--project-code`, `--all`).
  - `run_real_estate_escalation_radar` — تشغيل رادار تنبيهات الأقساط والتصعيد القانوني يدوياً.
  - `sweep_expired_unit_bookings` — كنس الحجوزات المنتهية يدوياً.

---

## 3. التكاملات مع باقي موديولات MWHEBA ERP

| الموديول | نوع التكامل الفعلي | الملفات |
|---|---|---|
| `financial` | 18 دور محاسبي (`REAL_ESTATE_BOOKING_ADVANCE`, `REAL_ESTATE_CONTRACT_LIABILITY`, `REAL_ESTATE_REVENUE`, `REAL_ESTATE_FORFEITED_INCOME`, `REAL_ESTATE_FORFEITED_BALANCES`, `REAL_ESTATE_BROKER_*`, `REAL_ESTATE_WIP_CONSTRUCTION`, `REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE`, `REAL_ESTATE_CONTRACTOR_ADVANCE`, `REAL_ESTATE_LANDOWNER_PAYABLE`, `REAL_ESTATE_LAND_COST`, `REAL_ESTATE_RESTRICTED_CASH`, `REAL_ESTATE_MAINTENANCE_ESCROW_LIABILITY`, `REAL_ESTATE_MAINTENANCE_LEVY_RECEIVABLE`, `REAL_ESTATE_TRANSFER_FEE_INCOME`, `REAL_ESTATE_INFRASTRUCTURE_ASSET`) + دعم موافقات `enterpriseapprovalrequest` | `financial/services/role_registry.py`, `financial/models/approval.py`, `financial/services/partner_advance_service.py` |
| `governance` | تسجيل الموديلات العقارية ضمن البوابة المحاسبية الموحدة وتتبع رابط المصدر (`source_linkage`) | `governance/services/accounting_gateway.py`, `governance/services/source_linkage_service.py` |
| `sale` | ربط خطط الأقساط المفككة بعقود البيع العقارية والتحصيل وتوليد إيصالات `ContractPaymentReceipt` بمصدر `REAL_ESTATE` | `sale/services/installment_engine.py`, `sale/services/contract_installment_binding_service.py`, `sale/models/installments.py` |
| `cheques` | غرض شيك `CUSTOMER_REFUND` + Signal مزامنة ثنائية الاتجاه (`sync_refund_cheque_lifecycle`) لتحديث `RefundDisbursementPayment` و`BookingCancellationSettlement` وحالة `UnitBooking` عند `CLEARED` / `BOUNCED` / `CANCELLED` | `cheques/models/cheque.py`, `cheques/services/accounting_service.py`, `cheques/services/allocation_service.py`, `real_estate/receivers.py` |
| `customer` | نوع مصدر دفع `REAL_ESTATE` + تبويب مخصص في صفحة تفاصيل العميل يعرض عقود البيع واستمارات الحجز | `customer/models.py`, `customer/views.py`, `customer/services/customer_aging_service.py`, `customer/services/customer_allocation_audit_service.py`, `templates/customer/partials/customer_real_estate_tab.html`, `templates/customer/customer_detail.html` |
| `core` | 9 تسلسلات مستندية (`CTR`, `BK`, `HDR`, `TRF`, `SWP`, `INF`, `RRF`, `RFND`, `CSETL` + `LEGAL_NOTICE` و`SURVEY_ADJUSTMENT`) + حارس تفعيل الموديول + خدمة WhatsApp | `core/enums/document_types.py`, `core/services/sequence_service.py`, `core/middleware/module_control.py`, `core/services/data_retention_service.py` |
| `templates` | قائمة جانبية كاملة محمية بالصلاحيات ومفتاح تفعيل الموديول + مؤشرات لوحة التحكم الرئيسية | `templates/partials/sidebar.html`, `templates/core/dashboard.html` |

---

## 4. ملاحظات نقدية ومخاطر وفجوات فعلية

هذا القسم يرصد ما هو **ناقص أو غير متسق فعلياً** في الكود وقت الفحص:

1. **~~مراجع قديمة (Stale References) في `governance` لـ 5 موديلات غير موجودة~~ (تمت المعالجة 2026-12-27):**
   - تم حذف المراجع الوهمية الخمسة في `real_estate` (`AdvancePaymentGuaranteeBond`, `ContractorBackToBackSupplyOrder`, `ContractorBankAssignment`, `ContractorJudicialGarnishment`, `InstallmentPaymentTransaction`) بالإضافة إلى الـ 7 مراجع الوهمية/المكررة الأخرى.
   - تم توحيد `ALLOWED_SOURCES` كمصدر حقيقة وحيد (`frozenset`) داخل `SourceLinkageService` مع فصل `VIRTUAL_SOURCES`، واشتقاق `AccountingGateway.ALLOWED_SOURCES` منها برمجياً.
   - تم إضافة Django System Check (`check_governance_allowlist_integrity`) وبوابة AST دائمة (`test_real_estate_gateway_ast_gate.py`) لمنع التجاوزات.
   - تم إخضاع `finishing_financial_service.py` بالكامل لكل من `AccountingGateway` و`role_registry` (أكواد فريدة `11245`, `41102`, `21325`, `21103`, `11175`) و`MovementService` (`out` / `return_in`).

2. **~~فجوة واجهات أمامية (UI Coverage Gap) في التشطيبات والمقاولات~~ (تمت المعالجة 2026-12-27):**
   - تم بناء واجهات ومسارات وروابط القائمة الجانبية للمحركات الثلاثة المعزولة: التنازل عن العقود ونقل الملكية (`assignment_views.py` + 4 قوالب مع حارس `APPROVED` واختيار حساب التحصيل)، البنية التحتية المشتركة وتوزيع تكاليفها (`infrastructure_views.py` + 4 قوالب)، والتسوية الختامية لتكلفة المشروع (`ProjectCostTrueUpService` داخل `project_detail.html`).
   - تم استكمال الإجراءات المالية داخل `#finance-pane` في `finishing_order_detail.html` (قيد الاستحقاق IFRS 15، الدفعة المقدمة، تسوية As-Built، تسوية الإلغاء بحارس منع التكرار) + إغلاق ثغرة RBAC بإضافة `SmartPermissionRequiredMixin` لكل الـ AJAX endpoints في `finishing_views.py`.
   - تم تسجيل جميع موديلات التشطيب والفحوصات الفنية الـ 58 في `real_estate/admin.py`.
   - تم تنظيف تكرار (DRY) الـ 3 modals في `contractor_contract_detail.html` عبر `{% include %}` وحذف `contractor_lg_modal.html` الميت.

3. **~~إعداد الوسيط الافتراضي في Celery~~ (تمت المعالجة 2026-12-27):**
   - تم حذف الـ `app.conf.update(...)` من `corporate_erp/celery.py` ليكون `corporate_erp/settings.py` هو مصدر الحقيقة الوحيد (SSOT) لـ `CELERY_BROKER_URL` و`CELERY_RESULT_BACKEND` و`CELERY_TASK_ALWAYS_EAGER` و`CELERY_TASK_ROUTES` و`CELERY_BEAT_SCHEDULE`.
   - تمت إضافة حماية ضد القيم الفاضية في `.env` (`CELERY_BROKER_URL=`) مع fallback آمن، وتفعيل تحذير نشر (`governance.W001`) في `manage.py check --deploy`، وإضافة `default,hr,maintenance` لأمر تشغيل الـ Worker وتوثيق Cron Jobs للاستضافة المشتركة في `DEPLOYMENT_GUIDE.md`.

4. **~~ملفات موديول شديدة الضخامة (Maintainability Risk)~~ (تمت معالجة ملفات الخدمات والعروض 2026-12-27):**
   - تم تفكيك الملفات الثلاثة المتضخمة متعددة المجالات إلى حزم فرعية متوازنة مع Facades صريحة (Explicit Named Imports + `__all__`) وتوافق عكسي 100% واختبار تطابق دائم (`real_estate/tests/test_modularization_facade_parity.py`):
     - `real_estate/views/engineering_views.py` (1,977 سطر) ← 6 وحدات تحت `real_estate/views/engineering/` (`variations`, `snags`, `site_matrix`, `site_reports`, `wbs_and_evm`, `milestone_alerts`).
     - `real_estate/services/contractor_service.py` (1,768 سطر) ← `exceptions.py` + 5 Mixins تحت `real_estate/services/contractor/` (`base`, `certificate_posting`, `certificate_workflow`, `retention_and_settlement`, `backcharges`).
     - `real_estate/services/accounting_service.py` (2,132 سطر) ← 6 Mixins تحت `real_estate/services/accounting/` (`base`, `booking_accounting`, `refund_accounting`, `contract_installment_accounting`, `revenue_and_costing_accounting`, `resale_and_infra_accounting`).
   - *خارج النطاق عمداً:* تم إبقاء `real_estate/models/finishing.py` (~136 KB / 59 موديل) و`real_estate/models/contractor.py` (~119 KB / 27 موديل) بدون تقسيم لحماية `obj.__module__` (المستخدم في `real_estate/admin.py`) ومسارات Django Migrations، وكذلك `real_estate/services/booking_service.py` لأنه دورة حياة واحدة متماسكة.

5. **عدم وجود خرائط API موثقة (REST/OpenAPI) خارج مسارات الـ AJAX الداخلية:**
   مسارات `/real-estate/api/...` الموجودة داخل `real_estate/urls.py` هي نقاط AJAX مخصصة لقوالب النظام (مثل الحجز السريع، التسعير، المراحل، التشطيب، EVM)، ولا يوجد فصل أو طبقة DRF مخصصة خارجها ضمن الموديول.

6. **~~أوضاع تشغيل الموديول كـ monolith مترابط~~ (تم التحقق والتأمين 2026-12-27):**
   - تمت إضافة حارس `_is_real_estate_module_enabled()` داخل `real_estate/receivers.py` (`sync_refund_cheque_lifecycle`) لتخطي الاستعلام عن جداول العقارات عند تعطيل الموديول دون كسر البيئات غير المزروعة بـ `SystemModule`.
   - تم توسيع `test_phase0_module_toggle_and_middleware.py` للتحقق من حظر المسارات الجديدة (التنازلات، البنية التحتية، وAPIs التشطيب المالية)، وعدم تأثر مسارات `cheques` و`sale`، وتخطي الـ signal بأمان عند التعطيل.
