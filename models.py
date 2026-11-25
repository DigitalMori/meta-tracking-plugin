"""Plugin tables (created by the plugin synchronizer, never part of the core models)."""

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String

from app.core.utils import utc_now
from app.db.base import Base


class MetaTrackingVisitorORM(Base):
    """Browser identifiers of a customer who granted marketing consent (used to match server events)."""

    __tablename__ = "meta_tracking_visitors"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    fbp = Column(String(255), nullable=True)
    fbc = Column(String(255), nullable=True)
    client_ip = Column(String(64), nullable=True)
    user_agent = Column(String(512), nullable=True)
    consented_at = Column(DateTime, nullable=False, default=utc_now)
    updated_at = Column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class MetaTrackingEventORM(Base):
    """Outbox of Conversions API events: written in the business transaction, delivered with retries."""

    __tablename__ = "meta_tracking_events"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    event_id = Column(String(100), unique=True, nullable=False, index=True)  # also Meta's deduplication key
    event_name = Column(String(50), nullable=False)
    order_id = Column(Integer, nullable=True, index=True)
    payload = Column(JSON, nullable=False)
    status = Column(String(20), nullable=False, default="pending", index=True)  # pending, sending, sent, discarded
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=False, default=utc_now, index=True)
    last_error = Column(String(500), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utc_now)
    sent_at = Column(DateTime, nullable=True)
