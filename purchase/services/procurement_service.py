"""
ProcurementService - خدمة المايسترو المركزية لإدارة دورة التوريد والمشتريات المحوكمة (FIN-PUR-001 - FIN-PUR-009)
تنسق بين أوامر الشراء والاستلام الفعلي GRN وفواتير الموردين والمطابقة الثلاثية والربط المحاسبي
"""

import logging
import uuid
from decimal import Decimal
from typing import Dict, Any, List, Optional
from django.db import transaction
from django.utils import timezone
from django.db.models import Sum
from django.core.exceptions import PermissionDenied, ValidationError

from purchase.models.procurement_models import (
    PurchaseOrder,
    PurchaseOrderItem,
    GoodsReceivedNote,
    GoodsReceivedNoteItem,
    SupplierBill,
    SupplierBillItem,
    BillLineMatching
)
from purchase.services.matching_service import ThreeWayMatchingService
from governance.services.movement_service import MovementService
from financial.services.ledger_core_service import LedgerCoreService
from financial.exceptions import FinancialCoreError
from core.services.sequence_service import SequenceService
from core.enums.document_types import DocumentType

from financial.services.role_registry import AccountRoleRegistry, AccountRoleNames

logger = logging.getLogger("purchase.procurement_service")


class ProcurementService:
    """
    الخدمة الحاكمة المركزية لإدارة عمليات المشتريات والتوريد (Procurement Master Orchestrator)
    """

    @classmethod
    def generate_po_number(cls, date=None, warehouse=None) -> str:
        return SequenceService.get_next_number(DocumentType.PURCHASE_ORDER, date=date, warehouse=warehouse)

    @classmethod
    def generate_grn_number(cls, date=None, warehouse=None) -> str:
        return SequenceService.get_next_number(DocumentType.GOODS_RECEIPT_NOTE, date=date, warehouse=warehouse)

    @classmethod
    def generate_bill_number(cls, date=None) -> str:
        return SequenceService.get_next_number(DocumentType.PURCHASE_INVOICE, date=date)

    @classmethod
    def create_purchase_order(
        cls,
        supplier,
        warehouse,
        order_date,
        items_data: List[Dict[str, Any]],
        user,
        currency=None,
        exchange_rate: Decimal = Decimal("1.000000"),
        discount: Decimal = Decimal("0.00"),
        discount_type: str = "fixed",
        vat_active: bool = False,
        vat_rate: Decimal = Decimal("14.00"),
        wht_active: bool = False,
        wht_rate: Decimal = Decimal("1.00"),
        adjustment_name: Optional[str] = None,
        adjustment_type: str = "add",
        adjustment_amount: Decimal = Decimal("0.00"),
        cost_center=None,
        work_order=None,
        payment_terms: Optional[str] = None,
        notes: Optional[str] = None,
        custom_fields: Optional[List[Any]] = None,
        delivery_due_date=None,
        cost_source_policy: str = "PO_PRICE"
    ) -> PurchaseOrder:
        """
        إنشاء أمر شراء جديد (مسودة) مع دعم كامل للمعايير المحاسبية المعتمدة
        """
        from financial.models import Currency

        # Resolve Currency instance
        currency_obj = None
        if isinstance(currency, Currency):
            currency_obj = currency
        elif isinstance(currency, int):
            currency_obj = Currency.objects.filter(pk=currency).first()
        elif isinstance(currency, str) and currency:
            currency_obj = Currency.objects.filter(code__iexact=currency).first()
            if not currency_obj:
                currency_obj, _ = Currency.objects.get_or_create(
                    code=currency.upper(),
                    defaults={"name": currency.upper(), "symbol": currency.upper(), "is_functional": (currency.upper() == "EGP")}
                )

        if not currency_obj:
            currency_obj = Currency.objects.filter(is_functional=True).first()
            if not currency_obj:
                currency_obj, _ = Currency.objects.get_or_create(
                    code="EGP",
                    defaults={"name": "جنيه مصري", "symbol": "ج.م", "is_functional": True}
                )

        with transaction.atomic():
            po_num = cls.generate_po_number(date=order_date, warehouse=warehouse)
            po = PurchaseOrder.objects.create(
                order_number=po_num,
                supplier=supplier,
                warehouse=warehouse,
                order_date=order_date,
                delivery_due_date=delivery_due_date,
                currency=currency_obj,
                exchange_rate=exchange_rate or Decimal("1.000000"),
                cost_source_policy=cost_source_policy,
                status="DRAFT",
                cost_center=cost_center,
                work_order=work_order,
                payment_terms=payment_terms,
                notes=notes,
                custom_fields=custom_fields or [],
                created_by=user
            )

            from utils.text_sanitizer import normalize_line_details
            from core.models import SystemSetting
            po.show_line_details = SystemSetting.get_bool("show_purchase_line_details", False)
            po.save(update_fields=["show_line_details"])

            subtotal_amt = Decimal("0.00")
            for item in items_data:
                product = item["product"]
                ordered_qty = Decimal(str(item["ordered_qty"]))
                unit_price = Decimal(str(item["unit_price"]))
                item_discount = Decimal(str(item.get("discount", "0.00")))
                line_total = ((ordered_qty * unit_price) - item_discount).quantize(Decimal("0.01"))
                line_details = normalize_line_details(item.get("details", ""))

                PurchaseOrderItem.objects.create(
                    purchase_order=po,
                    product=product,
                    variant=item.get("variant"),
                    unit=item.get("unit") or getattr(product, 'unit', None),
                    ordered_qty=ordered_qty,
                    unit_price=unit_price,
                    discount=item_discount,
                    total_price=line_total,
                    details=line_details,
                )
                subtotal_amt += line_total

            # الحسابات المالية الدقيقة
            po.subtotal = subtotal_amt
            po.discount = Decimal(str(discount or "0.00"))
            po.discount_type = discount_type or "fixed"

            # خصم المستند
            if po.discount_type == "percentage":
                doc_discount_amt = (subtotal_amt * (po.discount / Decimal("100.00"))).quantize(Decimal("0.01"))
            else:
                doc_discount_amt = po.discount

            net_commercial = max(Decimal("0.00"), subtotal_amt - doc_discount_amt)

            # ضريبة القيمة المضافة VAT
            po.tax_active = bool(vat_active)
            po.vat_active = bool(vat_active)
            po.vat_rate = Decimal(str(vat_rate or "14.00"))
            if po.vat_active:
                po.tax_amount = (net_commercial * (po.vat_rate / Decimal("100.00"))).quantize(Decimal("0.01"))
            else:
                po.tax_amount = Decimal("0.00")

            # ضريبة الخصم والإضافة WHT
            po.wht_active = bool(wht_active)
            po.wht_rate = Decimal(str(wht_rate or "1.00"))
            if po.wht_active:
                po.wht_amount = (net_commercial * (po.wht_rate / Decimal("100.00"))).quantize(Decimal("0.01"))
            else:
                po.wht_amount = Decimal("0.00")

            # التسويات الإضافية
            po.adjustment_name = adjustment_name
            po.adjustment_type = adjustment_type or "add"
            po.adjustment_amount = Decimal(str(adjustment_amount or "0.00"))
            adj_val = po.adjustment_amount if po.adjustment_type == "add" else -po.adjustment_amount

            # الإجمالي النهائي بالعملتين
            grand_total = (net_commercial + po.tax_amount - po.wht_amount + adj_val).quantize(Decimal("0.01"))
            po.total_amount = grand_total
            po.total_foreign = grand_total
            po.functional_amount = (grand_total * po.exchange_rate).quantize(Decimal("0.01"))

            po.save()

            logger.info(f"PurchaseOrder created: #{po_num} with total {grand_total} {currency_obj}.")
            return po

    @classmethod
    def approve_purchase_order(cls, po_id: int, user) -> PurchaseOrder:
        """
        اعتماد أمر الشراء للتجهيز والتوريد (Approved State Transition)
        """
        if not user.has_perm("purchase.approve_purchaseorder") and not user.has_perm("purchase.approve_purchase") and not user.is_superuser:
            raise PermissionDenied("ليس لديك صلاحية اعتماد أوامر الشراء.")

        with transaction.atomic():
            po = PurchaseOrder.objects.select_for_update().get(pk=po_id)
            if po.status not in ["DRAFT", "SUBMITTED"]:
                raise FinancialCoreError(f"Cannot approve PO in status {po.status}.")

            po.status = "APPROVED"
            po.approved_by = user
            po.save(update_fields=["status", "approved_by"])

            logger.info(f"PurchaseOrder #{po.order_number} approved by {user.username}.")
            return po

    @classmethod
    def receive_goods_grn(
        cls,
        po_id: int,
        delivery_note_ref: str,
        items_data: List[Dict[str, Any]],
        user
    ) -> GoodsReceivedNote:
        """
        تسجيل استلام مخزني فعلي (GRN) وتوليد حركات المخزون وقيد 11040/20150 GRNI
        """
        with transaction.atomic():
            po = PurchaseOrder.objects.select_for_update().get(pk=po_id)
            if po.status not in ["APPROVED", "PARTIALLY_RECEIVED"]:
                raise FinancialCoreError("Cannot issue GRN for unapproved purchase order.")

            grn_num = cls.generate_grn_number(date=timezone.localdate(), warehouse=po.warehouse)
            grn = GoodsReceivedNote.objects.create(
                grn_number=grn_num,
                purchase_order=po,
                supplier=po.supplier,
                warehouse=po.warehouse,
                supplier_delivery_note_ref=delivery_note_ref,
                status="RECEIVED"
            )

            total_grn_cost = Decimal("0.00")
            total_grn_foreign = Decimal("0.00")
            grn_mv_ids = []
            from financial.services.accounting_integration_service import AccountingIntegrationService
            po_curr, po_rate, po_is_foreign = AccountingIntegrationService._get_document_currency_context(po)
            fx_kw = AccountingIntegrationService._fx_line_kwargs

            for item in items_data:
                po_item = PurchaseOrderItem.objects.select_for_update().get(pk=item["po_item_id"])
                received_qty = Decimal(str(item["received_qty"]))

                if received_qty <= Decimal("0.0000"):
                    continue

                line_cost_foreign = (received_qty * po_item.unit_price).quantize(Decimal("0.01"))
                line_cost = (line_cost_foreign * po_rate).quantize(Decimal("0.01"))
                unit_cost_func = (Decimal(str(po_item.unit_price)) * po_rate).quantize(Decimal("0.0001"))

                grn_item = GoodsReceivedNoteItem.objects.create(
                    grn=grn,
                    po_item=po_item,
                    product=po_item.product,
                    received_qty=received_qty,
                    unit_price=po_item.unit_price,
                    total_cost=line_cost_foreign
                )

                # تحديث كميات أمر الشراء
                po_item.received_qty += received_qty
                po_item.save(update_fields=["received_qty"])

                # 1. إمرر حركة المخزون للخدمة الموحدة MovementService (قيد المخزون/GRNI يُنشأ بالأسفل)
                movement_service = MovementService()
                stk_movement = movement_service.process_movement(
                    product_id=po_item.product.id,
                    quantity_change=received_qty,
                    movement_type="in",
                    source_reference=f"GRN-{grn.id}",
                    idempotency_key=f"GRN-STK-{grn.id}-{po_item.product.id}",
                    user=user,
                    unit_cost=unit_cost_func,
                    warehouse_id=po.warehouse.id,
                    skip_accounting=True,
                )
                grn_mv_ids.append(stk_movement.id)

                total_grn_cost += line_cost
                total_grn_foreign += line_cost_foreign

            # تحديث حالة أمر الشراء
            total_ordered = po.items.aggregate(sum_ord=Sum("ordered_qty"))["sum_ord"] or Decimal("0.0000")
            total_received = po.items.aggregate(sum_rec=Sum("received_qty"))["sum_rec"] or Decimal("0.0000")

            if total_received >= total_ordered:
                po.status = "FULLY_RECEIVED"
            else:
                po.status = "PARTIALLY_RECEIVED"
            po.save(update_fields=["status"])

            # 2. إنشاء قيد الاستلام المحاسبي: Dr. Inventory / Cr. GRNI
            inv_acc = AccountRoleRegistry.get_account_code("INVENTORY_CONTROL_ACCOUNT")
            grni_acc = AccountRoleRegistry.get_account_code("GRNI_CLEARING_ACCOUNT")
            lines_data = [
                {"account_code": inv_acc, "debit": total_grn_cost, "credit": Decimal("0.00"), "description": f"GRN Inventory Asset Receipt #{grn_num}", **fx_kw(po_curr, po_rate, po_is_foreign, foreign_debit=total_grn_foreign)},
                {"account_code": grni_acc, "debit": Decimal("0.00"), "credit": total_grn_cost, "description": f"GRNI Account Credit #{grn_num}", **fx_kw(po_curr, po_rate, po_is_foreign, foreign_credit=total_grn_foreign)}
            ]

            draft_entry = LedgerCoreService.create_draft_entry(
                date=timezone.localdate(),
                description=f"GRN Receipt Entry #{grn_num}",
                reference=f"GRN-{grn.id}",
                entry_type="GENERAL",
                created_by=user,
                lines_data=lines_data
            )
            journal_entry = LedgerCoreService.post_entry(draft_entry.id, user=user)
            grn.journal_entry = journal_entry
            grn.save(update_fields=["journal_entry"])
            if grn_mv_ids and journal_entry:
                from product.models import StockMovement
                StockMovement.objects.filter(id__in=grn_mv_ids).update(journal_entry=journal_entry)

            logger.info(f"GRN #{grn_num} processed successfully. Stock updated & GL Entry #{journal_entry.id} posted.")
            return grn

    @classmethod
    def create_supplier_bill(
        cls,
        supplier,
        supplier_bill_number: str,
        bill_date,
        due_date,
        items_data: List[Dict[str, Any]],
        user,
        bill_type: str = "INVENTORY_INVOICE",
        currency: str = "EGP",
        exchange_rate: Decimal = Decimal("1.0000")
    ) -> SupplierBill:
        """
        إنشاء وتأكيد فاتورة المورد وإجراء المطابقة الثلاثية Line-Level 3-Way Matching وقيد AP/GRNI/PPV
        """
        with transaction.atomic():
            bill_num = cls.generate_bill_number(date=bill_date)
            bill = SupplierBill.objects.create(
                bill_number=bill_num,
                supplier=supplier,
                supplier_bill_number=supplier_bill_number,
                bill_type=bill_type,
                bill_date=bill_date,
                due_date=due_date,
                currency=currency,
                exchange_rate=exchange_rate,
                total_amount=Decimal("0.00"),
                functional_amount=Decimal("0.00"),
                status="POSTED",
                created_by=user
            )

            total_bill_amount = Decimal("0.00")
            total_grni_clearance = Decimal("0.00")
            total_ppv_variance = Decimal("0.00")

            for item in items_data:
                grn_item = GoodsReceivedNoteItem.objects.select_for_update().get(pk=item["grn_item_id"])
                billed_qty = Decimal(str(item["billed_qty"]))
                unit_price = Decimal(str(item["unit_price"]))
                line_total = (billed_qty * unit_price).quantize(Decimal("0.01"))

                item_details = ""
                if item.get("details"):
                    item_details = normalize_line_details(item.get("details"))
                elif grn_item.po_item and grn_item.po_item.details:
                    item_details = grn_item.po_item.details

                bill_item = SupplierBillItem.objects.create(
                    bill=bill,
                    grn_item=grn_item,
                    po_item=grn_item.po_item,
                    product=grn_item.product,
                    billed_qty=billed_qty,
                    unit_price=unit_price,
                    total_amount=line_total,
                    details=item_details,
                )

                # إجراء المطابقة الثلاثية الخطية (Line-Level 3-Way Matching)
                matching = ThreeWayMatchingService.match_bill_line_item(
                    bill_item=bill_item,
                    grn_item=grn_item,
                    matched_qty=billed_qty,
                    bill_unit_price=unit_price
                )

                grni_clearance_line = (billed_qty * matching.po_unit_price).quantize(Decimal("0.01"))
                total_grni_clearance += grni_clearance_line
                total_ppv_variance += matching.price_variance
                total_bill_amount += line_total

            bill.total_amount = total_bill_amount
            bill.functional_amount = (total_bill_amount * exchange_rate).quantize(Decimal("0.01"))
            bill.save(update_fields=["total_amount", "functional_amount"])

            # إنشاء القيد المحاسبي للفاتورة بالعملة الوظيفية: Dr. GRNI (بسعر صرف GRN) / Dr/Cr. PPV / Dr/Cr. FX / Cr. AP
            from financial.services.accounting_integration_service import AccountingIntegrationService
            bill_curr, bill_rate, bill_is_foreign = AccountingIntegrationService._get_document_currency_context(bill)
            fx_kw = AccountingIntegrationService._fx_line_kwargs

            total_grni_func = Decimal("0.00")
            for b_item in bill.items.select_related("grn_item__grn", "grn_item__grn__purchase_order", "po_item").all():
                grn_doc = b_item.grn_item.grn if b_item.grn_item else None
                grn_rate = bill_rate
                if grn_doc is not None:
                    _, resolved_grn_rate, _ = AccountingIntegrationService._get_document_currency_context(grn_doc)
                    if resolved_grn_rate != Decimal("1.000000") or not bill_is_foreign:
                        grn_rate = resolved_grn_rate
                    elif getattr(grn_doc, "purchase_order", None) is not None:
                        _, po_rate, _ = AccountingIntegrationService._get_document_currency_context(grn_doc.purchase_order)
                        grn_rate = po_rate
                po_price = b_item.po_item.unit_price if b_item.po_item else b_item.unit_price
                grni_line_foreign = (Decimal(str(b_item.billed_qty)) * Decimal(str(po_price))).quantize(Decimal("0.01"))
                total_grni_func += (grni_line_foreign * grn_rate).quantize(Decimal("0.01"))

            ap_func = bill.functional_amount
            ppv_func = (total_ppv_variance * bill_rate).quantize(Decimal("0.01"))
            fx_diff = (ap_func - total_grni_func - ppv_func).quantize(Decimal("0.01"))

            grni_acc = AccountRoleRegistry.get_account_code("GRNI_CLEARING_ACCOUNT")
            default_ap = AccountRoleRegistry.get_account_code("AP_CONTROL_ACCOUNT")
            ap_acc_code = supplier.financial_account.code if (hasattr(supplier, 'financial_account') and supplier.financial_account) else default_ap
            lines_data = [
                {
                    "account_code": grni_acc,
                    "debit": total_grni_func,
                    "credit": Decimal("0.00"),
                    "description": f"GRNI Clearance for Bill #{supplier_bill_number}",
                    **fx_kw(bill_curr, bill_rate, bill_is_foreign, foreign_debit=total_grni_clearance),
                },
                {
                    "account_code": ap_acc_code,
                    "debit": Decimal("0.00"),
                    "credit": ap_func,
                    "description": f"AP Payable to {supplier.name}",
                    **fx_kw(bill_curr, bill_rate, bill_is_foreign, foreign_credit=total_bill_amount),
                }
            ]

            if ppv_func > Decimal("0.00"):
                lines_data.append({
                    "account_code": "50120_PPV",
                    "debit": ppv_func,
                    "credit": Decimal("0.00"),
                    "description": "PPV Unfavorable Variance Expense",
                    **fx_kw(bill_curr, bill_rate, bill_is_foreign, foreign_debit=total_ppv_variance),
                })
            elif ppv_func < Decimal("0.00"):
                lines_data.append({
                    "account_code": "50120_PPV",
                    "debit": Decimal("0.00"),
                    "credit": abs(ppv_func),
                    "description": "PPV Favorable Variance Credit",
                    **fx_kw(bill_curr, bill_rate, bill_is_foreign, foreign_credit=abs(total_ppv_variance)),
                })

            if fx_diff > Decimal("0.00"):
                from financial.services.role_registry import AccountRoleNames
                fx_loss_acc = AccountRoleRegistry.get_account_by_role(AccountRoleNames.FX_REALIZED_LOSS)
                loss_code = fx_loss_acc.code if fx_loss_acc else "54300"
                lines_data.append({
                    "account_code": loss_code,
                    "debit": fx_diff,
                    "credit": Decimal("0.00"),
                    "description": f"Realized FX Loss on GRNI Settlement #{supplier_bill_number}",
                })
            elif fx_diff < Decimal("0.00"):
                from financial.services.role_registry import AccountRoleNames
                fx_gain_acc = AccountRoleRegistry.get_account_by_role(AccountRoleNames.FX_REALIZED_GAIN)
                gain_code = fx_gain_acc.code if fx_gain_acc else "43100"
                lines_data.append({
                    "account_code": gain_code,
                    "debit": Decimal("0.00"),
                    "credit": abs(fx_diff),
                    "description": f"Realized FX Gain on GRNI Settlement #{supplier_bill_number}",
                })

            draft_entry = LedgerCoreService.create_draft_entry(
                date=bill_date,
                description=f"Supplier Bill Entry #{bill_num} (Ref: {supplier_bill_number})",
                reference=f"BILL-{bill.id}",
                entry_type="GENERAL",
                created_by=user,
                lines_data=lines_data
            )
            journal_entry = LedgerCoreService.post_entry(draft_entry.id, user=user)
            bill.journal_entry = journal_entry
            bill.save(update_fields=["journal_entry"])

            logger.info(f"SupplierBill #{bill_num} created & posted. Total AP={total_bill_amount}, PPV={total_ppv_variance}.")
            return bill

    @classmethod
    def process_pre_invoice_grn_return(
        cls,
        grn_item_id: int,
        return_qty: Decimal,
        user
    ) -> Dict[str, Any]:
        """
        معالجة مرتجع المشتريات قبل الفاتورة (Pre-Invoice GRN Return)
        قيد المحاسبة: Dr. 20150 GRNI / Cr. 11040 Inventory Asset
        """
        with transaction.atomic():
            grn_item = GoodsReceivedNoteItem.objects.select_for_update().get(pk=grn_item_id)
            if return_qty <= Decimal("0.0000") or return_qty > grn_item.received_qty:
                raise FinancialCoreError("Invalid return quantity.")

            from financial.services.accounting_integration_service import AccountingIntegrationService
            grn_doc = grn_item.grn if getattr(grn_item.grn, "currency", None) else (grn_item.grn.purchase_order or grn_item.grn)
            grn_curr, grn_rate, grn_is_foreign = AccountingIntegrationService._get_document_currency_context(grn_doc)
            if getattr(grn_item.grn, "exchange_rate", None) and Decimal(str(grn_item.grn.exchange_rate)) > Decimal("0") and grn_is_foreign:
                grn_rate = Decimal(str(grn_item.grn.exchange_rate)).quantize(Decimal("0.000001"))
            fx_kw = AccountingIntegrationService._fx_line_kwargs

            return_value_foreign = (return_qty * grn_item.unit_price).quantize(Decimal("0.01"))
            return_value = (return_value_foreign * grn_rate).quantize(Decimal("0.01"))
            unit_cost_func = (Decimal(str(grn_item.unit_price)) * grn_rate).quantize(Decimal("0.0001"))

            # خصم الكمية المستلمة
            grn_item.received_qty -= return_qty
            grn_item.save(update_fields=["received_qty"])

            # سحب الحركة من أستاذ المخزون عبر MovementService (قيد GRNI/Inventory يُنشأ بالأسفل)
            movement_service = MovementService()
            stk_movement = movement_service.process_movement(
                product_id=grn_item.product.id,
                quantity_change=-return_qty,
                movement_type="out",
                source_reference=f"GRN-RET-{grn_item.grn.id}",
                idempotency_key=f"GRN-RET-STK-{grn_item.id}-{return_qty}",
                user=user,
                unit_cost=unit_cost_func,
                warehouse_id=grn_item.grn.warehouse.id,
                skip_accounting=True,
            )

            # قيد المحاسبة: Dr. GRNI / Cr. Inventory Asset
            grni_acc = AccountRoleRegistry.get_account_code("GRNI_CLEARING_ACCOUNT")
            inv_acc = AccountRoleRegistry.get_account_code("INVENTORY_CONTROL_ACCOUNT")
            lines_data = [
                {"account_code": grni_acc, "debit": return_value, "credit": Decimal("0.00"), "description": "Pre-Invoice Return GRNI Debit", **fx_kw(grn_curr, grn_rate, grn_is_foreign, foreign_debit=return_value_foreign)},
                {"account_code": inv_acc, "debit": Decimal("0.00"), "credit": return_value, "description": "Pre-Invoice Return Inventory Credit", **fx_kw(grn_curr, grn_rate, grn_is_foreign, foreign_credit=return_value_foreign)}
            ]

            draft_entry = LedgerCoreService.create_draft_entry(
                date=timezone.localdate(),
                description=f"GRN Return Entry #{grn_item.grn.grn_number}",
                reference=f"GRN-RET-{grn_item.id}",
                entry_type="GENERAL",
                created_by=user,
                lines_data=lines_data
            )
            journal_entry = LedgerCoreService.post_entry(draft_entry.id, user=user)
            if stk_movement and journal_entry:
                stk_movement.journal_entry = journal_entry
                stk_movement.save(update_fields=["journal_entry"])

            logger.info(f"Pre-Invoice GRN Return processed for GRNItem #{grn_item.id}: Qty={return_qty}, Value={return_value} EGP.")

            return {
                "grn_item_id": grn_item.id,
                "return_qty": return_qty,
                "return_value": return_value,
                "journal_entry_id": journal_entry.id
            }
