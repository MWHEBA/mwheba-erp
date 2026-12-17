# -*- coding: utf-8 -*-
from decimal import Decimal
import datetime
import pytest
from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone

from core.models import SystemModule
from customer.models import Customer
from financial.models import Currency, ChartOfAccounts, AccountType
from real_estate.models import (
    RealEstateProject,
    PropertyBlock,
    PropertyFloor,
    PropertyUnit,
    UnitBooking,
    PropertyContract,
    RealEstateBroker,
    BrokerCommission,
    BrokerAttributionAudit,
)
from real_estate.services.booking_service import UnitBookingService, BookingValidationError
from real_estate.services.contract_service import PropertyContractService
from real_estate.services.broker_service import BrokerCommissionService

User = get_user_model()


@pytest.fixture
def re_sec_setup(db):
    SystemModule.objects.update_or_create(
        code="real_estate",
        defaults={"name_ar": "القطاع العقاري", "is_enabled": True},
    )
    admin = User.objects.create_user(
        username="re_sec_admin",
        email="re_sec_admin@example.com",
        password="Pass1234!",
        is_staff=True,
        is_superuser=True,
    )
    currency = Currency.objects.filter(is_functional=True).first()
    if not currency:
        currency, _ = Currency.objects.get_or_create(
            code="EGP",
            defaults={
                "name": "Egyptian Pound",
                "symbol": "E£",
                "is_functional": True,
                "decimal_places": 2,
            },
        )
    asset_type, _ = AccountType.objects.get_or_create(
        code="ASSET",
        defaults={"name": "Current Asset RE", "category": "asset", "nature": "debit"},
    )
    treasury = ChartOfAccounts.objects.filter(code="11101").first()
    if not treasury:
        treasury = ChartOfAccounts.objects.create(
            code="11101",
            name="Main Treasury RE",
            account_type=asset_type,
            currency=currency,
            is_active=True,
            is_leaf=True,
        )

    project = RealEstateProject.objects.create(
        code="PRJ-SEC-01",
        name="مشروع اختبار الأمان",
        start_date=timezone.localdate(),
        expected_completion_date=timezone.localdate() + datetime.timedelta(days=365),
        created_by=admin,
    )
    block = PropertyBlock.objects.create(
        project=project,
        code="BLK-A",
        name="عمارة أ",
    )
    floor = PropertyFloor.objects.create(
        block=block,
        floor_number=1,
        name="الأول",
        floor_type=PropertyFloor.FloorType.TYPICAL,
    )
    unit = PropertyUnit.objects.create(
        project=project,
        block=block,
        floor=floor,
        unit_code="U-SEC-101",
        unit_type=PropertyUnit.UnitType.APARTMENT,
        gross_area=Decimal("120.00"),
        net_area=Decimal("110.00"),
        meter_price=Decimal("10000.00"),
        base_price=Decimal("1200000.00"),
        total_price=Decimal("1200000.00"),
        status=PropertyUnit.UnitStatus.AVAILABLE,
    )
    customer = Customer.objects.create(
        name="عميل اختبار العقارات",
        code="CUST-RE-SEC-01",
        phone="01012345678",
        created_by=admin,
    )
    booking = UnitBooking.objects.create(
        booking_number="BKG-SEC-001",
        unit=unit,
        customer=customer,
        holding_deposit=Decimal("50000.00"),
        booking_date=timezone.localdate(),
        expiry_date=timezone.localdate() + datetime.timedelta(days=14),
        status=UnitBooking.BookingStatus.ACTIVE,
        is_deposit_collected=True,
        created_by=admin,
    )
    contract = PropertyContract.objects.create(
        contract_number="CNT-SEC-001",
        project=project,
        unit=unit,
        customer=customer,
        contract_date=timezone.localdate(),
        delivery_date=timezone.localdate() + datetime.timedelta(days=365),
        final_contract_price=Decimal("1200000.00"),
        down_payment=Decimal("100000.00"),
        currency=currency,
        status=PropertyContract.ContractStatus.ACTIVE,
        created_by=admin,
    )
    broker = RealEstateBroker.objects.create(
        code="BRK-SEC-01",
        name="وسيط اختبار",
        phone="01112345678",
        default_commission_rate=Decimal("2.50"),
        is_active=True,
        created_by=admin,
    )
    return {
        "admin": admin,
        "treasury": treasury,
        "project": project,
        "unit": unit,
        "customer": customer,
        "booking": booking,
        "contract": contract,
        "broker": broker,
    }


@pytest.mark.django_db
class TestBatch1RealEstateCriticalServices:
    def test_cancel_booking_rejects_negative_and_non_finite_deduction(self, re_sec_setup):
        booking = re_sec_setup["booking"]
        admin = re_sec_setup["admin"]

        for bad_fee in (Decimal("-5000.00"), Decimal("NaN"), Decimal("Infinity"), "invalid"):
            with pytest.raises(BookingValidationError):
                UnitBookingService.cancel_booking(
                    booking_id=booking.id,
                    reason="اختبار خصم سلبي",
                    forfeit_deposit=False,
                    approved_deduction_fees=bad_fee,
                    user=admin,
                )

    def test_terminate_contract_rejects_negative_and_non_finite_penalty(self, re_sec_setup):
        contract = re_sec_setup["contract"]
        admin = re_sec_setup["admin"]

        for bad_penalty in (Decimal("-10000.00"), Decimal("NaN"), Decimal("Infinity"), "invalid"):
            with pytest.raises(ValidationError):
                PropertyContractService.terminate_contract(
                    contract_id=contract.id,
                    reason="اختبار غرامة سالبة",
                    penalty_amount=bad_penalty,
                    refund_now=False,
                    user=admin,
                )

    def test_ceo_override_rejects_backdoor_and_accepts_hmac_token(self, re_sec_setup):
        contract = re_sec_setup["contract"]
        broker = re_sec_setup["broker"]
        customer = re_sec_setup["customer"]
        admin = re_sec_setup["admin"]

        BrokerAttributionAudit.objects.create(
            customer=customer,
            first_touch_source=BrokerAttributionAudit.LeadSource.DIRECT_WALK_IN,
        )

        # Hardcoded backdoor string must be rejected
        for bad_token in ("APPROVED_BY_CEO", "fake-token", "", None):
            with pytest.raises(ValidationError):
                BrokerCommissionService.assign_broker_to_contract(
                    contract=contract,
                    broker=broker,
                    user=admin,
                    ceo_override_token=bad_token,
                )

        # Valid HMAC token succeeds
        valid_token = BrokerCommissionService.generate_ceo_override_token(contract.id, broker.id)
        commission = BrokerCommissionService.assign_broker_to_contract(
            contract=contract,
            broker=broker,
            user=admin,
            ceo_override_token=valid_token,
            ceo_override_reason="اعتماد حقيقي",
        )
        assert commission.pk is not None

    def test_broker_views_block_external_http_referer_open_redirect(self, client, re_sec_setup):
        broker = re_sec_setup["broker"]
        contract = re_sec_setup["contract"]
        commission = BrokerCommissionService.assign_broker_to_contract(
            contract=contract,
            broker=broker,
            user=re_sec_setup["admin"],
        )
        client.force_login(re_sec_setup["admin"])
        url = reverse("real_estate:commission_evaluate", kwargs={"pk": commission.pk})
        resp = client.post(url, HTTP_REFERER="https://evil.example/phish")
        assert resp.status_code == 302
        assert resp["Location"] == reverse("real_estate:broker_detail", kwargs={"pk": broker.pk})

    def test_survey_adjustment_rejects_invalid_area_without_nameerror(self, client, re_sec_setup):
        contract = re_sec_setup["contract"]
        client.force_login(re_sec_setup["admin"])
        url = reverse("real_estate:contract_survey_adjustment", kwargs={"pk": contract.pk})

        for bad_area in ("abc", "-10", "NaN", "0"):
            resp = client.post(url, data={"actual_area": bad_area})
            assert resp.status_code == 302
            assert resp["Location"] == reverse("real_estate:contract_detail", kwargs={"pk": contract.pk})


@pytest.mark.django_db
class TestBatch2RealEstateRBACAndValidation:
    def test_unprivileged_user_blocked_from_matrix_contractor_and_finishing_views(self, client, re_sec_setup):
        unpriv = User.objects.create_user(
            username="re_unpriv",
            email="re_unpriv@example.com",
            password="Pass1234!",
        )
        client.force_login(unpriv)
        assert client.get(
            reverse("real_estate:project_matrix", kwargs={"project_id": re_sec_setup["project"].pk})
        ).status_code == 403
        assert client.get(
            reverse("real_estate:api_unit_detail", kwargs={"unit_id": re_sec_setup["unit"].pk})
        ).status_code == 403
        assert client.get(
            reverse("real_estate:api_contractor_contract_items", kwargs={"contract_id": 99999})
        ).status_code == 403
        assert client.get(reverse("real_estate:finishing_order_list")).status_code == 403
        assert client.get(reverse("real_estate:finishing_catalog")).status_code == 403

    def test_finishing_apis_reject_invalid_quantities_and_installment_bounds(self, client, re_sec_setup):
        from real_estate.models import UnitFinishingOrder, FinishingWorkspace

        ws = FinishingWorkspace.objects.create(
            project=re_sec_setup["project"],
            name="صالة",
        )
        order = UnitFinishingOrder.objects.create(
            order_number="FO-SEC-001",
            unit=re_sec_setup["unit"],
            contract=re_sec_setup["contract"],
            customer=re_sec_setup["customer"],
            title="أمر تشطيب اختبار",
            created_by=re_sec_setup["admin"],
        )
        client.force_login(re_sec_setup["admin"])

        add_item_url = reverse("real_estate:api_add_finishing_order_item", kwargs={"pk": order.pk})
        for bad_qty, bad_price in (("-5", "100"), ("0", "100"), ("NaN", "100"), ("2", "-50")):
            resp = client.post(
                add_item_url,
                data={
                    "workspace_id": ws.pk,
                    "category": "PAINTING",
                    "item_description": "دهان",
                    "quantity": bad_qty,
                    "unit_selling_price": bad_price,
                },
            )
            assert resp.status_code == 400

        inst_url = reverse("real_estate:api_generate_finishing_installments", kwargs={"pk": order.pk})
        for bad_count, bad_freq in (("0", "3"), ("150", "3"), ("4", "0"), ("4", "36")):
            resp = client.post(
                inst_url,
                data={"number_of_installments": bad_count, "frequency_months": bad_freq},
            )
            assert resp.status_code == 400

    def test_unit_update_rejects_negative_and_non_finite_values(self, client, re_sec_setup):
        unit = re_sec_setup["unit"]
        orig_price = unit.meter_price
        client.force_login(re_sec_setup["admin"])
        url = reverse("real_estate:unit_update", kwargs={"pk": unit.pk})

        for bad_val in ("-500", "NaN", "Infinity"):
            resp = client.post(
                url,
                data={
                    "unit_type": unit.unit_type,
                    "gross_area": "120",
                    "net_area": "110",
                    "meter_price": bad_val,
                },
            )
            assert resp.status_code == 302
            unit.refresh_from_db()
            assert unit.meter_price == orig_price

    def test_non_numeric_project_filters_do_not_crash(self, client, re_sec_setup):
        client.force_login(re_sec_setup["admin"])
        assert client.get(reverse("real_estate:concrete_batch_list"), data={"project": "abc"}).status_code == 200
        assert client.get(
            reverse("real_estate:milestone_collection_alerts"), data={"project": "xyz"}
        ).status_code == 200

    def test_contractor_import_rejects_disallowed_extension(self, client, re_sec_setup):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from real_estate.models import ContractorProgressCertificate
        from supplier.models import Supplier

        supplier = Supplier.objects.create(
            name="مقاول اختبار",
            code="SUP-RE-01",
            phone="01099998888",
            created_by=re_sec_setup["admin"],
        )
        cert = ContractorProgressCertificate.objects.create(
            certificate_number="CERT-SEC-01",
            project=re_sec_setup["project"],
            contractor=supplier,
            period_start=timezone.localdate(),
            period_end=timezone.localdate(),
            currency=re_sec_setup["treasury"].currency,
            status=ContractorProgressCertificate.CertificateStatus.DRAFT,
            created_by=re_sec_setup["admin"],
        )
        client.force_login(re_sec_setup["admin"])
        bad_file = SimpleUploadedFile("payload.exe", b"MZ...", content_type="application/octet-stream")
        resp = client.post(
            reverse("real_estate:contractor_import_excel", kwargs={"pk": cert.pk}),
            data={"file": bad_file},
        )
        assert resp.status_code == 302
        assert cert.items.count() == 0
