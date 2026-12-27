# -*- coding: utf-8 -*-
"""
Phase 1 UI & Workflow Tests:
- Contract Assignments (List / Create / Approve Guard / Execute Guard / Print / RBAC)
- Shared Infrastructure (Assets / Apportionment / Detail / Post / RBAC)
- Project Cost True-Up (Preview JSON / Execute / RBAC)
"""
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from core.models import SystemModule
from customer.models import Customer
from financial.models import AccountingPeriod, AccountType, ChartOfAccounts, Currency
from real_estate.models import (
    ContractAssignmentEndorsement,
    PropertyBlock,
    PropertyContract,
    PropertyFloor,
    PropertyUnit,
    RealEstateProject,
    SharedInfrastructureApportionment,
    SharedInfrastructureAsset,
)

User = get_user_model()


@pytest.fixture
def phase8_setup(db):
    SystemModule.objects.update_or_create(
        code='real_estate',
        defaults={'name_ar': 'العقارات', 'name_en': 'Real Estate', 'is_enabled': True},
    )
    superuser = User.objects.create_superuser(
        username='p8_admin',
        email='p8_admin@example.com',
        password='password123',
    )
    plain_user = User.objects.create_user(
        username='p8_plain',
        email='p8_plain@example.com',
        password='password123',
    )

    today = date.today()
    AccountingPeriod.objects.get_or_create(
        name=f"P8-{today.year}-{today.month}",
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
    exp_type, _ = AccountType.objects.get_or_create(
        code='EXPENSE',
        defaults={'name': 'المصروفات', 'name_en': 'Expense', 'category': 'expense', 'is_active': True},
    )

    cash_acc, _ = ChartOfAccounts.objects.get_or_create(
        code='11110',
        defaults={'name': 'الخزينة الرئيسية', 'account_type': asset_type, 'is_leaf': True, 'is_cash_account': True, 'is_active': True, 'created_by': superuser},
    )
    for code, name, atype in [
        ('21102', 'التزامات عقود عملاء', liab_type),
        ('42202', 'إيرادات رسوم تنازل', rev_type),
        ('12101', 'مشروعات تحت التنفيذ WIP', asset_type),
        ('12390', 'أصول بنية تحتية مشتركة', asset_type),
        ('51100', 'تكلفة المبيعات', exp_type),
    ]:
        ChartOfAccounts.objects.get_or_create(
            code=code,
            defaults={'name': name, 'account_type': atype, 'is_leaf': True, 'is_active': True, 'created_by': superuser},
        )

    assignor = Customer.objects.create(name='العميل المتنازل', code='C-P8-A', phone='01000000011', is_active=True)
    assignee = Customer.objects.create(name='العميل المتنازل إليه', code='C-P8-B', phone='01000000022', is_active=True)

    proj1 = RealEstateProject.objects.create(
        name='برج 1', code='P8-PRJ-1', start_date=date(2025, 1, 1),
        expected_completion_date=date(2027, 12, 31), created_by=superuser,
    )
    proj2 = RealEstateProject.objects.create(
        name='برج 2', code='P8-PRJ-2', start_date=date(2025, 1, 1),
        expected_completion_date=date(2027, 12, 31), created_by=superuser,
    )
    block = PropertyBlock.objects.create(project=proj1, name='مبنى أ', code='B1')
    floor = PropertyFloor.objects.create(block=block, floor_number=1, name='الأول')
    unit = PropertyUnit.objects.create(
        project=proj1, block=block, floor=floor, unit_code='P8-U101',
        unit_type='APARTMENT', gross_area=Decimal('150.00'), net_area=Decimal('130.00'),
        meter_price=Decimal('10000.00'), total_price=Decimal('1500000.00'), status='CONTRACTED',
    )
    contract = PropertyContract.objects.create(
        contract_number='CNT-P8-001', project=proj1, unit=unit, customer=assignor,
        final_contract_price=Decimal('1000000.00'), down_payment=Decimal('200000.00'),
        contract_date=date(2025, 2, 1), delivery_date=date(2027, 2, 1),
        currency=egp, status='ACTIVE', created_by=superuser,
    )

    return {
        'superuser': superuser,
        'plain_user': plain_user,
        'cash_acc': cash_acc,
        'assignor': assignor,
        'assignee': assignee,
        'proj1': proj1,
        'proj2': proj2,
        'contract': contract,
    }


@pytest.mark.django_db
def test_assignment_full_lifecycle_and_guards(client, phase8_setup):
    su = phase8_setup['superuser']
    plain = phase8_setup['plain_user']
    contract = phase8_setup['contract']
    assignee = phase8_setup['assignee']
    cash_acc = phase8_setup['cash_acc']

    # RBAC block for unauthorized user
    client.force_login(plain)
    assert client.get(reverse('real_estate:assignment_list')).status_code in (302, 403)

    client.force_login(su)
    assert client.get(reverse('real_estate:assignment_list')).status_code == 200
    assert client.get(reverse('real_estate:assignment_create')).status_code == 200

    # Create DRAFT assignment
    resp = client.post(reverse('real_estate:assignment_create'), {
        'contract_id': contract.pk,
        'assignee_customer_id': assignee.pk,
        'administrative_fee_percentage': '2.00',
        'fee_payer': 'ASSIGNOR',
        'min_paid_percentage': '10.00',
        'notes': 'اختبار تنازل',
    })
    assert resp.status_code == 302
    endorsement = ContractAssignmentEndorsement.objects.get(contract=contract)
    assert endorsement.status == ContractAssignmentEndorsement.AssignmentStatus.DRAFT

    # Guard: cannot execute while DRAFT
    client.post(reverse('real_estate:assignment_execute', kwargs={'pk': endorsement.pk}), {
        'payment_account_id': cash_acc.pk,
    })
    endorsement.refresh_from_db()
    assert endorsement.status == ContractAssignmentEndorsement.AssignmentStatus.DRAFT

    # Approve
    client.post(reverse('real_estate:assignment_approve', kwargs={'pk': endorsement.pk}))
    endorsement.refresh_from_db()
    assert endorsement.status == ContractAssignmentEndorsement.AssignmentStatus.APPROVED

    # Guard: cannot execute with fee > 0 without payment_account_id
    client.post(reverse('real_estate:assignment_execute', kwargs={'pk': endorsement.pk}), {})
    endorsement.refresh_from_db()
    assert endorsement.status == ContractAssignmentEndorsement.AssignmentStatus.APPROVED

    # Execute with payment account
    client.post(reverse('real_estate:assignment_execute', kwargs={'pk': endorsement.pk}), {
        'payment_account_id': cash_acc.pk,
    })
    endorsement.refresh_from_db()
    contract.refresh_from_db()
    assert endorsement.status == ContractAssignmentEndorsement.AssignmentStatus.EXECUTED
    assert contract.customer_id == assignee.pk

    # Print view renders SHA-256 verification token
    print_resp = client.get(reverse('real_estate:assignment_print', kwargs={'pk': endorsement.pk}))
    assert print_resp.status_code == 200
    assert endorsement.verification_token in print_resp.content.decode('utf-8')


@pytest.mark.django_db
def test_infrastructure_assets_and_apportionment_lifecycle(client, phase8_setup):
    su = phase8_setup['superuser']
    plain = phase8_setup['plain_user']
    proj1 = phase8_setup['proj1']
    proj2 = phase8_setup['proj2']

    client.force_login(plain)
    assert client.get(reverse('real_estate:infrastructure_list')).status_code in (302, 403)

    client.force_login(su)
    assert client.get(reverse('real_estate:infrastructure_list')).status_code == 200

    # Create asset
    resp = client.post(reverse('real_estate:infrastructure_asset_create'), {
        'code': 'INF-P8-CHILLER',
        'name': 'محطة تكييف مركزي',
        'compound_name': 'كمبوند النور',
        'infrastructure_type': 'CENTRAL_CHILLERS',
        'total_capacity_load': '1000.00',
        'capacity_unit': 'TR',
        'accumulated_wip_cost': '500000.00',
    })
    assert resp.status_code == 302
    asset = SharedInfrastructureAsset.objects.get(code='INF-P8-CHILLER')

    # Create apportionment
    resp = client.post(reverse('real_estate:infrastructure_apportionment_create'), {
        'infrastructure_asset_id': asset.pk,
        'total_amount': '200000.00',
        'allocation_basis': 'SELLABLE_AREA',
        'notes': 'توزيع المرحلة الأولى',
        'project_ids[]': [str(proj1.pk), str(proj2.pk)],
        'metric_values[]': ['600.00', '400.00'],
    })
    assert resp.status_code == 302
    app = SharedInfrastructureApportionment.objects.get(infrastructure_asset=asset)
    assert app.status == SharedInfrastructureApportionment.ApportionmentStatus.DRAFT
    assert app.lines.count() == 2

    assert client.get(reverse('real_estate:infrastructure_apportionment_detail', kwargs={'pk': app.pk})).status_code == 200

    # Post apportionment
    client.post(reverse('real_estate:infrastructure_apportionment_post', kwargs={'pk': app.pk}))
    app.refresh_from_db()
    asset.refresh_from_db()
    assert app.status == SharedInfrastructureApportionment.ApportionmentStatus.POSTED
    assert asset.apportioned_wip_cost == Decimal('200000.00')


@pytest.mark.django_db
def test_project_cost_true_up_preview_and_execute(client, phase8_setup):
    su = phase8_setup['superuser']
    plain = phase8_setup['plain_user']
    proj1 = phase8_setup['proj1']

    client.force_login(plain)
    assert client.get(
        reverse('real_estate:api_project_cost_true_up_preview', kwargs={'pk': proj1.pk}) + '?actual_wip_incurred=100000'
    ).status_code in (302, 403)

    client.force_login(su)
    preview = client.get(
        reverse('real_estate:api_project_cost_true_up_preview', kwargs={'pk': proj1.pk}) + '?actual_wip_incurred=100000'
    )
    assert preview.status_code == 200
    pdata = preview.json()
    assert pdata['success'] is True
    assert Decimal(pdata['variance_amount']) == Decimal('100000.00')

    exec_resp = client.post(
        reverse('real_estate:project_cost_true_up_execute', kwargs={'pk': proj1.pk}),
        data='{"actual_wip_incurred": "100000.00"}',
        content_type='application/json',
    )
    assert exec_resp.status_code == 200
    edata = exec_resp.json()
    assert edata['success'] is True
    assert edata['journal_entry_number']
