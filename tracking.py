"""Turns domain events into queued Conversions API events (application service, ports injected)."""

import logging
from datetime import datetime
from typing import Any, Callable, ContextManager, Optional, Protocol

from app.core.utils import utc_now
from app.plugins.meta_tracking.config import MetaTrackingConfig
from app.plugins.meta_tracking.dispatcher import FlushStats, OutboxDispatcher
from app.plugins.meta_tracking.capi_client import IConversionsApiClient
from app.plugins.meta_tracking.events import PURCHASE, build_purchase_event, purchase_event_id
from app.plugins.meta_tracking.repository import EventOutboxRepository, VisitorRepository

logger = logging.getLogger(__name__)


class ITrackingGateway(Protocol):
    def unit_of_work(self) -> ContextManager[Any]: ...

    def enabled(self, uow: Any) -> bool: ...

    def config(self, uow: Any) -> MetaTrackingConfig: ...

    def store_currency(self, uow: Any) -> str: ...

    def order(self, uow: Any, order_id: int) -> Optional[Any]: ...


class PurchaseTracker:
    """Queues a Purchase when an order is paid (first move to ``paid_status``), for consenting customers only."""

    def __init__(
        self,
        gateway: ITrackingGateway,
        on_enqueued: Callable[[], None],
        paid_status: str,
        event_source_url: Callable[[], str],
        clock: Callable[[], datetime] = utc_now,
    ):
        self._gateway = gateway
        self._on_enqueued = on_enqueued
        self._paid_status = paid_status
        self._event_source_url = event_source_url
        self._clock = clock

    def on_order_status_changed(self, order_id: int, new_status: str, **_: Any) -> None:
        if new_status != self._paid_status:
            return
        if self._enqueue_purchase(order_id):
            self._on_enqueued()

    def _enqueue_purchase(self, order_id: int) -> bool:
        with self._gateway.unit_of_work() as uow:
            if not self._gateway.enabled(uow) or not self._gateway.config(uow).conversions_api_ready:
                return False
            order = self._gateway.order(uow, order_id)
            if order is None:
                return False
            visitor = VisitorRepository(uow.session).get(order.user_id) if order.user_id else None
            if visitor is None:
                return False  # no marketing consent from this customer: nothing is shared with Meta
            event = build_purchase_event(
                order, visitor, self._gateway.store_currency(uow), self._clock(), self._event_source_url(),
            )
            if event is None:
                return False
            created = EventOutboxRepository(uow.session).enqueue(
                purchase_event_id(order.order_number), PURCHASE, event, order_id=order.id,
            )
            uow.commit()
            return created


class OutboxFlusher:
    """One delivery pass over the outbox, in its own unit of work."""

    def __init__(self, gateway: ITrackingGateway, client_factory: Callable[[MetaTrackingConfig], IConversionsApiClient]):
        self._gateway = gateway
        self._client_factory = client_factory

    def flush(self, limit: int = 50) -> Optional[FlushStats]:
        with self._gateway.unit_of_work() as uow:
            if not self._gateway.enabled(uow):
                return None
            config = self._gateway.config(uow)
            if not config.conversions_api_ready:
                return None
            dispatcher = OutboxDispatcher(EventOutboxRepository(uow.session), self._client_factory(config), uow.commit)
            return dispatcher.flush(limit=limit)
