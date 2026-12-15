import json
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from sale.models import CustomFieldDefinition

User = get_user_model()


@pytest.mark.django_db
class TestPhase3Batch3SecurityFixes:
    """اختبارات الدفعة الثالثة (الحقول المخصصة، الفلاتر، evaluate_cart_api، bridge_agent)."""

    def setup_method(self):
        self.client = Client()
        self.admin = User.objects.create_user(
            username="p3_b3_admin",
            email="p3_b3_admin@test.local",
            password="AdminPass123!",
            is_superuser=True,
            is_staff=True,
        )
        self.unpriv = User.objects.create_user(
            username="p3_b3_unpriv",
            email="p3_b3_unpriv@test.local",
            password="UnprivPass123!",
        )

    def test_custom_field_toggle_and_delete_reject_get(self):
        """التحقق من رفض طلبات GET بـ 405 على custom_field_toggle و custom_field_delete."""
        field = CustomFieldDefinition.objects.create(
            name="حقل اختبار أمان",
            field_type="text",
        )
        self.client.force_login(self.admin)
        res_toggle = self.client.get(reverse("sale:custom_field_toggle", kwargs={"pk": field.pk}))
        res_delete = self.client.get(reverse("sale:custom_field_delete", kwargs={"pk": field.pk}))
        assert res_toggle.status_code == 405
        assert res_delete.status_code == 405

    def test_evaluate_cart_api_requires_sale_view_permission(self):
        """التحقق من اشتراط صلاحية sale.view_sale على evaluate_cart_api."""
        self.client.force_login(self.unpriv)
        res = self.client.post(
            reverse("sale:api_evaluate_cart"),
            data=json.dumps({"items": []}),
            content_type="application/json",
        )
        assert res.status_code in (302, 403)

    def test_non_numeric_filters_do_not_cause_500(self):
        """التحقق من أن قيم الفلاتر غير الرقمية لا تسبب 500 ValueError."""
        self.client.force_login(self.admin)
        for url in [
            f"{reverse('sale:sale_list')}?customer=abc&warehouse=xyz&salesman=bad",
            f"{reverse('purchase:purchase_list')}?supplier=abc&warehouse=xyz",
            f"{reverse('purchase:grn_list')}?supplier=abc&warehouse=xyz",
            f"{reverse('purchase:po_list')}?supplier=abc&warehouse=xyz",
        ]:
            res = self.client.get(url)
            assert res.status_code == 200, f"Unexpected status {res.status_code} for {url}"

    def test_bridge_agent_config_has_no_hardcoded_secret(self):
        """التحقق من خلو config.json من أي سر ثابت."""
        cfg_path = Path(settings.BASE_DIR) / "bridge_agent" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert cfg.get("agent_secret", "") == ""
        assert cfg.get("auto_discover_ip") is False
