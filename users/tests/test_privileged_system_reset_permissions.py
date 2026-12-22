# -*- coding: utf-8 -*-
import json
import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import Client, override_settings
from django.urls import reverse

from core.services.system_reset_service import SystemResetService
from governance.models import AuditTrail
from users.backends import EmailOrUsernameModelBackend
from users.forms import RoleForm, UserRoleForm
from users.models import Role
from users.services.permission_service import PermissionService

User = get_user_model()


@pytest.mark.django_db
class TestPrivilegedSystemResetPermissions:
    @pytest.fixture(autouse=True)
    def setup_data(self):
        cache.clear()
        PermissionService._get_cached_user_permissions.cache_clear()

        self.reset_perm = Permission.objects.get(
            content_type__app_label="core",
            codename="reset_system_transactions",
        )
        self.normal_perm = Permission.objects.get(
            content_type__app_label="customer",
            codename="view_customer",
        )

        self.admin_role, _ = Role.objects.get_or_create(
            name="admin",
            defaults={"display_name": "مدير النظام", "is_active": True},
        )
        self.superuser = User.objects.create_superuser(
            username="root_super",
            email="root@example.com",
            password="StrongPassword123!",
        )
        self.company_admin = User.objects.create_user(
            username="company_admin",
            email="admin@example.com",
            password="StrongPassword123!",
            role=self.admin_role,
            is_staff=True,
            is_superuser=False,
        )
        self.other_admin = User.objects.create_user(
            username="other_admin",
            email="other_admin@example.com",
            password="StrongPassword123!",
            role=self.admin_role,
            is_staff=True,
            is_superuser=False,
        )

    def test_non_superuser_admin_denied_by_default(self):
        """مدير النظام غير السوبر يوزر محروم افتراضياً من الصلاحية والصفحة والأزرار"""
        assert self.company_admin.is_admin is True
        assert self.company_admin.has_perm("core.reset_system_transactions") is False
        assert "core.reset_system_transactions" not in self.company_admin.get_all_permissions()
        assert self.reset_perm not in self.company_admin.get_all_permission_objects()

        client = Client()
        client.force_login(self.company_admin)

        res_get = client.get(reverse("core:system_reset"))
        assert res_get.status_code == 403

        res_post = client.post(
            reverse("core:system_reset"),
            {"confirmation": "RESET"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        assert res_post.status_code == 403

        # إخفاء الزر والكارت في القوالب الموحدة
        res_settings = client.get(reverse("core:system_settings"))
        assert res_settings.status_code == 200
        content = res_settings.content.decode("utf-8")
        assert "تصفير المعاملات التجريبية (System Reset)" not in content
        assert "systemResetHeaderModal" not in content

    def test_email_or_username_backend_is_auth_only(self):
        """EmailOrUsernameModelBackend لا يتجاوز RolePermissionBackend في فحص الصلاحيات"""
        # حتى لو اتضافت الصلاحية مباشرة في user_permissions مع تفعيل revoked
        self.company_admin.user_permissions.add(self.reset_perm)
        backend = EmailOrUsernameModelBackend()
        assert backend.has_perm(self.company_admin, "core.reset_system_transactions") is False
        assert backend.has_module_perms(self.company_admin, "core") is False
        assert backend.get_all_permissions(self.company_admin) == set()

    def test_self_escalation_and_role_escalation_blocked(self):
        """منع التصعيد الذاتي ومنع إسناد الصلاحيات الحرجة للأدوار"""
        client = Client()
        client.force_login(self.other_admin)

        # 1. منع التصعيد الذاتي عبر AJAX
        url = reverse("users:user_update_custom_permissions", args=[self.other_admin.id])
        res = client.post(
            url,
            data=json.dumps({"permission_ids": [self.reset_perm.id]}),
            content_type="application/json",
        )
        assert res.status_code == 403
        self.other_admin.refresh_from_db()
        assert self.other_admin.has_perm("core.reset_system_transactions") is False

        # 2. منع إخفاء/إظهار الصلاحية الحرجة لغير السوبر يوزر في تفاصيل الصلاحيات
        detail_url = reverse("users:user_permissions_detail", args=[self.other_admin.id])
        detail_res = client.get(detail_url)
        assert detail_res.status_code == 200
        avail = detail_res.json()["available_custom_permissions"]
        assert all(p["codename"] != "reset_system_transactions" for p in avail)

        # 3. منع إسناد الصلاحية للأدوار في PermissionService
        with pytest.raises(ValidationError):
            PermissionService.create_role(
                name="hack_role",
                display_name="Hack Role",
                description="test",
                permissions=[self.reset_perm],
                created_by=self.superuser,
            )

        with pytest.raises(ValidationError):
            PermissionService.update_role_permissions(
                role=self.admin_role,
                permissions=[self.reset_perm],
                updated_by=self.superuser,
            )

        # 4. منع إسناد الصلاحية للأدوار في role_quick_create / role_quick_edit
        quick_create_res = client.post(
            reverse("users:role_quick_create"),
            data=json.dumps({
                "name": "hack_quick_role",
                "display_name": "Hack Quick",
                "permissions": [self.reset_perm.id],
            }),
            content_type="application/json",
        )
        assert quick_create_res.status_code == 400

        quick_edit_res = client.post(
            reverse("users:role_quick_edit", args=[self.admin_role.id]),
            data=json.dumps({"permissions": [self.reset_perm.id]}),
            content_type="application/json",
        )
        assert quick_edit_res.status_code == 400

        # 5. RoleForm و UserRoleForm يستبعدان الصلاحية لغير السوبر يوزر
        role_form = RoleForm()
        assert not role_form.fields["permissions"].queryset.filter(pk=self.reset_perm.pk).exists()

        user_role_form_admin = UserRoleForm(request_user=self.other_admin)
        assert not user_role_form_admin.fields["custom_permissions"].queryset.filter(pk=self.reset_perm.pk).exists()

        user_role_form_super = UserRoleForm(request_user=self.superuser)
        assert user_role_form_super.fields["custom_permissions"].queryset.filter(pk=self.reset_perm.pk).exists()

    def test_privileged_permission_never_inherited_from_role(self):
        """حتى لو وُجدت الصلاحية على الدور مباشرة في قاعدة البيانات لا تُورَّث أبداً"""
        self.admin_role.permissions.add(self.reset_perm)
        cache.clear()
        PermissionService._get_cached_user_permissions.cache_clear()

        assert self.company_admin.has_perm("core.reset_system_transactions") is False
        assert "core.reset_system_transactions" not in self.company_admin.get_all_permissions()

    def test_superuser_explicit_grant_and_preservation(self):
        """السوبر يوزر يمنح الصلاحية لمدير الشركة، وتظل محفوظة عند تعديل صلاحيات أخرى من أدمن"""
        super_client = Client()
        super_client.force_login(self.superuser)

        grant_url = reverse("users:user_update_custom_permissions", args=[self.company_admin.id])
        res = super_client.post(
            grant_url,
            data=json.dumps({"permission_ids": [self.reset_perm.id]}),
            content_type="application/json",
        )
        assert res.status_code == 200
        assert res.json()["success"] is True

        # إعادة جلب المستخدم للتحقق من فتح البوابات كلها
        self.company_admin.refresh_from_db()
        assert self.company_admin.has_perm("core.reset_system_transactions") is True
        assert "core.reset_system_transactions" in self.company_admin.get_all_permissions()

        admin_client = Client()
        admin_client.force_login(self.company_admin)
        assert admin_client.get(reverse("core:system_reset")).status_code == 200

        res_settings = admin_client.get(reverse("core:system_settings"))
        assert res_settings.status_code == 200
        content = res_settings.content.decode("utf-8")
        assert "تصفير المعاملات التجريبية (System Reset)" in content
        assert "systemResetHeaderModal" in content

        # أدمن آخر يعدل صلاحيات عادية للمستخدم -> الصلاحية الحرجة تبقى محفوظة
        other_client = Client()
        other_client.force_login(self.other_admin)
        upd_res = other_client.post(
            grant_url,
            data=json.dumps({"permission_ids": [self.normal_perm.id]}),
            content_type="application/json",
        )
        assert upd_res.status_code == 200
        self.company_admin.refresh_from_db()
        assert self.company_admin.has_perm("core.reset_system_transactions") is True

    @override_settings(ALLOW_SYSTEM_RESET=False)
    def test_kill_switch_blocks_even_superuser(self):
        """مفتاح ALLOW_SYSTEM_RESET=False يمنع التصفير حتى للسوبر يوزر"""
        with pytest.raises(PermissionError):
            SystemResetService.reset_test_transactions(user=self.superuser)

        client = Client()
        client.force_login(self.superuser)
        res = client.post(
            reverse("core:system_reset"),
            {"confirmation": "RESET"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        assert res.status_code == 403
        assert res.json()["success"] is False

    @override_settings(ALLOW_SYSTEM_RESET=True)
    def test_audit_trail_recorded_after_wipe(self):
        """تسجيل عملية SYSTEM_RESET في AuditTrail بعد اكتمال التفريغ"""
        SystemResetService.reset_test_transactions(user=self.superuser)
        assert AuditTrail.objects.filter(
            model_name="SystemSetting",
            operation="SYSTEM_RESET",
        ).exists()

    def test_permission_service_excludes_privileged_by_default(self):
        """PermissionService يستبعد الصلاحيات الحرجة افتراضياً ويُظهرها فقط مع include_privileged=True"""
        default_qs = PermissionService.get_custom_permissions_only()
        assert not default_qs.filter(pk=self.reset_perm.pk).exists()

        incl_qs = PermissionService.get_custom_permissions_only(include_privileged=True)
        assert incl_qs.filter(pk=self.reset_perm.pk).exists()

        cat_default = PermissionService.get_categorized_custom_permissions()
        all_default_codenames = {
            p.codename
            for cat in cat_default.values()
            for p in cat.get("permissions", [])
        }
        assert "reset_system_transactions" not in all_default_codenames

        cat_incl = PermissionService.get_categorized_custom_permissions(include_privileged=True)
        all_incl_codenames = {
            p.codename
            for cat in cat_incl.values()
            for p in cat.get("permissions", [])
        }
        assert "reset_system_transactions" in all_incl_codenames

    def test_django_admin_guards_privileged_permissions(self):
        """Django Admin يمنع غير السوبر يوزر من رؤية الصلاحيات الحرجة ويمنعها دائماً في الأدوار والمجموعات"""
        from django.contrib import admin
        from django.contrib.auth.models import Group
        from django.test import RequestFactory
        from users.admin import CustomUserAdmin, CustomRoleAdmin, SecureGroupAdminCustom

        rf = RequestFactory()
        admin_req = rf.get("/admin/")
        admin_req.user = self.company_admin

        super_req = rf.get("/admin/")
        super_req.user = self.superuser

        user_admin = CustomUserAdmin(User, admin.site)
        user_perm_field = User._meta.get_field("user_permissions")
        admin_ff = user_admin.formfield_for_manytomany(user_perm_field, admin_req)
        assert not admin_ff.queryset.filter(pk=self.reset_perm.pk).exists()

        super_ff = user_admin.formfield_for_manytomany(user_perm_field, super_req)
        assert super_ff.queryset.filter(pk=self.reset_perm.pk).exists()

        role_admin = CustomRoleAdmin(Role, admin.site)
        role_perm_field = Role._meta.get_field("permissions")
        assert not role_admin.formfield_for_manytomany(role_perm_field, super_req).queryset.filter(
            pk=self.reset_perm.pk
        ).exists()

        group_admin = SecureGroupAdminCustom(Group, admin.site)
        group_perm_field = Group._meta.get_field("permissions")
        assert not group_admin.formfield_for_manytomany(group_perm_field, super_req).queryset.filter(
            pk=self.reset_perm.pk
        ).exists()

    def test_orm_custom_permissions_change_invalidates_all_caches(self):
        """إضافة أو سحب الصلاحية مباشرة عبر custom_permissions يفرّغ الكاش فوراً بدون مسح يدوي"""
        assert self.company_admin.has_perm("core.reset_system_transactions") is False
        assert PermissionService.check_user_permission(
            self.company_admin, "reset_system_transactions"
        ) is False

        self.company_admin.custom_permissions.add(self.reset_perm)
        assert self.company_admin.has_perm("core.reset_system_transactions") is True
        assert PermissionService.check_user_permission(
            self.company_admin, "reset_system_transactions"
        ) is True

        self.company_admin.custom_permissions.remove(self.reset_perm)
        assert self.company_admin.has_perm("core.reset_system_transactions") is False
        assert PermissionService.check_user_permission(
            self.company_admin, "reset_system_transactions"
        ) is False

    def test_permissions_dashboard_tabs_and_stats_no_field_error(self):
        """تبويبات لوحة الصلاحيات وإحصائيات الأدوار تعمل بدون خطأ username على Role"""
        from users.services.user_management_service import UserManagementService

        client = Client()
        client.force_login(self.superuser)

        for tab in ("overview", "roles"):
            res = client.get(reverse("users:permissions_dashboard") + f"?tab={tab}")
            assert res.status_code == 200
            content = res.content.decode("utf-8")
            assert "Cannot resolve keyword" not in content
            assert "overview_error" not in (res.context or {})
            assert "roles_error" not in (res.context or {})

        stats = UserManagementService()._get_system_permission_statistics()
        assert stats.get("role_usage") is not None

    def test_available_permissions_endpoint_scopes_privileged(self):
        """endpoint الصلاحيات المتاحة يخفي الصلاحيات الحرجة في الأدوار ولغير السوبر يوزر ويُظهرها للسوبر يوزر مع scope=user"""
        url = reverse("users:get_available_permissions")

        # 1. سوبر يوزر بدون scope=user (مودالات الأدوار) -> مخفية
        super_client = Client()
        super_client.force_login(self.superuser)
        res_role_scope = super_client.get(url)
        assert res_role_scope.status_code == 200
        role_codes = {
            p["codename"]
            for cat in res_role_scope.json()["permissions"].values()
            for p in cat.get("permissions", [])
        }
        assert "reset_system_transactions" not in role_codes

        # 2. سوبر يوزر مع scope=user (مودال صلاحيات المستخدم) -> ظاهرة
        res_user_scope = super_client.get(url + "?scope=user")
        assert res_user_scope.status_code == 200
        user_codes = {
            p["codename"]
            for cat in res_user_scope.json()["permissions"].values()
            for p in cat.get("permissions", [])
        }
        assert "reset_system_transactions" in user_codes

        # 3. أدمن غير سوبر يوزر مع scope=user -> مخفية أيضاً
        admin_client = Client()
        admin_client.force_login(self.company_admin)
        res_admin = admin_client.get(url + "?scope=user")
        assert res_admin.status_code == 200
        admin_codes = {
            p["codename"]
            for cat in res_admin.json()["permissions"].values()
            for p in cat.get("permissions", [])
        }
        assert "reset_system_transactions" not in admin_codes
