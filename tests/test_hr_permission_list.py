import pytest
from datetime import date
from decimal import Decimal
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.test import Client
from hr.models import Department, Employee, JobTitle, PermissionRequest, PermissionType
from users.models import User


def _create_employee(user, emp_num, national_id, dept, job, created_by):
    return Employee.objects.create(
        user=user,
        employee_number=emp_num,
        name="موظف اختبار",
        national_id=national_id,
        birth_date=date(1990, 1, 1),
        gender="male",
        marital_status="single",
        department=dept,
        job_title=job,
        status="active",
        hire_date=date(2020, 1, 1),
        created_by=created_by,
    )


@pytest.mark.django_db
def test_permission_list_view():
    user = User.objects.create_superuser(
        username="admin_perm",
        email="admin_perm@example.com",
        password="password123"
    )
    PermissionType.objects.create(name_ar="إذن شخصي", code="PERSONAL")

    client = Client()
    client.force_login(user)

    url = reverse("hr:permission_list")
    response = client.get(url, follow=True)
    assert response.status_code == 200
    assert "إذن شخصي" in response.content.decode("utf-8")


@pytest.mark.django_db
def test_permission_request_self_service_employee():
    """موظف عادي بدون صلاحيات HR يقدر يفتح تسجيل إذن ويقدم لنفسه، وممنوع يقدم لغيره"""
    admin = User.objects.create_superuser(username="admin_ss", email="admin_ss@example.com", password="p")
    emp_user = User.objects.create_user(username="emp_self", email="emp_self@example.com", password="p")
    other_user = User.objects.create_user(username="emp_other", email="emp_other@example.com", password="p")

    dept = Department.objects.create(name_ar="المبيعات", code="SLS")
    job = JobTitle.objects.create(title_ar="موظف", code="STF", department=dept)
    emp = _create_employee(emp_user, "EMP101", "11111111111111", dept, job, admin)
    other_emp = _create_employee(other_user, "EMP102", "22222222222222", dept, job, admin)
    perm_type = PermissionType.objects.create(
        name_ar="إذن شخصي", code="PERSONAL_SS", max_hours_per_request=Decimal("4.00"), is_active=True
    )

    client = Client()
    client.force_login(emp_user)

    # GET صفحة تسجيل إذن
    res_get = client.get(reverse("hr:permission_request"))
    assert res_get.status_code == 200

    # POST لنفسه (حتى لو حاول يبعت is_deduction_exempt=True) -> ينجح مع تجاهل الإعفاء
    res_post = client.post(
        reverse("hr:permission_request"),
        data={
            "employee": emp.pk,
            "permission_type": perm_type.pk,
            "date": date.today().isoformat(),
            "start_time": "09:00",
            "end_time": "10:00",
            "reason": "ظرف شخصي",
            "is_deduction_exempt": "on",
            "deduction_hours": "0",
        },
    )
    assert res_post.status_code == 302
    created_perm = PermissionRequest.objects.get(employee=emp, permission_type=perm_type)
    assert created_perm.is_deduction_exempt is False

    # POST لموظف آخر -> مرفوض (form validation يقيد الموظف لنفسه فقط)
    res_other = client.post(
        reverse("hr:permission_request"),
        data={
            "employee": other_emp.pk,
            "permission_type": perm_type.pk,
            "date": date.today().isoformat(),
            "start_time": "09:00",
            "end_time": "10:00",
            "reason": "محاولة لغيره",
        },
    )
    assert res_other.status_code == 200
    assert not PermissionRequest.objects.filter(employee=other_emp).exists()

    # AJAX quota لنفسه -> 200، ولغيره -> 403
    q_self = client.get(reverse("hr:permission_quota_ajax"), {"employee_id": emp.pk})
    assert q_self.status_code == 200
    q_other = client.get(reverse("hr:permission_quota_ajax"), {"employee_id": other_emp.pk})
    assert q_other.status_code == 403


@pytest.mark.django_db
def test_permission_request_with_add_permission_only():
    """مستخدم معاه hr.add_permissionrequest بدون hr.view_employee يقدر يضيف إذن لأي موظف"""
    admin = User.objects.create_superuser(username="admin_perm2", email="admin_perm2@example.com", password="p")
    perm_clerk = User.objects.create_user(username="perm_clerk", email="perm_clerk@example.com", password="p")
    add_perm = Permission.objects.get(codename="add_permissionrequest", content_type__app_label="hr")
    perm_clerk.user_permissions.add(add_perm)

    dept = Department.objects.create(name_ar="الإدارة", code="ADM")
    job = JobTitle.objects.create(title_ar="أخصائي", code="SPC", department=dept)
    target_user = User.objects.create_user(username="target_emp", email="target_emp@example.com", password="p")
    target_emp = _create_employee(target_user, "EMP201", "33333333333333", dept, job, admin)
    perm_type = PermissionType.objects.create(
        name_ar="تأخير", code="LATE_T", max_hours_per_request=Decimal("4.00"), is_active=True
    )

    client = Client()
    client.force_login(perm_clerk)

    res_get = client.get(reverse("hr:permission_request"))
    assert res_get.status_code == 200

    res_post = client.post(
        reverse("hr:permission_request"),
        data={
            "employee": target_emp.pk,
            "permission_type": perm_type.pk,
            "date": date.today().isoformat(),
            "start_time": "09:00",
            "end_time": "10:00",
            "reason": "إذن عمل",
        },
    )
    assert res_post.status_code == 302
    assert PermissionRequest.objects.filter(employee=target_emp, permission_type=perm_type).exists()

    q_res = client.get(reverse("hr:permission_quota_ajax"), {"employee_id": target_emp.pk})
    assert q_res.status_code == 200


@pytest.mark.django_db
def test_permission_request_denied_for_unlinked_user_without_perm():
    """مستخدم غير مربوط بموظف ومعندوش صلاحية أذونات -> 403"""
    plain_user = User.objects.create_user(username="plain_user", email="plain@example.com", password="p")
    client = Client()
    client.force_login(plain_user)

    res_get = client.get(reverse("hr:permission_request"))
    assert res_get.status_code == 403
