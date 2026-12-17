# MWHEBA ERP — Security Remediation Master Plan

This document serves as the central roadmap for the 4-phase security audit and remediation across `MWHEBA ERP`. Each Phase 4 sub-plan (`4.1` through `4.4`) is structured so an isolated, execution-ready `implementation_plan.md` can be generated directly from its section.

---

## 1. Overall Status Overview

| Phase | Target Modules | Audit Status | Remediation Status | Verification Suite |
|---|---|---|---|---|
| **Phase 1** | `core`, `api` | Completed | Completed & Committed | `core/tests/test_strix_phase1_security_fixes.py` (12 tests) |
| **Phase 2** | `financial`, `cheques`, `governance` | Completed | Completed & Committed | `financial/tests/test_strix_phase2_security_fixes.py` (6 tests) |
| **Phase 3** | `sale`, `purchase`, `bridge_agent` | Completed | Completed (Pending Git Commit) | `sale/tests/test_phase3_batch{1,2,3}_security_fixes.py` (12 tests) |
| **Phase 4** | `hr`, `product`, `real_estate`, `printing_pricing`, `corporate_erp`, `config`, `customer` | Completed (54 findings) | Planned into 4 Sub-Plans (`4.1`–`4.4`) | To be added per sub-plan |

> **Pre-requisite before starting Phase 4:** Commit all verified Phase 3 working tree changes (`sale`, `purchase`, `bridge_agent`, and related templates/tests) so Phase 4 sub-plans remain cleanly isolated in Git history.

---

## 2. Completed Phases Summary (Phases 1–3)

- **Phase 1 (`core`, `api`):**
  - Fixed Open Redirect (`url_has_allowed_host_and_scheme`) and `csrftoken` `secure` cookie flag (`core/views/security_views.py`).
  - Sanitized tab handling (`core/views/main_views.py`), fail-closed WhatsApp webhook HMAC, reflected XSS/exception disclosure, header injection, existence oracle in `whatsapp_download_document_pdf`, and `whatsapp_cost_analytics_api` bounds (`core/views/whatsapp_views.py`).
  - Hardened `PurchaseViewSet.recent`, `StockViewSet.by_warehouse`, and `JournalEntryViewSet.post_entry` with `select_for_update()` + `validate_period_lock()` + `entry.post()` (`api/viewsets.py`), and identifier quoting in `core/services/system_reset_service.py`.
- **Phase 2 (`financial`, `cheques`, `governance`):**
  - Fixed treasury assignment privilege escalation (`financial/views/account_views.py`).
  - Removed `@csrf_exempt` on `PayrollSignalControlView` (`governance/views/payroll_signal_dashboard.py`).
  - Aligned `PeriodControlService.validate_period_open` to block `soft_closed` (`financial/services/period_control_service.py`).
  - Added `_validate_step_role` + `@require_POST` to `ApprovalService.reject_request` (`financial/views/approval_views.py`) and hardened `DualSignatureService` (`cheques/services/dual_signature_service.py`).
- **Phase 3 (`sale`, `purchase`, `bridge_agent`):**
  - Enforced RBAC + `DataScopingService` + `@require_POST` + `select_for_update()` across `sale` and `purchase` views/services, fixed `purchase_return_confirm` stock timing & `idempotency_key`, converted GET action links to POST forms, fixed `PricingSecurityValidator` discount cap & negative inputs, removed dead duplicate `allocate_prepaid_balance`, replaced raw HTML f-strings with `format_html()`, and hardened `bridge_agent` secret handling and HTTPS enforcement.
  - Cumulative verification: `python manage.py check` (0 issues), `pytest` across Phase 1+2+3 security suites (**30 passed**), `bandit -r sale purchase bridge_agent -ll -q` (0 medium/high), `pip-audit -r requirements.txt` (0 known vulnerabilities).

---

## 3. Phase 4 Master Breakdown (54 Findings → 4 Sub-Plans)

**Total Phase 4 Findings:** 9 Critical, 20 High, 16 Medium, 9 Low.

### Sub-Plan `4.1` — `hr` (Standalone)
**Severity Breakdown:** 4 Critical, 5 High, 3 Medium, 1 Low

- **Critical (4):**
  1. **Missing RBAC on Salary Components:** `hr/views/salary_component_views.py:22-276` (`employee_salary_components`, `UnifiedSalaryComponentView`) allows any authenticated user to view/modify/inflate any employee's salary components.
  2. **Missing RBAC on User Account Linking/Creation:** `hr/views/other_views.py:395-473` (`employee_create_user`, `employee_link_user`, `employee_unlink_user`) allows any authenticated user to link their account to an executive employee record or create new users.
  3. **Open DRF ViewSets & Mass Assignment:** `hr/api_views.py`, `hr/serializers.py`, `hr/permissions.py` — 8 HR DRF ViewSets enforce `IsAuthenticated` only; `AdvanceSerializer` and `LeaveSerializer` allow mass-assigning `status: "approved"`; `CanProcessPayroll` grants full write access to `hr.view_payroll`; `IsHRStaff` grants full CRUD on `EmployeeViewSet` to read-only permission holders.
  4. **Missing RBAC on Employee Bulk Export/Import:** `hr/views/employee_views.py:616-652` (`employee_export`) and `hr/views/employee_import.py:16-202` (`employee_import`) allow unprivileged PII export and bulk employee creation/overwrite.
- **High (5):**
  1. **Biometric API Impersonation & DoS:** `hr/views/biometric_api.py:35-71, 112-262` — missing `agent_code` → `BiometricDevice` binding, unbounded `records` batch size, body-based `agent_secret`, non-string `TypeError`.
  2. **Missing RBAC on HR Settings, Templates & Biometric Maintenance:** `hr/views/other_views.py:57-390, 549-652` and `hr/views/biometric_advanced_views.py:36-46, 465-750`.
  3. **Race Conditions & Missing State Guards in Payroll/Advances:** `hr/views/payroll_advance_views.py:828-949` (`advance_pay` missing `select_for_update`, `advance_reject` missing `status == 'pending'` check) and `hr/services/payroll_service.py:625-674, 1349-1425` (`pay_payroll`/`approve_payroll` missing `select_for_update`).
  4. **Negative/Non-Finite Amount Injection in Payroll Lines:** `hr/views/payroll_line_ajax_views.py:109-113` (`payroll_line_update` turns deductions into payouts).
  5. **Salary Component Amount Disclosure:** `hr/views/employee_views.py:561-592` (`check_component_code` lacks RBAC and leaks exact component amounts).
- **Medium / Low:**
  - State-changing GET request in `hr/views/payroll_processing_views.py:215-256` (`calculate_single_payroll`).
  - Stored XSS / JS injection in `hr/views/payroll_advance_views.py:154-156` and `hr/views/employee_views.py:211, 421`.
  - Unvalidated integer query filters in `hr/views/employee_views.py:65-79`.

---

### Sub-Plan `4.2` — `product` (Standalone)
**Severity Breakdown:** 2 Critical, 4 High, 3 Medium, 1 Low

- **Critical (2):**
  1. **Unprivileged Stock Mutation & `MovementService` Bypass:** `product/views/main_views.py:3732-3756` (`stock_movement_create`), `3843-3895` (`stock_movement_delete`), and `3898-4088` (`add_stock_movement`, `product/urls.py:110`) — `@login_required` only, no RBAC, no `DataScopingService` warehouse scoping, direct `Stock.quantity` mutation without `transaction.atomic()` or GL entries, and single-step transfer creation + approval.
  2. **Unprivileged Bulk Product & Opening Stock Import:** `product/views/import_views.py:44-123` (`product_import`) — lacks `@require_permission('product.add_product')`, `product.change_product` (on `update_existing`), and `product.add_inventorymovement` + warehouse scoping (on opening stock).
- **High (4):**
  1. **Missing `@require_permission` on Catalog, Warehouse, Bundle, Image & Currency-Price Mutations:** `product/views/main_views.py:1437-1547, 2167-2865, 4363-4668, 5527-5739` (`product_reactivate`, `update_currency_prices` with negative-price acceptance, image upload/delete, `bundle_edit`, category/unit/warehouse CRUD & toggle).
  2. **Unprivileged Supplier Price Mutation, Negative Cost & Cost Leakage:** `product/views/main_views.py:5035-5325` (`add_supplier_price_api`, `edit_supplier_price_api`, `set_default_supplier_api`, `supplier_price_history_api`, `product_price_comparison_api`).
  3. **Negative `unit_cost` & Warehouse Scoping Bypass in Vouchers/Transfers:** `product/views/batch_voucher_views.py:95, 178, 220, 277, 400` (negative `unit_cost` corrupting WAC; `managed_warehouses.exists()` bypassing scoping when empty), plus missing scoping in `product/views/transfer_views.py:276-445` and `product/views/voucher_views.py:298-392, 616-654`.
  4. **Stored XSS in `data_table.html` & `page_header.html`:** `product/views/main_views.py:365-371, 940-946, 1365, 1798, 2604, 3343, 3461, 3802` (raw f-string HTML rendered with `|safe`).
- **Medium / Low:**
  - **URL Shadowing:** `product/urls.py:47` shadows `product/urls.py:182` (`api/available-products/`), making `GetAvailableProductsView` unreachable.
  - Confidential cost/price disclosure & unscoped CSV exports without formula-injection sanitization (`product/views/batch_voucher_views.py:457-473`, `product/views/invoice_lookup.py:18-388`, `product/views/main_views.py:4106-4340, 4705-4797, 5796-5824`).
  - `stock_adjust` bypassing `MovementService`, GL accounting, and `transaction.atomic()` (`product/views/main_views.py:3427-3440`).
  - Unvalidated integer query parameters across `voucher_views.py`, `transfer_views.py`, `batch_voucher_views.py`, and `main_views.py`.

---

### Sub-Plan `4.3` — `real_estate` + `printing_pricing`
**Severity Breakdown:** 2 Critical, 6 High, 5 Medium, 3 Low

- **Critical (2):**
  1. **Negative Deduction Fee / Penalty Refund Inflation (`real_estate`):** `real_estate/services/booking_service.py:910-911` (`UnitBookingService.cancel_booking`) and `real_estate/services/contract_service.py:292-293` (`PropertyContractService.terminate_contract`) — negative `approved_deduction_fees` or `penalty_amount` evaluates `min(-X, deposit) = -X`, inflating `net_refundable` beyond what the customer paid and disbursing excess cash from treasury.
  2. **`@csrf_exempt` Order Service/Price Tampering (`printing_pricing`):** `printing_pricing/views/api_views.py:1523-1636` (`SaveOrderServiceSupplierAPIView`) — `@csrf_exempt`, lacks `printing_pricing.change_printingorder`, lacks `approved`/`completed` status lock, and accepts negative `quantity`, `unit_price`, and `setup_cost`.
- **High (6):**
  1. **Hardcoded CEO Override Token Secret (`real_estate`):** `real_estate/services/broker_service.py:50-55` (`secret_salt = "MWHEBA_CEO_SECRET"` with plain SHA-256 and no expiration/HMAC).
  2. **Negative Values & Unbounded Rates/Imports (`real_estate`):** `real_estate/views/finishing_views.py:537-568` (`ApiAddFinishingOrderItemView`), `real_estate/views/unit_views.py:280-298` (`UnitUpdateView`), `real_estate/views/contractor_views.py:349-358, 485-494, 728-768` (certificate rates/deductions + Excel import size/extension), `real_estate/views/broker_views.py:172, 245` (`default_commission_rate`).
  3. **Missing RBAC on Matrix, Finishing & Contractor BOQ/IBAN API (`real_estate`):** `real_estate/views/matrix_views.py:36, 148`, `real_estate/views/contractor_contract_views.py:504-543` (`ApiContractorContractItemsView` leaks `assigned_bank_iban` and BOQ rates), `real_estate/views/finishing_views.py:61, 161, 194, 343, 369, 456`.
  4. **Stored XSS in `OrderDetailView` (`printing_pricing`):** `printing_pricing/views/order_views.py:363-367` (`customer_display_name` in `page_subtitle|safe`).
  5. **Overbroad `is_staff` Privilege Escalation (`printing_pricing`):** `printing_pricing/views/order_views.py:1588-1608` (`approve_order` lets any `is_staff=True` user bypass permissions and SoD to approve orders and generate `WorkOrder`s).
  6. **Unprivileged Cost/Credit Disclosure (`printing_pricing`):** `printing_pricing/views/api_views.py:30-44, 169-203, 262, 409, 1045, 1426, 1466, 1639-1700` (`BaseAPIView` authenticated-only access + `OrderSummaryAPIView` leaking `estimated_cost`/`unit_price` when `can_view_costs=False`).
- **Medium / Low:**
  - State-changing GET write in `real_estate/views/finishing_views.py:456-473` (`FinishingOrderWizardView`).
  - Open Redirect via `HTTP_REFERER` in `real_estate/views/broker_views.py:332, 348, 366`.
  - Defense-in-depth per-action permission check in `real_estate/views/booking_views.py:97-248` (`BookingDetailView.post`).
  - Missing `InvalidOperation` import causing 500 `NameError` in `real_estate/views/contract_views.py:2, 219`, plus unvalidated int filters across `real_estate` views.
  - `printing_pricing/views/order_views.py:1528-1547` (`calculate_order_cost` missing write perm & status lock), `1479-1505` (`DashboardView` scoping leak), `1658` (broken permission codename typo `add_pricingorder` -> `add_printingorder`), and unnecessary `@csrf_exempt` in `printing_pricing/views/api_views.py:107, 136`.

---

### Sub-Plan `4.4` — `corporate_erp` / `config` + `customer`
**Severity Breakdown:** 1 Critical, 4 High, 5 Medium, 4 Low

- **Critical (1):**
  1. **Unauthenticated `MEDIA_ROOT` Exposure in Production:** `corporate_erp/urls.py:124-130` unconditionally serves `MEDIA_ROOT` via `django.views.static.serve` even when `DEBUG=False`, exposing HR contracts, IDs, medical files, and invoices without authentication.
- **High (4):**
  1. **500 MB Upload Memory DoS Override:** `corporate_erp/settings.py:1442-1443` overwrites `DATA_UPLOAD_MAX_MEMORY_SIZE` and `FILE_UPLOAD_MAX_MEMORY_SIZE` from 5MB/10MB to 500MB.
  2. **Missing RBAC + Stored XSS in Customer Settings:** `customer/views_settings/*.py` and `customer/views.py:207, 212, 599-605` (`CustomerTier`, `PaymentTerm`, `CustomerGeneralSettings` lack RBAC and render raw HTML f-strings with `|safe`).
  3. **Negative/Zero Amount Injection in Customer Advances:** `customer/views.py:1832-1885` (`add_customer_advance_action`).
  4. **Credit Limit Governance Bypass:** `customer/forms.py:139-154` (`CustomerForm` makes `can_manage_credit` evaluate `True` on creation or basic `change_customer`).
- **Medium / Low:**
  - `allocate_customer_prepaid` permission mismatch / unhandled `Decimal()`, and `allocate_prepaid_bulk` missing `REAL_ESTATE` exclusion & FX conversion (`customer`).
  - `CorsMiddleware` ordering & hardcoded fallback secrets (`WEBHOOK_DEFAULT_SECRET`, `ANONYMIZATION_SALT`) in `corporate_erp/settings.py:177, 1091, 1226`.
  - Unauthenticated `/health/` & `/ready/` endpoints exposing raw `str(e)` (`core/health_check.py`).
  - `os.popen('date')` in `config/bundle_system_config.py:231`.
  - Production CSP `'unsafe-inline'`/`'unsafe-eval'` (`core/csp_config_advanced.py`), `testserver` in default `ALLOWED_HOSTS` (`corporate_erp/settings.py:77`), missing `SECURE_PROXY_SSL_HEADER` (`corporate_erp/settings.py:374-386`).
  - Unvalidated integer query filters in `customer/views.py:52-59` and `payment_term_views.py:179`.

---

## 4. Cross-Module Dependencies & Standard Verification Gate

### Cross-Cutting Coordination
1. **`MEDIA_ROOT` Serving (`4.4`):** Securing `MEDIA_ROOT` in `corporate_erp/urls.py` affects media attachments across `hr`, `customer`, `product`, and `real_estate`. Protected media download/view routes or X-Accel-Redirect/auth-gated views must preserve legitimate authenticated UI previews and print templates.
2. **Shared `page_header.html` (`4.2`, `4.3`, `4.4`):** `templates/shared/page_header.html:124-126` renders `{{ page_subtitle|safe }}`. Every caller passing dynamic strings (`product`, `printing_pricing`, `customer`, etc.) must build `page_subtitle` via `django.utils.html.format_html()` before tightening `|safe`.

### Standard Verification Gate (Required for Every Sub-Plan)
1. `python manage.py check` → 0 issues.
2. Targeted `pytest` security test suite for the active sub-plan + cumulative regression run across Phases 1–3 (`core`, `financial`, `sale`).
3. `bandit -r <subplan_modules> -ll -q` → 0 unmitigated Medium/High findings.
4. `ruff check <subplan_modules> --select S` → 0 unmitigated security lints.
5. Separate Git commit per completed sub-plan.
