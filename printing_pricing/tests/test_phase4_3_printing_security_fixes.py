# -*- coding: utf-8 -*-
import json
from decimal import Decimal
import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from core.models import SystemModule
from customer.models import Customer
from printing_pricing.models import PrintingOrder, OrderService
from supplier.models import Supplier, ServiceType, SupplierService

User = get_user_model()


@pytest.fixture
def pp_sec_setup(db):
    SystemModule.objects.update_or_create(
        code="printing_pricing",
        defaults={"name_ar": "تسعير المطبوعات", "is_enabled": True},
    )
    admin = User.objects.create_user(
        username="pp_sec_admin",
        email="pp_sec_admin@example.com",
        password="Pass1234!",
        is_staff=True,
        is_superuser=True,
    )
    unpriv = User.objects.create_user(
        username="pp_sec_unpriv",
        email="pp_sec_unpriv@example.com",
        password="Pass1234!",
    )
    staff_no_perm = User.objects.create_user(
        username="pp_sec_staff_noperm",
        email="pp_sec_staff_noperm@example.com",
        password="Pass1234!",
        is_staff=True,
    )
    customer = Customer.objects.create(
        name="عميل طباعة",
        code="CUST-PP-01",
        phone="01012345678",
        created_by=admin,
    )
    order = PrintingOrder.objects.create(
        customer=customer,
        title="كتالوج اختبار",
        order_type="brochure",
        quantity=100,
        estimated_cost=Decimal("500.00"),
        final_price=Decimal("800.00"),
        status="pending",
        created_by=admin,
    )
    OrderService.objects.create(
        order=order,
        service_category="printing",
        service_name="طباعة أوفست",
        quantity=Decimal("100"),
        unit_price=Decimal("5.00"),
        setup_cost=Decimal("50.00"),
    )
    supplier = Supplier.objects.create(
        name="مطبعة اختبار",
        code="SUP-PP-01",
        phone="01055556666",
        created_by=admin,
    )
    svc_type, _ = ServiceType.objects.get_or_create(
        code="printing",
        defaults={"name": "طباعة", "is_active": True},
    )
    supplier_svc = SupplierService.objects.create(
        supplier=supplier,
        service_type=svc_type,
        name="خدمة طباعة أوفست",
        setup_cost=Decimal("50.00"),
        is_active=True,
    )
    return {
        "admin": admin,
        "unpriv": unpriv,
        "staff_no_perm": staff_no_perm,
        "customer": customer,
        "order": order,
        "supplier_svc": supplier_svc,
    }


@pytest.mark.django_db
class TestBatch3PrintingPricingSecurity:
    def test_base_api_and_approved_orders_permissions(self, client, pp_sec_setup):
        # Unprivileged user gets 403 on BaseAPIView endpoints
        client.force_login(pp_sec_setup["unpriv"])
        assert client.get(reverse("printing_pricing:api_approved_orders")).status_code == 403
        assert client.get(
            reverse("printing_pricing:api_order_summary", kwargs={"order_id": pp_sec_setup["order"].pk})
        ).status_code == 403

        # Sales rep with sale.add_sale can call ApprovedOrdersAPIView and non-numeric customer_id won't crash
        sales_rep = User.objects.create_user(
            username="pp_sales_rep",
            email="pp_sales_rep@example.com",
            password="Pass1234!",
        )
        sales_rep.user_permissions.add(
            Permission.objects.get(content_type__app_label="sale", codename="add_sale")
        )
        client.force_login(sales_rep)
        resp = client.get(reverse("printing_pricing:api_approved_orders"), data={"customer_id": "abc"})
        assert resp.status_code == 200

    def test_save_order_service_supplier_enforces_csrf_perms_validation_and_lock(self, client, pp_sec_setup):
        url = reverse("printing_pricing:api_save_order_service_supplier")
        order = pp_sec_setup["order"]
        svc = pp_sec_setup["supplier_svc"]

        # CSRF check enforced when client has enforce_csrf_checks=True
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(pp_sec_setup["admin"])
        resp_csrf = csrf_client.post(
            url,
            data=json.dumps({"order_id": order.pk, "supplier_service_id": svc.pk, "quantity": 10}),
            content_type="application/json",
        )
        assert resp_csrf.status_code == 403

        # User with view_printingorder only (without change_printingorder) gets 403
        viewer = User.objects.create_user(
            username="pp_viewer",
            email="pp_viewer@example.com",
            password="Pass1234!",
        )
        viewer.user_permissions.add(
            Permission.objects.get(content_type__app_label="printing_pricing", codename="view_printingorder")
        )
        client.force_login(viewer)
        assert client.post(
            url,
            data=json.dumps({"order_id": order.pk, "supplier_service_id": svc.pk, "quantity": 10}),
            content_type="application/json",
        ).status_code == 403

        # Admin gets 400 on negative / NaN unit_price, setup_cost, or quantity <= 0
        client.force_login(pp_sec_setup["admin"])
        for bad_payload in (
            {"order_id": order.pk, "supplier_service_id": svc.pk, "quantity": 0},
            {"order_id": order.pk, "supplier_service_id": svc.pk, "quantity": 10, "unit_price": -5},
            {"order_id": order.pk, "supplier_service_id": svc.pk, "quantity": 10, "setup_cost": "NaN"},
        ):
            resp_bad = client.post(url, data=json.dumps(bad_payload), content_type="application/json")
            assert resp_bad.status_code == 400

        # Approved order returns 409 ORDER_LOCKED
        order.status = "approved"
        order.save(update_fields=["status"])
        resp_locked = client.post(
            url,
            data=json.dumps({"order_id": order.pk, "supplier_service_id": svc.pk, "quantity": 10}),
            content_type="application/json",
        )
        assert resp_locked.status_code == 409

    def test_order_summary_strips_costs_without_cost_perm(self, client, pp_sec_setup):
        order = pp_sec_setup["order"]
        creator = User.objects.create_user(
            username="pp_creator_nocost",
            email="pp_creator_nocost@example.com",
            password="Pass1234!",
        )
        creator.user_permissions.add(
            Permission.objects.get(content_type__app_label="printing_pricing", codename="view_printingorder")
        )
        order.created_by = creator
        order.save(update_fields=["created_by"])

        client.force_login(creator)
        resp = client.get(reverse("printing_pricing:api_order_summary", kwargs={"order_id": order.pk}))
        assert resp.status_code == 200
        payload = resp.json()
        assert "estimated_cost" not in payload["order_info"]
        assert "unit_price" not in payload["services"][0]

    def test_approve_order_blocks_is_staff_escalation_and_duplicate_order_typo_fixed(self, client, pp_sec_setup):
        order = pp_sec_setup["order"]
        staff_no_perm = pp_sec_setup["staff_no_perm"]
        order.created_by = staff_no_perm
        order.save(update_fields=["created_by"])

        # is_staff=True without permissions must NOT bypass self-approval or approval permission
        client.force_login(staff_no_perm)
        resp_approve = client.post(reverse("printing_pricing:approve_order", kwargs={"pk": order.pk}))
        assert resp_approve.status_code == 403

        # User with add_printingorder + view_all_orders can duplicate_order (verifying add_pricingorder typo fix)
        dup_user = User.objects.create_user(
            username="pp_dup_user",
            email="pp_dup_user@example.com",
            password="Pass1234!",
        )
        dup_user.user_permissions.add(
            Permission.objects.get(content_type__app_label="printing_pricing", codename="add_printingorder"),
            Permission.objects.get(content_type__app_label="printing_pricing", codename="view_all_orders"),
        )
        client.force_login(dup_user)
        resp_dup = client.post(reverse("printing_pricing:duplicate_order", kwargs={"pk": order.pk}))
        assert resp_dup.status_code == 200
        assert resp_dup.json()["success"] is True

    def test_order_detail_escapes_xss_and_dashboard_scoping_and_settings_home(self, client, pp_sec_setup):
        # Stored XSS in OrderDetailView page_subtitle
        xss_order = PrintingOrder.objects.create(
            customer=None,
            customer_name='<img src=x onerror=alert(7)>',
            title="طلب XSS",
            order_type="brochure",
            quantity=10,
            created_by=pp_sec_setup["admin"],
        )
        client.force_login(pp_sec_setup["admin"])
        resp_detail = client.get(reverse("printing_pricing:order_detail", kwargs={"pk": xss_order.pk}))
        assert resp_detail.status_code == 200
        body = resp_detail.content.decode("utf-8")
        assert "<img src=x onerror=alert(7)>" not in body
        assert "&lt;img src=x onerror=alert(7)&gt;" in body

        # DashboardView scopes counts to created_by for users without view_all_orders
        scoped_user = User.objects.create_user(
            username="pp_scoped_dash",
            email="pp_scoped_dash@example.com",
            password="Pass1234!",
        )
        scoped_user.user_permissions.add(
            Permission.objects.get(content_type__app_label="printing_pricing", codename="view_printingorder")
        )
        client.force_login(scoped_user)
        resp_dash = client.get(reverse("printing_pricing:dashboard"))
        assert resp_dash.status_code == 200
        assert resp_dash.context["stats"]["total_orders"] == 0

        # settings_home rejects is_staff=True without manage_pricing_settings
        client.force_login(pp_sec_setup["staff_no_perm"])
        assert client.get(reverse("printing_pricing:settings_home")).status_code == 403
