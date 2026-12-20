import pytest
from decimal import Decimal
from django.db.models import Sum
from django.utils import timezone
from django.contrib.auth import get_user_model

from product.models import Product, Category, Warehouse, Unit, Stock, StockMovement, SerialNumber
from financial.models import (
    ChartOfAccounts,
    AccountType,
    AccountingPeriod,
    Currency,
    JournalEntry,
    JournalEntryLine,
)
from sale.models import SalesOrder, SalesOrderItem
from sale.services.sale_service import SaleService
from sale.services.sales_service import SalesService
from purchase.models import (
    PurchaseOrder,
    PurchaseOrderItem,
    GoodsReceivedNote,
    GoodsReceivedNoteItem,
)
from purchase.services.purchase_service import PurchaseService
from purchase.services.grn_posting_service import GRNPostingService
from governance.services.movement_service import MovementService

User = get_user_model()


@pytest.fixture
def dp_env(db):
    user = User.objects.create_superuser(username="dp_admin", email="dp@test.com", password="password")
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

    Currency.objects.get_or_create(code="EGP", defaults={"name": "جنيه مصري", "symbol": "ج.م", "is_functional": True, "is_active": True})

    ChartOfAccounts.objects.get_or_create(code="11110", defaults={"name": "الخزينة", "account_type": cash_type, "is_active": True, "is_cash_account": True})
    ChartOfAccounts.objects.get_or_create(code="11210", defaults={"name": "العملاء", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="21110", defaults={"name": "الموردون", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="11310", defaults={"name": "المخزون", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="21210", defaults={"name": "وسيط GRNI", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="41100", defaults={"name": "المبيعات", "account_type": rev_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="51100", defaults={"name": "تكلفة البضاعة", "account_type": exp_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="52430", defaults={"name": "مصروفات إدارية", "account_type": exp_type, "is_active": True})

    cat, _ = Category.objects.get_or_create(name="DP Cat", defaults={"is_active": True})
    wh, _ = Warehouse.objects.get_or_create(code="DPWH", defaults={"name": "DP Warehouse", "is_active": True})
    unit, _ = Unit.objects.get_or_create(symbol="pcs", defaults={"name": "Piece", "is_active": True})

    product = Product.objects.create(
        sku="DP-PROD-1",
        name="Single-Post Valve",
        category=cat,
        unit=unit,
        cost_price=Decimal("200.00"),
        selling_price=Decimal("350.00"),
        is_active=True,
        created_by=user,
    )
    Stock.objects.create(
        product=product,
        warehouse=wh,
        quantity=Decimal("20.0000"),
        average_cost=Decimal("200.0000"),
    )

    from customer.services import CustomerService
    customer = CustomerService().create_customer(name="DP Customer", code="DPCUST1", phone="0103333333", user=user)

    from supplier.services import SupplierService
    supplier = SupplierService().create_supplier(name="DP Supplier", code="DPSUP1", phone="0104444444", user=user)

    return {
        "user": user,
        "today": today,
        "wh": wh,
        "product": product,
        "customer": customer,
        "supplier": supplier,
    }


@pytest.mark.django_db
def test_purchase_invoice_posts_exactly_one_journal_entry_no_double_inventory_or_supplier(dp_env):
    user = dp_env["user"]
    supplier = dp_env["supplier"]
    product = dp_env["product"]
    wh = dp_env["wh"]

    before_count = JournalEntry.objects.count()
    purchase = PurchaseService.create_purchase(
        data={
            "supplier_id": supplier.id,
            "warehouse_id": wh.id,
            "items": [{"product_id": product.id, "quantity": Decimal("5"), "unit_price": Decimal("200.00")}],
        },
        user=user,
    )
    assert JournalEntry.objects.count() == before_count + 1

    inv_debit = JournalEntryLine.objects.filter(
        journal_entry=purchase.journal_entry, account__code="11310"
    ).aggregate(d=Sum("debit"))["d"]
    sup_credit = JournalEntryLine.objects.filter(
        journal_entry=purchase.journal_entry, account=supplier.financial_account
    ).aggregate(c=Sum("credit"))["c"]

    assert inv_debit == Decimal("1000.00")
    assert sup_credit == Decimal("1000.00")

    mv = StockMovement.objects.get(document_number=purchase.number)
    assert mv.journal_entry_id == purchase.journal_entry_id


@pytest.mark.django_db
def test_sale_invoice_posts_exactly_one_journal_entry_no_double_cogs(dp_env):
    user = dp_env["user"]
    customer = dp_env["customer"]
    product = dp_env["product"]
    wh = dp_env["wh"]

    before_count = JournalEntry.objects.count()
    sale = SaleService.create_sale(
        data={
            "customer_id": customer.id,
            "warehouse_id": wh.id,
            "payment_method": "credit",
            "vat_active": False,
            "tax": Decimal("0.00"),
            "items": [{"product_id": product.id, "quantity": Decimal("3"), "unit_price": Decimal("350.00"), "is_taxable": False, "tax_rate": Decimal("0.00")}],
        },
        user=user,
    )
    assert JournalEntry.objects.count() == before_count + 1

    cogs_debit = JournalEntryLine.objects.filter(
        journal_entry=sale.journal_entry, account__code="51100"
    ).aggregate(d=Sum("debit"))["d"]
    inv_credit = JournalEntryLine.objects.filter(
        journal_entry=sale.journal_entry, account__code="11310"
    ).aggregate(c=Sum("credit"))["c"]

    assert cogs_debit == Decimal("600.00")
    assert inv_credit == Decimal("600.00")

    mv = StockMovement.objects.get(document_number=sale.number)
    assert mv.journal_entry_id == sale.journal_entry_id


@pytest.mark.django_db
def test_grn_posting_creates_single_entry_and_links_movement(dp_env):
    user = dp_env["user"]
    supplier = dp_env["supplier"]
    product = dp_env["product"]
    wh = dp_env["wh"]

    po = PurchaseOrder.objects.create(
        order_number="PO-DP-001",
        supplier=supplier,
        warehouse=wh,
        order_date=dp_env["today"],
        status="APPROVED",
        created_by=user,
    )
    po_item = PurchaseOrderItem.objects.create(
        purchase_order=po,
        product=product,
        ordered_qty=Decimal("4"),
        unit_price=Decimal("200.00"),
        total_price=Decimal("800.00"),
    )
    grn = GoodsReceivedNote.objects.create(
        grn_number="GRN-DP-001",
        purchase_order=po,
        supplier=supplier,
        warehouse=wh,
        status="DRAFT",
    )
    GoodsReceivedNoteItem.objects.create(
        grn=grn,
        po_item=po_item,
        product=product,
        received_qty=Decimal("4"),
        unit_price=Decimal("200.00"),
        total_cost=Decimal("800.00"),
    )

    before_count = JournalEntry.objects.count()
    GRNPostingService.post_grn(grn.id, user=user)
    grn.refresh_from_db()

    assert JournalEntry.objects.count() == before_count + 1
    assert grn.journal_entry.lines.get(account__code="11310").debit == Decimal("800.00")
    assert grn.journal_entry.lines.get(account__code="21210").credit == Decimal("800.00")

    mv = StockMovement.objects.get(reference_number=f"GRN-{grn.id}")
    assert mv.journal_entry_id == grn.journal_entry_id


@pytest.mark.django_db
def test_delivery_note_creates_single_cogs_entry_and_links_movement(dp_env):
    user = dp_env["user"]
    customer = dp_env["customer"]
    product = dp_env["product"]
    wh = dp_env["wh"]

    so = SalesOrder.objects.create(
        order_number="SO-DP-001",
        customer=customer,
        warehouse=wh,
        order_date=dp_env["today"],
        total_amount=Decimal("700.00"),
        status="CONFIRMED",
        created_by=user,
    )
    so_item = SalesOrderItem.objects.create(
        sales_order=so,
        product=product,
        ordered_qty=Decimal("2"),
        unit_price=Decimal("350.00"),
        line_total=Decimal("700.00"),
    )

    before_count = JournalEntry.objects.count()
    dn = SalesService.deliver_goods(
        so_id=so.id,
        delivery_date=dp_env["today"],
        items_data=[{"so_item_id": so_item.id, "delivered_qty": Decimal("2")}],
        user=user,
    )
    assert JournalEntry.objects.count() == before_count + 1
    assert dn.journal_entry.lines.get(account__code="51100").debit == Decimal("400.00")
    assert dn.journal_entry.lines.get(account__code="11310").credit == Decimal("400.00")

    mv = StockMovement.objects.get(reference_number=f"DN-{dn.id}")
    assert mv.journal_entry_id == dn.journal_entry_id


@pytest.mark.django_db
def test_standalone_manual_movement_still_creates_own_journal_entry(dp_env):
    user = dp_env["user"]
    product = dp_env["product"]
    wh = dp_env["wh"]

    before_count = JournalEntry.objects.count()
    mv = MovementService().process_movement(
        product_id=product.id,
        quantity_change=Decimal("5"),
        movement_type="adjustment",
        source_reference="MANUAL-ADJ-001",
        idempotency_key="MANUAL-ADJ-001",
        user=user,
        unit_cost=Decimal("200.00"),
        warehouse_id=wh.id,
        notes="Manual stock adjustment",
    )
    assert JournalEntry.objects.count() == before_count + 1
    assert mv.journal_entry is not None
