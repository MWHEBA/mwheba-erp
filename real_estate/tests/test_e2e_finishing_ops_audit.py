# -*- coding: utf-8 -*-
"""
اختبارات E2E الشاملة لقطاع التشطيبات والتسليم والضمان والعمليات
MWHEBA ERP — Real Estate E2E Audit & Fix (Finishing, Handover, Warranty, Facilities, Legal, Partnerships, Swaps)
"""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.middleware.module_control import ModuleAccessMiddleware
from core.models import SystemModule
from customer.models import Customer
from financial.models import AccountType, ChartOfAccounts, Currency
from real_estate.models import (
    FinishingBrand,
    FinishingItemCategory,
    FinishingItemSpec,
    FinishingWorkspace,
    LandownerPartnership,
    LegalNotice,
    MaintenanceFundOperation,
    PropertyBlock,
    PropertyContract,
    PropertyFloor,
    PropertyHandoverReceipt,
    PropertyUnit,
    RealEstateProject,
    UnitFinishingOrder,
    UnitSwapRecord,
    WarrantyTicket,
)
from sale.models.installments import InstallmentPlan
from supplier.models import Supplier

User = get_user_model()


@pytest.fixture
def e2e_user_client(db):
    """تجهيز مستخدم بصلاحيات كاملة وتفعيل موديول التطوير العقاري."""
    cache.clear()
    SystemModule.objects.update_or_create(
        code="real_estate",
        defaults={"name_ar": "التطوير العقاري", "is_enabled": True},
    )
    ModuleAccessMiddleware.invalidate_cache()

    user = User.objects.create_superuser(
        username="e2e_finishing_ops",
        email="e2e_finishing_ops@test.com",
        password="password123",
    )
    client = Client()
    client.force_login(user)
    return user, client


@pytest.fixture
def e2e_populated_data(e2e_user_client):
    """تجهيز بيانات متكاملة لاختبارات قاعدة البيانات المأهولة."""
    user, client = e2e_user_client

    currency, _ = Currency.objects.get_or_create(
        code="EGP",
        defaults={"name": "جنيه مصري", "symbol": "ج.م", "is_functional": True},
    )
    asset_type, _ = AccountType.objects.get_or_create(
        code="asset", defaults={"name": "أصول", "category": "asset", "nature": "debit"}
    )
    liability_type, _ = AccountType.objects.get_or_create(
        code="liability", defaults={"name": "خصوم", "category": "liability", "nature": "credit"}
    )
    revenue_type, _ = AccountType.objects.get_or_create(
        code="revenue", defaults={"name": "إيرادات", "category": "revenue", "nature": "credit"}
    )
    expense_type, _ = AccountType.objects.get_or_create(
        code="expense", defaults={"name": "مصروفات", "category": "expense", "nature": "debit"}
    )

    for code, name, acc_type in [
        ("21102", "التزامات عقود التطوير العقاري", liability_type),
        ("41101", "إيرادات بيع وتطوير عقاري محققة", revenue_type),
        ("51100", "تكلفة مبيعات التطوير العقاري", expense_type),
        ("21310", "تأمينات مقاولي الباطن المحتجزة", liability_type),
        ("11110", "خزينة المشروع الرئيسية", asset_type),
    ]:
        ChartOfAccounts.objects.get_or_create(
            code=code, defaults={"name": name, "account_type": acc_type, "is_active": True}
        )

    cash_acc = ChartOfAccounts.objects.get(code="11110")

    customer = Customer.objects.create(
        code="CUST-E2E-01",
        name="عميل اختبار E2E",
        phone="01001122334",
        default_currency=currency,
    )
    supplier = Supplier.objects.create(
        code="SUP-E2E-01",
        name="مقاول تشطيبات E2E",
        is_active=True,
    )
    project = RealEstateProject.objects.create(
        name="مشروع النخبة E2E",
        code="PRJ-E2E",
        start_date=date(2025, 1, 1),
        expected_completion_date=date(2027, 12, 31),
        created_by=user,
    )
    block = PropertyBlock.objects.create(project=project, name="برج أ", code="BLK-A")
    floor = PropertyFloor.objects.create(block=block, floor_number=1, name="الدور الأول")

    unit_contracted = PropertyUnit.objects.create(
        project=project,
        block=block,
        floor=floor,
        unit_code="U-E2E-101",
        unit_type=PropertyUnit.UnitType.APARTMENT,
        gross_area=Decimal("150.00"),
        net_area=Decimal("130.00"),
        meter_price=Decimal("20000.00"),
        total_price=Decimal("3000000.00"),
        progress_percentage=Decimal("100.00"),
        status=PropertyUnit.UnitStatus.CONTRACTED,
    )
    unit_available_1 = PropertyUnit.objects.create(
        project=project,
        block=block,
        floor=floor,
        unit_code="U-E2E-102",
        unit_type=PropertyUnit.UnitType.APARTMENT,
        gross_area=Decimal("160.00"),
        net_area=Decimal("140.00"),
        meter_price=Decimal("20000.00"),
        total_price=Decimal("3200000.00"),
        progress_percentage=Decimal("100.00"),
        status=PropertyUnit.UnitStatus.AVAILABLE,
    )
    unit_available_2 = PropertyUnit.objects.create(
        project=project,
        block=block,
        floor=floor,
        unit_code="U-E2E-103",
        unit_type=PropertyUnit.UnitType.APARTMENT,
        gross_area=Decimal("140.00"),
        net_area=Decimal("120.00"),
        meter_price=Decimal("20000.00"),
        total_price=Decimal("2800000.00"),
        progress_percentage=Decimal("100.00"),
        status=PropertyUnit.UnitStatus.AVAILABLE,
    )

    plan = InstallmentPlan.objects.create(
        customer=customer,
        total_amount=Decimal("2700000.00"),
        total_principal=Decimal("2700000.00"),
        total_markup=Decimal("0.00"),
        number_of_installments=4,
        start_date=date(2025, 2, 1),
        frequency="QUARTERLY",
        created_by=user,
        status="active",
    )
    contract = PropertyContract.objects.create(
        contract_number="CNT-E2E-01",
        project=project,
        unit=unit_contracted,
        customer=customer,
        contract_date=date(2025, 1, 15),
        delivery_date=date(2027, 12, 31),
        final_contract_price=Decimal("3000000.00"),
        down_payment=Decimal("300000.00"),
        currency=currency,
        installment_plan=plan,
        status=PropertyContract.ContractStatus.ACTIVE,
        created_by=user,
    )

    workspace = FinishingWorkspace.objects.create(
        project=project,
        name="الحمام الرئيسي",
        code="WS-BATH-1",
        is_wet_area=True,
    )
    brand = FinishingBrand.objects.create(
        name="كليوباترا",
        country_of_origin="مصر",
        is_approved=True,
    )
    spec = FinishingItemSpec.objects.create(
        workspace=workspace,
        brand=brand,
        category=FinishingItemCategory.FLOORING,
        name="سيراميك أرضيات",
        model_code="CLEO-E2E-01",
        measuring_unit="M2",
        standard_material_cost=Decimal("250.00"),
        standard_labor_cost=Decimal("100.00"),
        client_selling_rate=Decimal("450.00"),
        is_active=True,
    )

    return {
        "user": user,
        "client": client,
        "currency": currency,
        "cash_acc": cash_acc,
        "customer": customer,
        "supplier": supplier,
        "project": project,
        "unit_contracted": unit_contracted,
        "unit_available_1": unit_available_1,
        "unit_available_2": unit_available_2,
        "contract": contract,
        "workspace": workspace,
        "brand": brand,
        "spec": spec,
    }


@pytest.mark.django_db
class TestEmptyDBViews:
    """التحقق من عمل جميع الشاشات بدون أخطاء على قاعدة بيانات فارغة."""

    @pytest.mark.parametrize(
        "url_name",
        [
            "real_estate:finishing_order_list",
            "real_estate:finishing_order_create",
            "real_estate:finishing_kanban",
            "real_estate:finishing_catalog",
            "real_estate:handover_list",
            "real_estate:handover_create",
            "real_estate:warranty_list",
            "real_estate:warranty_create",
            "real_estate:facility_list",
            "real_estate:legal_list",
            "real_estate:legal_create",
            "real_estate:partnership_list",
            "real_estate:partnership_create",
            "real_estate:swap_list",
            "real_estate:swap_create",
        ],
    )
    def test_empty_db_get_200_and_no_forbidden_terminology(self, e2e_user_client, url_name):
        _, client = e2e_user_client
        resp = client.get(reverse(url_name))
        assert resp.status_code == 200
        html = resp.content.decode("utf-8")
        assert "مستودع" not in html
        assert "مستودعات" not in html

    def test_finishing_order_list_ajax_empty(self, e2e_user_client):
        _, client = e2e_user_client
        resp = client.get(
            reverse("real_estate:finishing_order_list"),
            {"ajax": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "table_html" in data
        assert "pagination_html" in data
        assert "summary_html" in data


@pytest.mark.django_db
class TestPopulatedFinishingE2E:
    """اختبارات تدفق التشطيبات الكامل على بيانات حقيقية."""

    def test_finishing_full_lifecycle(self, e2e_populated_data):
        client = e2e_populated_data["client"]
        unit = e2e_populated_data["unit_contracted"]
        contract = e2e_populated_data["contract"]
        customer = e2e_populated_data["customer"]
        workspace = e2e_populated_data["workspace"]
        spec = e2e_populated_data["spec"]
        brand = e2e_populated_data["brand"]

        # 1. إنشاء أمر تشطيب
        resp_create = client.post(
            reverse("real_estate:finishing_order_create"),
            {
                "unit": unit.pk,
                "contract": contract.pk,
                "customer": customer.pk,
                "title": "تشطيب سوبر لوكس E2E",
                "order_type": "CUSTOM_VARIATION",
                "pricing_mode": "COST_PLUS_OPEN_BOOK",
                "workflow_speed": "MAJOR_GOVERNED",
                "execution_duration_days": 60,
                "notes": "اختبار",
            },
        )
        assert resp_create.status_code == 302
        order = UnitFinishingOrder.objects.get(title="تشطيب سوبر لوكس E2E")

        # 2. التحقق من القائمة والكانبان والتفاصيل والساحر والطباعة والكتالوج
        resp_list = client.get(reverse("real_estate:finishing_order_list"))
        assert resp_list.status_code == 200
        list_html = resp_list.content.decode("utf-8")
        assert "طلب تشطيب جديد" in list_html
        assert "لوحة كانبان" in list_html

        assert client.get(reverse("real_estate:finishing_kanban")).status_code == 200
        assert client.get(reverse("real_estate:finishing_catalog")).status_code == 200
        assert client.get(reverse("real_estate:finishing_order_wizard", kwargs={"pk": order.pk})).status_code == 200
        assert client.get(reverse("real_estate:finishing_order_print", kwargs={"pk": order.pk})).status_code == 200

        resp_detail = client.get(reverse("real_estate:finishing_order_detail", kwargs={"pk": order.pk}))
        assert resp_detail.status_code == 200
        detail_html = resp_detail.content.decode("utf-8")
        assert "ساحر ومقايسة الفراغات" in detail_html
        assert "طباعة المقايسة والكراسة" in detail_html
        assert "3100" in detail_html

        # 3. إضافة بند عبر API
        resp_add_item = client.post(
            reverse("real_estate:api_add_finishing_order_item", kwargs={"pk": order.pk}),
            {
                "workspace_id": workspace.pk,
                "category": FinishingItemCategory.FLOORING,
                "item_description": "توريد وتركيب سيراميك",
                "quantity": "20.00",
                "unit_selling_price": "450.00",
                "measuring_unit": "M2",
                "scrap_rate": "5.00",
                "supply_source": "COMPANY_STORE",
                "spec_id": spec.pk,
                "brand_id": brand.pk,
            },
        )
        assert resp_add_item.status_code == 200
        item_data = resp_add_item.json()
        assert item_data["success"] is True
        item_id = item_data["item"]["id"]

        # 4. تسجيل اختبار هيدروستاتيكي
        resp_hydro = client.post(
            reverse("real_estate:api_finishing_hydrostatic_test", kwargs={"pk": order.pk}),
            {
                "workspace_id": workspace.pk,
                "test_type": "WATER_PROOFING",
                "duration_hours": "48",
                "pressure_bar": "2.50",
                "is_passed": "true",
                "consultant_name": "م. استشاري",
            },
        )
        assert resp_hydro.status_code == 200
        assert resp_hydro.json()["success"] is True

        # 5. تجربة انتقال المرحلة (إما ينجح أو يرجع ValidationError موثق 400 بدون 500)
        resp_trans = client.post(
            reverse("real_estate:api_finishing_stage_transition", kwargs={"pk": order.pk}),
            {"target_stage": "TECHNICAL_OFFICE"},
        )
        assert resp_trans.status_code in (200, 400)

        # 6. توليد أقساط التشطيب (يتحقق من الاستجابة بدون 500)
        resp_inst = client.post(
            reverse("real_estate:api_generate_finishing_installments", kwargs={"pk": order.pk}),
            {
                "number_of_installments": "4",
                "frequency_months": "3",
                "start_date": "2026-01-01",
            },
        )
        assert resp_inst.status_code in (200, 400)

        # 7. حذف البند عبر API
        resp_del = client.post(
            reverse("real_estate:api_delete_finishing_order_item", kwargs={"pk": order.pk, "item_id": item_id})
        )
        assert resp_del.status_code == 200
        assert resp_del.json()["success"] is True


@pytest.mark.django_db
class TestPopulatedHandoverWarrantyE2E:
    """اختبارات محاضر التسليم والضمان على بيانات حقيقية."""

    def test_handover_and_warranty_lifecycle(self, e2e_populated_data):
        client = e2e_populated_data["client"]
        contract = e2e_populated_data["contract"]
        supplier = e2e_populated_data["supplier"]
        user = e2e_populated_data["user"]
        cash_acc = e2e_populated_data["cash_acc"]

        # 1. قائمة محاضر التسليم والتحقق من زر الهيدر
        resp_h_list = client.get(reverse("real_estate:handover_list"))
        assert resp_h_list.status_code == 200
        assert "محضر تسليم جديد" in resp_h_list.content.decode("utf-8")

        # 2. إنشاء محضر تسليم
        resp_h_create = client.post(
            reverse("real_estate:handover_create"),
            {
                "contract": contract.pk,
                "handover_type": PropertyHandoverReceipt.HandoverType.PHYSICAL,
                "handover_date": date.today().strftime("%Y-%m-%d"),
                "site_engineer": user.pk,
                "client_signatory_name": contract.customer.name,
                "electric_meter_reading": "100.00",
                "water_meter_reading": "50.00",
                "gas_meter_reading": "25.00",
                "keys_handed_over_count": "4",
                "access_cards_count": "2",
            },
        )
        assert resp_h_create.status_code == 302
        receipt = PropertyHandoverReceipt.objects.get(contract=contract)

        # 3. تفاصيل وتعديل محضر التسليم + التحقق من معالجة ValidationError بدون 500
        assert client.get(reverse("real_estate:handover_detail", kwargs={"pk": receipt.pk})).status_code == 200
        assert client.get(reverse("real_estate:handover_update", kwargs={"pk": receipt.pk})).status_code == 200

        resp_h_bad = client.post(
            reverse("real_estate:handover_update", kwargs={"pk": receipt.pk}),
            {
                "electric_meter_reading": "-10.00",
                "water_meter_reading": "50.00",
                "gas_meter_reading": "25.00",
                "keys_handed_over_count": "4",
                "access_cards_count": "2",
            },
        )
        assert resp_h_bad.status_code == 302

        resp_h_upd = client.post(
            reverse("real_estate:handover_update", kwargs={"pk": receipt.pk}),
            {
                "electric_meter_reading": "110.00",
                "water_meter_reading": "55.00",
                "gas_meter_reading": "30.00",
                "keys_handed_over_count": "5",
                "access_cards_count": "3",
                "client_signatory_name": contract.customer.name,
            },
        )
        assert resp_h_upd.status_code == 302

        # 4. طباعة محضر التسليم والتحقق من عدم وجود ألوان hex أو font-family
        resp_h_print = client.get(reverse("real_estate:handover_print", kwargs={"pk": receipt.pk}))
        assert resp_h_print.status_code == 200
        print_html = resp_h_print.content.decode("utf-8")
        assert "font-family" not in print_html
        assert "#2c3e50" not in print_html
        assert "var(--bs-body-bg)" in print_html

        # 5. تنفيذ التسليم الفعلي
        resp_h_exec = client.post(reverse("real_estate:handover_execute", kwargs={"pk": receipt.pk}))
        assert resp_h_exec.status_code == 302
        contract.unit.refresh_from_db()
        assert contract.unit.status == PropertyUnit.UnitStatus.DELIVERED

        # 6. قائمة الضمان وإنشاء تذكرة ضمان للوحدة المسلمة
        resp_w_list = client.get(reverse("real_estate:warranty_list"))
        assert resp_w_list.status_code == 200
        assert "بلاغ ضمان جديد" in resp_w_list.content.decode("utf-8")

        resp_w_create = client.post(
            reverse("real_estate:warranty_create"),
            {
                "unit": contract.unit.pk,
                "category": WarrantyTicket.TicketCategory.FINISHING_PLUMBING,
                "priority": WarrantyTicket.TicketPriority.HIGH,
                "warranty_type": WarrantyTicket.WarrantyType.FINISHING_ONE_YEAR,
                "title": "تسريب بسيط في الحمام",
                "description": "تفاصيل التسريب",
                "responsible_contractor": supplier.pk,
            },
        )
        assert resp_w_create.status_code == 302
        ticket = WarrantyTicket.objects.get(unit=contract.unit)

        assert client.get(reverse("real_estate:warranty_detail", kwargs={"pk": ticket.pk})).status_code == 200

        # 7. إسناد التذكرة للمقاول ثم حلها
        resp_w_assign = client.post(
            reverse("real_estate:warranty_assign", kwargs={"pk": ticket.pk}),
            {
                "responsible_contractor": supplier.pk,
                "priority": WarrantyTicket.TicketPriority.HIGH,
                "sla_days": "5",
                "engineer_notes": "يرجى المعالجة فوراً",
            },
        )
        assert resp_w_assign.status_code == 302

        resp_w_resolve = client.post(
            reverse("real_estate:warranty_resolve", kwargs={"pk": ticket.pk}),
            {"resolution_notes": "تم الإصلاح بنجاح"},
        )
        assert resp_w_resolve.status_code == 302

        # 8. اختبار مسار خصم التأمين (بدون أخطاء 500)
        resp_w_debit = client.post(
            reverse("real_estate:warranty_debit_retention", kwargs={"pk": ticket.pk}),
            {
                "repair_cost": "500.00",
                "settlement_account": cash_acc.pk,
                "closure_notes": "خصم اختباري",
            },
        )
        assert resp_w_debit.status_code == 302


@pytest.mark.django_db
class TestPopulatedOperationsE2E:
    """اختبارات صندوق الصيانة، الإنذارات القانونية، مشاركات الأراضي، وتبديل الوحدات."""

    def test_facilities_legal_partnership_swap_lifecycle(self, e2e_populated_data):
        client = e2e_populated_data["client"]
        project = e2e_populated_data["project"]
        contract = e2e_populated_data["contract"]
        unit_avail_1 = e2e_populated_data["unit_available_1"]
        unit_avail_2 = e2e_populated_data["unit_available_2"]

        # 1. صندوق الصيانة
        assert client.get(reverse("real_estate:facility_list")).status_code == 200
        assert (
            client.post(
                reverse("real_estate:facility_deposit_create"),
                {
                    "contract": contract.pk,
                    "amount": "150000.00",
                    "description": "وديعة صيانة E2E",
                },
            ).status_code
            == 302
        )
        assert (
            client.post(
                reverse("real_estate:facility_yield_create"),
                {
                    "project": project.pk,
                    "yield_amount": "5000.00",
                    "yield_rate": "12.00",
                    "certificate_number": "CERT-E2E-1",
                },
            ).status_code
            == 302
        )
        assert (
            client.post(
                reverse("real_estate:facility_expense_create"),
                {
                    "project": project.pk,
                    "expense_amount": "2000.00",
                    "expense_category": MaintenanceFundOperation.ExpenseCategory.SECURITY,
                    "description": "مصاريف أمن",
                },
            ).status_code
            == 302
        )

        # 2. الإنذارات القانونية
        resp_l_list = client.get(reverse("real_estate:legal_list"))
        assert resp_l_list.status_code == 200
        assert "إصدار إنذار قانوني" in resp_l_list.content.decode("utf-8")

        resp_l_create = client.post(
            reverse("real_estate:legal_create"),
            {
                "contract": contract.pk,
                "stage": LegalNotice.EscalationStage.STAGE_3_FORMAL_DEMAND,
                "channel": LegalNotice.NoticeChannel.COURT_BAILIFF,
                "overdue_amount": "100000.00",
                "penalty_amount": "5000.00",
                "cure_deadline_days": "15",
                "legal_letter_text": "إنذار بالسداد",
            },
        )
        assert resp_l_create.status_code == 302
        notice = LegalNotice.objects.get(contract=contract)
        assert (
            client.post(
                reverse("real_estate:legal_action", kwargs={"pk": notice.pk}),
                {"action_type": "mark_served"},
            ).status_code
            == 302
        )

        # 3. مشاركات ملاك الأراضي
        resp_p_list = client.get(reverse("real_estate:partnership_list"))
        assert resp_p_list.status_code == 200
        assert "شراكة أرض جديدة" in resp_p_list.content.decode("utf-8")

        resp_p_create = client.post(
            reverse("real_estate:partnership_create"),
            {
                "project": project.pk,
                "partner_name": "شريك أرض E2E",
                "partner_national_id": "28001011234567",
                "partner_phone": "01099887766",
                "partnership_type": LandownerPartnership.PartnershipType.UNIT_ALLOCATION,
                "revenue_share_percentage": "25.00",
                "land_area_sqm": "1000.00",
                "agreed_land_valuation": "5000000.00",
            },
        )
        assert resp_p_create.status_code == 302
        partnership = LandownerPartnership.objects.get(partner_name="شريك أرض E2E")
        assert client.get(reverse("real_estate:partnership_detail", kwargs={"pk": partnership.pk})).status_code == 200
        assert (
            client.post(
                reverse("real_estate:partnership_allocate_unit", kwargs={"pk": partnership.pk}),
                {"unit": unit_avail_1.pk, "notes": "تخصيص عيني"},
            ).status_code
            == 302
        )
        unit_avail_1.refresh_from_db()
        assert unit_avail_1.status == PropertyUnit.UnitStatus.LANDOWNER_ALLOCATED

        # 4. تبديل الوحدات
        resp_s_list = client.get(reverse("real_estate:swap_list"))
        assert resp_s_list.status_code == 200
        assert "طلب استبدال وحدة" in resp_s_list.content.decode("utf-8")

        resp_s_create = client.post(
            reverse("real_estate:swap_create"),
            {
                "contract": contract.pk,
                "new_unit": unit_avail_2.pk,
                "administrative_fee": "10000.00",
                "settlement_method": UnitSwapRecord.SettlementMethod.RE_AMORTIZE_EXISTING,
                "notes": "ترقية وحدة",
            },
        )
        assert resp_s_create.status_code == 302
        swap = UnitSwapRecord.objects.get(contract=contract)

        resp_s_detail = client.get(reverse("real_estate:swap_detail", kwargs={"pk": swap.pk}))
        assert resp_s_detail.status_code == 200
        assert "طباعة محضر الاستبدال" in resp_s_detail.content.decode("utf-8")
        assert client.get(reverse("real_estate:swap_print", kwargs={"pk": swap.pk})).status_code == 200

        resp_s_exec = client.post(reverse("real_estate:swap_execute", kwargs={"pk": swap.pk}))
        assert resp_s_exec.status_code == 302
        swap.refresh_from_db()
        assert swap.status == UnitSwapRecord.SwapStatus.EXECUTED
