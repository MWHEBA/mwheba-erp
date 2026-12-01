"""
إشارات الأذونات
"""
from django.db.models import Q
from django.db.models.signals import pre_save, post_save
from django.dispatch import receiver
from .models import PermissionRequest, Leave
from django.contrib.auth import get_user_model
import logging

logger = logging.getLogger(__name__)
User = get_user_model()


@receiver(post_save, sender=PermissionRequest)
def recalculate_attendance_summary_on_extra_permission(sender, instance, created, **kwargs):
    """
    إعادة حساب ملخص الحضور تلقائياً عند تغيير أي إذن إضافي (is_extra=True)
    يضمن أن is_deduction_exempt يُطبَّق فوراً على الملخص
    """
    if not instance.is_extra:
        return  # الأذونات العادية لا تؤثر على extra_permissions_hours

    try:
        from datetime import date
        from .models.attendance_summary import AttendanceSummary
        from hr.utils.payroll_helpers import get_payroll_period

        perm_date = instance.date
        month = date(perm_date.year, perm_date.month, 1)
        start_date, end_date, _ = get_payroll_period(month)

        # جلب الملخص إن وُجد وغير معتمد
        summary = AttendanceSummary.objects.filter(
            employee=instance.employee,
            month=month,
            is_approved=False  # لا نعيد حساب الملخصات المعتمدة
        ).first()

        if summary and summary.is_calculated:
            logger.info(
                f"إعادة حساب ملخص الحضور للموظف {instance.employee.get_full_name_ar()} "
                f"شهر {month} بسبب تغيير إذن إضافي ID={instance.id} "
                f"(is_deduction_exempt={instance.is_deduction_exempt})"
            )
            summary.calculate()

    except Exception as e:
        logger.error(f"خطأ في إعادة حساب ملخص الحضور بعد تغيير الإذن: {e}")


def _get_hr_notification_recipients(codenames):
    """جلب مستخدمي الموارد البشرية ومسؤولي الاعتماد النشطين عبر الأدوار والصلاحيات والمجموعات"""
    q = (
        Q(groups__name__in=['HR', 'HR Manager']) |
        Q(role__name__in=['hr_officer', 'hr_manager']) |
        Q(secondary_roles__name__in=['hr_officer', 'hr_manager']) |
        Q(role__permissions__content_type__app_label='hr', role__permissions__codename__in=codenames) |
        Q(secondary_roles__permissions__content_type__app_label='hr', secondary_roles__permissions__codename__in=codenames) |
        Q(user_permissions__content_type__app_label='hr', user_permissions__codename__in=codenames) |
        Q(custom_permissions__content_type__app_label='hr', custom_permissions__codename__in=codenames)
    )
    return list(User.objects.filter(is_active=True).filter(q).distinct())


@receiver(pre_save, sender=PermissionRequest)
def track_permission_previous_status(sender, instance, **kwargs):
    """حفظ الحالة السابقة للإذن قبل التعديل لتجنب تكرار الإشعارات"""
    if instance.pk:
        instance._previous_status = (
            sender.objects.filter(pk=instance.pk).values_list('status', flat=True).first()
        )
    else:
        instance._previous_status = None


@receiver(post_save, sender=PermissionRequest)
def send_permission_notifications(sender, instance, created, **kwargs):
    """
    إرسال إشعارات الأذونات للموظف والمدير المباشر ومسؤولي الموارد البشرية
    باستخدام NotificationService المعياري.
    """
    try:
        from core.services.notification_service import NotificationService

        employee_user = getattr(instance.employee, 'user', None)
        emp_name = instance.employee.get_full_name_ar()
        perm_type_name = instance.permission_type.name_ar
        link_url = f'/hr/permissions/{instance.pk}/'
        previous_status = getattr(instance, '_previous_status', None)

        if created:
            notified_user_ids = set()

            # 1. إشعار للموظف صاحب الإذن
            if employee_user and employee_user.is_active:
                is_self_requested = (instance.requested_by_id == employee_user.id)
                title = 'تم استلام طلب الإذن' if is_self_requested else 'تم تسجيل إذن لك'
                msg = (
                    f'تم استلام طلب إذن ({perm_type_name}) بتاريخ {instance.date} وهو قيد المراجعة'
                    if is_self_requested
                    else f'تم تسجيل إذن ({perm_type_name}) لك بتاريخ {instance.date}'
                )
                NotificationService.create_notification(
                    user=employee_user,
                    title=title,
                    message=msg,
                    notification_type='hr_attendance',
                    related_model='PermissionRequest',
                    related_id=instance.pk,
                    link_url=link_url,
                )
                notified_user_ids.add(employee_user.id)

            if instance.status == 'pending':
                # 2. إشعار للمدير المباشر
                direct_manager = getattr(instance.employee, 'direct_manager', None)
                manager_user = getattr(direct_manager, 'user', None) if direct_manager else None
                if (
                    manager_user
                    and manager_user.is_active
                    and manager_user.id not in notified_user_ids
                    and manager_user.id != instance.requested_by_id
                ):
                    NotificationService.create_notification(
                        user=manager_user,
                        title='طلب إذن جديد يحتاج موافقة',
                        message=f'طلب إذن للموظف {emp_name} - {perm_type_name} بتاريخ {instance.date}',
                        notification_type='hr_attendance',
                        related_model='PermissionRequest',
                        related_id=instance.pk,
                        link_url=link_url,
                    )
                    notified_user_ids.add(manager_user.id)

                # 3. إشعار لمسؤولي الموارد البشرية واعتماد الأذونات
                hr_users = _get_hr_notification_recipients(['can_approve_permissions', 'can_manage_employees'])
                for hr_user in hr_users:
                    if hr_user.id in notified_user_ids or hr_user.id == instance.requested_by_id:
                        continue
                    NotificationService.create_notification(
                        user=hr_user,
                        title='طلب إذن جديد',
                        message=f'تم تسجيل طلب إذن ({perm_type_name}) للموظف {emp_name} بتاريخ {instance.date}',
                        notification_type='hr_attendance',
                        related_model='PermissionRequest',
                        related_id=instance.pk,
                        link_url=link_url,
                    )
                    notified_user_ids.add(hr_user.id)

        elif previous_status != instance.status:
            if instance.status == 'approved':
                # إشعار للموظف باعتماد الإذن
                if employee_user and employee_user.is_active:
                    notes_suffix = f' - ملاحظات: {instance.review_notes}' if instance.review_notes else ''
                    NotificationService.create_notification(
                        user=employee_user,
                        title='تم اعتماد طلب الإذن',
                        message=f'تم اعتماد إذن ({perm_type_name}) بتاريخ {instance.date}{notes_suffix}',
                        notification_type='hr_attendance',
                        related_model='PermissionRequest',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

                # إشعار لباقي مسؤولي HR
                hr_users = _get_hr_notification_recipients(['can_approve_permissions', 'can_manage_employees'])
                for hr_user in hr_users:
                    if hr_user.id in {getattr(employee_user, 'id', None), instance.approved_by_id, instance.reviewed_by_id}:
                        continue
                    NotificationService.create_notification(
                        user=hr_user,
                        title='تم اعتماد إذن',
                        message=f'تم اعتماد إذن ({perm_type_name}) للموظف {emp_name} بتاريخ {instance.date}',
                        notification_type='hr_attendance',
                        related_model='PermissionRequest',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

            elif instance.status == 'rejected':
                # إشعار للموظف برفض الإذن
                if employee_user and employee_user.is_active:
                    reason_suffix = f' - السبب: {instance.review_notes}' if instance.review_notes else ''
                    NotificationService.create_notification(
                        user=employee_user,
                        title='تم رفض طلب الإذن',
                        message=f'تم رفض إذن ({perm_type_name}) بتاريخ {instance.date}{reason_suffix}',
                        notification_type='hr_attendance',
                        related_model='PermissionRequest',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

                # إشعار لباقي مسؤولي HR
                hr_users = _get_hr_notification_recipients(['can_approve_permissions', 'can_manage_employees'])
                for hr_user in hr_users:
                    if hr_user.id in {getattr(employee_user, 'id', None), instance.approved_by_id, instance.reviewed_by_id}:
                        continue
                    NotificationService.create_notification(
                        user=hr_user,
                        title='تم رفض إذن',
                        message=f'تم رفض إذن ({perm_type_name}) للموظف {emp_name} بتاريخ {instance.date}',
                        notification_type='hr_attendance',
                        related_model='PermissionRequest',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

            elif instance.status == 'cancelled':
                if employee_user and employee_user.is_active:
                    NotificationService.create_notification(
                        user=employee_user,
                        title='تم إلغاء طلب الإذن',
                        message=f'تم إلغاء إذن ({perm_type_name}) بتاريخ {instance.date}',
                        notification_type='hr_attendance',
                        related_model='PermissionRequest',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

    except Exception as e:
        logger.error(f"خطأ في إرسال إشعارات الإذن ID={instance.pk}: {e}")


@receiver(pre_save, sender=Leave)
def track_leave_previous_status(sender, instance, **kwargs):
    """حفظ الحالة السابقة للإجازة قبل التعديل لتجنب تكرار الإشعارات"""
    if instance.pk:
        instance._previous_status = (
            sender.objects.filter(pk=instance.pk).values_list('status', flat=True).first()
        )
    else:
        instance._previous_status = None


@receiver(post_save, sender=Leave)
def send_leave_notifications(sender, instance, created, **kwargs):
    """
    إرسال إشعارات الإجازات للموظف والمدير المباشر ومسؤولي الموارد البشرية
    باستخدام NotificationService المعياري.
    """
    try:
        from core.services.notification_service import NotificationService

        employee_user = getattr(instance.employee, 'user', None)
        emp_name = instance.employee.get_full_name_ar()
        leave_type_name = instance.leave_type.name_ar
        link_url = f'/hr/leaves/{instance.pk}/'
        previous_status = getattr(instance, '_previous_status', None)
        date_range = f'من {instance.start_date} إلى {instance.end_date}'

        if created:
            notified_user_ids = set()
            requester_id = (
                getattr(instance, 'requested_by_id', None)
                or getattr(getattr(instance, 'requested_by', None), 'id', None)
            )

            # 1. إشعار للموظف صاحب الإجازة
            if employee_user and employee_user.is_active:
                is_self_requested = (requester_id == employee_user.id)
                title = 'تم استلام طلب الإجازة' if is_self_requested else 'تم تسجيل إجازة لك'
                msg = (
                    f'تم استلام طلب إجازة ({leave_type_name}) {date_range} وهو قيد المراجعة'
                    if is_self_requested
                    else f'تم تسجيل إجازة ({leave_type_name}) لك {date_range}'
                )
                NotificationService.create_notification(
                    user=employee_user,
                    title=title,
                    message=msg,
                    notification_type='hr_leave_request',
                    related_model='Leave',
                    related_id=instance.pk,
                    link_url=link_url,
                )
                notified_user_ids.add(employee_user.id)

            if instance.status == 'pending':
                # 2. إشعار للمدير المباشر
                direct_manager = getattr(instance.employee, 'direct_manager', None)
                manager_user = getattr(direct_manager, 'user', None) if direct_manager else None
                if (
                    manager_user
                    and manager_user.is_active
                    and manager_user.id not in notified_user_ids
                    and manager_user.id != requester_id
                ):
                    NotificationService.create_notification(
                        user=manager_user,
                        title='طلب إجازة جديد يحتاج موافقة',
                        message=f'طلب إجازة ({leave_type_name}) للموظف {emp_name} {date_range}',
                        notification_type='hr_leave_request',
                        related_model='Leave',
                        related_id=instance.pk,
                        link_url=link_url,
                    )
                    notified_user_ids.add(manager_user.id)

                # 3. إشعار لمسؤولي الموارد البشرية واعتماد الإجازات
                hr_users = _get_hr_notification_recipients(['can_approve_leaves', 'can_manage_employees'])
                for hr_user in hr_users:
                    if hr_user.id in notified_user_ids or hr_user.id == requester_id:
                        continue
                    NotificationService.create_notification(
                        user=hr_user,
                        title='طلب إجازة جديد',
                        message=f'تم تسجيل طلب إجازة ({leave_type_name}) للموظف {emp_name} {date_range}',
                        notification_type='hr_leave_request',
                        related_model='Leave',
                        related_id=instance.pk,
                        link_url=link_url,
                    )
                    notified_user_ids.add(hr_user.id)

        elif previous_status != instance.status:
            if instance.status == 'approved':
                if employee_user and employee_user.is_active:
                    notes_suffix = f' - ملاحظات: {instance.review_notes}' if instance.review_notes else ''
                    NotificationService.create_notification(
                        user=employee_user,
                        title='تم اعتماد طلب الإجازة',
                        message=f'تم اعتماد إجازتك ({leave_type_name}) {date_range}{notes_suffix}',
                        notification_type='hr_leave_request',
                        related_model='Leave',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

                hr_users = _get_hr_notification_recipients(['can_approve_leaves', 'can_manage_employees'])
                for hr_user in hr_users:
                    if hr_user.id in {getattr(employee_user, 'id', None), instance.approved_by_id, instance.reviewed_by_id}:
                        continue
                    NotificationService.create_notification(
                        user=hr_user,
                        title='تم اعتماد إجازة',
                        message=f'تم اعتماد إجازة ({leave_type_name}) للموظف {emp_name} {date_range}',
                        notification_type='hr_leave_request',
                        related_model='Leave',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

            elif instance.status == 'rejected':
                if employee_user and employee_user.is_active:
                    reason_suffix = f' - السبب: {instance.review_notes}' if instance.review_notes else ''
                    NotificationService.create_notification(
                        user=employee_user,
                        title='تم رفض طلب الإجازة',
                        message=f'تم رفض إجازتك ({leave_type_name}) {date_range}{reason_suffix}',
                        notification_type='hr_leave_request',
                        related_model='Leave',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

                hr_users = _get_hr_notification_recipients(['can_approve_leaves', 'can_manage_employees'])
                for hr_user in hr_users:
                    if hr_user.id in {getattr(employee_user, 'id', None), instance.approved_by_id, instance.reviewed_by_id}:
                        continue
                    NotificationService.create_notification(
                        user=hr_user,
                        title='تم رفض إجازة',
                        message=f'تم رفض إجازة ({leave_type_name}) للموظف {emp_name} {date_range}',
                        notification_type='hr_leave_request',
                        related_model='Leave',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

            elif instance.status == 'cancelled':
                if employee_user and employee_user.is_active:
                    NotificationService.create_notification(
                        user=employee_user,
                        title='تم إلغاء طلب الإجازة',
                        message=f'تم إلغاء إجازتك ({leave_type_name}) {date_range}',
                        notification_type='hr_leave_request',
                        related_model='Leave',
                        related_id=instance.pk,
                        link_url=link_url,
                    )

    except Exception as e:
        logger.error(f"خطأ في إرسال إشعارات الإجازة ID={instance.pk}: {e}")
