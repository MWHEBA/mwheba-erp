from django.db import models
from django.utils.translation import gettext_lazy as _
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from decimal import Decimal
from financial.mixins import PaymentAuditMixin, MonetaryTransactionMixin


class SalePayment(MonetaryTransactionMixin, PaymentAuditMixin, models.Model):
    """
    نموذج مدفوعات الفواتير
    """

    PAYMENT_METHODS = (
        ("cash", _("نقدي")),
        ("bank_transfer", _("تحويل بنكي")),
        ("check", _("شيك")),
        ("prepaid_balance", _("رصيد مسبق")),
        ("credit_note", _("إشعار دائن")),
    )

    sale = models.ForeignKey(
        "sale.Sale",
        on_delete=models.PROTECT,
        verbose_name=_("الفاتورة"),
        related_name="payments",
    )
    amount = models.DecimalField(_("المبلغ"), max_digits=12, decimal_places=2)
    payment_date = models.DateField(_("تاريخ الدفع"))
    payment_method = models.CharField(
        _("طريقة الدفع"), 
        max_length=50,  # زودنا الطول عشان يستوعب account codes
        help_text=_("طريقة الدفع أو كود الحساب المالي")
    )
    reference_number = models.CharField(
        _("رقم المرجع"), max_length=50, blank=True, null=True
    )
    notes = models.TextField(_("ملاحظات"), blank=True, null=True)
    created_at = models.DateTimeField(_("تاريخ الإنشاء"), auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        verbose_name=_("أنشئ بواسطة"),
        related_name="sale_payments_created",
    )
    # الحساب المالي المستخدم للدفع (خزينة أو بنك)
    financial_account = models.ForeignKey(
        "financial.ChartOfAccounts",
        on_delete=models.PROTECT,
        verbose_name=_("الحساب المالي"),
        help_text=_("الخزينة أو البنك المستخدم للدفع"),
        null=True,
        blank=True,
    )

    # حقول السداد متعدد العملات وحوكمة فروق الصرف
    payment_currency = models.ForeignKey(
        "financial.Currency",
        on_delete=models.PROTECT,
        verbose_name=_("عملة السداد / الخزينة"),
        null=True,
        blank=True,
        related_name="sale_payments_as_payment_currency",
    )
    payment_exchange_rate = models.DecimalField(
        _("سعر صرف السداد"),
        max_digits=18,
        decimal_places=6,
        default=Decimal("1.000000"),
        help_text=_("سعر صرف عملة السداد مقابل العملة الأساسية وقت التحصيل"),
    )
    amount_paid_currency = models.DecimalField(
        _("المبلغ المسدد بعملة الخزينة"),
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text=_("المبلغ الفعلي المحصل بعملة الخزينة أو البنك"),
    )
    amount_functional = models.DecimalField(
        _("المعادل بالعملة المحلية (EGP)"),
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text=_("القيمة المعادلة بالجنيه المصري المودعة بالخزينة"),
    )
    amount_settled_invoice_currency = models.DecimalField(
        _("المبلغ المقفول بعملة الفاتورة"),
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text=_("المبلغ المخصوم من أصل الفاتورة بعملة الفاتورة"),
    )
    realized_fx_difference = models.DecimalField(
        _("أرباح / خسائر فروق الصرف المحققة"),
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text=_("صافي أرباح أو خسائر فروق العملة الناتجة عن التحصيل"),
    )

    # مفتاح منع التكرار اللحظي (Backend Idempotency Key)
    idempotency_key = models.CharField(
        _("مفتاح منع التكرار"),
        max_length=100,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text=_("مفتاح فريد لمنع تكرار ترحيل الدفعة"),
    )

    # حقل للإشارة إلى المعاملة المالية المرتبطة
    financial_transaction = models.ForeignKey(
        "financial.JournalEntry",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("المعاملة المالية"),
    )

    # ربط بدفعة العميل المقدمة (العربون)
    customer_payment = models.ForeignKey(
        "customer.CustomerPayment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("دفعة العميل المقدمة"),
        related_name="allocations",
    )

    # حقول نظام أقساط المبيعات ورادار التحصيل
    installment_item = models.ForeignKey(
        'sale.InstallmentItem',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payments',
        verbose_name=_('القسط المجدول المرتبط'),
    )
    batch_id = models.CharField(
        _('معرف حزمة العملية المركبة'),
        max_length=120,
        blank=True,
        null=True,
        db_index=True,
    )
    third_party_payer_name = models.CharField(
        _('اسم الدافع الطرف الثالث / الشركة الشقيقة'),
        max_length=200,
        blank=True,
        null=True,
    )
    third_party_authorization_doc = models.FileField(
        _('صورة خطاب تفويض السداد للطرف الثالث'),
        upload_to='third_party_auth/%Y/%m/',
        blank=True,
        null=True,
    )
    instapay_reference = models.CharField(
        _('الرقم المرجعي لتحويل إنستاباي'),
        max_length=100,
        blank=True,
        null=True,
        db_index=True,
    )

    # حقل للإشارة إلى حركة الخزن المرتبطة (تم إزالة CashMovement)
    # cash_movement = models.ForeignKey('financial.CashMovement', on_delete=models.SET_NULL,
    #                                  null=True, blank=True, verbose_name=_('حركة الخزن'))

    # حالة الربط المالي
    FINANCIAL_STATUS_CHOICES = (
        ("pending", _("معلق")),
        ("synced", _("مربوط")),
        ("failed", _("فشل")),
        ("manual", _("يدوي")),
    )
    financial_status = models.CharField(
        _("حالة الربط المالي"),
        max_length=20,
        choices=FINANCIAL_STATUS_CHOICES,
        default="pending",
    )

    # رسالة خطأ الربط المالي (إن وجدت)
    financial_error = models.TextField(_("خطأ الربط المالي"), blank=True, null=True)

    # حقول الترحيل
    STATUS_CHOICES = (
        ("draft", _("مسودة")),
        ("posted", _("مرحّلة")),
        ("reversed", _("معكوسة")),
    )
    status = models.CharField(
        _("الحالة"),
        max_length=20,
        choices=STATUS_CHOICES,
        default="draft",
        help_text=_("المسودات يمكن تعديلها، المرحّلة لا يمكن تعديلها"),
    )
    posted_at = models.DateTimeField(_("تاريخ الترحيل"), null=True, blank=True)
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        verbose_name=_("رحّلها"),
        related_name="sale_payments_posted",
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = _("دفعة الفاتورة")
        verbose_name_plural = _("دفعات الفواتير")
        ordering = ["-payment_date"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name="sale_payment_amount_gt_zero",
            ),
            models.CheckConstraint(
                condition=models.Q(payment_exchange_rate__gt=0),
                name="sale_payment_exchange_rate_gt_zero",
            ),
        ]

    def __str__(self):
        return f"{self.sale} - {self.amount} - {self.payment_date}"

    def get_payment_method_display(self):
        """عرض طريقة الدفع بشكل مناسب"""
        # القيم القديمة
        payment_method_map = {
            'cash': _("نقدي"),
            'bank_transfer': _("تحويل بنكي"),
            'check': _("شيك"),
            'credit': _("آجل"),
            'credit_with_downpayment': _("آجل مع دفعة مقدمة"),
            'credit_card': _("بطاقة ائتمان"),
            'debit_card': _("بطاقة خصم"),
        }

        if self.payment_method in payment_method_map:
            return payment_method_map[self.payment_method]

        # محاولة جلب اسم الحساب من account code
        if self.financial_account:
            return self.financial_account.name

        # محاولة جلب الحساب من الكود
        try:
            from financial.models import ChartOfAccounts
            account = ChartOfAccounts.objects.filter(code=self.payment_method).first()
            if account:
                return account.name
        except:
            pass

        # إرجاع القيمة كما هي
        return self.payment_method or _("غير محدد")


    SOURCE_TYPE_CHOICES = (
        ("CASH", _("نقدي")),
        ("BANK", _("تحويل بنكي")),
        ("CHEQUE", _("ورقة قبض / شيك")),
        ("PREPAID_BALANCE", _("خصم من الرصيد المسبق / دفعة مقدمة")),
        ("CREDIT_NOTE", _("تسوية إشعار دائن")),
    )
    source_type = models.CharField(
        _("نوع مصدر الدفعة"),
        max_length=30,
        choices=SOURCE_TYPE_CHOICES,
        default="CASH",
        help_text=_("التصنيف الشفاف لمصدر الدفعة المدفوعة"),
    )

    def clean(self):
        """التحقق من صحة البيانات"""
        super().clean()

        # التحقق من أن الحساب المالي نقدي أو بنكي (إلا لو كانت الدفعة مخصومة من رصيد مسبق أو شيك)
        if self.financial_account and not (self.source_type in ["PREPAID_BALANCE", "CHEQUE"] or self.customer_payment_id or self.payment_method == "check"):
            if not (
                self.financial_account.is_cash_account
                or self.financial_account.is_bank_account
            ):
                raise ValidationError(
                    {"financial_account": _("يجب اختيار حساب نقدي أو بنكي فقط")}
                )

        # التحقق من أن المبلغ موجب
        if self.amount and self.amount <= 0:
            raise ValidationError({"amount": _("يجب أن يكون المبلغ أكبر من صفر")})

    def delete(self, *args, **kwargs):
        if self.sale_id and self.sale:
            customer_id = getattr(self.sale, "customer_id", None) or (self.sale.customer.id if getattr(self.sale, "customer", None) else None)
            if customer_id:
                from financial.services.partner_balance_service import PartnerBalanceService
                settled = getattr(self, "amount_settled_invoice_currency", self.amount) or self.amount
                raw_rate = getattr(self.sale, "exchange_rate", Decimal("1.000000")) or Decimal("1.000000")
                rate = Decimal(str(raw_rate))
                PartnerBalanceService.apply_settlement_delta(
                    partner_type="customer",
                    partner_id=customer_id,
                    settled_invoice_amount=settled,
                    invoice_rate=rate,
                    is_addition=True
                )
                from financial.services.partner_subledger_service import PartnerSubledgerService
                PartnerSubledgerService.record_sale_invoice(self.sale)
                self.sale.update_payment_status()
        return super().delete(*args, **kwargs)

    @property
    def payment_code(self) -> str:
        """الكود التسلسلي القياسي لسند القبض"""
        return f"REC-{str(self.id).zfill(4)}"

    @property
    def source_display_info(self) -> str:
        """الوصف الشفاف المحسن لمصدر الدفعة"""
        if self.source_type == "PREPAID_BALANCE" or self.customer_payment:
            ref = f" (#{self.customer_payment.id})" if self.customer_payment else ""
            return f"خصم من الرصيد المسبق{ref}"
        elif self.source_type == "CREDIT_NOTE":
            ref = f" ({self.reference_number})" if self.reference_number else ""
            return f"تسوية إشعار دائن{ref}"
        elif self.source_type == "CHEQUE" or self.payment_method == "check":
            ref = f" (شيك رقم: {self.reference_number})" if self.reference_number else ""
            return f"ورقة قبض / شيك{ref}"
        elif self.source_type == "BANK" or self.payment_method == "bank_transfer":
            acc_name = f" - {self.financial_account.name}" if self.financial_account else ""
            ref = f" (مرجع: #{self.reference_number})" if self.reference_number else ""
            return f"تحويل بنكي{acc_name}{ref}"
        else:
            acc_name = f" - {self.financial_account.name}" if self.financial_account else ""
            return f"نقدي{acc_name}"

    @property
    def is_financially_synced(self):
        """هل الدفعة مربوطة مالياً"""
        return self.financial_status == "synced" and self.financial_transaction

    @property
    def can_be_synced(self):
        """هل يمكن ربط الدفعة مالياً"""
        return (
            self.financial_account
            and self.financial_status in ["pending", "failed"]
            and self.amount > 0
        )

    def mark_financial_sync_success(self, transaction, movement=None):
        """تحديد الدفعة كمربوطة مالياً بنجاح"""
        self.financial_transaction = transaction
        # حقل cash_movement تم حذفه - نستخدم القيود المحاسبية فقط
        self.financial_status = "synced"
        self.financial_error = None
        self.status = "posted"  # تغيير الحالة إلى مرحّلة
        self.save(
            update_fields=[
                "financial_transaction",
                "financial_status",
                "financial_error",
                "status",
            ]
        )

    def mark_financial_sync_failed(self, error_message):
        """تحديد الدفعة كفاشلة في الربط المالي"""
        self.financial_status = "failed"
        self.financial_error = error_message
        self.save(update_fields=["financial_status", "financial_error"])

    @property
    def is_draft(self):
        """هل الدفعة مسودة"""
        return self.status == "draft"

    @property
    def is_posted(self):
        """هل الدفعة مرحّلة"""
        return self.status == "posted"

    @property
    def can_edit(self):
        """هل يمكن تعديل الدفعة"""
        return self.status == "draft"

    @property
    def can_delete(self):
        """هل يمكن حذف الدفعة"""
        return self.status == "draft"

    def save(self, *args, **kwargs):
        self.populate_monetary_fields()
        super().save(*args, **kwargs)

        # تحديث حالة الدفع للفاتورة
        if self.sale:
            self.sale.update_payment_status()

    def unpost(self, user=None, reason=""):
        """إلغاء ترحيل الدفعة بحذف القيد المحاسبي"""
        if not self.is_posted:
            return {"success": False, "message": "الدفعة غير مرحّلة"}

        try:
            # تسجيل البيانات القديمة للتدقيق
            old_data = {
                "status": self.status,
                "financial_status": self.financial_status,
                "financial_transaction_id": self.financial_transaction.id
                if self.financial_transaction
                else None,
                "posted_at": self.posted_at.isoformat() if self.posted_at else None,
                "posted_by": self.posted_by.username if self.posted_by else None,
            }

            # حذف القيد المحاسبي المرتبط
            journal_entry_number = None
            if self.financial_transaction:
                journal_entry = self.financial_transaction
                journal_entry_number = journal_entry.number

                # التحقق من أن الفترة المحاسبية مفتوحة
                if (
                    journal_entry.accounting_period
                    and not journal_entry.accounting_period.can_post_entries()
                ):
                    return {
                        "success": False,
                        "message": "لا يمكن إلغاء ترحيل الدفعة لأن الفترة المحاسبية مغلقة",
                    }

                # فك قفل القيد وتغيير حالته إلى مسودة للسماح بالحذف
                from financial.models import JournalEntry, FinancialPostingReference
                FinancialPostingReference.objects.filter(journal_entry_id=journal_entry.pk).delete()
                JournalEntry.objects.filter(pk=journal_entry.pk).update(status='draft', is_locked=False)
                journal_entry.status = "draft"
                journal_entry._bypass_period_lock = True

                # حذف بنود القيد والقيد
                journal_entry.lines.all().delete()
                journal_entry.delete()

            # إعادة تعيين حالة الدفعة
            self.financial_transaction = None
            self.financial_status = "pending"
            self.status = "draft"
            self.posted_at = None
            self.posted_by = None
            self.save()

            # تسجيل البيانات الجديدة للتدقيق
            new_data = {
                "status": self.status,
                "financial_status": self.financial_status,
                "financial_transaction_id": None,
                "posted_at": None,
                "posted_by": None,
            }

            # تسجيل العملية في سجل التدقيق
            self.log_payment_action(
                action="unpost",
                user=user,
                description=f"إلغاء ترحيل دفعة مبيعات - القيد المحذوف: {journal_entry_number}",
                reason=reason,
                old_values=old_data,
                new_values=new_data,
                journal_entry_number=journal_entry_number,
            )

            # تحديث حالة الدفع للفاتورة
            if self.sale:
                self.sale.update_payment_status()

            return {"success": True, "message": "تم إلغاء الترحيل بنجاح"}

        except Exception as e:
            # تسجيل فشل العملية
            if user:
                self.log_payment_action(
                    action="unpost",
                    user=user,
                    description=f"فشل في إلغاء ترحيل دفعة مبيعات: {str(e)}",
                    reason=reason,
                    status="failed",
                    error_message=str(e),
                )
            return {"success": False, "message": f"خطأ في إلغاء الترحيل: {str(e)}"}

    @property
    def can_unpost(self):
        """هل يمكن إلغاء ترحيل الدفعة"""
        return self.is_posted and self.financial_transaction

    def update_payment_data(self, data, user=None):
        """تحديث بيانات الدفعة مع معالجة الترحيل"""
        was_posted = self.is_posted

        # تسجيل البيانات القديمة للتدقيق
        old_data = {
            "amount": float(self.amount),
            "payment_date": self.payment_date.isoformat()
            if self.payment_date
            else None,
            "payment_method": self.payment_method,
            "financial_account_id": self.financial_account.id
            if self.financial_account
            else None,
            "payment_currency_id": self.payment_currency_id,
            "payment_exchange_rate": float(self.payment_exchange_rate),
            "amount_paid_currency": float(self.amount_paid_currency),
            "amount_functional": float(self.amount_functional),
            "amount_settled_invoice_currency": float(self.amount_settled_invoice_currency),
            "reference_number": self.reference_number,
            "notes": self.notes,
            "status": self.status,
            "financial_status": self.financial_status,
        }

        # إذا كانت مرحّلة، ألغِ الترحيل أولاً
        if was_posted:
            unpost_result = self.unpost(user, reason="تعديل بيانات الدفعة")
            if not unpost_result["success"]:
                return unpost_result

        # تحديث البيانات
        for field, value in data.items():
            if hasattr(self, field):
                setattr(self, field, value)

        # إعادة حساب تسوية العملات قبل الحفظ (داخل atomic عند الاستدعاء من PaymentEditService)
        is_non_cash_or_protected = (
            self.source_type in ("CUSTODY", "PREPAID_BALANCE", "CREDIT_NOTE", "DEBIT_NOTE")
            or str(self.payment_method or "").upper() in ("PREPAID_BALANCE", "CREDIT_NOTE")
            or bool(self.customer_payment_id)
        )
        settlement_trigger_fields = {
            "amount",
            "financial_account",
            "payment_date",
            "payment_exchange_rate",
            "payment_method",
        }
        if not is_non_cash_or_protected and settlement_trigger_fields.intersection(data.keys()):
            from financial.services.payment_management_service import PaymentManagementService

            prepared = PaymentManagementService.prepare_settlement(
                invoice=self.sale,
                financial_account=self.financial_account,
                amount=self.amount,
                explicit_rate=data.get("payment_exchange_rate"),
                submitted_paid_amt=data.get("amount_paid_currency"),
                payment_date=self.payment_date,
            )
            self.payment_currency = prepared["payment_currency"]
            self.payment_exchange_rate = prepared["payment_exchange_rate"]
            self.amount_paid_currency = prepared["amount_paid_currency"]
            self.amount_functional = prepared["amount_functional"]
            self.amount_settled_invoice_currency = prepared["amount_settled_invoice_currency"]
            self.realized_fx_difference = prepared["realized_fx_difference"]

        self.save()

        # تسجيل البيانات الجديدة للتدقيق
        new_data = {
            "amount": float(self.amount),
            "payment_date": self.payment_date.isoformat()
            if self.payment_date
            else None,
            "payment_method": self.payment_method,
            "financial_account_id": self.financial_account.id
            if self.financial_account
            else None,
            "payment_currency_id": self.payment_currency_id,
            "payment_exchange_rate": float(self.payment_exchange_rate),
            "amount_paid_currency": float(self.amount_paid_currency),
            "amount_functional": float(self.amount_functional),
            "amount_settled_invoice_currency": float(self.amount_settled_invoice_currency),
            "reference_number": self.reference_number,
            "notes": self.notes,
            "status": self.status,
            "financial_status": self.financial_status,
        }

        # تسجيل العملية في سجل التدقيق
        self.log_payment_action(
            action="update",
            user=user,
            description="تحديث بيانات دفعة مبيعات",
            reason="تعديل بيانات الدفعة",
            old_values=old_data,
            new_values=new_data,
            was_posted=was_posted,
        )

        # إعادة الترحيل إذا كانت مرحّلة مسبقاً عبر البوابة الموحدة متعددة العملات
        if was_posted and self.source_type != "PREPAID_BALANCE" and str(self.payment_method or "").upper() != "PREPAID_BALANCE":
            import uuid
            from financial.services.accounting_integration_service import (
                AccountingIntegrationService,
            )

            journal_entry = AccountingIntegrationService.create_payment_journal_entry(
                payment=self,
                payment_type="sale_payment",
                user=user,
                idempotency_key=f"JE:sale:SalePayment:{self.id}:repost:{uuid.uuid4().hex[:8]}",
            )
            if not journal_entry:
                raise ValidationError(_("فشل إعادة ترحيل دفعة المبيعات عبر البوابة المحاسبية الموحدة."))

            self.refresh_from_db()
            self.financial_transaction = journal_entry
            self.financial_status = "synced"
            self.status = "posted"
            self.posted_at = timezone.now()
            self.posted_by = user
            self.save(
                update_fields=[
                    "financial_transaction",
                    "financial_status",
                    "status",
                    "posted_at",
                    "posted_by",
                ]
            )

            # تسجيل إعادة الترحيل
            self.log_payment_action(
                action="post",
                user=user,
                description="إعادة ترحيل دفعة مبيعات بعد التعديل",
                reason="إعادة ترحيل بعد التعديل",
                journal_entry_id=self.financial_transaction.id
                if self.financial_transaction
                else None,
            )

        return {"success": True, "message": "تم تحديث الدفعة بنجاح"}

    def delete(self, *args, **kwargs):
        # حذف CustomerPayment المرتبطة إذا وجدت
        from customer.models import CustomerPayment

        try:
            customer_payment = CustomerPayment.objects.get(
                reference_number=f"SALE-{self.sale.number}-PAY-{self.id}"
            )
            customer_payment.delete()
        except CustomerPayment.DoesNotExist:
            pass

        super().delete(*args, **kwargs)

        # تحديث حالة الدفع للفاتورة بعد الحذف
        if self.sale:
            self.sale.update_payment_status()
