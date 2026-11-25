"""Persistence of consenting visitors and of the event outbox (no commits: the caller owns the transaction)."""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.utils import utc_now
from app.plugins.meta_tracking.models import MetaTrackingEventORM, MetaTrackingVisitorORM

PENDING, SENDING, SENT, DISCARDED = "pending", "sending", "sent", "discarded"
STATUSES = (PENDING, SENDING, SENT, DISCARDED)
# A claimed event not confirmed within the lease (worker crashed) becomes due again.
CLAIM_LEASE = timedelta(minutes=10)


class VisitorRepository:
    def __init__(self, session: Session):
        self._session = session

    def get(self, user_id: int) -> Optional[MetaTrackingVisitorORM]:
        return self._session.query(MetaTrackingVisitorORM).filter_by(user_id=user_id).first()

    def save(self, user_id: int, fbp: Optional[str], fbc: Optional[str], client_ip: Optional[str], user_agent: Optional[str]) -> None:
        row = self.get(user_id)
        if row is None:
            row = MetaTrackingVisitorORM(user_id=user_id)
            self._session.add(row)
        # Keep known identifiers when the browser does not send them again (e.g. _fbc only after an ad click).
        row.fbp = fbp or row.fbp
        row.fbc = fbc or row.fbc
        row.client_ip = client_ip or row.client_ip
        row.user_agent = user_agent or row.user_agent
        row.consented_at = utc_now()
        self._session.flush()

    def forget(self, user_id: int) -> bool:
        return bool(self._session.query(MetaTrackingVisitorORM).filter_by(user_id=user_id).delete(synchronize_session=False))


class EventOutboxRepository:
    def __init__(self, session: Session):
        self._session = session

    def enqueue(self, event_id: str, event_name: str, payload: Dict[str, Any], order_id: Optional[int] = None) -> bool:
        """Add an event once: False when ``event_id`` is already queued or delivered (idempotent)."""
        if self._session.query(MetaTrackingEventORM.id).filter_by(event_id=event_id).first():
            return False
        try:
            with self._session.begin_nested():
                self._session.add(MetaTrackingEventORM(
                    event_id=event_id, event_name=event_name, order_id=order_id, payload=payload,
                    status=PENDING, attempts=0, next_attempt_at=utc_now(),
                ))
        except IntegrityError:
            return False  # a concurrent worker queued it first
        return True

    def claim_due(self, now: datetime, limit: int) -> List[MetaTrackingEventORM]:
        """Atomically take up to ``limit`` due events (pending, or claimed long ago) for this worker."""
        candidates = (
            self._session.query(MetaTrackingEventORM.id)
            .filter(MetaTrackingEventORM.status.in_((PENDING, SENDING)), MetaTrackingEventORM.next_attempt_at <= now)
            .order_by(MetaTrackingEventORM.next_attempt_at, MetaTrackingEventORM.id)
            .limit(limit)
            .all()
        )
        claimed: List[MetaTrackingEventORM] = []
        for (event_pk,) in candidates:
            taken = (
                self._session.query(MetaTrackingEventORM)
                .filter(
                    MetaTrackingEventORM.id == event_pk,
                    MetaTrackingEventORM.status.in_((PENDING, SENDING)),
                    MetaTrackingEventORM.next_attempt_at <= now,
                )
                .update({"status": SENDING, "next_attempt_at": now + CLAIM_LEASE}, synchronize_session=False)
            )
            if taken:
                claimed.append(self._session.get(MetaTrackingEventORM, event_pk, populate_existing=True))
        return claimed

    def mark_sent(self, event: MetaTrackingEventORM, now: datetime) -> None:
        event.status, event.sent_at, event.last_error = SENT, now, None
        event.attempts = (event.attempts or 0) + 1

    def mark_retry(self, event: MetaTrackingEventORM, error: str, next_attempt_at: datetime) -> None:
        event.status, event.next_attempt_at, event.last_error = PENDING, next_attempt_at, error[:500]
        event.attempts = (event.attempts or 0) + 1

    def mark_discarded(self, event: MetaTrackingEventORM, error: str) -> None:
        event.status, event.last_error = DISCARDED, error[:500]
        event.attempts = (event.attempts or 0) + 1

    def retry_now(self, event_pk: int, now: datetime) -> bool:
        """Put a discarded or pending event back at the head of the queue."""
        return bool(
            self._session.query(MetaTrackingEventORM)
            .filter(MetaTrackingEventORM.id == event_pk, MetaTrackingEventORM.status.in_((PENDING, DISCARDED)))
            .update({"status": PENDING, "next_attempt_at": now, "attempts": 0}, synchronize_session=False)
        )

    def recent(self, status: Optional[str] = None, limit: int = 50) -> List[MetaTrackingEventORM]:
        query = self._session.query(MetaTrackingEventORM)
        if status in STATUSES:
            query = query.filter(MetaTrackingEventORM.status == status)
        return query.order_by(MetaTrackingEventORM.id.desc()).limit(max(1, min(limit, 200))).all()

    def counts(self) -> Dict[str, int]:
        rows = self._session.query(MetaTrackingEventORM.status, func.count()).group_by(MetaTrackingEventORM.status).all()
        result = {status: 0 for status in STATUSES}
        result.update({status: int(count) for status, count in rows})
        return result

    def has_due(self, now: datetime) -> bool:
        return self._session.query(MetaTrackingEventORM.id).filter(
            MetaTrackingEventORM.status.in_((PENDING, SENDING)), MetaTrackingEventORM.next_attempt_at <= now
        ).first() is not None
