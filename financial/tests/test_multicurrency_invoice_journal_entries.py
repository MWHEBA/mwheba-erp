import pytest
from decimal import Decimal
from django.db.models import Sum
from django.utils import timezone
from django.contrib.auth import get_user_model

from customer.models import Customer, CustomerTransaction
from supplier.models import Supplier
from product.models import Product, Category, Warehouse, Unit, Stock, StockMovement, SerialNumber
from financial.models import (
    ChartOfAccounts,
    AccountType,
    AccountingPeriod,
    Currency,
    ExchangeRate,
    JournalEntry,
    JournalEntryLine,
)
from sale.models import Sale, SaleItem, SaleReturn, SaleReturnItem
from sale.services.sale_service import SaleService
from sale.services.sales_reversal_service import SalesReversalService
from sale.services.credit_note_decision import CreditNoteAccountingCommand
from purchase.models import (
    Purchase,
    PurchaseItem,
    PurchaseOrder,
    PurchaseOrderItem,
    GoodsReceivedNote,
    GoodsReceivedNoteItem,
)
from purchase.services.purchase_service import PurchaseService
from purchase.services.grn_posting_service import GRNPostingService
from purchase.services.procurement_service import ProcurementService
from financial.services.accounting_integration_service import AccountingIntegrationService
from governance.services.accounting_gateway import create_credit_note_posting

User = get_user_model()


@pytest.fixture
def mc_env(db):
    user = User.objects.create_superuser(username="mc_admin", email="mc@test.com", password="password")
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
    if not egp.is_functional:
        egp.is_functional = True
        egp.save(update_fields=["is_functional"])
    usd, _ = Currency.objects.get_or_create(code="USD", defaults={"name": "دولار أمريكي", "symbol": "$", "is_functional": False, "is_active": True})
    usd_rate = Decimal("52.380358")
    ExchangeRate.objects.get_or_create(
        from_currency=usd,
        to_currency=egp,
        effective_date=today,
        defaults={"rate": usd_rate},
    )

    cash_acc, _ = ChartOfAccounts.objects.get_or_create(code="11110", defaults={"name": "الخزينة الرئيسية", "account_type": cash_type, "is_active": True, "is_cash_account": True})
    ChartOfAccounts.objects.get_or_create(code="11210", defaults={"name": "العملاء", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="21110", defaults={"name": "الموردون", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="11310", defaults={"name": "المخزون", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="21210", defaults={"name": "وسيط بضاعة GRNI", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="41100", defaults={"name": "إيرادات المبيعات", "account_type": rev_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="51100", defaults={"name": "تكلفة البضاعة", "account_type": exp_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="11510", defaults={"name": "ضريبة القيمة المضافة مدخلات", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="21310", defaults={"name": "ضريبة القيمة المضافة مخرجات", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="11520", defaults={"name": "ضريبة أ.ت.ص مدينة", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="21810", defaults={"name": "ضريبة خصم المنبع", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="21330", defaults={"name": "ضريبة الخصم والتحصيل", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="22010", defaults={"name": "ضريبة مخرجات إشعارات", "account_type": liab_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="11010", defaults={"name": "ذمم عملاء إشعارات", "account_type": asset_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="50120_PPV", defaults={"name": "فروق أسعار شراء PPV", "account_type": exp_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="54300", defaults={"name": "خسائر فروق عملة", "account_type": exp_type, "is_active": True})
    ChartOfAccounts.objects.get_or_create(code="43100", defaults={"name": "أرباح فروق عملة", "account_type": rev_type, "is_active": True})

    cat, _ = Category.objects.get_or_create(name="MC Category", defaults={"is_active": True})
    wh, _ = Warehouse.objects.get_or_create(code="MCWH", defaults={"name": "MC Warehouse", "is_active": True})
    unit, _ = Unit.objects.get_or_create(symbol="pcs", defaults={"name": "Piece", "is_active": True})

    product = Product.objects.create(
        sku="MC-PROD-1",
        name="Marine Pump",
        category=cat,
        unit=unit,
        cost_price=Decimal("1000.00"),
        selling_price=Decimal("2000.00"),
        is_active=True,
        created_by=user,
    )
    stock = Stock.objects.create(
        product=product,
        warehouse=wh,
        quantity=Decimal("50.0000"),
        average_cost=Decimal("1000.0000"),
    )

    from customer.services import CustomerService
    customer = CustomerService().create_customer(name="MC USD Customer", code="MCCUST1", phone="0101111111", user=user)

    from supplier.services import SupplierService
    supplier = SupplierService().create_supplier(name="MC USD Supplier", code="MCSUP1", phone="0102222222", user=user)

    return {
        "user": user,
        "today": today,
        "egp": egp,
        "usd": usd,
        "usd_rate": usd_rate,
        "cash_acc": cash_acc,
        "wh": wh,
        "product": product,
        "stock": stock,
        "customer": customer,
        "supplier": supplier,
    }


@pytest.mark.django_db
def test_usd_sale_invoice_converts_commercial_lines_only_keeps_cogs_egp(mc_env):
    user = mc_env["user"]
    usd = mc_env["usd"]
    rate = mc_env["usd_rate"]
    product = mc_env["product"]
    customer = mc_env["customer"]
    wh = mc_env["wh"]

    sale = SaleService.create_sale(
        data={
            "customer_id": customer.id,
            "warehouse_id": wh.id,
            "currency_id": usd.id,
            "payment_method": "credit",
            "vat_active": True,
            "vat_rate": Decimal("14.00"),
            "wht_active": True,
            "wht_rate": Decimal("1.00"),
            "items": [{"product_id": product.id, "quantity": Decimal("2"), "unit_price": Decimal("100.00"), "tax_rate": Decimal("14.00")}],
        },
        user=user,
    )

    je = sale.journal_entry
    assert je is not None
    lines = list(je.lines.select_related("account").all())
    assert sum(l.debit for l in lines) == sum(l.credit for l in lines)

    cust_line = next(l for l in lines if l.account_id == customer.financial_account_id)
    expected_cust_foreign = sale.total - sale.wht_amount
    assert cust_line.debit == (expected_cust_foreign * rate).quantize(Decimal("0.01"))
    assert cust_line.currency == "USD"
    assert cust_line.exchange_rate == rate
    assert cust_line.foreign_debit == expected_cust_foreign

    rev_line = next(l for l in lines if l.account.code == "41100")
    assert rev_line.credit == (Decimal("200.00") * rate).quantize(Decimal("0.01"))
    assert rev_line.currency == "USD"
    assert rev_line.foreign_credit == Decimal("200.00")

    # COGS and Inventory must stay in EGP (2 * 1000.00 = 2000.00), NOT multiplied by rate
    cogs_line = next(l for l in lines if l.account.code == "51100")
    inv_line = next(l for l in lines if l.account.code == "11310")
    assert cogs_line.debit == Decimal("2000.00")
    assert inv_line.credit == Decimal("2000.00")
    assert cogs_line.currency == "EGP"

    # Also verify AccountingIntegrationService.create_sale_journal_entry directly
    sale2 = Sale.objects.create(
        customer=customer,
        warehouse=wh,
        currency=usd,
        exchange_rate=rate,
        date=mc_env["today"],
        subtotal=Decimal("500.00"),
        total=Decimal("500.00"),
        created_by=user,
    )
    SaleItem.objects.create(sale=sale2, product=product, quantity=Decimal("1"), unit_price=Decimal("500.00"), total=Decimal("500.00"))
    je2 = AccountingIntegrationService.create_sale_journal_entry(sale2, user=user)
    c2 = je2.lines.get(account=customer.financial_account)
    assert c2.debit == (Decimal("500.00") * rate).quantize(Decimal("0.01"))
    assert c2.foreign_debit == Decimal("500.00")
    assert c2.currency == "USD"


@pytest.mark.django_db
def test_usd_sale_return_journal_entries(mc_env):
    user = mc_env["user"]
    usd = mc_env["usd"]
    rate = mc_env["usd_rate"]
    product = mc_env["product"]
    customer = mc_env["customer"]
    wh = mc_env["wh"]

    sale = SaleService.create_sale(
        data={
            "customer_id": customer.id,
            "warehouse_id": wh.id,
            "currency_id": usd.id,
            "payment_method": "credit",
            "vat_active": False,
            "tax": Decimal("0.00"),
            "items": [{"product_id": product.id, "quantity": Decimal("2"), "unit_price": Decimal("100.00"), "is_taxable": False, "tax_rate": Decimal("0.00")}],
        },
        user=user,
    )

    ret = SaleReturn.objects.create(sale=sale, warehouse=wh, date=mc_env["today"], subtotal=Decimal("100.00"), total=Decimal("100.00"), created_by=user)
    s_item = sale.items.first()
    SaleReturnItem.objects.create(sale_return=ret, sale_item=s_item, product=product, warehouse=wh, quantity=Decimal("1"), unit_price=Decimal("100.00"), total=Decimal("100.00"))

    je_ret = SaleService._create_return_journal_entry(ret, user=user)
    expected_func = (Decimal("100.00") * rate).quantize(Decimal("0.01"))
    cust_line = je_ret.lines.get(account=customer.financial_account)
    assert cust_line.credit == expected_func
    assert cust_line.foreign_credit == Decimal("100.00")
    assert cust_line.currency == "USD"

    cogs_line = je_ret.lines.get(account__code="51100")
    assert cogs_line.credit == Decimal("1000.00")
    assert cogs_line.currency == "EGP"

    # Also test AccountingIntegrationService.create_return_journal_entry
    ret2 = SaleReturn.objects.create(sale=sale, warehouse=wh, date=mc_env["today"], subtotal=Decimal("100.00"), total=Decimal("100.00"), created_by=user)
    SaleReturnItem.objects.create(sale_return=ret2, sale_item=s_item, product=product, warehouse=wh, quantity=Decimal("1"), unit_price=Decimal("100.00"), total=Decimal("100.00"))
    je_ret2 = AccountingIntegrationService.create_return_journal_entry(ret2, user=user)
    c2 = je_ret2.lines.get(account=customer.financial_account)
    assert c2.credit == expected_func
    assert c2.foreign_credit == Decimal("100.00")


@pytest.mark.django_db
def test_usd_credit_note_legacy_adapter_fx_and_subledger_parity(mc_env):
    user = mc_env["user"]
    usd = mc_env["usd"]
    rate = mc_env["usd_rate"]
    customer = mc_env["customer"]

    cmd = CreditNoteAccountingCommand(
        command_id="CMD-CN-001",
        correlation_id="CORR-CN-001",
        document_number="CN-USD-001",
        revenue_account="41100",
        vat_account="22010",
        customer_account=customer.financial_account.code,
        amount=Decimal("100.00"),
        tax_amount=Decimal("14.00"),
        currency="USD",
        exchange_rate=rate,
        posting_date=mc_env["today"],
        user=user,
    )
    je = create_credit_note_posting(cmd)
    lines = list(je.lines.select_related("account").all())
    assert sum(l.debit for l in lines) == sum(l.credit for l in lines)

    ar_line = je.lines.get(account=customer.financial_account)
    expected_total_func = (Decimal("114.00") * rate).quantize(Decimal("0.01"))
    assert ar_line.credit == expected_total_func
    assert ar_line.currency == "USD"
    assert ar_line.exchange_rate == rate
    assert ar_line.foreign_credit == Decimal("114.00")

    # Verify SalesReversalService.post_credit_note subledger functional amount parity
    sale = Sale.objects.create(customer=customer, warehouse=mc_env["wh"], currency=usd, exchange_rate=rate, date=mc_env["today"], subtotal=Decimal("100.00"), tax=Decimal("14.00"), total=Decimal("114.00"), created_by=user)
    cn = SalesReversalService.create_credit_note_for_sale(
        sale_id=sale.id,
        amount=Decimal("114.00"),
        reason="FX Parity Check",
        user=user,
    )
    cn.currency = "USD"
    cn.exchange_rate = rate
    cn.subtotal_amount = Decimal("100.00")
    cn.tax_amount = Decimal("14.00")
    cn.save(update_fields=["currency", "exchange_rate", "subtotal_amount", "tax_amount"])
    SalesReversalService.post_credit_note(cn.id, user=user)
    cn.refresh_from_db()
    txn = CustomerTransaction.objects.get(transaction_number=cn.credit_note_number)
    assert txn.functional_amount == expected_total_func


@pytest.mark.django_db
def test_usd_purchase_wht_stock_precision_and_payment_zero_balance(mc_env):
    user = mc_env["user"]
    usd = mc_env["usd"]
    rate = mc_env["usd_rate"]
    supplier = mc_env["supplier"]
    wh = mc_env["wh"]
    cat, _ = Category.objects.get_or_create(name="Fresh Cat", defaults={"is_active": True})
    unit = Unit.objects.first()
    fresh_prod = Product.objects.create(
        sku="MC-FRESH-1",
        name="Precision Bearing",
        category=cat,
        unit=unit,
        cost_price=Decimal("0.00"),
        selling_price=Decimal("20.00"),
        is_active=True,
        created_by=user,
    )

    # 1. Precision test: 100 x 10.00 USD @ 52.380358 => 52,380.36 (zero drift)
    p_prec = PurchaseService.create_purchase(
        data={
            "supplier_id": supplier.id,
            "warehouse_id": wh.id,
            "currency_id": usd.id,
            "exchange_rate": rate,
            "items": [{"product_id": fresh_prod.id, "quantity": Decimal("100"), "unit_price": Decimal("10.00")}],
        },
        user=user,
    )
    sm = StockMovement.objects.filter(document_number=p_prec.number).first()
    assert sm.unit_cost == Decimal("523.8036")
    assert sm.total_cost == Decimal("52380.36")
    st = Stock.objects.get(product=fresh_prod, warehouse=wh)
    assert st.average_cost == Decimal("523.8036")

    # 2. Purchase with VAT + WHT auto-calculation & full payment settlement => 0.00 net supplier balance
    p_wht = PurchaseService.create_purchase(
        data={
            "supplier_id": supplier.id,
            "warehouse_id": wh.id,
            "currency_id": usd.id,
            "exchange_rate": rate,
            "vat_active": True,
            "tax": Decimal("140.00"),
            "wht_active": True,
            "wht_rate": Decimal("1.00"),
            "items": [{"product_id": fresh_prod.id, "quantity": Decimal("1"), "unit_price": Decimal("1000.00")}],
        },
        user=user,
    )
    # subtotal=1000, tax=140, wht=10 => total=1130.00 USD
    assert p_wht.wht_amount == Decimal("10.00")
    assert p_wht.total == Decimal("1130.00")
    assert p_wht.total_functional == (Decimal("1130.00") * rate).quantize(Decimal("0.01"))

    je_pur = p_wht.journal_entry
    assert je_pur.lines.aggregate(d=Sum("debit"))["d"] == je_pur.lines.aggregate(c=Sum("credit"))["c"]
    sup_credit_line = je_pur.lines.get(account=supplier.financial_account)
    expected_sup_func = (Decimal("1000.00") * rate).quantize(Decimal("0.01")) + (Decimal("140.00") * rate).quantize(Decimal("0.01")) - (Decimal("10.00") * rate).quantize(Decimal("0.01"))
    assert sup_credit_line.credit == expected_sup_func
    assert sup_credit_line.foreign_credit == Decimal("1130.00")

    # Settle in full from EGP cash account at same rate -> net supplier balance == 0.00
    payment = PurchaseService.process_payment(
        purchase=p_wht,
        payment_data={
            "amount": Decimal("1130.00"),
            "payment_method": mc_env["cash_acc"].code,
            "payment_exchange_rate": rate,
            "payment_date": mc_env["today"],
        },
        user=user,
        auto_post=True,
    )
    assert payment.status == "posted"
    sup_agg = JournalEntryLine.objects.filter(
        account=supplier.financial_account,
        journal_entry_id__in=[je_pur.id, payment.financial_transaction_id],
    ).aggregate(d=Sum("debit"), c=Sum("credit"))
    assert abs((sup_agg["d"] or Decimal("0.00")) - (sup_agg["c"] or Decimal("0.00"))) <= Decimal("0.01")


@pytest.mark.django_db
def test_usd_adjustments_and_reversal_preserve_fx(mc_env):
    user = mc_env["user"]
    usd = mc_env["usd"]
    rate = mc_env["usd_rate"]
    customer = mc_env["customer"]
    supplier = mc_env["supplier"]
    product = mc_env["product"]

    sale = Sale.objects.create(customer=customer, warehouse=mc_env["wh"], currency=usd, exchange_rate=rate, date=mc_env["today"], subtotal=Decimal("200.00"), total=Decimal("200.00"), created_by=user)
    SaleItem.objects.create(sale=sale, product=product, quantity=Decimal("1"), unit_price=Decimal("200.00"), total=Decimal("200.00"))
    adj_sale = AccountingIntegrationService.create_sale_adjustment_entry(sale, old_total=Decimal("150.00"), old_cost=Decimal("1000.00"), user=user, reason="Price correction")
    c_adj = adj_sale.lines.get(account=customer.financial_account)
    assert c_adj.debit == (Decimal("50.00") * rate).quantize(Decimal("0.01"))
    assert c_adj.foreign_debit == Decimal("50.00")
    assert c_adj.currency == "USD"

    pur = Purchase.objects.create(supplier=supplier, warehouse=mc_env["wh"], currency=usd, exchange_rate=rate, date=mc_env["today"], subtotal=Decimal("300.00"), total=Decimal("300.00"), created_by=user)
    PurchaseItem.objects.create(purchase=pur, product=product, quantity=Decimal("1"), unit_price=Decimal("300.00"), total=Decimal("300.00"))
    adj_pur = AccountingIntegrationService.create_purchase_adjustment_entry(pur, old_total=Decimal("200.00"), user=user, reason="Qty increase")
    s_adj = adj_pur.lines.get(account=supplier.financial_account)
    assert s_adj.credit == (Decimal("100.00") * rate).quantize(Decimal("0.01"))
    assert s_adj.foreign_credit == Decimal("100.00")
    assert s_adj.currency == "USD"

    # Reversal entry preserves currency, exchange_rate, and flips foreign_debit/credit
    rev_entry = AccountingIntegrationService.create_reversal_entry(
        original_entry=adj_pur,
        refund_amount=s_adj.credit,
        reason="Reverse adjustment",
        user=user,
    )
    rev_sup = rev_entry.lines.get(account=supplier.financial_account)
    assert rev_sup.debit == s_adj.credit
    assert rev_sup.foreign_debit == Decimal("100.00")
    assert rev_sup.currency == "USD"
    assert rev_sup.exchange_rate == rate


@pytest.mark.django_db
def test_usd_grn_and_supplier_bill_rate_change_realized_fx(mc_env):
    user = mc_env["user"]
    usd = mc_env["usd"]
    supplier = mc_env["supplier"]
    product = mc_env["product"]
    wh = mc_env["wh"]

    po = PurchaseOrder.objects.create(
        order_number="PO-FX-001",
        supplier=supplier,
        warehouse=wh,
        currency=usd,
        exchange_rate=Decimal("50.000000"),
        order_date=mc_env["today"],
        status="APPROVED",
        created_by=user,
    )
    po_item = PurchaseOrderItem.objects.create(purchase_order=po, product=product, ordered_qty=Decimal("10"), unit_price=Decimal("100.00"), total_price=Decimal("1000.00"))

    grn = GoodsReceivedNote.objects.create(
        grn_number="GRN-FX-001",
        purchase_order=po,
        supplier=supplier,
        warehouse=wh,
        currency="USD",
        exchange_rate=Decimal("50.000000"),
        status="DRAFT",
    )
    grn_item = GoodsReceivedNoteItem.objects.create(grn=grn, po_item=po_item, product=product, received_qty=Decimal("10"), unit_price=Decimal("100.00"), total_cost=Decimal("1000.00"))

    GRNPostingService.post_grn(grn.id, user=user)
    grn.refresh_from_db()
    grni_credit = grn.journal_entry.lines.get(account__code="21210").credit
    assert grni_credit == Decimal("50000.00")

    # Supplier Bill arrives at rate 52.000000 -> GRNI clears at 50,000, AP = 52,000, FX Loss = 2,000
    bill = ProcurementService.create_supplier_bill(
        supplier=supplier,
        supplier_bill_number="SB-FX-001",
        bill_date=mc_env["today"],
        due_date=mc_env["today"],
        items_data=[{"grn_item_id": grn_item.id, "billed_qty": Decimal("10"), "unit_price": Decimal("100.00")}],
        user=user,
        currency="USD",
        exchange_rate=Decimal("52.000000"),
    )
    bill_lines = list(bill.journal_entry.lines.select_related("account").all())
    assert sum(l.debit for l in bill_lines) == sum(l.credit for l in bill_lines)

    grni_debit = bill.journal_entry.lines.get(account__code="21210").debit
    ap_credit = bill.journal_entry.lines.get(account=supplier.financial_account).credit
    fx_loss = bill.journal_entry.lines.get(account__code="54300").debit

    assert grni_debit == Decimal("50000.00")
    assert grni_debit == grni_credit  # Net GRNI == 0.00
    assert ap_credit == Decimal("52000.00")
    assert fx_loss == Decimal("2000.00")


@pytest.mark.django_db
def test_dynamic_functional_currency_not_hardcoded_to_egp(mc_env):
    Currency.objects.filter(code="EGP").update(is_functional=False)
    sar, _ = Currency.objects.get_or_create(code="SAR", defaults={"name": "ريال سعودي", "symbol": "ر.س", "is_functional": True, "is_active": True})
    sar.is_functional = True
    sar.save(update_fields=["is_functional"])

    class DummyDoc:
        currency = sar
        exchange_rate = Decimal("1.000000")

    curr_code, rate, is_foreign = AccountingIntegrationService._get_document_currency_context(DummyDoc())
    assert curr_code == "SAR"
    assert rate == Decimal("1.000000")
    assert is_foreign is False
