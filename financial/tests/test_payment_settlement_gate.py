import datetime
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from customer.models import Customer
from financial.models import AccountingPeriod, AccountType, ChartOfAccounts
from financial.models.currency import Currency
from financial.services.exchange_rate_service import ExchangeRateService
from financial.services.payment_edit_service import PaymentEditService
from financial.services.payment_management_service import PaymentManagementService
from product.models import Warehouse
from purchase.models import Purchase, PurchasePayment
from purchase.services.purchase_service import PurchaseService
from sale.models import Sale, SalePayment
from sale.services.sale_service import SaleService
from supplier.models import Supplier

User = get_user_model()


@pytest.mark.django_db
class TestPaymentSettlementGate:
    """
    اختبارات تكامل شاملة لبوابة تسوية المدفوعات الموحدة متعددة العملات:
    - قبول Currency object و str في ExchangeRateService.get_rate
    - Fail-Fast Validation في calculate_payment_settlement و السيناريو 5 بـ treasury_rate
    - PaymentManagementService.prepare_settlement (USD->EGP بدون explicit_rate)
    - Cross-Currency Rate Sanity Guard في الاتجاهين (USD->EGP و EGP->USD)
    - توازن القيد وتثبيت exchange_rate=1.000000 على سطر الخزينة EGP في المبيعات والمشتريات
    - تعديل دفعة دولارية مرحّلة عبر PaymentEditService وحفظ amount وعدم مسحها عبر populate_monetary_fields
    - Atomic Rollback عند تمرير سعر فاسد لدفعة مرحّلة
    - DB CheckConstraints لرفض amount <= 0 و payment_exchange_rate <= 0
    """

    def setup_method(self):
        self.today = timezone.localdate()
        self.user, _ = User.objects.get_or_create(
            username="settlement_gate_admin",
            defaults={"email": "gate@mwheba.com", "is_superuser": True, "is_staff": True},
        )
        if not self.user.is_superuser:
            self.user.is_superuser = True
            self.user.save(update_fields=["is_superuser"])

        AccountingPeriod.objects.get_or_create(
            start_date=datetime.date(self.today.year, 1, 1),
            end_date=datetime.date(self.today.year, 12, 31),
            defaults={"name": f"فترة {self.today.year}", "status": "open"},
        )

        self.egp, _ = Currency.objects.get_or_create(
            code="EGP",
            defaults={"name": "جنيه مصري", "symbol": "ج.م", "is_functional": True, "decimal_places": 2},
        )
        self.usd, _ = Currency.objects.get_or_create(
            code="USD",
            defaults={"name": "دولار أمريكي", "symbol": "$", "is_functional": False, "decimal_places": 2},
        )
        self.eur, _ = Currency.objects.get_or_create(
            code="EUR",
            defaults={"name": "يورو", "symbol": "€", "is_functional": False, "decimal_places": 2},
        )

        ExchangeRateService.set_rate("USD", "EGP", Decimal("50.000000"), date=self.today, user=self.user)
        ExchangeRateService.set_rate("EUR", "EGP", Decimal("55.000000"), date=self.today, user=self.user)

        self.acc_type_asset, _ = AccountType.objects.get_or_create(
            code="ASSET_GATE",
            defaults={"name": "أصول متداولة", "category": "asset", "nature": "debit"},
        )
        self.acc_type_liab, _ = AccountType.objects.get_or_create(
            code="LIAB_GATE",
            defaults={"name": "خصوم متداولة", "category": "liability", "nature": "credit"},
        )

        self.cash_egp, _ = ChartOfAccounts.objects.get_or_create(
            code="10100",
            defaults={
                "name": "الخزينة الرئيسية (EGP)",
                "account_type": self.acc_type_asset,
                "currency": self.egp,
                "is_cash_account": True,
                "is_active": True,
            },
        )
        self.cash_egp.currency = self.egp
        self.cash_egp.is_cash_account = True
        self.cash_egp.is_active = True
        self.cash_egp.save()

        self.ar_account, _ = ChartOfAccounts.objects.get_or_create(
            code="10301",
            defaults={
                "name": "عملاء تجاريون",
                "account_type": self.acc_type_asset,
                "currency": self.egp,
                "is_active": True,
            },
        )
        self.ap_account, _ = ChartOfAccounts.objects.get_or_create(
            code="20101",
            defaults={
                "name": "موردون تجاريون",
                "account_type": self.acc_type_liab,
                "currency": self.egp,
                "is_active": True,
            },
        )

        self.customer = Customer.objects.create(
            name="عميل بوابة التسوية",
            phone="01011112222",
            financial_account=self.ar_account,
        )
        self.supplier = Supplier.objects.create(
            name="مورد بوابة التسوية",
            phone="01033334444",
            financial_account=self.ap_account,
        )
        self.warehouse = Warehouse.objects.create(name="مخزن الاختبار", is_active=True)

        self.sale_usd = Sale.objects.create(
            customer=self.customer,
            warehouse=self.warehouse,
            date=self.today,
            currency=self.usd,
            exchange_rate=Decimal("50.000000"),
            subtotal=Decimal("1000.00"),
            total=Decimal("1000.00"),
            payment_status="unpaid",
            created_by=self.user,
        )
        self.purchase_usd = Purchase.objects.create(
            supplier=self.supplier,
            warehouse=self.warehouse,
            date=self.today,
            currency=self.usd,
            exchange_rate=Decimal("50.000000"),
            subtotal=Decimal("1000.00"),
            total=Decimal("1000.00"),
            payment_status="unpaid",
            created_by=self.user,
        )

    def test_get_rate_accepts_currency_object_and_str(self):
        """التحقق من قبول ExchangeRateService.get_rate لكل من كائن Currency و str"""
        assert ExchangeRateService.get_rate(self.usd, date=self.today) == Decimal("50.000000")
        assert ExchangeRateService.get_rate("USD", date=self.today) == Decimal("50.000000")
        assert ExchangeRateService.get_rate("usd", self.egp, date=self.today) == Decimal("50.000000")

    def test_calculate_payment_settlement_fail_fast_and_eur_usd_treasury_rate(self):
        """رفض السعر الصفري أو الفارغ للعملات الأجنبية ودعم treasury_rate بدقة IAS 21"""
        with pytest.raises(ValidationError):
            ExchangeRateService.calculate_payment_settlement(
                invoice_amount=Decimal("100.00"),
                invoice_currency_code="USD",
                invoice_rate=Decimal("50.000000"),
                payment_currency_code="EGP",
                settlement_rate=Decimal("0.000000"),
            )

        with pytest.raises(ValidationError):
            ExchangeRateService.calculate_payment_settlement(
                invoice_amount=Decimal("100.00"),
                invoice_currency_code="USD",
                invoice_rate=Decimal("50.000000"),
                payment_currency_code="EGP",
                settlement_rate=None,
            )

        # EUR -> USD بسعر تسوية لليورو 56.00 (الدفتر 55.00) وسعر خزينة دولار 50.00
        res = ExchangeRateService.calculate_payment_settlement(
            invoice_amount=Decimal("100.00"),
            invoice_currency_code="EUR",
            invoice_rate=Decimal("55.000000"),
            payment_currency_code="USD",
            settlement_rate=Decimal("56.000000"),
            treasury_rate=Decimal("50.000000"),
        )
        assert res["amount_functional"] == Decimal("5600.00")
        assert res["amount_paid_currency"] == Decimal("112.00")
        assert res["realized_fx_difference"] == Decimal("100.00")

    def test_prepare_settlement_usd_invoice_egp_cash_and_invariants(self):
        """فاتورة USD بقيمة 1000 على خزينة EGP بدون explicit_rate تحسب 50,000 ج.م وترفض 1,000 ج.م"""
        prepared = PaymentManagementService.prepare_settlement(
            invoice=self.sale_usd,
            financial_account=self.cash_egp,
            amount=Decimal("1000.00"),
            payment_date=self.today,
        )
        assert prepared["payment_currency_code"] == "EGP"
        assert prepared["payment_exchange_rate"] == Decimal("50.000000")
        assert prepared["amount_paid_currency"] == Decimal("50000.00")
        assert prepared["amount_functional"] == Decimal("50000.00")
        assert prepared["realized_fx_difference"] == Decimal("0.00")

        with pytest.raises(ValidationError):
            PaymentManagementService.prepare_settlement(
                invoice=self.sale_usd,
                financial_account=self.cash_egp,
                amount=Decimal("1000.00"),
                submitted_paid_amt=Decimal("1000.00"),
                payment_date=self.today,
            )

    def test_cross_currency_rate_sanity_guard_both_directions(self):
        """رفض سعر الصرف 1.000000 غير المبرر في كلا الاتجاهين USD->EGP و EGP->USD"""
        with pytest.raises(ValidationError):
            PaymentManagementService.validate_cross_currency_rate_sanity(
                invoice_currency_code="USD",
                payment_currency_code="EGP",
                invoice_rate=Decimal("50.000000"),
                settlement_rate=Decimal("1.000000"),
                payment_date=self.today,
            )

        with pytest.raises(ValidationError):
            PaymentManagementService.validate_cross_currency_rate_sanity(
                invoice_currency_code="EGP",
                payment_currency_code="USD",
                invoice_rate=Decimal("1.000000"),
                settlement_rate=Decimal("1.000000"),
                payment_date=self.today,
            )

    def test_sale_and_purchase_cash_payment_journal_egp_rate_lock(self):
        """ترحيل دفعة مبيعات ومشتريات 1,000 USD على خزينة EGP بقيد متزن 50,000 وتثبيت rate=1.0 على سطر EGP"""
        sale_pmt = SaleService.process_payment(
            self.sale_usd,
            {
                "amount": Decimal("1000.00"),
                "payment_method": self.cash_egp.code,
                "payment_date": self.today,
                "notes": "دفعة مبيعات USD إلى خزينة EGP",
            },
            self.user,
        )
        sale_pmt.refresh_from_db()
        assert sale_pmt.amount_paid_currency == Decimal("50000.00")
        assert sale_pmt.amount_functional == Decimal("50000.00")
        assert sale_pmt.financial_transaction is not None
        sale_lines = sale_pmt.financial_transaction.lines.all()
        assert sum(l.debit for l in sale_lines) == Decimal("50000.00")
        assert sum(l.credit for l in sale_lines) == Decimal("50000.00")
        egp_sale_line = sale_lines.get(account=self.cash_egp)
        assert egp_sale_line.exchange_rate == Decimal("1.000000")
        assert egp_sale_line.foreign_debit == Decimal("0.00")

        purch_pmt = PurchaseService.process_payment(
            self.purchase_usd,
            {
                "amount": Decimal("1000.00"),
                "payment_method": self.cash_egp.code,
                "payment_date": self.today,
                "notes": "دفعة مشتريات USD من خزينة EGP",
            },
            self.user,
            auto_post=True,
        )
        purch_pmt.refresh_from_db()
        assert purch_pmt.amount_paid_currency == Decimal("50000.00")
        assert purch_pmt.amount_functional == Decimal("50000.00")
        assert purch_pmt.financial_transaction is not None
        purch_lines = purch_pmt.financial_transaction.lines.all()
        assert sum(l.debit for l in purch_lines) == Decimal("50000.00")
        assert sum(l.credit for l in purch_lines) == Decimal("50000.00")
        egp_purch_line = purch_lines.get(account=self.cash_egp)
        assert egp_purch_line.exchange_rate == Decimal("1.000000")
        assert egp_purch_line.foreign_credit == Decimal("0.00")

    def test_edit_posted_usd_payment_reposts_via_accounting_gate_and_preserves_amount(self):
        """تعديل دفعة دولارية مرحّلة من 1,000 إلى 800 يعيد الترحيل بـ 40,000 ج.م ولا يمسح المبلغ"""
        sale_pmt = SaleService.process_payment(
            self.sale_usd,
            {
                "amount": Decimal("1000.00"),
                "payment_method": self.cash_egp.code,
                "payment_date": self.today,
            },
            self.user,
        )
        assert sale_pmt.status == "posted"

        result = PaymentEditService.edit_payment(
            payment=sale_pmt,
            payment_type="sale",
            new_data={"amount": Decimal("800.00")},
            user=self.user,
        )
        assert result["success"] is True, result

        sale_pmt.refresh_from_db()
        assert sale_pmt.amount == Decimal("800.00")
        assert sale_pmt.transaction_amount == Decimal("800.00")
        assert sale_pmt.amount_paid_currency == Decimal("40000.00")
        assert sale_pmt.amount_functional == Decimal("40000.00")
        assert sale_pmt.status == "posted"
        assert sale_pmt.financial_transaction is not None
        lines = sale_pmt.financial_transaction.lines.all()
        assert sum(l.debit for l in lines) == Decimal("40000.00")
        assert sum(l.credit for l in lines) == Decimal("40000.00")

    def test_edit_posted_payment_atomic_rollback_on_invalid_rate(self):
        """عند فشل prepare_settlement أثناء تعديل دفعة مرحّلة يجب بقاء الدفعة posted مع قيدها الأصلي"""
        sale_pmt = SaleService.process_payment(
            self.sale_usd,
            {
                "amount": Decimal("1000.00"),
                "payment_method": self.cash_egp.code,
                "payment_date": self.today,
            },
            self.user,
        )
        original_je_id = sale_pmt.financial_transaction_id
        assert sale_pmt.status == "posted"
        assert original_je_id is not None

        result = PaymentEditService.edit_payment(
            payment=sale_pmt,
            payment_type="sale",
            new_data={"payment_exchange_rate": Decimal("1.000000")},
            user=self.user,
        )
        assert result["success"] is False

        sale_pmt.refresh_from_db()
        assert sale_pmt.status == "posted"
        assert sale_pmt.financial_transaction_id == original_je_id
        assert sale_pmt.payment_exchange_rate == Decimal("50.000000")

    def test_unpost_edit_repost_via_post_payment_flow_no_idempotency_error(self):
        """دورة unpost -> edit (draft) -> repost عبر post_payment لا تصطدم بـ IDEMPOTENCY_ERROR"""
        sale_pmt = SaleService.process_payment(
            self.sale_usd,
            {
                "amount": Decimal("1000.00"),
                "payment_method": self.cash_egp.code,
                "payment_date": self.today,
            },
            self.user,
        )
        assert sale_pmt.status == "posted"

        unpost_res = sale_pmt.unpost(user=self.user, reason="اختبار إعادة الترحيل")
        assert unpost_res["success"] is True, unpost_res
        sale_pmt.refresh_from_db()
        assert sale_pmt.status == "draft"
        assert sale_pmt.financial_transaction_id is None

        edit_res = PaymentEditService.edit_payment(
            payment=sale_pmt,
            payment_type="sale",
            new_data={"amount": Decimal("750.00")},
            user=self.user,
        )
        assert edit_res["success"] is True, edit_res
        sale_pmt.refresh_from_db()
        assert sale_pmt.amount == Decimal("750.00")
        assert sale_pmt.amount_paid_currency == Decimal("37500.00")

        new_je = SaleService._create_payment_journal_entry(sale_pmt, self.user)
        assert new_je is not None
        lines = new_je.lines.all()
        assert sum(l.debit for l in lines) == Decimal("37500.00")
        assert sum(l.credit for l in lines) == Decimal("37500.00")

    def test_db_check_constraints_reject_non_positive_amount_and_rate(self):
        """التحقق من رفض DB CheckConstraint لأي amount <= 0 أو payment_exchange_rate <= 0"""
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                SalePayment.objects.create(
                    sale=self.sale_usd,
                    amount=Decimal("0.00"),
                    payment_date=self.today,
                    payment_method=self.cash_egp.code,
                    financial_account=self.cash_egp,
                    payment_currency=self.egp,
                    payment_exchange_rate=Decimal("50.000000"),
                    created_by=self.user,
                )

        with pytest.raises(IntegrityError):
            with transaction.atomic():
                SalePayment.objects.create(
                    sale=self.sale_usd,
                    amount=Decimal("100.00"),
                    payment_date=self.today,
                    payment_method=self.cash_egp.code,
                    financial_account=self.cash_egp,
                    payment_currency=self.egp,
                    payment_exchange_rate=Decimal("0.000000"),
                    created_by=self.user,
                )

        with pytest.raises(IntegrityError):
            with transaction.atomic():
                PurchasePayment.objects.create(
                    purchase=self.purchase_usd,
                    amount=Decimal("0.00"),
                    payment_date=self.today,
                    payment_method=self.cash_egp.code,
                    financial_account=self.cash_egp,
                    payment_currency=self.egp,
                    payment_exchange_rate=Decimal("50.000000"),
                    created_by=self.user,
                )

        with pytest.raises(IntegrityError):
            with transaction.atomic():
                PurchasePayment.objects.create(
                    purchase=self.purchase_usd,
                    amount=Decimal("100.00"),
                    payment_date=self.today,
                    payment_method=self.cash_egp.code,
                    financial_account=self.cash_egp,
                    payment_currency=self.egp,
                    payment_exchange_rate=Decimal("0.000000"),
                    created_by=self.user,
                )
