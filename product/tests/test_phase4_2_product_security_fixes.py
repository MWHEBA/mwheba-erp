"""
Security regression tests for Phase 4.2 (Product & Warehouses Module).
Covers Batch 1: Stock movement RBAC & warehouse scoping, stock_adjust atomic/finite guards,
product_import RBAC & warehouse scoping, and URL shadowing resolution.
"""
from decimal import Decimal
import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import resolve, reverse

from product.models import Category, Product, Stock, StockMovement, Unit, Warehouse

User = get_user_model()


@pytest.fixture
def product_fixtures(db):
    admin_user = User.objects.create_user(
        username="prod_super",
        email="prod_super@example.com",
        password="Pass1234!",
        is_superuser=True,
        is_staff=True,
    )
    wh_keeper = User.objects.create_user(
        username="wh_keeper",
        email="wh_keeper@example.com",
        password="Pass1234!",
    )
    wh_keeper.user_permissions.add(
        Permission.objects.get(content_type__app_label="product", codename="add_product"),
        Permission.objects.get(content_type__app_label="product", codename="change_stock"),
        Permission.objects.get(content_type__app_label="product", codename="add_inventorymovement"),
        Permission.objects.get(content_type__app_label="product", codename="delete_inventorymovement"),
    )

    unpriv_user = User.objects.create_user(
        username="prod_unpriv",
        email="prod_unpriv@example.com",
        password="Pass1234!",
    )

    wh_managed = Warehouse.objects.create(
        name="مخزن 1",
        code="WH-SEC-1",
        location="القاهرة",
        manager=wh_keeper,
        is_active=True,
    )
    wh_other = Warehouse.objects.create(
        name="مخزن 2",
        code="WH-SEC-2",
        location="الإسكندرية",
        manager=admin_user,
        is_active=True,
    )

    cat = Category.objects.create(name="تصنيف اختبار")
    unit = Unit.objects.create(name="قطعة", symbol="PCS")
    product = Product.objects.create(
        name="منتج اختبار مخزون",
        sku="SKU-SEC-01",
        category=cat,
        unit=unit,
        cost_price=Decimal("50.00"),
        selling_price=Decimal("100.00"),
        created_by=admin_user,
    )

    stock_managed = Stock.objects.create(product=product, warehouse=wh_managed, quantity=10)
    stock_other = Stock.objects.create(product=product, warehouse=wh_other, quantity=10)
    movement_other = StockMovement.objects.create(
        product=product,
        warehouse=wh_other,
        movement_type="in",
        quantity=5,
        quantity_before=5,
        quantity_after=10,
        created_by=admin_user,
    )

    return {
        "admin": admin_user,
        "wh_keeper": wh_keeper,
        "unpriv": unpriv_user,
        "wh_managed": wh_managed,
        "wh_other": wh_other,
        "product": product,
        "stock_managed": stock_managed,
        "stock_other": stock_other,
        "movement_other": movement_other,
    }


@pytest.mark.django_db
class TestBatch1StockMovementsAndAdjustments:
    def test_unprivileged_blocked_from_stock_mutations(self, client, product_fixtures):
        client.force_login(product_fixtures["unpriv"])
        mov = product_fixtures["movement_other"]
        stock = product_fixtures["stock_managed"]

        assert client.get(reverse("product:stock_movement_create")).status_code == 403
        assert client.post(reverse("product:stock_movement_create"), data={}).status_code == 403
        assert client.get(reverse("product:stock_movement_delete", kwargs={"pk": mov.pk})).status_code == 403
        assert client.post(reverse("product:stock_movement_delete", kwargs={"pk": mov.pk})).status_code == 403
        assert client.post(reverse("product:add_stock_movement"), data={}).status_code == 403
        assert client.post(reverse("product:stock_adjust", kwargs={"pk": stock.pk}), data={"quantity": "5"}).status_code == 403

    def test_warehouse_scoping_and_finite_validation_on_stock_apis(self, client, product_fixtures):
        client.force_login(product_fixtures["wh_keeper"])
        prod = product_fixtures["product"]
        wh_managed = product_fixtures["wh_managed"]
        wh_other = product_fixtures["wh_other"]
        mov_other = product_fixtures["movement_other"]
        stock_managed = product_fixtures["stock_managed"]

        # Warehouse keeper cannot delete movement or adjust stock in unmanaged warehouse
        assert client.get(reverse("product:stock_movement_delete", kwargs={"pk": mov_other.pk})).status_code == 403
        assert client.post(reverse("product:stock_movement_delete", kwargs={"pk": mov_other.pk})).status_code == 403
        assert client.post(
            reverse("product:add_stock_movement"),
            data={
                "product_id": prod.pk,
                "warehouse_id": wh_other.pk,
                "movement_type": "in",
                "quantity": "5",
            },
        ).status_code == 403

        # Negative / zero / NaN / Infinity rejected with 400 on add_stock_movement
        for bad_qty in ("0", "-5", "NaN", "Infinity"):
            resp = client.post(
                reverse("product:add_stock_movement"),
                data={
                    "product_id": prod.pk,
                    "warehouse_id": wh_managed.pk,
                    "movement_type": "in",
                    "quantity": bad_qty,
                },
            )
            assert resp.status_code == 400

        # stock_adjust rejects NaN, Infinity, and negative without corrupting stock
        for bad_qty in ("-1", "NaN", "Infinity"):
            client.post(
                reverse("product:stock_adjust", kwargs={"pk": stock_managed.pk}),
                data={"quantity": bad_qty},
            )
            stock_managed.refresh_from_db()
            assert stock_managed.quantity == 10


@pytest.mark.django_db
class TestBatch1ProductImportAndURLShadowing:
    def test_unprivileged_blocked_from_product_import_and_template(self, client, product_fixtures):
        client.force_login(product_fixtures["unpriv"])
        assert client.get(reverse("product:product_import")).status_code == 403
        assert client.post(reverse("product:product_import"), data={}).status_code == 403
        assert client.get(reverse("product:product_import_template")).status_code == 403

    def test_product_import_enforces_change_perm_and_warehouse_scoping(self, client, product_fixtures):
        client.force_login(product_fixtures["wh_keeper"])
        csv_file = SimpleUploadedFile("items.csv", b"name,sku\nTest,SKU-1\n", content_type="text/csv")

        # update_existing requires product.change_product
        resp_update = client.post(
            reverse("product:product_import"),
            data={"action": "upload", "update_existing": "on", "import_file": csv_file},
        )
        assert resp_update.status_code == 403

        # unmanaged warehouse_id blocked
        csv_file2 = SimpleUploadedFile("items2.csv", b"name,sku\nTest,SKU-2\n", content_type="text/csv")
        resp_wh = client.post(
            reverse("product:product_import"),
            data={"action": "upload", "warehouse_id": product_fixtures["wh_other"].pk, "import_file": csv_file2},
        )
        assert resp_wh.status_code == 403

    def test_available_products_url_no_longer_shadowed(self):
        from product.views.voucher_views import GetAvailableProductsView

        match = resolve("/products/api/available-products/")
        assert match.func.view_class is GetAvailableProductsView


# ==================== BATCH 2 TESTS ====================


@pytest.mark.django_db
class TestBatch2CatalogAndSupplierPriceRBAC:
    def test_unprivileged_blocked_from_catalog_warehouse_bundle_and_currency_mutations(self, client, product_fixtures):
        prod = product_fixtures["product"]
        wh = product_fixtures["wh_managed"]
        cat = prod.category
        unit = prod.unit

        client.force_login(product_fixtures["unpriv"])

        assert client.get(reverse("product:bundle_edit", kwargs={"pk": prod.pk})).status_code == 403
        assert client.post(reverse("product:warehouse_create"), data={}).status_code == 403
        assert client.post(reverse("product:warehouse_delete", kwargs={"pk": wh.pk}), data={}).status_code == 403
        assert client.post(reverse("product:category_create"), data={}).status_code == 403
        assert client.post(reverse("product:category_delete", kwargs={"pk": cat.pk}), data={}).status_code == 403
        assert client.post(reverse("product:unit_create"), data={}).status_code == 403
        assert client.post(reverse("product:unit_delete", kwargs={"pk": unit.pk}), data={}).status_code == 403
        assert client.post(reverse("product:update_currency_prices", kwargs={"pk": prod.pk}), data={}).status_code == 403

    def test_supplier_price_apis_enforce_rbac_and_positive_costs(self, client, product_fixtures):
        import json
        from supplier.models import Supplier, SupplierType

        prod = product_fixtures["product"]
        stype = SupplierType.objects.create(name="توريد عام")
        supplier = Supplier.objects.create(name="مورد اختبار", code="SUP-SEC-01", primary_type=stype)

        # Unprivileged user blocked on all 5 supplier price APIs
        client.force_login(product_fixtures["unpriv"])
        assert client.post(reverse("product:add_supplier_price_api"), data=json.dumps({}), content_type="application/json").status_code == 403
        assert client.post(reverse("product:edit_supplier_price_api", kwargs={"pk": 1}), data=json.dumps({}), content_type="application/json").status_code == 403
        assert client.post(reverse("product:set_default_supplier_api", kwargs={"pk": 1}), data=json.dumps({}), content_type="application/json").status_code == 403
        assert client.get(reverse("product:supplier_price_history_api", kwargs={"pk": 1})).status_code == 403
        assert client.get(reverse("product:product_price_comparison_api", kwargs={"product_id": prod.pk})).status_code == 403

        # User with product.change_product can call add_supplier_price_api, but negative/zero/NaN cost_price returns 400
        prod_editor = User.objects.create_user(
            username="prod_editor_sec",
            email="prod_editor_sec@example.com",
            password="Pass1234!",
        )
        prod_editor.user_permissions.add(
            Permission.objects.get(content_type__app_label="product", codename="change_product")
        )
        client.force_login(prod_editor)
        for bad_cost in ("-50", "0", "NaN", "Infinity"):
            resp = client.post(
                reverse("product:add_supplier_price_api"),
                data=json.dumps({
                    "product_id": prod.pk,
                    "supplier_id": supplier.pk,
                    "cost_price": bad_cost,
                }),
                content_type="application/json",
            )
            assert resp.status_code == 400

    def test_update_currency_prices_enforces_cost_perm_and_rejects_negative(self, client, product_fixtures):
        from financial.models import Currency

        Currency.objects.create(code="USD", name="دولار", symbol="$")
        prod_editor = User.objects.create_user(
            username="curr_editor",
            email="curr_editor@example.com",
            password="Pass1234!",
        )
        prod_editor.user_permissions.add(
            Permission.objects.get(content_type__app_label="product", codename="change_product")
        )
        client.force_login(prod_editor)
        url = reverse("product:update_currency_prices", kwargs={"pk": product_fixtures["product"].pk})

        # Submitting cost_price without cost perm returns 403
        resp_cost_perm = client.post(url, data={"currency_code": "USD", "cost_price": "10"})
        assert resp_cost_perm.status_code == 403

        # Submitting negative or NaN selling_price returns 400
        for bad_val in ("-10", "NaN"):
            resp_bad = client.post(url, data={"currency_code": "USD", "selling_price": bad_val})
            assert resp_bad.status_code == 400


@pytest.mark.django_db
class TestBatch2BatchVoucherNegativeCostAndWarehouseScoping:
    def test_batch_voucher_rejects_negative_cost_and_blocks_unmanaged_user(self, client, product_fixtures):
        from product.models import BatchVoucher

        prod = product_fixtures["product"]
        wh_other = product_fixtures["wh_other"]
        voucher = BatchVoucher.objects.create(
            voucher_type="receipt",
            warehouse=wh_other,
            purpose_type="other",
            created_by=product_fixtures["admin"],
        )

        # User with batchvoucher perms but ZERO managed warehouses must NOT bypass scoping
        no_wh_user = User.objects.create_user(
            username="no_wh_user",
            email="no_wh_user@example.com",
            password="Pass1234!",
        )
        no_wh_user.user_permissions.add(
            Permission.objects.get(content_type__app_label="product", codename="view_batchvoucher"),
            Permission.objects.get(content_type__app_label="product", codename="add_batchvoucher"),
            Permission.objects.get(content_type__app_label="product", codename="change_batchvoucher"),
            Permission.objects.get(content_type__app_label="product", codename="delete_batchvoucher"),
            Permission.objects.get(content_type__app_label="product", codename="approve_batchvoucher"),
        )
        client.force_login(no_wh_user)

        assert client.get(reverse("product:batch_voucher_detail", kwargs={"pk": voucher.pk})).status_code == 404
        assert client.post(
            reverse("product:batch_voucher_approve", kwargs={"pk": voucher.pk}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).status_code == 403
        assert client.post(reverse("product:batch_voucher_delete", kwargs={"pk": voucher.pk})).status_code == 403

        # Admin creating batch voucher with negative unit_cost must be rejected (no voucher created)
        client.force_login(product_fixtures["admin"])
        before_count = BatchVoucher.objects.count()
        client.post(
            reverse("product:batch_voucher_create"),
            data={
                "voucher_type": "receipt",
                "warehouse": wh_other.pk,
                "purpose_type": "other",
                "product[]": [str(prod.pk)],
                "quantity[]": ["5"],
                "unit_cost[]": ["-100"],
            },
        )
        assert BatchVoucher.objects.count() == before_count



@pytest.mark.django_db
class TestBatch3StoredXssAndCsvHardening:
    def test_product_list_escapes_xss_in_name_and_sku(self, client, product_fixtures):
        from product.models import Product

        xss_prod = Product.objects.create(
            name='<img src=x onerror=alert(1)>',
            sku='XSS-<script>alert(2)</script>',
            category=product_fixtures["product"].category,
            unit=product_fixtures["product"].unit,
            cost_price=10,
            selling_price=20,
            is_active=True,
            created_by=product_fixtures["admin"],
        )
        client.force_login(product_fixtures["admin"])
        resp = client.get(
            reverse("product:product_list"),
            data={"search": xss_prod.sku},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        assert resp.status_code == 200
        body = resp.content.decode("utf-8")
        assert "<img src=x onerror=alert(1)>" not in body
        assert "<script>alert(2)</script>" not in body
        assert "&lt;img src=x onerror=alert(1)&gt;" in body

    def test_csv_export_enforces_perm_scoping_and_formula_neutralization(self, client, product_fixtures):
        from product.models import Product, Stock

        wh_managed = product_fixtures["wh_managed"]
        wh_other = product_fixtures["wh_other"]
        formula_prod = Product.objects.create(
            name="=CMD|'/C calc'!A0",
            sku="+SUM(1,2)",
            category=product_fixtures["product"].category,
            unit=product_fixtures["product"].unit,
            cost_price=10,
            selling_price=20,
            is_active=True,
            created_by=product_fixtures["admin"],
        )
        Stock.objects.create(product=formula_prod, warehouse=wh_managed, quantity=5)

        client.force_login(product_fixtures["unpriv"])
        assert client.get(reverse("product:export_stock_movements")).status_code == 403
        assert client.get(reverse("product:export_warehouse_inventory_all")).status_code == 403
        assert client.get(
            reverse("product:export_warehouse_inventory", kwargs={"warehouse_id": wh_managed.pk})
        ).status_code == 403

        wh_keeper = product_fixtures["wh_keeper"]
        wh_keeper.user_permissions.add(
            Permission.objects.get(content_type__app_label="product", codename="view_stock")
        )
        client.force_login(wh_keeper)

        # Unmanaged warehouse export is blocked
        assert client.get(
            reverse("product:export_warehouse_inventory", kwargs={"warehouse_id": wh_other.pk})
        ).status_code == 403

        # Managed warehouse export succeeds with formula neutralization
        resp_ok = client.get(
            reverse("product:export_warehouse_inventory", kwargs={"warehouse_id": wh_managed.pk})
        )
        assert resp_ok.status_code == 200
        csv_text = resp_ok.content.decode("utf-8")
        assert "'=CMD|'/C calc'!A0" in csv_text
        assert "'+SUM(1,2)" in csv_text


@pytest.mark.django_db
class TestBatch3CostApiAndQueryFilterHardening:
    def test_cost_and_invoice_lookup_apis_enforce_perms_and_strip_cost(self, client, product_fixtures):
        prod = product_fixtures["product"]
        cost_url = reverse("product:get_product_cost")
        lookup_url = reverse("product:invoice_product_lookup")

        # Unprivileged user gets 403 on both
        client.force_login(product_fixtures["unpriv"])
        assert client.get(cost_url, data={"product_id": prod.pk}).status_code == 403
        assert client.get(lookup_url, data={"q": prod.sku}).status_code == 403

        # Sales rep can lookup product for invoice, but cost fields are stripped
        sales_rep = User.objects.create_user(
            username="sales_rep_p42",
            email="sales_rep_p42@example.com",
            password="Pass1234!",
        )
        sales_rep.user_permissions.add(
            Permission.objects.get(content_type__app_label="sale", codename="add_sale")
        )
        client.force_login(sales_rep)
        assert client.get(cost_url, data={"product_id": prod.pk}).status_code == 403

        resp_lookup = client.get(lookup_url, data={"q": prod.sku, "type": "sale"})
        assert resp_lookup.status_code == 200
        items = resp_lookup.json().get("products", [])
        assert len(items) >= 1
        for key in ("cost_price", "cost_price_base", "last_purchase_price", "supplier_lpp"):
            assert key not in items[0]

        # Admin gets 200 with cost_price on both
        client.force_login(product_fixtures["admin"])
        resp_cost_admin = client.get(cost_url, data={"product_id": prod.pk})
        assert resp_cost_admin.status_code == 200
        assert "unit_cost" in resp_cost_admin.json()

        resp_lookup_admin = client.get(lookup_url, data={"q": prod.sku, "type": "sale"})
        assert resp_lookup_admin.status_code == 200
        assert "cost_price" in resp_lookup_admin.json()["products"][0]

    def test_non_numeric_query_filters_do_not_crash(self, client, product_fixtures):
        client.force_login(product_fixtures["admin"])
        assert client.get(
            reverse("product:stock_list"),
            data={"warehouse": "abc", "category": "xyz"},
        ).status_code == 200
        assert client.get(
            reverse("product:batch_voucher_list"),
            data={"warehouse": "not_an_int"},
        ).status_code == 200


@pytest.mark.django_db
class TestBatch3ResidualAuditFixes:
    def test_invoice_lookup_strips_nested_variant_and_currency_costs(self, client, product_fixtures):
        from financial.models import Currency
        from product.models import ProductVariant, ProductCurrencyPrice

        prod = product_fixtures["product"]
        curr = Currency.objects.create(code="EUR", name="يورو", symbol="€")
        ProductCurrencyPrice.objects.create(
            product=prod,
            currency=curr,
            indicative_cost_price=80,
            indicative_selling_price=120,
        )
        ProductVariant.objects.create(
            product=prod,
            name="أحمر",
            sku="VAR-RED-01",
            cost_price=55,
            selling_price=95,
            is_active=True,
        )

        sales_rep = User.objects.create_user(
            username="sales_rep_nested",
            email="sales_rep_nested@example.com",
            password="Pass1234!",
        )
        sales_rep.user_permissions.add(
            Permission.objects.get(content_type__app_label="sale", codename="add_sale")
        )
        client.force_login(sales_rep)

        resp = client.get(
            reverse("product:invoice_product_lookup"),
            data={"q": prod.sku, "type": "sale"},
        )
        assert resp.status_code == 200
        item = resp.json()["products"][0]
        assert len(item["variants"]) == 1
        assert "cost_price" not in item["variants"][0]
        assert "cost_price_base" not in item["variants"][0]
        assert "EUR" in item["currency_prices"]
        assert "cost" not in item["currency_prices"]["EUR"]

    def test_product_detail_enforces_perm_and_warehouse_scoping(self, client, product_fixtures):
        prod = product_fixtures["product"]
        url = reverse("product:product_detail", kwargs={"pk": prod.pk})

        client.force_login(product_fixtures["unpriv"])
        assert client.get(url).status_code == 403

        wh_keeper = product_fixtures["wh_keeper"]
        wh_keeper.user_permissions.add(
            Permission.objects.get(content_type__app_label="product", codename="view_product")
        )
        client.force_login(wh_keeper)
        resp = client.get(url)
        assert resp.status_code == 200
        stock_wh_ids = [s.warehouse_id for s in resp.context["stock_items"]]
        assert product_fixtures["wh_managed"].pk in stock_wh_ids
        assert product_fixtures["wh_other"].pk not in stock_wh_ids

    def test_price_manager_rejects_non_finite_and_unauthorized_cost_edit(self, client, product_fixtures):
        import json

        editor = User.objects.create_user(
            username="pm_editor",
            email="pm_editor@example.com",
            password="Pass1234!",
        )
        editor.user_permissions.add(
            Permission.objects.get(content_type__app_label="product", codename="change_product")
        )
        client.force_login(editor)
        url = reverse("product:price_manager_update")

        resp_cost = client.post(
            url,
            data=json.dumps({"id": product_fixtures["product"].pk, "field": "cost_price", "value": "99"}),
            content_type="application/json",
        )
        assert resp_cost.status_code == 403

        for bad_val in ("NaN", "Infinity"):
            resp_bad = client.post(
                url,
                data=json.dumps({"id": product_fixtures["product"].pk, "field": "selling_price", "value": bad_val}),
                content_type="application/json",
            )
            assert resp_bad.status_code == 400

    def test_product_list_renders_bundle_without_crash_and_subcategories_ajax_hardened(self, client, product_fixtures):
        from product.models import Product, BundleComponent

        bundle = Product.objects.create(
            name="باقة اختبار",
            sku="BND-TEST-01",
            category=product_fixtures["product"].category,
            unit=product_fixtures["product"].unit,
            cost_price=50,
            selling_price=90,
            is_active=True,
            is_bundle=True,
            created_by=product_fixtures["admin"],
        )
        BundleComponent.objects.create(
            bundle_product=bundle,
            component_product=product_fixtures["product"],
            required_quantity=2,
        )

        client.force_login(product_fixtures["admin"])
        resp_list = client.get(
            reverse("product:product_list"),
            data={"search": bundle.sku},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        assert resp_list.status_code == 200

        # Subcategories AJAX
        sub_url = reverse("product:get_subcategories")
        client.force_login(product_fixtures["unpriv"])
        assert client.get(sub_url, data={"parent_id": "1"}).status_code == 403

        client.force_login(product_fixtures["admin"])
        resp_non_int = client.get(sub_url, data={"parent_id": "not_an_int"})
        assert resp_non_int.status_code == 200
        assert resp_non_int.json()["subcategories"] == []


@pytest.mark.django_db
class TestBatch3FinalSweepFixes:
    def test_product_detail_escapes_page_subtitle_xss(self, client, product_fixtures):
        from product.models import Product

        xss_prod = Product.objects.create(
            name="منتج اختبار الهيدر",
            sku='<img src=x onerror=alert(9)>',
            category=product_fixtures["product"].category,
            unit=product_fixtures["product"].unit,
            cost_price=10,
            selling_price=20,
            is_active=True,
            created_by=product_fixtures["admin"],
        )
        client.force_login(product_fixtures["admin"])
        resp = client.get(reverse("product:product_detail", kwargs={"pk": xss_prod.pk}))
        assert resp.status_code == 200
        body = resp.content.decode("utf-8")
        assert "<img src=x onerror=alert(9)>" not in body
        assert "&lt;img src=x onerror=alert(9)&gt;" in body

    def test_product_bulk_edit_rejects_non_finite_values(self, client, product_fixtures):
        client.force_login(product_fixtures["admin"])
        url = reverse("product:product_bulk_edit")
        for bad_val in ("NaN", "Infinity"):
            resp = client.post(
                url,
                data={
                    "product_ids": [str(product_fixtures["product"].pk)],
                    "field": "selling_price",
                    "value": bad_val,
                },
            )
            assert resp.status_code == 400

    def test_low_stock_products_enforces_warehouse_scoping(self, monkeypatch, product_fixtures):
        from django.http import HttpResponse
        from django.test import RequestFactory
        import product.views.main_views as mv
        from product.models import Product, Stock

        low_prod = Product.objects.create(
            name="منتج حد الطلب",
            sku="LOW-STK-01",
            category=product_fixtures["product"].category,
            unit=product_fixtures["product"].unit,
            cost_price=10,
            selling_price=20,
            min_stock=20,
            is_active=True,
            created_by=product_fixtures["admin"],
        )
        Stock.objects.create(product=low_prod, warehouse=product_fixtures["wh_managed"], quantity=5)
        Stock.objects.create(product=low_prod, warehouse=product_fixtures["wh_other"], quantity=5)

        captured = {}
        monkeypatch.setattr(mv, "render", lambda req, tpl, ctx: captured.update(ctx) or HttpResponse("ok"))

        wh_keeper = product_fixtures["wh_keeper"]
        wh_keeper.user_permissions.add(
            Permission.objects.get(content_type__app_label="product", codename="view_product")
        )
        req = RequestFactory().get("/products/low-stock/")
        req.user = wh_keeper
        resp = mv.low_stock_products(req)
        assert resp.status_code == 200
        wh_ids = [s.warehouse_id for s in captured["low_stock_items"]]
        assert product_fixtures["wh_managed"].pk in wh_ids
        assert product_fixtures["wh_other"].pk not in wh_ids
