"""Staff-facing case management and human review API endpoints (Stage 5)."""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from backend.app.auth.dependencies import AuthenticatedUser, require_staff
from backend.app.db import get_db
from backend.app.services.staff import (
    StaffConflictError,
    StaffNotFoundError,
    StaffValidationError,
    approve_recovery_action,
    create_manual_override,
    list_staff_cases,
    load_complaint_photo_bytes,
    reject_recovery_action,
    review_failed_action,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/staff", tags=["staff"])


class StaffCustomerSummary(BaseModel):
    id: int
    name: str
    email: str


class StaffOrderSummary(BaseModel):
    id: int
    status: str
    ordered_at: datetime
    promised_date: date
    delivered_at: datetime | None


class StaffItemSummary(BaseModel):
    id: int
    product_id: int
    product_name: str | None
    product_stock: int | None
    quantity: int
    unit_price: str | None


class StaffRecoveryActionSummary(BaseModel):
    id: int
    action_type: str
    policy_rule_id: int | None
    amount: str | None
    reason: str
    status: str
    reviewed_by: int | None
    created_at: datetime


class StaffCaseItem(BaseModel):
    id: int
    status: str
    complaint_type: str | None
    sentiment: str | None
    urgency: str | None
    message: str
    has_photo: bool
    created_at: datetime
    customer: StaffCustomerSummary
    order: StaffOrderSummary
    item: StaffItemSummary | None
    recovery_actions: list[StaffRecoveryActionSummary]


class StaffCaseListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[StaffCaseItem]


class ActionDecisionRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)
    acknowledged_failed_payment_ids: list[int] | None = None


class FailedActionReviewRequest(BaseModel):
    decision: str
    reason: str = Field(..., min_length=1, max_length=1000)


class FailedActionReviewResponse(BaseModel):
    complaint_id: int
    complaint_status: str
    action_id: int
    action_type: str
    action_status: str
    decision: str
    reviewed_by: int
    reason: str
    reviewed_at: datetime


class OverrideRequest(BaseModel):
    action_type: str
    amount: Decimal | None = None
    reason: str = Field(..., min_length=1, max_length=1000)


class ApproveActionResponse(BaseModel):
    complaint_id: int
    complaint_status: str
    action_id: int
    action_type: str
    action_status: str
    reviewed_by: int
    executed: bool
    execution_message: str
    refund_id: int | None = None
    product_id: int | None = None
    quantity_deducted: int | None = None
    remaining_stock: int | None = None


class RejectActionResponse(BaseModel):
    complaint_id: int
    complaint_status: str
    action_id: int
    action_type: str
    action_status: str
    reviewed_by: int
    executed: bool
    reason: str


class OverrideResponse(BaseModel):
    complaint_id: int
    complaint_status: str
    action_id: int
    action_type: str
    policy_rule_id: int | None
    amount: str | None
    reason: str
    status: str
    reviewed_by: int
    executed: bool
    created_at: datetime


@router.get("/cases", response_model=StaffCaseListResponse)
def get_cases(
    status_filter: str | None = Query(default=None, alias="status"),
    complaint_type: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _staff: AuthenticatedUser = Depends(require_staff),
    conn: psycopg.Connection = Depends(get_db),
) -> dict:
    try:
        return list_staff_cases(
            conn,
            status_filter=status_filter,
            complaint_type_filter=complaint_type,
            limit=limit,
            offset=offset,
        )
    except StaffValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


@router.get("/cases/{complaint_id}/photo")
def get_case_photo(
    complaint_id: int,
    _staff: AuthenticatedUser = Depends(require_staff),
    conn: psycopg.Connection = Depends(get_db),
) -> Response:
    try:
        data, media_type = load_complaint_photo_bytes(conn, complaint_id=complaint_id)
    except StaffNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return Response(
        content=data,
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post(
    "/cases/{complaint_id}/actions/{action_id}/approve",
    response_model=ApproveActionResponse,
)
def approve_action(
    complaint_id: int,
    action_id: int,
    body: ActionDecisionRequest,
    staff: AuthenticatedUser = Depends(require_staff),
    conn: psycopg.Connection = Depends(get_db),
) -> dict:
    try:
        result = approve_recovery_action(
            conn,
            complaint_id=complaint_id,
            action_id=action_id,
            staff_id=staff.id,
            staff_email=staff.email,
            reason=body.reason,
            acknowledged_failed_payment_ids=body.acknowledged_failed_payment_ids,
        )
        conn.commit()
        return result
    except StaffValidationError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except StaffNotFoundError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except StaffConflictError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except psycopg.Error as exc:
        conn.rollback()
        logger.warning(
            "Staff action approval failed (error_type=%s, sqlstate=%s)",
            type(exc).__name__,
            exc.sqlstate,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not approve recovery action.",
        ) from exc
    except Exception:
        conn.rollback()
        raise


@router.post(
    "/cases/{complaint_id}/actions/{action_id}/reject",
    response_model=RejectActionResponse,
)
def reject_action(
    complaint_id: int,
    action_id: int,
    body: ActionDecisionRequest,
    staff: AuthenticatedUser = Depends(require_staff),
    conn: psycopg.Connection = Depends(get_db),
) -> dict:
    try:
        result = reject_recovery_action(
            conn,
            complaint_id=complaint_id,
            action_id=action_id,
            staff_id=staff.id,
            staff_email=staff.email,
            reason=body.reason,
        )
        conn.commit()
        return result
    except StaffValidationError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except StaffNotFoundError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except StaffConflictError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except psycopg.Error as exc:
        conn.rollback()
        logger.warning(
            "Staff action rejection failed (error_type=%s, sqlstate=%s)",
            type(exc).__name__,
            exc.sqlstate,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not reject recovery action.",
        ) from exc
    except Exception:
        conn.rollback()
        raise


@router.post(
    "/cases/{complaint_id}/override",
    response_model=OverrideResponse,
    status_code=status.HTTP_201_CREATED,
)
def override_case(
    complaint_id: int,
    body: OverrideRequest,
    staff: AuthenticatedUser = Depends(require_staff),
    conn: psycopg.Connection = Depends(get_db),
) -> dict:
    try:
        result = create_manual_override(
            conn,
            complaint_id=complaint_id,
            action_type=body.action_type,
            amount=body.amount,
            reason=body.reason,
            staff_id=staff.id,
            staff_email=staff.email,
        )
        conn.commit()
        return result
    except StaffValidationError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except StaffNotFoundError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except StaffConflictError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except psycopg.Error as exc:
        conn.rollback()
        logger.warning(
            "Staff override failed (error_type=%s, sqlstate=%s)",
            type(exc).__name__,
            exc.sqlstate,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not create manual override.",
        ) from exc
    except Exception:
        conn.rollback()
        raise


@router.post(
    "/cases/{complaint_id}/actions/{action_id}/review",
    response_model=FailedActionReviewResponse,
)
def review_action(
    complaint_id: int,
    action_id: int,
    body: FailedActionReviewRequest,
    staff: AuthenticatedUser = Depends(require_staff),
    conn: psycopg.Connection = Depends(get_db),
) -> dict:
    try:
        result = review_failed_action(
            conn,
            complaint_id=complaint_id,
            action_id=action_id,
            staff_id=staff.id,
            staff_email=staff.email,
            decision=body.decision,
            reason=body.reason,
        )
        conn.commit()
        return result
    except StaffValidationError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except StaffNotFoundError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except StaffConflictError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except psycopg.Error as exc:
        conn.rollback()
        logger.warning(
            "Staff failed-action review failed (error_type=%s, sqlstate=%s)",
            type(exc).__name__,
            exc.sqlstate,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not review failed recovery action.",
        ) from exc
    except Exception:
        conn.rollback()
        raise
