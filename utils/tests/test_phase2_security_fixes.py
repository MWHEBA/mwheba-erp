# -*- coding: utf-8 -*-
import base64
import hashlib
import hmac
import json
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory
from django.urls import reverse

from core.views.security_views import security_incident_report

User = get_user_model()


@pytest.mark.django_db
def test_whatsapp_webhook_rejects_missing_and_invalid_signature():
    """التحقق من رفض Webhook بدون توقيع أو بتوقيع خاطئ عند وجود app_secret"""
    client = Client()
    url = reverse("core:whatsapp_webhook")
    payload = json.dumps({"entry": []})

    with patch("core.views.whatsapp_views.WhatsAppService.get_config", return_value={"app_secret": "test_secret_123"}):
        # 1. توقيع مفقود
        resp_missing = client.post(url, data=payload, content_type="application/json")
        assert resp_missing.status_code == 403

        # 2. توقيع مزور
        resp_invalid = client.post(
            url,
            data=payload,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256="sha256=deadbeef",
        )
        assert resp_invalid.status_code == 403


@pytest.mark.django_db
def test_whatsapp_data_deletion_verifies_signed_request():
    """التحقق من فحص توقيع Meta signed_request قبل قبول طلب حذف البيانات"""
    client = Client()
    url = reverse("core:whatsapp_data_deletion_callback")
    secret = "meta_app_secret_xyz"

    with patch("core.views.whatsapp_views.WhatsAppService.get_config", return_value={"app_secret": secret}):
        # 1. بدون signed_request
        assert client.post(url, data={}).status_code == 403

        # 2. توقيع مزور
        assert client.post(url, data={"signed_request": "bad.payload"}).status_code == 403

        # 3. توقيع صحيح HMAC-SHA256
        payload_b64 = base64.urlsafe_b64encode(json.dumps({"user_id": "123"}).encode()).decode().rstrip("=")
        sig = hmac.new(secret.encode(), payload_b64.encode(), hashlib.sha256).digest()
        sig_b64 = base64.urlsafe_b64encode(sig).decode().rstrip("=")
        signed_req = f"{sig_b64}.{payload_b64}"

        resp_ok = client.post(url, data={"signed_request": signed_req})
        assert resp_ok.status_code == 200
        body = resp_ok.json()
        assert body["confirmation_code"].startswith("DEL_")
        assert body["confirmation_code"] in body["url"]


@pytest.mark.django_db
def test_csp_report_handler_enforces_size_limit():
    """التحقق من منع إغراق csp_report_handler بحمولات كبيرة"""
    client = Client()
    url = reverse("core:csp_report")

    oversized = json.dumps({"csp-report": {"blocked-uri": "x" * 9000}})
    assert client.post(url, data=oversized, content_type="application/json").status_code == 413

    valid = json.dumps({"csp-report": {"violated-directive": "script-src", "blocked-uri": "inline"}})
    assert client.post(url, data=valid, content_type="application/json").status_code == 204


@pytest.mark.django_db
def test_security_incident_report_requires_auth_and_size_limit():
    """التحقق من فرض المصادقة وحد الحجم على security_incident_report"""
    rf = RequestFactory()
    user = User.objects.create_user(username="sec_p2", email="sec@p2.com", password="Password123!")

    # بدون تسجيل دخول -> تحويل لصفحة الدخول (302)
    from django.contrib.auth.models import AnonymousUser
    req_anon = rf.post("/core/api/security-incident/", data=b"{}", content_type="application/json")
    req_anon.user = AnonymousUser()
    assert security_incident_report(req_anon).status_code == 302

    # حمولة أكبر من 4096 بايت -> 413
    req_big = rf.post(
        "/core/api/security-incident/",
        data=json.dumps({"description": "x" * 5000}).encode(),
        content_type="application/json",
    )
    req_big.user = user
    assert security_incident_report(req_big).status_code == 413

    # طلب صالح -> 200
    req_ok = rf.post(
        "/core/api/security-incident/",
        data=json.dumps({"type": "CSP_ALERT", "description": "test", "severity": "high"}).encode(),
        content_type="application/json",
    )
    req_ok.user = user
    assert security_incident_report(req_ok).status_code == 200
