# -*- coding: utf-8 -*-
"""
Contractor Progress Exceptions - استثناءات محرك مستخلصات مقاولي الباطن
"""
from django.core.exceptions import ValidationError


class MissingApprovalRuleError(ValidationError):
    """خطأ عدم وجود قاعدة اعتماد مالي مطابقة للمستخلص"""
    pass


class MutationTamperError(ValidationError):
    """خطأ اكتشاف تعديل مالي غير مصرح به على مستخلص معتمد أو قيد الاعتماد"""
    pass


class SequentialOrderError(ValidationError):
    """خطأ عدم الالتزام بالترتيب التسلسلي للمستخلصات لنفس العقد"""
    pass


class FinalSettlementComplianceError(ValidationError):
    """خطأ عدم استيفاء الشروط الإلزامية للمستخلص الختامي ومخالصة الضمان"""
    pass
