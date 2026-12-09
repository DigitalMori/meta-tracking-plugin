"""HTTP adapter of the Meta Tracking plugin, mounted under /api/v1/plugins/meta_tracking."""

import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.permissions import require_permission
from app.core.rate_limit import InMemoryRateLimiter, get_client_ip
from app.core.utils import utc_now
from app.db.session import get_db
from app.repositories.settings import SettingsRepository
from app.routes.web_common import get_optional_storefront_user
from app.schemas.user import UserInternal
from app.plugins.meta_tracking import runtime
from app.plugins.meta_tracking.capi_client import ConversionsApiClient, ConversionsApiError
from app.plugins.meta_tracking.config import MetaTrackingConfig
from app.plugins.meta_tracking.core_adapter import CONSENT_COOKIE, marketing_consent_given, public_base_url
from app.plugins.meta_tracking.events import build_test_event
from app.plugins.meta_tracking.repository import EventOutboxRepository, VisitorRepository

MANAGE_PERMISSION = "meta_tracking:manage"
_FBP = re.compile(r"^fb\.[0-9]\.[0-9]{10,13}\.[0-9]{1,30}$")
_FBC = re.compile(r"^fb\.[0-9]\.[0-9]{10,13}\.[A-Za-z0-9_-]{1,200}$")

# The storefront script saves the browser ids once per visit: this only stops scripted floods of writes.
visitor_limiter = InMemoryRateLimiter(requests_limit=60, window_seconds=60, name="meta_tracking_visitor")

router = APIRouter(prefix="/meta_tracking", tags=["Plugin: Meta Tracking"])


def get_tracking_config(db: Session = Depends(get_db)) -> MetaTrackingConfig:
    store = SettingsRepository(db).get_settings(1)
    return MetaTrackingConfig.from_settings(getattr(store, "extra_settings", None) or {})


def get_capi_client(config: MetaTrackingConfig = Depends(get_tracking_config)) -> ConversionsApiClient:
    return ConversionsApiClient(config)


# ---------- storefront ----------

@router.get("/config")
def public_config(config: MetaTrackingConfig = Depends(get_tracking_config)) -> Dict[str, Any]:
    """Read by the storefront script once marketing consent is given. Never exposes the access token."""
    return {
        "pixel_id": config.pixel_id if config.pixel_ready else None,
        "share_identifiers": config.conversions_api_ready,
    }


class VisitorIdentifiers(BaseModel):
    fbp: Optional[str] = Field(None, max_length=255)
    fbc: Optional[str] = Field(None, max_length=255)


def _valid(value: Optional[str], pattern: "re.Pattern[str]") -> Optional[str]:
    return value if value and pattern.fullmatch(value) else None


@router.post("/visitor", dependencies=[Depends(visitor_limiter)])
def save_visitor(
    payload: VisitorIdentifiers,
    request: Request,
    user: Optional[UserInternal] = Depends(get_optional_storefront_user),
    db: Session = Depends(get_db),
) -> Dict[str, bool]:
    """Remember the Meta browser ids of a signed-in customer who granted marketing consent."""
    if user is None or not marketing_consent_given(request.cookies.get(CONSENT_COOKIE), db):
        return {"stored": False}
    VisitorRepository(db).save(
        user.id,
        fbp=_valid(payload.fbp, _FBP),
        fbc=_valid(payload.fbc, _FBC),
        client_ip=get_client_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:512] or None,
    )
    db.commit()
    runtime.request_delivery()  # also resumes deliveries left pending by a restart
    return {"stored": True}


@router.delete("/visitor", dependencies=[Depends(visitor_limiter)])
def forget_visitor(
    user: Optional[UserInternal] = Depends(get_optional_storefront_user),
    db: Session = Depends(get_db),
) -> Dict[str, bool]:
    """Consent withdrawn: forget the stored browser ids (future purchases are no longer sent)."""
    if user is None:
        return {"forgotten": False}
    forgotten = VisitorRepository(db).forget(user.id)
    db.commit()
    return {"forgotten": forgotten}


# ---------- backoffice ----------

def _iso_utc(value: Optional[datetime]) -> Optional[str]:
    """ISO 8601 in UTC with a ``Z`` suffix (stored datetimes are UTC, with or without tzinfo)."""
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat() + "Z"


def _event_view(event: Any) -> Dict[str, Any]:
    return {
        "id": event.id,
        "event_id": event.event_id,
        "event_name": event.event_name,
        "order_id": event.order_id,
        "status": event.status,
        "attempts": event.attempts,
        "last_error": event.last_error,
        "created_at": _iso_utc(event.created_at),
        "sent_at": _iso_utc(event.sent_at),
        "next_attempt_at": _iso_utc(event.next_attempt_at),
    }


@router.get("/admin/summary", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def admin_summary(
    status_filter: Optional[str] = Query(None, alias="status", max_length=20),
    config: MetaTrackingConfig = Depends(get_tracking_config),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    outbox = EventOutboxRepository(db)
    return {
        "pixel_ready": config.pixel_ready,
        "conversions_api_ready": config.conversions_api_ready,
        "test_event_code_set": bool(config.test_event_code),
        "counts": outbox.counts(),
        "events": [_event_view(e) for e in outbox.recent(status=status_filter)],
    }


@router.post("/admin/events/{event_pk}/retry", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def admin_retry(event_pk: int, db: Session = Depends(get_db)) -> Dict[str, bool]:
    if not EventOutboxRepository(db).retry_now(event_pk, utc_now()):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No pending or discarded event with this id.")
    db.commit()
    runtime.request_delivery()
    return {"queued": True}


@router.post("/admin/flush", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def admin_flush() -> Dict[str, Any]:
    """Deliver the due events now (synchronously) and report what happened."""
    stats = runtime.outbox_flusher().flush()
    if stats is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The Conversions API is not configured.")
    return {"sent": stats.sent, "retried": stats.retried, "discarded": stats.discarded}


@router.post("/admin/test-event", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def admin_test_event(
    request: Request,
    config: MetaTrackingConfig = Depends(get_tracking_config),
    client: ConversionsApiClient = Depends(get_capi_client),
) -> Dict[str, Any]:
    """Send a PageView to Events Manager > Test events (needs the test event code setting)."""
    if not config.conversions_api_ready or not config.test_event_code:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Set the pixel id, the access token and a test event code first.",
        )
    try:
        event = build_test_event(
            utc_now(),
            f"{public_base_url()}/",
            client_ip=get_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
        result = client.send([event], test_event_code=config.test_event_code)
    except ConversionsApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Meta refused the test event: {exc}") from exc
    return {"events_received": result.events_received}
