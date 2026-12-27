# -*- coding: utf-8 -*-
"""
Phase 2 Tests: Finishing Financial AJAX Endpoints, RBAC Enforcement, and Admin Registration
"""
import inspect
from datetime import date
from decimal import Decimal

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import models as django_models
from django.urls import reverse

from core.models import SystemModule
from customer.models import Customer
from financial.models import AccountingPeriod, AccountType, ChartOfAccounts, Currency
from real_estate.models import finishing as finishing_models
from real_estate.models import (
    FinishingAdvanceDeposit,
    FinishingAsBuiltReconciliation,
    FinishingCancellationSettlement,
    PropertyBlock,
    PropertyContract,
    PropertyFloor,
    PropertyUnit,
    RealEstateProject,
    UnitFinishingOrder,
)

User = get_user_model()


@pytest.fixture
def p2_finishing_setup(db):
    SystemModule.objects.update_or_create(
        code='real_estate',
        defaults={'name_ar': 'العقارات', 'name_en': 'Real Estate', 'is_enabled': True},
    )
    superuser = User.objects.create_superuser(
        username='p2_fin_admin',
        email='p2_fin_admin@example.com',
        password='password123',
    )
    plain_user = User.objects.create_user(
        username='p2_fin_plain',
        email='p2_fin_plain@example.com',
        password='password123',
    )
    today = date.today()
    AccountingPeriod.objects.get_or_create(
        name=f"P2FIN-{today.year}-{today.month}",
        period_number=today.month,
        start_date=today.replace(day=1),
        end_date=today.replace(day=28),
        defaults={'status': 'open', 'created_by': superuser},
    )
    egp, _ = Currency.objects.get_or_create(
        code='EGP',
        defaults={'name': 'جنيه مصري', 'symbol': 'ج.م', 'is_functional': True},
    )
    asset_type, _ = AccountType.objects.get_or_create(
        code='ASSET',
        defaults={'name': 'الأصول', 'name_en': 'Assets', 'category': 'asset', 'is_active': True},
    )
    liab_type, _ = AccountType.objects.get_or_create(
        code='LIABILITY',
        defaults={'name': 'الخصوم', 'name_en': 'Liabilities', 'category': 'liability', 'is_active': True},
    )
    rev_type, _ = AccountType.objects.get_or_create(
        code='REVENUE',
        defaults={'name': 'الإيرادات', 'name_en': 'Revenue', 'category': 'revenue', 'is_active': True},
    )
    for code, name, atype in [
        ('11245', 'عملاء تشطيبات وتعديلات وحدات', asset_type),
        ('41102', 'إيرادات أعمال تشطيب وتعديلات عملاء', rev_type),
        ('21325', 'ضريبة الجدول 5% كود T2', liab_type),
        ('21103', 'دفعات مقدمة تشطيبات', liab_type),
        ('11175', 'حساب الضمان المصرفي للتشطيبات', asset_type),
    ]:
        ChartOfAccounts.objects.get_or_create(
            code=code,
            defaults={'name': name, 'account_type': atype, 'is_leaf': True, 'is_active': True, 'created_by': superuser},
        )

    customer = Customer.objects.create(name='عميل تشطيب المرحلة 2', code='C-P2F', phone='01012340000')
    project = RealEstateProject.objects.create(
        name='مشروع تشطيب 2', code='P2F-PRJ', start_date=date(2025, 1, 1),
        expected_completion_date=date(2027, 12, 31), created_by=superuser,
    )
    block = PropertyBlock.objects.create(project=project, name='B1', code='B1')
    floor = PropertyFloor.objects.create(block=block, floor_number=1, name='F1')
    unit = PropertyUnit.objects.create(
        project=project, block=block, floor=floor, unit_code='P2F-U1',
        unit_type='APARTMENT', gross_area=Decimal('120.00'), net_area=Decimal('100.00'),
        meter_price=Decimal('10000.00'), total_price=Decimal('1200000.00'), status='CONTRACTED',
    )
    contract = PropertyContract.objects.create(
        contract_number='CNT-P2F-1', project=project, unit=unit, customer=customer,
        final_contract_price=Decimal('1200000.00'), contract_date=date(2025, 2, 1),
        delivery_date=date(2027, 2, 1), currency=egp, status='ACTIVE', created_by=superuser,
    )
    order = UnitFinishingOrder.objects.create(
        order_number='FO-P2F-001', unit=unit, contract=contract, customer=customer,
        title='أمر تشطيب اختبار APIs المالية', current_stage='CLIENT_APPROVAL',
        gross_finishing_amount=Decimal('200000.00'), advance_deposit_required=Decimal('70000.00'),
        total_deposit_paid=Decimal('0.00'), created_by=superuser,
    )
    return {'superuser': superuser, 'plain_user': plain_user, 'order': order}


@pytest.mark.django_db
def test_finishing_financial_apis_and_duplicate_cancel_guard(client, p2_finishing_setup):
    su = p2_finishing_setup['superuser']
    order = p2_finishing_setup['order']
    client.force_login(su)

    # 1. Detail page renders cleanly with financial panel
    detail_resp = client.get(reverse('real_estate:finishing_order_detail', kwargs={'pk': order.pk}))
    assert detail_resp.status_code == 200

    # 2. Post accrual JE
    r_acc = client.post(reverse('real_estate:api_finishing_post_accrual', kwargs={'pk': order.pk}))
    assert r_acc.status_code == 200
    assert r_acc.json()['success'] is True
    order.refresh_from_db()
    assert order.accrual_journal_entry is not None
    assert order.accrual_journal_entry.is_orphaned() is False

    # 3. Record advance deposit
    r_dep = client.post(reverse('real_estate:api_finishing_record_deposit', kwargs={'pk': order.pk}), {
        'payment_amount': '50000.00',
        'notes': 'دفعة أولى',
    })
    assert r_dep.status_code == 200
    assert r_dep.json()['success'] is True
    dep = FinishingAdvanceDeposit.objects.get(order=order)
    assert dep.journal_entry is not None
    assert dep.journal_entry.is_orphaned() is False

    # 4. As-Built reconciliation
    r_rec = client.post(reverse('real_estate:api_finishing_reconcile_as_built', kwargs={'pk': order.pk}), {
        'actual_as_built_total': '215000.00',
    })
    assert r_rec.status_code == 200
    recon = FinishingAsBuiltReconciliation.objects.get(order=order)
    assert recon.variance_amount == Decimal('15000.00')

    # 5. Cancellation settlement + duplicate guard
    payload = {
        'executed_demolition_cost': '5000.00',
        'custom_materials_scrap_cost': '3000.00',
        'labor_costs_incurred': '2000.00',
        'earned_supervision_fee': '1000.00',
        'cancellation_reason': 'طلب العميل إلغاء التشطيب',
    }
    r_can1 = client.post(reverse('real_estate:api_finishing_cancel_settlement', kwargs={'pk': order.pk}), payload)
    assert r_can1.status_code == 200
    order.refresh_from_db()
    assert order.current_stage == 'CANCELLED'
    assert FinishingCancellationSettlement.objects.filter(order=order).count() == 1

    # Second cancellation MUST be blocked (400), not IntegrityError
    r_can2 = client.post(reverse('real_estate:api_finishing_cancel_settlement', kwargs={'pk': order.pk}), payload)
    assert r_can2.status_code == 400
    assert r_can2.json()['success'] is False


@pytest.mark.django_db
def test_finishing_apis_enforce_rbac(client, p2_finishing_setup):
    plain = p2_finishing_setup['plain_user']
    order = p2_finishing_setup['order']
    client.force_login(plain)

    # Both existing and new AJAX endpoints must block unauthorized users
    r_old = client.post(reverse('real_estate:api_finishing_stage_transition', kwargs={'pk': order.pk}), {
        'target_stage': 'EXECUTION',
    })
    assert r_old.status_code in (302, 403)

    r_new = client.post(reverse('real_estate:api_finishing_post_accrual', kwargs={'pk': order.pk}))
    assert r_new.status_code in (302, 403)


def test_all_finishing_models_registered_in_admin():
    missing = []
    for name, obj in inspect.getmembers(finishing_models, inspect.isclass):
        if (
            issubclass(obj, django_models.Model)
            and obj.__module__ == 'real_estate.models.finishing'
            and not obj._meta.abstract
        ):
            if obj not in admin.site._registry:
                missing.append(name)
    assert missing == [], f"Unregistered finishing models in admin: {missing}"
