# -*- coding: utf-8 -*-
"""
Site Reports Views - تقارير الموقع، اليوميات الميدانية، محضر استلام الدور، وتصدير Excel
"""
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Avg, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views import View

from real_estate.forms.engineering_forms import SiteDailyLogForm
from real_estate.models import (
    PropertyBlock,
    PropertyFloor,
    PropertyUnit,
    RealEstateProject,
    UnitSiteProgressRecord,
    UnitSnagItem,
)
from real_estate.views.validation_helpers import sanitize_filename_segment
from users.mixins import SmartPermissionRequiredMixin


class SiteDailyLogCreateView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تسجيل يومية الموقع الميدانية (FIDIC Standard Daily Log)
    """
    permission_required = 'real_estate.can_record_site_log'

    def get(self, request, project_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)
        form = SiteDailyLogForm(initial={'project': project, 'log_date': timezone.localdate()})
        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('إدارة المشروعات العقارية'), 'url': reverse('real_estate:project_list'), 'icon': 'fa-city'},
            {'title': project.name, 'url': reverse('real_estate:project_detail', kwargs={'pk': project.pk})},
            {'title': _('تسجيل يومية موقع ميدانية'), 'active': True},
        ]
        return render(request, 'real_estate/site_daily_log_form.html', {
            'title': _('تسجيل يومية موقع ميدانية'),
            'icon': 'fas fa-clipboard-list',
            'form': form,
            'project': project,
            'breadcrumb_items': breadcrumb_items
        })

    def post(self, request, project_id):
        project = get_object_or_404(RealEstateProject, pk=project_id)
        form = SiteDailyLogForm(request.POST)
        if form.is_valid():
            log_instance = form.save(commit=False)
            log_instance.project = project
            log_instance.recorded_by = request.user
            log_instance.save()
            messages.success(request, _('تم توثيق يومية الموقع الميدانية بنجاح.'))
            return redirect('real_estate:site_project_report', project_id=project.id)

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('إدارة المشروعات العقارية'), 'url': reverse('real_estate:project_list'), 'icon': 'fa-city'},
            {'title': project.name, 'url': reverse('real_estate:project_detail', kwargs={'pk': project.pk})},
            {'title': _('تسجيل يومية موقع ميدانية'), 'active': True},
        ]
        return render(request, 'real_estate/site_daily_log_form.html', {
            'title': _('تسجيل يومية موقع ميدانية'),
            'icon': 'fas fa-clipboard-list',
            'form': form,
            'project': project,
            'breadcrumb_items': breadcrumb_items
        })


class SiteFloorInspectionPrintView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    كراسة ومحضر استلام أعمال الدور المعتمد للاستشاري (Printable A4 Floor Sign-off Dossier):
    - تصميم A4 مهيأ للطباعة الرسمية والمطابقة الميدانية.
    - يحتوي على جداول شقق الدور وحالة كل بند واسم المقاول المنفذ.
    - يتضمن مربعات التوقيعات الثلاثية الحية وكود الـ QR للتحقق الرقمي.
    """
    permission_required = 'real_estate.view_unitsiteprogressrecord'

    def get(self, request, floor_id):
        floor = get_object_or_404(
            PropertyFloor.objects.select_related('block__project'),
            pk=floor_id
        )
        project = floor.block.project
        units = floor.units.filter(is_active=True).order_by('unit_code')

        records = UnitSiteProgressRecord.objects.filter(
            unit__in=units
        ).select_related('contractor', 'linked_snag')

        matrix_data = {u.id: {} for u in units}
        for rec in records:
            matrix_data[rec.unit_id][rec.trade_stage] = rec

        trade_choices = UnitSiteProgressRecord.InspectionTrade.choices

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

        context = {
            'floor': floor,
            'project': project,
            'units': units,
            'unit_rows': unit_rows,
            'matrix_data': matrix_data,
            'trade_choices': trade_choices,
            'print_date': timezone.localdate(),
            'inspector': request.user,
        }
        return render(request, 'real_estate/site_floor_inspection_dossier.html', context)


class ExportSiteProgressExcelView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    تصدير تقرير ومصفوفة الموقع الميدانية إلى إكسيل احترافي (openpyxl):
    - توجيه RTL إجباري.
    - ترويسة ثنائية المستويات مدمجة (Two-Tier Headers).
    - تجميد الألواح على أعمدة الوحدة والدور.
    - أرقام مئوية حقيقية صالحة للعمليات الحسابية.
    """
    permission_required = 'real_estate.view_unitsiteprogressrecord'

    def get(self, request, project_id):
        import openpyxl
        from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        from django.http import HttpResponse

        project = get_object_or_404(RealEstateProject, pk=project_id)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = f"Site_{project.code[:15]}"
        ws.views.sheetView[0].rightToLeft = True

        # الأنماط والتنسيقات المسطحة
        header_fill = PatternFill(start_color="F2F4F7", end_color="F2F4F7", fill_type="solid")
        title_font = Font(name="Arial", size=12, bold=True, color="101828")
        data_font = Font(name="Arial", size=10)
        center_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
        thin_border = Border(
            left=Side(style='thin', color='D0D5DD'),
            right=Side(style='thin', color='D0D5DD'),
            top=Side(style='thin', color='D0D5DD'),
            bottom=Side(style='thin', color='D0D5DD')
        )

        # الترويسة الرئيسية
        ws.merge_cells('A1:C1')
        ws['A1'] = f"{project.name} - مصفوفة المتابعة الميدانية للوحدات"
        ws['A1'].font = title_font
        ws['A1'].alignment = Alignment(horizontal="right", vertical="center")

        ws.append([])  # سطر فارغ

        # إعداد أعمدة الجدول
        headers = [
            'البلوك / العمارة',
            'الطابق',
            'كود الوحدة',
            'نسبة إنجاز الوحدة %',
        ]
        trade_choices = UnitSiteProgressRecord.InspectionTrade.choices
        for trade_k, trade_label in trade_choices:
            headers.append(str(trade_label))

        ws.append(headers)
        header_row_idx = ws.max_row
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=header_row_idx, column=col_idx)
            cell.font = Font(name="Arial", size=10, bold=True, color="344054")
            cell.fill = header_fill
            cell.alignment = center_align
            cell.border = thin_border

        # تجميد الألواح عند العمود E
        ws.freeze_panes = 'E4'

        units = PropertyUnit.objects.filter(
            project=project,
            is_active=True
        ).select_related('block', 'floor').order_by('block__code', '-floor__floor_number', 'unit_code')

        records = UnitSiteProgressRecord.objects.filter(
            unit__in=units
        )
        rec_map = {(r.unit_id, r.trade_stage): r.completion_percentage for r in records}

        for u in units:
            row_data = [
                u.block.name if u.block else '-',
                u.floor.name if u.floor else str(u.floor.floor_number if u.floor else '-'),
                u.unit_code,
                float(u.progress_percentage) / 100.0,
            ]
            for trade_key, trade_lbl_val in trade_choices:
                val = rec_map.get((u.id, trade_key), 0)
                row_data.append(float(val) / 100.0)

            ws.append(row_data)
            row_idx = ws.max_row

            # تنسيق النسب المئوية
            ws.cell(row=row_idx, column=4).number_format = '0.0%'
            for col_i in range(5, len(row_data) + 1):
                c = ws.cell(row=row_idx, column=col_i)
                c.number_format = '0%'
                c.alignment = center_align
                c.border = thin_border

        # ضبط عرض الأعمدة
        for col in ws.columns:
            max_len = max(len(str(cell.value or '')) for cell in col)
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

        response = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        safe_code = sanitize_filename_segment(project.code, 'project')
        response['Content-Disposition'] = f'attachment; filename="site_progress_{safe_code}_{timezone.localdate().strftime("%Y%m%d")}.xlsx"'
        wb.save(response)
        return response


class SiteReportsLandingView(LoginRequiredMixin, SmartPermissionRequiredMixin, View):
    """
    شاشة الهبوط المركزية لمتابعة وتقارير المواقع الميدانية (Central Site Reports Landing View):
    - استعراض مشروعات التطوير العقاري التنفيذية النشطة بمؤشرات لحظية.
    - مؤشرات تنفيذ مجمعة (إجمالي المشروعات، البلوكات، الوحدات، متوسط الإنجاز، الملاحظات المفتوحة).
    - روابط مباشرة لمصفوفة البنود الـ 32، شجرة WBS، يوميات الموقع، وتنبيهات الأقساط الهندسية.
    """
    permission_required = 'real_estate.view_realestateproject'

    def get(self, request):
        search_query = request.GET.get('q', '').strip()
        status_filter = request.GET.get('status', '').strip()

        base_projects = RealEstateProject.objects.filter(is_archived=False)

        # حساب المؤشرات الإجمالية العامة (Global Executive KPIs)
        total_projects = base_projects.count()
        total_blocks = PropertyBlock.objects.filter(project__is_archived=False).count()
        total_units = PropertyUnit.objects.filter(project__is_archived=False, is_active=True).count()
        avg_progress = base_projects.aggregate(avg=Avg('construction_progress_percentage'))['avg'] or Decimal('0.00')
        open_snags = UnitSnagItem.objects.filter(
            status__in=[UnitSnagItem.SnagStatus.OPEN, UnitSnagItem.SnagStatus.IN_PROGRESS]
        ).count()
        critical_snags = UnitSnagItem.objects.filter(
            severity=UnitSnagItem.SnagSeverity.CRITICAL_BLOCKER,
            status__in=[UnitSnagItem.SnagStatus.OPEN, UnitSnagItem.SnagStatus.IN_PROGRESS]
        ).count()

        # التصفية والبحث
        projects_qs = base_projects
        if search_query:
            projects_qs = projects_qs.filter(
                Q(name__icontains=search_query) | Q(code__icontains=search_query)
            )
        if status_filter:
            projects_qs = projects_qs.filter(status=status_filter)

        projects_qs = projects_qs.prefetch_related('blocks', 'units').order_by('code')

        # تجهيز كروت المشروعات ببيانات إحصائية
        project_cards = []
        for p in projects_qs:
            blocks_cnt = p.blocks.count()
            units_cnt = p.units.filter(is_active=True).count()
            project_snags = UnitSnagItem.objects.filter(
                unit__project=p,
                status__in=[UnitSnagItem.SnagStatus.OPEN, UnitSnagItem.SnagStatus.IN_PROGRESS]
            ).count()
            wbs_count = p.wbs_activities.count()

            project_cards.append({
                'project': p,
                'blocks_count': blocks_cnt,
                'units_count': units_cnt,
                'open_snags_count': project_snags,
                'wbs_count': wbs_count,
                'progress_percentage': p.construction_progress_percentage or Decimal('0.00'),
            })

        breadcrumb_items = [
            {'title': _('الرئيسية'), 'url': reverse('core:dashboard'), 'icon': 'fa-home'},
            {'title': _('إدارة المشروعات العقارية'), 'url': reverse('real_estate:project_list'), 'icon': 'fa-city'},
            {'title': _('متابعة المواقع والتنفيذ الميداني'), 'active': True},
        ]

        header_buttons = [
            {
                'url': reverse('real_estate:project_list'),
                'text': _('دليل المشروعات'),
                'icon': 'fa-building',
                'class': 'btn-outline-secondary',
            },
            {
                'url': reverse('real_estate:snag_list'),
                'text': _('ملاحظات الفحص (Snag List)'),
                'icon': 'fa-clipboard-check',
                'class': 'btn-outline-danger',
            },
            {
                'url': reverse('real_estate:milestone_collection_alerts'),
                'text': _('تنبيهات الأقساط الهندسية'),
                'icon': 'fa-bell',
                'class': 'btn-outline-primary',
            },
        ]

        context = {
            'title': _('لوحة متابعة تقارير الموقع الميدانية'),
            'icon': 'fas fa-hard-hat',
            'project_cards': project_cards,
            'total_projects': total_projects,
            'total_blocks': total_blocks,
            'total_units': total_units,
            'avg_progress': Decimal(str(avg_progress)).quantize(Decimal('0.01')),
            'open_snags': open_snags,
            'critical_snags': critical_snags,
            'search_query': search_query,
            'status_filter': status_filter,
            'status_choices': RealEstateProject.ProjectStatus.choices,
            'breadcrumb_items': breadcrumb_items,
            'header_buttons': header_buttons,
            'active_menu': 're_projects',
            'active_submenu': 'site_reports_landing',
        }
        return render(request, 'real_estate/site_reports_landing.html', context)
