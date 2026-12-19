# -*- coding: utf-8 -*-
"""
اختبارات التدقيق الشامل لتقارير القطاع العقاري (E2E Reports Audit)
تغطي المسارات السبعة للتقارير في حالتي قاعدة البيانات الفارغة والممتلئة،
بالإضافة إلى التحقق من الصلاحيات وسلامة القوالب والروابط.
"""
import glob
import io
import re
from datetime import date, timedelta
from decimal import Decimal

import openpyxl
import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from cheques.models.allocation import AllocationStatus, ChequeInvoiceAllocation
from cheques.models.cheque import Cheque, ChequeStatus, ChequeType
from core.middleware.module_control import ModuleAccessMiddleware
from core.models import SystemModule
from customer.models import Customer
from financial.models import AccountType, ChartOfAccounts, Currency
from real_estate.models import (
    BrokerCommission,
    ContractorProgressCertificate,
    PropertyBlock,
    PropertyContract,
    PropertyFloor,
    PropertyHandoverReceipt,
    PropertyUnit,
    RealEstateBroker,
    RealEstateProject,
)
from sale.models.installments import InstallmentItem, InstallmentPlan
from supplier.models import Supplier

User = get_user_model()

REPORT_URL_NAMES = [
    'real_estate:report_dual_subledger',
    'real_estate:report_cash_flow',
    'real_estate:report_wip_revenue',
    'real_estate:report_broker_commissions',
    'real_estate:report_tower_sales_brief',
    'real_estate:report_tower_sales_brief_print',
    'real_estate:report_tower_sales_brief_export',
]


@pytest.fixture
def enable_re_module(db, settings):
    settings.SECURE_SSL_REDIRECT = False
    cache.delete('enabled_modules_set')
    cache.delete('module_namespace_map')
    mod, _ = SystemModule.objects.get_or_create(
        code='real_estate',
        defaults={'name_ar': 'القطاع العقاري', 'is_enabled': True},
    )
    if not mod.is_enabled:
        mod.is_enabled = True
        mod.save()
    ModuleAccessMiddleware.invalidate_cache()
    return mod


@pytest.fixture
def admin_client(enable_re_module):
    user = User.objects.create_superuser(
        username='reports_audit_admin',
        email='reports_audit_admin@test.com',
        password='password123',
    )
    client = Client()
    client.force_login(user)
    return client, user


@pytest.fixture
def populated_reports_data(enable_re_module):
    user = User.objects.create_superuser(
        username='reports_pop_admin',
        email='reports_pop_admin@test.com',
        password='password123',
    )
    currency, _ = Currency.objects.get_or_create(
        code='EGP',
        defaults={'name': 'جنيه مصري', 'symbol': 'ج.م', 'is_functional': True, 'decimal_places': 2},
    )
    asset_type, _ = AccountType.objects.get_or_create(
        code='asset',
        defaults={'name': 'أصول', 'category': 'asset', 'nature': 'debit'},
    )
    liability_type, _ = AccountType.objects.get_or_create(
        code='liability',
        defaults={'name': 'خصوم', 'category': 'liability', 'nature': 'credit'},
    )
    ChartOfAccounts.objects.get_or_create(
        code='21102',
        defaults={'name': 'التزامات عقود عملاء عقاري', 'account_type': liability_type, 'is_active': True},
    )
    ChartOfAccounts.objects.get_or_create(
        code='12101',
        defaults={'name': 'مشروعات تحت التنفيذ WIP', 'account_type': asset_type, 'is_active': True},
    )

    project = RealEstateProject.objects.create(
        code='PRJ-AUD-01',
        name='مشروع التدقيق العقاري',
        project_type=RealEstateProject.ProjectType.RESIDENTIAL,
        status=RealEstateProject.ProjectStatus.UNDER_CONSTRUCTION,
        start_date=date(2025, 1, 1),
        expected_completion_date=date(2027, 12, 31),
        total_land_area=Decimal('3000.00'),
        gross_built_area=Decimal('10000.00'),
        created_by=user,
    )
    block = PropertyBlock.objects.create(
        project=project,
        code='BLK-AUD-1',
        name='برج التدقيق أ',
        construction_progress_percentage=Decimal('45.00'),
    )
    # دور بدون اسم لاختبار آلية السقوط التلقائي لرقم الدور
    floor = PropertyFloor.objects.create(
        block=block,
        floor_number=4,
        name='',
    )
    unit = PropertyUnit.objects.create(
        project=project,
        floor=floor,
        block=block,
        unit_code='AUD-401',
        gross_area=Decimal('140.00'),
        net_area=Decimal('120.00'),
        meter_price=Decimal('15000.00'),
        base_price=Decimal('2100000.00'),
        total_price=Decimal('2100000.00'),
        status=PropertyUnit.UnitStatus.CONTRACTED,
    )
    customer = Customer.objects.create(
        name='عميل تدقيق التقارير',
        code='CUST-AUD-1',
        phone='01000000099',
    )
    plan = InstallmentPlan.objects.create(
        customer=customer,
        total_principal=Decimal('1800000.00'),
        total_amount=Decimal('1800000.00'),
        down_payment=Decimal('0.00'),
        number_of_installments=2,
        start_date=timezone.localdate(),
        created_by=user,
    )
    inst1 = InstallmentItem.objects.create(
        plan=plan,
        installment_number=1,
        due_date=timezone.localdate() + timedelta(days=30),
        principal_amount=Decimal('900000.00'),
        total_amount=Decimal('900000.00'),
        paid_amount=Decimal('0.00'),
    )
    inst2 = InstallmentItem.objects.create(
        plan=plan,
        installment_number=2,
        due_date=timezone.localdate() + timedelta(days=60),
        principal_amount=Decimal('900000.00'),
        total_amount=Decimal('900000.00'),
        paid_amount=Decimal('0.00'),
    )
    contract = PropertyContract.objects.create(
        contract_number='CNT-AUD-001',
        project=project,
        unit=unit,
        customer=customer,
        currency=currency,
        contract_date=timezone.localdate(),
        delivery_date=timezone.localdate() + timedelta(days=365),
        final_contract_price=Decimal('2100000.00'),
        down_payment=Decimal('300000.00'),
        installment_plan=plan,
        status=PropertyContract.ContractStatus.ACTIVE,
        created_by=user,
    )

    # شيك مطبق وشيك معكوس للتأكد من استبعاد الشيكات المعكوسة من حافظة التقرير
    chq_applied = Cheque.objects.create(
        cheque_number='CHQ-AUD-1',
        cheque_type=ChequeType.RECEIVABLE,
        amount=Decimal('900000.00'),
        currency=currency,
        issue_date=timezone.localdate(),
        due_date=timezone.localdate() + timedelta(days=30),
        status=ChequeStatus.IN_PORTFOLIO,
        customer=customer,
        created_by=user,
    )
    ChequeInvoiceAllocation.objects.create(
        cheque=chq_applied,
        installment_item=inst1,
        allocated_amount=Decimal('900000.00'),
        allocated_amount_functional=Decimal('900000.00'),
        allocation_date=timezone.localdate(),
        allocation_status=AllocationStatus.APPLIED,
    )
    chq_reversed = Cheque.objects.create(
        cheque_number='CHQ-AUD-2',
        cheque_type=ChequeType.RECEIVABLE,
        amount=Decimal('500000.00'),
        currency=currency,
        issue_date=timezone.localdate(),
        due_date=timezone.localdate() + timedelta(days=60),
        status=ChequeStatus.IN_PORTFOLIO,
        customer=customer,
        created_by=user,
    )
    ChequeInvoiceAllocation.objects.create(
        cheque=chq_reversed,
        installment_item=inst2,
        allocated_amount=Decimal('500000.00'),
        allocated_amount_functional=Decimal('500000.00'),
        allocation_date=timezone.localdate(),
        allocation_status=AllocationStatus.REVERSED,
    )

    supplier = Supplier.objects.create(
        name='مقاول تدقيق التقارير',
        code='SUP-AUD-1',
        phone='01000000088',
    )
    ContractorProgressCertificate.objects.create(
        certificate_number='CERT-AUD-01',
        project=project,
        contractor=supplier,
        currency=currency,
        period_start=timezone.localdate() - timedelta(days=30),
        period_end=timezone.localdate(),
        current_period_work=Decimal('400000.00'),
        materials_on_site=Decimal('50000.00'),
        net_amount=Decimal('450000.00'),
        status=ContractorProgressCertificate.CertificateStatus.APPROVED,
        created_by=user,
    )

    broker = RealEstateBroker.objects.create(
        code='BRK-AUD-1',
        name='شركة وساطة التدقيق',
        broker_type=RealEstateBroker.BrokerType.AGENCY,
        default_commission_rate=Decimal('2.00'),
        is_active=True,
        created_by=user,
    )
    BrokerCommission.objects.create(
        broker=broker,
        contract=contract,
        commission_rate=Decimal('2.00'),
        total_commission_amount=Decimal('42000.00'),
        staged_tranche_1_amount=Decimal('21000.00'),
        staged_tranche_2_amount=Decimal('21000.00'),
        tranche_1_status=BrokerCommission.TrancheStatus.PAID,
        tranche_2_status=BrokerCommission.TrancheStatus.PENDING,
    )

    client = Client()
    client.force_login(user)
    return {
        'client': client,
        'user': user,
        'project': project,
        'block': block,
        'contract': contract,
        'broker': broker,
        'customer': customer,
    }


@pytest.mark.django_db
@pytest.mark.parametrize('url_name', REPORT_URL_NAMES)
def test_all_report_routes_empty_db(admin_client, url_name):
    """التحقق من استجابة جميع مسارات التقارير السبعة بنجاح (200 OK) على قاعدة بيانات فارغة."""
    client, _ = admin_client
    resp = client.get(reverse(url_name))
    assert resp.status_code == 200
    if url_name == 'real_estate:report_tower_sales_brief_export':
        assert 'spreadsheetml.sheet' in resp['Content-Type']
        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        ws = wb.active
        assert ws.views.sheetView[0].rightToLeft is True
    else:
        assert resp.content


@pytest.mark.django_db
def test_all_report_routes_populated_db_and_filters(populated_reports_data):
    """التحقق من عمل جميع مسارات التقارير السبعة مع بيانات فعلية وفلاتر متعددة."""
    client = populated_reports_data['client']
    project = populated_reports_data['project']
    block = populated_reports_data['block']
    broker = populated_reports_data['broker']
    customer = populated_reports_data['customer']

    # 1. كشف الحساب المزدوج
    r1 = client.get(reverse('real_estate:report_dual_subledger'), {
        'project': project.id,
        'customer': customer.id,
        'q': 'CNT-AUD-001',
        'clearance': 'OPEN_BALANCE',
    })
    assert r1.status_code == 200
    assert 'CNT-AUD-001' in r1.content.decode('utf-8')

    # 2. رادار التدفقات النقدية (مع تواريخ صالحة وغير صالحة)
    r2 = client.get(reverse('real_estate:report_cash_flow'), {
        'project': project.id,
        'date_from': '2025-01-01',
        'date_to': '2030-12-31',
    })
    assert r2.status_code == 200
    assert 'CNT-AUD-001' in r2.content.decode('utf-8')
    r2_invalid = client.get(reverse('real_estate:report_cash_flow'), {
        'date_from': 'not-a-date',
        'date_to': 'bad-date',
    })
    assert r2_invalid.status_code == 200

    # 3. تقرير تكاليف المشروعات WIP وإيرادات IFRS 15
    r3 = client.get(reverse('real_estate:report_wip_revenue'), {
        'project': project.id,
        'status': RealEstateProject.ProjectStatus.UNDER_CONSTRUCTION,
    })
    assert r3.status_code == 200
    assert 'PRJ-AUD-01' in r3.content.decode('utf-8')

    # 4. تقرير عمولات الوسطاء
    r4 = client.get(reverse('real_estate:report_broker_commissions'), {
        'broker': broker.id,
        'project': project.id,
        'tranche_status': BrokerCommission.TrancheStatus.PAID,
    })
    assert r4.status_code == 200
    assert 'شركة وساطة التدقيق' in r4.content.decode('utf-8')

    # 5. الموقف التنفيذي ومبيعات الأبراج (مع التحقق من استبعاد الشيك المعكوس واسم الدور التلقائي)
    r5 = client.get(reverse('real_estate:report_tower_sales_brief'), {
        'project': project.id,
        'block': block.id,
    })
    assert r5.status_code == 200
    html5 = r5.content.decode('utf-8')
    assert 'AUD-401' in html5
    assert r5.context['unit_rows'][0]['floor_name'] not in ('', '-')
    assert r5.context['total_cheques_in_vault_func'] == Decimal('900000.00')

    # 6. نسخة الطباعة الرسمية لتقرير الأبراج
    r6 = client.get(reverse('real_estate:report_tower_sales_brief_print'), {
        'project': project.id,
        'block': block.id,
    })
    assert r6.status_code == 200
    assert 'AUD-401' in r6.content.decode('utf-8')

    # 7. تصدير إكسيل لتقرير الأبراج
    r7 = client.get(reverse('real_estate:report_tower_sales_brief_export'), {
        'project': project.id,
        'block': block.id,
    })
    assert r7.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r7.content))
    ws = wb.active
    sheet_text = ' '.join(
        str(cell.value) for row in ws.iter_rows() for cell in row if cell.value is not None
    )
    assert 'AUD-401' in sheet_text
    assert 'CNT-AUD-001' in sheet_text


@pytest.mark.django_db
def test_report_routes_require_auth_and_permissions(enable_re_module):
    """التحقق من منع الوصول غير المصرح به لمسارات التقارير."""
    anon = Client()
    for url_name in REPORT_URL_NAMES:
        resp = anon.get(reverse(url_name))
        assert resp.status_code in (302, 403)

    plain_user = User.objects.create_user(
        username='plain_reports_user',
        email='plain@test.com',
        password='password123',
    )
    c = Client()
    c.force_login(plain_user)
    for url_name in [
        'real_estate:report_tower_sales_brief',
        'real_estate:report_tower_sales_brief_print',
        'real_estate:report_tower_sales_brief_export',
    ]:
        assert c.get(reverse(url_name)).status_code == 403


def test_report_templates_ui_rules_and_cross_app_url_integrity():
    """
    تدقيق التزام قوالب التقارير بقواعد الألوان والخطوط والمصطلحات،
    وسلامة جميع روابط real_estate في القوالب.
    """
    for path in glob.glob('templates/real_estate/reports/*.html'):
        with open(path, encoding='utf-8') as f:
            text = f.read()
        assert not re.findall(r'#[0-9a-fA-F]{3,8}\b', text), f'Hardcoded hex in {path}'
        assert not re.findall(r'rgba?\([^)]+\)', text), f'Hardcoded rgb/rgba in {path}'
        assert not re.findall(r'hsla?\([^)]+\)', text), f'Hardcoded hsl/hsla in {path}'
        assert not re.findall(r'gradient\(', text, re.I), f'CSS gradient in {path}'
        assert not re.findall(r'font-family\s*:', text, re.I), f'Font override in {path}'
        assert 'مستودع' not in text, f'Forbidden term مستودع in {path}'

    with open('real_estate/urls.py', encoding='utf-8') as f:
        defined_names = set(re.findall(r"name=['\"]([^'\"]+)['\"]", f.read()))

    for path in glob.glob('templates/**/*.html', recursive=True):
        with open(path, encoding='utf-8', errors='ignore') as f:
            for line_no, line in enumerate(f, 1):
                for m in re.finditer(r"real_estate:([a-zA-Z0-9_]+)", line):
                    name = m.group(1)
                    assert name in defined_names, f'Broken URL real_estate:{name} at {path}:{line_no}'
