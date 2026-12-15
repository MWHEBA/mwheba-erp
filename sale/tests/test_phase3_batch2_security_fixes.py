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
from purchase.models import Purchase, PurchaseItem
from purchase.services.purchase_service import PurchaseService
from sale.models import Quotation, Sale
from sale.services import SaleService
from supplier.models import Supplier, SupplierType

User = get_user_model()


@pytest.mark.django_db
class TestPhase3Batch2SecurityFixes:
    """اختبارات الدفعة الثانية لأمن المبيعات والمشتريات (التسعير، التزامن، IDOR، XSS)."""

    def setup_method(self):
        self.client = Client()
        self.admin = User.objects.create_user(
            username="p3_b2_admin",
            email="p3_b2_admin@test.local",
            password="AdminPass123!",
            is_superuser=True,
            is_staff=True,
        )
        self.sales_rep = User.objects.create_user(
            username="p3_b2_rep",
            email="p3_b2_rep@test.local",
            password="RepPass123!",
        )
        ct_sale = ContentType.objects.get_for_model(Sale)
        self.sales_rep.user_permissions.add(
            Permission.objects.get(content_type=ct_sale, codename="add_sale"),
            Permission.objects.get(content_type=ct_sale, codename="view_sale"),
            Permission.objects.get(content_type=ct_sale, codename="change_sale"),
        )
        # منح صلاحية تعديل السعر للمندوب لاختبار سقف الخصم والائتمان مباشرة
        change_price_perm = Permission.objects.filter(codename="change_unit_price").first()
        if change_price_perm:
            self.sales_rep.user_permissions.add(change_price_perm)

        self.currency, _ = Currency.objects.get_or_create(
            code="EGP",
            defaults={"name": "جنيه مصري", "symbol": "ج.م"},
        )
        self.category = Category.objects.create(name="تصنيف اختبار ب2")
        self.unit = Unit.objects.create(name="قطعة ب2", symbol="قطعة")
        self.warehouse = Warehouse.objects.create(name="مخزن اختبار ب2", code="WH-P3-B2")
        self.product = Product.objects.create(
            name="منتج اختبار ب2",
            sku="SKU-P3-B2-001",
            category=self.category,
            unit=self.unit,
            cost_price=Decimal("50.00"),
            selling_price=Decimal("100.00"),
            is_active=True,
            created_by=self.admin,
        )
        Stock.objects.create(product=self.product, warehouse=self.warehouse, quantity=50)

        self.customer_limited = Customer.objects.create(
            name='<script>alert("xss")</script> عميل',
            code="CUST-P3-B2-LIM",
            phone="01000000222",
            credit_limit=Decimal("500.00"),
            created_by=self.admin,
        )
        self.customer_unlimited = Customer.objects.create(
            name="عميل بدون حد",
            code="CUST-P3-B2-UNL",
            phone="01000000223",
            credit_limit=Decimal("0.00"),
            created_by=self.admin,
        )

        acc_type, _ = AccountType.objects.get_or_create(
            code="CASH_P3_B2",
            defaults={"name": "نقدية ب2", "category": "asset", "nature": "debit"},
        )
        self.cash_acc = ChartOfAccounts.objects.create(
            code="101992",
            name="خزينة ب2",
            account_type=acc_type,
            is_cash_account=True,
            is_leaf=True,
            is_active=True,
        )

    def test_discount_cap_and_credit_limit_enforced_in_create_sale(self):
        """التحقق من إنفاذ سقف خصم المندوب (5%) وسقف الائتمان وعدم كسر credit_limit=0."""
        # 1. خصم ثابت يتجاوز 5% (مثلاً 20 من 100 = 20%) يجب أن يُرفض
        with pytest.raises(ValidationError):
            SaleService.create_sale(
                data={
                    "date": date(2026, 12, 5),
                    "customer_id": self.customer_unlimited.id,
                    "warehouse_id": self.warehouse.id,
                    "payment_method": "credit",
                    "discount": Decimal("20.00"),
                    "discount_type": "fixed",
                    "items": [{
                        "product_id": self.product.id,
                        "quantity": 1,
                        "unit_price": Decimal("100.00"),
                        "discount": Decimal("0.00"),
                    }],
                },
                user=self.sales_rep,
            )

        # 2. تقسيم الخصم على البند (10 من 100 = 10%) يجب أن يُرفض أيضاً
        with pytest.raises(ValidationError):
            SaleService.create_sale(
                data={
                    "date": date(2026, 12, 5),
                    "customer_id": self.customer_unlimited.id,
                    "warehouse_id": self.warehouse.id,
                    "payment_method": "credit",
                    "discount": Decimal("0.00"),
                    "discount_type": "fixed",
                    "items": [{
                        "product_id": self.product.id,
                        "quantity": 1,
                        "unit_price": Decimal("100.00"),
                        "discount": Decimal("10.00"),
                    }],
                },
                user=self.sales_rep,
            )

        # 3. تجاوز سقف ائتمان العميل (500) بفاتورة 600 يجب أن يُرفض
        with pytest.raises(ValidationError):
            SaleService.create_sale(
                data={
                    "date": date(2026, 12, 5),
                    "customer_id": self.customer_limited.id,
                    "warehouse_id": self.warehouse.id,
                    "payment_method": "credit",
                    "discount": Decimal("0.00"),
                    "discount_type": "fixed",
                    "items": [{
                        "product_id": self.product.id,
                        "quantity": 6,
                        "unit_price": Decimal("100.00"),
                        "discount": Decimal("0.00"),
                    }],
                },
                user=self.sales_rep,
            )

    def test_purchase_process_payment_blocks_overpayment_and_zero(self):
        """منع سداد مبلغ <= 0 أو أكبر من المستحق في PurchaseService.process_payment."""
        sup_type, _ = SupplierType.objects.get_or_create(name="مورد عام ب2")
        supplier = Supplier.objects.create(
            name="مورد ب2",
            code="SUP-P3-B2",
            phone="01100000222",
            primary_type=sup_type,
            created_by=self.admin,
        )
        purchase = Purchase.objects.create(
            number="PUR-P3-B2-001",
            date=date(2026, 12, 5),
            supplier=supplier,
            warehouse=self.warehouse,
            subtotal=Decimal("200.00"),
            total=Decimal("200.00"),
            payment_method="credit",
            status="confirmed",
            created_by=self.admin,
        )
        PurchaseItem.objects.create(
            purchase=purchase,
            product=self.product,
            quantity=4,
            unit_price=Decimal("50.00"),
            total=Decimal("200.00"),
        )

        with pytest.raises(ValidationError):
            PurchaseService.process_payment(
                purchase=purchase,
                payment_data={"amount": Decimal("0.00"), "payment_method": str(self.cash_acc.id)},
                user=self.admin,
            )

        with pytest.raises(ValidationError):
            PurchaseService.process_payment(
                purchase=purchase,
                payment_data={"amount": Decimal("250.00"), "payment_method": str(self.cash_acc.id)},
                user=self.admin,
            )

    def test_allocate_prepaid_balance_and_quotation_permissions_and_xss_escape(self):
        """التحقق من POST + scoping في allocate_prepaid_balance وصلاحيات quotation و XSS escape."""
        sale_other = Sale.objects.create(
            number="INV-P3-B2-OTHER",
            date=date(2026, 12, 5),
            customer=self.customer_limited,
            warehouse=self.warehouse,
            subtotal=Decimal("100.00"),
            total=Decimal("100.00"),
            payment_method="credit",
            status="confirmed",
            created_by=self.admin,
        )
        self.client.force_login(self.sales_rep)
        res_get = self.client.get(reverse("sale:sale_allocate_prepaid", kwargs={"pk": sale_other.pk}))
        assert res_get.status_code == 405

        res_idor = self.client.post(reverse("sale:sale_allocate_prepaid", kwargs={"pk": sale_other.pk}))
        assert res_idor.status_code == 404

        # التحقق من هروب XSS في page_subtitle عند عرض تفاصيل الفاتورة للمشرف
        self.client.force_login(self.admin)
        res_detail = self.client.get(reverse("sale:sale_detail", kwargs={"pk": sale_other.pk}))
        assert res_detail.status_code == 200
        html = res_detail.content.decode("utf-8")
        assert '<script>alert("xss")</script>' not in html
        assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html

        # التحقق من اشتراط sale.view_quotation في quotation_print و quotation_email_pdf
        quotation = Quotation.objects.create(
            number="QUO-P3-B2-001",
            date=date(2026, 12, 5),
            valid_until=date(2026, 12, 30),
            customer=self.customer_unlimited,
            warehouse=self.warehouse,
            subtotal=Decimal("100.00"),
            total=Decimal("100.00"),
            created_by=self.sales_rep,
        )
        self.client.force_login(self.sales_rep)
        res_q_print = self.client.get(reverse("sale:quotation_print", kwargs={"pk": quotation.pk}))
        assert res_q_print.status_code in (302, 403)
        res_q_email = self.client.get(reverse("sale:quotation_email_pdf", kwargs={"pk": quotation.pk}))
        assert res_q_email.status_code in (302, 403)
