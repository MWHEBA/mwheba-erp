# -*- coding: utf-8 -*-
import re
from decimal import Decimal, InvalidOperation


def parse_decimal_input(
    raw,
    default: str = "0.00",
    min_val: Decimal | None = Decimal("0.00"),
    max_val: Decimal | None = None,
    allow_zero: bool = True,
) -> Decimal:
    """تحويل والتحقق من المدخلات العشرية مع منع القيم السالبة وغير المنتهية."""
    raw_val = default if raw in (None, "") else raw
    try:
        val = Decimal(str(raw_val).strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("قيمة رقمية غير صالحة.") from exc

    if not val.is_finite():
        raise ValueError("القيمة الرقمية غير منتهية.")
    if min_val is not None and val < min_val:
        raise ValueError("القيمة أقل من الحد المسموح.")
    if not allow_zero and val <= Decimal("0.00"):
        raise ValueError("يجب أن تكون القيمة أكبر من صفر.")
    if max_val is not None and val > max_val:
        raise ValueError("القيمة تتجاوز الحد الأقصى المسموح.")
    return val


def sanitize_filename_segment(value, fallback: str = "export") -> str:
    """تنظيف مقطع اسم الملف قبل وضعه في ترويسة Content-Disposition."""
    cleaned = re.sub(r"[^A-Za-z0-9_\-]+", "_", str(value or "")).strip("_")
    return cleaned or fallback


def format_validation_error(exc: Exception) -> str:
    """تنسيق رسائل ValidationError كنص عربي نظيف بدون أقواس قوائم أو قواميس Python."""
    if hasattr(exc, "message_dict") and exc.message_dict:
        parts = []
        for msgs in exc.message_dict.values():
            parts.extend(str(m) for m in msgs)
        return " ".join(parts).strip()
    if hasattr(exc, "messages") and exc.messages:
        return " ".join(str(m) for m in exc.messages).strip()
    return str(exc)
