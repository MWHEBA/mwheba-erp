# MWHEBA ERP vs. AboZahra ERP — Real Estate 100% Parity Master Specification

> **Purpose:** Master reference document capturing every remaining gap between `MWHEBA ERP` (`real_estate`, `sale`, `customer`, `api`) and the `AboZahra ERP` (`competitor_2`) baseline, organized into independent, derivable implementation plans.
>
> **Verification Sources:**
> 1. Baseline database & gap audit: `competitors_analysis/competitor_2/database_and_source/mwheba_comparison/MWHEBA_ABO_ZAHRA_GAP_REPORT.md` and `GAP_CHECKLIST.md`
> 2. Live headless route & menu inspection on `https://abozahra-erp.com` (2026-11-30)
> 3. Current MWHEBA ERP source tree (`real_estate/`, `sale/`, `customer/`, `api/`, `templates/partials/sidebar.html`) and `pytest real_estate/tests -q` (all passing as of 2026-11-30)

---

## Executive Summary

Most of the core property development and construction capabilities flagged in the initial October 2026 gap report (`R01–R05`, `R07–R08`, `R10–R12`, `R14–R15`, `P01–P02`, `P04–P09`, `P11–P13`, `P20`) are now implemented in `real_estate/`.

To achieve **100% functional parity** with AboZahra ERP's active real-estate, sales CRM, engineering governance, and optional club operations, the remaining work splits cleanly into **3 core plans** and **1 optional domain plan**:

| Plan | Name | Priority | Target Modules |
| :--- | :--- | :--- | :--- |
| **Plan 1** | Core Real Estate, Installments, Reports & Internal Wiring | P1 (Highest) | `real_estate`, `sale`, `api`, `templates/partials/sidebar.html` |
| **Plan 2** | Real Estate Leads & Sales CRM Pipeline | P1 / P2 | New `crm` or `leads` module + `customer`, `real_estate` |
| **Plan 3** | Engineering, Client Variations & Finishing Approval Governance | P2 | `real_estate` (engineering & finishing) |
| **Plan 4** | Club Membership & Subscriptions *(Optional by business scope)* | P3 (Optional) | New `club` module + `customer`, `financial` |

---

## Baseline Already Covered in MWHEBA ERP (Do Not Rebuild)

- Projects, buildings/towers, floors, units, visual matrix, and automated pricing matrix (`R01–R04`).
- Booking lifecycle, holding deposits, concurrency locking, dual sales/audit review (SoD), cancellation/recovery/refund settlement (`R07–R08`).
- Property sale contracts (`PropertyContract`), co-owners on contracts (`ContractCoOwner` / `R05`), delivery milestones, garage/storage/utilities/maintenance components (`R10`, `R14`).
- Contract & segregated finishing installment schedules and allocations (`R11–R12`).
- Landowner partnerships (`LandownerPartnership`), unit allocation, and revenue-share accruals (`R15`).
- WBS tree, EVM dashboard, BOQ/contractor subcontracts, running & final progress certificates, concrete batch reconciliation, client variation orders, snagging, handover receipts, and warranty tickets (`P01–P02`, `P04–P09`, `P11–P13`, `P20`).
- Cheque books, register, batch deposits, and subledger reconciliation (`F06–F07`).

---

## Plan 1: Core Real Estate, Installments, Reports & Internal Wiring

**Goal:** Close all remaining operational gaps in the existing `real_estate` + `sale` modules without introducing a brand-new standalone subsystem.

### 1.1 Pre-Booking Waiting List (`R06`)
- **AboZahra Reference:**
  - DB table: `waiting_bookings` (53 active rows)
  - Live route: `/sales/reports/waiting_booking_report` («Waiting booking»)
- **Current MWHEBA State:** Only direct `UnitBooking` exists (`AVAILABLE` -> `RESERVED`). No pre-booking waiting queue exists.
- **Required Deliverables:**
  1. `WaitingBooking` model (unit/project preference, applicant customer, paid waiting fee/deposit if any, expiry date, priority/order, approval status, conversion link to `UnitBooking`).
  2. Approval, expiration sweep integration, and one-click conversion from `WaitingBooking` to `UnitBooking`.
  3. Waiting list management UI + Waiting Booking report + sidebar link.

### 1.2 Multiple Purchasers on Bookings (`R09`)
- **AboZahra Reference:**
  - DB table: `booking_sub_clients` (2 rows)
- **Current MWHEBA State:** `ContractCoOwner` exists on `PropertyContract`, but `UnitBooking` only supports a single `customer`.
- **Required Deliverables:**
  1. `BookingCoOwner` model linked to `UnitBooking` with ownership share validation (sum with primary owner = 100%).
  2. UI support in booking modal/detail view.
  3. Automatic carry-over of `BookingCoOwner` records into `ContractCoOwner` inside `UnitBookingService.convert_booking_to_contract`.

### 1.3 Customer Installment Rescheduling & CS Follow-Up (`R13`)
- **AboZahra Reference:**
  - DB evidence: 191 revised `due_date` rows in `installments`, 197 nonempty customer-service comments; `client_follow_up_status_logs`.
- **Current MWHEBA State:** Contractor installment rescheduling exists (`contractor_installment_reschedule_modal.html`), but customer `InstallmentItem` has no controlled rescheduling workflow or per-installment CS follow-up log.
- **Required Deliverables:**
  1. `InstallmentRescheduleLog` & `InstallmentFollowUpLog` (old due date, new due date, reason, CS comment, follow-up status, actor, timestamp, approval guard).
  2. Atomic rescheduling service preserving total principal/markup integrity and updating overdue/radar eligibility.
  3. UI modal/panel inside `contract_detail.html` and customer installment views.

### 1.4 Missing Sales & Collection Reports (`/sales/reports`)
- **AboZahra Reference (Live Routes):**
  - `/sales/reports/project_sales` («الموقف البيعي للمشروع»)
  - `/sales/reports/project_financial_report` («الموقف المالي لمشروع»)
  - `/sales/reports/unit_arrears_report` («الموقف المالي للوحدات»)
  - `/sales/reports/installments_report` («الأقساط/المستحقات»)
  - `/sales/reports/dues_report` («تقرير الاستحقاقات»)
  - `/sales/reports/previous_arrears` («متأخرات»)
  - `/sales/reports/payments` («الإيصالات»)
  - `/sales/reports/free_units_graph` («الوحدات المتاحة» - visual chart)
  - `/sales/partners/statement_of_account` («حساب شريك»)
- **Current MWHEBA State:** Has `dual_subledger_report`, `cash_flow_report`, `wip_revenue_report`, `broker_commission_report`, and `tower_sales_brief`. Lacks the granular project sales/financial position, unit arrears, dues/previous arrears, receipts register, free-units chart, and partner account statement views.
- **Required Deliverables:** Build the missing report services, views, print/export endpoints, and templates following `AGENTS.md` ListView & SSR pagination standards.

### 1.5 Internal Wiring & Cleanup Gaps in Current Codebase
- **WhatsApp Booking & Refund Dispatch:** Connect `MetaWhatsAppPayloadBuilder.TEMPLATE_BOOKING_CONFIRMATION` and `TEMPLATE_REFUND_CHEQUE_ISSUED` (currently unused outside tests in `real_estate/services/meta_whatsapp_payload_builder.py`) to booking confirmation and refund disbursement flows.
- **Contract Numbering (`SequenceService`):** Replace `CTR-...-uuid` generation in `real_estate/services/booking_service.py` (line 600) with `SequenceService`.
- **Sidebar Navigation Gaps (`templates/partials/sidebar.html`):** Expose existing routes from `real_estate/urls.py` that are currently missing from the sidebar (e.g., `variation_list`, `concrete_batch_list`).
- **REST API Endpoints (`api/urls.py`):** Expose DRF ViewSets/serializers for core real-estate entities (projects, units, bookings, contracts, installments) if external/mobile integration is needed.
- ***(Optional Add-on in Plan 1)* Unit Rental Agreements (`R16`):**
  - Live route in AboZahra: `/sales/rents/rents` («الإيجارات»), DB table `rent_units` (`SCHEMA_ONLY` / 0 rows in baseline dump).
  - Include only if the business operates property leasing.

### 1.6 Acceptance Criteria (Plan 1)
- All new models, services, views, and templates tested via `pytest` (including concurrency, permission, and accounting integrity checks) and verified with `python manage.py check`.

---

## Plan 2: Real Estate Leads & Sales CRM Pipeline

**Goal:** Build the full pre-booking CRM, lead reception, follow-up tracking, and sales team management subsystem present in AboZahra (`/leads/*` and `/sales/clients/*`).

### 2.1 Leads Pipeline & Excel Import (`C02`)
- **AboZahra Reference:**
  - Live routes: `/leads/home`, `/leads/clients/uploaded_leads` (`?Status=New|Contacted|Qualified|Unqualified`), `/forms/leads_sheet_template.xlsx`, `/leads/reports/daily_reports`
  - DB tables: `leads` (54 rows), `lead_statuses_history`, `lead_ratings`, `leads_rating_items`
- **Current MWHEBA State:** No `Lead` model, pipeline, or conversion workflow exists in `customer/` or `real_estate/`.
- **Required Deliverables:**
  1. `Lead` model with status pipeline (`NEW`, `CONTACTED`, `QUALIFIED`, `UNQUALIFIED`, `CONVERTED`), rating, interested project/unit type, and status history tracking.
  2. Explicit conversion flow (`Lead` -> `Customer` + optional `WaitingBooking` / `UnitBooking`) preserving original source/attribution.
  3. Excel template download + bulk import validation + daily leads summary report.

### 2.2 Lead Shifts, Assignment History & Project Sales Responsibility (`C03`, `C10`)
- **AboZahra Reference:**
  - Live routes: `/leads/shifts` («أوقات استقبال ال Leads»), `/sales/projects/assigning` («إسناد المشروعات»), `/sales/teams` («فريق العمل»), `/leads/clients/details_report` («العملاء المسندين عليه»)
  - DB tables: `lead_assigning_history` (53 rows), `project_team_leaders` (766 rows)
- **Current MWHEBA State:** No lead shift schedule, reassignment audit trail, or project-level sales team assignment/visibility control.
- **Required Deliverables:**
  1. Reception shift / round-robin assignment configuration.
  2. `LeadAssignmentHistory` logging every assignment/reassignment (from user, to user, assigned by, timestamp, reason).
  3. `ProjectSalesAssignment` / `SalesTeam` linking team leaders and agents to projects/units with optional query-level visibility scoping.

### 2.3 Calls, Visits, Meetings & Next Follow-Up (`C04`)
- **AboZahra Reference:**
  - Live routes: `/leads/clients/new_call`, `/leads/clients/new_visit`, `/sales/clients/new_call`, `/sales/clients/new_visit`, `/sales/clients/my_clients`, `/sales/clients/transfered_clients`, `/sales/reports/followup`, `/sales/clients/details_report`
  - DB tables: `lead_tickets` (57 rows), `leads_call_results` (11 rows), `leads_communication_methods` (5 rows), `types_of_meetings` (3 rows)
- **Current MWHEBA State:** Only basic last-contact fields and WhatsApp logs exist on `Customer`.
- **Required Deliverables:**
  1. Structured `SalesActivity` / `LeadTicket` model (activity type: call/visit/meeting, communication method, call result, meeting type, outcome notes, priority, `next_follow_up_at`).
  2. Dedicated agent queues (`My Clients`, `Transferred Clients`, `Overdue Follow-ups`) and follow-up/visits reports.

### 2.4 Marketing Sources, Campaigns, Duplicate Detection, Targets & Bulk Email (`C05`, `C08`, `C09`)
- **AboZahra Reference:**
  - Live routes: `/sales/clients/couple` («العملاء المكررين بالاسم»), `/sales/reports/sales_target` («أهداف البيع»), `/sales/clients/target_booked` («مستهدف»), `/sales/reports/teams` («أفراد البيع»), `/sales/emails/send_emails_view` («إرسال إيميلات»), `/forms/clients_sheet_template.xlsx`
  - DB tables: `marketing_sources` (8 rows), `campaigns`, `sales_targets`, `teams`
- **Current MWHEBA State:** `BrokerAttributionAudit.LeadSource` captures high-level source on booking only; no marketing campaign entity, duplicate-name detector, sales target tracking, or bulk email view exists.
- **Required Deliverables:**
  1. `MarketingSource` & `Campaign` models linked to Leads, Customers, and Bookings.
  2. Duplicate customer/lead detector (by normalized name & phone).
  3. Sales targets (`SalesTarget`) per period/project/team + Target vs. Booked report.
  4. Bulk email/notification dispatch view for filtered client/lead segments.
  5. Extended property customer profile fields where needed for contracting (passport/nationality/occupation/correspondence).

### 2.5 Acceptance Criteria (Plan 2)
- Full `pytest` coverage for lead lifecycle, conversion idempotency, assignment permissions, shift routing, duplicate detection, and follow-up queries.

---

## Plan 3: Engineering, Client Variations & Finishing Approval Governance

**Goal:** Upgrade `ClientVariationOrder`, `UnitFinishingOrder`, and WBS scheduling in `real_estate` to match AboZahra's multi-department sequential approval workflow and construction calendar tracking.

### 3.1 Sequential Multi-Department Variation & Finishing Approvals (`/client_changes` & `/finish_requests`)
- **AboZahra Reference (Live Routes):**
  - Customer Service: `/client_changes/client_changes/all_client_changes/customer_service` & `/client_changes/finish_requests/all_finish_orders/customer_service`
  - Technical Office («المكتب الفني»): `.../technical_office`
  - Changes Manager («مدير إدارة التعديلات»): `.../changes_manager`
  - Accounting («الحسابات»): `.../accounting`
  - Finance Manager («مدير الحسابات»): `.../finance_manager`
  - Financial Management Director («مدير الإدارة المالية»): `.../accounting_manager`
  - Client Approval («موافقة العميل»): `.../client_approve`
  - Execution («التنفيذ»): `.../implementation`
  - Supporting queues: Advance Payments (`add_deposite`), BOQ Upload (`withoutDeposite=1`), Cancelled Changes (`cancelled_client_changes`), Project Settings (`company_projects`, `exclude_changes_projects`, `finish_requests/project_settings`).
- **Current MWHEBA State:**
  - `ClientVariationOrder` uses simple `approve` / `reject` actions (`engineering_views.py`).
  - `UnitFinishingOrder` uses a Kanban board (`finishing_views.py`) without the 7-stage sequential department sign-off queues or advance-payment/exclusion settings.
- **Required Deliverables:**
  1. Configurable sequential approval pipeline on `ClientVariationOrder` and `UnitFinishingOrder` with role-gated queues for each stage (`CS` -> `Technical Office` -> `Changes Manager` -> `Accounting` -> `Finance Manager` -> `Financial Director` -> `Client Approval` -> `Execution`).
  2. Stage transition audit log, advance deposit handling, BOQ-without-deposit path, cancellation queue, and project-level exclusion/scope settings.

### 3.2 Construction Calendars & Planned/Actual Activity Dates (`P03`)
- **AboZahra Reference:**
  - `P03` — Construction calendars and planned/actual activity dates.
- **Current MWHEBA State:** `ProjectActivity` (WBS) and EVM dashboard exist, but there is no construction calendar (working days/holidays) or baseline-vs-actual timeline scheduling.
- **Required Deliverables:**
  1. `ConstructionCalendar` & holiday rules linked to `RealEstateProject` / `ProjectActivity`.
  2. Planned start/end vs. actual start/end tracking, working-day duration calculation, and timeline/schedule view on WBS.

### 3.3 Acceptance Criteria (Plan 3)
- `pytest` verification of strict stage-order enforcement, role/permission guards at each queue, financial deposit posting, and calendar working-day calculations.

---

## Plan 4 (Optional): Club Membership & Subscriptions (`/club/home`)

**Goal:** Implement compound/resort club membership management if the business operates a social/sports club alongside real-estate developments. *(Skip entirely if not in business scope.)*

### 4.1 Scope & AboZahra Reference (`B01–B05`)
- **AboZahra Reference (Live Routes):**
  - `/club/home` («نادى صوارى»)
  - `/club/subscription/new_subscription` («إشتراك جديد»)
  - `/club/subscription` («الاشتراكات»)
  - `/club/installments` («كشف حساب عميل»)
  - `/club/reports`, `/club/settings`
- **Current MWHEBA State:** Not present in any module.
- **Required Deliverables (if enabled as a Pluggable App `club`):**
  1. `ClubMember` identities & membership numbering (`B01`).
  2. `ClubSubscription` agreements, packages, and discounts (`B02`).
  3. `ClubDependent` records with relationship types & dependent fees (`B03`).
  4. Integration with the central `sale` installment subledger for club subscription installments & collection (`B04`).
  5. Subscription status history, freeze/suspension, and termination (`B05`).

---

## Non-Parity / Schema-Only Items in AboZahra (Explicitly Deferred)

Per `MWHEBA_ABO_ZAHRA_GAP_REPORT.md`, the following tables exist in AboZahra's SQL schema with **0 operational rows (`SCHEMA_ONLY`)** and are **not** required for operational parity unless explicitly requested:
- `R17`: Configurable project/unit custom fields (`project_custom_fields`, `project_unit_custom_fields` — 0 rows)
- `P14–P15`: Client-side construction agreements & progress certificates (0 rows)
- `P16–P19`: Dedicated subcontract extensions, site labor attendance, equipment deployment/rent, and activity dependencies/suspension (0 rows)
- `C08` (partial): Salesperson calendar & off-times (`sales_person_calender`, `sales_off_times` — 0 rows)

---

## How to Derive Individual Plans from This Document

When ready to execute any plan:
1. Run `/plan` referencing the specific section (e.g., **Plan 1**).
2. Perform targeted headless field inspection on the corresponding live AboZahra form/report URLs to extract exact field names, validation rules, and accounting formulas before writing code.
3. Implement incrementally and verify with `pytest` + `python manage.py check`.
