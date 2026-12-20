from __future__ import annotations

"""
AccountingGateway - Thread-Safe Central Gateway for Journal Entry Creation

This service is the single entry point for creating journal entries in the system.
It provides thread-safe operations, full validation, and integration with the
IdempotencyService to prevent duplicate entries.

Key Features:
- Thread-safe journal entry creation with proper locking
- Debit/credit balance validation
- Source linkage validation and enforcement
- Idempotency protection using specific key format: JE:{source_module}:{source_model}:{source_id}:{event_type}
- Integration with audit trail and governance systems
- Support for StockMovement, Purchase, Sale, and HR payroll workflows

Usage:
    gateway = AccountingGateway()
    entry = gateway.create_journal_entry(
        source_module='purchase',
        source_model='PurchasePayment', 
        source_id=123,
        lines=[...],
        idempotency_key='JE:purchase:PurchasePayment:123:create',
        user=request.user
    )
"""

import logging
from decimal import Decimal
from typing import List, Dict, Optional, Tuple, Any, TYPE_CHECKING
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction, connection
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.apps import apps

from ..models import IdempotencyRecord, AuditTrail, GovernanceContext
from ..exceptions import (
    GovernanceError, AuthorityViolationError, ValidationError as GovValidationError,
    ConcurrencyError, IdempotencyError
)
from ..thread_safety import DatabaseLockManager, IdempotencyLock, monitor_operation
from .idempotency_service import IdempotencyService
from .audit_service import AuditService
from .authority_service import AuthorityService
from .source_linkage_service import SourceLinkageService

# Import financial models
from financial.models.journal_entry import JournalEntry, JournalEntryLine, AccountingPeriod
from financial.models.chart_of_accounts import ChartOfAccounts

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser as User
else:
    User = Any

logger = logging.getLogger(__name__)


@dataclass
class JournalEntryLineData:
    """Data structure for journal entry line information"""
    account_code: str
    debit: Decimal
    credit: Decimal
    description: str = ""
    cost_center: Optional[str] = None
    project: Optional[str] = None
    currency: str = "EGP"
    exchange_rate: Decimal = Decimal("1.000000")
    foreign_debit: Decimal = Decimal("0.00")
    foreign_credit: Decimal = Decimal("0.00")
    cost_allocations: Optional[List[Dict[str, Any]]] = None
    
    def __post_init__(self):
        """Validate line data after initialization"""
        if self.debit < 0 or self.credit < 0:
            raise ValueError("Debit and credit amounts must be non-negative")
        if self.debit > 0 and self.credit > 0:
            raise ValueError("Line cannot have both debit and credit amounts")
        if self.debit == 0 and self.credit == 0:
            raise ValueError("Line must have either debit or credit amount")


@dataclass
class SourceInfo:
    """Data structure for source linkage information"""
    module: str
    model: str
    object_id: int
    
    def __post_init__(self):
        """Validate source info after initialization"""
        if not all([self.module, self.model, self.object_id]):
            raise ValueError("All source info fields are required")
        if self.object_id <= 0:
            raise ValueError("Object ID must be positive")


class AccountingGateway:
    """
    Thread-safe central gateway for all journal entry creation.
    
    This class enforces the single entry point pattern for journal entries,
    ensuring data integrity, proper validation, and audit trail creation.
    """
    
    # Supported source models for journal entries (allowlist)
    ALLOWED_SOURCES = {
        'customer.CustomerAllocationAudit',
        'supplier.SupplierAllocationAudit',
        'sale.CustomerAllocationAudit',
        'purchase.SupplierAllocationAudit',
        "customer.CustomerPayment",
        'product.StockMovement',
        'product.InventoryMovement',
        'product.BatchVoucher',
        'product.LandedCostDocument',
        'purchase.PurchasePayment',
        'hr.Payroll',
        'hr.PayrollPayment',
        'hr.Advance',
        'hr.InsurancePayment',
        'hr.EndOfServiceBenefit',
        'financial.PartnerTransaction',
        'financial.FinancialTransaction',
        'financial.BankReconciliation',
        'financial.JournalEntry',
        'financial.ManualJournalEntry',
        'financial.ChartOfAccounts',
        'sale.Sale',
        'sale.SalePayment',
        'sale.SaleReturn',
        'sale.SalesInvoice',
        'sale.SalesOrder',
        'sale.DeliveryNote',
        'purchase.Purchase',
        'purchase.PurchaseReturn',
        'purchase.GoodsReceivedNote',
        'purchase.SupplierBill',
        'purchase.PurchaseOrder',
        'financial.RevenueRecognitionSchedule',
        'hr.PayrollRun',
        'product.LandedCostDocument',
        'product.BatchVoucher',
        'product.BundleSale',
        'product.Product',
        'financial.EmployeeCustodyAdvance',
        'financial.PettyCashSettlement',
        'financial.CustodyTransfer',
        'financial.PettyCashCount',
        'financial.CashTransfer',
        'hr.EmployeeAssetCustody',
        'hr.EmployeeAssetTransfer',
        'cheques.Cheque',
        'cheques.ChequeActionLog',
        'cheques.ChequeBatchDeposit',
        'sale.InstallmentItem',
        'sale.InstallmentPlan',
        'sale.InstallmentSettlement',
        'real_estate.PropertyContract',
        'real_estate.UnitBooking',
        'real_estate.PropertyUnit',
        'real_estate.RealEstateProject',
        'real_estate.InstallmentPaymentTransaction',
        'real_estate.BrokerCommission',
        'real_estate.RealEstateBroker',
        'real_estate.ContractorContract',
        'real_estate.ContractorProgressCertificate',
        'real_estate.ContractorBackcharge',
        'real_estate.JointTerminationSurveyProtocol',
        'real_estate.CertificatePaymentInstallmentSchedule',
        'real_estate.AdvancePaymentGuaranteeBond',
        'real_estate.ContractorJudicialGarnishment',
        'real_estate.ContractorBankAssignment',
        'real_estate.ContractorBackToBackSupplyOrder',
        'real_estate.PropertyHandoverReceipt',
        'real_estate.BuildingFacilitySubledger',
        'real_estate.MaintenanceFundOperation',
        'real_estate.WarrantyTicket',
        'real_estate.UnitSwapRecord',
        'real_estate.ContractAssignmentEndorsement',
        'real_estate.SharedInfrastructureApportionment',
        'real_estate.AsBuiltSurveyAdjustment',
        'real_estate.ResaleContingentRefund',
        'real_estate.BookingCancellationSettlement',
        'real_estate.RefundDisbursementPayment',
    }
    
    # High-priority workflows that require strict validation
    HIGH_PRIORITY_WORKFLOWS = {
        "customer.CustomerPayment",
        'product.StockMovement',
        'hr.Payroll',
        'purchase.PurchasePayment',
    }
    
    def __init__(self):
        """Initialize the AccountingGateway with required services"""
        self.idempotency_service = IdempotencyService
        self.audit_service = AuditService
        self.authority_service = AuthorityService
        self.source_linkage_service = SourceLinkageService
    
    @staticmethod
    def generate_idempotency_key(
        module: str,
        model: str,
        object_id: int,
        operation: str = 'create'
    ) -> str:
        """
        Generate standardized idempotency key for journal entries.
        
        This method ensures consistent idempotency key format across the system.
        The format is: JE:{module}:{model}:{id}:{operation}
        
        Args:
            module: Source module (e.g., 'customer', 'transportation', 'product')
            model: Source model (e.g., 'CustomerPayment', 'DriverPayment', 'StockMovement')
            object_id: Object ID (must be positive integer)
            operation: Operation type (e.g., 'create', 'refund', 'reverse', 'payment')
            
        Returns:
            Standardized idempotency key string
            
        Raises:
            ValueError: If parameters are invalid
            
        Examples:
            >>> AccountingGateway.generate_idempotency_key('purchase', 'PurchasePayment', 123, 'create')
            'JE:purchase:PurchasePayment:123:create'
            
            >>> AccountingGateway.generate_idempotency_key('transportation', 'DriverPayment', 456, 'payment')
            'JE:transportation:DriverPayment:456:payment'
        
        Notes:
            - Keys are deterministic - same inputs always produce same key
            - Keys do NOT include timestamps or random values
            - Keys are case-sensitive
            - Operation names should be lowercase
        """
        # Validate inputs
        if not module or not isinstance(module, str):
            raise ValueError("module must be a non-empty string")
        
        if not model or not isinstance(model, str):
            raise ValueError("model must be a non-empty string")
        
        if not isinstance(object_id, int) or object_id <= 0:
            raise ValueError("object_id must be a positive integer")
        
        if not operation or not isinstance(operation, str):
            raise ValueError("operation must be a non-empty string")
        
        # Normalize operation to lowercase
        operation = operation.lower()
        
        # Generate key
        return f"JE:{module}:{model}:{object_id}:{operation}"
    
    @staticmethod
    def validate_idempotency_key(key: str) -> bool:
        """
        Validate idempotency key format.
        
        Args:
            key: Idempotency key to validate
            
        Returns:
            True if valid, False otherwise
            
        Examples:
            >>> AccountingGateway.validate_idempotency_key('JE:customer:CustomerPayment:123:create')
            True
            
            >>> AccountingGateway.validate_idempotency_key('invalid-key')
            False
            
            >>> AccountingGateway.validate_idempotency_key('JE:customer:CustomerPayment:123:create:extra')
            False
        """
        if not key or not isinstance(key, str):
            return False
        
        parts = key.split(':')
        
        # Must have exactly 5 parts: JE, module, model, id, operation
        if len(parts) != 5:
            return False
        
        # First part must be 'JE'
        if parts[0] != 'JE':
            return False
        
        # Module and model must be non-empty
        if not parts[1] or not parts[2]:
            return False
        
        # ID must be a positive integer
        try:
            obj_id = int(parts[3])
            if obj_id <= 0:
                return False
        except (ValueError, TypeError):
            return False
        
        # Operation must be non-empty
        if not parts[4]:
            return False
        
        return True
    
    @staticmethod
    def compute_payload_fingerprint(lines: List[JournalEntryLineData]) -> str:
        """
        Compute a deterministic financial payload fingerprint from JournalEntryLineData list.
        Covers all financial dimensions:
        account_code, debit, credit, foreign_debit, foreign_credit, currency,
        exchange_rate, project, cost_center, and cost_allocations.
        """
        import hashlib
        import json

        def serialize_cost_allocations(allocations):
            if not allocations:
                return []
            return sorted([
                {
                    'cost_center_id': str(a.get('cost_center_id') or a.get('cost_center') or ''),
                    'amount': str(Decimal(str(a.get('amount', 0))).quantize(Decimal('0.01'))),
                    'percentage': str(Decimal(str(a.get('percentage', 0))).quantize(Decimal('0.0001'))),
                }
                for a in allocations
            ], key=lambda x: (x['cost_center_id'], x['amount']))

        canonical_lines = []
        for line in lines:
            canonical_line = {
                'account_code': str(line.account_code).strip(),
                'debit': str(Decimal(str(line.debit)).quantize(Decimal('0.01'))),
                'credit': str(Decimal(str(line.credit)).quantize(Decimal('0.01'))),
                'foreign_debit': str(Decimal(str(getattr(line, 'foreign_debit', 0) or 0)).quantize(Decimal('0.01'))),
                'foreign_credit': str(Decimal(str(getattr(line, 'foreign_credit', 0) or 0)).quantize(Decimal('0.01'))),
                'currency': str(getattr(line, 'currency', 'EGP') or 'EGP').upper().strip(),
                'exchange_rate': str(Decimal(str(getattr(line, 'exchange_rate', '1.000000') or '1.000000')).quantize(Decimal('0.000001'))),
                'project': str(getattr(line, 'project', '') or '').strip(),
                'cost_center': str(getattr(line, 'cost_center', '') or '').strip(),
                'cost_allocations': serialize_cost_allocations(getattr(line, 'cost_allocations', None)),
            }
            canonical_lines.append(canonical_line)

        canonical_lines.sort(key=lambda l: (
            l['account_code'],
            l['debit'],
            l['credit'],
            l['foreign_debit'],
            l['foreign_credit'],
            l['currency'],
            l['exchange_rate'],
            l['project'],
            l['cost_center'],
            json.dumps(l['cost_allocations'], sort_keys=True)
        ))

        payload_bytes = json.dumps(canonical_lines, sort_keys=True).encode('utf-8')
        return hashlib.sha256(payload_bytes).hexdigest()

    def create_journal_entry(
        self,
        source_module: str,
        source_model: str,
        source_id: int,
        lines: List[JournalEntryLineData],
        idempotency_key: str,
        user: User,
        entry_type: str = 'automatic',
        description: str = '',
        reference: str = '',
        date: Optional[datetime] = None,
        accounting_period: Optional[AccountingPeriod] = None,
        financial_category=None,
        financial_subcategory=None
    ) -> JournalEntry:
        """
        Create a journal entry with full validation and thread-safety.
        
        This is the main entry point for creating journal entries. It enforces
        all governance rules, validates data integrity, and ensures thread-safe
        operation with proper locking.
        
        Args:
            source_module: Source module name (e.g., 'customer', 'product')
            source_model: Source model name (e.g., 'CustomerPayment', 'StockMovement')
            source_id: ID of the source record
            lines: List of journal entry lines
            idempotency_key: Unique key to prevent duplicate operations
            user: User creating the entry
            entry_type: Type of entry ('automatic', 'manual', etc.)
            description: Entry description
            reference: Reference number or identifier
            date: Entry date (defaults to today)
            accounting_period: Accounting period (auto-determined if not provided)
            financial_category: Optional financial category for tracking
            financial_subcategory: Optional financial subcategory for detailed tracking
            
        Returns:
            JournalEntry: The created journal entry
            
        Raises:
            AuthorityViolationError: If service lacks authority
            ValidationError: If validation fails
            IdempotencyError: If idempotency check fails
            ConcurrencyError: If concurrency conflict occurs
        """
        operation_start = timezone.now()
        
        try:
            with monitor_operation("accounting_gateway_create_entry"):
                # Ensure user exists in DB
                from django.contrib.auth import get_user_model
                User_Model = get_user_model()
                if user is None or not getattr(user, 'pk', None) or not User_Model.objects.filter(pk=user.pk).exists():
                    user = GovernanceContext.get_current_user()
                    if user is None or not getattr(user, 'pk', None) or not User_Model.objects.filter(pk=user.pk).exists():
                        user, _ = User_Model.objects.get_or_create(
                            username="system_governance_user",
                            defaults={"email": "system@governance.local", "is_superuser": True}
                        )

                # Set governance context
                GovernanceContext.set_context(
                    user=user,
                    service='AccountingGateway',
                    operation='create_journal_entry'
                )
                
                # Validate authority
                self._validate_authority(source_module, source_model)
                
                # Validate source linkage
                source_info = SourceInfo(source_module, source_model, source_id)
                self._validate_source_linkage(source_info)
                
                # Validate financial subcategory
                self._validate_financial_subcategory(financial_category, financial_subcategory)
                
                # Compute deterministic request fingerprint across lines
                current_fingerprint = self.compute_payload_fingerprint(lines)

                # Check idempotency
                is_duplicate, existing_record, existing_data = self.idempotency_service.check_and_record_operation(
                    operation_type='journal_entry',
                    idempotency_key=idempotency_key,
                    result_data={},  # Will be updated after creation
                    user=user,
                    expires_in_hours=24
                )
                
                if is_duplicate:
                    logger.info(f"Duplicate journal entry creation detected: {idempotency_key}")
                    stored_fingerprint = existing_data.get('request_fingerprint')
                    if stored_fingerprint and stored_fingerprint != current_fingerprint:
                        raise IdempotencyError(
                            operation_type='journal_entry',
                            idempotency_key=idempotency_key,
                            context={
                                'reason': 'Payload divergence detected: financial parameters differ from existing entry.',
                                'stored_fingerprint': stored_fingerprint,
                                'incoming_fingerprint': current_fingerprint
                            }
                        )
                    # Return existing journal entry
                    entry_id = existing_data.get('journal_entry_id')
                    if entry_id:
                        existing_entry = JournalEntry.objects.filter(id=entry_id).first()
                        if existing_entry:
                            if existing_entry.status == 'draft':
                                existing_entry.status = 'posted'
                                existing_entry.posted_at = timezone.now()
                                existing_entry.posted_by = user
                                existing_entry._bypass_period_lock = True
                                existing_entry.save(update_fields=['status', 'posted_at', 'posted_by'])
                                self._enforce_posting_controls(existing_entry)
                            return existing_entry
                        logger.warning(f"Idempotency record found for {idempotency_key} but JournalEntry {entry_id} was deleted. Re-creating.")
                    else:
                        raise IdempotencyError(
                            operation_type='journal_entry',
                            idempotency_key=idempotency_key,
                            context={'error': 'Existing record found but no journal entry ID'}
                        )
                # Deduce semantic entry_type if generic 'automatic', 'manual', or empty
                if not entry_type or entry_type in ['automatic', 'manual']:
                    s_mod = str(source_module or '').lower()
                    s_model = str(source_model or '').lower()
                    if 'purchase' in s_mod or 'purchase' in s_model:
                        if 'return' in s_model:
                            entry_type = 'purchase_return'
                        elif 'payment' in s_model:
                            entry_type = 'payment_voucher'
                        else:
                            entry_type = 'purchase_invoice'
                    elif 'sale' in s_mod or 'sale' in s_model:
                        if 'return' in s_model:
                            entry_type = 'sales_return'
                        elif 'payment' in s_model:
                            entry_type = 'receipt_voucher'
                        else:
                            entry_type = 'sales_invoice'
                    elif 'supplier' in s_mod or 'supplier' in s_model:
                        entry_type = 'supplier_payment'
                    elif 'customer' in s_mod or 'customer' in s_model:
                        entry_type = 'customer_payment'
                    elif 'hr' in s_mod or 'payroll' in s_mod or 'payroll' in s_model:
                        if 'advance' in s_model:
                            entry_type = 'payment_voucher'
                        elif 'insurance' in s_model:
                            entry_type = 'receipt_voucher'
                        elif 'endofservice' in s_model or 'eos' in s_model:
                            entry_type = 'payment_voucher'
                        else:
                            entry_type = 'salary_payment'
                    elif 'inventory' in s_mod or 'stock' in s_mod or 'product' in s_mod:
                        entry_type = 'inventory'

                # Create journal entry with thread-safe transaction
                journal_entry = self._create_journal_entry_atomic(
                    source_info=source_info,
                    lines=lines,
                    idempotency_key=idempotency_key,
                    user=user,
                    entry_type=entry_type,
                    description=description,
                    reference=reference,
                    date=date,
                    accounting_period=accounting_period,
                    financial_category=financial_category,
                    financial_subcategory=financial_subcategory
                )
                
                # Update idempotency record with result
                existing_record.result_data = {
                    'journal_entry_id': journal_entry.id,
                    'journal_entry_number': journal_entry.number,
                    'total_amount': str(journal_entry.total_amount),
                    'created_at': journal_entry.created_at.isoformat(),
                    'request_fingerprint': current_fingerprint
                }
                existing_record.save()
                
                # Create audit trail
                self.audit_service.log_operation(
                    model_name='JournalEntry',
                    object_id=journal_entry.id,
                    operation='CREATE',
                    user=user,
                    source_service='AccountingGateway',
                    after_data={
                        'number': journal_entry.number,
                        'source_module': source_module,
                        'source_model': source_model,
                        'source_id': source_id,
                        'total_amount': str(journal_entry.total_amount),
                        'lines_count': journal_entry.lines.count()
                    },
                    idempotency_key=idempotency_key,
                    operation_duration=(timezone.now() - operation_start).total_seconds()
                )
                
                # Synchronize Real-time Account Balance Snapshots
                try:
                    from financial.services.account_balance_sync_service import AccountBalanceSyncService
                    AccountBalanceSyncService.sync_journal_entry(journal_entry)
                except Exception as sync_err:
                    logger.warning(f"AccountBalanceSync non-blocking error: {str(sync_err)}")

                logger.info(
                    f"Journal entry created successfully: {journal_entry.number} "
                    f"for {source_module}.{source_model}#{source_id}"
                )
                
                return journal_entry
                
        except Exception as e:
            logger.error(
                f"Failed to create journal entry for {source_module}.{source_model}#{source_id}: {str(e)}"
            )
            
            # Delete the idempotency record if journal entry creation failed
            # This allows retry without idempotency conflicts
            try:
                from governance.models import IdempotencyRecord
                IdempotencyRecord.objects.filter(
                    operation_type='journal_entry',
                    idempotency_key=idempotency_key
                ).delete()
                logger.info(f"Cleared idempotency record for failed journal entry: {idempotency_key}")
            except Exception as cleanup_error:
                logger.error(f"Failed to clear idempotency record: {cleanup_error}")
            
            # Create audit trail for failure
            self.audit_service.log_operation(
                model_name='JournalEntry',
                object_id=0,  # No entry created
                operation='CREATE_FAILED',
                user=user,
                source_service='AccountingGateway',
                additional_context={
                    'error': str(e),
                    'source_module': source_module,
                    'source_model': source_model,
                    'source_id': source_id,
                    'idempotency_key': idempotency_key
                }
            )
            
            raise
        
        finally:
            GovernanceContext.clear_context()

    @classmethod
    def reverse_journal_entry(
        cls,
        journal_entry=None,
        journal_entry_id=None,
        user=None,
        reason: str = "",
    ):
        """
        Reverse a posted journal entry through LedgerCoreService with full audit trail.
        Can be called as an instance or class method.
        """
        from financial.services.ledger_core_service import LedgerCoreService
        entry_id = getattr(journal_entry, 'id', None) or journal_entry_id
        if not entry_id:
            raise GovValidationError(message="journal_entry or journal_entry_id must be provided")
        return LedgerCoreService.reverse_entry(entry_id=entry_id, user=user, reversal_reason=reason)
    
    def _create_journal_entry_atomic(
        self,
        source_info: SourceInfo,
        lines: List[JournalEntryLineData],
        idempotency_key: str,
        user: User,
        entry_type: str,
        description: str,
        reference: str,
        date: Optional[datetime],
        accounting_period: Optional[AccountingPeriod],
        financial_category=None,
        financial_subcategory=None
    ) -> JournalEntry:
        """
        Create journal entry within atomic transaction with proper locking.
        
        This method handles the actual database operations with appropriate
        locking mechanisms for thread safety.
        """
        with DatabaseLockManager.atomic_operation():
            # Validate and prepare data
            validated_lines = self._validate_and_prepare_lines(lines, source_info=source_info)
            self._validate_treasury_permissions(validated_lines, user, source_info, entry_type=entry_type, reference=reference)
            entry_date = date or timezone.localdate()
            
            from financial.services.ledger_core_service import LedgerCoreService
            
            p_source = f"{source_info.module}_{source_info.model}".upper() if source_info and source_info.module and source_info.model else "MANUAL_JOURNAL"
            
            # Create draft entry via LedgerCoreService
            draft_entry = LedgerCoreService.create_draft_entry(
                date=entry_date,
                description=description or self._generate_description(source_info),
                reference=reference,
                entry_type=entry_type,
                source_module=source_info.module if source_info else "",
                source_model=source_info.model if source_info else "",
                source_id=source_info.object_id if source_info else None,
                created_by=user,
                lines_data=validated_lines,
                idempotency_key=idempotency_key
            )
            
            # Post entry via LedgerCoreService
            posted_entry = LedgerCoreService.post_entry(
                draft_entry.id,
                user,
                posting_source=p_source,
                posting_reference=reference
            )
            
            # Record posting reference for idempotency if source info provided
            s_type = source_info.module if source_info and source_info.module else "MANUAL"
            s_id = str(source_info.object_id) if source_info and source_info.object_id else reference or str(draft_entry.id)
            if s_type and s_id:
                from financial.models import FinancialPostingReference
                FinancialPostingReference.objects.get_or_create(
                    source_type=s_type,
                    source_id=s_id,
                    posting_type="MAIN",
                    defaults={
                        "journal_entry": posted_entry
                    }
                )
            
            return posted_entry
    
    def _validate_authority(self, source_module: str, source_model: str) -> None:
        """
        Validate that AccountingGateway has authority to create entries.
        
        Args:
            source_module: Source module name
            source_model: Source model name
            
        Raises:
            AuthorityViolationError: If authority validation fails
        """
        # Check if this service has authority for JournalEntry operations
        if not self.authority_service.validate_authority(
            service_name='AccountingGateway',
            model_name='JournalEntry',
            operation='CREATE'
        ):
            raise AuthorityViolationError(
                service='AccountingGateway',
                model='JournalEntry',
                operation='CREATE',
                message="AccountingGateway lacks authority to create JournalEntry records",
                error_code="AUTHORITY_VIOLATION",
                context={
                    'service': 'AccountingGateway',
                    'model': 'JournalEntry',
                    'operation': 'CREATE'
                }
            )
        
        # Additional validation for high-priority workflows
        source_key = f"{source_module}.{source_model}"
        if source_key in self.HIGH_PRIORITY_WORKFLOWS:
            logger.info(f"High-priority workflow detected: {source_key}")
            # Could add additional validation here if needed
    
    def _validate_source_linkage(self, source_info: SourceInfo) -> None:
        """
        Validate source linkage using SourceLinkageService.
        
        Args:
            source_info: Source information to validate
            
        Raises:
            ValidationError: If source linkage validation fails
        """
        source_key = f"{source_info.module}.{source_info.model}"
        
        # Check allowlist
        if source_key not in self.ALLOWED_SOURCES:
            raise GovValidationError(
                message=f"Source model not in allowlist: {source_key}",
                context={
                    'source_key': source_key,
                    'allowed_sources': list(self.ALLOWED_SOURCES)
                }
            )
        
        # Skip DB record existence check for direct manual entries
        if source_key in ['financial.ManualJournalEntry', 'financial.JournalEntry', 'finance.ManualAdjustment']:
            return

        # Validate linkage exists
        if not self.source_linkage_service.validate_linkage(
            source_info.module,
            source_info.model,
            source_info.object_id
        ):
            raise GovValidationError(
                message=f"Invalid source linkage: {source_key}#{source_info.object_id}",
                context={
                    'source_module': source_info.module,
                    'source_model': source_info.model,
                    'source_id': source_info.object_id
                }
            )
    
    def _validate_financial_subcategory(
        self,
        category,
        subcategory
    ) -> None:
        """
        Validate financial subcategory belongs to the specified category.
        
        Args:
            category: FinancialCategory instance or None
            subcategory: FinancialSubcategory instance or None
            
        Raises:
            ValidationError: If subcategory validation fails
        """
        # Allow both None
        if category is None and subcategory is None:
            return
        
        # Subcategory without category is invalid
        if subcategory is not None and category is None:
            raise GovValidationError(
                message="Cannot specify financial_subcategory without financial_category",
                context={
                    'subcategory_id': subcategory.id,
                    'subcategory_name': subcategory.name
                }
            )
        
        # Validate subcategory belongs to category
        if subcategory is not None and category is not None:
            if subcategory.parent_category_id != category.id:
                raise GovValidationError(
                    message="Financial subcategory does not belong to the specified category",
                    context={
                        'category_id': category.id,
                        'category_name': category.name,
                        'subcategory_id': subcategory.id,
                        'subcategory_name': subcategory.name,
                        'subcategory_parent_category_id': subcategory.parent_category_id
                    }
                )

    def _validate_treasury_permissions(
        self,
        validated_lines: List[Dict],
        user: User,
        source_info: Optional[SourceInfo] = None,
        entry_type: Optional[str] = None,
        reference: Optional[str] = None
    ) -> None:
        """
        Kernel-level validation to enforce user treasury deposit and disbursement permissions.
        Prevents unauthorized debit/credit on cash, bank, and custody accounts before database commit.
        Autonomous system tasks (Closing runs, FX revaluation, revenue recognition) pass under system authority.
        Opening balance entries (entry_type='opening' or reference starts with OPB-) pass under accounting provisioning authority.
        """
        if not user or user.is_superuser:
            return

        # Opening balance provisioning and migration entries are exempt from front-office cashier deposit/disbursement checks
        if entry_type == 'opening' or (reference and str(reference).startswith(('OPB-', 'MIG-OPB-'))):
            return

        if source_info and source_info.module.lower() in [
            'period_close', 'fx_revaluation', 'revenue_recognition',
            'closing_engine', 'opening_balance', 'treasury_provisioning',
            'opening_balance_migration'
        ]:
            return

        from financial.services.treasury_security_service import TreasurySecurityService

        for line in validated_lines:
            acc = line.get('account')
            if not acc:
                continue

            is_treasury = (
                getattr(acc, 'is_cash_account', False)
                or getattr(acc, 'is_bank_account', False)
                or (hasattr(acc, 'account_type') and getattr(acc.account_type, 'code', '').lower() in ['cash', 'bank'])
                or (hasattr(acc, 'code') and (str(acc.code).startswith('1145') or str(acc.code).startswith('1051') or str(acc.code).startswith('101') or str(acc.code).startswith('102')))
            )

            if not is_treasury:
                continue

            debit_amt = line.get('debit', Decimal('0.00')) or Decimal('0.00')
            credit_amt = line.get('credit', Decimal('0.00')) or Decimal('0.00')

            # Debit to cash/bank is an Inflow / Deposit
            if debit_amt > Decimal('0.00'):
                # Custody accounts do not receive client cashier deposits; skip deposit cashier enforcement for custody
                if not getattr(acc, 'is_custody_account', False):
                    TreasurySecurityService.enforce_deposit(user, acc.id)

            # Credit to cash/bank is an Outflow / Disbursement
            if credit_amt > Decimal('0.00'):
                TreasurySecurityService.enforce_disbursement(user, acc.id, amount=credit_amt)
    
    def _validate_and_prepare_lines(self, lines: List[JournalEntryLineData], source_info=None) -> List[Dict]:
        """
        Validate journal entry lines and prepare them for database insertion.
        
        Args:
            lines: List of journal entry line data
            
        Returns:
            List[Dict]: Validated and prepared line data
            
        Raises:
            ValidationError: If line validation fails
        """
        if not lines:
            raise GovValidationError(
                message="Journal entry must have at least one line",
                context={}
            )
        
        validated_lines = []
        total_debit = Decimal('0')
        total_credit = Decimal('0')
        
        for i, line_data in enumerate(lines):
            try:
                # Get account
                account = ChartOfAccounts.objects.get(
                    code=line_data.account_code,
                    is_active=True
                )
                
                # Validate account can post entries
                if not account.can_post_entries():
                    raise GovValidationError(
                message=f"Cannot post entries to account: {account.name}",
                context={'account_code': line_data.account_code}
                    )
                
                # Prepare line data
                prepared_line = {
                    'account': account,
                    'debit': line_data.debit,
                    'credit': line_data.credit,
                    'description': line_data.description or f"Line {i+1}",
                    'cost_center': line_data.cost_center,
                    'cost_allocations': getattr(line_data, 'cost_allocations', None),
                    'project': line_data.project,
                    'currency': line_data.currency,
                    'exchange_rate': line_data.exchange_rate,
                    'foreign_debit': line_data.foreign_debit,
                    'foreign_credit': line_data.foreign_credit,
                }
                
                validated_lines.append(prepared_line)
                total_debit += line_data.debit
                total_credit += line_data.credit
                
            except ChartOfAccounts.DoesNotExist:
                raise GovValidationError(
                    message=f"Account not found: {line_data.account_code}",
                    context={'account_code': line_data.account_code}
                )
        
        # Validate debit/credit balance with automatic penny rounding difference handling (Rule 3)
        diff = abs(total_debit - total_credit)
        if diff > Decimal('0.00') and diff <= Decimal('0.05'):
            from financial.services.role_registry import AccountRoleRegistry
            rounding_acc = AccountRoleRegistry.get_account_by_role("ROUNDING_DIFFERENCE_ACCOUNT")
            if not rounding_acc:
                rounding_acc = ChartOfAccounts.objects.filter(code__in=['52490', '40550', '50500'], is_active=True, is_leaf=True).first()

            if rounding_acc:
                if total_debit < total_credit:
                    validated_lines.append({
                        'account': rounding_acc,
                        'debit': diff,
                        'credit': Decimal('0.00'),
                        'description': 'فروق تقريب كسور العملة (Penny Rounding Balance)',
                        'cost_center': None,
                        'currency': 'EGP',
                        'exchange_rate': Decimal('1.000000'),
                        'foreign_debit': Decimal('0.00'),
                        'foreign_credit': Decimal('0.00'),
                    })
                    total_debit += diff
                else:
                    validated_lines.append({
                        'account': rounding_acc,
                        'debit': Decimal('0.00'),
                        'credit': diff,
                        'description': 'فروق تقريب كسور العملة (Penny Rounding Balance)',
                        'cost_center': None,
                        'currency': 'EGP',
                        'exchange_rate': Decimal('1.000000'),
                        'foreign_debit': Decimal('0.00'),
                        'foreign_credit': Decimal('0.00'),
                    })
                    total_credit += diff

        # Validate debit/credit balance
        if total_debit != total_credit:
            raise GovValidationError(
                message=f"Entry not balanced: debit {total_debit} != credit {total_credit}",
                context={
                    'total_debit': str(total_debit),
                    'total_credit': str(total_credit),
                    'difference': str(total_debit - total_credit)
                }
            )

        # الحظر الحوكمي الصارم: حظر القيود المباشرة بين حسابين خزينة/بنك بعملات مختلفة إلا لسندات التحويل المالي المعتمدة
        treasury_lines = [
            l for l in validated_lines
            if (getattr(l['account'], 'is_cash_account', False) or 
                getattr(l['account'], 'is_bank_account', False) or 
                (l['account'].account_type and l['account'].account_type.category in ['cash', 'bank', 'treasury']))
        ]

        is_cash_transfer = source_info and (
            f"{source_info.module}.{source_info.model}" == "financial.CashTransfer" or 
            getattr(source_info, 'model', '') == "CashTransfer"
        )
        if not is_cash_transfer and len(treasury_lines) >= 2:
            currencies = set()
            for t_line in treasury_lines:
                curr = t_line.get('currency') or (t_line['account'].currency.code if getattr(t_line['account'], 'currency', None) else 'EGP')
                currencies.add(curr)
            
            if len(currencies) > 1:
                raise GovValidationError(
                    message="[INVALID_CROSS_CURRENCY_TREASURY_ENTRY] محظور محاسبياً إجراء قيد مباشر بين حسابين خزينة/بنك بعملات مختلفة. يرجى استخدام خدمة تحويلات الخزينة (CashTransferService) لمعالجة فروق أرباح/خسائر العملة المحققة.",
                    context={
                        'treasury_currencies': list(currencies),
                        'treasury_accounts': [t['account'].name for t in treasury_lines]
                    }
                )

        return validated_lines
    
    def _get_accounting_period(self, date: datetime) -> AccountingPeriod:
        """
        Get accounting period for the given date.
        
        Args:
            date: Date to find period for
            
        Returns:
            AccountingPeriod: The accounting period
            
        Raises:
            ValidationError: If no valid period found
        """
        period = AccountingPeriod.get_period_for_date(date)
        if not period:
            raise GovValidationError(
                message=f"No accounting period found for date: {date}",
                context={'date': date.isoformat() if hasattr(date, 'isoformat') else str(date)}
            )
        
        return period
    
    def _validate_accounting_period(self, period: AccountingPeriod, date: datetime) -> None:
        """
        Validate accounting period can accept new entries with enhanced period lock enforcement.
        
        Args:
            period: Accounting period to validate
            date: Entry date
            
        Raises:
            ValidationError: If period validation fails
        """
        if not period.can_post_entries():
            raise GovValidationError(
                message=f"Cannot post entries to closed period: {period.name}",
                context={
                    'period_name': period.name,
                    'period_status': period.status,
                    'period_closed_at': period.closed_at.isoformat() if period.closed_at else None,
                    'attempted_date': date.isoformat() if hasattr(date, 'isoformat') else str(date)
                }
            )
        
        if not period.is_date_in_period(date):
            raise GovValidationError(
                message=f"Date {date} is outside period {period.name}",
                context={
                    'date': date.isoformat() if hasattr(date, 'isoformat') else str(date),
                    'period_start': period.start_date.isoformat(),
                    'period_end': period.end_date.isoformat(),
                    'period_name': period.name
                }
            )
        
        # Enhanced validation for period lock enforcement
        self._validate_period_lock_enforcement(period, date)
    
    def _validate_period_lock_enforcement(self, period: AccountingPeriod, date: datetime) -> None:
        """
        Enhanced period lock enforcement validation.
        
        Args:
            period: Accounting period to validate
            date: Entry date
            
        Raises:
            ValidationError: If period lock enforcement fails
        """
        # Check if period is approaching closure
        if period.status == 'open' and period.closed_at:
            time_to_closure = period.closed_at - timezone.now()
            if time_to_closure <= timezone.timedelta(hours=24):
                logger.warning(
                    f"Posting to period {period.name} which closes in {time_to_closure}"
                )
        
        # Validate period lock compliance for existing entries
        compliance_report = self.validate_period_lock_compliance(period)
        if compliance_report['unlocked_posted_entries'] > 0:
            logger.warning(
                f"Period {period.name} has {compliance_report['unlocked_posted_entries']} "
                f"unlocked posted entries - compliance issue detected"
            )
        
        # Additional validation for high-priority workflows
        current_context = GovernanceContext.get_context()
        if current_context:
            source_module = getattr(current_context, 'source_module', None)
            source_model = getattr(current_context, 'source_model', None)
            
            if source_module and source_model:
                source_key = f"{source_module}.{source_model}"
                if source_key in self.HIGH_PRIORITY_WORKFLOWS:
                    # Stricter validation for high-priority workflows
                    if compliance_report['high_priority_compliance_ratio'] < 0.95:
                        logger.warning(
                            f"High-priority workflow {source_key} posting to period {period.name} "
                            f"with low compliance ratio: {compliance_report['high_priority_compliance_ratio']:.2%}"
                        )
    
    def _enforce_posting_controls(self, journal_entry: JournalEntry) -> None:
        """
        Enforce posting controls and period lock for posted entries.
        Enhanced period lock enforcement for selected workflows.
        
        Args:
            journal_entry: Journal entry to enforce controls on
            
        Raises:
            ValidationError: If posting controls are violated
        """
        # Auto-post entries created through gateway
        if journal_entry.status == 'posted':
            # Enhanced period lock enforcement for selected workflows
            source_key = f"{journal_entry.source_module}.{journal_entry.source_model}"
            
            if source_key in self.HIGH_PRIORITY_WORKFLOWS:
                # Strict period lock enforcement for high-priority workflows
                self._enforce_strict_period_lock(journal_entry)
            
            # Lock the entry immediately after posting to prevent modification
            journal_entry.lock_entry(
                user=journal_entry.posted_by,
                reason=f"Auto-locked after posting through AccountingGateway - {source_key} workflow"
            )
            
            # Additional immutability enforcement for posted entries
            self._enforce_posted_entry_immutability(journal_entry)
            
            logger.info(f"Entry {journal_entry.number} auto-locked after posting with enhanced period controls")
    
    def create_reversal_entry(
        self,
        original_entry: JournalEntry,
        user: User,
        reason: str = "",
        partial_amount: Optional[Decimal] = None,
        idempotency_key: Optional[str] = None
    ) -> JournalEntry:
        """
        Create a reversal entry for a posted journal entry.
        This is the ONLY way to modify posted entries (period lock enforcement).
        
        Args:
            original_entry: Original journal entry to reverse
            user: User creating the reversal
            reason: Reason for reversal
            partial_amount: Optional partial amount to reverse
            idempotency_key: Optional idempotency key
            
        Returns:
            JournalEntry: The created reversal entry
            
        Raises:
            ValidationError: If reversal validation fails
        """
        operation_start = timezone.now()
        
        try:
            with monitor_operation("accounting_gateway_create_reversal"):
                # Set governance context
                GovernanceContext.set_context(
                    user=user,
                    service='AccountingGateway',
                    operation='create_reversal_entry'
                )
                
                # Validate authority
                self._validate_authority('financial', 'JournalEntry')
                
                # Validate original entry can be reversed
                if not original_entry.can_be_reversed:
                    raise GovValidationError(
                message="Original entry cannot be reversed",
                context={
                            'entry_number': original_entry.number,
                            'entry_status': original_entry.status,
                            'is_reversal': original_entry.is_reversal,
                            'already_reversed': bool(original_entry.reversed_entry),
                            'is_locked': original_entry.is_locked,
                            'period_status': original_entry.accounting_period.status
                        }
                    )
                
                # Enhanced period lock validation for reversals
                self._validate_reversal_period_controls(original_entry)
                
                # Generate idempotency key if not provided
                if idempotency_key is None:
                    idempotency_key = f"REV:{original_entry.source_module}:{original_entry.source_model}:{original_entry.source_id}:{original_entry.id}"
                
                # Check idempotency
                is_duplicate, existing_record, existing_data = self.idempotency_service.check_and_record_operation(
                    operation_type='reversal_entry',
                    idempotency_key=idempotency_key,
                    result_data={},  # Will be updated after creation
                    user=user,
                    expires_in_hours=24
                )
                
                if is_duplicate:
                    logger.info(f"Duplicate reversal entry creation detected: {idempotency_key}")
                    # Return existing reversal entry
                    entry_id = existing_data.get('reversal_entry_id')
                    if entry_id:
                        return JournalEntry.objects.get(id=entry_id)
                    else:
                        raise IdempotencyError(
                            operation_type='reversal_entry',
                            idempotency_key=idempotency_key,
                            context={'error': 'Existing record found but no reversal entry ID'}
                        )
                
                # Create reversal entry using the model method
                reversal_entry = original_entry.create_reversal_entry(
                    user=user,
                    reason=reason,
                    partial_amount=partial_amount
                )
                
                # Set idempotency key
                reversal_entry.idempotency_key = idempotency_key
                reversal_entry.save(update_fields=['idempotency_key'])
                
                # Enforce posting controls
                self._enforce_posting_controls(reversal_entry)
                
                # Update idempotency record with result
                existing_record.result_data = {
                    'reversal_entry_id': reversal_entry.id,
                    'reversal_entry_number': reversal_entry.number,
                    'original_entry_id': original_entry.id,
                    'original_entry_number': original_entry.number,
                    'reversal_amount': str(partial_amount or original_entry.total_amount),
                    'created_at': reversal_entry.created_at.isoformat()
                }
                existing_record.save()
                
                # Create audit trail
                self.audit_service.log_operation(
                    model_name='JournalEntry',
                    object_id=reversal_entry.id,
                    operation='CREATE_REVERSAL',
                    user=user,
                    source_service='AccountingGateway',
                    after_data={
                        'reversal_number': reversal_entry.number,
                        'original_number': original_entry.number,
                        'reversal_amount': str(partial_amount or original_entry.total_amount),
                        'reason': reason
                    },
                    idempotency_key=idempotency_key,
                    operation_duration=(timezone.now() - operation_start).total_seconds()
                )
                
                logger.info(
                    f"Reversal entry created successfully: {reversal_entry.number} "
                    f"for original entry {original_entry.number}"
                )
                
                return reversal_entry
                
        except Exception as e:
            logger.error(
                f"Failed to create reversal entry for {original_entry.number}: {str(e)}"
            )
            
            # Create audit trail for failure
            self.audit_service.log_operation(
                model_name='JournalEntry',
                object_id=0,  # No entry created
                operation='CREATE_REVERSAL_FAILED',
                user=user,
                source_service='AccountingGateway',
                additional_context={
                    'error': str(e),
                    'original_entry_id': original_entry.id,
                    'original_entry_number': original_entry.number,
                    'idempotency_key': idempotency_key
                }
            )
            
            raise
        
        finally:
            GovernanceContext.clear_context()
    
    def _generate_entry_number(self, entry_type: str, source_info: SourceInfo) -> str:
        """
        Generate unique journal entry number.
        
        Args:
            entry_type: Type of entry
            source_info: Source information
            
        Returns:
            str: Generated entry number
        """
        # Use source-specific prefix for better organization
        source_key = f"{source_info.module}.{source_info.model}"
        
        prefix_mapping = {
            "customer.CustomerPayment": 'CP',
            'product.StockMovement': 'SM',
            'purchase.PurchasePayment': 'PP',
            'hr.Payroll': 'PR',
            'hr.PayrollPayment': 'HR',
            'transportation.TransportationFee': 'TF',
            'finance.ManualAdjustment': 'ADJ'
        }
        
        prefix = prefix_mapping.get(source_key, 'JE')
        
        # Find next number for this prefix
        existing_entries = JournalEntry.objects.filter(
            number__startswith=f"{prefix}-"
        ).order_by('-id')
        
        max_number = 0
        for entry in existing_entries:
            try:
                parts = entry.number.split("-")
                if len(parts) >= 2:
                    current_number = int(parts[-1])
                    if current_number > max_number:
                        max_number = current_number
            except (ValueError, IndexError):
                continue
        
        new_number = max_number + 1
        return f"{prefix}-{new_number:04d}"
    
    def _generate_description(self, source_info: SourceInfo) -> str:
        """
        Generate default description for journal entry.
        
        Args:
            source_info: Source information
            
        Returns:
            str: Generated description
        """
        return f"Auto-generated entry for {source_info.module}.{source_info.model}#{source_info.object_id}"
    
    def _validate_complete_entry(self, journal_entry: JournalEntry) -> None:
        """
        Perform final validation on complete journal entry.
        
        Args:
            journal_entry: Complete journal entry to validate
            
        Raises:
            ValidationError: If final validation fails
        """
        try:
            # Use the model's built-in validation
            journal_entry.validate_entry()
            
            # Additional governance validation
            governance_result = journal_entry.validate_governance_rules()
            if not governance_result['is_valid']:
                raise GovValidationError(
                message="Governance validation failed",
                context=governance_result
                )
                
        except ValidationError as e:
            # Convert Django ValidationError to governance ValidationError
            raise GovValidationError(
                message=f"Entry validation failed: {str(e)}",
                context={'validation_errors': e.messages if hasattr(e, 'messages') else [str(e)]}
            )
    
    def validate_entry_balance(self, lines: List[JournalEntryLineData]) -> bool:
        """
        Validate that journal entry lines are balanced (debits = credits)
        with automated penny difference handling (<= 0.05 EGP).
        """
        from decimal import Decimal
        total_debit = sum(line.debit for line in lines)
        total_credit = sum(line.credit for line in lines)
        diff = (total_debit - total_credit).quantize(Decimal("0.01"))
        abs_diff = abs(diff)

        if Decimal("0.00") < abs_diff <= Decimal("0.05"):
            # Auto penny balancing to Rounding Differences Account
            from financial.models import ChartOfAccounts
            rounding_acc = ChartOfAccounts.objects.filter(code__in=["50900", "40900", "50900_ROUNDING"], is_active=True).first()
            acc_code = rounding_acc.code if rounding_acc else "50900"

            if diff > Decimal("0.00"):
                lines.append(JournalEntryLineData(
                    account_code=acc_code,
                    debit=Decimal("0.00"),
                    credit=abs_diff,
                    description="تسوية فروق تقريب كسور العملات البسيطة"
                ))
            else:
                lines.append(JournalEntryLineData(
                    account_code=acc_code,
                    debit=abs_diff,
                    credit=Decimal("0.00"),
                    description="تسوية فروق تقريب كسور العملات البسيطة"
                ))
            return True
        return total_debit == total_credit
    
    def link_to_source(self, entry: JournalEntry, source_info: SourceInfo) -> None:
        """
        Link journal entry to its source record.
        
        Args:
            entry: Journal entry to link
            source_info: Source information
        """
        entry.source_module = source_info.module
        entry.source_model = source_info.model
        entry.source_id = source_info.object_id
        entry.save(update_fields=['source_module', 'source_model', 'source_id'])
    
    def get_entry_statistics(self) -> Dict[str, Any]:
        """
        Get statistics about journal entries created through the gateway.
        
        Returns:
            Dict: Statistics including counts, amounts, and performance metrics
        """
        from django.db.models import Count, Sum, Avg
        
        stats = {}
        
        # Basic counts
        total_entries = JournalEntry.objects.filter(
            created_by_service='AccountingGateway'
        ).count()
        stats['total_entries'] = total_entries
        
        if total_entries == 0:
            return stats
        
        # Count by source model
        source_counts = JournalEntry.objects.filter(
            created_by_service='AccountingGateway'
        ).values('source_module', 'source_model').annotate(
            count=Count('id')
        ).order_by('-count')
        
        stats['by_source'] = {
            f"{item['source_module']}.{item['source_model']}": item['count']
            for item in source_counts
        }
        
        # Total amounts
        total_amount = JournalEntry.objects.filter(
            created_by_service='AccountingGateway'
        ).aggregate(
            total=Sum('lines__debit')
        )['total'] or Decimal('0')
        
        stats['total_amount'] = str(total_amount)
        
        # Recent activity (last 24 hours)
        recent_cutoff = timezone.now() - timedelta(hours=24)
        stats['recent_entries'] = JournalEntry.objects.filter(
            created_by_service='AccountingGateway',
            created_at__gte=recent_cutoff
        ).count()
        
        # High-priority workflow stats
        high_priority_count = JournalEntry.objects.filter(
            created_by_service='AccountingGateway'
        ).filter(
            source_module__in=['customer', 'product'],
            source_model__in=['CustomerPayment', 'StockMovement']
        ).count()
        
        stats['high_priority_entries'] = high_priority_count
        stats['high_priority_ratio'] = high_priority_count / total_entries if total_entries > 0 else 0
        
        return stats
    
    def get_health_status(self) -> Dict[str, Any]:
        """
        Get health status of the AccountingGateway.
        
        Returns:
            Dict: Health status with recommendations
        """
        stats = self.get_entry_statistics()
        
        health = {
            'status': 'healthy',
            'issues': [],
            'recommendations': [],
            'metrics': {
                'total_entries': stats.get('total_entries', 0),
                'recent_activity': stats.get('recent_entries', 0),
                'high_priority_ratio': stats.get('high_priority_ratio', 0)
            }
        }
        
        # Check for issues
        if stats.get('recent_entries', 0) == 0:
            health['issues'].append('No recent journal entry activity')
        
        if stats.get('high_priority_ratio', 0) < 0.5:
            health['issues'].append('Low ratio of high-priority entries')
            health['recommendations'].append('Verify high-priority workflows are using the gateway')
        
        # Check idempotency service health
        try:
            idempotency_health = self.idempotency_service.get_health_status()
            if idempotency_health and idempotency_health.get('status') != 'healthy':
                health['status'] = 'warning'
                health['issues'].append('Idempotency service issues detected')
                if 'recommendations' in idempotency_health:
                    health['recommendations'].extend(idempotency_health['recommendations'])
        except Exception as e:
            health['issues'].append(f'Could not check idempotency service health: {str(e)}')
        
        return health
        
    def lock_period_entries(self, period: AccountingPeriod, user: User) -> Dict[str, Any]:
        """
        Lock all posted entries in a closed accounting period.
        
        Args:
            period: Accounting period to lock entries for
            user: User performing the lock operation
            
        Returns:
            Dict: Summary of locked entries
        """
        if period.can_post_entries():
            raise GovValidationError(
                message="Cannot lock entries in open period",
                context={'period_name': period.name, 'period_status': period.status}
            )
        
        # Find all posted entries in the period that are not locked
        entries_to_lock = JournalEntry.objects.filter(
            accounting_period=period,
            status='posted',
            is_locked=False
        )
        
        locked_count = 0
        for entry in entries_to_lock:
            try:
                entry.lock_entry(user=user, reason=f"Period {period.name} closed")
                locked_count += 1
            except Exception as e:
                logger.error(f"Failed to lock entry {entry.number}: {str(e)}")
        
        summary = {
            'period_name': period.name,
            'total_entries': entries_to_lock.count(),
            'locked_entries': locked_count,
            'already_locked': JournalEntry.objects.filter(
                accounting_period=period,
                status='posted',
                is_locked=True
            ).count()
        }
        
        logger.info(f"Locked {locked_count} entries in period {period.name}")
        return summary
    
    def _enforce_strict_period_lock(self, journal_entry: JournalEntry) -> None:
        """
        Enforce strict period lock controls for high-priority workflows.
        
        Args:
            journal_entry: Journal entry to enforce strict controls on
            
        Raises:
            ValidationError: If strict period controls are violated
        """
        period = journal_entry.accounting_period
        
        # Validate period is still open at posting time
        if not period.can_post_entries():
            raise GovValidationError(
                message=f"Cannot post entries to closed period: {period.name}",
                context={
                    'period_name': period.name,
                    'period_status': period.status,
                    'period_closed_at': period.closed_at.isoformat() if period.closed_at else None,
                    'entry_number': journal_entry.number,
                    'source_workflow': f"{journal_entry.source_module}.{journal_entry.source_model}"
                }
            )
        
        # Additional validation for high-priority workflows
        source_key = f"{journal_entry.source_module}.{journal_entry.source_model}"
        
        # Check if period is approaching closure (within 24 hours)
        if period.closed_at and period.closed_at <= timezone.now() + timezone.timedelta(hours=24):
            logger.warning(
                f"Posting entry {journal_entry.number} to period {period.name} "
                f"which is scheduled to close soon: {period.closed_at}"
            )
        
        # Enforce additional controls for selected workflows
        if source_key == "customer.CustomerPayment":
            self._enforce_customer_payment_period_controls(journal_entry, period)
        elif source_key == 'product.StockMovement':
            self._enforce_stock_movement_period_controls(journal_entry, period)
    
    def _enforce_posted_entry_immutability(self, journal_entry: JournalEntry) -> None:
        """
        Enforce immutability of posted entries - only reversals allowed.
        
        Args:
            journal_entry: Posted journal entry to make immutable
        """
        # Set additional protection flags
        journal_entry._gateway_posted = True
        journal_entry._immutable_posted = True
        
        # Create audit trail for immutability enforcement
        self.audit_service.log_operation(
            model_name='JournalEntry',
            object_id=journal_entry.id,
            operation='ENFORCE_IMMUTABILITY',
            user=journal_entry.posted_by,
            source_service='AccountingGateway',
            additional_context={
                'entry_number': journal_entry.number,
                'period_name': journal_entry.accounting_period.name,
                'source_workflow': f"{journal_entry.source_module}.{journal_entry.source_model}",
                'enforcement_reason': 'Posted entry immutability - reversals only'
            }
        )
        
        logger.info(f"Enforced immutability on posted entry {journal_entry.number}")
    
    def _enforce_customer_payment_period_controls(self, journal_entry: JournalEntry, period: AccountingPeriod) -> None:
        """
        Enforce specific period controls for CustomerPayment workflow.
        
        Args:
            journal_entry: CustomerPayment journal entry
            period: Accounting period
        """
        if hasattr(journal_entry, 'source_id') and journal_entry.source_id:
            try:
                from customer.models import CustomerPayment
                payment = CustomerPayment.objects.get(id=journal_entry.source_id)
                
                if not period.is_date_in_period(payment.payment_date):
                    logger.warning(
                        f"CustomerPayment {payment.id} payment date outside posting period {period.name}"
                    )
            except Exception as e:
                logger.warning(f"Could not validate CustomerPayment period controls: {str(e)}") 
    
    def _enforce_stock_movement_period_controls(self, journal_entry: JournalEntry, period: AccountingPeriod) -> None:
        """
        Enforce specific period controls for StockMovement workflow.
        
        Args:
            journal_entry: StockMovement journal entry
            period: Accounting period
        """
        # StockMovement entries have stricter period controls due to inventory valuation
        if hasattr(journal_entry, 'source_id') and journal_entry.source_id:
            try:
                # Import here to avoid circular imports
                from product.models import StockMovement
                stock_movement = StockMovement.objects.get(id=journal_entry.source_id)
                
                # Validate movement date is within the posting period
                if not period.is_date_in_period(stock_movement.movement_date):
                    raise GovValidationError(
                        message="Stock movement date must be within the posting period",
                        context={
                            'movement_date': stock_movement.movement_date.isoformat(),
                            'period_start': period.start_date.isoformat(),
                            'period_end': period.end_date.isoformat(),
                            'stock_movement_id': stock_movement.id
                        }
                    )
            except Exception as e:
                logger.warning(f"Could not validate StockMovement period controls: {str(e)}")
    
    def _enforce_fee_payment_period_controls(self, journal_entry: JournalEntry, period: AccountingPeriod) -> None:
        """
        Enforce specific period controls for SalePayment workflow.
        
        Args:
            journal_entry: Payment journal entry
            period: Accounting period
        """
        if hasattr(journal_entry, 'source_id') and journal_entry.source_id:
            try:
                from sale.models import SalePayment
                payment = SalePayment.objects.get(id=journal_entry.source_id)
                
                if not period.is_date_in_period(payment.payment_date):
                    logger.warning(
                        f"Payment {payment.id} payment date outside posting period {period.name}"
                    )
                    
                days_diff = (journal_entry.date - payment.payment_date).days
                if days_diff > 1:
                    logger.warning(
                        f"Payment {payment.id} posted {days_diff} days after payment date"
                    )
            except Exception as e:
                logger.warning(f"Could not validate SalePayment period controls: {str(e)}")
    
    def validate_period_lock_compliance(self, period: AccountingPeriod) -> Dict[str, Any]:
        """
        Validate period lock compliance for all entries in a period.
        
        Args:
            period: Accounting period to validate
            
        Returns:
            Dict: Compliance report
        """
        report = {
            'period_name': period.name,
            'period_status': period.status,
            'total_entries': 0,
            'locked_entries': 0,
            'unlocked_posted_entries': 0,
            'compliance_issues': [],
            'high_priority_entries': 0,
            'high_priority_locked': 0
        }
        
        # Get all entries in the period
        entries = JournalEntry.objects.filter(accounting_period=period)
        report['total_entries'] = entries.count()
        
        for entry in entries:
            source_key = f"{entry.source_module}.{entry.source_model}"
            is_high_priority = source_key in self.HIGH_PRIORITY_WORKFLOWS
            
            if is_high_priority:
                report['high_priority_entries'] += 1
            
            if entry.is_locked:
                report['locked_entries'] += 1
                if is_high_priority:
                    report['high_priority_locked'] += 1
            elif entry.status == 'posted':
                report['unlocked_posted_entries'] += 1
                report['compliance_issues'].append({
                    'entry_number': entry.number,
                    'issue': 'Posted entry not locked',
                    'source_workflow': source_key,
                    'is_high_priority': is_high_priority
                })
        
        # Calculate compliance ratios
        if report['total_entries'] > 0:
            report['lock_compliance_ratio'] = report['locked_entries'] / report['total_entries']
        else:
            report['lock_compliance_ratio'] = 1.0
            
        if report['high_priority_entries'] > 0:
            report['high_priority_compliance_ratio'] = report['high_priority_locked'] / report['high_priority_entries']
        else:
            report['high_priority_compliance_ratio'] = 1.0
        
        return report
    
    def _validate_reversal_period_controls(self, original_entry: JournalEntry) -> None:
        """
        Validate period controls for reversal entries.
        
        Args:
            original_entry: Original journal entry to be reversed
            
        Raises:
            ValidationError: If reversal period controls are violated
        """
        # Check if original entry is properly locked
        if not original_entry.is_locked:
            logger.warning(
                f"Reversing unlocked entry {original_entry.number} - "
                f"entry should have been locked when posted"
            )
        
        # Validate original entry period
        original_period = original_entry.accounting_period
        if not original_period:
            raise GovValidationError(
                message="Original entry has no accounting period",
                context={'entry_number': original_entry.number}
            )
        
        # Check if original period is closed (reversals allowed in closed periods)
        if original_period.status == 'closed':
            logger.info(
                f"Creating reversal for entry {original_entry.number} "
                f"in closed period {original_period.name} - this is allowed"
            )
        
        # Enhanced validation for high-priority workflows
        source_key = f"{original_entry.source_module}.{original_entry.source_model}"
        if source_key in self.HIGH_PRIORITY_WORKFLOWS:
            self._validate_high_priority_reversal(original_entry, source_key)
    
    def _validate_high_priority_reversal(self, original_entry: JournalEntry, source_key: str) -> None:
        """
        Enhanced validation for high-priority workflow reversals.
        
        Args:
            original_entry: Original journal entry
            source_key: Source workflow key
        """
        # Additional validation based on workflow type
        if source_key == "customer.CustomerPayment":
            logger.info(f"Processing CustomerPayment reversal for entry {original_entry.number}")
            
        elif source_key == 'product.StockMovement':
            logger.info(f"Processing StockMovement reversal for entry {original_entry.number}")
            
        elif source_key == 'purchase.PurchasePayment':
            logger.info(f"Processing PurchasePayment reversal for entry {original_entry.number}")
        
        # Ensure original entry was created through AccountingGateway
        if original_entry.created_by_service != 'AccountingGateway':
            logger.warning(
                f"Reversing entry {original_entry.number} that was not created through AccountingGateway: "
                f"created by {original_entry.created_by_service}"
            )
    
    def enforce_period_locks_for_workflow(self, source_module: str, source_model: str, user: User) -> Dict[str, Any]:
        """
        Enforce period locks for all posted entries of a specific workflow.
        
        Args:
            source_module: Source module name
            source_model: Source model name
            user: User performing the enforcement
            
        Returns:
            Dict: Summary of enforcement actions
        """
        source_key = f"{source_module}.{source_model}"
        
        # Find all posted entries for this workflow that are not locked
        unlocked_entries = JournalEntry.objects.filter(
            source_module=source_module,
            source_model=source_model,
            status='posted',
            is_locked=False,
            created_by_service='AccountingGateway'
        )
        
        summary = {
            'workflow': source_key,
            'total_unlocked': unlocked_entries.count(),
            'locked_count': 0,
            'failed_count': 0,
            'errors': []
        }
        
        for entry in unlocked_entries:
            try:
                entry.lock_entry(
                    user=user,
                    reason=f"Period lock enforcement for {source_key} workflow"
                )
                summary['locked_count'] += 1
                
                # Create audit trail for enforcement
                self.audit_service.log_operation(
                    model_name='JournalEntry',
                    object_id=entry.id,
                    operation='ENFORCE_PERIOD_LOCK',
                    user=user,
                    source_service='AccountingGateway',
                    additional_context={
                        'entry_number': entry.number,
                        'workflow': source_key,
                        'enforcement_reason': 'Retroactive period lock enforcement'
                    }
                )
                
            except Exception as e:
                summary['failed_count'] += 1
                summary['errors'].append({
                    'entry_number': entry.number,
                    'error': str(e)
                })
                logger.error(f"Failed to lock entry {entry.number}: {str(e)}")
        
        logger.info(
            f"Period lock enforcement for {source_key}: "
            f"locked {summary['locked_count']}/{summary['total_unlocked']} entries"
        )
        
        return summary
    
    def get_period_lock_status(self) -> Dict[str, Any]:
        """
        Get comprehensive period lock status for all workflows.
        
        Returns:
            Dict: Period lock status report
        """
        status = {
            'timestamp': timezone.now().isoformat(),
            'workflows': {},
            'summary': {
                'total_posted_entries': 0,
                'total_locked_entries': 0,
                'total_unlocked_posted': 0,
                'compliance_ratio': 0.0
            }
        }
        
        # Check each high-priority workflow
        for source_key in self.HIGH_PRIORITY_WORKFLOWS:
            module, model = source_key.split('.')
            
            posted_entries = JournalEntry.objects.filter(
                source_module=module,
                source_model=model,
                status='posted',
                created_by_service='AccountingGateway'
            )
            
            locked_entries = posted_entries.filter(is_locked=True)
            unlocked_entries = posted_entries.filter(is_locked=False)
            
            workflow_status = {
                'total_posted': posted_entries.count(),
                'locked': locked_entries.count(),
                'unlocked': unlocked_entries.count(),
                'compliance_ratio': locked_entries.count() / posted_entries.count() if posted_entries.count() > 0 else 1.0
            }
            
            status['workflows'][source_key] = workflow_status
            
            # Update summary
            status['summary']['total_posted_entries'] += workflow_status['total_posted']
            status['summary']['total_locked_entries'] += workflow_status['locked']
            status['summary']['total_unlocked_posted'] += workflow_status['unlocked']
        
        # Calculate overall compliance ratio
        if status['summary']['total_posted_entries'] > 0:
            status['summary']['compliance_ratio'] = (
                status['summary']['total_locked_entries'] / 
                status['summary']['total_posted_entries']
            )
        else:
            status['summary']['compliance_ratio'] = 1.0
        
        return status


# Convenience functions for common journal entry patterns

def create_customer_payment_entry(
    customer_payment,
    user: User,
    idempotency_key: Optional[str] = None
) -> JournalEntry:
    """
    Create journal entry for customer payment using AccountingGateway.

    Args:
        customer_payment: CustomerPayment instance
        user: User creating the entry
        idempotency_key: Optional idempotency key (auto-generated if not provided)

    Returns:
        JournalEntry: Created journal entry
    """
    gateway = AccountingGateway()

    if idempotency_key is None:
        idempotency_key = IdempotencyService.generate_journal_entry_key(
            'customer', 'CustomerPayment', customer_payment.id, 'create'
        )

    # الحساب النقدي/البنكي من طريقة الدفع
    cash_account = customer_payment.payment_method  # account code

    try:
        from financial.models import ChartOfAccounts
        account = ChartOfAccounts.objects.filter(code=cash_account, is_active=True).first()
        if not account:
            raise ValueError(f"الحساب المحاسبي {cash_account} غير موجود أو غير نشط")
    except Exception as e:
        logger.error(f"فشل في التحقق من الحساب {cash_account}: {str(e)}")
        raise

    # حساب العميل المحاسبي
    customer_account = customer_payment.customer.financial_account
    if not customer_account:
        raise ValueError(f"العميل {customer_payment.customer.name} ليس له حساب محاسبي")

    lines = [
        JournalEntryLineData(
            account_code=cash_account,
            debit=customer_payment.amount,
            credit=Decimal('0'),
            description=f"دفعة من العميل - {customer_payment.customer.name}"
        ),
        JournalEntryLineData(
            account_code=customer_account.code,
            debit=Decimal('0'),
            credit=customer_payment.amount,
            description=f"تخفيض ذمم العميل - {customer_payment.customer.name}"
        )
    ]

    return gateway.create_journal_entry(
        source_module='customer',
        source_model='CustomerPayment',
        source_id=customer_payment.id,
        lines=lines,
        idempotency_key=idempotency_key,
        user=user,
        description=f"دفعة عميل - {customer_payment.customer.name}",
        reference=customer_payment.reference_number or f"CP-{customer_payment.id}"
    )


def create_stock_movement_entry(
    stock_movement,
    user: User,
    idempotency_key: Optional[str] = None
) -> JournalEntry:
    """
    Create journal entry for stock movement using AccountingGateway.
    
    Args:
        stock_movement: StockMovement instance
        user: User creating the entry
        idempotency_key: Optional idempotency key (auto-generated if not provided)
        
    Returns:
        JournalEntry: Created journal entry
    """
    from financial.models import ChartOfAccounts
    
    gateway = AccountingGateway()
    
    if idempotency_key is None:
        idempotency_key = IdempotencyService.generate_journal_entry_key(
            'product', 'StockMovement', stock_movement.id, 'create'
        )
    
    # Calculate movement value
    movement_value = stock_movement.total_cost
    
    # Helper function to get account by code with fallback
    def get_account_code(primary_code, fallback_code=None, account_type_code=None, required=True):
        """Get account code with fallback options ensuring postable account resolution"""
        codes_to_try = [c for c in [primary_code, fallback_code] if c]
        for code in codes_to_try:
            try:
                account = ChartOfAccounts.objects.get(code=code, is_active=True)
                if account.can_post_entries():
                    return account.code
                # إذا كان الحساب غير نهائي وله أبناء، نستخدم أول حساب فرعي نشط
                leaf_child = account.children.filter(is_active=True, is_leaf=True).first()
                if leaf_child and leaf_child.can_post_entries():
                    logger.info(f"Using leaf child {leaf_child.code} of parent account {code}")
                    return leaf_child.code
                leaf_desc = account.get_leaf_descendants(include_self=False)
                active_leaf = next((a for a in leaf_desc if a.is_active and a.can_post_entries()), None)
                if active_leaf:
                    return active_leaf.code
            except ChartOfAccounts.DoesNotExist:
                pass

        if account_type_code:
            try:
                account = ChartOfAccounts.objects.filter(
                    account_type__code=account_type_code, 
                    is_active=True,
                    is_leaf=True
                ).first()
                if not account:
                    account = ChartOfAccounts.objects.filter(
                        account_type__code=account_type_code, 
                        is_active=True
                    ).first()
                if account and account.can_post_entries():
                    logger.info(f"Using account type {account_type_code}: {account.code} instead of {primary_code}")
                    return account.code
            except Exception:
                pass
        
        if required:
            error_msg = f"Required account not found: {primary_code}"
            if fallback_code:
                error_msg += f" (fallback: {fallback_code})"
            if account_type_code:
                error_msg += f" (type: {account_type_code})"
            logger.error(error_msg)
            raise ValidationError(error_msg)
        else:
            logger.warning(f"Optional account not found: {primary_code}, will skip this entry")
            return None
    
    from financial.services.role_registry import AccountRoleRegistry
    
    # Get standard account codes dynamically via AccountRoleRegistry
    def_inv = AccountRoleRegistry.get_account_code("INVENTORY_CONTROL_ACCOUNT")
    def_cogs = AccountRoleRegistry.get_account_code("COGS_EXPENSE_ACCOUNT")
    def_returns = AccountRoleRegistry.get_account_code("SALES_RETURNS_ACCOUNT")
    
    inventory_account_code = get_account_code(def_inv, '10400', 'inventory', required=True)  # المخزون

    # محاولة الحصول على حساب المصروفات من التصنيف المالي للفاتورة
    expense_account_code = None
    if stock_movement.document_number:
        try:
            from purchase.models import Purchase
            purchase = Purchase.objects.filter(number=stock_movement.document_number).first()
            if purchase and purchase.financial_category:
                if purchase.financial_category.default_expense_account:
                    expense_account_code = purchase.financial_category.default_expense_account.code
                    logger.info(f"Using expense account from financial category: {expense_account_code}")
        except Exception as e:
            logger.warning(f"Could not get expense account from financial category: {str(e)}")

    if not expense_account_code:
        expense_account_code = get_account_code(def_cogs, '50100', 'cogs', required=True)  # تكلفة البضاعة المباعة
        logger.info(f"Using default expense account: {expense_account_code}")

    other_expenses_code = get_account_code('52430', '50300', 'expense', required=False) or def_cogs  # مصروفات إدارية
    sales_returns_code = get_account_code(def_returns, '41100', 'sales_return', required=False)  # مرتجعات نقدية
    
    # محاولة الحصول على حساب المورد من الفاتورة (للمشتريات فقط)
    supplier_account_code = None
    
    # فقط حركات "in" (المشتريات) تحتاج حساب المورد
    if stock_movement.movement_type == 'in' and stock_movement.document_number:
        try:
            from purchase.models import Purchase
            # البحث عن الفاتورة من رقم المستند
            purchase = Purchase.objects.filter(number=stock_movement.document_number).first()
            if purchase and purchase.supplier:
                # الحصول على الحساب المحاسبي للمورد
                if hasattr(purchase.supplier, 'financial_account') and purchase.supplier.financial_account:
                    supplier_account_code = purchase.supplier.financial_account.code
                    logger.info(f"✅ استخدام حساب المورد: {supplier_account_code}")
                else:
                    raise ValidationError(
                        f"Supplier '{purchase.supplier.name}' does not have a financial account. "
                        f"Please create a financial account for this supplier before creating purchase invoices."
                    )
            else:
                logger.warning(f"⚠️ لم يتم العثور على فاتورة مشتريات برقم: {stock_movement.document_number}")
                # للحركات "in" بدون فاتورة، نستخدم حساب الموردين الرئيسي
                supplier_account_code = get_account_code('20100', '2010', 'payables', required=False)
                if not supplier_account_code:
                    logger.warning("⚠️ حساب الموردين الرئيسي غير موجود، سيتم استخدام حساب المصروفات")
        except Purchase.DoesNotExist:
            logger.warning(f"⚠️ فاتورة المشتريات غير موجودة: {stock_movement.document_number}")
            # استخدام حساب الموردين الرئيسي كـ fallback
            supplier_account_code = get_account_code('20100', '2010', 'payables', required=False)
        except Exception as e:
            logger.error(f"❌ خطأ في الحصول على حساب المورد: {str(e)}")
            # استخدام حساب الموردين الرئيسي كـ fallback
            supplier_account_code = get_account_code('20100', '2010', 'payables', required=False)
    
    # للحركات "in" بدون document_number، نستخدم حساب الموردين الرئيسي
    elif stock_movement.movement_type == 'in' and not stock_movement.document_number:
        logger.info("ℹ️ حركة مخزون 'in' بدون document_number - استخدام حساب الموردين الرئيسي")
        supplier_account_code = get_account_code('20100', '2010', 'payables', required=False)
        if not supplier_account_code:
            # إذا لم يكن هناك حساب موردين، نستخدم حساب المصروفات
            logger.warning("⚠️ حساب الموردين غير موجود، سيتم استخدام حساب المصروفات")
            supplier_account_code = expense_account_code
    
    # Prepare journal entry lines based on movement type
    if stock_movement.movement_type == 'in':
        # Stock increase: Debit Inventory, Credit Supplier account (or expense account if no supplier)
        credit_account = supplier_account_code if supplier_account_code else expense_account_code
        quantity_text = f"{stock_movement.quantity} {stock_movement.product.unit or 'وحدة'}"
        doc_ref = f" - {stock_movement.document_number}" if stock_movement.document_number else ""
        
        lines = [
            JournalEntryLineData(
                account_code=inventory_account_code,
                debit=movement_value,
                credit=Decimal('0'),
                description=f"زيادة مخزون: {stock_movement.product.name} ({quantity_text}){doc_ref}"
            ),
            JournalEntryLineData(
                account_code=credit_account,
                debit=Decimal('0'),
                credit=movement_value,
                description=f"شراء بضاعة: {stock_movement.product.name} ({quantity_text}){doc_ref}"
            )
        ]
    elif stock_movement.movement_type in ['out', 'sale']:
        # Stock decrease: Credit Inventory, Debit Cost of Goods Sold (from financial category)
        quantity_text = f"{stock_movement.quantity} {stock_movement.product.unit or 'وحدة'}"
        doc_ref = f" - {stock_movement.document_number}" if stock_movement.document_number else ""
        
        lines = [
            JournalEntryLineData(
                account_code=expense_account_code,
                debit=movement_value,
                credit=Decimal('0'),
                description=f"تكلفة بضاعة مباعة: {stock_movement.product.name} ({quantity_text}){doc_ref}"
            ),
            JournalEntryLineData(
                account_code=inventory_account_code,
                debit=Decimal('0'),
                credit=movement_value,
                description=f"نقص مخزون: {stock_movement.product.name} ({quantity_text}){doc_ref}"
            )
        ]
    elif stock_movement.movement_type == 'adjustment':
        # Stock adjustment: Debit/Credit Inventory based on quantity change
        quantity_text = f"{abs(stock_movement.quantity)} {stock_movement.product.unit or 'وحدة'}"
        adjustment_reason = stock_movement.notes or 'تسوية جرد'
        
        if movement_value > 0:
            # Positive adjustment - increase inventory
            lines = [
                JournalEntryLineData(
                    account_code=inventory_account_code,
                    debit=movement_value,
                    credit=Decimal('0'),
                    description=f"تسوية مخزون (زيادة): {stock_movement.product.name} ({quantity_text}) - {adjustment_reason}"
                ),
                JournalEntryLineData(
                    account_code=other_expenses_code,
                    debit=Decimal('0'),
                    credit=movement_value,
                    description=f"تسوية مخزون (زيادة): {stock_movement.product.name} - {adjustment_reason}"
                )
            ]
        else:
            # Negative adjustment - decrease inventory
            lines = [
                JournalEntryLineData(
                    account_code=other_expenses_code,
                    debit=abs(movement_value),
                    credit=Decimal('0'),
                    description=f"تسوية مخزون (نقص): {stock_movement.product.name} ({quantity_text}) - {adjustment_reason}"
                ),
                JournalEntryLineData(
                    account_code=inventory_account_code,
                    debit=Decimal('0'),
                    credit=abs(movement_value),
                    description=f"تسوية مخزون (نقص): {stock_movement.product.name} ({quantity_text}) - {adjustment_reason}"
                )
            ]
    elif stock_movement.movement_type == 'transfer':
        # Stock transfer: No accounting impact (internal movement)
        # Create a memo entry with zero amounts for audit trail
        quantity_text = f"{stock_movement.quantity} {stock_movement.product.unit or 'وحدة'}"
        from_warehouse = stock_movement.warehouse.name if stock_movement.warehouse else 'غير محدد'
        to_warehouse = stock_movement.destination_warehouse.name if stock_movement.destination_warehouse else 'غير محدد'
        
        lines = [
            JournalEntryLineData(
                account_code=inventory_account_code,
                debit=Decimal('0'),
                credit=Decimal('0'),
                description=f"تحويل مخزون: {stock_movement.product.name} ({quantity_text}) من {from_warehouse} إلى {to_warehouse}"
            )
        ]
    else:
        # Default handling for other movement types (return_in, return_out, etc.)
        quantity_text = f"{stock_movement.quantity} {stock_movement.product.unit or 'وحدة'}"
        doc_ref = f" - {stock_movement.document_number}" if stock_movement.document_number else ""
        
        if stock_movement.movement_type in ['return_in', 'purchase_return']:
            # Return inbound: Debit Inventory, Credit Supplier account
            lines = [
                JournalEntryLineData(
                    account_code=inventory_account_code,
                    debit=movement_value,
                    credit=Decimal('0'),
                    description=f"مرتجع وارد: {stock_movement.product.name} ({quantity_text}){doc_ref}"
                ),
                JournalEntryLineData(
                    account_code=supplier_account_code,
                    debit=Decimal('0'),
                    credit=movement_value,
                    description=f"مرتجع مشتريات: {stock_movement.product.name} ({quantity_text}){doc_ref}"
                )
            ]
        elif stock_movement.movement_type in ['return_out', 'sale_return']:
            # Return outbound: Credit Inventory, Debit Returns/Adjustments
            # إذا لم يكن هناك حساب مردودات مبيعات، نستخدم حساب المصروفات الأخرى
            if sales_returns_code:
                lines = [
                    JournalEntryLineData(
                        account_code=sales_returns_code,
                        debit=movement_value,
                        credit=Decimal('0'),
                        description=f"مرتجع مبيعات: {stock_movement.product.name} ({quantity_text}){doc_ref}"
                    ),
                    JournalEntryLineData(
                        account_code=inventory_account_code,
                        debit=Decimal('0'),
                        credit=movement_value,
                        description=f"إرجاع للمخزون: {stock_movement.product.name} ({quantity_text}){doc_ref}"
                    )
                ]
            else:
                # Fallback: use other expenses account
                logger.warning("Sales returns account not found, using other expenses account")
                lines = [
                    JournalEntryLineData(
                        account_code=other_expenses_code,
                        debit=movement_value,
                        credit=Decimal('0'),
                        description=f"مرتجع مبيعات (بدون حساب مردودات): {stock_movement.product.name} ({quantity_text}){doc_ref}"
                    ),
                    JournalEntryLineData(
                        account_code=inventory_account_code,
                        debit=Decimal('0'),
                        credit=movement_value,
                        description=f"إرجاع للمخزون: {stock_movement.product.name} ({quantity_text}){doc_ref}"
                    )
                ]
        else:
            # Fallback for unknown movement types
            lines = [
                JournalEntryLineData(
                    account_code=inventory_account_code,
                    debit=movement_value if movement_value > 0 else Decimal('0'),
                    credit=abs(movement_value) if movement_value < 0 else Decimal('0'),
                    description=f"حركة مخزون ({stock_movement.movement_type}): {stock_movement.product.name} ({quantity_text}){doc_ref}"
                ),
                JournalEntryLineData(
                    account_code=other_expenses_code,
                    debit=abs(movement_value) if movement_value < 0 else Decimal('0'),
                    credit=movement_value if movement_value > 0 else Decimal('0'),
                    description=f"تسوية حركة مخزون: {stock_movement.movement_type} - {stock_movement.product.name}"
                )
            ]
    
    # تكوين وصف مفصل للقيد حسب نوع الحركة
    movement_type_ar = {
        'in': 'وارد',
        'out': 'صادر',
        'sale': 'مبيعات',
        'purchase': 'مشتريات',
        'adjustment': 'تسوية',
        'transfer': 'تحويل',
        'return_in': 'مرتجع وارد',
        'return_out': 'مرتجع صادر',
        'sale_return': 'مرتجع مبيعات',
        'purchase_return': 'مرتجع مشتريات'
    }.get(stock_movement.movement_type, stock_movement.movement_type)
    
    description = f"حركة مخزون ({movement_type_ar}): {stock_movement.product.name}"
    entry_type = 'inventory'  # جميع حركات المخزون نوعها inventory
    
    if stock_movement.movement_type == 'in' and stock_movement.document_number:
        # فاتورة مشتريات - نضيف اسم المورد
        try:
            from purchase.models import Purchase
            purchase = Purchase.objects.filter(number=stock_movement.document_number).first()
            if purchase and purchase.supplier:
                description = f"فاتورة مشتريات - {purchase.supplier.name} - {stock_movement.product.name}"
        except Exception as e:
            logger.warning(f"Could not get supplier name for description: {str(e)}")
    elif stock_movement.movement_type in ['out', 'sale'] and stock_movement.document_number:
        # فاتورة مبيعات
        description = f"فاتورة مبيعات - {stock_movement.document_number} - {stock_movement.product.name}"
    elif stock_movement.movement_type == 'adjustment':
        # تسوية مخزون - نبقي على inventory لأنها حركة مخزنية
        description = f"تسوية مخزون - {stock_movement.product.name}"
    elif stock_movement.movement_type == 'transfer':
        # تحويل مخزون بين المخازن - نبقي على inventory
        description = f"تحويل مخزون - {stock_movement.product.name}"
    elif stock_movement.movement_type in ['return_in', 'purchase_return']:
        # مردود مشتريات - نبقي على inventory
        description = f"مردود مشتريات - {stock_movement.product.name}"
    elif stock_movement.movement_type in ['return_out', 'sale_return']:
        # مردود مبيعات - نبقي على inventory
        description = f"مردود مبيعات - {stock_movement.product.name}"
    
    return gateway.create_journal_entry(
        source_module='product',
        source_model='StockMovement',
        source_id=stock_movement.id,
        lines=lines,
        idempotency_key=idempotency_key,
        user=user,
        entry_type=entry_type,
        description=description,
        reference=stock_movement.document_number or f"SM-{stock_movement.id}"
    )


def create_payroll_entry(
    payroll,
    user: User,
    idempotency_key: Optional[str] = None
) -> JournalEntry:
    """
    Create journal entry for payroll using AccountingGateway.
    
    Args:
        payroll: Payroll instance
        user: User creating the entry
        idempotency_key: Optional idempotency key (auto-generated if not provided)
        
    Returns:
        JournalEntry: Created journal entry
    """
    gateway = AccountingGateway()
    
    if idempotency_key is None:
        idempotency_key = IdempotencyService.generate_journal_entry_key(
            'hr', 'Payroll', payroll.id, 'create'
        )
    
    # Prepare comprehensive journal entry lines for payroll
    lines = []
    
    # Basic salary expense (debit)
    if payroll.basic_salary > 0:
        lines.append(JournalEntryLineData(
            account_code='5100',  # Salary Expense
            debit=payroll.basic_salary,
            credit=Decimal('0'),
            description=f"Basic salary - {payroll.employee.get_full_name_ar()}"
        ))
    
    # Allowances expense (debit)
    if payroll.allowances > 0:
        lines.append(JournalEntryLineData(
            account_code='5110',  # Allowances Expense
            debit=payroll.allowances,
            credit=Decimal('0'),
            description=f"Allowances - {payroll.employee.get_full_name_ar()}"
        ))
    
    # Overtime expense (debit)
    if payroll.overtime_amount > 0:
        lines.append(JournalEntryLineData(
            account_code='5120',  # Overtime Expense
            debit=payroll.overtime_amount,
            credit=Decimal('0'),
            description=f"Overtime - {payroll.employee.get_full_name_ar()}"
        ))
    
    # Bonus expense (debit)
    if payroll.bonus > 0:
        lines.append(JournalEntryLineData(
            account_code='5130',  # Bonus Expense
            debit=payroll.bonus,
            credit=Decimal('0'),
            description=f"Bonus - {payroll.employee.get_full_name_ar()}"
        ))
    
    # Social insurance payable (credit)
    if payroll.social_insurance > 0:
        lines.append(JournalEntryLineData(
            account_code='2200',  # Social Insurance Payable
            debit=Decimal('0'),
            credit=payroll.social_insurance,
            description=f"Social insurance - {payroll.employee.get_full_name_ar()}"
        ))
    
    # Tax payable (credit)
    if payroll.tax > 0:
        lines.append(JournalEntryLineData(
            account_code='2210',  # Tax Payable
            debit=Decimal('0'),
            credit=payroll.tax,
            description=f"Tax - {payroll.employee.get_full_name_ar()}"
        ))
    
    # Advance deduction coordination (credit to advance receivable)
    if payroll.advance_deduction > 0:
        lines.append(JournalEntryLineData(
            account_code='1300',  # Employee Advances Receivable
            debit=Decimal('0'),
            credit=payroll.advance_deduction,
            description=f"Advance deduction - {payroll.employee.get_full_name_ar()}"
        ))
    
    # Other deductions (credit to appropriate payable account)
    if payroll.other_deductions > 0:
        lines.append(JournalEntryLineData(
            account_code='2220',  # Other Payables
            debit=Decimal('0'),
            credit=payroll.other_deductions,
            description=f"Other deductions - {payroll.employee.get_full_name_ar()}"
        ))
    
    # Net salary payable (credit) - this is what the employee will receive
    if payroll.net_salary > 0:
        lines.append(JournalEntryLineData(
            account_code='2100',  # Salaries Payable
            debit=Decimal('0'),
            credit=payroll.net_salary,
            description=f"Net salary payable - {payroll.employee.get_full_name_ar()}"
        ))
    elif payroll.net_salary < 0:
        # Handle negative net salary (rare case where deductions exceed gross)
        lines.append(JournalEntryLineData(
            account_code='1300',  # Employee Advances Receivable (employee owes company)
            debit=abs(payroll.net_salary),
            credit=Decimal('0'),
            description=f"Employee owes company - {payroll.employee.get_full_name_ar()}"
        ))
    
    return gateway.create_journal_entry(
        source_module='hr',
        source_model='Payroll',
        source_id=payroll.id,
        lines=lines,
        idempotency_key=idempotency_key,
        user=user,
        description=f"Payroll entry for {payroll.employee.get_full_name_ar()} - {payroll.month.strftime('%Y-%m')}",
        reference=f"PAYROLL-{payroll.id}"
    )


def create_payroll_reversal(
    original_entry: JournalEntry,
    user: User,
    reason: str = "Payroll reversal",
    partial_amount: Optional[Decimal] = None,
    idempotency_key: Optional[str] = None
) -> JournalEntry:
    """
    Create reversal entry for payroll using AccountingGateway.
    This is the ONLY way to modify posted payroll entries.
    
    Args:
        original_entry: Original journal entry to reverse
        user: User creating the reversal
        reason: Reason for reversal
        partial_amount: Optional partial amount to reverse
        idempotency_key: Optional idempotency key
        
    Returns:
        JournalEntry: Created reversal entry
    """
    gateway = AccountingGateway()
    
    return gateway.create_reversal_entry(
        original_entry=original_entry,
        user=user,
        reason=reason,
        partial_amount=partial_amount,
        idempotency_key=idempotency_key
    )


def create_stock_movement_reversal(
    original_entry: JournalEntry,
    user: User,
    reason: str = "Stock movement reversal",
    partial_amount: Optional[Decimal] = None,
    idempotency_key: Optional[str] = None
) -> JournalEntry:
    """
    Create reversal entry for stock movement using AccountingGateway.
    This is the ONLY way to modify posted stock movement entries.
    
    Args:
        original_entry: Original journal entry to reverse
        user: User creating the reversal
        reason: Reason for reversal
        partial_amount: Optional partial amount to reverse
        idempotency_key: Optional idempotency key
        
    Returns:
        JournalEntry: Created reversal entry
    """
    gateway = AccountingGateway()
    
    return gateway.create_reversal_entry(
        original_entry=original_entry,
        user=user,
        reason=reason,
        partial_amount=partial_amount,
        idempotency_key=idempotency_key
    )


def create_return_cogs_reversal_entry(command) -> JournalEntry:
    """
    Create COGS reversal entry for sales returns.
    """
    from financial.services.legacy_adapter import LegacyAccountingAdapter
    from financial.services.role_registry import AccountRoleRegistry

    inv_acc = getattr(command, "inventory_account", None) or AccountRoleRegistry.get_account_by_role("INVENTORY_ACCOUNT")
    cogs_acc = getattr(command, "cogs_account", None) or AccountRoleRegistry.get_account_by_role("COGS_ACCOUNT")
    doc_num = getattr(command, "document_number", getattr(command, "return_number", "N/A"))

    lines = [
        {"account": inv_acc, "debit": command.amount, "credit": 0, "description": f"استرداد مخزون مرتجع مبيعات #{doc_num}"},
        {"account": cogs_acc, "debit": 0, "credit": command.amount, "description": f"عكس تكلفة مبيعات مرتجع #{doc_num}"},
    ]

    return LegacyAccountingAdapter.post_journal_entry(
        description=f"قيد استرداد مخزون وعكس تكلفة المبيعات لمرتجع #{doc_num}",
        date=command.posting_date,
        lines=lines,
        user=command.user,
        idempotency_key=f"JE:sales:SalesReturn:{doc_num}:cogs_reversal",
        source_module="sale",
        source_model="SalesReturnHeader",
        source_id=getattr(command, "return_header_id", 1),
        entry_type="automatic"
    )


def create_tax_posting(command) -> JournalEntry:
    from financial.services.legacy_adapter import LegacyAccountingAdapter
    from financial.services.role_registry import AccountRoleRegistry

    tax_acc = getattr(command, "credit_account_code", None) or AccountRoleRegistry.get_account_by_role("OUTPUT_TAX_ACCOUNT")
    ar_acc = getattr(command, "debit_account_code", None) or AccountRoleRegistry.get_account_by_role("AR_CONTROL_ACCOUNT")

    amt = getattr(command, "functional_tax_amount", getattr(command, "functional_amount", getattr(command, "tax_amount", Decimal("0.00"))))

    lines = [
        {"account": ar_acc, "debit": amt, "credit": 0, "description": f"استحقاق ضريبة مستند #{command.document_number}"},
        {"account": tax_acc, "debit": 0, "credit": amt, "description": f"ضريبة مخرجات مستند #{command.document_number}"},
    ]

    return LegacyAccountingAdapter.post_journal_entry(
        description=f"قيد احتساب الضريبة لمستند #{command.document_number}",
        date=getattr(command, "posting_date", timezone.localdate()),
        lines=lines,
        user=command.user,
        idempotency_key=f"JE:tax:TaxDetermination:{command.document_number}:post",
        source_module="financial",
        source_model="TaxDeterminationAudit",
        source_id=getattr(command, "document_id", 1),
        entry_type="automatic"
    )


def create_tax_reversal_posting(command=None, user=None, reason="", **kwargs) -> JournalEntry:
    from financial.services.legacy_adapter import LegacyAccountingAdapter
    from financial.services.role_registry import AccountRoleRegistry

    if hasattr(command, "original_audit"):
        audit = command.original_audit
        rev_amt = getattr(command, "reversal_amount", Decimal("0.00"))
        user = getattr(command, "user", user)
    elif hasattr(command, "id"):
        # command is JournalEntry
        orig_entry = command
        user = user or kwargs.get("user")
        if orig_entry.status != "posted":
            from financial.models.journal_entry import JournalEntry
            JournalEntry.objects.filter(pk=orig_entry.pk).update(
                status="posted",
                posted_at=timezone.now(),
                posted_by=user
            )
        from financial.services.ledger_core_service import LedgerCoreService
        return LedgerCoreService.reverse_entry(orig_entry.id, user=user, reversal_reason=reason)
    else:
        audit = getattr(command, "original_audit", None)
        rev_amt = getattr(command, "reversal_amount", Decimal("0.00"))

    tax_acc = AccountRoleRegistry.get_account_by_role("OUTPUT_TAX_ACCOUNT")
    ar_acc = AccountRoleRegistry.get_account_by_role("AR_CONTROL_ACCOUNT")

    doc_num = audit.document_number if audit else "N/A"
    audit_id = audit.id if audit else 1

    lines = [
        {"account": tax_acc, "debit": rev_amt, "credit": 0, "description": f"تسوية عكس ضريبة مستند #{doc_num}"},
        {"account": ar_acc, "debit": 0, "credit": rev_amt, "description": f"عكس استحقاق ضريبة عميل"},
    ]

    return LegacyAccountingAdapter.post_journal_entry(
        description=f"قيد عكس الضريبة لمستند #{doc_num}",
        date=timezone.localdate(),
        lines=lines,
        user=user,
        idempotency_key=f"JE:tax:TaxReversal:{audit_id}:reversal",
        source_module="financial",
        source_model="TaxReversal",
        source_id=audit_id,
        entry_type="automatic"
    )


def create_credit_note_posting(command) -> JournalEntry:
    from financial.services.legacy_adapter import LegacyAccountingAdapter
    from financial.services.role_registry import AccountRoleRegistry
    from financial.services.accounting_integration_service import AccountingIntegrationService

    doc_num = getattr(command, "document_number", getattr(command, "credit_note_number", "N/A"))
    subtotal_amt = Decimal(str(getattr(command, "subtotal_amount", getattr(command, "amount", Decimal("0.00"))))).quantize(Decimal("0.01"))
    tax_amt = Decimal(str(getattr(command, "tax_amount", Decimal("0.00")))).quantize(Decimal("0.01"))
    total_amt = Decimal(str(getattr(command, "total_amount", subtotal_amt + tax_amt))).quantize(Decimal("0.01"))

    curr_code, rate, is_foreign = AccountingIntegrationService._get_document_currency_context(command)
    to_func = AccountingIntegrationService._to_functional
    fx_kw = AccountingIntegrationService._fx_line_kwargs

    # تثبيت إجمالي العميل بالعملة الوظيفية لمطابقة الأستاذ المساعد بالقرش
    total_func = to_func(total_amt, rate)
    tax_func = to_func(tax_amt, rate) if tax_amt > Decimal("0.00") else Decimal("0.00")
    subtotal_func = max(Decimal("0.00"), total_func - tax_func) if subtotal_amt > Decimal("0.00") else Decimal("0.00")

    sales_ret_acc = getattr(command, "revenue_account", None) or AccountRoleRegistry.get_account_by_role("SALES_RETURNS_ACCOUNT")
    tax_acc = getattr(command, "vat_account", None) or AccountRoleRegistry.get_account_by_role("OUTPUT_TAX_ACCOUNT")
    ar_acc = getattr(command, "customer_account", None) or AccountRoleRegistry.get_account_by_role("AR_CONTROL_ACCOUNT")

    lines = []
    if subtotal_func > 0:
        lines.append({
            "account": sales_ret_acc,
            "debit": subtotal_func,
            "credit": 0,
            "description": f"مرتجع/إشعار دائن #{doc_num}",
            **fx_kw(curr_code, rate, is_foreign, foreign_debit=subtotal_amt),
        })
    if tax_func > 0:
        lines.append({
            "account": tax_acc,
            "debit": tax_func,
            "credit": 0,
            "description": f"عكس ضريبة مخرجات إشعار دائن #{doc_num}",
            **fx_kw(curr_code, rate, is_foreign, foreign_debit=tax_amt),
        })
    if total_func > 0:
        lines.append({
            "account": ar_acc,
            "debit": 0,
            "credit": total_func,
            "description": f"تخفيض حساب العميل إشعار دائن #{doc_num}",
            **fx_kw(curr_code, rate, is_foreign, foreign_credit=total_amt),
        })

    return LegacyAccountingAdapter.post_journal_entry(
        description=f"قيد ترحيل إشعار دائن #{doc_num}",
        date=getattr(command, "posting_date", timezone.localdate()),
        lines=lines,
        user=command.user,
        idempotency_key=f"JE:sale:CreditNote:{doc_num}:post",
        source_module="sale",
        source_model="CreditNote",
        source_id=getattr(command, "credit_note_id", 1),
        entry_type="automatic"
    )


def create_credit_note_reversal_posting(command) -> JournalEntry:
    from financial.services.legacy_adapter import LegacyAccountingAdapter
    from financial.services.role_registry import AccountRoleRegistry

    sales_ret_acc = AccountRoleRegistry.get_account_by_role("SALES_RETURNS_ACCOUNT")
    tax_acc = AccountRoleRegistry.get_account_by_role("OUTPUT_TAX_ACCOUNT")
    ar_acc = AccountRoleRegistry.get_account_by_role("AR_CONTROL_ACCOUNT")

    cn = command.original_credit_note
    doc_num = getattr(cn, "credit_note_number", "N/A")

    lines = []
    if cn.total_amount > 0:
        lines.append({"account": ar_acc, "debit": cn.total_amount, "credit": 0, "description": f"إعادة زيادة حساب العميل (عكس إشعار دائن #{doc_num})"})
    if cn.subtotal_amount > 0:
        lines.append({"account": sales_ret_acc, "debit": 0, "credit": cn.subtotal_amount, "description": f"عكس مسببات إشعار دائن #{doc_num}"})
    if cn.tax_amount > 0:
        lines.append({"account": tax_acc, "debit": 0, "credit": cn.tax_amount, "description": f"إعادة اثبات ضريبة المخرجات"})

    return LegacyAccountingAdapter.post_journal_entry(
        description=f"قيد عكس إشعار دائن #{cn.credit_note_number}",
        date=timezone.localdate(),
        lines=lines,
        user=getattr(command, "user", None),
        idempotency_key=f"JE:sale:CreditNoteReversal:{cn.credit_note_number}:reversal",
        source_module="sale",
        source_model="CreditNoteReversal",
        source_id=cn.id,
        entry_type="automatic"
    )


def create_revenue_recognition_entry(command) -> JournalEntry:
    from financial.services.legacy_adapter import LegacyAccountingAdapter
    from financial.services.role_registry import AccountRoleRegistry

    rev_acc = AccountRoleRegistry.get_account_by_role("SALES_REVENUE_ACCOUNT")
    def_rev_acc = AccountRoleRegistry.get_account_by_role("DEFERRED_REVENUE_ACCOUNT")

    lines = [
        {"account": def_rev_acc, "debit": command.functional_amount, "credit": 0, "description": f"الاعتراف بالإيراد المؤجل (حدث: {command.event})"},
        {"account": rev_acc, "debit": 0, "credit": command.functional_amount, "description": f"إثبات إيراد المبيعات المحقق (حدث: {command.event})"},
    ]

    return LegacyAccountingAdapter.post_journal_entry(
        description=f"قيد الاعتراف بالإيراد لجدول #{command.schedule.id}",
        date=getattr(command, "recognition_date", timezone.localdate()),
        lines=lines,
        user=command.user,
        idempotency_key=f"JE:financial:RevRecEntry:{command.schedule.id}:{command.event}",
        source_module="financial",
        source_model="RevenueRecognitionSchedule",
        source_id=command.schedule.id,
        entry_type="automatic"
    )


def create_revenue_reversal_entry(command) -> JournalEntry:
    from financial.services.legacy_adapter import LegacyAccountingAdapter
    from financial.services.role_registry import AccountRoleRegistry

    rev_acc = AccountRoleRegistry.get_account_by_role("SALES_REVENUE_ACCOUNT")
    def_rev_acc = AccountRoleRegistry.get_account_by_role("DEFERRED_REVENUE_ACCOUNT")

    lines = [
        {"account": rev_acc, "debit": command.reversal_amount, "credit": 0, "description": f"عكس إيراد مبيعات معترف به سابقا"},
        {"account": def_rev_acc, "debit": 0, "credit": command.reversal_amount, "description": f"إعادة قيد إيرادات مؤجلة"},
    ]

    return LegacyAccountingAdapter.post_journal_entry(
        description=f"قيد عكس الاعتراف بالإيراد لجدول #{command.schedule.id}",
        date=timezone.localdate(),
        lines=lines,
        user=getattr(command, "user", None),
        idempotency_key=f"JE:financial:RevRecReversal:{command.schedule.id}:reversal",
        source_module="financial",
        source_model="RevenueRecognitionReversal",
        source_id=command.schedule.id,
        entry_type="automatic"
    )