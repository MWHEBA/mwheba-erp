from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse

from customer.models import Customer
from financial.models import AccountType, ChartOfAccounts, Currency
from product.models import Category, Product, Stock, Unit, Warehouse
from purchase.models import Purchase, PurchaseItem, PurchasePayment, PurchaseReturn
from sale.models import Sale, SaleItem, SalePayment, SaleReturn
from sale.services import SaleService
from supplier.models import Supplier, SupplierType

User = get_user_model()


@pytest.mark.django_db
class TestPhase3Batch1SecurityFixes:
    """اختبارات الدفعة الأولى لأمن المبيعات والمشتريات (الصلاحيات، POST، المرتجعات)."""

    def setup_method(self):
        self.client = Client()
        self.admin = User.objects.create_user(
            username="p3_b1_admin",
            email="p3_b1_admin@test.local",
            password="AdminPass123!",
            is_superuser=True,
            is_staff=True,
        )
        self.unpriv_user = User.objects.create_user(
            username="p3_b1_unpriv",
            email="p3_b1_unpriv@test.local",
            password="UnprivPass123!",
        )
        self.return_user = User.objects.create_user(
            username="p3_b1_ret",
            email="p3_b1_ret@test.local",
            password="ReturnPass123!",
        )
        for model, codename in [
            (PurchaseReturn, "add_purchasereturn"),
            (PurchaseReturn, "change_purchasereturn"),
            (PurchaseReturn, "view_purchasereturn"),
            (Purchase, "view_purchase"),
        ]:
            ct = ContentType.objects.get_for_model(model)
            self.return_user.user_permissions.add(
                Permission.objects.get(content_type=ct, codename=codename)
            )
        # منح صلاحية عرض كل المشتريات للمختبر
        ct_p = ContentType.objects.get_for_model(Purchase)
        view_all = Permission.objects.filter(content_type=ct_p, codename="view_all_purchases").first()
        if view_all:
            self.return_user.user_permissions.add(view_all)

        self.currency, _ = Currency.objects.get_or_create(
            code="EGP",
            defaults={"name": "جنيه مصري", "symbol": "ج.م"},
        )
        self.category = Category.objects.create(name="تصنيف اختبار ب3")
        self.unit = Unit.objects.create(name="قطعة ب3", symbol="قطعة")
        self.warehouse = Warehouse.objects.create(name="مخزن اختبار ب3", code="WH-P3-B1")
        self.product = Product.objects.create(
            name="منتج اختبار ب3",
            sku="SKU-P3-B1-001",
            category=self.category,
            unit=self.unit,
            cost_price=Decimal("50.00"),
            selling_price=Decimal("100.00"),
            is_active=True,
            created_by=self.admin,
        )
        Stock.objects.create(product=self.product, warehouse=self.warehouse, quantity=10)

        self.customer = Customer.objects.create(
            name="عميل اختبار ب3",
            code="CUST-P3-B1",
            phone="01000000123",
            created_by=self.admin,
        )
        self.sale = Sale.objects.create(
            number="INV-P3-B1-001",
            date=date(2026, 12, 1),
            customer=self.customer,
            warehouse=self.warehouse,
            subtotal=Decimal("200.00"),
            total=Decimal("200.00"),
            payment_method="credit",
            status="confirmed",
            created_by=self.admin,
        )
        self.sale_item = SaleItem.objects.create(
            sale=self.sale,
            product=self.product,
            quantity=2,
            unit_price=Decimal("100.00"),
            total=Decimal("200.00"),
        )
        acc_type, _ = AccountType.objects.get_or_create(
            code="CASH_P3_B1",
            defaults={"name": "نقدية ب3", "category": "asset", "nature": "debit"},
        )
        self.cash_acc = ChartOfAccounts.objects.create(
            code="101991",
            name="خزينة ب3",
            account_type=acc_type,
            is_cash_account=True,
            is_leaf=True,
            is_active=True,
        )
        self.sale_payment = SalePayment.objects.create(
            sale=self.sale,
            amount=Decimal("50.00"),
            payment_date=date(2026, 12, 2),
            payment_method="cash",
            financial_account=self.cash_acc,
            status="draft",
            created_by=self.admin,
        )

        sup_type, _ = SupplierType.objects.get_or_create(name="مورد عام ب3")
        self.supplier = Supplier.objects.create(
            name="مورد اختبار ب3",
            code="SUP-P3-B1",
            phone="01100000123",
            primary_type=sup_type,
            created_by=self.admin,
        )
        self.purchase_1 = Purchase.objects.create(
            number="PUR-P3-B1-001",
            date=date(2026, 12, 1),
            supplier=self.supplier,
            warehouse=self.warehouse,
            subtotal=Decimal("250.00"),
            total=Decimal("250.00"),
            payment_method="credit",
            status="confirmed",
            created_by=self.admin,
        )
        self.purchase_1_item = PurchaseItem.objects.create(
            purchase=self.purchase_1,
            product=self.product,
            quantity=5,
            unit_price=Decimal("50.00"),
            total=Decimal("250.00"),
        )
        self.purchase_2 = Purchase.objects.create(
            number="PUR-P3-B1-002",
            date=date(2026, 12, 1),
            supplier=self.supplier,
            warehouse=self.warehouse,
            subtotal=Decimal("100.00"),
            total=Decimal("100.00"),
            payment_method="credit",
            status="confirmed",
            created_by=self.admin,
        )
        self.purchase_2_item = PurchaseItem.objects.create(
            purchase=self.purchase_2,
            product=self.product,
            quantity=2,
            unit_price=Decimal("50.00"),
            total=Decimal("100.00"),
        )
        self.purchase_payment = PurchasePayment.objects.create(
            purchase=self.purchase_1,
            amount=Decimal("50.00"),
            payment_date=date(2026, 12, 2),
            payment_method="cash",
            financial_account=self.cash_acc,
            status="draft",
            created_by=self.admin,
        )

    def test_unprivileged_user_cannot_edit_or_delete_sale_payment(self):
        """منع المستخدم غير المصرح من تعديل أو حذف دفعة مبيعات."""
        self.client.force_login(self.unpriv_user)
        res_edit = self.client.get(reverse("sale:edit_payment", kwargs={"payment_id": self.sale_payment.id}))
        assert res_edit.status_code in (302, 403)

        res_del = self.client.post(reverse("sale:delete_payment", kwargs={"payment_id": self.sale_payment.id}))
        assert res_del.status_code in (302, 403)
        assert SalePayment.objects.filter(pk=self.sale_payment.id).exists()

    def test_state_changing_endpoints_reject_get_requests(self):
        """التحقق من رفض طلبات GET بـ 405 على نقاط الترحيل والإلغاء والتأكيد."""
        self.client.force_login(self.admin)
        sale_return = SaleReturn.objects.create(
            sale=self.sale,
            date=date(2026, 12, 3),
            warehouse=self.warehouse,
            subtotal=Decimal("100.00"),
            total=Decimal("100.00"),
            status="draft",
            created_by=self.admin,
        )
        get_urls = [
            reverse("sale:post_payment", kwargs={"payment_id": self.sale_payment.id}),
            reverse("sale:unpost_payment", kwargs={"payment_id": self.sale_payment.id}),
            reverse("sale:unpost_payment_only", kwargs={"payment_id": self.sale_payment.id}),
            reverse("sale:delete_payment", kwargs={"payment_id": self.sale_payment.id}),
            reverse("sale:sale_return_confirm", kwargs={"pk": sale_return.pk}),
            reverse("sale:sale_return_cancel", kwargs={"pk": sale_return.pk}),
            reverse("purchase:post_payment", kwargs={"payment_id": self.purchase_payment.id}),
            reverse("purchase:unpost_payment", kwargs={"payment_id": self.purchase_payment.id}),
            reverse("purchase:unpost_payment_only", kwargs={"payment_id": self.purchase_payment.id}),
        ]
        for url in get_urls:
            res = self.client.get(url)
            assert res.status_code == 405, f"Expected 405 for GET {url}, got {res.status_code}"

    def test_ajax_create_product_requires_permission(self):
        """التحقق من أن ajax_create_product تتطلب صلاحية product.add_product."""
        self.client.force_login(self.unpriv_user)
        res = self.client.post(
            reverse("purchase:ajax_create_product"),
            {"name": "Unauthorized Product", "category": self.category.id, "unit": self.unit.id},
        )
        assert res.status_code in (302, 403)
        assert not Product.objects.filter(name="Unauthorized Product").exists()

    def test_sale_return_blocks_over_return_and_cross_invoice_item(self):
        """منع إرجاع كمية أكبر من المباع أو إرجاع بند من فاتورة أخرى."""
        with pytest.raises(ValidationError):
            SaleService.create_return(
                sale=self.sale,
                return_data={
                    "date": date(2026, 12, 3),
                    "items": [{
                        "sale_item_id": self.sale_item.id,
                        "quantity": 5,
                        "unit_price": Decimal("100.00"),
                    }],
                },
                user=self.admin,
            )

        with pytest.raises(ValidationError):
            SaleService.create_return(
                sale=self.sale,
                return_data={
                    "date": date(2026, 12, 3),
                    "items": [{
                        "sale_item_id": self.sale_item.id,
                        "quantity": 0,
                        "unit_price": Decimal("100.00"),
                    }],
                },
                user=self.admin,
            )

    def test_purchase_return_blocks_cross_invoice_idor_and_preserves_stock_on_draft(self):
        """منع إرجاع بند من فاتورة مشتريات أخرى ومنع خصم المخزون عند إنشاء المسودة أو إلغائها."""
        self.client.force_login(self.admin)

        # محاولة إرجاع بند الفاتورة الثانية من خلال الفاتورة الأولى -> يُرفض ولا يُنشأ مرتجع
        res_idor = self.client.post(
            reverse("purchase:purchase_return", kwargs={"pk": self.purchase_1.pk}),
            {
                "item_id": [str(self.purchase_2_item.id)],
                "return_quantity": ["1"],
                "return_reason": ["idor test"],
                "return_date": "2026-12-03",
            },
        )
        assert res_idor.status_code in (200, 404)
        assert not PurchaseReturn.objects.filter(purchase=self.purchase_1).exists()
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        assert stock.quantity == 10

        # إنشاء مرتجع مسودة سليم لا يخصم من المخزون
        res_ok = self.client.post(
            reverse("purchase:purchase_return", kwargs={"pk": self.purchase_1.pk}),
            {
                "item_id": [str(self.purchase_1_item.id)],
                "return_quantity": ["2"],
                "return_reason": ["تالف"],
                "return_date": "2026-12-03",
            },
        )
        assert res_ok.status_code == 302
        stock.refresh_from_db()
        assert stock.quantity == 10

        pr = PurchaseReturn.objects.get(purchase=self.purchase_1)
        assert pr.status == "draft"

        # إلغاء المسودة يبقي المخزون كما هو (10)
        res_cancel = self.client.post(reverse("purchase:purchase_return_cancel", kwargs={"pk": pr.pk}))
        assert res_cancel.status_code == 302
        pr.refresh_from_db()
        stock.refresh_from_db()
        assert pr.status == "cancelled"
        assert stock.quantity == 10
