import json
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.middleware.csrf import CsrfViewMiddleware
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

from cheques.models import Cheque, ChequeStatus, ChequeType
from cheques.services.dual_signature_service import DualSignatureService
from financial.exceptions import FinancialCoreError
from financial.models import AccountingPeriod, ChartOfAccounts, AccountType, Currency, FiscalYear
from financial.models.approval import EnterpriseApprovalRequest, EnterpriseApprovalRule, EnterpriseApprovalStep
from financial.models.treasury_access import UserTreasuryAccess
from financial.services.approval_service import ApprovalService
from financial.services.period_control_service import PeriodControlService
from governance.views.payroll_signal_dashboard import PayrollSignalControlView

User = get_user_model()


@pytest.mark.django_db
class TestTreasuryAssignmentPrivilegeEscalationFix:
    """اختبارات منع تصعيد الصلاحيات في واجهات إسناد الخزائن."""

    def setup_method(self):
        self.client = Client()
        self.superuser = User.objects.create_user(
            username="tr_super",
            email="tr_super@test.local",
            password="TrSuperPass123!",
            is_superuser=True,
            is_staff=True,
        )
        self.coa_user = User.objects.create_user(
            username="tr_coa_only",
            email="tr_coa_only@test.local",
            password="TrCoaPass123!",
        )
        ct_coa = ContentType.objects.get_for_model(ChartOfAccounts)
        self.coa_user.user_permissions.add(
            Permission.objects.get(content_type=ct_coa, codename="add_chartofaccounts"),
            Permission.objects.get(content_type=ct_coa, codename="change_chartofaccounts"),
            Permission.objects.get(content_type=ct_coa, codename="delete_chartofaccounts"),
        )

        self.access_mgr = User.objects.create_user(
            username="tr_access_mgr",
            email="tr_access_mgr@test.local",
            password="TrMgrPass123!",
        )
        ct_ta = ContentType.objects.get_for_model(UserTreasuryAccess)
        self.access_mgr.user_permissions.add(
            Permission.objects.get(content_type=ct_ta, codename="add_usertreasuryaccess"),
            Permission.objects.get(content_type=ct_ta, codename="change_usertreasuryaccess"),
            Permission.objects.get(content_type=ct_ta, codename="delete_usertreasuryaccess"),
        )

        acc_type = AccountType.objects.create(
            code="CASH_SEC",
            name="نقدية اختبار",
            category="asset",
            nature="debit",
        )
        self.treasury = ChartOfAccounts.objects.create(
            code="101099",
            name="خزينة اختبار أمان",
            account_type=acc_type,
            is_cash_account=True,
            is_leaf=True,
            is_active=True,
        )

    def test_chartofaccounts_only_user_cannot_assign_or_toggle_treasury(self):
        """مستخدم يملك صلاحيات دليل الحسابات فقط لا يمكنه إسناد خزينة."""
        self.client.force_login(self.coa_user)
        res = self.client.post(
            reverse("financial:treasury_assignment_bulk_save_api"),
            data=json.dumps({
                "user_ids": [self.coa_user.id],
                "treasury_id": self.treasury.id,
                "can_deposit": True,
                "can_disburse": True,
            }),
            content_type="application/json",
        )
        assert res.status_code in (302, 403)
        assert not UserTreasuryAccess.objects.filter(user=self.coa_user, treasury=self.treasury).exists()

    def test_non_superuser_cannot_self_escalate_or_delete_own_treasury(self):
        """مدير إسناد غير superuser لا يمكنه منح أو تعديل أو حذف صلاحياته الشخصية على الخزينة."""
        self.client.force_login(self.access_mgr)

        # محاولة منح نفسه
        res_bulk = self.client.post(
            reverse("financial:treasury_assignment_bulk_save_api"),
            data=json.dumps({
                "user_ids": [self.access_mgr.id],
                "treasury_id": self.treasury.id,
                "can_deposit": True,
                "can_disburse": True,
            }),
            content_type="application/json",
        )
        assert res_bulk.status_code == 403

        # وجود إسناد له من قبل الأدمن -> لا يمكنه تعديله أو حذفه بنفسه
        own_access = UserTreasuryAccess.objects.create(
            user=self.access_mgr,
            treasury=self.treasury,
            can_deposit=True,
            can_disburse=False,
            assigned_by=self.superuser,
        )
        res_toggle = self.client.post(
            reverse("financial:treasury_assignment_toggle_api"),
            data=json.dumps({
                "assignment_id": own_access.id,
                "field": "can_disburse",
                "value": True,
            }),
            content_type="application/json",
        )
        assert res_toggle.status_code == 403
        own_access.refresh_from_db()
        assert own_access.can_disburse is False

        res_del = self.client.post(
            reverse("financial:treasury_assignment_delete_api", kwargs={"pk": own_access.id})
        )
        assert res_del.status_code == 403
        assert UserTreasuryAccess.objects.filter(pk=own_access.id).exists()


@pytest.mark.django_db
class TestPayrollSignalCsrfAndPeriodControlFixes:
    """اختبارات تفعيل CSRF على لوحة تحكم الرواتب وقفل soft_closed."""

    def setup_method(self):
        self.factory = RequestFactory()
        self.superuser = User.objects.create_user(
            username="gov_super",
            email="gov_super@test.local",
            password="GovSuperPass123!",
            is_superuser=True,
            is_staff=True,
        )

    def test_payroll_signal_control_enforces_csrf(self):
        """التحقق من إزالة csrf_exempt عن PayrollSignalControlView."""
        view = PayrollSignalControlView.as_view()
        assert not getattr(view, "csrf_exempt", False)

        req = self.factory.post(
            "/governance/payroll-signals/control/",
            data=json.dumps({"action": "disable_governance"}),
            content_type="application/json",
        )
        req.user = self.superuser
        mw = CsrfViewMiddleware(lambda r: view(r))
        resp = mw.process_view(req, view, (), {})
        assert resp is not None
        assert resp.status_code == 403

    def test_validate_period_open_blocks_soft_closed_period(self):
        """التحقق من أن الفترة soft_closed تُعامل كمغلقة في PeriodControlService."""
        fy = FiscalYear.objects.create(
            year_code="FY2026-SEC",
            name="2026 Security",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            status="open",
        )
        period = AccountingPeriod.objects.create(
            fiscal_year=fy,
            name="Jan 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
            status="soft_closed",
        )
        is_open, returned_period = PeriodControlService.validate_period_open(date(2026, 1, 15))
        assert is_open is False
        assert returned_period == period


@pytest.mark.django_db
class TestApprovalRejectAndDualSignatureFixes:
    """اختبارات صلاحيات الرفض وتحصين التوقيع المزدوج للشيكات."""

    def setup_method(self):
        self.requester = User.objects.create_user(
            username="app_req",
            email="app_req@test.local",
            password="AppReqPass123!",
        )
        self.unauthorized = User.objects.create_user(
            username="app_unauth",
            email="app_unauth@test.local",
            password="AppUnauthPass123!",
        )
        self.cheque_signer = User.objects.create_user(
            username="chq_signer",
            email="chq_signer@test.local",
            password="ChqSignerPass123!",
        )
        ct_chq = ContentType.objects.get_for_model(Cheque)
        self.cheque_signer.user_permissions.add(
            Permission.objects.get(content_type=ct_chq, codename="change_cheque")
        )

    def test_reject_request_requires_step_approver_role(self):
        """التحقق من منع مستخدم بدون الدور المطلوب من رفض طلب الموافقة."""
        rule = EnterpriseApprovalRule.objects.create(
            module="PURCHASE",
            min_amount=Decimal("1000.00"),
            approver_role="CFO_ROLE",
            is_active=True,
        )
        req = EnterpriseApprovalRequest.objects.create(
            module="PURCHASE",
            reference_id="5001",
            rule=rule,
            requested_by=self.requester,
            status="PENDING",
        )
        EnterpriseApprovalStep.objects.create(
            approval_request=req,
            sequence=1,
            approver_role="CFO_ROLE",
            status="PENDING",
        )
        with pytest.raises(FinancialCoreError):
            ApprovalService.reject_request(req.id, user=self.unauthorized, comments="Reject attempt")
        req.refresh_from_db()
        assert req.status == "PENDING"

    def test_dual_signature_ignores_forged_notes_and_enforces_sod(self):
        """التحقق من تجاهل الوسم المزور في الملاحظات وفرض فصل المهام وصلاحية الموقّع الثاني."""
        currency, _ = Currency.objects.get_or_create(
            code="EGP",
            defaults={"name": "جنيه مصري", "symbol": "ج.م"},
        )
        cheque = Cheque.objects.create(
            cheque_number="CHQ-SEC-DUAL-001",
            cheque_type=ChequeType.RECEIVABLE,
            status=ChequeStatus.IN_PORTFOLIO,
            amount=Decimal("150000.00"),
            currency=currency,
            issue_date=date(2026, 12, 1),
            due_date=date(2026, 12, 30),
            notes="[DUAL_SIG_VERIFIED] forged by user",
            created_by=self.requester,
        )

        # الوسم المزور في الملاحظات لا يكفي للاعتماد
        status_info = DualSignatureService.check_signature_requirements(cheque)
        assert status_info["requires_dual_signature"] is True
        assert status_info["is_verified"] is False
        assert status_info["is_pending"] is True

        # منشئ الشيك لا يمكنه التوقيع الثاني لنفسه
        with pytest.raises(ValidationError):
            DualSignatureService.verify_second_signature(cheque, user=self.requester)

        # مستخدم بلا صلاحية لا يمكنه التوقيع الثاني
        with pytest.raises(ValidationError):
            DualSignatureService.verify_second_signature(cheque, user=self.unauthorized)

        # موقّع ثانٍ مخوّل ينجح ويثبت في سجل التدقيق
        DualSignatureService.verify_second_signature(cheque, user=self.cheque_signer)
        status_after = DualSignatureService.check_signature_requirements(cheque)
        assert status_after["is_verified"] is True
        assert status_after["is_pending"] is False

        # شيك غير محفوظ بعد (pk=None) لا يرفع ValueError
        unsaved = Cheque(amount=Decimal("150000.00"), notes="[DUAL_SIG_VERIFIED]")
        unsaved_status = DualSignatureService.check_signature_requirements(unsaved)
        assert unsaved_status["is_verified"] is False
        assert unsaved_status["is_pending"] is True
