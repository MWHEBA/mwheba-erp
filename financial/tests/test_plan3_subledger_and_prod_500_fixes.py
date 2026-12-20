import pytest
from decimal import Decimal
from django.utils import timezone
from django.test import RequestFactory
from django.contrib.auth import get_user_model

from customer.models import CustomerTransaction
from supplier.models import SupplierTransaction
from product.models import Product, Category, Warehouse, Unit, Stock, SerialNumber
from product.forms import ProductForm
from financial.models import ChartOfAccounts, AccountType, AccountingPeriod, Currency
from sale.models import Sale
from sale.services.sale_service import SaleService
from purchase.models import Purchase, PurchaseItem
from purchase.views.purchase_views import purchase_duplicate
from financial.services.partner_subledger_service import PartnerSubledgerService
from utils.export import export_to_excel, ExcelExporter

User = get_user_model()


@pytest.fixture
def p3_env(db):
    user = User.objects.create_superuser(username="p3_admin", email="p3@test.com", password="password")
    today = timezone.localdate()
    AccountingPeriod.objects.get_or_create(
        start_date=today.replace(month=1, day=1),
        end_date=today.replace(month=12, day=31),
        defaults={"name": f"FY {today.year}", "status": "open"},
    )
    SerialNumber.objects.get_or_create(document_type="sale", year=today.year, defaults={"prefix": "INV", "last_number": 0})
    SerialNumber.objects.get_or_create(document_type="purchase", year=today.year, defaults={"prefix": "PUR", "last_number": 0})

    cash_type, _ = AccountType.objects.get_or_create(code="CASH", defaults={"name": "نقدية", "nature": "debit"})
    asset_type, _ = AccountType.objects.get_or_create(code="ASSET", defaults={"name": "أصول", "nature": "debit"})
    rev_type, _ = AccountType.objects.get_or_create(code="REVENUE", defaults={"name": "إيرادات", "nature": "credit"})
    liab_type, _ = AccountType.objects.get_or_create(code="LIABILITY", defaults={"name": "خصوم", "nature": "credit"})
    exp_type, _ = AccountType.objects.get_or_create(code="EXPENSE", defaults={"name": "مصروفات", "nature": "debit"})

    egp, _ = Currency.objects.get_or_create(code="EGP", defaults={"name": "جنيه مصري", "symbol": "ج.م", "is_functional": True, "is_active": True})
    Currency.objects.get_or_create(code="USD", defaults={"name": "دولار", "symbol": "$", "is_functional": False, "is_active": True})

    ChartOfAccounts.objects.get_or_create(code="11110", defaults={"name": "الخزينة", "account_type": cash_type, "is_active": True, "is_cash_account": True})
    ChartOfAccounts.objects.get_or_create(code="11210", defaults={"name": "العملاء", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="21110", defaults={"name": "الموردون", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="11310", defaults={"name": "المخزون", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="41100", defaults={"name": "المبيعات", "account_type": rev_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="51100", defaults={"name": "تكلفة البضاعة", "account_type": exp_type, "is_active": True})

    cat, _ = Category.objects.get_or_create(name="P3 Cat", defaults={"is_active": True})
    wh, _ = Warehouse.objects.get_or_create(code="P3WH", defaults={"name": "P3 Warehouse", "is_active": True})
    unit, _ = Unit.objects.get_or_create(symbol="pcs", defaults={"name": "Piece", "is_active": True})

    product = Product.objects.create(
        sku="P3-PROD-1",
        name="Plan3 Item",
        category=cat,
        unit=unit,
        cost_price=Decimal("100.00"),
        selling_price=Decimal("200.00"),
        is_active=True,
        created_by=user,
    )
    Stock.objects.create(product=product, warehouse=wh, quantity=Decimal("10.0000"), average_cost=Decimal("100.0000"))

    from customer.services import CustomerService
    customer = CustomerService().create_customer(name="P3 Customer", code="P3CUST1", phone="0105555555", user=user)

    from supplier.services import SupplierService
    supplier = SupplierService().create_supplier(name="P3 Supplier", code="P3SUP1", phone="0106666666", user=user)

    return {"user": user, "today": today, "egp": egp, "wh": wh, "cat": cat, "unit": unit, "product": product, "customer": customer, "supplier": supplier}


@pytest.mark.django_db
def test_customer_transaction_populates_journal_entry_and_updates_number_on_edit(p3_env):
    user = p3_env["user"]
    customer = p3_env["customer"]
    product = p3_env["product"]
    wh = p3_env["wh"]

    sale = SaleService.create_sale(
        data={
            "customer_id": customer.id,
            "warehouse_id": wh.id,
            "payment_method": "credit",
            "vat_active": False,
            "tax": Decimal("0.00"),
            "items": [{"product_id": product.id, "quantity": Decimal("2"), "unit_price": Decimal("200.00"), "is_taxable": False, "tax_rate": Decimal("0.00")}],
        },
        user=user,
    )
    txn = CustomerTransaction.objects.get(customer=customer, transaction_type="INVOICE", reference_id=str(sale.id))
    assert txn.reference_type == "Sale"
    assert txn.journal_entry_id == sale.journal_entry_id
    assert txn.transaction_number == sale.number

    # Simulate number/date/total change and re-sync via record_sale_invoice
    sale.number = "INV-RENAMED-99"
    sale.total = Decimal("500.00")
    sale.total_functional = Decimal("500.00")
    sale.save(update_fields=["number", "total", "total_functional"])

    PartnerSubledgerService.record_sale_invoice(sale, user=user)
    txn.refresh_from_db()
    assert txn.transaction_number == "INV-RENAMED-99"
    assert txn.functional_amount == Decimal("500.00")
    assert txn.reference_type == "Sale"


@pytest.mark.django_db
def test_supplier_transaction_records_and_updates_functional_amount_and_dates(p3_env):
    supplier = p3_env["supplier"]
    wh = p3_env["wh"]
    user = p3_env["user"]

    pur = Purchase.objects.create(
        number="PUR-P3-001",
        supplier=supplier,
        warehouse=wh,
        date=p3_env["today"],
        subtotal=Decimal("500.00"),
        total=Decimal("500.00"),
        total_functional=Decimal("500.00"),
        created_by=user,
    )
    txn = PartnerSubledgerService.record_purchase_bill(pur, user=user)
    assert txn is not None
    assert txn.functional_amount == Decimal("500.00")
    assert txn.issue_date == p3_env["today"]

    new_date = p3_env["today"].replace(day=1)
    pur.date = new_date
    pur.total = Decimal("750.00")
    pur.total_functional = Decimal("750.00")
    pur.save(update_fields=["date", "total", "total_functional"])

    PartnerSubledgerService.record_purchase_bill(pur, user=user)
    txn.refresh_from_db()
    assert txn.issue_date == new_date
    assert txn.functional_amount == Decimal("750.00")


def test_excel_export_handles_timezone_aware_datetimes():
    now_aware = timezone.now()
    data = [{"created_at": now_aware, "name": "Test Row"}]
    raw_bytes = export_to_excel(data, fields=["created_at", "name"], headers=["التاريخ", "الاسم"])
    assert isinstance(raw_bytes, bytes)
    assert len(raw_bytes) > 0

    exporter = ExcelExporter(filename="tz_exporter_test")
    exporter.add_headers(["التاريخ", "الاسم"])
    exporter.add_data([[now_aware, "Row 2"]])
    resp2 = exporter.save()
    assert resp2.status_code == 200
    assert len(resp2.content) > 0


@pytest.mark.django_db
def test_product_form_clean_cost_price_returns_zero_when_omitted(p3_env):
    form = ProductForm(
        data={
            "name": "No Cost Product",
            "sku": "P3-NOCOST-1",
            "category": p3_env["cat"].id,
            "unit": p3_env["unit"].id,
            "selling_price": "150.00",
            "cost_price": "",
            "min_stock": "0",
            "is_active": "on",
        }
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["cost_price"] == Decimal("0.00")


@pytest.mark.django_db
def test_purchase_duplicate_renders_without_currencies_500(p3_env):
    user = p3_env["user"]
    supplier = p3_env["supplier"]
    wh = p3_env["wh"]
    product = p3_env["product"]

    pur = Purchase.objects.create(
        number="PUR-DUP-001",
        supplier=supplier,
        warehouse=wh,
        date=p3_env["today"],
        subtotal=Decimal("100.00"),
        total=Decimal("100.00"),
        created_by=user,
    )
    PurchaseItem.objects.create(purchase=pur, product=product, quantity=Decimal("1"), unit_price=Decimal("100.00"), total=Decimal("100.00"))

    rf = RequestFactory()
    request = rf.get(f"/purchases/{pur.pk}/duplicate/")
    request.user = user
    response = purchase_duplicate(request, pur.pk)
    assert response.status_code == 200


@pytest.mark.django_db
def test_direct_delete_sale_and_purchase_closes_subledger_transactions(p3_env):
    user = p3_env["user"]
    customer = p3_env["customer"]
    supplier = p3_env["supplier"]
    wh = p3_env["wh"]

    sale = Sale.objects.create(
        number="INV-DEL-001",
        customer=customer,
        warehouse=wh,
        date=p3_env["today"],
        subtotal=Decimal("200.00"),
        total=Decimal("200.00"),
        total_functional=Decimal("200.00"),
        created_by=user,
    )
    ct = PartnerSubledgerService.record_sale_invoice(sale, user=user)
    assert ct.status == "OPEN"
    sale.delete()
    ct.refresh_from_db()
    assert ct.status == "CLOSED"
    assert ct.open_amount == Decimal("0.00")

    pur = Purchase.objects.create(
        number="PUR-DEL-001",
        supplier=supplier,
        warehouse=wh,
        date=p3_env["today"],
        subtotal=Decimal("300.00"),
        total=Decimal("300.00"),
        total_functional=Decimal("300.00"),
        created_by=user,
    )
    st = PartnerSubledgerService.record_purchase_bill(pur, user=user)
    assert st.status == "OPEN"
    pur.delete()
    st.refresh_from_db()
    assert st.status == "CLOSED"
    assert st.open_amount == Decimal("0.00")
