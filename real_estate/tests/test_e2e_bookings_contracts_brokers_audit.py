# -*- coding: utf-8 -*-
"""
اختبارات المراجعة الشاملة E2E لقطاع الحجوزات والعقود والوسطاء والعمولات
تغطي: قاعدة البيانات الفارغة والممتلئة، توازن القيود المحاسبية، التحولات، شاشات الطباعة، وضوابط الواجهة.
"""
import datetime
import re
from decimal import Decimal
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import SystemModule
from customer.models import Customer
from financial.models.chart_of_accounts import ChartOfAccounts, AccountType
from financial.models.currency import Currency
from financial.models.journal_entry import JournalEntry
from financial.services.role_registry import AccountRoleNames
from real_estate.models import (
    RealEstateProject,
    PropertyBlock,
    PropertyFloor,
    PropertyUnit,
    UnitBooking,
    PropertyContract,
    RealEstateBroker,
    BrokerCommission,
)
from real_estate.services.booking_service import UnitBookingService
from real_estate.services.accounting_service import RealEstateAccountingService

User = get_user_model()


def _assert_no_ui_violations(html: str, url_name: str):
    """التحقق من الالتزام بقواعد الواجهة: لا مستودع/مستودعات، لا تدرجات، لا خطوط مخالفة."""
    assert "مستودع" not in html, f"Found forbidden term مستودع in {url_name}"
    assert "linear-gradient" not in html.lower(), f"Found forbidden gradient in {url_name}"
    assert "radial-gradient" not in html.lower(), f"Found forbidden gradient in {url_name}"


def _assert_journal_entry_balanced(entry: JournalEntry):
    """التحقق من توازن القيد المحاسبي (إجمالي المدين == إجمالي الدائن)."""
    assert entry is not None, "Expected JournalEntry to be created"
    lines = entry.lines.all()
    assert lines.exists(), f"JournalEntry {entry.id} has no lines"
    total_debit = sum((l.debit for l in lines), Decimal("0.00"))
    total_credit = sum((l.credit for l in lines), Decimal("0.00"))
    assert total_debit == total_credit, (
        f"Unbalanced JournalEntry {entry.entry_number}: debit={total_debit} != credit={total_credit}"
    )
    assert total_debit > Decimal("0.00")


@pytest.fixture
def re_audit_env(db):
    SystemModule.objects.update_or_create(
        code="real_estate",
        defaults={"name_ar": "القطاع العقاري", "is_enabled": True},
    )
    admin = User.objects.create_superuser(
        username="e2e_admin", email="e2e_admin@test.com", password="password123"
    )
    reviewer = User.objects.create_superuser(
        username="e2e_reviewer", email="e2e_reviewer@test.com", password="password123"
    )

    auditor = User.objects.create_superuser(
        username="e2e_auditor", email="e2e_auditor@test.com", password="password123"
    )

    asset_t, _ = AccountType.objects.get_or_create(
        code="ASSET", defaults={"name": "أصول", "category": "asset", "nature": "debit"}
    )
    liab_t, _ = AccountType.objects.get_or_create(
        code="LIABILITY", defaults={"name": "خصوم", "category": "liability", "nature": "credit"}
    )
    rev_t, _ = AccountType.objects.get_or_create(
        code="REVENUE", defaults={"name": "إيرادات", "category": "revenue", "nature": "credit"}
    )
    exp_t, _ = AccountType.objects.get_or_create(
        code="EXPENSE", defaults={"name": "مصروفات", "category": "expense", "nature": "debit"}
    )

    egp, _ = Currency.objects.get_or_create(
        code="EGP",
        defaults={"name": "Egyptian Pound", "symbol": "£", "is_functional": True, "decimal_places": 2},
    )

    bank_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="11101",
        defaults={"name": "البنك الرئيسي", "account_type": asset_t, "is_active": True, "is_leaf": True},
    )
    booking_dep_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="21101",
        defaults={"name": "أمانات جدية الحجز", "account_type": liab_t, "is_active": True, "is_leaf": True},
    )
    contract_liab_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="21102",
        defaults={"name": "التزامات عقود عقارية", "account_type": liab_t, "is_active": True, "is_leaf": True},
    )
    receivable_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="11301",
        defaults={"name": "ذمم عملاء عقارات", "account_type": asset_t, "is_active": True, "is_leaf": True},
    )
    rev_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="41101",
        defaults={"name": "إيرادات مبيعات عقارية", "account_type": rev_t, "is_active": True, "is_leaf": True},
    )
    forfeit_rev_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="41201",
        defaults={"name": "إيرادات مصادرات وغرامات", "account_type": rev_t, "is_active": True, "is_leaf": True},
    )
    comm_exp_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="52510",
        defaults={"name": "مصروف عمولات الوسطاء", "account_type": exp_t, "is_active": True, "is_leaf": True},
    )
    comm_liab_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="21510",
        defaults={"name": "عمولات مستحقة للوسطاء", "account_type": liab_t, "is_active": True, "is_leaf": True},
    )
    clawback_acc, _ = ChartOfAccounts.objects.get_or_create(
        code="11450",
        defaults={"name": "مستحقات استرداد عمولات", "account_type": asset_t, "is_active": True, "is_leaf": True},
    )
    ChartOfAccounts.objects.get_or_create(
        code="11220",
        defaults={"name": "شيكات أوراق قبض بالخزينة", "account_type": asset_t, "is_active": True, "is_leaf": True},
    )
    ChartOfAccounts.objects.get_or_create(
        code="42201",
        defaults={"name": "إيرادات غرامات الفسخ", "account_type": rev_t, "is_active": True, "is_leaf": True},
    )

    return {
        "admin": admin,
        "reviewer": reviewer,
        "auditor": auditor,
        "egp": egp,
        "bank_acc": bank_acc,
        "booking_dep_acc": booking_dep_acc,
        "contract_liab_acc": contract_liab_acc,
    }


@pytest.mark.django_db
def test_empty_db_list_and_create_views(re_audit_env, settings):
    """اختبار جميع شاشات القوائم والإنشاء على قاعدة بيانات فارغة والتأكد من عدم وجود أخطاء 500 أو مخالفات واجهة."""
    settings.SECURE_SSL_REDIRECT = False
    client = Client()
    client.force_login(re_audit_env["admin"])

    urls_to_check = [
        ("booking_list", reverse("real_estate:booking_list")),
        ("booking_recovery_list", reverse("real_estate:booking_recovery_list")),
        ("contract_list", reverse("real_estate:contract_list")),
        ("contract_create", reverse("real_estate:contract_create")),
        ("broker_list", reverse("real_estate:broker_list")),
        ("broker_create", reverse("real_estate:broker_create")),
        ("commission_list", reverse("real_estate:commission_list")),
    ]

    for name, url in urls_to_check:
        resp = client.get(url)
        assert resp.status_code == 200, f"{name} returned {resp.status_code}"
        html = resp.content.decode("utf-8")
        _assert_no_ui_violations(html, name)

    # التحقق من AJAX وفلتر غير رقمي في booking_list و contract_list
    for name, url in [
        ("booking_list_ajax", reverse("real_estate:booking_list") + "?ajax=1&project=invalid"),
        ("contract_list_ajax", reverse("real_estate:contract_list") + "?ajax=1&project=invalid"),
    ]:
        resp = client.get(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        assert resp.status_code == 200, f"{name} returned {resp.status_code}"
        data = resp.json()
        assert data["success"] is True
        assert data["total_count"] == 0


@pytest.mark.django_db
def test_populated_booking_lifecycle_print_and_recovery(re_audit_env, settings):
    """اختبار دورة الحجز الكاملة: إنشاء، قائمة، تفاصيل، رقابة ثنائية، طباعة، تحقق عام، إلغاء واسترداد."""
    settings.SECURE_SSL_REDIRECT = False
    admin = re_audit_env["admin"]
    reviewer = re_audit_env["reviewer"]
    auditor = re_audit_env["auditor"]
    egp = re_audit_env["egp"]
    bank_acc = re_audit_env["bank_acc"]

    customer = Customer.objects.create(code="CUST-E2E-1", name="أحمد محمود السعيد", phone="01012345678", is_active=True)
    project = RealEstateProject.objects.create(
        code="PRJ-E2E-1",
        name="مشروع النخيل السكني",
        start_date=timezone.localdate(),
        expected_completion_date=timezone.localdate() + datetime.timedelta(days=365),
        created_by=admin,
    )
    block = PropertyBlock.objects.create(project=project, code="PRJ-E2E-1-A", name="عمارة أ")
    floor = PropertyFloor.objects.create(block=block, floor_number=1, name="الأول")
    unit = PropertyUnit.objects.create(
        project=project,
        block=block,
        floor=floor,
        unit_code="A-101",
        unit_type=PropertyUnit.UnitType.APARTMENT,
        gross_area=Decimal("150.00"),
        net_area=Decimal("130.00"),
        meter_price=Decimal("10000.00"),
        base_price=Decimal("1500000.00"),
        total_price=Decimal("1500000.00"),
        status=PropertyUnit.UnitStatus.AVAILABLE,
    )

    # 1. إنشاء حجز عبر الخدمة المركزية
    booking = UnitBookingService.create_booking(
        unit_id=unit.id,
        customer=customer,
        holding_deposit=Decimal("50000.00"),
        expiry_date=timezone.localdate() + datetime.timedelta(days=14),
        payment_account=bank_acc,
        user=admin,
    )
    assert booking.status == UnitBooking.BookingStatus.ACTIVE
    _assert_journal_entry_balanced(booking.journal_entry)

    client = Client()
    client.force_login(admin)

    # 2. القائمة والتفاصيل والطباعة
    resp = client.get(reverse("real_estate:booking_list") + f"?q={booking.booking_number}")
    assert resp.status_code == 200
    assert booking.booking_number in resp.content.decode("utf-8")

    resp = client.get(reverse("real_estate:booking_detail", kwargs={"pk": booking.pk}))
    assert resp.status_code == 200
    detail_html = resp.content.decode("utf-8")
    _assert_no_ui_violations(detail_html, "booking_detail")
    assert "3100" in detail_html  # Toastr reload delay check

    resp = client.get(reverse("real_estate:booking_print", kwargs={"pk": booking.pk}))
    assert resp.status_code == 200
    print_html = resp.content.decode("utf-8")
    _assert_no_ui_violations(print_html, "booking_print")
    assert booking.booking_number in print_html

    # 3. التحقق الرقمي العام بدون تسجيل دخول
    anon_client = Client()
    resp = anon_client.get(
        reverse("real_estate:booking_public_verify", kwargs={"token": booking.verification_uuid})
    )
    assert resp.status_code == 200
    verify_html = resp.content.decode("utf-8")
    assert booking.booking_number in verify_html

    # 4. الرقابة الثنائية (مراجعة + اعتماد بمستخدم مختلف)
    client_rev = Client()
    client_rev.force_login(reviewer)
    resp = client_rev.post(
        reverse("real_estate:booking_detail", kwargs={"pk": booking.pk}),
        {"action": "review_sales"},
    )
    assert resp.status_code == 302
    booking.refresh_from_db()
    assert booking.is_reviewed_sales is True

    # التحقق من أن مخالفة الفصل الرقابي لا تسبب خطأ 500
    resp_sod = client_rev.post(
        reverse("real_estate:booking_detail", kwargs={"pk": booking.pk}),
        {"action": "confirm_audit"},
    )
    assert resp_sod.status_code == 302
    booking.refresh_from_db()
    assert booking.is_confirmed_audit is False

    client_aud = Client()
    client_aud.force_login(auditor)
    resp = client_aud.post(
        reverse("real_estate:booking_detail", kwargs={"pk": booking.pk}),
        {"action": "confirm_audit"},
    )
    assert resp.status_code == 302
    booking.refresh_from_db()
    assert booking.is_confirmed_audit is True

    # 5. إلغاء الحجز مع خصم مصاريف إدارية ثم الاسترداد ومتابعة سجل التسويات
    resp = client.post(
        reverse("real_estate:booking_detail", kwargs={"pk": booking.pk}),
        {
            "action": "cancel",
            "reason": "تراجع العميل",
            "disposition": "REFUND",
            "deduction_fees": "2000.00",
        },
    )
    assert resp.status_code == 302
    booking.refresh_from_db()
    unit.refresh_from_db()
    assert booking.status == UnitBooking.BookingStatus.CANCELLED_PENDING_REFUND
    assert unit.status == PropertyUnit.UnitStatus.AVAILABLE

    # شاشة سجل التسويات
    resp = client.get(reverse("real_estate:booking_recovery_list"))
    assert resp.status_code == 200
    rec_html = resp.content.decode("utf-8")
    _assert_no_ui_violations(rec_html, "booking_recovery_list")
    assert booking.booking_number in rec_html
    assert "قائمة استمارات الحجز" in rec_html  # التحقق من إصلاح button.text

    # صرف الاسترداد
    resp = client.post(
        reverse("real_estate:booking_detail", kwargs={"pk": booking.pk}),
        {
            "action": "refund",
            "method": "BANK_TRANSFER",
            "refund_account": bank_acc.id,
        },
    )
    assert resp.status_code == 302
    booking.refresh_from_db()
    assert booking.status == UnitBooking.BookingStatus.CANCELLED_REFUNDED


@pytest.mark.django_db
def test_populated_contract_and_broker_e2e_lifecycle(re_audit_env, settings):
    """اختبار دورة العقد والوسيط والعمولات: إنشاء، مساحي، طباعة، مخالصة، وسيط، تقييم، صرف، وفسخ."""
    settings.SECURE_SSL_REDIRECT = False
    admin = re_audit_env["admin"]
    egp = re_audit_env["egp"]
    bank_acc = re_audit_env["bank_acc"]

    customer = Customer.objects.create(code="CUST-E2E-2", name="سارة خالد إبراهيم", phone="01099887766", is_active=True)
    project = RealEstateProject.objects.create(
        code="PRJ-E2E-2",
        name="مشروع الياسمين",
        start_date=timezone.localdate(),
        expected_completion_date=timezone.localdate() + datetime.timedelta(days=365),
        created_by=admin,
    )
    block = PropertyBlock.objects.create(project=project, code="PRJ-E2E-2-B", name="عمارة ب")
    floor = PropertyFloor.objects.create(block=block, floor_number=2, name="الثاني")
    unit = PropertyUnit.objects.create(
        project=project,
        block=block,
        floor=floor,
        unit_code="B-201",
        unit_type=PropertyUnit.UnitType.APARTMENT,
        gross_area=Decimal("100.00"),
        net_area=Decimal("90.00"),
        meter_price=Decimal("10000.00"),
        base_price=Decimal("1000000.00"),
        total_price=Decimal("1000000.00"),
        status=PropertyUnit.UnitStatus.AVAILABLE,
    )

    client = Client()
    client.force_login(admin)

    # 1. إنشاء وسيط عقاري وتعديله
    resp = client.post(
        reverse("real_estate:broker_create"),
        {
            "code": "BRK-E2E-1",
            "name": "شركة الأفق للتسويق",
            "broker_type": RealEstateBroker.BrokerType.AGENCY,
            "phone": "01122334455",
            "default_commission_rate": "2.50",
        },
    )
    assert resp.status_code == 302
    broker = RealEstateBroker.objects.get(code="BRK-E2E-1")

    resp = client.get(reverse("real_estate:broker_list"))
    assert resp.status_code == 200
    assert "وسيط عقاري جديد" in resp.content.decode("utf-8")

    resp = client.get(reverse("real_estate:broker_detail", kwargs={"pk": broker.pk}))
    assert resp.status_code == 200
    assert "تعديل البيانات" in resp.content.decode("utf-8")

    resp = client.post(
        reverse("real_estate:broker_update", kwargs={"pk": broker.pk}),
        {
            "name": "شركة الأفق للتسويق العقاري",
            "broker_type": RealEstateBroker.BrokerType.AGENCY,
            "default_commission_rate": "3.00",
            "is_active": "on",
        },
    )
    assert resp.status_code == 302
    broker.refresh_from_db()
    assert broker.default_commission_rate == Decimal("3.00")

    # 2. اختبار رفض مدخل رقمي غير صالح في contract_create بدون 500
    resp = client.post(
        reverse("real_estate:contract_create"),
        {
            "customer": customer.id,
            "unit": unit.id,
            "final_contract_price": "not-a-number",
            "down_payment": "100000.00",
        },
    )
    assert resp.status_code == 302

    # 3. إبرام عقد بيع مباشر مع مقدم وأقساط
    resp = client.post(
        reverse("real_estate:contract_create"),
        {
            "customer": customer.id,
            "unit": unit.id,
            "final_contract_price": "1000000.00",
            "down_payment": "200000.00",
            "currency": egp.id,
            "payment_account": bank_acc.id,
            "number_of_installments": "4",
            "installment_frequency": "QUARTERLY",
            "contract_date": timezone.localdate().isoformat(),
            "delivery_date": (timezone.localdate() + datetime.timedelta(days=365)).isoformat(),
        },
    )
    assert resp.status_code == 302
    contract = PropertyContract.objects.get(unit=unit)
    unit.refresh_from_db()
    assert unit.status == PropertyUnit.UnitStatus.CONTRACTED
    assert contract.installment_plan is not None
    assert contract.installment_plan.items.count() == 4
    total_inst = sum((i.total_amount for i in contract.installment_plan.items.all()), Decimal("0.00"))
    assert total_inst == Decimal("800000.00")

    # التحقق من قائمة وتفاصيل العقد وأزرار الهيدر
    resp = client.get(reverse("real_estate:contract_list"))
    assert resp.status_code == 200
    assert "إبرام عقد جديد" in resp.content.decode("utf-8")

    resp = client.get(reverse("real_estate:contract_detail", kwargs={"pk": contract.pk}))
    assert resp.status_code == 200
    cd_html = resp.content.decode("utf-8")
    _assert_no_ui_violations(cd_html, "contract_detail")
    assert "طباعة العقد الرسمي" in cd_html
    assert "طباعة كشف الحساب" in cd_html
    assert "شهادة المخالصة المالية" in cd_html

    # 4. شاشات الطباعة للعقد وكشف الحساب
    for pname in ("contract_print", "contract_statement_print"):
        resp = client.get(reverse(f"real_estate:{pname}", kwargs={"pk": contract.pk}))
        assert resp.status_code == 200
        _assert_no_ui_violations(resp.content.decode("utf-8"), pname)

    # 5. ربط الوسيط بالعقد وتقييم العمولة وصرف الشريحة
    resp = client.post(
        reverse("real_estate:contract_assign_broker", kwargs={"contract_id": contract.pk}),
        {"broker": broker.id, "commission_rate": "invalid"},
    )
    assert resp.status_code == 302  # معالجة آمنة للمدخل الخطأ

    resp = client.post(
        reverse("real_estate:contract_assign_broker", kwargs={"contract_id": contract.pk}),
        {"broker": broker.id, "commission_rate": "2.00"},
    )
    assert resp.status_code == 302
    commission = BrokerCommission.objects.get(contract=contract, broker=broker)
    assert commission.total_commission_amount == Decimal("20000.00")

    resp = client.get(reverse("real_estate:commission_list"))
    assert resp.status_code == 200
    assert broker.name in resp.content.decode("utf-8")

    resp = client.post(reverse("real_estate:commission_evaluate", kwargs={"pk": commission.pk}))
    assert resp.status_code == 302

    # اختبار رقم شريحة غير صالح
    resp = client.post(
        reverse("real_estate:commission_payout", kwargs={"pk": commission.pk}),
        {"tranche": "abc", "payment_account": bank_acc.id},
    )
    assert resp.status_code == 302

    # صرف الشريحة الأولى إذا كانت مستحقة
    commission.refresh_from_db()
    if commission.tranche_1_status == BrokerCommission.TrancheStatus.ELIGIBLE:
        resp = client.post(
            reverse("real_estate:commission_payout", kwargs={"pk": commission.pk}),
            {"tranche": "1", "payment_account": bank_acc.id},
        )
        assert resp.status_code == 302
        commission.refresh_from_db()
        assert commission.tranche_1_status == BrokerCommission.TrancheStatus.PAID
        if commission.tranche_1_journal_entry:
            _assert_journal_entry_balanced(commission.tranche_1_journal_entry)

    # 6. تسوية الرفع المساحي
    resp = client.post(
        reverse("real_estate:contract_survey_adjustment", kwargs={"pk": contract.pk}),
        {
            "actual_area": "108.00",
            "survey_report_reference": "SRV-E2E-001",
            "tolerance_percentage": "5.00",
            "execute_now": "true",
        },
    )
    assert resp.status_code == 302
    assert contract.survey_adjustments.exists()

    # 7. فسخ عقد نشط وإعادة إتاحة الوحدة (على وحدة ثانية نشطة)
    unit_term = PropertyUnit.objects.create(
        project=project,
        block=block,
        floor=floor,
        unit_code="B-202",
        unit_type=PropertyUnit.UnitType.APARTMENT,
        gross_area=Decimal("100.00"),
        net_area=Decimal("90.00"),
        meter_price=Decimal("10000.00"),
        base_price=Decimal("1000000.00"),
        total_price=Decimal("1000000.00"),
        status=PropertyUnit.UnitStatus.AVAILABLE,
    )
    resp = client.post(
        reverse("real_estate:contract_create"),
        {
            "customer": customer.id,
            "unit": unit_term.id,
            "final_contract_price": "1000000.00",
            "down_payment": "200000.00",
            "currency": egp.id,
            "payment_account": bank_acc.id,
            "number_of_installments": "2",
            "installment_frequency": "QUARTERLY",
            "contract_date": timezone.localdate().isoformat(),
            "delivery_date": (timezone.localdate() + datetime.timedelta(days=365)).isoformat(),
        },
    )
    assert resp.status_code == 302
    contract_term = PropertyContract.objects.get(unit=unit_term)

    resp = client.post(
        reverse("real_estate:contract_terminate", kwargs={"pk": contract_term.pk}),
        {
            "reason": "فسخ بالتراضي",
            "penalty_amount": "10000.00",
            "disposition": "RESALE_CONTINGENT",
        },
    )
    assert resp.status_code == 302
    from django.contrib.messages import get_messages
    msgs = [str(m) for m in get_messages(resp.wsgi_request)]
    contract_term.refresh_from_db()
    unit_term.refresh_from_db()
    assert contract_term.status == PropertyContract.ContractStatus.TERMINATED, f"Termination failed, messages={msgs}"
    assert unit_term.status == PropertyUnit.UnitStatus.AVAILABLE

    # 8. شهادة المخالصة المالية (بعد سداد كامل الأقساط)
    for item in contract.installment_plan.items.all():
        item.paid_amount = item.total_amount
        item.status = "PAID"
        item.save()

    resp = client.get(reverse("real_estate:contract_clearance_print", kwargs={"pk": contract.pk}))
    assert resp.status_code == 200
    clr_html = resp.content.decode("utf-8")
    _assert_no_ui_violations(clr_html, "contract_clearance_print")
    assert "Tajawal" not in clr_html
    assert "#ffffff" not in clr_html.lower()
    assert "#2b4c7e" not in clr_html.lower()
