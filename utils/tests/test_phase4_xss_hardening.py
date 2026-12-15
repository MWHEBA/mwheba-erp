# -*- coding: utf-8 -*-
from types import SimpleNamespace

from django.test import RequestFactory

from core.templatetags.custom_filters import format_code_badge
from core.templatetags.security_tags import script_nonce, style_nonce
from financial.templatetags.payment_status_tags import payment_actions_buttons
from utils.templatetags.utils_extras import product_badge


def test_security_tags_escape_nonce(settings):
    """التحقق من تمرير nonce عبر format_html بدون TypeError"""
    settings.DEBUG = False
    rf = RequestFactory()
    req = rf.get("/")
    req.csp_nonce = 'abc" onmouseover="alert(1)'
    ctx = {"request": req}

    s_out = str(script_nonce(ctx))
    st_out = str(style_nonce(ctx))
    assert 'nonce="abc&quot; onmouseover=&quot;alert(1)"' == s_out
    assert s_out == st_out


def test_payment_actions_buttons_format_html_join():
    """التحقق من توليد أزرار الدفعات عبر format_html_join"""
    payment = SimpleNamespace(id=42, can_edit=True, can_unpost=True, can_delete=True)
    user = SimpleNamespace(has_perm=lambda perm: perm == "financial.can_unpost_payments")

    html = str(payment_actions_buttons(payment, user))
    assert "editPayment(42)" in html
    assert "unpostPayment(42)" in html
    assert "showPaymentHistory(42)" in html
    assert "deletePayment(42)" in html


def test_format_code_badge_empty_and_product_badge():
    """التحقق من format_code_badge و product_badge"""
    assert str(format_code_badge(None)) == '<span class="text-muted">-</span>'
    assert "خدمة" in str(product_badge(SimpleNamespace(is_service=True, is_bundle=False)))
    assert "منتج مجمع" in str(product_badge(SimpleNamespace(is_service=False, is_bundle=True)))
    assert "منتج" in str(product_badge(SimpleNamespace(is_service=False, is_bundle=False)))
