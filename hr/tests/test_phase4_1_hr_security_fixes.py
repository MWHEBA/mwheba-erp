"""
Security regression tests for Phase 4.1 (HR Module).
Covers Batch 1: Salary components RBAC, user account linking/unlinking,
employee export/import RBAC, CSV formula neutralization, and negative/non-finite guards.
"""
from datetime import date
from decimal import Decimal
import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from hr.models import Department, Employee, JobTitle, SalaryComponent

User = get_user_model()


@pytest.fixture
def hr_fixtures(db):
    admin_user = User.objects.create_user(
        username="hr_super",
        email="hr_super@example.com",
        password="Pass1234!",
        is_superuser=True,
        is_staff=True,
    )
    hr_manager = User.objects.create_user(
        username="hr_mgr",
        email="hr_mgr@example.com",
        password="Pass1234!",
    )
    change_emp_perm = Permission.objects.get(
        content_type__app_label="hr",
        codename="change_employee",
    )
    view_emp_perm = Permission.objects.get(
        content_type__app_label="hr",
        codename="view_employee",
    )
    hr_manager.user_permissions.add(change_emp_perm, view_emp_perm)

    unpriv_user = User.objects.create_user(
        username="unpriv_hr",
        email="unpriv_hr@example.com",
        password="Pass1234!",
    )
    target_user = User.objects.create_user(
        username="target_emp_user",
        email="target_emp@example.com",
        password="Pass1234!",
    )

    dept = Department.objects.create(code="HR-SEC", name_ar="قسم الاختبار")
    job = JobTitle.objects.create(code="DEV-SEC", title_ar="مهندس", department=dept)

    employee = Employee.objects.create(
        employee_number="EMP-SEC-01",
        name="=CMD|' /C calc'!A0",
        national_id="29001011234567",
        birth_date=date(1990, 1, 1),
        gender="male",
        marital_status="single",
        work_email="emp_sec@example.com",
        mobile_phone="01012345678",
        address="القاهرة",
        city="القاهرة",
        department=dept,
        job_title=job,
        hire_date=date(2024, 1, 1),
        created_by=admin_user,
    )

    component = SalaryComponent.objects.create(
        employee=employee,
        code="ALLOW_TEST",
        name="بدل انتقال",
        component_type="earning",
        amount=Decimal("500.00"),
        effective_from=date(2024, 1, 1),
    )

    return {
        "admin": admin_user,
        "hr_manager": hr_manager,
        "unpriv": unpriv_user,
        "target_user": target_user,
        "employee": employee,
        "component": component,
    }


@pytest.mark.django_db
class TestBatch1SalaryComponentRBAC:
    def test_unprivileged_blocked_from_salary_component_views(self, client, hr_fixtures):
        client.force_login(hr_fixtures["unpriv"])
        emp = hr_fixtures["employee"]
        comp = hr_fixtures["component"]

        get_urls = [
            reverse("hr:employee_salary_components", kwargs={"employee_id": emp.pk}),
            reverse("hr:unified_salary_component_create", kwargs={"employee_id": emp.pk}),
            reverse("hr:salary_component_delete", kwargs={"employee_id": emp.pk, "component_id": comp.pk}),
        ]
        for url in get_urls:
            resp = client.get(url)
            assert resp.status_code == 403, f"Expected 403 for GET {url}, got {resp.status_code}"

        post_urls = [
            reverse("hr:unified_salary_component_create", kwargs={"employee_id": emp.pk}),
            reverse("hr:salary_component_delete", kwargs={"employee_id": emp.pk, "component_id": comp.pk}),
            reverse("hr:salary_component_toggle_active", kwargs={"employee_id": emp.pk, "component_id": comp.pk}),
            reverse("hr:get_template_details"),
            reverse("hr:get_form_preview"),
            reverse("hr:validate_component_name"),
            reverse("hr:salary_component_classify", kwargs={"employee_id": emp.pk}),
            reverse("hr:salary_component_bulk_renew", kwargs={"employee_id": emp.pk}),
        ]
        for url in post_urls:
            resp = client.post(url, data={})
            assert resp.status_code == 403, f"Expected 403 for POST {url}, got {resp.status_code}"

    def test_hr_manager_can_open_delete_modal_and_delete(self, client, hr_fixtures):
        client.force_login(hr_fixtures["hr_manager"])
        emp = hr_fixtures["employee"]
        comp = hr_fixtures["component"]
        delete_url = reverse("hr:salary_component_delete", kwargs={"employee_id": emp.pk, "component_id": comp.pk})

        get_resp = client.get(delete_url)
        assert get_resp.status_code == 200

        post_resp = client.post(delete_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        assert post_resp.status_code == 200
        assert post_resp.json()["success"] is True
        assert not SalaryComponent.objects.filter(pk=comp.pk).exists()


@pytest.mark.django_db
class TestBatch1UserLinkingAndPrivilegeEscalation:
    def test_unprivileged_cannot_create_link_or_unlink_user(self, client, hr_fixtures):
        client.force_login(hr_fixtures["unpriv"])
        emp = hr_fixtures["employee"]

        for name, data in [
            ("hr:employee_create_user", {"username": "x", "password": "y"}),
            ("hr:employee_link_user", {"user_id": hr_fixtures["target_user"].pk}),
            ("hr:employee_unlink_user", {}),
        ]:
            resp = client.post(reverse(name, kwargs={"pk": emp.pk}), data=data)
            assert resp.status_code == 403

    def test_unlink_requires_post_and_non_superuser_cannot_link_or_unlink_superuser(self, client, hr_fixtures):
        client.force_login(hr_fixtures["hr_manager"])
        emp = hr_fixtures["employee"]
        admin = hr_fixtures["admin"]

        # GET on unlink must return 405
        get_unlink = client.get(reverse("hr:employee_unlink_user", kwargs={"pk": emp.pk}))
        assert get_unlink.status_code == 405

        # Non-superuser HR manager cannot link a superuser account
        link_resp = client.post(
            reverse("hr:employee_link_user", kwargs={"pk": emp.pk}),
            data={"user_id": admin.pk},
        )
        assert link_resp.status_code == 302
        emp.refresh_from_db()
        assert emp.user is None

        # Even if linked by superuser, non-superuser HR manager cannot unlink superuser
        emp.user = admin
        emp.save()
        unlink_resp = client.post(reverse("hr:employee_unlink_user", kwargs={"pk": emp.pk}))
        assert unlink_resp.status_code == 302
        emp.refresh_from_db()
        assert emp.user == admin

        # HR manager CAN link and unlink a normal user
        emp.user = None
        emp.save()
        ok_link = client.post(
            reverse("hr:employee_link_user", kwargs={"pk": emp.pk}),
            data={"user_id": hr_fixtures["target_user"].pk},
        )
        assert ok_link.status_code == 302
        emp.refresh_from_db()
        assert emp.user == hr_fixtures["target_user"]

        ok_unlink = client.post(reverse("hr:employee_unlink_user", kwargs={"pk": emp.pk}))
        assert ok_unlink.status_code == 302
        emp.refresh_from_db()
        assert emp.user is None


@pytest.mark.django_db
class TestBatch1EmployeeExportImportAndCodeCheck:
    def test_unprivileged_blocked_from_export_import_and_component_code_check(self, client, hr_fixtures):
        client.force_login(hr_fixtures["unpriv"])
        emp = hr_fixtures["employee"]

        assert client.get(reverse("hr:employee_export")).status_code == 403
        assert client.post(reverse("hr:employee_import"), data={}).status_code == 403
        assert (
            client.post(
                reverse("hr:check_component_code", kwargs={"employee_id": emp.pk}),
                data=json.dumps({"code": "ALLOW_TEST"}),
                content_type="application/json",
            ).status_code
            == 403
        )

    def test_employee_import_requires_post_and_enforces_size_limit(self, client, hr_fixtures):
        client.force_login(hr_fixtures["hr_manager"])
        assert client.get(reverse("hr:employee_import")).status_code == 405

        oversized = SimpleUploadedFile("big.csv", b"a" * (5 * 1024 * 1024 + 10), content_type="text/csv")
        resp = client.post(reverse("hr:employee_import"), data={"import_file": oversized}, follow=True)
        assert resp.status_code == 200
        assert "5 ميجابايت" in resp.content.decode("utf-8")

    def test_employee_csv_export_neutralizes_formula_injection(self, client, hr_fixtures):
        client.force_login(hr_fixtures["hr_manager"])
        resp = client.get(reverse("hr:employee_export") + "?format=csv&department=invalid")
        assert resp.status_code == 200
        body = resp.content.decode("utf-8-sig")
        assert "'=CMD|' /C calc'!A0" in body


# ==================== BATCH 2 TESTS ====================


@pytest.mark.django_db
class TestBatch2HRDRFPermissionsAndMassAssignment:
    def test_payroll_viewset_blocks_readonly_writes_and_locked_payrolls(self, client, hr_fixtures):
        from hr.models import Contract, Payroll

        emp = hr_fixtures["employee"]
        contract = Contract.objects.create(
            employee=emp,
            contract_number="CNT-SEC-01",
            contract_type="full_time",
            start_date=date(2024, 1, 1),
            basic_salary=Decimal("5000.00"),
            status="active",
            created_by=hr_fixtures["admin"],
        )
        payroll = Payroll.objects.create(
            employee=emp,
            month=date(2024, 6, 1),
            contract=contract,
            basic_salary=Decimal("5000.00"),
            gross_salary=Decimal("5000.00"),
            net_salary=Decimal("5000.00"),
            status="approved",
            processed_by=hr_fixtures["admin"],
        )

        # Read-only view_payroll user can GET but cannot POST/PATCH/DELETE
        ro_user = User.objects.create_user(
            username="payroll_ro",
            email="payroll_ro@example.com",
            password="Pass1234!",
        )
        ro_user.user_permissions.add(
            Permission.objects.get(content_type__app_label="hr", codename="view_payroll")
        )
        client.force_login(ro_user)
        detail_url = reverse("hr:hr_api:payroll-detail", kwargs={"pk": payroll.pk})
        assert client.get(detail_url).status_code == 200
        assert client.patch(detail_url, data=json.dumps({"notes": "x"}), content_type="application/json").status_code == 403
        assert client.delete(detail_url).status_code == 403

        # Even can_process_payroll user cannot PATCH or DELETE an approved/paid payroll
        proc_user = User.objects.create_user(
            username="payroll_proc",
            email="payroll_proc@example.com",
            password="Pass1234!",
        )
        proc_user.user_permissions.add(
            Permission.objects.get(content_type__app_label="hr", codename="can_process_payroll")
        )
        client.force_login(proc_user)
        assert client.patch(detail_url, data=json.dumps({"notes": "tamper"}), content_type="application/json").status_code == 403
        assert client.delete(detail_url).status_code == 403

    def test_employee_viewset_blocks_delete_with_only_add_employee(self, client, hr_fixtures):
        add_only = User.objects.create_user(
            username="emp_add_only",
            email="emp_add_only@example.com",
            password="Pass1234!",
        )
        add_only.user_permissions.add(
            Permission.objects.get(content_type__app_label="hr", codename="add_employee")
        )
        client.force_login(add_only)
        detail_url = reverse("hr:hr_api:employee-detail", kwargs={"pk": hr_fixtures["employee"].pk})
        assert client.delete(detail_url).status_code == 403

    def test_catalog_viewsets_block_unprivileged_writes(self, client, hr_fixtures):
        client.force_login(hr_fixtures["unpriv"])
        assert client.post(
            reverse("hr:hr_api:department-list"),
            data=json.dumps({"code": "X", "name_ar": "X"}),
            content_type="application/json",
        ).status_code == 403
        assert client.post(
            reverse("hr:hr_api:shift-list"),
            data=json.dumps({"name": "S", "shift_type": "morning", "start_time": "09:00", "end_time": "17:00"}),
            content_type="application/json",
        ).status_code == 403

    def test_leave_and_advance_serializers_prevent_mass_assignment_and_idor(self, client, hr_fixtures):
        from hr.models import Contract, Leave, LeaveType

        emp = hr_fixtures["employee"]
        other_emp_user = hr_fixtures["target_user"]
        dept = emp.department
        job = emp.job_title
        other_emp = Employee.objects.create(
            user=other_emp_user,
            employee_number="EMP-SEC-02",
            name="موظف آخر",
            national_id="29101011234567",
            birth_date=date(1991, 1, 1),
            gender="male",
            marital_status="single",
            work_email="emp_sec2@example.com",
            mobile_phone="01012345679",
            address="القاهرة",
            city="القاهرة",
            department=dept,
            job_title=job,
            hire_date=date(2024, 1, 1),
            created_by=hr_fixtures["admin"],
        )
        Contract.objects.create(
            employee=other_emp,
            contract_number="CNT-SEC-02",
            contract_type="full_time",
            start_date=date(2024, 1, 1),
            basic_salary=Decimal("8000.00"),
            status="active",
            created_by=hr_fixtures["admin"],
        )
        leave_type = LeaveType.objects.create(name_ar="سنوية", code="ANN-SEC", max_days_per_year=21)

        client.force_login(other_emp_user)
        # Attempt mass-assigning status='approved' & spoofing another employee on LeaveViewSet
        leave_resp = client.post(
            reverse("hr:hr_api:leave-list"),
            data=json.dumps({
                "employee": emp.pk,
                "leave_type": leave_type.pk,
                "start_date": "2024-07-01",
                "end_date": "2024-07-02",
                "reason": "test",
                "status": "approved",
                "approved_by": hr_fixtures["admin"].pk,
            }),
            content_type="application/json",
        )
        assert leave_resp.status_code == 201
        created_leave = Leave.objects.get(pk=leave_resp.json()["id"])
        assert created_leave.employee == other_emp
        assert created_leave.status == "pending"
        assert created_leave.approved_by is None

        # Attempt probing emp's salary (emp has NO contract) via AdvanceViewSet.create:
        # Must force other_emp (which HAS active contract 8000) instead of leaking emp's contract status
        adv_resp = client.post(
            reverse("hr:hr_api:advance-list"),
            data=json.dumps({
                "employee": emp.pk,
                "amount": "500.00",
                "reason": "test",
                "status": "approved",
            }),
            content_type="application/json",
        )
        assert adv_resp.status_code == 201
        assert adv_resp.json()["employee"] == other_emp.pk
        assert adv_resp.json()["status"] == "pending"


@pytest.mark.django_db
class TestBatch2BiometricAndSettingsRBAC:
    def test_biometric_bridge_sync_enforces_device_binding_batch_limit_and_type_check(self, client, hr_fixtures, settings):
        from hr.models import BiometricDevice

        BiometricDevice.objects.create(
            device_name="Device A",
            device_code="DEV-A",
            serial_number="SN-DEV-A",
            ip_address="192.168.1.10",
            port=4370,
            created_by=hr_fixtures["admin"],
        )
        BiometricDevice.objects.create(
            device_name="Device B",
            device_code="DEV-B",
            serial_number="SN-DEV-B",
            ip_address="192.168.1.11",
            port=4370,
            created_by=hr_fixtures["admin"],
        )
        settings.BRIDGE_AGENTS = {"DEV-A": "secret-a"}
        url = reverse("hr:biometric_bridge_sync")

        # Non-string secret must return 403 (not 500 TypeError)
        bad_type_resp = client.post(
            url,
            data=json.dumps({"agent_code": "DEV-A", "agent_secret": 12345, "records": []}),
            content_type="application/json",
        )
        assert bad_type_resp.status_code == 403

        # Cross-device spoofing must return 403
        spoof_resp = client.post(
            url,
            data=json.dumps({"agent_code": "DEV-A", "device_code": "DEV-B", "records": []}),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer secret-a",
        )
        assert spoof_resp.status_code == 403

        # Oversized batch > 1000 must return 400
        oversized_resp = client.post(
            url,
            data=json.dumps({"agent_code": "DEV-A", "records": [{} for _ in range(1001)]}),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer secret-a",
        )
        assert oversized_resp.status_code == 400

    def test_employee_shift_api_allows_self_and_blocks_cross_employee(self, client, hr_fixtures):
        emp = hr_fixtures["employee"]
        other_user = hr_fixtures["target_user"]
        other_emp = Employee.objects.create(
            user=other_user,
            employee_number="EMP-SEC-03",
            name="موظف وردية",
            national_id="29201011234567",
            birth_date=date(1992, 1, 1),
            gender="male",
            marital_status="single",
            work_email="emp_sec3@example.com",
            mobile_phone="01012345670",
            address="القاهرة",
            city="القاهرة",
            department=emp.department,
            job_title=emp.job_title,
            hire_date=date(2024, 1, 1),
            created_by=hr_fixtures["admin"],
        )
        client.force_login(other_user)
        assert client.get(reverse("hr:employee_shift_api", kwargs={"pk": other_emp.pk})).status_code == 200
        assert client.get(reverse("hr:employee_shift_api", kwargs={"pk": emp.pk})).status_code == 403

    def test_unprivileged_blocked_from_hr_settings_templates_and_biometric_maintenance(self, client, hr_fixtures):
        from hr.models import SalaryComponentTemplate

        tpl = SalaryComponentTemplate.objects.create(
            name="قالب اختبار",
            code="TPL_SEC",
            component_type="earning",
            default_amount=Decimal("100.00"),
        )
        client.force_login(hr_fixtures["unpriv"])
        assert client.get(reverse("hr:hr_settings")).status_code == 403
        assert client.get(reverse("hr:leave_policy_settings")).status_code == 403
        assert client.get(reverse("hr:salary_component_templates_list")).status_code == 403
        assert client.get(reverse("hr:salary_component_template_delete", kwargs={"pk": tpl.pk})).status_code == 403
        assert client.post(reverse("hr:salary_component_template_delete", kwargs={"pk": tpl.pk})).status_code == 403
        assert client.post(reverse("hr:api_cleanup_old_logs"), data={}).status_code == 403
        assert client.post(reverse("hr:api_reset_month_processing"), data={}).status_code == 403


# ==================== BATCH 3 TESTS ====================


@pytest.mark.django_db
class TestBatch3ConcurrencyLocksAndValidation:
    def test_advance_reject_and_pay_enforce_post_and_status_locks(self, client, hr_fixtures):
        from hr.models import Advance
        from financial.models import ChartOfAccounts, AccountType

        emp = hr_fixtures["employee"]
        adv = Advance.objects.create(
            employee=emp,
            amount=Decimal("1000.00"),
            reason="سلفة اختبار",
            installments_count=2,
            installment_amount=Decimal("500.00"),
            remaining_amount=Decimal("1000.00"),
            deduction_start_month=date(2024, 7, 1),
            status="paid",
        )
        acc_type = AccountType.objects.create(
            code="CASH-SEC",
            name="نقدية",
            category="asset",
            nature="debit",
        )
        ChartOfAccounts.objects.create(
            code="1010-SEC",
            name="خزينة اختبار",
            account_type=acc_type,
            is_active=True,
        )

        client.force_login(hr_fixtures["admin"])

        # GET must return 405 on advance_reject and advance_pay
        reject_url = reverse("hr:advance_reject", kwargs={"pk": adv.pk})
        pay_url = reverse("hr:advance_pay", kwargs={"pk": adv.pk})
        assert client.get(reject_url).status_code == 405
        assert client.get(pay_url).status_code == 405

        # Rejecting an already-paid advance must be refused (status stays 'paid')
        rej_resp = client.post(reject_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        assert rej_resp.status_code == 400
        adv.refresh_from_db()
        assert adv.status == "paid"

        # Paying an already-paid advance must be refused (status stays 'paid')
        pay_resp = client.post(
            pay_url,
            data={"payment_account": "1010-SEC"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        assert pay_resp.status_code == 400

    def test_payroll_service_pay_payroll_refuses_double_payment(self, hr_fixtures):
        from hr.models import Contract, Payroll
        from hr.services.payroll_service import PayrollService
        from financial.models import ChartOfAccounts, AccountType

        emp = hr_fixtures["employee"]
        contract = Contract.objects.create(
            employee=emp,
            contract_number="CNT-SEC-03",
            contract_type="full_time",
            start_date=date(2024, 1, 1),
            basic_salary=Decimal("6000.00"),
            status="active",
            created_by=hr_fixtures["admin"],
        )
        payroll = Payroll.objects.create(
            employee=emp,
            month=date(2024, 8, 1),
            contract=contract,
            basic_salary=Decimal("6000.00"),
            gross_salary=Decimal("6000.00"),
            net_salary=Decimal("6000.00"),
            status="paid",
            processed_by=hr_fixtures["admin"],
        )
        acc_type = AccountType.objects.create(
            code="CASH-SEC2",
            name="نقدية 2",
            category="asset",
            nature="debit",
        )
        account = ChartOfAccounts.objects.create(
            code="1011-SEC",
            name="خزينة اختبار 2",
            account_type=acc_type,
            is_active=True,
        )

        with pytest.raises(ValueError):
            PayrollService.pay_payroll(payroll, hr_fixtures["admin"], account)

    def test_payroll_line_update_and_add_reject_negative_nan_and_infinity(self, client, hr_fixtures):
        from hr.models import Contract, Payroll, PayrollLine

        emp = hr_fixtures["employee"]
        contract = Contract.objects.create(
            employee=emp,
            contract_number="CNT-SEC-04",
            contract_type="full_time",
            start_date=date(2024, 1, 1),
            basic_salary=Decimal("5000.00"),
            status="active",
            created_by=hr_fixtures["admin"],
        )
        payroll = Payroll.objects.create(
            employee=emp,
            month=date(2024, 9, 1),
            contract=contract,
            basic_salary=Decimal("5000.00"),
            gross_salary=Decimal("5000.00"),
            net_salary=Decimal("5000.00"),
            status="calculated",
            processed_by=hr_fixtures["admin"],
        )
        line = PayrollLine.objects.create(
            payroll=payroll,
            code="OVERTIME",
            name="إضافي",
            component_type="earning",
            source="adjustment",
            amount=Decimal("200.00"),
            rate=Decimal("0"),
            quantity=Decimal("1"),
            order=1,
        )

        client.force_login(hr_fixtures["admin"])
        update_url = reverse("hr:payroll_line_update", kwargs={"line_pk": line.pk})
        add_url = reverse("hr:payroll_line_add", kwargs={"pk": payroll.pk})

        for bad_val in ("-100", "NaN", "Infinity"):
            upd_resp = client.patch(
                update_url,
                data=json.dumps({"amount": bad_val}),
                content_type="application/json",
            )
            assert upd_resp.status_code == 400

            add_resp = client.post(
                add_url,
                data=json.dumps({"name": "بند", "type": "earning", "amount": bad_val}),
                content_type="application/json",
            )
            assert add_resp.status_code == 400

    def test_calculate_single_payroll_requires_post(self, client, hr_fixtures):
        client.force_login(hr_fixtures["admin"])
        url = reverse("hr:calculate_single_payroll", kwargs={"employee_id": hr_fixtures["employee"].pk})
        assert client.get(url + "?month=2024-09").status_code == 405

    def test_employee_list_guards_int_filters_and_escapes_js_xss(self, client, hr_fixtures):
        emp = hr_fixtures["employee"]
        emp.status = "terminated"
        emp.name = 'test");alert(1);//'
        emp.save()

        client.force_login(hr_fixtures["admin"])
        resp = client.get(reverse("hr:employee_list") + "?department=abc&job_title=xyz&status=terminated")
        assert resp.status_code == 200
        html = resp.content.decode("utf-8")
        assert 'reinstateEmployee(' in html
        assert '");alert(1);//' not in html


# ==================== BATCH 4 TESTS ====================


@pytest.mark.django_db
class TestBatch4RemainingHRViewsRBAC:
    def test_unprivileged_blocked_from_penalties_attendance_leave_reports_biometric_and_org(self, client, hr_fixtures):
        from hr.models import AttendanceSummary, BiometricDevice, PenaltyReward, Shift

        emp = hr_fixtures["employee"]
        pr = PenaltyReward.objects.create(
            employee=emp,
            category="reward",
            date=date(2024, 9, 1),
            month=date(2024, 9, 1),
            calculation_method="fixed",
            value=Decimal("200.00"),
            calculated_amount=Decimal("200.00"),
            reason="مكافأة اختبار",
            status="pending",
            created_by=hr_fixtures["admin"],
        )
        summary = AttendanceSummary.objects.create(
            employee=emp,
            month=date(2024, 9, 1),
            total_working_days=22,
            present_days=22,
        )
        device = BiometricDevice.objects.create(
            device_name="Device C",
            device_code="DEV-C",
            serial_number="SN-DEV-C",
            ip_address="192.168.1.12",
            port=4370,
            created_by=hr_fixtures["admin"],
        )
        shift = Shift.objects.create(
            name="صباحي",
            shift_type="morning",
            start_time="09:00",
            end_time="17:00",
        )

        client.force_login(hr_fixtures["unpriv"])

        blocked_gets = [
            reverse("hr:leave_encashment_process"),
            reverse("hr:leave_balance_rollover"),
            reverse("hr:payroll_report"),
            reverse("hr:biometric_device_download_agent", kwargs={"pk": device.pk}),
        ]
        for url in blocked_gets:
            assert client.get(url).status_code == 403, f"Expected 403 for GET {url}"

        blocked_posts = [
            reverse("hr:penalty_reward_create"),
            reverse("hr:penalty_reward_approve", kwargs={"pk": pr.pk}),
            reverse("hr:approve_attendance_summary", kwargs={"pk": summary.pk}),
            reverse("hr:override_attendance_summary_overtime", kwargs={"pk": summary.pk}),
            reverse("hr:department_delete", kwargs={"pk": emp.department.pk}),
            reverse("hr:shift_delete", kwargs={"pk": shift.pk}),
        ]
        for url in blocked_posts:
            assert client.post(url, data={}).status_code == 403, f"Expected 403 for POST {url}"

    def test_permission_detail_allows_owner_and_blocks_cross_employee(self, client, hr_fixtures):
        from datetime import time
        from hr.models import PermissionRequest, PermissionType

        emp = hr_fixtures["employee"]
        other_user = hr_fixtures["target_user"]
        other_emp = Employee.objects.create(
            user=other_user,
            employee_number="EMP-SEC-04",
            name="موظف إذن",
            national_id="29301011234567",
            birth_date=date(1993, 1, 1),
            gender="male",
            marital_status="single",
            work_email="emp_sec4@example.com",
            mobile_phone="01012345671",
            address="القاهرة",
            city="القاهرة",
            department=emp.department,
            job_title=emp.job_title,
            hire_date=date(2024, 1, 1),
            created_by=hr_fixtures["admin"],
        )
        ptype = PermissionType.objects.create(name_ar="تأخير", code="LATE-SEC")
        own_perm = PermissionRequest.objects.create(
            employee=other_emp,
            permission_type=ptype,
            date=date(2024, 9, 2),
            start_time=time(9, 0),
            end_time=time(10, 0),
            duration_hours=Decimal("1.00"),
            reason="ظرف طارئ",
        )
        other_perm = PermissionRequest.objects.create(
            employee=emp,
            permission_type=ptype,
            date=date(2024, 9, 2),
            start_time=time(9, 0),
            end_time=time(10, 0),
            duration_hours=Decimal("1.00"),
            reason="إذن آخر",
        )

        client.force_login(other_user)
        assert client.get(reverse("hr:permission_detail", kwargs={"pk": own_perm.pk})).status_code == 200
        assert client.get(reverse("hr:permission_detail", kwargs={"pk": other_perm.pk})).status_code == 403

    def test_override_attendance_overtime_rejects_nan_and_infinity(self, client, hr_fixtures):
        from hr.models import AttendanceSummary

        summary = AttendanceSummary.objects.create(
            employee=hr_fixtures["employee"],
            month=date(2024, 10, 1),
            total_working_days=22,
            present_days=22,
        )
        client.force_login(hr_fixtures["admin"])
        url = reverse("hr:override_attendance_summary_overtime", kwargs={"pk": summary.pk})
        for bad_val in ("NaN", "Infinity", "-5"):
            resp = client.post(
                url,
                data=json.dumps({"approved_overtime_hours": bad_val}),
                content_type="application/json",
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            assert resp.status_code == 400
