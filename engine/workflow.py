"""Reusable sequential workflow execution engine for FlowShield AI."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from config import WORKFLOW_STEPS
from database import DatabaseManager, new_id
from engine.failure_detector import WorkflowStepError

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class Workflow:
    """Represent a workflow and its processing status."""

    workflow_id: str
    process: str
    status: str = "Pending"
    order_id: str = ""
    failed_step: str | None = None
    recovery_status: str = "NONE"


@dataclass
class FailureInjection:
    """Controlled failure simulation configuration for testing and demos."""

    target_step: str | None = None
    error_code: str = "SERVICE_UNAVAILABLE"
    error_message: str = "Inventory service unavailable (HTTP 503)"
    fail_until_attempt: int = 1  # Fails when attempt_number <= fail_until_attempt (use 99 for permanent)
    warehouse: str = "PRIMARY"


@dataclass
class WorkflowRunResult:
    """Outcome of a single workflow execution pass."""

    workflow: Workflow
    succeeded: bool
    failed_step: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    completed_steps: list[str] = field(default_factory=list)
    total_duration_ms: float = 0.0


class WorkflowEngine:
    """Executes the 6-step order-processing workflow with step-level logging and fault injection."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def start_workflow(
        self,
        payload: dict[str, Any],
        *,
        process_name: str = "Order Processing",
        execution_mode: str = "SIMULATED",
        scenario_tag: str | None = None,
        is_eval: bool = False,
        injection: FailureInjection | None = None,
    ) -> tuple[WorkflowRunResult, bool]:
        """
        Create and execute a new workflow.
        Returns (WorkflowRunResult, is_duplicate_blocked).
        """
        order_id = str(payload.get("order_id") or new_id("ORD"))
        idempotency_key = str(payload.get("idempotency_key") or f"WF-KEY-{order_id}")

        existing = self.db.get_workflow_by_idempotency_key(idempotency_key)
        if existing:
            wf_dup = Workflow(
                workflow_id=existing["workflow_id"],
                process=existing["process_name"],
                status=existing["status"],
                order_id=existing["order_id"],
                failed_step=existing["failed_step"],
                recovery_status=existing["recovery_status"],
            )
            self.db.record_audit_event(
                workflow_id=existing["workflow_id"],
                event_type="DUPLICATE_ATTEMPT_BLOCKED",
                actor="WorkflowEngine",
                summary=f"Blocked duplicate workflow execution for idempotency key '{idempotency_key}'",
                details={"order_id": order_id, "idempotency_key": idempotency_key},
            )
            return (
                WorkflowRunResult(
                    workflow=wf_dup,
                    succeeded=False,
                    failed_step="receive_order",
                    error_code="DUPLICATE_EXECUTION",
                    error_message=f"Duplicate workflow execution blocked for idempotency_key '{idempotency_key}'",
                ),
                True,
            )

        workflow_id = new_id("WF")
        normalized_payload = dict(payload)
        normalized_payload["order_id"] = order_id
        normalized_payload["idempotency_key"] = idempotency_key

        self.db.create_workflow(
            workflow_id=workflow_id,
            process_name=process_name,
            order_id=order_id,
            idempotency_key=idempotency_key,
            status="RUNNING",
            payload=normalized_payload,
            execution_mode=execution_mode,
            scenario_tag=scenario_tag,
            is_eval=is_eval,
        )
        self.db.record_audit_event(
            workflow_id=workflow_id,
            event_type="WORKFLOW_STARTED",
            category="WORKFLOW",
            actor="WorkflowEngine",
            summary=f"Started '{process_name}' ({execution_mode}) for order {order_id}",
            details={"payload": normalized_payload, "scenario_tag": scenario_tag},
        )
        exec_id = self.db.record_workflow_execution(
            workflow_id=workflow_id,
            attempt_number=1,
            execution_mode=execution_mode,
            status="RUNNING",
            triggered_by=str(payload.get("triggered_by") or "WorkflowEngine"),
        )
        result = self.execute_steps(
            workflow_id=workflow_id,
            payload=normalized_payload,
            start_from_step=WORKFLOW_STEPS[0][1],
            attempt_number=1,
            injection=injection,
        )
        self.db.complete_workflow_execution(
            exec_id,
            status="SUCCESS" if result.succeeded else "FAILED",
            duration_ms=result.total_duration_ms,
            error_code=result.error_code,
            error_message=result.error_message,
        )
        return result, False

    def execute_steps(
        self,
        workflow_id: str,
        payload: dict[str, Any],
        *,
        start_from_step: str = "receive_order",
        attempt_number: int = 1,
        injection: FailureInjection | None = None,
        warehouse: str = "PRIMARY",
        bypass_primary_outage_via_fallback: bool = False,
    ) -> WorkflowRunResult:
        """Execute sequential steps from start_from_step; halt immediately on failure."""
        wf_row = self.db.get_workflow(workflow_id)
        if not wf_row:
            raise ValueError(f"Unknown workflow_id: {workflow_id}")

        step_names = [s[1] for s in WORKFLOW_STEPS]
        start_idx = step_names.index(start_from_step)
        completed_steps: list[str] = list(step_names[:start_idx])
        context: dict[str, Any] = dict(payload)
        context["warehouse"] = warehouse

        # Hydrate context with inventory price if already past check_inventory
        sku_clean = str(context.get("sku", "")).strip().upper()
        item = self.db.get_inventory_item(sku_clean) if sku_clean else None
        if item:
            context["unit_price"] = item["unit_price"]
            qty = context.get("quantity", 0)
            if isinstance(qty, int) and qty > 0:
                context["total_amount"] = round(item["unit_price"] * qty, 2)

        total_ms = float(wf_row.get("total_duration_ms", 0.0))

        for step_id, step_name, step_label in WORKFLOW_STEPS[start_idx:]:
            t0 = time.perf_counter()
            step_input = self._build_step_input(step_name, context)
            try:
                self._maybe_inject_failure(
                    step_name=step_name,
                    attempt_number=attempt_number,
                    injection=injection,
                    bypass_primary_outage_via_fallback=bypass_primary_outage_via_fallback,
                )
                step_output = self._run_single_step(step_name, workflow_id, context, warehouse=warehouse)
                duration_ms = (time.perf_counter() - t0) * 1000.0
                total_ms += duration_ms

                self.db.record_step(
                    workflow_id=workflow_id,
                    step_id=step_id,
                    step_name=step_name,
                    step_label=step_label,
                    status="SUCCESS",
                    input_data=step_input,
                    output_data=step_output,
                    error_message=None,
                    duration_ms=duration_ms,
                    attempt_number=attempt_number,
                )
                completed_steps.append(step_name)
            except WorkflowStepError as exc:
                duration_ms = (time.perf_counter() - t0) * 1000.0
                total_ms += duration_ms
                self.db.record_step(
                    workflow_id=workflow_id,
                    step_id=step_id,
                    step_name=step_name,
                    step_label=step_label,
                    status="FAILED",
                    input_data=step_input,
                    output_data={},
                    error_message=f"[{exc.error_code}] {exc.message}",
                    duration_ms=duration_ms,
                    attempt_number=attempt_number,
                )
                self.db.update_workflow(
                    workflow_id,
                    status="FAILED",
                    failed_step=step_name,
                    total_duration_ms=round(total_ms, 2),
                )
                self.db.record_audit_event(
                    workflow_id=workflow_id,
                    event_type="STEP_FAILED",
                    actor="WorkflowEngine",
                    summary=f"Step '{step_label}' failed (attempt {attempt_number}): {exc.message}",
                    details={"step_name": step_name, "error_code": exc.error_code, "attempt": attempt_number},
                )
                wf = Workflow(
                    workflow_id=workflow_id,
                    process=wf_row["process_name"],
                    status="FAILED",
                    order_id=wf_row["order_id"],
                    failed_step=step_name,
                    recovery_status=wf_row["recovery_status"],
                )
                return WorkflowRunResult(
                    workflow=wf,
                    succeeded=False,
                    failed_step=step_name,
                    error_code=exc.error_code,
                    error_message=exc.message,
                    completed_steps=completed_steps,
                    total_duration_ms=round(total_ms, 2),
                )

        # All steps succeeded
        final_status = "SUCCESS" if attempt_number == 1 and wf_row["recovery_status"] == "NONE" else wf_row["status"]
        self.db.update_workflow(
            workflow_id,
            status=final_status if final_status == "SUCCESS" else "RECOVERED_CANDIDATE",
            clear_failed_step=True,
            total_duration_ms=round(total_ms, 2),
        )
        if final_status == "SUCCESS":
            self.db.record_audit_event(
                workflow_id=workflow_id,
                event_type="WORKFLOW_SUCCEEDED",
                actor="WorkflowEngine",
                summary=f"All 6 steps completed cleanly for order {wf_row['order_id']}",
                details={"completed_steps": completed_steps, "total_duration_ms": round(total_ms, 2)},
            )
        wf = Workflow(
            workflow_id=workflow_id,
            process=wf_row["process_name"],
            status="SUCCESS" if final_status == "SUCCESS" else "RECOVERED_CANDIDATE",
            order_id=wf_row["order_id"],
            failed_step=None,
            recovery_status=wf_row["recovery_status"],
        )
        return WorkflowRunResult(
            workflow=wf,
            succeeded=True,
            completed_steps=completed_steps,
            total_duration_ms=round(total_ms, 2),
        )

    def _maybe_inject_failure(
        self,
        *,
        step_name: str,
        attempt_number: int,
        injection: FailureInjection | None,
        bypass_primary_outage_via_fallback: bool,
    ) -> None:
        if not injection or injection.target_step != step_name:
            return
        if bypass_primary_outage_via_fallback and injection.error_code in ("SERVICE_UNAVAILABLE", "API_TIMEOUT"):
            return
        if attempt_number <= injection.fail_until_attempt:
            raise WorkflowStepError(injection.error_code, injection.error_message)

    def _build_step_input(self, step_name: str, context: dict[str, Any]) -> dict[str, Any]:
        keys_by_step = {
            "receive_order": ("order_id", "customer_id", "sku", "quantity", "idempotency_key"),
            "check_inventory": ("sku", "quantity", "warehouse"),
            "verify_customer": ("customer_id", "customer_email", "shipping_address"),
            "reserve_inventory": ("order_id", "sku", "quantity", "warehouse"),
            "generate_invoice": ("order_id", "customer_id", "sku", "quantity", "total_amount"),
            "confirm_order": ("order_id", "customer_id", "customer_email", "shipping_address"),
        }
        return {k: context.get(k) for k in keys_by_step.get(step_name, ())}

    def _run_single_step(
        self,
        step_name: str,
        workflow_id: str,
        context: dict[str, Any],
        *,
        warehouse: str = "PRIMARY",
    ) -> dict[str, Any]:
        order_id = str(context.get("order_id", ""))
        customer_id = str(context.get("customer_id", ""))
        sku = str(context.get("sku", ""))
        quantity = context.get("quantity")
        customer_email = str(context.get("customer_email") or "")
        shipping_address = str(context.get("shipping_address") or "")
        idempotency_key = str(context.get("idempotency_key") or f"WF-KEY-{order_id}")

        if step_name == "receive_order":
            if not sku.strip():
                raise WorkflowStepError("MISSING_FIELD", "Missing required field: product SKU")
            if not customer_id.strip():
                raise WorkflowStepError("MISSING_FIELD", "Missing required field: customer_id")
            if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
                raise WorkflowStepError(
                    "INVALID_QUANTITY",
                    f"Invalid order quantity '{quantity}': quantity must be a positive integer",
                )
            if sku != sku.strip().upper():
                raise WorkflowStepError(
                    "INVALID_SKU_FORMAT",
                    f"SKU '{sku}' contains whitespace or lowercase formatting; expected normalized uppercase SKU",
                )
            self.db.upsert_order(
                order_id=order_id,
                workflow_id=workflow_id,
                customer_id=customer_id,
                sku=sku,
                quantity=quantity,
                shipping_address=shipping_address,
                status="RECEIVED",
                total_amount=0.0,
                idempotency_key=f"ORD-{idempotency_key}",
            )
            return {"order_id": order_id, "order_status": "RECEIVED", "sku": sku, "quantity": quantity}

        if step_name == "check_inventory":
            item = self.db.get_inventory_item(sku)
            if not item:
                raise WorkflowStepError("UNKNOWN_SKU", f"Product SKU '{sku}' does not exist in catalog")
            available = item["primary_stock"] if warehouse == "PRIMARY" else item["backup_stock"]
            total_available = item["primary_stock"] + item["backup_stock"]
            if available < quantity:
                if warehouse == "PRIMARY" and total_available >= quantity and item["backup_stock"] >= quantity:
                    raise WorkflowStepError(
                        "INVENTORY_SHORTAGE",
                        f"Primary warehouse stock low for {sku}: requested {quantity}, primary available {available}, backup available {item['backup_stock']}",
                    )
                raise WorkflowStepError(
                    "INVENTORY_SHORTAGE",
                    f"Insufficient inventory for {sku}: requested {quantity}, total available {total_available}",
                )
            total_amount = round(float(item["unit_price"]) * quantity, 2)
            context["unit_price"] = item["unit_price"]
            context["total_amount"] = total_amount
            return {
                "sku": sku,
                "warehouse": warehouse,
                "available_stock": available,
                "unit_price": item["unit_price"],
                "total_amount": total_amount,
            }

        if step_name == "verify_customer":
            if not customer_email.strip():
                raise WorkflowStepError("MISSING_CUSTOMER_EMAIL", "Missing required customer_email for order verification")
            if not shipping_address.strip():
                raise WorkflowStepError("MISSING_SHIPPING_ADDRESS", "Missing required shipping_address for order fulfillment")
            if customer_email != customer_email.strip().lower():
                raise WorkflowStepError(
                    "INVALID_EMAIL_FORMAT",
                    f"Customer email '{customer_email}' has unnormalized whitespace or uppercase characters",
                )
            if not EMAIL_REGEX.match(customer_email):
                raise WorkflowStepError(
                    "INVALID_EMAIL_FORMAT",
                    f"Customer email '{customer_email}' is malformed and failed RFC syntax check",
                )
            customer = self.db.get_customer(customer_id)
            if not customer:
                raise WorkflowStepError("UNKNOWN_CUSTOMER", f"Customer '{customer_id}' was not found in CRM directory")
            if customer["status"] != "ACTIVE" or not customer["verified"]:
                raise WorkflowStepError(
                    "ACCOUNT_SUSPENDED",
                    f"Customer '{customer_id}' account status is {customer['status']} and cannot place orders",
                )
            return {
                "customer_id": customer_id,
                "customer_email": customer_email,
                "tier": customer["tier"],
                "verified": True,
            }

        if step_name == "reserve_inventory":
            res_key = f"RES-{workflow_id}-{sku}"
            try:
                reservation, created_new = self.db.reserve_inventory_idempotent(
                    workflow_id=workflow_id,
                    sku=sku,
                    quantity=quantity,
                    idempotency_key=res_key,
                    warehouse=warehouse,
                )
            except RuntimeError as exc:
                raise WorkflowStepError("INVENTORY_SHORTAGE", str(exc)) from exc
            return {
                "reservation_id": reservation["reservation_id"],
                "warehouse": reservation["warehouse"],
                "quantity": reservation["quantity"],
                "idempotent_reused": not created_new,
            }

        if step_name == "generate_invoice":
            total_amount = float(context.get("total_amount", 0.0))
            if total_amount <= 0:
                item = self.db.get_inventory_item(sku)
                total_amount = round(float(item["unit_price"]) * quantity, 2) if item else 0.0
                context["total_amount"] = total_amount
            inv_key = f"INV-{workflow_id}"
            invoice, created_new = self.db.generate_invoice_idempotent(
                workflow_id=workflow_id,
                customer_id=customer_id,
                sku=sku,
                quantity=quantity,
                total_amount=total_amount,
                idempotency_key=inv_key,
            )
            return {
                "invoice_id": invoice["invoice_id"],
                "total_amount": invoice["total_amount"],
                "status": invoice["status"],
                "idempotent_reused": not created_new,
            }

        if step_name == "confirm_order":
            total_amount = float(context.get("total_amount", 0.0))
            self.db.upsert_order(
                order_id=order_id,
                workflow_id=workflow_id,
                customer_id=customer_id,
                sku=sku,
                quantity=quantity,
                shipping_address=shipping_address,
                status="CONFIRMED",
                total_amount=total_amount,
                idempotency_key=f"ORD-{idempotency_key}",
            )
            return {
                "order_id": order_id,
                "order_status": "CONFIRMED",
                "total_amount": total_amount,
            }

        raise WorkflowStepError("BUSINESS_RULE_VIOLATION", f"Unsupported workflow step: {step_name}")
