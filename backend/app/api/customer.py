"""Customer-facing API endpoints (Stage 2: exact 3-endpoint contract)."""

from __future__ import annotations

import logging
from datetime import date, datetime

import anyio
import psycopg
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict, Field

from backend.app.ai.classifier import classify_complaint
from backend.app.ai.reply_writer import write_reply
from backend.app.ai.workflow import (
    ClassifierFn,
    DbFactory,
    ReplyWriterFn,
    run_recovery_workflow,
)
from backend.app.auth.dependencies import AuthenticatedUser, require_customer
from backend.app.db import get_db, get_db_factory
from backend.app.services.complaints import (
    ConflictServiceError,
    OwnershipError,
    ValidationServiceError,
    confirm_complaint_resolution,
    list_customer_complaints,
    list_customer_orders,
    verify_customer_order_and_item,
)
from backend.app.services.uploads import (
    StoredPhoto,
    UploadValidationError,
    read_upload_limited,
    remove_stored_photo,
    store_validated_image,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/customer", tags=["customer"])


class OrderItemResponse(BaseModel):
    id: int
    product_id: int
    product_name: str | None
    quantity: int
    unit_price: str | None


class OrderResponse(BaseModel):
    id: int
    status: str
    ordered_at: datetime
    promised_date: date
    delivered_at: datetime | None
    items: list[OrderItemResponse]


class ComplaintResponse(BaseModel):
    id: int
    order_id: int
    order_item_id: int | None
    message: str
    has_photo: bool
    complaint_type: str | None
    sentiment: str | None
    urgency: str | None
    status: str
    created_at: datetime
    reply: str | None = None
    reply_source: str | None = None


def get_classifier() -> ClassifierFn:
    """FastAPI dependency returning the complaint classifier (override in tests)."""
    return classify_complaint


def get_reply_writer() -> ReplyWriterFn:
    """FastAPI dependency returning the reply writer (override in tests)."""
    return write_reply


class ComplaintConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str
    rating: int | None = Field(default=None, ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)


class ComplaintConfirmationResponse(BaseModel):
    complaint_id: int
    status: str
    outcome: str
    message: str
    feedback_id: int
    confirmed_at: datetime


@router.get("/orders", response_model=list[OrderResponse])
def get_orders(
    user: AuthenticatedUser = Depends(require_customer),
    conn: psycopg.Connection = Depends(get_db),
) -> list[dict]:
    return list_customer_orders(conn, user.id)


@router.get("/complaints", response_model=list[ComplaintResponse])
def get_complaints(
    user: AuthenticatedUser = Depends(require_customer),
    conn: psycopg.Connection = Depends(get_db),
) -> list[dict]:
    return list_customer_complaints(conn, user.id)


@router.post(
    "/complaints",
    response_model=ComplaintResponse,
    status_code=status.HTTP_201_CREATED,
)
async def submit_complaint(
    request: Request,
    order_id: int = Form(..., gt=0),
    message: str = Form(..., min_length=1, max_length=2000),
    order_item_id: int | None = Form(default=None, gt=0),
    photo: UploadFile | None = File(default=None),
    user: AuthenticatedUser = Depends(require_customer),
    conn_factory: DbFactory = Depends(get_db_factory),
    classifier: ClassifierFn = Depends(get_classifier),
    reply_writer: ReplyWriterFn = Depends(get_reply_writer),
) -> dict:
    # Reject attempts to supply/override customer identity or complaint classification
    form = await request.form()
    if "customer_id" in form:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="customer_id cannot be supplied by the client.",
        )
    if "complaint_type" in form:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="complaint_type cannot be supplied by the client.",
        )

    cleaned_message = message.strip()
    if not cleaned_message:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Complaint message must not be empty.",
        )

    # Pre-check order & item ownership in a short connection closed BEFORE I/O & Ollama
    try:
        with conn_factory() as pre_conn:
            verify_customer_order_and_item(
                pre_conn,
                customer_id=user.id,
                order_id=order_id,
                order_item_id=order_item_id,
            )
            pre_conn.rollback()
    except OwnershipError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    stored_photo: StoredPhoto | None = None
    if photo is not None:
        try:
            raw_bytes = await read_upload_limited(photo)
            stored_photo = store_validated_image(
                raw_bytes,
                declared_content_type=photo.content_type,
            )
        except UploadValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        finally:
            await photo.close()

    try:
        evaluated = await anyio.to_thread.run_sync(
            lambda: run_recovery_workflow(
                customer_id=user.id,
                order_id=order_id,
                order_item_id=order_item_id,
                message=cleaned_message,
                photo_path=stored_photo.relative_path if stored_photo is not None else None,
                has_photo=stored_photo is not None,
                conn_factory=conn_factory,
                classifier_fn=classifier,
                reply_writer_fn=reply_writer,
            )
        )
    except (ValidationServiceError, OwnershipError) as exc:
        remove_stored_photo(stored_photo.absolute_path if stored_photo is not None else None)
        code = (
            status.HTTP_404_NOT_FOUND
            if isinstance(exc, OwnershipError)
            else status.HTTP_422_UNPROCESSABLE_CONTENT
        )
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    except psycopg.Error as exc:
        remove_stored_photo(stored_photo.absolute_path if stored_photo is not None else None)
        logger.warning(
            "Complaint submission failed (error_type=%s, sqlstate=%s)",
            type(exc).__name__,
            exc.sqlstate,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not save complaint.",
        ) from exc
    except Exception:
        remove_stored_photo(stored_photo.absolute_path if stored_photo is not None else None)
        raise

    return evaluated


@router.post(
    "/complaints/{complaint_id}/confirmation",
    response_model=ComplaintConfirmationResponse,
)
def confirm_complaint(
    complaint_id: int,
    body: ComplaintConfirmationRequest,
    user: AuthenticatedUser = Depends(require_customer),
    conn: psycopg.Connection = Depends(get_db),
) -> dict:
    try:
        result = confirm_complaint_resolution(
            conn,
            customer_id=user.id,
            complaint_id=complaint_id,
            outcome=body.outcome,
            rating=body.rating,
            comment=body.comment,
        )
        conn.commit()
        return result
    except ValidationServiceError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except OwnershipError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ConflictServiceError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except psycopg.Error as exc:
        conn.rollback()
        logger.warning(
            "Complaint confirmation failed (error_type=%s, sqlstate=%s)",
            type(exc).__name__,
            exc.sqlstate,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not save confirmation.",
        ) from exc
    except Exception:
        conn.rollback()
        raise
