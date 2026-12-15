# -*- coding: utf-8 -*-
import hashlib
from django.test import RequestFactory

from core.middleware.csrf_protection import EnhancedCSRFMiddleware


def test_csrf_middleware_blocks_ip_spoofing_and_uses_unknown_fallback(settings):
    """التحقق من عدم الوثوق بهيدرز البروكسي إلا من TRUSTED_PROXIES واستبدال 0.0.0.0 بـ unknown"""
    mw = EnhancedCSRFMiddleware(lambda r: None)
    rf = RequestFactory()

    # 1. طلب مباشر من IP غير موثوق كبروكسي مع محاولة تزوير X-Forwarded-For
    settings.TRUSTED_PROXIES = ["10.0.0.1"]
    req_spoof = rf.get(
        "/",
        REMOTE_ADDR="203.0.113.50",
        HTTP_X_FORWARDED_FOR="198.51.100.99",
        HTTP_CF_CONNECTING_IP="198.51.100.88",
    )
    assert mw.get_client_ip(req_spoof) == "203.0.113.50"

    # 2. طلب قادم عبر بروكسي موثوق
    req_trusted = rf.get(
        "/",
        REMOTE_ADDR="10.0.0.1",
        HTTP_X_FORWARDED_FOR="198.51.100.77, 10.0.0.1",
    )
    assert mw.get_client_ip(req_trusted) == "198.51.100.77"

    # 3. غياب REMOTE_ADDR يرجع unknown بدلاً من 0.0.0.0
    req_empty = rf.get("/")
    req_empty.META.pop("REMOTE_ADDR", None)
    assert mw.get_client_ip(req_empty) == "unknown"


def test_hibp_sha1_usedforsecurity_false():
    """التحقق من عمل SHA-1 لبروتوكول HIBP مع usedforsecurity=False"""
    digest = hashlib.sha1(b"password123", usedforsecurity=False).hexdigest().upper()
    assert len(digest) == 40
