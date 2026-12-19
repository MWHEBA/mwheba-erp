# -*- coding: utf-8 -*-
import datetime
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.middleware.module_control import ModuleAccessMiddleware
from core.models import SystemModule
from customer.models import Customer
from financial.models import AccountingPeriod, AccountType, ChartOfAccounts, Currency
from real_estate.models import (
    PropertyBlock,
    PropertyFloor,
    PropertyUnit,
    RealEstateProject,
    UnitBooking,
)

User = get_user_model()


@pytest.fixture
def sales_core_env(db, settings):
    """تهيئة بيئة الاختبار الموحدة لنطاق المبيعات والمشروعات والوحدات والمصفوفة والتسعير"""
    settings.SECURE_SSL_REDIRECT = False
    cache.clear()
    mod, _ = SystemModule.objects.update_or_create(
        code='real_estate',
        defaults={
            'name_ar': 'إدارة التطوير العقاري',
            'name_en': 'Real Estate Development',
            'url_namespace': 'real_estate',
            'is_enabled': True,
        },
    )
    ModuleAccessMiddleware.invalidate_cache()

    user = User.objects.create_superuser(
        username='sales_core_auditor',
        password='StrongPassword123!',
        email='sales_core@test.com',
    )
    client = Client()
    client.force_login(user)

    AccountingPeriod.objects.get_or_create(
        start_date=datetime.date(2026, 1, 1),
        end_date=datetime.date(2026, 12, 31),
        defaults={'name': 'فترة 2026', 'status': 'open'},
    )
    acc_type, _ = AccountType.objects.get_or_create(
        code='ASSET',
        defaults={'name': 'أصول', 'category': 'asset', 'nature': 'debit'},
    )
    cash_acc, _ = ChartOfAccounts.objects.get_or_create(
        code='11101',
        defaults={'name': 'الخزينة الرئيسية', 'account_type': acc_type, 'is_active': True, 'is_leaf': True},
    )
    receivable_acc, _ = ChartOfAccounts.objects.get_or_create(
        code='10399',
        defaults={'name': 'ذمم عملاء عقارات', 'account_type': acc_type, 'is_active': True, 'is_leaf': True},
    )
    Currency.objects.get_or_create(
        code='EGP',
        defaults={'name': 'جنيه مصري', 'is_functional': True, 'is_active': True},
    )

    return {
        'client': client,
        'user': user,
        'module': mod,
        'cash_acc': cash_acc,
        'receivable_acc': receivable_acc,
    }


@pytest.mark.django_db
def test_empty_db_all_get_routes_render_200(sales_core_env):
    """التحقق من سلامة جميع صفحات النطاق عند خلو قاعدة البيانات (Empty State Safety)"""
    client = sales_core_env['client']

    for url_name in [
        'real_estate:dashboard',
        'real_estate:project_list',
        'real_estate:project_create',
        'real_estate:unit_list',
        'real_estate:unit_create',
    ]:
        resp = client.get(reverse(url_name))
        assert resp.status_code == 200, f"Expected 200 for {url_name}, got {resp.status_code}"

    # AJAX empty responses
    proj_ajax = client.get(reverse('real_estate:project_list'), {'ajax': '1'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert proj_ajax.status_code == 200
    assert proj_ajax.json()['success'] is True
    assert proj_ajax.json()['total_count'] == 0

    unit_ajax = client.get(reverse('real_estate:unit_list'), {'ajax': '1'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert unit_ajax.status_code == 200
    assert unit_ajax.json()['success'] is True
    assert unit_ajax.json()['total_count'] == 0


@pytest.mark.django_db
def test_project_crud_and_validation_flows(sales_core_env):
    """اختبار إنشاء وتعديل وعرض وبحث المشروعات العقارية مع التحقق من المدخلات"""
    client = sales_core_env['client']

    # 1. Missing required fields -> redirect back to create
    resp_missing = client.post(reverse('real_estate:project_create'), {'code': '', 'name': ''})
    assert resp_missing.status_code == 302

    # 2. Invalid decimal -> redirect safely without 500
    resp_bad_dec = client.post(reverse('real_estate:project_create'), {
        'code': 'PRJ-BAD',
        'name': 'مشروع غير صالح',
        'total_land_area': 'not-a-number',
    })
    assert resp_bad_dec.status_code == 302
    assert not RealEstateProject.objects.filter(code='PRJ-BAD').exists()

    # 3. Valid project creation
    resp_create = client.post(reverse('real_estate:project_create'), {
        'code': 'PRJ-E2E-01',
        'name': 'كمبوند النيل التفاعلي',
        'project_type': RealEstateProject.ProjectType.RESIDENTIAL,
        'status': RealEstateProject.ProjectStatus.UNDER_CONSTRUCTION,
        'total_land_area': '5000.00',
        'gross_built_area': '12000.00',
        'start_date': '2026-01-01',
        'expected_completion_date': '2028-01-01',
    })
    assert resp_create.status_code == 302
    project = RealEstateProject.objects.get(code='PRJ-E2E-01')

    # 4. Duplicate code -> safe redirect without IntegrityError 500
    resp_dup = client.post(reverse('real_estate:project_create'), {
        'code': 'PRJ-E2E-01',
        'name': 'مشروع مكرر',
    })
    assert resp_dup.status_code == 302

    # 5. Project detail & header button text check
    resp_detail = client.get(reverse('real_estate:project_detail', kwargs={'pk': project.pk}))
    assert resp_detail.status_code == 200
    html_detail = resp_detail.content.decode('utf-8')
    assert 'المصفوفة المعمارية' in html_detail
    assert 'مصفوفة التسعير' in html_detail
    assert 'تعديل المشروع' in html_detail

    # 6. Project update GET & POST (regression check for is_archived vs is_active bug)
    resp_upd_get = client.get(reverse('real_estate:project_update', kwargs={'pk': project.pk}))
    assert resp_upd_get.status_code == 200

    resp_upd_post = client.post(reverse('real_estate:project_update', kwargs={'pk': project.pk}), {
        'name': 'كمبوند النيل المحدث',
        'project_type': RealEstateProject.ProjectType.MIXED_USE,
        'status': RealEstateProject.ProjectStatus.COMPLETED,
        'total_land_area': '5500.00',
        'gross_built_area': '13000.00',
    })
    assert resp_upd_post.status_code == 302
    project.refresh_from_db()
    assert project.name == 'كمبوند النيل المحدث'
    assert project.status == RealEstateProject.ProjectStatus.COMPLETED

    # 7. Project list & AJAX filter
    resp_list = client.get(reverse('real_estate:project_list'))
    assert resp_list.status_code == 200
    assert 'مشروع جديد' in resp_list.content.decode('utf-8')

    resp_ajax = client.get(
        reverse('real_estate:project_list'),
        {'q': 'PRJ-E2E-01', 'status': 'COMPLETED', 'ajax': '1'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert resp_ajax.status_code == 200
    data = resp_ajax.json()
    assert data['success'] is True
    assert data['total_count'] == 1
    assert 'PRJ-E2E-01' in data['table_html']


@pytest.mark.django_db
def test_unit_crud_matrix_booking_and_pricing_e2e(sales_core_env):
    """اختبار دورة الوحدة الكاملة: إنشاء/تعديل/بحث، المصفوفة، الحجز والإلغاء، ومصفوفة التسعير"""
    client = sales_core_env['client']
    user = sales_core_env['user']

    project = RealEstateProject.objects.create(
        code='PRJ-UNIT-01',
        name='برج الأفق',
        project_type=RealEstateProject.ProjectType.RESIDENTIAL,
        status=RealEstateProject.ProjectStatus.UNDER_CONSTRUCTION,
        total_land_area=Decimal('2000.00'),
        gross_built_area=Decimal('6000.00'),
        start_date='2026-01-01',
        expected_completion_date='2027-12-31',
        created_by=user,
    )
    block = PropertyBlock.objects.create(project=project, code='BLK-A', name='العمارة أ')
    floor = PropertyFloor.objects.create(block=block, floor_number=1, name='الطابق الأول')

    # Empty project matrix & pricing should render 200
    assert client.get(reverse('real_estate:project_matrix', kwargs={'project_id': project.pk})).status_code == 200
    assert client.get(reverse('real_estate:project_pricing', kwargs={'project_id': project.pk})).status_code == 200

    # 1. Unit create validation: missing floor -> safe 302 redirect (no IntegrityError)
    resp_no_floor = client.post(reverse('real_estate:unit_create'), {
        'project': project.pk,
        'unit_code': 'U-NOFLR',
        'gross_area': '120.00',
        'meter_price': '10000.00',
    })
    assert resp_no_floor.status_code == 302
    assert not PropertyUnit.objects.filter(unit_code='U-NOFLR').exists()

    # 2. Unit create validation: net_area > gross_area -> safe 302 redirect
    resp_bad_area = client.post(reverse('real_estate:unit_create'), {
        'project': project.pk,
        'block': block.pk,
        'floor': floor.pk,
        'unit_code': 'U-BADAREA',
        'gross_area': '100.00',
        'net_area': '120.00',
        'meter_price': '10000.00',
    })
    assert resp_bad_area.status_code == 302
    assert not PropertyUnit.objects.filter(unit_code='U-BADAREA').exists()

    # 3. Valid Unit creation
    resp_create = client.post(reverse('real_estate:unit_create'), {
        'project': project.pk,
        'block': block.pk,
        'floor': floor.pk,
        'unit_code': 'A-101',
        'unit_type': PropertyUnit.UnitType.APARTMENT,
        'gross_area': '150.00',
        'net_area': '130.00',
        'meter_price': '20000.00',
        'orientation': PropertyUnit.Orientation.NORTH,
        'view_type': PropertyUnit.ViewType.GARDEN_PARK,
        'finishing_type': PropertyUnit.FinishingType.SEMI_FINISHED,
    })
    assert resp_create.status_code == 302
    unit = PropertyUnit.objects.get(unit_code='A-101')
    assert unit.total_price == Decimal('3000000.00')

    # 4. Unit detail & update
    resp_detail = client.get(reverse('real_estate:unit_detail', kwargs={'pk': unit.pk}))
    assert resp_detail.status_code == 200
    assert 'تعديل الوحدة' in resp_detail.content.decode('utf-8')

    resp_upd_get = client.get(reverse('real_estate:unit_update', kwargs={'pk': unit.pk}))
    assert resp_upd_get.status_code == 200

    resp_upd_post = client.post(reverse('real_estate:unit_update', kwargs={'pk': unit.pk}), {
        'unit_type': PropertyUnit.UnitType.DUPLEX,
        'gross_area': '160.00',
        'net_area': '140.00',
        'meter_price': '21000.00',
        'garden_price': '50000.00',
        'parking_price': '100000.00',
        'orientation': PropertyUnit.Orientation.NORTH,
        'view_type': PropertyUnit.ViewType.MAIN_STREET,
        'finishing_type': PropertyUnit.FinishingType.FULLY_FINISHED,
    })
    assert resp_upd_post.status_code == 302
    unit.refresh_from_db()
    assert unit.unit_type == PropertyUnit.UnitType.DUPLEX
    assert unit.total_price == Decimal('3510000.00')

    # 5. Unit list & AJAX search
    resp_unit_list = client.get(reverse('real_estate:unit_list'))
    assert resp_unit_list.status_code == 200
    assert 'وحدة جديدة' in resp_unit_list.content.decode('utf-8')

    resp_unit_ajax = client.get(
        reverse('real_estate:unit_list'),
        {'q': 'A-101', 'project': str(project.pk), 'ajax': '1'},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert resp_unit_ajax.status_code == 200
    assert resp_unit_ajax.json()['total_count'] == 1

    # 6. Project matrix populated & ApiUnitDetailView
    resp_matrix = client.get(reverse('real_estate:project_matrix', kwargs={'project_id': project.pk}))
    assert resp_matrix.status_code == 200
    assert 'A-101' in resp_matrix.content.decode('utf-8')

    resp_api_detail = client.get(reverse('real_estate:api_unit_detail', kwargs={'unit_id': unit.pk}))
    assert resp_api_detail.status_code == 200
    detail_json = resp_api_detail.json()
    assert detail_json['success'] is True
    assert detail_json['unit']['unit_code'] == 'A-101'
    assert 'currency' in detail_json['unit']

    # 7. Booking API: validation + book + cancel + refund
    customer = Customer.objects.create(
        code='CUST-SC-01',
        name='عميل مبيعات عقارية',
        phone='01000000001',
        financial_account=sales_core_env['receivable_acc'],
    )
    resp_bad_book = client.post(
        reverse('real_estate:api_book_unit', kwargs={'unit_id': unit.pk}),
        data=json.dumps({'customer_id': customer.pk, 'holding_deposit': 'invalid'}),
        content_type='application/json',
    )
    assert resp_bad_book.status_code == 400

    resp_book = client.post(
        reverse('real_estate:api_book_unit', kwargs={'unit_id': unit.pk}),
        data=json.dumps({
            'customer_id': customer.pk,
            'holding_deposit': '50000.00',
            'expiry_days': 7,
            'payment_account_id': sales_core_env['cash_acc'].pk,
        }),
        content_type='application/json',
    )
    assert resp_book.status_code == 200
    book_json = resp_book.json()
    assert book_json['success'] is True
    booking_id = book_json['booking_id']

    resp_cancel = client.post(
        reverse('real_estate:api_cancel_booking', kwargs={'booking_id': booking_id}),
        data=json.dumps({'reason': 'تراجع العميل', 'disposition': 'REFUND'}),
        content_type='application/json',
    )
    assert resp_cancel.status_code == 200
    assert resp_cancel.json()['unit_status'] == 'AVAILABLE'

    resp_refund = client.post(
        reverse('real_estate:api_refund_booking', kwargs={'booking_id': booking_id}),
        data=json.dumps({
            'method': 'CASH',
            'payment_account_id': sales_core_env['cash_acc'].pk,
        }),
        content_type='application/json',
    )
    assert resp_refund.status_code == 200
    assert resp_refund.json()['success'] is True

    # 8. Pricing Matrix: Save config + Preview + Apply Bulk
    resp_save_pricing = client.post(
        reverse('real_estate:project_pricing', kwargs={'project_id': project.pk}),
        {
            'name': 'لائحة 2026',
            'base_meter_price': '25000.00',
            'base_floor_number': '1',
            'floor_rise_rate': '2.00',
            'north_orientation_premium': '5.00',
            'main_street_view_premium': '6.00',
            'garden_park_view_premium': '5.00',
            'pool_water_view_premium': '7.00',
            'internal_court_discount': '5.00',
            'corner_unit_premium': '4.00',
            'parking_slot_price': '150000.00',
            'fully_finished_meter_addon': '4000.00',
            'maintenance_deposit_rate': '8.00',
        },
    )
    assert resp_save_pricing.status_code == 200
    assert resp_save_pricing.json()['success'] is True

    resp_preview = client.get(reverse('real_estate:api_preview_pricing', kwargs={'project_id': project.pk}))
    assert resp_preview.status_code == 200
    assert resp_preview.json()['success'] is True

    resp_apply = client.post(reverse('real_estate:api_apply_bulk_pricing', kwargs={'project_id': project.pk}))
    assert resp_apply.status_code == 200
    assert resp_apply.json()['success'] is True


def test_sales_core_templates_ui_and_url_standards():
    """التحقق من التزام القوالب بقواعد التصميم والمسارات وتوقيت Toastr والمصطلحات"""
    base_dir = Path(__file__).resolve().parents[2] / 'templates' / 'real_estate'
    owned_templates = [
        base_dir / 'dashboard.html',
        base_dir / 'project_list.html',
        base_dir / 'project_detail.html',
        base_dir / 'project_form.html',
        base_dir / 'unit_list.html',
        base_dir / 'unit_detail.html',
        base_dir / 'unit_form.html',
        base_dir / 'matrix.html',
        base_dir / 'pricing_matrix.html',
        base_dir / 'partials' / 'project_table.html',
        base_dir / 'partials' / 'unit_table.html',
        base_dir / 'partials' / 'matrix_floor_row.html',
        base_dir / 'partials' / 'matrix_unit_tile.html',
        base_dir / 'partials' / 'readiness_kpi_cards.html',
        base_dir / 'modals' / 'unit_quick_view_modal.html',
        base_dir / 'modals' / 'book_unit_modal.html',
    ]

    for tpl_path in owned_templates:
        text = tpl_path.read_text(encoding='utf-8')
        assert 'مستودع' not in text, f"Forbidden terminology 'مستودع' in {tpl_path.name}"
        assert 'gradient' not in text.lower(), f"Forbidden CSS gradient in {tpl_path.name}"
        assert 'btn-close-white' not in text, f"Forbidden btn-close-white in {tpl_path.name}"
        assert not re.search(r'#[0-9a-fA-F]{3,6}', text), f"Hardcoded hex color in {tpl_path.name}"

    unit_list_text = (base_dir / 'unit_list.html').read_text(encoding='utf-8')
    assert '/api/units/${unitId}/detail/' not in unit_list_text

    matrix_text = (base_dir / 'matrix.html').read_text(encoding='utf-8')
    assert '/api/units/${unitId}/detail/' not in matrix_text
    assert '3100' in matrix_text

    pricing_text = (base_dir / 'pricing_matrix.html').read_text(encoding='utf-8')
    assert 'apply-bulk/' not in pricing_text
    assert '3100' in pricing_text
