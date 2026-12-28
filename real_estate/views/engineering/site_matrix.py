# -*- coding: utf-8 -*-
"""
Site Matrix Views - مصفوفة المتابعة الميدانية للوحدات وتحديثات AJAX والمزامنة
"""
import json
import logging
from decimal import Decimal

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views import View

from real_estate.models import (
    ClientVariationOrder,
    PropertyFloor,
    PropertyUnit,
    RealEstateProject,
    SiteProgressAuditLog,
    UnitFinishingOrder,
    UnitSiteProgressRecord,
    UnitSnagItem,
)
from real_estate.services.site_progress_service import (
    ConcurrencyConflictError,
    ProjectProgressCalculationService,
    SiteProgressExecutionService,
)
from supplier.models import Supplier
from users.mixins import SmartPermissionRequiredMixin

logger = logging.getLogger(__name__)


class SiteProjectReportView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تقرير ومصفوفة المتابعة الميدانية التفاعلية للوحدات (32 بنداً معمارياً):
    - أداء فائق وسريع للغاية بدون أي استعلامات N+1 (Zero N+1 In-Memory Map).
    - كروت مؤشرات الجاهزية للتسليم (Handover Readiness KPI Cards).
    - فلاتر مرنة بالمشروع والعمارة والدور مع تفعيل RTL في Select2.
    """
    permission_required = 'real_estate.view_unitsiteprogressrecord'

    def get(self, request, project_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)

        block_id = request.GET.get('block', '').strip()
        floor_id = request.GET.get('floor', '').strip()
        rfi_filter = request.GET.get('rfi', '').strip()

        # جلب العمارات التابعة
        blocks = project.blocks.all().order_by('code')

        # جلب الوحدات المستهدفة
        units_qs = PropertyUnit.objects.filter(
            project=project,
            is_active=True
        ).select_related('block', 'floor')

        if block_id:
            units_qs = units_qs.filter(block_id=block_id)
        if floor_id:
            units_qs = units_qs.filter(floor_id=floor_id)

        units = list(units_qs.order_by('-floor__floor_number', 'unit_code'))
        unit_ids = [u.id for u in units]

        # جلب كافة سجلات الموقع دفعة واحدة باستعلام SQL وحيد مسبق الربط
        records_qs = UnitSiteProgressRecord.objects.filter(
            unit_id__in=unit_ids
        ).select_related('contractor', 'linked_snag')

        if rfi_filter:
            records_qs = records_qs.filter(rfi_number__icontains=rfi_filter)

        # بناء خريطة الذاكرة O(1) Zero N+1 Map
        matrix_data = {u.id: {} for u in units}
        for rec in records_qs:
            if rec.unit_id in matrix_data:
                matrix_data[rec.unit_id][rec.trade_stage] = rec

        trade_choices = UnitSiteProgressRecord.InspectionTrade.choices

        # هيكلة صفوف مصفوفة البنود مع السجلات الفعلية
        unit_rows = []
        for u in units:
            u_records = matrix_data.get(u.id, {})
            cells = []
            for trade_key, trade_label in trade_choices:
                rec = u_records.get(trade_key)
                cells.append({
                    'trade_key': trade_key,
                    'trade_label': trade_label,
                    'record': rec,
                })
            unit_rows.append({
                'unit': u,
                'cells': cells,
            })

        # حساب كروت المؤشرات الإحصائية في الهيدر (Handover Readiness KPIs)
        total_units_count = len(units)
        ready_units_count = sum(1 for u in units if u.progress_percentage >= Decimal('100.00'))
        in_progress_count = sum(1 for u in units if Decimal('0.00') < u.progress_percentage < Decimal('100.00'))

        # الوحدات المعطلة بعيوب حرجة
        blocked_units_count = PropertyUnit.objects.filter(
            id__in=unit_ids,
            snag_items__severity=UnitSnagItem.SnagSeverity.CRITICAL_BLOCKER
        ).exclude(
            snag_items__status=UnitSnagItem.SnagStatus.VERIFIED_BY_ENGINEER
        ).distinct().count()

        contractors = Supplier.objects.filter(is_active=True).order_by('name')

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('إدارة المشروعات العقارية'), 'url': reverse('real_estate:project_list'), 'icon': 'fa-city'},
            {'title': project.name, 'url': reverse('real_estate:project_detail', kwargs={'pk': project.pk})},
            {'title': _('متابعة التنفيذ الميداني وشبكة البنود'), 'active': True},
        ]

        context = {
            'project': project,
            'blocks': blocks,
            'units': units,
            'unit_rows': unit_rows,
            'contractors': contractors,
            'matrix_data': matrix_data,
            'trade_choices': trade_choices,
            'selected_block': block_id,
            'selected_floor': floor_id,
            'rfi_filter': rfi_filter,
            'total_units_count': total_units_count,
            'ready_units_count': ready_units_count,
            'in_progress_count': in_progress_count,
            'blocked_units_count': blocked_units_count,
            'title': f"{_('مصفوفة متابعة الموقع')} — {project.name}",
            'icon': 'fas fa-th',
            'breadcrumb_items': breadcrumb_items,
        }
        return render(request, 'real_estate/site_project_report.html', context)


class QuickUpdateStageAjaxView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    نقطة النهاية السريعة لتحديث خلية البند في مصفوفة الموقع (AJAX Cell Quick Update):
    - قفل التزامن المتفائل (Optimistic Concurrency Control OCC) عبر فحص version.
    - التحقق من الأسبقية الهندسية الصارمة (Finish-to-Start Prerequisites).
    - حظر تخفيض النسبة للبنود المفوترة (is_billed Lock).
    - توليد ملاحظة عيب فني فورية (Snag Item) عند الرفض أو الاعتماد المشروط.
    - إعادة احتساب وتصعيد نسب الإنجاز التراكمية لحظياً.
    """
    permission_required = 'real_estate.can_verify_site_stages'

    def post(self, request, record_id):
        sent_version = request.POST.get('version')
        if sent_version is None or str(sent_version).strip() == '':
            return JsonResponse({
                'success': False,
                'message': _('رقم الإصدار (Version) إلزامي للتحكم في التزامن المتفائل.')
            }, status=400)

        status_val = request.POST.get('status')
        pct_str = request.POST.get('completion_percentage')
        contractor_id = request.POST.get('contractor_id', '').strip()
        rfi_number = request.POST.get('rfi_number', '').strip()
        notes = request.POST.get('notes', '').strip()

        # قراءة الحالة الحالية إن لم تُمرر
        if not status_val or not pct_str:
            curr_rec = get_object_or_404(UnitSiteProgressRecord, pk=record_id)
            if not status_val:
                status_val = curr_rec.status
            if not pct_str:
                pct_str = str(curr_rec.completion_percentage)

        try:
            pct_val = int(pct_str)
        except (ValueError, TypeError):
            return JsonResponse({'success': False, 'message': _('نسبة الإنجاز غير صالحة.')}, status=400)

        resolved_contractor_id = None
        if contractor_id:
            try:
                resolved_contractor_id = int(contractor_id)
            except ValueError:
                pass

        try:
            record, created_snag_code, new_unit_pct = SiteProgressExecutionService.update_stage_record_atomic(
                record_id=record_id,
                expected_version=sent_version,
                status_val=status_val,
                completion_percentage=pct_val,
                user=request.user,
                contractor_id=resolved_contractor_id,
                rfi_number=rfi_number,
                notes=notes,
                inspection_photo=request.FILES.get('inspection_photo')
            )
            return JsonResponse({
                'success': True,
                'message': _('تم تحديث بند الموقع واحتساب نسب الإنجاز التراكمية بنجاح.'),
                'new_percentage': record.completion_percentage,
                'new_status': record.status,
                'status_display': record.get_status_display(),
                'unit_progress': float(new_unit_pct),
                'version': record.version,
                'created_snag_code': created_snag_code,
            })
        except ConcurrencyConflictError as cce:
            return JsonResponse({
                'success': False,
                'conflict': True,
                'message': str(cce)
            }, status=409)
        except ValidationError as ve:
            msg = ve.messages[0] if hasattr(ve, 'messages') and ve.messages else (ve.message if hasattr(ve, 'message') else str(ve))
            return JsonResponse({'success': False, 'message': msg}, status=400)


class StageRecordSpecPreviewAjaxView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    نقطة استرجاع ومعاينة المواصفات التعاقدية المعتمدة للبند (Approved Spec Preview AJAX):
    - تزود مهندس الموقع بالمواصفات والخامات المعتمدة في باقة تشطيب العميل لمنع الغش أو الأخطاء.
    """
    permission_required = 'real_estate.can_verify_site_stages'

    def get(self, request, record_id):
        record = get_object_or_404(
            UnitSiteProgressRecord.objects.select_related('unit__project'),
            pk=record_id
        )
        from real_estate.services.site_progress_service import StageRecordSpecPreviewService
        data = StageRecordSpecPreviewService.get_spec_preview(record)
        return JsonResponse({
            'success': True,
            'preview': data
        })


class BulkUpdateFloorStageAjaxView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    نقطة النهاية للتحديث المجمع لشقق الدور كاملاً (Bulk Floor Stage Update):
    - يتيح اعتماد بند لجميع شقق الدور بنقرة زر واحدة.
    - يتضمن صمام أمان حاسم للوحدات المعدلة (Customized Units Guard):
      يستثني الشقق ذات أوامر التعديل السارية ClientVariationOrder لحماية مواصفاتها.
    """
    permission_required = 'real_estate.can_verify_site_stages'

    def post(self, request):
        floor_id = request.POST.get('floor_id')
        trade_stage = request.POST.get('trade_stage')
        status_val = request.POST.get('status', UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED)

        if status_val not in UnitSiteProgressRecord.StageStatus.values:
            return JsonResponse({
                'success': False,
                'message': _('حالة البند غير صالحة أو غير معتمدة.')
            }, status=400)

        try:
            pct_val = int(request.POST.get('completion_percentage', 100))
            if pct_val < 0 or pct_val > 100:
                return JsonResponse({
                    'success': False,
                    'message': _('نسبة الإنجاز يجب أن تكون بين 0 و 100.')
                }, status=400)
        except (ValueError, TypeError):
            return JsonResponse({
                'success': False,
                'message': _('نسبة الإنجاز غير صالحة.')
            }, status=400)

        contractor_id = request.POST.get('contractor_id', '').strip()
        rfi_number = request.POST.get('rfi_number', '').strip()
        excluded_unit_ids = request.POST.getlist('excluded_unit_ids[]')

        floor = get_object_or_404(PropertyFloor.objects.select_related('block__project'), pk=floor_id)

        units = floor.units.filter(is_active=True)
        if excluded_unit_ids:
            units = units.exclude(id__in=excluded_unit_ids)

        contractor = None
        if contractor_id:
            contractor = Supplier.objects.filter(pk=contractor_id).first()

        updated_records_count = 0
        for unit in units:
            if unit.status in [PropertyUnit.UnitStatus.DELIVERED, PropertyUnit.UnitStatus.DELIVERED_DEEMED]:
                continue

            # حماية الوحدات ذات أوامر التعديل المعمارية إن لم يحدد المهندس إدراجها
            has_variation = unit.variation_orders.filter(
                status__in=[ClientVariationOrder.OrderStatus.APPROVED, ClientVariationOrder.OrderStatus.IN_PROGRESS]
            ).exists()
            has_finishing_variation = hasattr(unit, 'finishing_orders') and unit.finishing_orders.filter(
                order_type=UnitFinishingOrder.OrderType.CUSTOM_VARIATION
            ).exclude(
                current_stage__in=[UnitFinishingOrder.OrderStage.CANCELLED, UnitFinishingOrder.OrderStage.COMPLETED]
            ).exists()
            if (has_variation or has_finishing_variation) and str(unit.id) not in request.POST.getlist('explicit_included_units[]'):
                continue

            # صمام أمان الأسبقيات الهندسية
            if pct_val > 0 and status_val != UnitSiteProgressRecord.StageStatus.NOT_APPLICABLE:
                valid, prereq_errs = ProjectProgressCalculationService.validate_trade_prerequisites(
                    unit=unit,
                    target_trade=trade_stage
                )
                if not valid:
                    continue

            rec, created_flag = UnitSiteProgressRecord.objects.get_or_create(
                unit=unit,
                trade_stage=trade_stage,
                defaults={
                    'is_applicable': True,
                    'status': status_val,
                    'completion_percentage': pct_val,
                }
            )

            # تخطي البنود غير الخاضعة للوحدة أو المفوترة مسبقاً عند الرغبة في التخفيض
            if not rec.is_applicable:
                continue
            if rec.is_billed:
                if pct_val < rec.completion_percentage:
                    continue
                if rec.status == UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED and status_val != UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED:
                    continue

            prev_pct = rec.completion_percentage
            prev_status = rec.status

            rec.status = status_val
            rec.completion_percentage = pct_val
            if contractor:
                rec.contractor = contractor
            if rfi_number:
                rec.rfi_number = rfi_number
            rec.version += 1
            if status_val == UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED:
                rec.verified_by = request.user
                rec.verified_at = timezone.now()

            # توليد Snag عند الرفض أو الاعتماد المشروط
            if status_val in [
                UnitSiteProgressRecord.StageStatus.REJECTED_DEFECT,
                UnitSiteProgressRecord.StageStatus.APPROVED_WITH_COMMENTS
            ]:
                severity_choice = (
                    UnitSnagItem.SnagSeverity.CRITICAL_BLOCKER
                    if status_val == UnitSiteProgressRecord.StageStatus.REJECTED_DEFECT
                    else UnitSnagItem.SnagSeverity.MAJOR
                )
                snag = UnitSnagItem.objects.create(
                    unit=unit,
                    room_location=rec.get_trade_stage_display(),
                    category=UnitSnagItem.SnagCategory.CIVIL_MASONRY if hasattr(UnitSnagItem.SnagCategory, 'CIVIL_MASONRY') else 'OTHER',
                    severity=severity_choice,
                    description=_('ملاحظة جودة مسجلة من التحديث المجمع للدور للبند: %(stage)s') % {
                        'stage': rec.get_trade_stage_display()
                    },
                    contractor=rec.contractor,
                    status=UnitSnagItem.SnagStatus.OPEN,
                    created_by=request.user
                )
                rec.linked_snag = snag

            rec.save()

            SiteProgressAuditLog.objects.create(
                unit=unit,
                unit_code_snapshot=unit.unit_code,
                trade_stage=trade_stage,
                previous_percentage=prev_pct,
                new_percentage=pct_val,
                previous_status=prev_status,
                new_status=status_val,
                defect_notes=_('تحديث مجمع لشقق الدور'),
                changed_by=request.user
            )

            ProjectProgressCalculationService.calculate_and_save_unit_progress(unit)
            updated_records_count += 1

        ProjectProgressCalculationService.rollup_project_and_block_progress(
            project=floor.block.project,
            user=request.user,
            post_ifrs15=True
        )

        return JsonResponse({
            'success': True,
            'message': _(
                'تم التحديث المجمع بنجاح لعدد (%(count)s) وحدة بالدور، وتحديث الحسابات التراكمية.'
            ) % {'count': updated_records_count},
            'updated_count': updated_records_count,
        })


class BulkUpdateRfiAjaxView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    التحديث المجمع باعتماد طلب الفحص الاستشاري الموحد (Bulk Update by RFI):
    - يتيح اعتماد كافة الشقق المشمولة برقم طلب فحص RFI دفعة واحدة.
    """
    permission_required = 'real_estate.can_verify_site_stages'

    def post(self, request):
        project_id = request.POST.get('project_id')
        rfi_number = request.POST.get('rfi_number', '').strip()
        status_val = request.POST.get('status', UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED)
        if status_val not in UnitSiteProgressRecord.StageStatus.values:
            return JsonResponse({'success': False, 'message': _('حالة البند غير صالحة أو غير معتمدة.')}, status=400)

        try:
            pct_val = int(request.POST.get('completion_percentage', 100))
            if pct_val < 0 or pct_val > 100:
                return JsonResponse({'success': False, 'message': _('نسبة الإنجاز يجب أن تكون بين 0 و 100.')}, status=400)
        except (ValueError, TypeError):
            return JsonResponse({'success': False, 'message': _('نسبة الإنجاز غير صالحة.')}, status=400)

        if not rfi_number:
            return JsonResponse({'success': False, 'message': _('رقم طلب الفحص RFI مطلوب.')}, status=400)

        project = get_object_or_404(RealEstateProject, pk=project_id)
        records = UnitSiteProgressRecord.objects.filter(
            unit__project=project,
            rfi_number=rfi_number,
            is_applicable=True,
            is_billed=False
        ).select_related('unit')

        count = 0
        touched_units = set()
        for rec in records:
            if rec.unit.status in [PropertyUnit.UnitStatus.DELIVERED, PropertyUnit.UnitStatus.DELIVERED_DEEMED]:
                continue
            if rec.is_billed:
                if pct_val < rec.completion_percentage:
                    continue
                if rec.status == UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED and status_val != UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED:
                    continue

            if pct_val > 0 and status_val != UnitSiteProgressRecord.StageStatus.NOT_APPLICABLE:
                valid, prereq_errs = ProjectProgressCalculationService.validate_trade_prerequisites(
                    unit=rec.unit,
                    target_trade=rec.trade_stage
                )
                if not valid:
                    continue

            prev_pct = rec.completion_percentage
            prev_status = rec.status

            rec.status = status_val
            rec.completion_percentage = pct_val
            rec.version += 1
            if status_val == UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED:
                rec.verified_by = request.user
                rec.verified_at = timezone.now()

            # توليد Snag عند الرفض أو الاعتماد المشروط
            if status_val in [
                UnitSiteProgressRecord.StageStatus.REJECTED_DEFECT,
                UnitSiteProgressRecord.StageStatus.APPROVED_WITH_COMMENTS
            ]:
                severity_choice = (
                    UnitSnagItem.SnagSeverity.CRITICAL_BLOCKER
                    if status_val == UnitSiteProgressRecord.StageStatus.REJECTED_DEFECT
                    else UnitSnagItem.SnagSeverity.MAJOR
                )
                snag = UnitSnagItem.objects.create(
                    unit=rec.unit,
                    room_location=rec.get_trade_stage_display(),
                    category=UnitSnagItem.SnagCategory.CIVIL_MASONRY if hasattr(UnitSnagItem.SnagCategory, 'CIVIL_MASONRY') else 'OTHER',
                    severity=severity_choice,
                    description=_('ملاحظة جودة مسجلة من تحديث RFI للبند: %(stage)s') % {
                        'stage': rec.get_trade_stage_display()
                    },
                    contractor=rec.contractor,
                    status=UnitSnagItem.SnagStatus.OPEN,
                    created_by=request.user
                )
                rec.linked_snag = snag

            rec.save()

            SiteProgressAuditLog.objects.create(
                unit=rec.unit,
                unit_code_snapshot=rec.unit.unit_code,
                trade_stage=rec.trade_stage,
                previous_percentage=prev_pct,
                new_percentage=pct_val,
                previous_status=prev_status,
                new_status=status_val,
                defect_notes=f"تحديث مجمع RFI: {rfi_number}",
                changed_by=request.user
            )

            touched_units.add(rec.unit)
            count += 1

        for u in touched_units:
            ProjectProgressCalculationService.calculate_and_save_unit_progress(u)

        ProjectProgressCalculationService.rollup_project_and_block_progress(
            project=project,
            user=request.user,
            post_ifrs15=True
        )

        return JsonResponse({
            'success': True,
            'message': _('تم اعتماد وتحديث عدد %(count)s بند مرتبط برقم RFI: %(rfi)s بنجاح.') % {
                'count': count,
                'rfi': rfi_number
            },
            'updated_count': count,
        })


class ApiSiteProgressBatchSyncView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    واجهة برمجة التطبيقات (API) لمزامنة حزم المعاينات الميدانية المسجلة دون اتصال (Offline Mobile Sync)
    """
    permission_required = 'real_estate.can_verify_site_stages'

    def post(self, request):
        try:
            payload = json.loads(request.body.decode('utf-8'))
            stages_data = payload.get('stages', [])
            if not isinstance(stages_data, list):
                return JsonResponse({'success': False, 'error': 'Invalid payload format: stages must be a list'}, status=400)

            # 1. التحقق الاستباقي الصارم من نوع وصلاحية الحقول لكافة عناصر الحزمة قبل التعديل
            for item in stages_data:
                if not isinstance(item, dict):
                    return JsonResponse({'success': False, 'error': 'Invalid stage item format'}, status=400)
                if 'completion_percentage' in item and item['completion_percentage'] is not None:
                    try:
                        pct_chk = int(item['completion_percentage'])
                        if pct_chk < 0 or pct_chk > 100:
                            return JsonResponse({
                                'success': False,
                                'error': f"نسبة الإنجاز يجب أن تكون بين 0 و 100: {item['completion_percentage']}"
                            }, status=400)
                    except (ValueError, TypeError):
                        return JsonResponse({
                            'success': False,
                            'error': f"قيمة نسبة الإنجاز غير صالحة: {item['completion_percentage']}"
                        }, status=400)
                if 'status' in item and item['status'] is not None:
                    if item['status'] not in UnitSiteProgressRecord.StageStatus.values:
                        return JsonResponse({
                            'success': False,
                            'error': f"حالة البند غير صالحة: {item['status']}"
                        }, status=400)

            synced_count = 0
            synced_record_ids = []
            conflicts = []
            touched_units = set()

            with transaction.atomic():
                for item in stages_data:
                    rec_id = item.get('record_id')
                    sent_ver = item.get('version')
                    rec = UnitSiteProgressRecord.objects.select_related('unit__project').filter(pk=rec_id).first()
                    if not rec:
                        conflicts.append({'record_id': rec_id, 'unit_code': '', 'reason': 'not_found'})
                        continue

                    if rec.unit.status in [PropertyUnit.UnitStatus.DELIVERED, PropertyUnit.UnitStatus.DELIVERED_DEEMED]:
                        conflicts.append({'record_id': rec_id, 'unit_code': rec.unit.unit_code, 'reason': 'unit_already_delivered'})
                        continue

                    new_pct = int(item.get('completion_percentage', rec.completion_percentage))
                    new_status = item.get('status', rec.status)

                    contractor_val = item.get('contractor_id')
                    res_contractor_id = None
                    if contractor_val:
                        try:
                            res_contractor_id = int(contractor_val)
                        except ValueError:
                            pass

                    try:
                        updated_rec, snag_code, unit_pct = SiteProgressExecutionService.update_stage_record_atomic(
                            record_id=rec_id,
                            expected_version=sent_ver,
                            status_val=new_status,
                            completion_percentage=new_pct,
                            user=request.user,
                            contractor_id=res_contractor_id,
                            rfi_number=item.get('rfi_number', ''),
                            notes=item.get('notes', ''),
                            audit_note=_('مزامنة أجهزة دون اتصال (Offline Sync)')
                        )
                        touched_units.add(updated_rec.unit)
                        synced_count += 1
                        synced_record_ids.append(rec_id)
                    except ConcurrencyConflictError:
                        conflicts.append({'record_id': rec_id, 'unit_code': rec.unit.unit_code, 'reason': 'version_mismatch'})
                    except ValidationError as ve:
                        msg = ve.messages[0] if hasattr(ve, 'messages') and ve.messages else (ve.message if hasattr(ve, 'message') else str(ve))
                        conflicts.append({'record_id': rec_id, 'unit_code': rec.unit.unit_code, 'reason': msg})

                touched_projects = set()
                for u in touched_units:
                    ProjectProgressCalculationService.calculate_and_save_unit_progress(u)
                    if u.project:
                        touched_projects.add(u.project)

                for p in touched_projects:
                    ProjectProgressCalculationService.rollup_project_and_block_progress(
                        project=p,
                        user=request.user,
                        post_ifrs15=True
                    )

            return JsonResponse({
                'success': True,
                'synced_count': synced_count,
                'synced_record_ids': synced_record_ids,
                'conflicts': conflicts
            })
        except Exception as e:
            logger.error(f"Sync batch error: {e}", exc_info=True)
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
