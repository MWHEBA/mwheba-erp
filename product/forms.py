from decimal import Decimal
from django import forms
from django.utils.translation import gettext_lazy as _
from .models import (
    Category,
    Product,
    ProductImage,
    ProductVariant,
    Unit,
    Warehouse,
    StockMovement,
    BundleComponent,
)
from .models.batch_voucher import BatchVoucher, BatchVoucherItem
from .models.inventory_movement import InventoryMovement


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "name_en", "code", "parent", "description", "is_active"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "اسم التصنيف (عربي)"}),
            "name_en": forms.TextInput(attrs={"class": "form-control", "placeholder": "اسم التصنيف (English)"}),
            "code": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "مثل: SUP للمواد والمستلزمات",
                "maxlength": "10",
                "style": "text-transform: uppercase;"
            }),
            "parent": forms.Select(attrs={"class": "form-select"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['name'].label = "اسم التصنيف (عربي)"
        self.fields['name_en'].label = "اسم التصنيف (English)"
        self.fields['code'].help_text = "رمز مختصر للتصنيف (حروف إنجليزية فقط، حد أقصى 10 أحرف)"
        
    def clean_code(self):
        """التحقق من صحة كود التصنيف"""
        code = self.cleaned_data.get('code')
        if code:
            # تحويل إلى أحرف كبيرة
            code = code.upper().strip()
            
            # التحقق من أن الكود يحتوي على أحرف إنجليزية فقط
            if not code.isalpha():
                raise forms.ValidationError("الكود يجب أن يحتوي على أحرف إنجليزية فقط")
            
            # التحقق من طول الكود
            if len(code) > 10:
                raise forms.ValidationError("الكود يجب ألا يزيد عن 10 أحرف")
                
        return code


class UnitForm(forms.ModelForm):
    class Meta:
        model = Unit
        fields = ["name", "name_en", "symbol", "is_active"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "اسم الوحدة (عربي)"}),
            "name_en": forms.TextInput(attrs={"class": "form-control", "placeholder": "اسم الوحدة (English)"}),
            "symbol": forms.TextInput(attrs={"class": "form-control", "placeholder": "الرمز"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['name'].label = "اسم الوحدة (عربي)"
        self.fields['name_en'].label = "اسم الوحدة (English)"


class ProductForm(forms.ModelForm):
    # تعريف الحقول الرقمية بمرونة لمنع أخطاء max_digits والتقريب الآلي
    min_stock = forms.IntegerField(
        required=False, min_value=0, label=_("الحد الأدنى للمخزون")
    )
    pricing_currency = forms.ModelChoiceField(
        queryset=None,
        required=False,
        empty_label=None,
        label=_("عملة التسعير المرجعية"),
        widget=forms.Select(attrs={"class": "form-select", "id": "id_pricing_currency"})
    )
    exchange_rate = forms.DecimalField(
        required=False, min_value=Decimal("0.000001"), max_digits=12, decimal_places=6, label=_("سعر الصرف المعتمد"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.000001", "id": "id_exchange_rate", "placeholder": "1.000000"})
    )
    cost_price = forms.DecimalField(
        required=False, min_value=0, max_digits=15, decimal_places=2, label=_("سعر التكلفة"),
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0", "id": "id_cost_price"})
    )
    selling_price = forms.DecimalField(
        required=True, min_value=0, max_digits=15, decimal_places=2, label=_("سعر البيع (بدون ضريبة)"),
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0", "id": "id_selling_price"})
    )
    tax_rate = forms.DecimalField(
        required=False, min_value=0, max_value=100, max_digits=8, decimal_places=2, label=_("نسبة الضريبة (%)"),
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0", "max": "100", "placeholder": "0.00", "id": "id_tax_rate"})
    )

    class Meta:
        model = Product
        fields = [
            "name",
            "name_en",
            "category",
            "description",
            "description_en",
            "sku",
            "barcode",
            "unit",
            "pricing_currency",
            "cost_price",
            "selling_price",
            "tax_rate",
            "tax_code",
            "min_stock",
            "is_service",
            "is_active",
            "is_featured",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "الاسم (عربي)"}),
            "name_en": forms.TextInput(attrs={"placeholder": "الاسم (English)"}),
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "الوصف (عربي)"}),
            "description_en": forms.Textarea(attrs={"rows": 3, "placeholder": "الوصف (English)"}),
            "tax_code": forms.Select(attrs={"class": "form-select select2-tax-code", "id": "id_tax_code"}),
            "sku": forms.TextInput(attrs={
                "placeholder": "سيتم توليده تلقائياً إذا ترك فارغاً",
                "readonly": False
            }),
        }
        
    def __init__(self, *args, **kwargs):
        # استخراج is_service و user من kwargs إذا كانا موجودين
        is_service = kwargs.pop('is_service', None)
        user = kwargs.pop('user', None)
        self.user = user
        
        super().__init__(*args, **kwargs)

        from financial.models.currency import Currency
        from financial.services.exchange_rate_service import ExchangeRateService
        from product.models.product_currency_price import ProductCurrencyPrice
        
        # حجب سعر البيع للمستخدمين غير المصرح لهم مع الحفاظ على القيمة في قاعدة البيانات
        if user and hasattr(user, 'can_view_selling_price') and not user.can_view_selling_price:
            if 'selling_price' in self.fields:
                self.fields['selling_price'].required = False
                self.fields['selling_price'].widget = forms.HiddenInput()
        
        from financial.models.tax import TaxCode
        
        # تهيئة قائمة أكواد الضرائب المعيارية
        self.fields['tax_code'].queryset = TaxCode.objects.filter(is_active=True).order_by('-is_default', 'tax_type', 'code')
        self.fields['tax_code'].empty_label = _("--- بدون كود ضريبي مخصص (معفى/يدوي) ---")

        # تهيئة قائمة العملات النشطة
        active_currencies = Currency.objects.filter(is_active=True).order_by('-is_functional', 'code')
        self.fields['pricing_currency'].queryset = active_currencies
        functional_currency = Currency.objects.filter(is_functional=True).first()

        # ضبط عملة التسعير وسعر الصرف والأسعار في وضع التعديل (Edit Mode Hydration)
        if self.instance and self.instance.pk:
            current_currency = self.instance.pricing_currency or functional_currency
            self.fields['pricing_currency'].initial = current_currency

            if self.instance.is_foreign_currency_priced and self.instance.pricing_currency:
                cp = ProductCurrencyPrice.objects.filter(
                    product=self.instance,
                    currency=self.instance.pricing_currency
                ).first()
                if cp:
                    if cp.indicative_selling_price is not None and cp.indicative_selling_price > Decimal("0"):
                        self.initial['selling_price'] = cp.indicative_selling_price.quantize(Decimal("0.01"))
                    if cp.indicative_cost_price is not None and cp.indicative_cost_price > Decimal("0"):
                        self.initial['cost_price'] = cp.indicative_cost_price.quantize(Decimal("0.01"))
                
                curr_rate = ExchangeRateService.get_exchange_rate(self.instance.pricing_currency)
                self.fields['exchange_rate'].initial = Decimal(str(curr_rate or 1.0)).quantize(Decimal("0.000001"))
            else:
                self.fields['exchange_rate'].initial = Decimal("1.000000")
        else:
            self.fields['pricing_currency'].initial = functional_currency
            self.fields['exchange_rate'].initial = Decimal("1.000000")
        
        # تحديد إذا كان العنصر خدمة
        if is_service is not None:
            self.fields['is_service'].initial = is_service
        
        # تحديد نوع العنصر (خدمة أو منتج)
        is_service_value = self.instance.is_service if self.instance.pk else (is_service or False)
        item_type = "الخدمة" if is_service_value else "المنتج"
        
        # تعيين القيم الافتراضية للضريبة عند إضافة عنصر جديد
        if not self.instance.pk and not self.data:
            default_tax = TaxCode.objects.filter(tax_type='VAT', is_default=True, is_active=True).first()
            if not default_tax:
                default_tax = TaxCode.objects.filter(rate=Decimal('14.00'), is_active=True).first()
            
            if default_tax and default_tax.rate is not None:
                self.fields['tax_code'].initial = default_tax.pk
                self.fields['tax_rate'].initial = default_tax.rate.quantize(Decimal('0.01'))
            else:
                self.fields['tax_rate'].initial = Decimal('14.00')
        elif self.instance.pk and self.instance.tax_code:
            # في حالة التعديل، التأكد من أن نسبة الضريبة تظهر نسبة الكود
            if self.instance.tax_rate is None or self.instance.tax_rate == 0:
                self.fields['tax_rate'].initial = (self.instance.tax_code.rate or Decimal('0.00')).quantize(Decimal('0.01'))
            else:
                self.fields['tax_rate'].initial = Decimal(str(self.instance.tax_rate)).quantize(Decimal('0.01'))
        elif self.instance.pk and self.instance.tax_rate is not None:
            self.fields['tax_rate'].initial = Decimal(str(self.instance.tax_rate)).quantize(Decimal('0.01'))
        
        # تحديث labels ديناميكياً
        self.fields['name'].label = f"اسم {item_type} (عربي)"
        self.fields['name_en'].label = f"اسم {item_type} (English)"
        self.fields['description'].label = f"وصف {item_type} (عربي)"
        self.fields['description_en'].label = f"وصف {item_type} (English)"
        self.fields['sku'].label = f"كود {item_type}"
        self.fields['barcode'].label = "الباركود"
        self.fields['cost_price'].label = "سعر التكلفة"
        self.fields['selling_price'].label = "سعر البيع (بدون ضريبة)"
        self.fields['tax_rate'].label = "نسبة الضريبة (%)"
        self.fields['tax_code'].label = "كود الضريبة المعياري (ETA)"
        
        # تحديث help texts و placeholders
        self.fields['name'].widget.attrs['placeholder'] = f"اسم {item_type} (عربي)"
        self.fields['name_en'].widget.attrs['placeholder'] = f"اسم {item_type} (English)"
        self.fields['description'].widget.attrs['placeholder'] = f"وصف {item_type} (عربي)"
        self.fields['description_en'].widget.attrs['placeholder'] = f"وصف {item_type} (English)"
        self.fields['sku'].help_text = f"سيتم توليد كود {item_type} تلقائياً بناءً على التصنيف إذا ترك فارغاً"
        self.fields['name'].help_text = f"أدخل اسم {item_type} (عربي) بوضوح"
        self.fields['tax_code'].help_text = "كود وتصنيف الضريبة المعياري المعتمد لدى منظومة الفاتورة الإلكترونية"
        self.fields['tax_rate'].help_text = "نسبة الضريبة المطبقة على الصنف (تُملأ تلقائياً عند اختيار كود الضريبة)"
        
        # جعل الحقول غير الإلزامية اختيارية
        self.fields['sku'].required = False
        self.fields['tax_rate'].required = False
        self.fields['tax_code'].required = False
        
        # جعل وحدة القياس وسعر التكلفة اختيارية للخدمات
        if is_service_value:
            self.fields['unit'].required = False
            self.fields['unit'].help_text = "وحدة القياس اختيارية للخدمات"
            
            self.fields['cost_price'].required = False
            self.fields['cost_price'].help_text = "سعر التكلفة اختياري للخدمات"
            
            self.fields['min_stock'].required = False
            self.fields['barcode'].required = False
        
        # تحديث label حقل is_service
        self.fields['is_service'].label = "خدمة (وليس منتج)"
        self.fields['is_service'].help_text = "الخدمات لا تحتاج مخزون (مثل: استشارات، نقل، صيانة)"

        # بناء خيارات التصنيف مجمعة (رئيسي > فرعي)
        self.fields['category'].widget.attrs.update({'class': 'form-select'})
        self.grouped_category_choices = self._build_grouped_category_choices()

    def _build_grouped_category_choices(self):
        """بناء قائمة التصنيفات مجمعة: الرئيسية كـ optgroup والفرعية تحتها"""
        parents = Category.objects.filter(parent__isnull=True, is_active=True).order_by('name')
        groups = []
        orphans = []  # فرعية بدون أب نشط

        for parent in parents:
            children = list(
                Category.objects.filter(parent=parent, is_active=True).order_by('name')
            )
            if children:
                groups.append((parent, children))
            else:
                # رئيسي بدون أبناء - يُضاف كخيار مباشر
                orphans.append(parent)

        # تصنيفات فرعية بدون أب رئيسي نشط
        standalone = list(
            Category.objects.filter(
                parent__isnull=False, is_active=True
            ).exclude(
                parent__in=parents
            ).order_by('name')
        )

        return {'groups': groups, 'orphans': orphans, 'standalone': standalone}
    
    def clean_unit(self):
        """التحقق من وحدة القياس وإنشاء واحدة افتراضية للخدمات إذا لزم الأمر"""
        unit = self.cleaned_data.get('unit')
        is_service = self.cleaned_data.get('is_service') or self.data.get('is_service')
        
        # تحويل is_service من string إلى boolean إذا لزم الأمر
        if isinstance(is_service, str):
            is_service = is_service.lower() in ('true', '1', 'on')
        
        # إذا كانت خدمة ولم يتم اختيار وحدة، نستخدم وحدة افتراضية
        if is_service and not unit:
            from product.models import Unit
            default_unit, created = Unit.objects.get_or_create(
                name="خدمة",
                defaults={
                    "symbol": "خدمة",
                    "is_active": True
                }
            )
            return default_unit
        
        return unit
    
    def clean_cost_price(self):
        """التحقق من سعر التكلفة وتعيين قيمة افتراضية للخدمات"""
        cost_price = self.cleaned_data.get('cost_price')
        is_service = self.cleaned_data.get('is_service') or self.data.get('is_service')
        
        # تحويل is_service من string إلى boolean إذا لزم الأمر
        if isinstance(is_service, str):
            is_service = is_service.lower() in ('true', '1', 'on')
        
        # إذا كانت خدمة ولم يتم إدخال سعر تكلفة، نضع 0
        if is_service and not cost_price:
            return Decimal('0.00')
        if cost_price is not None:
            return Decimal(str(cost_price)).quantize(Decimal('0.01'))
        if self.instance and self.instance.pk and self.instance.cost_price is not None:
            return self.instance.cost_price
        return Decimal('0.00')

    def clean_selling_price(self):
        selling_price = self.cleaned_data.get('selling_price')
        if selling_price is not None:
            return Decimal(str(selling_price)).quantize(Decimal('0.01'))
        if self.instance and self.instance.pk and self.instance.selling_price is not None:
            return self.instance.selling_price
        return Decimal('0.00')

    def clean_min_stock(self):
        min_stock = self.cleaned_data.get("min_stock")
        is_service = self.cleaned_data.get("is_service")
        
        # إذا كانت خدمة، المخزون دائماً 0
        if is_service:
            return 0
            
        return min_stock if min_stock is not None else 0

    def clean_tax_rate(self):
        """التحقق من صحة نسبة الضريبة"""
        tax_rate = self.cleaned_data.get('tax_rate')
        if tax_rate is None or tax_rate == '':
            return Decimal('0.00')
        if tax_rate < Decimal('0.00'):
            raise forms.ValidationError(_("نسبة الضريبة لا يمكن أن تكون سالبة."))
        if tax_rate > Decimal('100.00'):
            raise forms.ValidationError(_("نسبة الضريبة لا يمكن أن تتجاوز 100%."))
        return tax_rate.quantize(Decimal('0.01'))

    def clean_is_active(self):
        is_active = self.cleaned_data.get('is_active')
        if not is_active and self.instance and self.instance.pk:
            if not self.instance.is_service:
                from product.models.stock_management import Stock
                from django.db.models import Sum
                total_stock = Stock.objects.filter(product=self.instance).aggregate(total=Sum('quantity'))['total'] or 0
                if total_stock > 0:
                    unit_name = self.instance.unit.name if self.instance.unit else ""
                    raise forms.ValidationError(
                        f"لا يمكن تعطيل المنتج لوجود رصيد متاح في المخزن ({total_stock} {unit_name}). يرجى تصفية أو صرف المخزون أولاً."
                    )
        return is_active

    def clean(self):
        """التحقق من صحة البيانات المترابطة ومزامنة الضريبة ومعالجة العملة وسعر الصرف"""
        cleaned_data = super().clean()
        cost_price = cleaned_data.get("cost_price")
        selling_price = cleaned_data.get("selling_price")
        tax_code = cleaned_data.get("tax_code")
        tax_rate = cleaned_data.get("tax_rate")
        pricing_currency = cleaned_data.get("pricing_currency")
        exchange_rate = cleaned_data.get("exchange_rate")
        
        from financial.models.currency import Currency
        from financial.services.exchange_rate_service import ExchangeRateService

        # مزامنة معدل الضريبة مع كود الضريبة المعتمد
        if tax_code:
            cleaned_data["tax_rate"] = (tax_code.rate or Decimal("0.00")).quantize(Decimal("0.01"))
        elif tax_rate is not None:
            cleaned_data["tax_rate"] = tax_rate.quantize(Decimal("0.01"))
            if tax_rate > Decimal("0.00"):
                from financial.models.tax import TaxCode
                matching_code = TaxCode.objects.filter(rate=tax_rate, is_active=True).first()
                if matching_code:
                    cleaned_data["tax_code"] = matching_code
        else:
            cleaned_data["tax_rate"] = Decimal("0.00")
        
        # التحقق من أن سعر البيع أكبر من سعر التكلفة
        if cost_price and selling_price and selling_price <= cost_price:
            self.add_error("selling_price", _("سعر البيع يجب أن يكون أكبر من سعر التكلفة"))

        # معالجة العملة والتحويل اللحظي للمعادل بالجنيه
        if not pricing_currency:
            functional_currency = Currency.objects.filter(is_functional=True).first()
            cleaned_data["pricing_currency"] = functional_currency
            pricing_currency = functional_currency

        if pricing_currency and not pricing_currency.is_functional:
            if not exchange_rate or exchange_rate <= Decimal("0"):
                exchange_rate = Decimal(str(ExchangeRateService.get_exchange_rate(pricing_currency) or 1.0))
                cleaned_data["exchange_rate"] = exchange_rate

            raw_cost = cost_price or Decimal("0.00")
            raw_selling = selling_price or Decimal("0.00")
            cleaned_data["foreign_cost_price"] = raw_cost
            cleaned_data["foreign_selling_price"] = raw_selling

            # تحويل القيم إلى الجنيه للتخزين المحاسبي الأساسي
            base_cost = (raw_cost * exchange_rate).quantize(Decimal("0.01"))
            base_selling = (raw_selling * exchange_rate).quantize(Decimal("0.01"))
            cleaned_data["cost_price"] = base_cost
            cleaned_data["selling_price"] = base_selling
        else:
            cleaned_data["foreign_cost_price"] = None
            cleaned_data["foreign_selling_price"] = None
            cleaned_data["exchange_rate"] = Decimal("1.000000")
        
        return cleaned_data

    def save_currency_pricing(self, product, user=None):
        """حفظ أو تحديث السعر الاسترشادي بالعملة الأجنبية بعد حفظ المنتج"""
        pricing_currency = self.cleaned_data.get("pricing_currency")
        foreign_cost = self.cleaned_data.get("foreign_cost_price")
        foreign_selling = self.cleaned_data.get("foreign_selling_price")
        active_user = user or self.user

        if pricing_currency and not pricing_currency.is_functional:
            from product.services.pricing_service import PricingService
            PricingService.update_currency_price(
                product=product,
                currency=pricing_currency,
                indicative_selling_price=foreign_selling,
                indicative_cost_price=foreign_cost,
                user=active_user,
                notes="تم التحديث تلقائياً من شاشة إدارة المنتج"
            )

    def save(self, commit=True):
        product = super().save(commit=False)
        product.pricing_currency = self.cleaned_data.get("pricing_currency")
        if self.user and not product.created_by_id:
            product.created_by = self.user
        
        if "cost_price" in self.cleaned_data:
            product.cost_price = self.cleaned_data["cost_price"]
        if "selling_price" in self.cleaned_data:
            product.selling_price = self.cleaned_data["selling_price"]

        if commit:
            product.save()
            self.save_m2m()
            self.save_currency_pricing(product, user=self.user)
        return product


class ProductImageForm(forms.ModelForm):
    class Meta:
        model = ProductImage
        fields = ["image", "is_primary", "alt_text"]
        widgets = {
            "alt_text": forms.TextInput(attrs={"placeholder": _("وصف الصورة")}),
        }


class ProductVariantForm(forms.ModelForm):
    class Meta:
        model = ProductVariant
        fields = [
            "product",
            "name",
            "sku",
            "barcode",
            "cost_price",
            "selling_price",
            "stock",
            "is_active",
        ]
        widgets = {
            "cost_price": forms.NumberInput(attrs={"step": "0.01"}),
            "selling_price": forms.NumberInput(attrs={"step": "0.01"}),
        }


class WarehouseForm(forms.ModelForm):
    class Meta:
        model = Warehouse
        fields = ["name", "code", "location", "manager", "description", "is_active"]
        widgets = {
            "code": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "اتركه فارغاً للتوليد التلقائي (WH0001, WH0002, ...)"
                }
            ),
            "description": forms.Textarea(attrs={"rows": 3}),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Make code field optional
        self.fields['code'].required = False


class StockMovementForm(forms.ModelForm):
    class Meta:
        model = StockMovement
        fields = [
            "product",
            "warehouse",
            "movement_type",
            "quantity",
            "reference_number",
            "document_type",
            "notes",
            "destination_warehouse",
        ]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # تعيين القيمة الافتراضية لنوع المستند إلى 'other' للحركات اليدوية
        self.initial["document_type"] = "other"

    def clean(self):
        cleaned_data = super().clean()
        movement_type = cleaned_data.get("movement_type")
        destination_warehouse = cleaned_data.get("destination_warehouse")

        if movement_type == "transfer" and not destination_warehouse:
            self.add_error(
                "destination_warehouse", _("يجب تحديد المخزن المستلم في حالة التحويل")
            )

        if movement_type == "transfer" and destination_warehouse:
            if cleaned_data.get("warehouse") == destination_warehouse:
                self.add_error(
                    "destination_warehouse", _("لا يمكن التحويل إلى نفس المخزن")
                )

        return cleaned_data


class ProductSearchForm(forms.Form):
    name = forms.CharField(
        required=False, 
        label=_("اسم المنتج"),
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'البحث في أسماء المنتجات...'
        })
    )
    category = forms.ModelChoiceField(
        queryset=Category.objects.filter(is_active=True).order_by('name'), 
        required=False, 
        label=_("التصنيف"),
        empty_label="جميع التصنيفات",
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    product_type = forms.ChoiceField(
        required=False,
        label=_("نوع المنتج"),
        choices=[
            ('', 'جميع الأنواع'),
            ('regular', 'منتج عادي'),
            ('bundle', 'منتج مجمع'),
        ],
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    min_price = forms.DecimalField(
        required=False, 
        label=_("السعر الأدنى"),
        widget=forms.NumberInput(attrs={
            'class': 'form-control',
            'step': '0.01',
            'placeholder': '0.00'
        })
    )
    max_price = forms.DecimalField(
        required=False, 
        label=_("السعر الأقصى"),
        widget=forms.NumberInput(attrs={
            'class': 'form-control',
            'step': '0.01',
            'placeholder': '0.00'
        })
    )
    is_active = forms.BooleanField(
        required=False, 
        label=_("نشط فقط"),
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'})
    )
    in_stock = forms.BooleanField(
        required=False, 
        label=_("متوفر فقط"),
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'})
    )


class BundleForm(forms.ModelForm):
    """
    نموذج إنشاء وتعديل المنتجات المجمعة
    Requirements: 1.1, 1.2, 1.3
    """
    
    class Meta:
        model = Product
        fields = [
            'name', 'category', 'description', 'sku', 'barcode', 'unit',
            'cost_price', 'selling_price', 'min_stock', 'is_active', 'is_featured'
        ]
        widgets = {
            'description': forms.Textarea(attrs={'rows': 3}),
            'cost_price': forms.NumberInput(attrs={'step': '0.01'}),
            'selling_price': forms.NumberInput(attrs={'step': '0.01'}),
        }
    
    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        self.user = user
        super().__init__(*args, **kwargs)
        
        # حجب سعر البيع للمستخدمين غير المصرح لهم مع الحفاظ على القيمة السابقة
        if user and hasattr(user, 'can_view_selling_price') and not user.can_view_selling_price:
            if 'selling_price' in self.fields:
                self.fields['selling_price'].required = False
                self.fields['selling_price'].widget = forms.HiddenInput()
        
        # تعيين is_bundle = True تلقائياً للمنتجات الجديدة
        if not self.instance.pk:
            self.instance.is_bundle = True
        
        # تخصيص الحقول
        self.fields['name'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'أدخل اسم المنتج المجمع'
        })
        
        self.fields['sku'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'كود المنتج المجمع'
        })
        
        self.fields['description'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'وصف المنتج المجمع ومكوناته'
        })
        
        # تصفية التصنيفات النشطة فقط
        self.fields['category'].queryset = Category.objects.filter(is_active=True)
        self.fields['unit'].queryset = Unit.objects.filter(is_active=True)
    
    def clean_selling_price(self):
        selling_price = self.cleaned_data.get('selling_price')
        if selling_price is not None:
            return Decimal(str(selling_price)).quantize(Decimal('0.01'))
        if self.instance and self.instance.pk and self.instance.selling_price is not None:
            return self.instance.selling_price
        return Decimal('0.00')

    def save(self, commit=True):
        """
        حفظ المنتج المجمع مع تعيين is_bundle = True
        """
        instance = super().save(commit=False)
        instance.is_bundle = True
        
        if commit:
            instance.save()
        
        return instance


class BundleComponentForm(forms.ModelForm):
    """
    نموذج إضافة مكون للمنتج المجمع
    Requirements: 1.2, 1.4
    """
    
    class Meta:
        model = BundleComponent
        fields = ['component_product', 'required_quantity']
        widgets = {
            'required_quantity': forms.NumberInput(attrs={
                'min': '1',
                'class': 'form-control',
                'placeholder': 'الكمية المطلوبة'
            })
        }
    
    def __init__(self, *args, **kwargs):
        bundle_product = kwargs.pop('bundle_product', None)
        super().__init__(*args, **kwargs)
        
        # تصفية المنتجات المتاحة (استبعاد المنتجات المجمعة والمنتج نفسه)
        available_products = Product.objects.filter(
            is_active=True,
            is_bundle=False
        )
        
        if bundle_product:
            available_products = available_products.exclude(pk=bundle_product.pk)
            # استبعاد المكونات المضافة مسبقاً
            existing_components = BundleComponent.objects.filter(
                bundle_product=bundle_product
            ).values_list('component_product_id', flat=True)
            available_products = available_products.exclude(pk__in=existing_components)
        
        self.fields['component_product'].queryset = available_products
        self.fields['component_product'].widget.attrs.update({
            'class': 'form-control component-select',
            'data-placeholder': 'اختر المنتج المكون'
        })
        
        self.fields['required_quantity'].widget.attrs.update({
            'class': 'form-control quantity-input'
        })
        
        # جعل الحقول غير مطلوبة للنماذج الفارغة
        self.fields['component_product'].required = False
        self.fields['required_quantity'].required = False
    
    def clean(self):
        """
        التحقق من صحة البيانات
        """
        cleaned_data = super().clean()
        component_product = cleaned_data.get('component_product')
        required_quantity = cleaned_data.get('required_quantity')
        
        # إذا كان أحد الحقول فارغ والآخر مملوء، أظهر خطأ
        if component_product and not required_quantity:
            raise forms.ValidationError(_("يجب تحديد الكمية المطلوبة"))
        
        if required_quantity and not component_product:
            raise forms.ValidationError(_("يجب اختيار المنتج المكون"))
        
        # إذا كان كلا الحقلين فارغين، هذا مقبول (نموذج فارغ)
        if not component_product and not required_quantity:
            return cleaned_data
        
        # التحقق من أن المنتج المكون ليس منتج مجمع
        if component_product and component_product.is_bundle:
            raise forms.ValidationError(_("لا يمكن إضافة منتج مجمع كمكون لمنتج مجمع آخر"))
        
        # التحقق من أن الكمية أكبر من صفر
        if required_quantity and required_quantity < 1:
            raise forms.ValidationError(_("الكمية المطلوبة يجب أن تكون أكبر من صفر"))
        
        return cleaned_data


# نموذج مبسط لإضافة مكونات متعددة في نفس الوقت
BundleComponentFormSet = forms.inlineformset_factory(
    Product,
    BundleComponent,
    form=BundleComponentForm,
    fk_name='bundle_product',  # تحديد المفتاح الخارجي المطلوب
    extra=1,
    min_num=0,  # تغيير من 1 إلى 0 لتجنب مشاكل التحقق
    validate_min=False,  # تعطيل التحقق التلقائي
    can_delete=True,
    fields=['component_product', 'required_quantity']
)



class ReceiptVoucherForm(forms.ModelForm):
    """نموذج إذن استلام"""
    
    class Meta:
        model = InventoryMovement
        fields = ['product', 'warehouse', 'quantity', 'unit_cost', 'purpose_type', 
                  'received_by_name', 'reference_document', 'notes']
        widgets = {
            'product': forms.Select(attrs={'class': 'form-select', 'required': True}),
            'warehouse': forms.Select(attrs={'class': 'form-select', 'required': True}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control', 'min': '1', 'required': True}),
            'unit_cost': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01', 'required': True}),
            'purpose_type': forms.Select(attrs={'class': 'form-select', 'required': True}),
            'received_by_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'اسم المستلم'}),
            'reference_document': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'رقم أو اسم المستند المرجعي'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 1, 'placeholder': 'ملاحظات إضافية'}),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from product.models.inventory_movement import InventoryMovement
        
        # تحديد الأغراض المتاحة لأذون الاستلام فقط
        self.fields['purpose_type'].choices = [('', '--- اختر الغرض ---')] + list(InventoryMovement.RECEIPT_PURPOSE_TYPES)
        
        # تحسين labels
        self.fields['product'].label = 'المنتج'
        self.fields['warehouse'].label = 'المخزن'
        self.fields['quantity'].label = 'الكمية'
        self.fields['unit_cost'].label = 'تكلفة الوحدة'
        self.fields['purpose_type'].label = 'غرض الاستلام'
        self.fields['received_by_name'].label = 'المستلم'
        self.fields['reference_document'].label = 'المستند المرجعي'
        self.fields['notes'].label = 'ملاحظات'


class IssueVoucherForm(forms.ModelForm):
    """نموذج إذن صرف"""
    
    class Meta:
        model = InventoryMovement
        fields = ['product', 'warehouse', 'quantity', 'purpose_type', 
                  'issued_by_name', 'notes']
        widgets = {
            'product': forms.Select(attrs={'class': 'form-select', 'required': True, 'id': 'id_product'}),
            'warehouse': forms.Select(attrs={'class': 'form-select', 'required': True, 'id': 'id_warehouse'}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control', 'min': '1', 'required': True}),
            'purpose_type': forms.Select(attrs={'class': 'form-select', 'required': True}),
            'issued_by_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'اسم الموظف'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 1, 'placeholder': 'ملاحظات إضافية'}),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from product.models.inventory_movement import InventoryMovement
        from product.models.stock_management import Warehouse
        
        # تحديد الأغراض المتاحة لأذون الصرف فقط
        self.fields['purpose_type'].choices = [('', '--- اختر الغرض ---')] + list(InventoryMovement.ISSUE_PURPOSE_TYPES)
        
        # المنتجات النشطة
        self.fields['product'].queryset = Product.objects.filter(is_active=True).order_by('name')
        self.fields['product'].empty_label = 'اختر المنتج'
        
        # المخازن النشطة
        self.fields['warehouse'].queryset = Warehouse.objects.filter(is_active=True).order_by('name')
        self.fields['warehouse'].empty_label = 'اختر المخزن'
        
        # تحسين labels
        self.fields['product'].label = 'المنتج'
        self.fields['warehouse'].label = 'المخزن'
        self.fields['quantity'].label = 'الكمية'
        self.fields['purpose_type'].label = 'غرض الصرف'
        self.fields['issued_by_name'].label = 'اسم الموظف'
        self.fields['notes'].label = 'ملاحظات'


class TransferVoucherForm(forms.Form):
    """نموذج إذن تحويل مخزني"""

    product = forms.ModelChoiceField(
        queryset=None,
        label='المنتج',
        widget=forms.Select(attrs={'class': 'form-select', 'required': True}),
    )
    from_warehouse = forms.ModelChoiceField(
        queryset=None,
        label='من مخزن',
        widget=forms.Select(attrs={'class': 'form-select', 'required': True}),
    )
    to_warehouse = forms.ModelChoiceField(
        queryset=None,
        label='إلى مخزن',
        widget=forms.Select(attrs={'class': 'form-select', 'required': True}),
    )
    quantity = forms.IntegerField(
        label='الكمية',
        min_value=1,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '1', 'required': True}),
    )
    reference_document = forms.CharField(
        label='المستند المرجعي',
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'رقم أو اسم المستند'}),
    )
    transferred_by_name = forms.CharField(
        label='اسم المحوِّل',
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'اسم الموظف المسؤول'}),
    )
    notes = forms.CharField(
        label='ملاحظات',
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 1, 'placeholder': 'ملاحظات إضافية'}),
    )

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        from product.models import Product, Warehouse
        from product.models.stock_management import Stock
        from users.services.data_scoping_service import DataScopingService

        from_warehouses = DataScopingService.get_managed_warehouses(user) if user else Warehouse.objects.filter(is_active=True).order_by('name')
        to_warehouses = Warehouse.objects.filter(is_active=True).order_by('name')

        products_stock_filter = Stock.objects.filter(quantity__gt=0, is_active=True)
        if user and not (user.is_superuser or getattr(user, 'is_admin', False) or user.has_perm('product.view_all_warehouses')):
            products_stock_filter = products_stock_filter.filter(warehouse__in=from_warehouses)

        products_with_stock = products_stock_filter.values_list('product_id', flat=True).distinct()

        self.fields['product'].queryset = Product.objects.filter(
            id__in=products_with_stock,
            is_active=True
        ).order_by('name')
        self.fields['product'].empty_label = 'اختر المنتج'

        self.fields['from_warehouse'].queryset = from_warehouses
        self.fields['from_warehouse'].empty_label = 'اختر المخزن المصدر'
        self.fields['to_warehouse'].queryset = to_warehouses
        self.fields['to_warehouse'].empty_label = 'اختر المخزن الهدف'

    def clean(self):
        cleaned_data = super().clean()
        from_warehouse = cleaned_data.get('from_warehouse')
        to_warehouse = cleaned_data.get('to_warehouse')
        product = cleaned_data.get('product')
        quantity = cleaned_data.get('quantity')

        if from_warehouse and to_warehouse and from_warehouse == to_warehouse:
            raise forms.ValidationError('لا يمكن التحويل من وإلى نفس المخزن')

        if from_warehouse and product and quantity:
            from product.models.stock_management import Stock
            stock = Stock.objects.filter(product=product, warehouse=from_warehouse).first()
            available = stock.available_quantity if stock else 0
            if quantity > available:
                actual_qty = stock.quantity if stock else 0
                reserved_qty = stock.reserved_quantity if stock else 0
                raise forms.ValidationError(
                    f'الكمية المتاحة للصرف في {from_warehouse.name} هي {available} فقط '
                    f'(الرصيد الفعلي {actual_qty} — المحجوز {reserved_qty}). لا يمكن تحويل {quantity}.'
                )
        return cleaned_data


class BatchVoucherForm(forms.ModelForm):
    """نموذج الإذن الجماعي"""

    voucher_date = forms.DateTimeField(
        required=False,
        widget=forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
        label='تاريخ الإذن'
    )

    class Meta:
        model = BatchVoucher
        fields = ['voucher_type', 'warehouse', 'target_warehouse',
                  'purpose_type', 'party_name', 'reference_document', 'voucher_date', 'notes']
        widgets = {
            'voucher_type': forms.Select(attrs={'class': 'form-select select2-init', 'required': True}),
            'warehouse': forms.Select(attrs={'class': 'form-select select2-init', 'required': True}),
            'target_warehouse': forms.Select(attrs={'class': 'form-select select2-init'}),
            'purpose_type': forms.Select(attrs={'class': 'form-select select2-init'}),
            'party_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'اسم الشخص أو الجهة'}),
            'reference_document': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'رقم أو اسم المستند المرجعي'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'أي ملاحظات إضافية...'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from product.models import Warehouse
        warehouses = Warehouse.objects.filter(is_active=True).order_by('name')
        self.fields['warehouse'].queryset = warehouses
        self.fields['warehouse'].empty_label = 'اختر المخزن'
        self.fields['target_warehouse'].queryset = warehouses
        self.fields['target_warehouse'].empty_label = 'اختر المخزن المستهدف'
        self.fields['target_warehouse'].required = False

        self.fields['voucher_type'].label = 'نوع الإذن'
        self.fields['warehouse'].label = 'المخزن المصدر / الأساسي'
        self.fields['target_warehouse'].label = 'المخزن المستهدف'
        self.fields['purpose_type'].label = 'الغرض'
        self.fields['party_name'].label = 'اسم الشخص / الجهة'
        self.fields['reference_document'].label = 'المستند المرجعي'
        self.fields['voucher_date'].label = 'تاريخ الإذن'
        self.fields['notes'].label = 'ملاحظات'

    def clean(self):
        cleaned_data = super().clean()
        voucher_type = cleaned_data.get('voucher_type')
        target_warehouse = cleaned_data.get('target_warehouse')
        warehouse = cleaned_data.get('warehouse')
        if voucher_type == 'transfer' and not target_warehouse:
            self.add_error('target_warehouse', 'المخزن المستهدف مطلوب لأذون التحويل')
        if voucher_type == 'transfer' and warehouse and target_warehouse and warehouse == target_warehouse:
            self.add_error('target_warehouse', 'لا يمكن التحويل من وإلى نفس المخزن')
        return cleaned_data


class BatchVoucherItemForm(forms.ModelForm):
    """نموذج بند الإذن الجماعي"""

    class Meta:
        model = BatchVoucherItem
        fields = ['product', 'quantity', 'unit_cost', 'notes']
        widgets = {
            'product': forms.Select(attrs={'class': 'form-select'}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control', 'min': '1'}),
            'unit_cost': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01'}),
            'notes': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ملاحظة'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['product'].empty_label = 'اختر المنتج'
        self.fields['product'].label = 'المنتج'
        self.fields['quantity'].label = 'الكمية'
        self.fields['unit_cost'].label = 'تكلفة الوحدة'
        self.fields['notes'].label = 'ملاحظات'
        self.fields['notes'].required = False


BatchVoucherItemFormSet = forms.inlineformset_factory(
    BatchVoucher,
    BatchVoucherItem,
    form=BatchVoucherItemForm,
    extra=1,
    can_delete=True,
    min_num=1,
    validate_min=True,
)
