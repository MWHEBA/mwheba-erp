import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import RequestFactory, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from core.views.main_views import _sanitize_tab
from core.views.security_views import csrf_failure
from core.views.whatsapp_views import (
    whatsapp_cost_analytics_api,
    whatsapp_download_document_pdf,
    whatsapp_webhook_view,
)
from financial.models import JournalEntry

User = get_user_model()


@pytest.mark.django_db
class TestSecurityViewsFixes:
    """اختبارات إصلاح Open Redirect وإعدادات كوكي الـ CSRF."""

    def setup_method(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="sec_user", password="SecUserPass123!")

    @override_settings(CSRF_COOKIE_SECURE=True, CSRF_COOKIE_HTTPONLY=False, CSRF_COOKIE_SAMESITE="Lax")
    def test_csrf_failure_rejects_evil_referer_with_host_substring(self):
        """التحقق من رفض روابط Referer الخارجية حتى لو احتوت على اسم النطاق."""
        for evil_referer in [
            "https://evil.com/?testserver",
            "https://testserver.evil.com/phish",
            "//evil.com/path",
        ]:
            request = self.factory.post("/some-form/", HTTP_REFERER=evil_referer, HTTP_HOST="testserver")
            request.user = self.user
            response = csrf_failure(request, reason="CSRF failed")
            assert response.status_code == 302
            assert response["Location"] == "/"
            cookie = response.cookies["csrftoken"]
            assert cookie["secure"] is True
            assert cookie["httponly"] in ("", False)
            assert cookie["samesite"] == "Lax"

    def test_csrf_failure_allows_same_host_referer(self):
        """التحقق من السماح بالعودة لنفس النطاق الموثوق."""
        request = self.factory.post(
            "/some-form/",
            HTTP_REFERER="http://testserver/dashboard/",
            HTTP_HOST="testserver",
        )
        request.user = self.user
        response = csrf_failure(request, reason="CSRF failed")
        assert response.status_code == 302
        assert response["Location"] == "http://testserver/dashboard/"

    def test_sanitize_tab_blocks_invalid_values(self):
        """التحقق من تطهير معامل active_tab."""
        assert _sanitize_tab("general", "basic") == "general"
        assert _sanitize_tab("tab-1_main", "basic") == "tab-1_main"
        assert _sanitize_tab("https://evil.com", "basic") == "basic"
        assert _sanitize_tab("basic&next=https://evil.com", "basic") == "basic"
        assert _sanitize_tab("<script>alert(1)</script>", "basic") == "basic"

    @override_settings(CSRF_COOKIE_SECURE=False, CSRF_COOKIE_HTTPONLY=False, CSRF_COOKIE_SAMESITE="Lax")
    def test_csrf_failure_forces_secure_cookie_on_https_request(self):
        """التحقق من تفعيل secure على كوكي الـ CSRF عند وجود HTTPS حتى لو الإعداد الافتراضي False."""
        request = self.factory.post("/some-form/", secure=True, HTTP_HOST="testserver")
        request.user = self.user
        response = csrf_failure(request, reason="CSRF failed")
        assert response.cookies["csrftoken"]["secure"] is True


@pytest.mark.django_db
class TestWhatsAppViewsSecurityFixes:
    """اختبارات إصلاح XSS في أخطاء الـ PDF وقفل الـ Webhook."""

    def setup_method(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="wa_user", password="WaUserPass123!")

    def test_pdf_download_does_not_reflect_exception_or_html(self):
        """التحقق من أن أخطاء تحميل الـ PDF لا تعكس تفاصيل الاستثناء أو ترجع text/html."""
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        request = self.factory.get(
            "/api/whatsapp/pdf-download/",
            {"content_type_id": "1", "object_id": "<script>alert(1)</script>"},
        )
        request.user = self.user
        response = whatsapp_download_document_pdf(request)
        assert response.status_code == 400
        assert response["Content-Type"].startswith("text/plain")
        assert b"<script>" not in response.content

    def test_pdf_download_checks_permission_before_object_lookup(self):
        """التحقق من إرجاع 403 للمستخدم غير المصرح حتى لو المعرف غير موجود (منع Existence Oracle)."""
        ct = ContentType.objects.get_for_model(JournalEntry)
        request = self.factory.get(
            "/api/whatsapp/pdf-download/",
            {"content_type_id": str(ct.id), "object_id": "999999999"},
        )
        request.user = self.user
        response = whatsapp_download_document_pdf(request)
        assert response.status_code == 403
        assert response["Content-Type"].startswith("text/plain")

    @override_settings(WHATSAPP_APP_SECRET="")
    def test_webhook_post_fail_closed_when_app_secret_missing(self):
        """التحقق من رفض POST للـ Webhook عند غياب app_secret."""
        payload = json.dumps({"object": "whatsapp_business_account", "entry": []}).encode("utf-8")
        request = self.factory.post("/api/whatsapp/webhook/", data=payload, content_type="application/json")
        with patch("core.services.whatsapp_service.WhatsAppService.get_config", return_value={"app_secret": ""}):
            response = whatsapp_webhook_view(request)
        assert response.status_code == 403

    def test_webhook_get_challenge_sets_nosniff_and_utf8_text_plain(self):
        """التحقق من ترويسات الأمان في استجابة تحدي Meta Webhook."""
        request = self.factory.get(
            "/api/whatsapp/webhook/",
            {"hub.mode": "subscribe", "hub.verify_token": "verify_tok", "hub.challenge": "12345"},
        )
        with patch("core.models.SystemSetting.get_setting", return_value="verify_tok"):
            response = whatsapp_webhook_view(request)
        assert response.status_code == 200
        assert response["Content-Type"] == "text/plain; charset=utf-8"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert response.content == b"12345"

    def test_webhook_post_accepts_valid_hmac(self):
        """التحقق من قبول الطلب الموقع بشكل سليم."""
        payload = json.dumps({"object": "whatsapp_business_account", "entry": []}).encode("utf-8")
        secret = "unit_test_secret"
        sig = "sha256=" + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
        request = self.factory.post(
            "/api/whatsapp/webhook/",
            data=payload,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=sig,
        )
        with (
            patch("core.services.whatsapp_service.WhatsAppService.get_config", return_value={"app_secret": secret}),
            patch("core.services.whatsapp_service.WhatsAppService.verify_webhook_signature", return_value=True),
        ):
            response = whatsapp_webhook_view(request)
        assert response.status_code == 200


@pytest.mark.django_db
class TestApiViewSetsSecurityFixes:
    """اختبارات إصلاح PurchaseViewSet.recent و JournalEntryViewSet.post_entry."""

    def setup_method(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            username="api_admin_sec",
            email="api_admin_sec@test.local",
            password="ApiAdminPass123!",
            is_staff=True,
            is_superuser=True,
        )
        self.viewer = User.objects.create_user(
            username="api_viewer_sec",
            email="api_viewer_sec@test.local",
            password="ApiViewerPass123!",
        )
        ct = ContentType.objects.get_for_model(JournalEntry)
        view_perm = Permission.objects.get(content_type=ct, codename="view_journalentry")
        self.viewer.user_permissions.add(view_perm)

    def test_purchase_recent_handles_invalid_and_huge_limit(self):
        """التحقق من معالجة قيم limit غير الرقمية أو الضخمة بدون خطأ 500."""
        self.client.force_authenticate(user=self.admin)
        for bad_limit in ["abc", "-5", "999999"]:
            res = self.client.get(f"/api/purchases/recent/?limit={bad_limit}")
            assert res.status_code == 200

    def test_journal_entry_post_requires_change_permission_and_validates_entry(self):
        """التحقق من أن ترحيل القيد عبر API يتطلب صلاحية التعديل ويمر بالترحيل الرسمي."""
        entry = JournalEntry.objects.create(
            number="JE-TEST-SEC-001",
            description="Unbalanced draft",
            status="draft",
            created_by=self.admin,
        )

        # مستخدم يملك view فقط -> 403
        self.client.force_authenticate(user=self.viewer)
        res_forbidden = self.client.post(f"/api/journal-entries/{entry.pk}/post_entry/")
        assert res_forbidden.status_code == 403

        # مشرف يحاول ترحيل قيد غير متوازن/غير صالح -> 400 وليس ترحيل مباشر
        self.client.force_authenticate(user=self.admin)
        res_bad = self.client.post(f"/api/journal-entries/{entry.pk}/post_entry/")
        assert res_bad.status_code == 400
        entry.refresh_from_db()
        assert entry.status == "draft"


@pytest.mark.django_db
class TestWhatsAppCostAnalyticsInputValidation:
    """اختبارات التحقق من معاملات account_id و days في تحليلات التكلفة."""

    def setup_method(self):
        self.factory = RequestFactory()
        self.staff = User.objects.create_user(
            username="wa_cost_staff",
            email="wa_cost_staff@test.local",
            password="WaCostPass123!",
            is_staff=True,
        )

    def test_cost_analytics_rejects_invalid_account_id_and_clamps_days(self):
        """التحقق من رفض account_id غير الرقمي بـ 400 وحصر days بدون 500."""
        bad_req = self.factory.get("/api/whatsapp/cost-analytics/", {"account_id": "abc"})
        bad_req.user = self.staff
        bad_res = whatsapp_cost_analytics_api(bad_req)
        assert bad_res.status_code == 400

        huge_req = self.factory.get("/api/whatsapp/cost-analytics/", {"days": "999999"})
        huge_req.user = self.staff
        with patch("core.services.whatsapp_cost_service.WhatsAppCostService.get_cost_analytics_summary", return_value={}) as mock_summary:
            ok_res = whatsapp_cost_analytics_api(huge_req)
        assert ok_res.status_code == 200
        mock_summary.assert_called_once_with(account_id=None, days=365)
