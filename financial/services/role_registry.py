"""
AccountRoleRegistry - البنية التحتية لتسجيل وحل أدوار الحسابات المالية (Enterprise Unified Architecture)
يوفر دقة الديناميكية لربط أرقام الحسابات بأدوار موحدة مع تدرج حاسم 3-Tier:
1. Priority 1: تهيئة قاعدة البيانات (DB FinancialAccountRole)
2. Priority 2: تهيئة البيئة (Environment variables / Django settings)
3. Priority 3: التراجع للقيم القديمة المعتمدة (Legacy Fallback)
مع التحقق الصارم من الحسابات النشطة والنهائية is_leaf.
"""

import os
import logging
from enum import Enum
from typing import Dict, Optional, Union, Any

from django.apps import apps
from django.conf import settings


logger = logging.getLogger("financial.role_registry")


class RoleConfigurationError(Exception):
    """استثناء يرمى عند فشل العثور على تهيئة دور المحاسبة أو أن الحساب غير نشط/غير موجود"""
    pass


class AccountRoleNames(str, Enum):
    """قائمة الأدوار المالية الموحدة في النظام"""
    DEFAULT_CASH_DRAWER = "default_cash_drawer"
    DEFAULT_BANK_ACCOUNT = "default_bank_account"
    GENERAL_SALES_REVENUE = "general_sales_revenue"
    SALES_REVENUE = "sales_revenue"
    SALES_RETURNS = "sales_returns"
    SALES_DISCOUNTS = "sales_discounts"
    PURCHASE_DISCOUNTS = "purchase_discounts"
    PURCHASE_RETURNS = "purchase_returns"
    SUPPLIER_PAYABLE_CONTROL = "supplier_payable_control"
    CUSTOMER_RECEIVABLE_CONTROL = "customer_receivable_control"
    CUSTOMER_ADVANCE_LIABILITY = "customer_advance_liability"
    SUPPLIER_ADVANCE_ASSET = "supplier_advance_asset"
    GRNI_CLEARING = "grni_clearing"
    COGS_EXPENSE = "cogs_expense"
    INVENTORY_GENERAL = "inventory_general"
    VAT_OUTPUT = "vat_output"
    VAT_INPUT = "vat_input"
    FX_REALIZED_GAIN = "fx_realized_gain"
    FX_REALIZED_LOSS = "fx_realized_loss"
    SALARY_EXPENSE = "salary_expense"
    SOCIAL_INSURANCE_EXPENSE = "social_insurance_expense"
    SOCIAL_INSURANCE = "social_insurance"
    INCOME_TAX = "income_tax"
    SALARY_PAYABLES = "salary_payables"
    EMPLOYEE_ADVANCE = "employee_advance"
    END_OF_SERVICE_EXPENSE = "end_of_service_expense"
    END_OF_SERVICE_PROVISION = "end_of_service_provision"
    ROUNDING_DIFFERENCE_ACCOUNT = "rounding_difference_account"
    WITHHOLDING_TAX_PAYABLE = "withholding_tax_payable"
    WITHHOLDING_TAX_RECEIVABLE = "withholding_tax_receivable"
    BANK_CHARGES_EXPENSE = "bank_charges_expense"
    CASH_IN_TRANSIT_CONTROL = "cash_in_transit_control"
    OPENING_BALANCE_EQUITY = "opening_balance_equity"
    NOTES_RECEIVABLE_CONTROL = "notes_receivable_control"
    CHEQUES_UNDER_COLLECTION = "cheques_under_collection"
    NOTES_PAYABLE_CONTROL = "notes_payable_control"

    # عهد وأقساط وتأمينات
    CUSTODY_TEMPORARY_CONTROL = "custody_temporary_control"
    CUSTODY_PERMANENT_CONTROL = "custody_permanent_control"
    CUSTODY_OVERRUN_PAYABLES = "custody_overrun_payables"
    REFUNDABLE_DEPOSITS_ASSET = "refundable_deposits_asset"
    CUSTODY_SHORTAGE_LOSS = "custody_shortage_loss"
    INSTALLMENT_UNEARNED_INTEREST = "installment_unearned_interest"
    INSTALLMENT_REALIZED_INTEREST = "installment_realized_interest"
    INSTALLMENT_LATE_FEES = "installment_late_fees"
    INSTALLMENT_EARLY_SETTLEMENT_DISCOUNT = "installment_early_settlement_discount"

    # القطاع العقاري IFRS 15
    REAL_ESTATE_BOOKING_ADVANCE = "real_estate_booking_advance"
    REAL_ESTATE_CONTRACT_LIABILITY = "real_estate_contract_liability"
    REAL_ESTATE_REVENUE = "real_estate_revenue"
    REAL_ESTATE_FORFEITED_INCOME = "real_estate_forfeited_income"
    REAL_ESTATE_FORFEITED_BALANCES = "real_estate_forfeited_balances"
    REAL_ESTATE_BROKER_COMMISSION_EXPENSE = "real_estate_broker_commission_expense"
    REAL_ESTATE_BROKER_PAYABLE = "real_estate_broker_payable"
    REAL_ESTATE_BROKER_CLAWBACK_ASSET = "real_estate_broker_clawback_asset"
    REAL_ESTATE_WIP_CONSTRUCTION = "real_estate_wip_construction"
    REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE = "real_estate_contractor_retentions_payable"
    REAL_ESTATE_CONTRACTOR_ADVANCE = "real_estate_contractor_advance"
    REAL_ESTATE_LANDOWNER_PAYABLE = "real_estate_landowner_payable"
    REAL_ESTATE_LAND_COST = "real_estate_land_cost"
    REAL_ESTATE_RESTRICTED_CASH = "real_estate_restricted_cash"
    REAL_ESTATE_MAINTENANCE_ESCROW_LIABILITY = "real_estate_maintenance_escrow_liability"
    REAL_ESTATE_MAINTENANCE_LEVY_RECEIVABLE = "real_estate_maintenance_levy_receivable"
    REAL_ESTATE_TRANSFER_FEE_INCOME = "real_estate_transfer_fee_income"
    REAL_ESTATE_INFRASTRUCTURE_ASSET = "real_estate_infrastructure_asset"
    REAL_ESTATE_FINISHING_RECEIVABLE = "real_estate_finishing_receivable"
    REAL_ESTATE_FINISHING_REVENUE = "real_estate_finishing_revenue"
    REAL_ESTATE_FINISHING_TABLE_TAX_PAYABLE = "real_estate_finishing_table_tax_payable"
    REAL_ESTATE_FINISHING_ADVANCE_LIABILITY = "real_estate_finishing_advance_liability"
    REAL_ESTATE_FINISHING_ESCROW_BANK = "real_estate_finishing_escrow_bank"
    REAL_ESTATE_NOMINATED_SUBCONTRACTOR_PAYABLE = "real_estate_nominated_subcontractor_payable"
    REAL_ESTATE_JUDICIAL_GARNISHMENT_ESCROW = "real_estate_judicial_garnishment_escrow"
    REAL_ESTATE_UNVERIFIED_WORK_HOLD = "real_estate_unverified_work_hold"
    REAL_ESTATE_TRIPARTITE_SUPPLIER_LIEN_PAYABLE = "real_estate_tripartite_supplier_lien_payable"


# مصفوفة التحقق الدلالي للأدوار المالية (Semantic Type Guard)
ROLE_EXPECTED_CATEGORIES: Dict[str, str] = {
    AccountRoleNames.DEFAULT_CASH_DRAWER.value: "asset",
    AccountRoleNames.DEFAULT_BANK_ACCOUNT.value: "asset",
    AccountRoleNames.CUSTOMER_RECEIVABLE_CONTROL.value: "asset",
    AccountRoleNames.SUPPLIER_PAYABLE_CONTROL.value: "liability",
    AccountRoleNames.GRNI_CLEARING.value: "liability",
    AccountRoleNames.GENERAL_SALES_REVENUE.value: "revenue",
    AccountRoleNames.SALES_REVENUE.value: "revenue",
    AccountRoleNames.SALES_RETURNS.value: "revenue",
    AccountRoleNames.SALES_DISCOUNTS.value: "revenue",
    AccountRoleNames.PURCHASE_DISCOUNTS.value: "expense",
    AccountRoleNames.PURCHASE_RETURNS.value: "expense",
    AccountRoleNames.COGS_EXPENSE.value: "expense",
    AccountRoleNames.INVENTORY_GENERAL.value: "asset",
    AccountRoleNames.VAT_OUTPUT.value: "liability",
    AccountRoleNames.VAT_INPUT.value: "asset",
    AccountRoleNames.WITHHOLDING_TAX_PAYABLE.value: "liability",
    AccountRoleNames.WITHHOLDING_TAX_RECEIVABLE.value: "asset",
    AccountRoleNames.FX_REALIZED_GAIN.value: "revenue",
    AccountRoleNames.FX_REALIZED_LOSS.value: "expense",
    AccountRoleNames.ROUNDING_DIFFERENCE_ACCOUNT.value: "expense",
    AccountRoleNames.CUSTOMER_ADVANCE_LIABILITY.value: "liability",
    AccountRoleNames.SUPPLIER_ADVANCE_ASSET.value: "asset",
    AccountRoleNames.SALARY_EXPENSE.value: "expense",
    AccountRoleNames.SOCIAL_INSURANCE_EXPENSE.value: "expense",
    AccountRoleNames.SOCIAL_INSURANCE.value: "liability",
    AccountRoleNames.INCOME_TAX.value: "liability",
    AccountRoleNames.SALARY_PAYABLES.value: "liability",
    AccountRoleNames.EMPLOYEE_ADVANCE.value: "asset",
    AccountRoleNames.END_OF_SERVICE_EXPENSE.value: "expense",
    AccountRoleNames.END_OF_SERVICE_PROVISION.value: "liability",
    AccountRoleNames.BANK_CHARGES_EXPENSE.value: "expense",
    AccountRoleNames.CASH_IN_TRANSIT_CONTROL.value: "asset",
    AccountRoleNames.OPENING_BALANCE_EQUITY.value: "equity",
    AccountRoleNames.NOTES_RECEIVABLE_CONTROL.value: "asset",
    AccountRoleNames.CHEQUES_UNDER_COLLECTION.value: "asset",
    AccountRoleNames.NOTES_PAYABLE_CONTROL.value: "liability",
    AccountRoleNames.CUSTODY_TEMPORARY_CONTROL.value: "asset",
    AccountRoleNames.CUSTODY_PERMANENT_CONTROL.value: "asset",
    AccountRoleNames.CUSTODY_OVERRUN_PAYABLES.value: "liability",
    AccountRoleNames.REFUNDABLE_DEPOSITS_ASSET.value: "asset",
    AccountRoleNames.CUSTODY_SHORTAGE_LOSS.value: "expense",
    AccountRoleNames.INSTALLMENT_UNEARNED_INTEREST.value: "liability",
    AccountRoleNames.INSTALLMENT_REALIZED_INTEREST.value: "revenue",
    AccountRoleNames.INSTALLMENT_LATE_FEES.value: "revenue",
    AccountRoleNames.INSTALLMENT_EARLY_SETTLEMENT_DISCOUNT.value: "revenue",
    "NOTES_RECEIVABLE_CONTROL": "asset",
    "CHEQUES_UNDER_COLLECTION": "asset",
    "NOTES_PAYABLE_CONTROL": "liability",
    "CUSTODY_TEMPORARY_CONTROL": "asset",
    "CUSTODY_PERMANENT_CONTROL": "asset",
    "CUSTODY_OVERRUN_PAYABLES": "liability",
    "REFUNDABLE_DEPOSITS_ASSET": "asset",
    "refundable_deposits_asset": "asset",
    "CUSTODY_SHORTAGE_LOSS": "expense",
    "custody_shortage_loss": "expense",
    "INSTALLMENT_UNEARNED_INTEREST": "liability",
    "INSTALLMENT_REALIZED_INTEREST": "revenue",
    "INSTALLMENT_LATE_FEES": "revenue",
    "INSTALLMENT_EARLY_SETTLEMENT_DISCOUNT": "revenue",
    "OPENING_BALANCE_EQUITY": "equity",
    "OPENING_BALANCES": "equity",
    "RETAINED_EARNINGS": "equity",
    "CAPITAL_EQUITY": "equity",
    "OTHER_INCOME": "revenue",
    "OTHER_INCOME_ACCOUNT": "revenue",
    "OTHER_EXPENSE": "expense",
    "OTHER_EXPENSE_ACCOUNT": "expense",
    AccountRoleNames.REAL_ESTATE_BOOKING_ADVANCE.value: "liability",
    AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value: "liability",
    AccountRoleNames.REAL_ESTATE_REVENUE.value: "revenue",
    AccountRoleNames.REAL_ESTATE_FORFEITED_INCOME.value: "revenue",
    AccountRoleNames.REAL_ESTATE_FORFEITED_BALANCES.value: "liability",
    "REAL_ESTATE_BOOKING_ADVANCE": "liability",
    "REAL_ESTATE_CONTRACT_LIABILITY": "liability",
    "REAL_ESTATE_REVENUE": "revenue",
    "REAL_ESTATE_FORFEITED_INCOME": "revenue",
    "REAL_ESTATE_FORFEITED_BALANCES": "liability",
    AccountRoleNames.REAL_ESTATE_BROKER_COMMISSION_EXPENSE.value: "expense",
    AccountRoleNames.REAL_ESTATE_BROKER_PAYABLE.value: "liability",
    AccountRoleNames.REAL_ESTATE_BROKER_CLAWBACK_ASSET.value: "asset",
    "REAL_ESTATE_BROKER_COMMISSION_EXPENSE": "expense",
    "REAL_ESTATE_BROKER_PAYABLE": "liability",
    "REAL_ESTATE_BROKER_CLAWBACK_ASSET": "asset",
    AccountRoleNames.REAL_ESTATE_WIP_CONSTRUCTION.value: "asset",
    "REAL_ESTATE_WIP_CONSTRUCTION": "asset",
    AccountRoleNames.REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE.value: "liability",
    "REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE": "liability",
    AccountRoleNames.REAL_ESTATE_NOMINATED_SUBCONTRACTOR_PAYABLE.value: "liability",
    "REAL_ESTATE_NOMINATED_SUBCONTRACTOR_PAYABLE": "liability",
    AccountRoleNames.REAL_ESTATE_JUDICIAL_GARNISHMENT_ESCROW.value: "liability",
    "REAL_ESTATE_JUDICIAL_GARNISHMENT_ESCROW": "liability",
    AccountRoleNames.REAL_ESTATE_UNVERIFIED_WORK_HOLD.value: "liability",
    "REAL_ESTATE_UNVERIFIED_WORK_HOLD": "liability",
    AccountRoleNames.REAL_ESTATE_TRIPARTITE_SUPPLIER_LIEN_PAYABLE.value: "liability",
    "REAL_ESTATE_TRIPARTITE_SUPPLIER_LIEN_PAYABLE": "liability",
    AccountRoleNames.REAL_ESTATE_CONTRACTOR_ADVANCE.value: "asset",
    "REAL_ESTATE_CONTRACTOR_ADVANCE": "asset",
    AccountRoleNames.REAL_ESTATE_LANDOWNER_PAYABLE.value: "liability",
    "REAL_ESTATE_LANDOWNER_PAYABLE": "liability",
    AccountRoleNames.REAL_ESTATE_LAND_COST.value: "asset",
    "REAL_ESTATE_LAND_COST": "asset",
    AccountRoleNames.REAL_ESTATE_RESTRICTED_CASH.value: "asset",
    "REAL_ESTATE_RESTRICTED_CASH": "asset",
    AccountRoleNames.REAL_ESTATE_MAINTENANCE_ESCROW_LIABILITY.value: "liability",
    "REAL_ESTATE_MAINTENANCE_ESCROW_LIABILITY": "liability",
    AccountRoleNames.REAL_ESTATE_MAINTENANCE_LEVY_RECEIVABLE.value: "asset",
    "REAL_ESTATE_MAINTENANCE_LEVY_RECEIVABLE": "asset",
    AccountRoleNames.REAL_ESTATE_TRANSFER_FEE_INCOME.value: "revenue",
    "REAL_ESTATE_TRANSFER_FEE_INCOME": "revenue",
    AccountRoleNames.REAL_ESTATE_INFRASTRUCTURE_ASSET.value: "asset",
    "REAL_ESTATE_INFRASTRUCTURE_ASSET": "asset",
    AccountRoleNames.REAL_ESTATE_FINISHING_RECEIVABLE.value: "asset",
    "REAL_ESTATE_FINISHING_RECEIVABLE": "asset",
    AccountRoleNames.REAL_ESTATE_FINISHING_REVENUE.value: "revenue",
    "REAL_ESTATE_FINISHING_REVENUE": "revenue",
    AccountRoleNames.REAL_ESTATE_FINISHING_TABLE_TAX_PAYABLE.value: "liability",
    "REAL_ESTATE_FINISHING_TABLE_TAX_PAYABLE": "liability",
    AccountRoleNames.REAL_ESTATE_FINISHING_ADVANCE_LIABILITY.value: "liability",
    "REAL_ESTATE_FINISHING_ADVANCE_LIABILITY": "liability",
    AccountRoleNames.REAL_ESTATE_FINISHING_ESCROW_BANK.value: "asset",
    "REAL_ESTATE_FINISHING_ESCROW_BANK": "asset",
}


LEGACY_ROLE_FALLBACKS: Dict[str, str] = {
    # أوراق القبض والدفع والشيكات برسم التحصيل
    AccountRoleNames.NOTES_RECEIVABLE_CONTROL.value: "11220",
    "NOTES_RECEIVABLE_CONTROL": "11220",
    AccountRoleNames.CHEQUES_UNDER_COLLECTION.value: "11190",
    "CHEQUES_UNDER_COLLECTION": "11190",
    AccountRoleNames.NOTES_PAYABLE_CONTROL.value: "21120",
    "NOTES_PAYABLE_CONTROL": "21120",

    # عهد نقدية وسلف ومستحقات عهد وتأمينات وعجز
    AccountRoleNames.CUSTODY_TEMPORARY_CONTROL.value: "11130",
    "CUSTODY_TEMPORARY_CONTROL": "11130",
    AccountRoleNames.CUSTODY_PERMANENT_CONTROL.value: "11230",
    "CUSTODY_PERMANENT_CONTROL": "11230",
    AccountRoleNames.CUSTODY_OVERRUN_PAYABLES.value: "21230",
    "CUSTODY_OVERRUN_PAYABLES": "21230",
    AccountRoleNames.REFUNDABLE_DEPOSITS_ASSET.value: "11440",
    "REFUNDABLE_DEPOSITS_ASSET": "11440",
    "refundable_deposits_asset": "11440",
    AccountRoleNames.CUSTODY_SHORTAGE_LOSS.value: "54900",
    "CUSTODY_SHORTAGE_LOSS": "54900",
    "custody_shortage_loss": "54900",

    # مبيعات التقسيط والفوائد
    AccountRoleNames.INSTALLMENT_UNEARNED_INTEREST.value: "21350",
    "INSTALLMENT_UNEARNED_INTEREST": "21350",
    AccountRoleNames.INSTALLMENT_REALIZED_INTEREST.value: "42310",
    "INSTALLMENT_REALIZED_INTEREST": "42310",
    AccountRoleNames.INSTALLMENT_LATE_FEES.value: "42400",
    "INSTALLMENT_LATE_FEES": "42400",
    AccountRoleNames.INSTALLMENT_EARLY_SETTLEMENT_DISCOUNT.value: "41940",
    "INSTALLMENT_EARLY_SETTLEMENT_DISCOUNT": "41940",

    # النقدية والبنوك
    AccountRoleNames.DEFAULT_CASH_DRAWER.value: "11110",
    "DEFAULT_CASH_DRAWER": "11110",
    "CASH_CONTROL_ACCOUNT": "11120",
    "CASH_ACCOUNT": "11110",
    AccountRoleNames.DEFAULT_BANK_ACCOUNT.value: "11160001",
    "DEFAULT_BANK_ACCOUNT": "11160001",
    "BANK_CONTROL_ACCOUNT": "11160",
    "BANK_ACCOUNT": "11160001",
    AccountRoleNames.CASH_IN_TRANSIT_CONTROL.value: "11150",
    "CASH_IN_TRANSIT_CONTROL": "11150",
    "CASH_IN_TRANSIT_ACCOUNT": "11150",

    # العملاء والموردين
    AccountRoleNames.CUSTOMER_RECEIVABLE_CONTROL.value: "11210",
    "CUSTOMER_RECEIVABLE_CONTROL": "11210",
    "AR_CONTROL_ACCOUNT": "11210",
    "CUSTOMERS_CONTROL_ACCOUNT": "11210",
    "CUSTOMER_CONTROL_ACCOUNT": "11210",
    AccountRoleNames.SUPPLIER_PAYABLE_CONTROL.value: "21110",
    "SUPPLIER_PAYABLE_CONTROL": "21110",
    "AP_CONTROL_ACCOUNT": "21110",
    "SUPPLIERS_CONTROL_ACCOUNT": "21110",
    "SUPPLIER_CONTROL_ACCOUNT": "21110",

    # وسيط البضاعة GRNI
    AccountRoleNames.GRNI_CLEARING.value: "21210",
    "GRNI_CLEARING": "21210",
    "GRNI_CLEARING_ACCOUNT": "21210",
    "GRNI_ACCOUNT": "21210",

    # المبيعات والمردودات والخصومات
    AccountRoleNames.SALES_REVENUE.value: "41100",
    "SALES_REVENUE": "41100",
    "SALES_REVENUE_ACCOUNT": "41100",
    "GENERAL_SALES_REVENUE": "41100",
    "SALES_ACCOUNT": "41100",
    AccountRoleNames.SALES_RETURNS.value: "41910",
    "SALES_RETURNS": "41910",
    "SALES_RETURNS_ACCOUNT": "41910",
    AccountRoleNames.SALES_DISCOUNTS.value: "41930",
    "SALES_DISCOUNTS": "41930",
    "SALES_DISCOUNTS_ACCOUNT": "41930",

    # المشتريات والمردودات والخصومات
    AccountRoleNames.PURCHASE_DISCOUNTS.value: "51930",
    "PURCHASE_DISCOUNTS": "51930",
    "PURCHASE_DISCOUNTS_ACCOUNT": "51930",
    "EARNED_DISCOUNT_ACCOUNT": "51930",
    "EARNED_DISCOUNT": "51930",
    AccountRoleNames.PURCHASE_RETURNS.value: "51910",
    "PURCHASE_RETURNS": "51910",
    "PURCHASE_RETURNS_ACCOUNT": "51910",

    # تكلفة البضاعة المباعة والمخزون
    AccountRoleNames.COGS_EXPENSE.value: "51100",
    "COGS_EXPENSE": "51100",
    "COGS_EXPENSE_ACCOUNT": "51100",
    "COGS_ACCOUNT": "51100",
    AccountRoleNames.INVENTORY_GENERAL.value: "11310",
    "INVENTORY_GENERAL": "11310",
    "INVENTORY_CONTROL_ACCOUNT": "11310",
    "INVENTORY_ACCOUNT": "11310",
    "INVENTORY_ASSET": "11310",

    # الضرائب
    AccountRoleNames.VAT_OUTPUT.value: "21310",
    "VAT_OUTPUT": "21310",
    "OUTPUT_TAX_ACCOUNT": "21310",
    "SALES_TAX_PAYABLE": "21310",
    AccountRoleNames.VAT_INPUT.value: "11510",
    "VAT_INPUT": "11510",
    "INPUT_TAX_ACCOUNT": "11510",
    "INPUT_VAT": "11510",
    "PURCHASE_TAX_RECEIVABLE": "11510",
    AccountRoleNames.WITHHOLDING_TAX_PAYABLE.value: "21330",
    "WITHHOLDING_TAX_PAYABLE": "21330",
    "WHT_PAYABLE": "21330",
    AccountRoleNames.WITHHOLDING_TAX_RECEIVABLE.value: "11520",
    "WITHHOLDING_TAX_RECEIVABLE": "11520",
    "CUSTOMER_WHT_RECEIVABLE": "11520",
    "WHT_RECEIVABLE": "11520",

    # أرباح وخسائر فروق العملة والتقريب والمصاريف البنكية
    AccountRoleNames.FX_REALIZED_GAIN.value: "43100",
    "FX_REALIZED_GAIN": "43100",
    "FX_REALIZED_GAIN_ACCOUNT": "43100",
    "FX_GAIN_ACCOUNT": "43100",
    AccountRoleNames.FX_REALIZED_LOSS.value: "54300",
    "FX_REALIZED_LOSS": "54300",
    "FX_REALIZED_LOSS_ACCOUNT": "54300",
    "FX_LOSS_ACCOUNT": "54300",
    AccountRoleNames.ROUNDING_DIFFERENCE_ACCOUNT.value: "54400",
    "ROUNDING_DIFFERENCE_ACCOUNT": "54400",
    "ROUNDING_DIFF_ACCOUNT": "54400",
    AccountRoleNames.BANK_CHARGES_EXPENSE.value: "54100",
    "BANK_CHARGES_EXPENSE": "54100",
    "BANK_CHARGES_ACCOUNT": "54100",
    "BANK_FEES_EXPENSE": "54100",

    # دفعات مقدمة
    AccountRoleNames.CUSTOMER_ADVANCE_LIABILITY.value: "21510",
    "CUSTOMER_ADVANCE_LIABILITY": "21510",
    "DEFERRED_REVENUE_ACCOUNT": "21510",
    AccountRoleNames.SUPPLIER_ADVANCE_ASSET.value: "11410",
    "SUPPLIER_ADVANCE_ASSET": "11410",

    # حقوق الملكية والأرصدة الافتتاحية
    AccountRoleNames.OPENING_BALANCE_EQUITY.value: "31010",
    "OPENING_BALANCE_EQUITY": "31010",
    "OPENING_BALANCE_EQUITY_ACCOUNT": "31010",
    "OPENING_BALANCES": "31010",
    "OPENING_BALANCES_ACCOUNT": "31010",
    "RETAINED_EARNINGS": "32010",
    "RETAINED_EARNINGS_ACCOUNT": "32010",
    "CAPITAL_EQUITY": "31000",
    "CAPITAL_EQUITY_ACCOUNT": "31000",

    # الإيرادات والمصروفات الأخرى
    "OTHER_INCOME": "42000",
    "OTHER_INCOME_ACCOUNT": "42000",
    "OTHER_EXPENSE": "53000",
    "OTHER_EXPENSE_ACCOUNT": "53000",

    # الرواتب والأجور
    AccountRoleNames.SALARY_EXPENSE.value: "52100",
    "SALARY_EXPENSE": "52100",
    "SALARY_EXPENSE_ACCOUNT": "52100",
    AccountRoleNames.SOCIAL_INSURANCE_EXPENSE.value: "52200",
    "SOCIAL_INSURANCE_EXPENSE": "52200",
    "SOCIAL_INSURANCE_EXPENSE_ACCOUNT": "52200",
    AccountRoleNames.SOCIAL_INSURANCE.value: "21420",
    "SOCIAL_INSURANCE": "21420",
    AccountRoleNames.INCOME_TAX.value: "21320",
    "INCOME_TAX": "21320",
    AccountRoleNames.SALARY_PAYABLES.value: "21410",
    "SALARY_PAYABLES": "21410",
    AccountRoleNames.EMPLOYEE_ADVANCE.value: "11230",
    "EMPLOYEE_ADVANCE": "11230",
    AccountRoleNames.END_OF_SERVICE_EXPENSE.value: "52300",
    "END_OF_SERVICE_EXPENSE": "52300",
    AccountRoleNames.END_OF_SERVICE_PROVISION.value: "21430",
    "END_OF_SERVICE_PROVISION": "21430",

    # القطاع العقاري IFRS 15
    AccountRoleNames.REAL_ESTATE_BOOKING_ADVANCE.value: "21101",
    "REAL_ESTATE_BOOKING_ADVANCE": "21101",
    AccountRoleNames.REAL_ESTATE_CONTRACT_LIABILITY.value: "21102",
    "REAL_ESTATE_CONTRACT_LIABILITY": "21102",
    AccountRoleNames.REAL_ESTATE_REVENUE.value: "41101",
    "REAL_ESTATE_REVENUE": "41101",
    AccountRoleNames.REAL_ESTATE_FORFEITED_INCOME.value: "42201",
    "REAL_ESTATE_FORFEITED_INCOME": "42201",
    AccountRoleNames.REAL_ESTATE_FORFEITED_BALANCES.value: "21701",
    "REAL_ESTATE_FORFEITED_BALANCES": "21701",
    AccountRoleNames.REAL_ESTATE_BROKER_COMMISSION_EXPENSE.value: "52510",
    "REAL_ESTATE_BROKER_COMMISSION_EXPENSE": "52510",
    AccountRoleNames.REAL_ESTATE_BROKER_PAYABLE.value: "21240",
    "REAL_ESTATE_BROKER_PAYABLE": "21240",
    AccountRoleNames.REAL_ESTATE_BROKER_CLAWBACK_ASSET.value: "11450",
    "REAL_ESTATE_BROKER_CLAWBACK_ASSET": "11450",
    AccountRoleNames.REAL_ESTATE_WIP_CONSTRUCTION.value: "12101",
    "REAL_ESTATE_WIP_CONSTRUCTION": "12101",
    AccountRoleNames.REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE.value: "21250",
    "REAL_ESTATE_CONTRACTOR_RETENTIONS_PAYABLE": "21250",
    AccountRoleNames.REAL_ESTATE_NOMINATED_SUBCONTRACTOR_PAYABLE.value: "21115",
    "REAL_ESTATE_NOMINATED_SUBCONTRACTOR_PAYABLE": "21115",
    AccountRoleNames.REAL_ESTATE_JUDICIAL_GARNISHMENT_ESCROW.value: "21355",
    "REAL_ESTATE_JUDICIAL_GARNISHMENT_ESCROW": "21355",
    AccountRoleNames.REAL_ESTATE_UNVERIFIED_WORK_HOLD.value: "21318",
    "REAL_ESTATE_UNVERIFIED_WORK_HOLD": "21318",
    AccountRoleNames.REAL_ESTATE_TRIPARTITE_SUPPLIER_LIEN_PAYABLE.value: "21250",
    "REAL_ESTATE_TRIPARTITE_SUPPLIER_LIEN_PAYABLE": "21250",
    AccountRoleNames.REAL_ESTATE_CONTRACTOR_ADVANCE.value: "11460",
    "REAL_ESTATE_CONTRACTOR_ADVANCE": "11460",
    AccountRoleNames.REAL_ESTATE_LANDOWNER_PAYABLE.value: "21260",
    "REAL_ESTATE_LANDOWNER_PAYABLE": "21260",
    AccountRoleNames.REAL_ESTATE_LAND_COST.value: "12102",
    "REAL_ESTATE_LAND_COST": "12102",
    AccountRoleNames.REAL_ESTATE_RESTRICTED_CASH.value: "11172",
    "REAL_ESTATE_RESTRICTED_CASH": "11172",
    AccountRoleNames.REAL_ESTATE_MAINTENANCE_ESCROW_LIABILITY.value: "21520",
    "REAL_ESTATE_MAINTENANCE_ESCROW_LIABILITY": "21520",
    AccountRoleNames.REAL_ESTATE_MAINTENANCE_LEVY_RECEIVABLE.value: "11240",
    "REAL_ESTATE_MAINTENANCE_LEVY_RECEIVABLE": "11240",
    AccountRoleNames.REAL_ESTATE_TRANSFER_FEE_INCOME.value: "42202",
    "REAL_ESTATE_TRANSFER_FEE_INCOME": "42202",
    AccountRoleNames.REAL_ESTATE_INFRASTRUCTURE_ASSET.value: "12390",
    "REAL_ESTATE_INFRASTRUCTURE_ASSET": "12390",
    AccountRoleNames.REAL_ESTATE_FINISHING_RECEIVABLE.value: "11245",
    "REAL_ESTATE_FINISHING_RECEIVABLE": "11245",
    AccountRoleNames.REAL_ESTATE_FINISHING_REVENUE.value: "41102",
    "REAL_ESTATE_FINISHING_REVENUE": "41102",
    AccountRoleNames.REAL_ESTATE_FINISHING_TABLE_TAX_PAYABLE.value: "21325",
    "REAL_ESTATE_FINISHING_TABLE_TAX_PAYABLE": "21325",
    AccountRoleNames.REAL_ESTATE_FINISHING_ADVANCE_LIABILITY.value: "21103",
    "REAL_ESTATE_FINISHING_ADVANCE_LIABILITY": "21103",
    AccountRoleNames.REAL_ESTATE_FINISHING_ESCROW_BANK.value: "11175",
    "REAL_ESTATE_FINISHING_ESCROW_BANK": "11175",
}


class AccountRoleRegistry:
    """
    سجل أدوار الحسابات المحاسبية الموحد (Unified Enterprise Facade).
    يقوم بحل الحساب بناءً على التسلسل الهرمي الثلاثي (DB -> ENV -> Legacy Fallback).
    """

    @classmethod
    def validate_role_name(cls, role_input: Union[str, AccountRoleNames]) -> str:
        """
        التحقق من تناسق اسم الدور المالي الممرر وتطبيعه
        """
        if not role_input:
            raise RoleConfigurationError("Role input cannot be empty.")

        if isinstance(role_input, AccountRoleNames):
            return role_input.value

        role_str = str(role_input).strip()
        return role_str

    @classmethod
    def resolve_role_code(cls, role_input: Union[str, AccountRoleNames]) -> str:
        """
        حل كود الحساب المقابل للدور حسب الهرم الثلاثي (DB -> ENV -> Legacy Fallback)
        """
        role_str = cls.validate_role_name(role_input)

        # 1. Priority 1: DB Configuration
        try:
            FinancialAccountRole = apps.get_model('financial', 'FinancialAccountRole', require_ready=False)
            if FinancialAccountRole and hasattr(FinancialAccountRole, 'objects'):
                db_role = (
                    FinancialAccountRole.objects.filter(role_name=role_str, is_active=True).first() or
                    FinancialAccountRole.objects.filter(role_name=role_str.upper(), is_active=True).first() or
                    FinancialAccountRole.objects.filter(role_name=role_str.lower(), is_active=True).first()
                )
                if db_role and getattr(db_role, 'account_code', None):
                    return str(db_role.account_code).strip()
        except Exception:
            pass

        # 2. Priority 2: Environment Configuration
        env_var_name = f"ACCOUNT_ROLE_{role_str.upper()}"
        env_code = os.getenv(env_var_name) or getattr(settings, env_var_name, None)
        if env_code:
            return str(env_code).strip()

        # 3. Priority 3: Legacy Fallback Configuration
        lookup_keys = [
            role_str,
            role_str.upper(),
            role_str.lower(),
            f"{role_str.upper()}_ACCOUNT",
            role_str.upper().replace('_ACCOUNT', ''),
        ]
        for k in lookup_keys:
            if k in LEGACY_ROLE_FALLBACKS:
                return LEGACY_ROLE_FALLBACKS[k]

        raise RoleConfigurationError(f"Missing account role configuration: '{role_str}' cannot be resolved.")

    @classmethod
    def get_account_code(cls, role_input: Union[str, AccountRoleNames]) -> str:
        """
        إرجاع كود الحساب المقابل للدور مع حماية ضد الاستثناءات
        """
        try:
            return cls.resolve_role_code(role_input)
        except Exception as e:
            logger.warning(f"Error resolving account code for role '{role_input}': {e}")
            role_norm = str(role_input).strip().upper() if not isinstance(role_input, AccountRoleNames) else role_input.value.upper()
            return LEGACY_ROLE_FALLBACKS.get(role_norm, "11110")

    @classmethod
    def get_account(cls, role_input: Union[str, AccountRoleNames]):
        """
        جلب وتوثيق كائن ChartOfAccounts النشط المقابل للدور مع تطبيق الحماية الدلالية (Semantic Type Guard).
        """
        ChartOfAccounts = apps.get_model('financial', 'ChartOfAccounts')
        AccountType = apps.get_model('financial', 'AccountType')
        role_str = cls.validate_role_name(role_input)
        account_code = cls.resolve_role_code(role_input)

        account = ChartOfAccounts.objects.filter(code=account_code).first()

        if not account:
            account_defaults = {
                "20200": ("دفعات مقدمة من العملاء", "liability", "credit"),
                "10500": ("دفعات مقدمة للموردين", "asset", "debit"),
                "11010": ("حساب العملاء الرئيسي", "asset", "debit"),
                "20100": ("حساب الموردين الرئيسي", "liability", "credit"),
                "11210": ("العملاء", "asset", "debit"),
                "21110": ("الموردون", "liability", "credit"),
                "11110": ("الخزينة الرئيسية", "asset", "debit"),
                "11160": ("الحسابات الجارية بالبنوك - محلي", "asset", "debit"),
                "11160001": ("حساب البنك الرئيسي", "asset", "debit"),
                "54400": ("حساب فروق تقريب العملات", "expense", "debit"),
                "54300": ("خسائر فروق العملة", "expense", "debit"),
                "43100": ("أرباح فروق العملة", "revenue", "credit"),
                "11150": ("نقدية بالطريق وتحويلات وسيطة", "asset", "debit"),
                "54100": ("عمولات ومصاريف بنكية", "expense", "debit"),
                "11510": ("ضريبة القيمة المضافة - مدخلات (مشتريات)", "asset", "debit"),
                "21310": ("ضريبة القيمة المضافة - مخرجات (مبيعات)", "liability", "credit"),
                "10100": ("الصندوق الرئيسي", "asset", "debit"),
                "10200": ("حساب البنك الرئيسي", "asset", "debit"),
                "31010": ("الأرصدة الافتتاحية", "equity", "credit"),
                "31000": ("رأس المال", "equity", "credit"),
                "32010": ("الأرباح والخسائر المرحلة", "equity", "credit"),
                "42000": ("إيرادات أخرى", "revenue", "credit"),
                "53000": ("مصروفات أخرى", "expense", "debit"),
                "11130": ("العهد النقدية المؤقتة", "asset", "debit"),
                "11135": ("صندوق المصروفات النثرية", "asset", "debit"),
                "11230": ("سلف ومستحقات العاملين", "asset", "debit"),
                "21230": ("مستحقات عهد وتجاوزات منصرفة", "liability", "credit"),
                "11440": ("تأمينات مستردة لدى الغير", "asset", "debit"),
                "54900": ("خسائر عجز العهد النقدية", "expense", "debit"),
                "21101": ("دفعات حجز عملاء عقارات", "liability", "credit"),
                "21102": ("التزامات عقود بيع وحدات عقارية (مقدمات وأقساط مؤجلة)", "liability", "credit"),
                "41101": ("إيرادات مبيعات عقارية محققة", "revenue", "credit"),
                "42201": ("إيرادات غرامات وفوائد تأخير عقارية", "revenue", "credit"),
                "21701": ("مبالغ محجوزة ومصادرة من عقود مفسوخة", "liability", "credit"),
                "52510": ("مصروف عمولات وسطاء وتسويق عقاري", "expense", "debit"),
                "21240": ("مستحقات وسطاء وشركات تسويق عقاري", "liability", "credit"),
                "11450": ("أرصدة مدينة مستردة من عمولات وسطاء", "asset", "debit"),
                "12101": ("مشروعات تحت التنفيذ - أعمال إنشائية وعقارية", "asset", "debit"),
                "21310": ("تأمينات حسن تنفيذ محتجزة لمقاولي الباطن", "liability", "credit"),
                "11350": ("دفعات مقدمة لمقاولي الباطن والتشييد", "asset", "debit"),
                "21320": ("مستحقات ملاك الأراضي - مشروعات المشاركة", "liability", "credit"),
                "12102": ("مشروعات تحت التنفيذ - تكلفة أراضي المشروع", "asset", "debit"),
            }
            if account_code in account_defaults:
                name, category, nature = account_defaults[account_code]
                acc_type, _ = AccountType.objects.get_or_create(
                    code=f"TYPE_{category.upper()}",
                    defaults={"name": f"نوع {category}", "category": category, "nature": nature}
                )
                account, _ = ChartOfAccounts.objects.get_or_create(
                    code=account_code,
                    defaults={
                        "name": name,
                        "account_type": acc_type,
                        "is_active": True,
                        "is_leaf": True
                    }
                )
            else:
                raise RoleConfigurationError(
                    f"Resolved account code '{account_code}' for role '{role_input}' does not exist in Chart of Accounts."
                )

        if hasattr(account, 'is_active') and not account.is_active:
            raise RoleConfigurationError(
                f"Account '{account_code}' resolved for role '{role_input}' is inactive."
            )

        # 4. الحماية الدلالية (Semantic Type Guard): التحقق من مطابقة نوع الحساب لطبيعة الدور
        expected_cat = ROLE_EXPECTED_CATEGORIES.get(role_str) or ROLE_EXPECTED_CATEGORIES.get(role_str.lower())
        if expected_cat and hasattr(account, 'account_type') and account.account_type:
            account_cat = str(getattr(account.account_type, 'category', '')).lower()
            if account_cat and account_cat != expected_cat.lower():
                raise RoleConfigurationError(
                    f"Account '{account.code}' ({account.name}) of category '{account_cat}' "
                    f"does not match expected category '{expected_cat}' for role '{role_input}'."
                )

        return account

    @classmethod
    def get_account_by_role(cls, role_input: Union[str, AccountRoleNames]):
        """
        Alias for get_account to ensure 100% full compatibility across all modules.
        """
        try:
            return cls.get_account(role_input)
        except Exception as e:
            logger.warning(f"Failed to get account for role '{role_input}': {e}")
            return None
