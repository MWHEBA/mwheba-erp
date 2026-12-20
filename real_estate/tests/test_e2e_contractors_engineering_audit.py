# -*- coding: utf-8 -*-
"""
E2E Audit Tests for Contractors, Engineering, Site, WBS, EVM & Milestones
Tests both Empty DB and Populated DB via Django Test Client.
"""
import json
from datetime import date
from decimal import Decimal
import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse

from core.middleware.module_control import ModuleAccessMiddleware
from core.models import SystemModule
from customer.models import Customer
from financial.models import Currency
from sale.models.installments import InstallmentPlan, InstallmentItem
from real_estate.models.project import RealEstateProject
from real_estate.models.topology import PropertyBlock, PropertyFloor
from real_estate.models.unit import PropertyUnit
from real_estate.models.contract import (
    PropertyContract,
    MilestoneInstallmentLink,
    MilestoneCollectionAlert,
)
from real_estate.models.engineering import (
    ClientVariationOrder,
    UnitSnagItem,
    ProjectActivity,
    UnitSiteProgressRecord,
)
from real_estate.models.contractor import (
    ContractorContract,
    ContractorContractItem,
    ContractorProgressCertificate,
)
from supplier.models import Supplier

User = get_user_model()


@pytest.fixture
def enable_re_module(db, settings):
    settings.SECURE_SSL_REDIRECT = False
    cache.delete('enabled_modules_set')
    cache.delete('module_namespace_map')
    mod, _ = SystemModule.objects.get_or_create(
        code='real_estate',
        defaults={'name_ar': 'العقارات', 'is_enabled': True},
    )
    mod.is_enabled = True
    mod.save()
    ModuleAccessMiddleware.invalidate_cache()
    return mod


@pytest.fixture
def auth_client(client, enable_re_module):
    user = User.objects.create_superuser(
        username='audit_contractors_eng',
        email='audit_ce@test.com',
        password='password123',
    )
    client.force_login(user)
    return client, user


@pytest.mark.django_db
class TestEmptyDbGetRoutes:
    """التحقق من أن جميع صفحات القوائم والإنشاء تعمل بدون أخطاء على قاعدة بيانات فارغة"""

    @pytest.mark.parametrize(
        'url_name',
        [
            'real_estate:contractor_contract_list',
            'real_estate:contractor_contract_create',
            'real_estate:contractor_list',
            'real_estate:contractor_certificate_list',
            'real_estate:contractor_create',
            'real_estate:concrete_batch_list',
            'real_estate:variation_list',
            'real_estate:variation_create',
            'real_estate:snag_list',
            'real_estate:site_reports_landing',
            'real_estate:milestone_collection_alerts',
        ],
    )
    def test_empty_db_list_and_create_pages_return_200(self, auth_client, url_name):
        client, _ = auth_client
        url = reverse(url_name)
        resp = client.get(url)
        assert resp.status_code == 200, f"{url_name} returned {resp.status_code}"

    @pytest.mark.parametrize(
        'url_name',
        [
            'real_estate:contractor_contract_list',
            'real_estate:contractor_list',
        ],
    )
    def test_empty_db_ajax_search_returns_json(self, auth_client, url_name):
        client, _ = auth_client
        url = reverse(url_name)
        resp = client.get(url, {'q': 'test'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        assert resp.status_code == 200, f"{url_name} AJAX returned {resp.status_code}"
        data = resp.json()
        assert isinstance(data, dict)

    @pytest.mark.parametrize(
        'url_name',
        [
            'real_estate:variation_list',
            'real_estate:snag_list',
            'real_estate:milestone_collection_alerts',
        ],
    )
    def test_empty_db_filter_query_returns_200(self, auth_client, url_name):
        client, _ = auth_client
        url = reverse(url_name)
        resp = client.get(url, {'q': 'test'})
        assert resp.status_code == 200, f"{url_name} filter returned {resp.status_code}"


@pytest.fixture
def populated_ce_data(auth_client):
    client, user = auth_client
    currency, _ = Currency.objects.get_or_create(
        code='EGP',
        defaults={'name': 'جنيه مصري', 'symbol': 'ج.م', 'is_functional': True},
    )
    supplier = Supplier.objects.create(
        code='SUP-AUD-01',
        name='شركة المقاولات المتحدة',
    )
    customer = Customer.objects.create(
        code='CUST-AUD-01',
        name='عميل تدقيق',
        default_currency=currency,
    )
    project = RealEstateProject.objects.create(
        code='PRJ-AUD-01',
        name='مشروع التدقيق الهندسي',
        start_date=date(2025, 1, 1),
        expected_completion_date=date(2027, 12, 31),
        total_land_area=Decimal('10000.00'),
        gross_built_area=Decimal('30000.00'),
        created_by=user,
    )
    block = PropertyBlock.objects.create(project=project, code='B-AUD-1', name='مبنى أ')
    floor = PropertyFloor.objects.create(block=block, floor_number=1, name='الدور الأول')
    unit = PropertyUnit.objects.create(
        project=project,
        floor=floor,
        unit_code='AUD-101',
        gross_area=Decimal('150.00'),
        net_area=Decimal('120.00'),
        meter_price=Decimal('30000.00'),
        total_price=Decimal('4500000.00'),
        status=PropertyUnit.UnitStatus.CONTRACTED,
    )
    plan = InstallmentPlan.objects.create(
        sale=None,
        total_principal=Decimal('4500000.00'),
        total_amount=Decimal('4500000.00'),
        number_of_installments=2,
        start_date=date(2026, 1, 1),
        customer=customer,
        status=InstallmentPlan.PlanStatus.ACTIVE,
        created_by=user,
    )
    inst_item = InstallmentItem.objects.create(
        plan=plan,
        installment_number=1,
        due_date=date(2026, 3, 1),
        principal_amount=Decimal('250000.00'),
        total_amount=Decimal('250000.00'),
    )
    contract = PropertyContract.objects.create(
        contract_number='CTR-AUD-001',
        project=project,
        unit=unit,
        customer=customer,
        installment_plan=plan,
        contract_date=date(2026, 1, 1),
        delivery_date=date(2027, 12, 31),
        final_contract_price=Decimal('4500000.00'),
        down_payment=Decimal('500000.00'),
        currency=currency,
        status=PropertyContract.ContractStatus.ACTIVE,
        created_by=user,
    )
    subcontract = ContractorContract.objects.create(
        contract_number='SC-AUD-001',
        project=project,
        block=block,
        contractor=supplier,
        title='عقد أعمال خرسانة وتشطيبات',
        contract_type=ContractorContract.ContractType.MEASURED_BOQ,
        tax_regime=ContractorContract.TaxRegime.TABLE_TAX_5,
        currency=currency,
        initial_contract_value=Decimal('1000000.00'),
        revised_contract_value=Decimal('1000000.00'),
        advance_payment_rate=Decimal('10.00'),
        advance_payment_amount=Decimal('100000.00'),
        retention_rate=Decimal('5.00'),
        status=ContractorContract.ContractStatus.ACTIVE,
        created_by=user,
    )
    sc_item = ContractorContractItem.objects.create(
        contract=subcontract,
        item_code='BOQ-01',
        description='أعمال خرسانة مسلحة',
        unit='م3',
        contracted_quantity=Decimal('100.000'),
        unit_rate=Decimal('5000.00'),
        total_budget_amount=Decimal('500000.00'),
    )
    cert = ContractorProgressCertificate.objects.create(
        certificate_number='CERT-AUD-001',
        sequence_order=1,
        contract=subcontract,
        project=project,
        contractor=supplier,
        currency=currency,
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
        gross_certified_work=Decimal('200000.00'),
        previous_certified_work=Decimal('0.00'),
        retention_rate=Decimal('5.00'),
        status=ContractorProgressCertificate.CertificateStatus.DRAFT,
        created_by=user,
    )
    variation = ClientVariationOrder.objects.create(
        order_number='VO-AUD-001',
        contract=contract,
        unit=unit,
        title='تعديل حوائط داخلية',
        description='إضافة قواطيع جبس بورد',
        variation_type=ClientVariationOrder.VariationType.FINISHING_COSMETIC,
        material_cost=Decimal('30000.00'),
        labor_cost=Decimal('20000.00'),
        total_cost=Decimal('50000.00'),
        status=ClientVariationOrder.OrderStatus.ENGINEERING_REVIEW,
        created_by=user,
    )
    snag = UnitSnagItem.objects.create(
        snag_code='SNG-AUD-001',
        unit=unit,
        contract=contract,
        room_location='الصالة الرئيسية',
        description='شرخ سطحي بالحائط يحتاج معجون ودهان',
        severity=UnitSnagItem.SnagSeverity.MAJOR,
        status=UnitSnagItem.SnagStatus.OPEN,
        contractor=supplier,
        created_by=user,
    )
    wbs = ProjectActivity.objects.create(
        project=project,
        code='WBS-1',
        name='أعمال الهيكل الخرساني',
        weight_percentage=Decimal('100.0000'),
        progress_percentage=Decimal('40.00'),
        is_milestone=True,
    )
    stage = UnitSiteProgressRecord.objects.create(
        unit=unit,
        trade_stage=UnitSiteProgressRecord.InspectionTrade.MASONRY_QADD,
        status=UnitSiteProgressRecord.StageStatus.IN_PROGRESS,
        completion_percentage=50,
    )
    m_link = MilestoneInstallmentLink.objects.create(
        contract=contract,
        installment_item=inst_item,
        milestone_activity=wbs,
    )
    alert = MilestoneCollectionAlert.objects.create(
        milestone_link=m_link,
        contract=contract,
        customer=customer,
        milestone_activity=wbs,
        installment_amount=Decimal('250000.00'),
        due_date=date(2026, 3, 1),
        status=MilestoneCollectionAlert.AlertStatus.PENDING,
    )
    return {
        'client': client,
        'user': user,
        'supplier': supplier,
        'customer': customer,
        'project': project,
        'block': block,
        'floor': floor,
        'unit': unit,
        'contract': contract,
        'subcontract': subcontract,
        'sc_item': sc_item,
        'cert': cert,
        'variation': variation,
        'snag': snag,
        'wbs': wbs,
        'stage': stage,
        'alert': alert,
    }


@pytest.mark.django_db
class TestPopulatedDbRoutesAndApis:
    """التحقق من عمل جميع المسارات والـ APIs مع بيانات حقيقية"""

    def test_populated_get_pages_and_apis(self, populated_ce_data):
        d = populated_ce_data
        client = d['client']

        # Active subcontract edit redirects to detail
        resp_edit_active = client.get(reverse('real_estate:contractor_contract_update', args=[d['subcontract'].pk]))
        assert resp_edit_active.status_code == 302

        # Draft subcontract edit renders 200
        draft_sc = ContractorContract.objects.create(
            contract_number='SC-AUD-DRAFT',
            project=d['project'],
            block=d['block'],
            contractor=d['supplier'],
            title='عقد مسودة',
            contract_type=ContractorContract.ContractType.MEASURED_BOQ,
            tax_regime=ContractorContract.TaxRegime.TABLE_TAX_5,
            currency=d['subcontract'].currency,
            initial_contract_value=Decimal('50000.00'),
            revised_contract_value=Decimal('50000.00'),
            status=ContractorContract.ContractStatus.DRAFT,
            created_by=d['user'],
        )
        assert client.get(reverse('real_estate:contractor_contract_update', args=[draft_sc.pk])).status_code == 200

        routes = [
            reverse('real_estate:contractor_contract_list'),
            reverse('real_estate:contractor_contract_detail', args=[d['subcontract'].pk]),
            reverse('real_estate:api_contractor_contract_items', args=[d['subcontract'].pk]),
            reverse('real_estate:contractor_list'),
            reverse('real_estate:contractor_detail', args=[d['cert'].pk]),
            reverse('real_estate:contractor_update', args=[d['cert'].pk]),
            reverse('real_estate:contractor_print', args=[d['cert'].pk]),
            reverse('real_estate:concrete_batch_list'),
            reverse('real_estate:concrete_reconciliation', args=[d['cert'].pk]),
            reverse('real_estate:variation_list'),
            reverse('real_estate:variation_detail', args=[d['variation'].pk]),
            reverse('real_estate:variation_update', args=[d['variation'].pk]),
            reverse('real_estate:snag_list'),
            reverse('real_estate:site_reports_landing'),
            reverse('real_estate:site_progress_matrix', args=[d['project'].pk]),
            reverse('real_estate:project_wbs_tree', args=[d['project'].pk]),
            reverse('real_estate:project_evm_dashboard', args=[d['project'].pk]),
            reverse('real_estate:api_project_evm', args=[d['project'].pk]),
            reverse('real_estate:site_project_report', args=[d['project'].pk]),
            reverse('real_estate:site_project_report_excel', args=[d['project'].pk]),
            reverse('real_estate:site_daily_log_create', args=[d['project'].pk]),
            reverse('real_estate:site_floor_inspection_dossier', args=[d['floor'].pk]),
            reverse('real_estate:api_site_stage_spec_preview', args=[d['stage'].pk]),
            reverse('real_estate:milestone_collection_alerts'),
        ]

        for url in routes:
            resp = client.get(url)
            assert resp.status_code == 200, f"GET {url} returned {resp.status_code}"

    def test_wbs_and_site_ajax_endpoints(self, populated_ce_data):
        d = populated_ce_data
        client = d['client']

        # Save WBS activity
        resp = client.post(
            reverse('real_estate:project_wbs_activity_save', args=[d['project'].pk]),
            data={
                'code': 'WBS-2',
                'name': 'أعمال المباني',
                'activity_type': 'GENERAL',
                'weight_percentage': '0',
                'progress_percentage': '10',
            },
        )
        assert resp.status_code in (200, 201), resp.content

        # Snag convert backcharge (invalid amount guard + valid conversion)
        resp_invalid_bc = client.post(
            reverse('real_estate:snag_convert_backcharge', args=[d['snag'].pk]),
            data={'amount': 'invalid-number'},
        )
        assert resp_invalid_bc.status_code == 302
        resp_bc = client.post(
            reverse('real_estate:snag_convert_backcharge', args=[d['snag'].pk]),
            data={'amount': '1500.00', 'reason': 'إصلاح شرخ'},
        )
        assert resp_bc.status_code == 302

        # Concrete batch delivery create
        resp_concrete = client.post(
            reverse('real_estate:concrete_batch_create'),
            data={
                'project': d['project'].pk,
                'delivery_note_number': 'CB-AUD-001',
                'delivery_date': '2026-02-15',
                'casting_location': 'سقف الدور الأول',
                'concrete_grade': 'C30',
                'cement_type': 'SRC',
                'batch_volume_m3': '25.50',
                'unit_price': '1800.00',
                'slump_test': '12.0',
                'is_sample_passed': 'true',
                'supplier_contract': d['subcontract'].pk,
            },
        )
        assert resp_concrete.status_code == 302

        # Site daily log create
        resp_daily = client.post(
            reverse('real_estate:site_daily_log_create', args=[d['project'].pk]),
            data={
                'log_date': '2026-02-15',
                'weather_condition': 'SUNNY',
                'workers_count': '20',
                'work_summary': 'صب أعمدة الدور الأول',
            },
        )
        assert resp_daily.status_code in (200, 302)

        # Sync unit progress
        resp_sync = client.post(
            reverse('real_estate:project_wbs_sync_unit_progress', args=[d['project'].pk]),
        )
        assert resp_sync.status_code in (200, 302), resp_sync.content

        # Quick update stage (OCC version required, form-encoded)
        resp_stage = client.post(
            reverse('real_estate:api_site_stage_quick_update', args=[d['stage'].pk]),
            data={
                'status': UnitSiteProgressRecord.StageStatus.PASSED_AND_VERIFIED,
                'completion_percentage': 100,
                'version': d['stage'].version,
                'notes': 'تم الفحص',
            },
        )
        assert resp_stage.status_code == 200, resp_stage.content

        # Milestone alert update status
        resp_alert = client.post(
            reverse('real_estate:api_milestone_alert_update_status', args=[d['alert'].pk]),
            data={'status': 'CONTACTED', 'action_notes': 'تم الاتصال'},
        )
        assert resp_alert.status_code == 200, resp_alert.content

    def test_contractor_contract_form_ignores_status_and_activate_view(self, client, populated_ce_data):
        from real_estate.forms.contractor_forms import ContractorContractForm

        d = populated_ce_data
        client.force_login(d['user'])
        form = ContractorContractForm(data={
            'contract_number': 'SUB-SEC-01',
            'title': 'عقد أمان',
            'project': d['project'].pk,
            'contractor': d['supplier'].pk,
            'contract_type': d['subcontract'].contract_type,
            'status': ContractorContract.ContractStatus.ACTIVE,
            'start_date': '2026-01-01',
            'completion_date': '2026-12-31',
            'currency': d['subcontract'].currency_id,
            'initial_contract_value': '100000.00',
            'advance_payment_rate': '10.00',
            'advance_recovery_rate': '10.00',
            'retention_rate': '5.00',
            'retention_cap_amount': '5000.00',
        })
        assert 'status' not in form.fields
        assert form.is_valid(), form.errors
        contract = form.save(commit=False)
        contract.created_by = d['user']
        contract.save()
        assert contract.status == ContractorContract.ContractStatus.DRAFT

        resp = client.post(
            reverse('real_estate:contractor_contract_activate', args=[contract.pk]),
            follow=True,
        )
        assert resp.status_code == 200
        contract.refresh_from_db()
        assert contract.status == ContractorContract.ContractStatus.ACTIVE
