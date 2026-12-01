import pytest
from datetime import date, time
from decimal import Decimal
from django.contrib.auth.models import Permission
from django.test import Client, RequestFactory
from django.urls import reverse

from core.context_processors import notifications as notifications_context_processor
from core.models import Notification
from hr.models import (
    Department,
    Employee,
    JobTitle,
    Leave,
    LeaveBalance,
    LeaveType,
    PermissionRequest,
    PermissionType,
)
from users.models import User


def _setup_hr_actors(suffix=""):
    admin = User.objects.create_superuser(
        username=f"admin_e2e_{suffix}",
        email=f"admin_e2e_{suffix}@example.com",
        password="p",
    )
    hr_user = User.objects.create_user(
        username=f"hr_e2e_{suffix}",
        email=f"hr_e2e_{suffix}@example.com",
        password="p",
    )
    emp_user = User.objects.create_user(
        username=f"emp_e2e_{suffix}",
        email=f"emp_e2e_{suffix}@example.com",
        password="p",
    )

    perms = Permission.objects.filter(
        content_type__app_label="hr",
        codename__in=["can_approve_leaves", "can_approve_permissions", "can_manage_employees"],
    )
    hr_user.user_permissions.add(*perms)

    dept = Department.objects.create(name_ar=f"الموارد_{suffix}", code=f"DEP_{suffix}")
    job = JobTitle.objects.create(title_ar=f"محاسب_{suffix}", code=f"JOB_{suffix}", department=dept)
    emp = Employee.objects.create(
        user=emp_user,
        employee_number=f"E2E_{suffix}",
        name="موظف تجريبي",
        national_id=f"999000000000{suffix[:2].ljust(2, '1')}",
        birth_date=date(1992, 5, 1),
        gender="male",
        marital_status="single",
        department=dept,
        job_title=job,
        status="active",
        hire_date=date(2021, 1, 1),
        created_by=admin,
    )
    return admin, hr_user, emp_user, emp


@pytest.mark.django_db
def test_leave_approve_and_reject_views_send_notifications_without_notifying_reviewer():
    _, hr_user, emp_user, emp = _setup_hr_actors("11")
    leave_type = LeaveType.objects.create(
        name_ar="إجازة اعتيادية",
        code="ANN_E2E",
        category="annual",
        max_days_per_year=21,
    )
    LeaveBalance.objects.create(
        employee=emp,
        leave_type=leave_type,
        year=date.today().year,
        total_days=21,
        accrued_days=21,
        used_days=0,
        remaining_days=21,
    )

    leave1 = Leave.objects.create(
        employee=emp,
        leave_type=leave_type,
        start_date=date.today(),
        end_date=date.today(),
        days_count=1,
        reason="ظرف طارئ",
        status="pending",
    )
    leave2 = Leave.objects.create(
        employee=emp,
        leave_type=leave_type,
        start_date=date.today(),
        end_date=date.today(),
        days_count=1,
        reason="إجازة أخرى",
        status="pending",
    )

    hr_client = Client()
    hr_client.force_login(hr_user)

    res_approve = hr_client.post(
        reverse("hr:leave_approve", kwargs={"pk": leave1.pk}),
        {"review_notes": "بالتوفيق"},
    )
    assert res_approve.status_code == 200
    assert res_approve.json()["success"] is True

    emp_approve_notif = Notification.objects.filter(
        user=emp_user,
        type="hr_leave_request",
        title="تم اعتماد طلب الإجازة",
        link_url=f"/hr/leaves/{leave1.pk}/",
    ).first()
    assert emp_approve_notif is not None
    assert "بالتوفيق" in emp_approve_notif.message

    res_reject = hr_client.post(
        reverse("hr:leave_reject", kwargs={"pk": leave2.pk}),
        {"review_notes": "ضغط العمل حالياً"},
    )
    assert res_reject.status_code == 200
    assert res_reject.json()["success"] is True

    emp_reject_notif = Notification.objects.filter(
        user=emp_user,
        type="hr_leave_request",
        title="تم رفض طلب الإجازة",
        link_url=f"/hr/leaves/{leave2.pk}/",
    ).first()
    assert emp_reject_notif is not None
    assert "ضغط العمل حالياً" in emp_reject_notif.message

    # المراجع اللي رفض الطلب ما يوصلوش إشعار "تم رفض إجازة" عن نفسه
    assert not Notification.objects.filter(
        user=hr_user,
        type="hr_leave_request",
        title="تم رفض إجازة",
        link_url=f"/hr/leaves/{leave2.pk}/",
    ).exists()


@pytest.mark.django_db
def test_permission_approve_and_reject_views_send_notifications_without_notifying_reviewer():
    _, hr_user, emp_user, emp = _setup_hr_actors("22")
    perm_type = PermissionType.objects.create(
        name_ar="إذن انصراف مبكر",
        code="EARLY_E2E",
        max_hours_per_request=Decimal("4.00"),
        is_active=True,
    )

    perm1 = PermissionRequest.objects.create(
        employee=emp,
        permission_type=perm_type,
        date=date.today(),
        start_time=time(14, 0),
        end_time=time(15, 0),
        duration_hours=Decimal("1.00"),
        reason="موعد طبي",
        requested_by=emp_user,
        status="pending",
    )
    perm2 = PermissionRequest.objects.create(
        employee=emp,
        permission_type=perm_type,
        date=date.today(),
        start_time=time(15, 0),
        end_time=time(16, 0),
        duration_hours=Decimal("1.00"),
        reason="مشوار خاص",
        requested_by=emp_user,
        status="pending",
    )

    hr_client = Client()
    hr_client.force_login(hr_user)

    res_approve = hr_client.post(
        reverse("hr:permission_approve", kwargs={"pk": perm1.pk}),
        {"review_notes": "موافق"},
    )
    assert res_approve.status_code == 200
    assert res_approve.json()["success"] is True

    emp_approve_notif = Notification.objects.filter(
        user=emp_user,
        type="hr_attendance",
        title="تم اعتماد طلب الإذن",
        link_url=f"/hr/permissions/{perm1.pk}/",
    ).first()
    assert emp_approve_notif is not None
    assert "موافق" in emp_approve_notif.message

    res_reject = hr_client.post(
        reverse("hr:permission_reject", kwargs={"pk": perm2.pk}),
        {"review_notes": "عدم توفر بديل"},
    )
    assert res_reject.status_code == 200
    assert res_reject.json()["success"] is True

    emp_reject_notif = Notification.objects.filter(
        user=emp_user,
        type="hr_attendance",
        title="تم رفض طلب الإذن",
        link_url=f"/hr/permissions/{perm2.pk}/",
    ).first()
    assert emp_reject_notif is not None
    assert "عدم توفر بديل" in emp_reject_notif.message

    # المراجع اللي رفض الإذن ما يوصلوش إشعار "تم رفض إذن" عن نفسه
    assert not Notification.objects.filter(
        user=hr_user,
        type="hr_attendance",
        title="تم رفض إذن",
        link_url=f"/hr/permissions/{perm2.pk}/",
    ).exists()


@pytest.mark.django_db
def test_notifications_context_processor_list_view_and_api_end_to_end():
    _, hr_user, emp_user, emp = _setup_hr_actors("33")
    leave_type = LeaveType.objects.create(
        name_ar="إجازة عارضة",
        code="EMG_E2E",
        category="exceptional",
        max_days_per_year=7,
    )
    perm_type = PermissionType.objects.create(
        name_ar="إذن شخصي",
        code="PRS_E2E",
        max_hours_per_request=Decimal("4.00"),
        is_active=True,
    )

    leave = Leave.objects.create(
        employee=emp,
        leave_type=leave_type,
        start_date=date.today(),
        end_date=date.today(),
        days_count=1,
        reason="ظرف عائلي",
        status="pending",
    )
    perm = PermissionRequest.objects.create(
        employee=emp,
        permission_type=perm_type,
        date=date.today(),
        start_time=time(10, 0),
        end_time=time(11, 0),
        duration_hours=Decimal("1.00"),
        reason="إجراء بنكي",
        requested_by=emp_user,
        status="pending",
    )

    hr_client = Client()
    hr_client.force_login(hr_user)
    hr_client.post(reverse("hr:leave_approve", kwargs={"pk": leave.pk}))
    hr_client.post(reverse("hr:permission_reject", kwargs={"pk": perm.pk}), {"review_notes": "اجتماع مهم"})

    # 1. Context Processor يرجع model instances + unread_notifications_count
    rf = RequestFactory()
    req = rf.get("/")
    req.user = emp_user
    ctx = notifications_context_processor(req)
    assert ctx["unread_notifications_count"] == 4
    assert len(ctx["notifications"]) == 4
    assert all(isinstance(item, Notification) for item in ctx["notifications"])
    assert any(item.get_link_url() == f"/hr/leaves/{leave.pk}/" for item in ctx["notifications"])
    assert any(item.get_link_url() == f"/hr/permissions/{perm.pk}/" for item in ctx["notifications"])

    # 1b. صفحة عادية ترندر header.html تأخذ الإشعارات فعلياً من context_processors في settings.py
    emp_client = Client()
    emp_client.force_login(emp_user)
    res_leave_page = emp_client.get(reverse("hr:leave_detail", kwargs={"pk": leave.pk}))
    assert res_leave_page.status_code == 200
    assert res_leave_page.context["unread_notifications_count"] == 4
    leave_page_html = res_leave_page.content.decode("utf-8")
    assert "تم اعتماد طلب الإجازة" in leave_page_html
    assert "تم رفض طلب الإذن" in leave_page_html
    assert "notification-header-badge" in leave_page_html

    # 2. صفحة /notifications/ وفلاترها

    res_list = emp_client.get(reverse("core:notifications_list"))
    assert res_list.status_code == 200
    body = res_list.content.decode("utf-8")
    assert "تم اعتماد طلب الإجازة" in body
    assert "تم رفض طلب الإذن" in body
    assert res_list.context["total_count"] == 4
    assert res_list.context["unread_count"] == 4
    assert res_list.context["filtered_count"] == 4
    assert len(res_list.context["unread_notifications"]) == 4

    res_leave_filter = emp_client.get(reverse("core:notifications_list"), {"filter": "unread", "type": "hr_leave_request"})
    assert res_leave_filter.status_code == 200
    assert res_leave_filter.context["filtered_count"] == 2
    assert all(n.type == "hr_leave_request" for n in res_leave_filter.context["unread_notifications"])
    assert "تم رفض طلب الإذن" not in [n.title for n in res_leave_filter.context["unread_notifications"]]
    assert "تم اعتماد طلب الإجازة" in res_leave_filter.content.decode("utf-8")

    res_perm_filter = emp_client.get(reverse("core:notifications_list"), {"filter": "unread", "type": "hr_attendance"})
    assert res_perm_filter.status_code == 200
    assert res_perm_filter.context["filtered_count"] == 2
    assert "تم رفض طلب الإذن" in res_perm_filter.content.decode("utf-8")

    # فلتر ?filter=read في صفحة /notifications/ لا يمسح header_notifications ولا unread_notifications_count
    res_read_filter = emp_client.get(reverse("core:notifications_list"), {"filter": "read"})
    assert res_read_filter.status_code == 200
    assert res_read_filter.context["filtered_count"] == 0
    assert res_read_filter.context["unread_notifications_count"] == 4
    assert len(res_read_filter.context["header_notifications"]) == 4

    # 3. API endpoints: count, recent, mark-read
    res_count = emp_client.get(reverse("core:notifications_count"))
    assert res_count.status_code == 200
    assert res_count.json() == {"success": True, "count": 4}

    res_recent = emp_client.get(reverse("core:notifications_recent"))
    assert res_recent.status_code == 200
    recent_data = res_recent.json()
    assert recent_data["success"] is True
    assert recent_data["count"] == 4
    assert len(recent_data["notifications"]) == 4
    assert any(
        n["title"] == "تم اعتماد طلب الإجازة" and n["link_url"] == f"/hr/leaves/{leave.pk}/"
        for n in recent_data["notifications"]
    )

    target_notif = Notification.objects.get(
        user=emp_user,
        title="تم اعتماد طلب الإجازة",
        link_url=f"/hr/leaves/{leave.pk}/",
    )
    res_mark = emp_client.post(reverse("core:mark_notification_read", kwargs={"notification_id": target_notif.pk}))
    assert res_mark.status_code == 200
    mark_data = res_mark.json()
    assert mark_data["success"] is True
    assert mark_data["redirect_url"] == f"/hr/leaves/{leave.pk}/"

    res_count_after = emp_client.get(reverse("core:notifications_count"))
    assert res_count_after.json()["count"] == 3


@pytest.mark.django_db
def test_user_with_only_can_approve_permissions_can_approve_and_reject():
    """مستخدم يملك hr.can_approve_permissions فقط (بدون can_manage_employees) يعتمد ويرفض الإذن ويصل إشعار للموظف"""
    admin, _, emp_user, emp = _setup_hr_actors("44")
    perm_approver = User.objects.create_user(
        username="perm_only_approver",
        email="perm_only@example.com",
        password="p",
    )
    only_perm = Permission.objects.get(
        content_type__app_label="hr",
        codename="can_approve_permissions",
    )
    perm_approver.user_permissions.add(only_perm)

    perm_type = PermissionType.objects.create(
        name_ar="إذن مسائي",
        code="EVE_E2E",
        max_hours_per_request=Decimal("4.00"),
        is_active=True,
    )
    p1 = PermissionRequest.objects.create(
        employee=emp,
        permission_type=perm_type,
        date=date.today(),
        start_time=time(13, 0),
        end_time=time(14, 0),
        duration_hours=Decimal("1.00"),
        reason="سبب 1",
        requested_by=emp_user,
        status="pending",
    )
    p2 = PermissionRequest.objects.create(
        employee=emp,
        permission_type=perm_type,
        date=date.today(),
        start_time=time(14, 0),
        end_time=time(15, 0),
        duration_hours=Decimal("1.00"),
        reason="سبب 2",
        requested_by=emp_user,
        status="pending",
    )

    approver_client = Client()
    approver_client.force_login(perm_approver)

    res1 = approver_client.post(reverse("hr:permission_approve", kwargs={"pk": p1.pk}))
    assert res1.status_code == 200
    assert res1.json()["success"] is True

    res2 = approver_client.post(
        reverse("hr:permission_reject", kwargs={"pk": p2.pk}),
        {"review_notes": "غير متاح"},
    )
    assert res2.status_code == 200
    assert res2.json()["success"] is True

    assert Notification.objects.filter(
        user=emp_user, title="تم اعتماد طلب الإذن", link_url=f"/hr/permissions/{p1.pk}/"
    ).exists()
    assert Notification.objects.filter(
        user=emp_user, title="تم رفض طلب الإذن", link_url=f"/hr/permissions/{p2.pk}/"
    ).exists()


@pytest.mark.django_db
def test_email_notifications_enabled_by_default_for_new_employee_preferences():
    """عند إنشاء تفضيلات جديدة تلقائياً يتم تفعيل notify_email وإرسال الإيميل لبريد المستخدم"""
    from django.core import mail

    _, hr_user, emp_user, emp = _setup_hr_actors("55")
    leave_type = LeaveType.objects.create(
        name_ar="إجازة اعتيادية",
        code="ANN_MAIL",
        category="exceptional",
        max_days_per_year=7,
    )
    leave = Leave.objects.create(
        employee=emp,
        leave_type=leave_type,
        start_date=date.today(),
        end_date=date.today(),
        days_count=1,
        reason="ظرف عائلي",
        status="pending",
    )

    mail.outbox.clear()
    hr_client = Client()
    hr_client.force_login(hr_user)
    res = hr_client.post(reverse("hr:leave_approve", kwargs={"pk": leave.pk}))
    assert res.status_code == 200

    assert any(
        emp_user.email in msg.to and "تم اعتماد طلب الإجازة" in msg.subject
        for msg in mail.outbox
    )


@pytest.mark.django_db
def test_notification_service_uses_db_smtp_settings_when_configured(monkeypatch):
    """التحقق من أن NotificationService يستخدم إعدادات SMTP من SystemSetting لو مكتملة بالباسورد"""
    from django.core import mail
    from django.core.mail import get_connection
    from core.models import SystemSetting
    from core.services.notification_service import NotificationService

    for k, v in {
        "email_host": "smtp.custom-db.local",
        "email_port": "587",
        "email_username": "hr@custom-db.local",
        "email_password": "secret-db-password",
        "email_encryption": "tls",
        "email_from": "noreply@custom-db.local",
    }.items():
        SystemSetting.objects.update_or_create(key=k, defaults={"value": v, "is_active": True})

    locmem_conn = get_connection("django.core.mail.backends.locmem.EmailBackend")
    monkeypatch.setattr("utils.email_utils.get_email_connection", lambda: locmem_conn)

    _, _, emp_user, _ = _setup_hr_actors("66")
    mail.outbox.clear()
    ok = NotificationService._send_email_notification(
        user=emp_user,
        title="اختبار إعدادات الداتابيز",
        message="رسالة اختبارية",
        email=emp_user.email,
        notification_type="hr_leave_request",
    )
    assert ok is True
    assert len(mail.outbox) == 1
    assert mail.outbox[0].from_email == "noreply@custom-db.local"
    assert emp_user.email in mail.outbox[0].to
