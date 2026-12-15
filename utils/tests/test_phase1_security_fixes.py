# -*- coding: utf-8 -*-
import json
import pickle
import ssl
import tarfile
import zipfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from core.services.backup_service import BackupService
from core.templatetags.custom_filters import format_code_badge, format_phone
from core.templatetags.pricing_filters import status_badge as pricing_status_badge
from financial.services.redis_cache_service import RedisFinancialCache
from utils.email_backend import SSLEmailBackend
from utils.templatetags.utils_extras import clean_print_notes, status_badge

User = get_user_model()


@pytest.mark.django_db
def test_register_api_requires_admin():
    """التحقق من قفل التسجيل الذاتي عبر API على غير الأدمن"""
    client = Client()
    url = reverse("users:api_register") if False else "/users/api/register/"
    resp = client.post(
        url,
        data=json.dumps({"username": "evil", "email": "e@e.com", "password": "Password123!"}),
        content_type="application/json",
    )
    assert resp.status_code in (401, 403)

    regular_user = User.objects.create_user(
        username="regular_p1", email="reg@p1.com", password="Password123!"
    )
    client.force_login(regular_user)
    resp_user = client.post(
        url,
        data=json.dumps({"username": "evil2", "email": "e2@e.com", "password": "Password123!"}),
        content_type="application/json",
    )
    assert resp_user.status_code == 403


@pytest.mark.django_db
def test_daftra_views_enforce_csrf_and_validate_domain():
    """التحقق من تفعيل CSRF ومنع نطاقات SSRF في مسارات دفترة"""
    admin = User.objects.create_user(
        username="daftra_admin_p1",
        email="admin@p1.com",
        password="Password123!",
        is_staff=True,
        is_superuser=True,
    )
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(admin)

    for path in ("/utils/daftra/sync-customers/", "/utils/daftra/sync-suppliers/", "/utils/daftra/test-connection/"):
        resp = csrf_client.post(path, data=json.dumps({}), content_type="application/json")
        assert resp.status_code == 403

    normal_client = Client()
    normal_client.force_login(admin)
    resp_ssrf = normal_client.post(
        "/utils/daftra/test-connection/",
        data=json.dumps({"domain": "127.0.0.1/evil#", "api_key": "dummy"}),
        content_type="application/json",
    )
    assert resp_ssrf.status_code == 400
    assert resp_ssrf.json()["success"] is False


def test_backup_restore_blocks_prefix_bypass_and_symlinks(tmp_path, settings):
    """التحقق من منع Zip/Tar Slip والروابط الرمزية عند الاستعادة"""
    media_root = tmp_path / "media"
    media_root.mkdir()
    settings.MEDIA_ROOT = str(media_root)

    svc = BackupService()
    svc.backup_dir = tmp_path / "backups"
    svc.backup_dir.mkdir()

    # 1. Zip prefix bypass: ../media_evil/pwn.txt
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../media_evil/pwn.txt", "pwned")

    with pytest.raises(Exception, match="Path traversal"):
        svc._restore_media_archive(evil_zip)

    # 2. Tar symlink attack
    evil_tar = tmp_path / "evil.tar"
    with tarfile.open(evil_tar, "w") as tf:
        info = tarfile.TarInfo(name="link.txt")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)

    with pytest.raises(Exception, match="Unsafe tar member"):
        svc._restore_media_archive(evil_tar)

    # 3. Full zip prefix bypass
    evil_full_zip = tmp_path / "full_evil.zip"
    with zipfile.ZipFile(evil_full_zip, "w") as zf:
        zf.writestr("../outside.txt", "pwned")

    with pytest.raises(Exception, match="Zip Slip"):
        svc._restore_full_zip_archive(evil_full_zip)


def test_template_tags_escape_and_sanitize_xss():
    """التحقق من منع XSS في شارات الحالة والأكواد وملاحظات الطباعة"""
    xss = '<img src=x onerror="alert(1)"><script>alert(1)</script>'

    assert "<script>" not in status_badge(xss)
    assert "&lt;script&gt;" in status_badge(xss)
    assert "<script>" not in pricing_status_badge(xss)
    assert "&lt;script&gt;" in pricing_status_badge(xss)
    assert "<script>" not in format_code_badge(xss)
    assert "&lt;script&gt;" in format_code_badge(xss)
    assert "<script>" not in format_phone(xss)

    notes = '<p class="text-muted"><b>ملاحظة</b><br><a onclick="alert(1)">x</a><script>evil()</script></p>'
    cleaned = str(clean_print_notes(notes))
    assert "<b>ملاحظة</b>" in cleaned
    assert "<script>" not in cleaned
    assert "evil()" not in cleaned
    assert "onclick" not in cleaned


def test_redis_cache_uses_json_and_handles_legacy_pickle():
    """التحقق من استبدال pickle بـ JSON وحذف المفاتيح القديمة بأمان"""
    cache_svc = RedisFinancialCache.__new__(RedisFinancialCache)
    cache_svc.key_prefix = "financial:"
    cache_svc.default_timeout = 3600
    cache_svc.redis_available = True

    payload = {
        "amount": Decimal("125.50"),
        "report_date": date(2026, 12, 15),
        "generated_at": datetime(2026, 12, 15, 4, 0, 0),
    }
    raw_bytes = cache_svc._serialize_data(payload)
    assert raw_bytes.lstrip().startswith(b"{")

    restored = cache_svc._deserialize_data(raw_bytes)
    assert restored["amount"] == Decimal("125.50")
    assert restored["report_date"] == date(2026, 12, 15)
    assert restored["generated_at"] == datetime(2026, 12, 15, 4, 0, 0)

    # محاكاة مفتاح قديم متخزن بـ pickle
    mock_redis = MagicMock()
    mock_redis.get.return_value = pickle.dumps({"amount": "10.00"})
    cache_svc.redis_client = mock_redis

    result = cache_svc.get("trial_balance", default="MISS", year=2026)
    assert result == "MISS"
    assert mock_redis.delete.called


def test_ssl_email_backend_verifies_by_default(settings):
    """التحقق من تفعيل فحص شهادة SSL افتراضياً في البريد"""
    settings.EMAIL_ALLOW_INSECURE_SSL = False
    ctx_default = SSLEmailBackend._get_ssl_context()
    assert ctx_default.verify_mode == ssl.CERT_REQUIRED
    assert ctx_default.check_hostname is True

    settings.EMAIL_ALLOW_INSECURE_SSL = True
    ctx_insecure = SSLEmailBackend._get_ssl_context()
    assert ctx_insecure.verify_mode == ssl.CERT_NONE
    assert ctx_insecure.check_hostname is False
