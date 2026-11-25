"""Composition root of the plugin: one tracker and one delivery thread per process."""

from functools import lru_cache
from typing import Any, Optional

from app.core.collaborators import get_event_bus
from app.plugins.meta_tracking.capi_client import ConversionsApiClient
from app.plugins.meta_tracking.core_adapter import PAID_STATUS, CoreTrackingGateway, public_base_url
from app.plugins.meta_tracking.tracking import OutboxFlusher, PurchaseTracker
from app.plugins.meta_tracking.worker import BackgroundFlusher

ORDER_STATUS_CHANGED = "order.status_changed"


@lru_cache(maxsize=1)
def gateway() -> CoreTrackingGateway:
    return CoreTrackingGateway()


@lru_cache(maxsize=1)
def outbox_flusher() -> OutboxFlusher:
    return OutboxFlusher(gateway(), client_factory=ConversionsApiClient)


@lru_cache(maxsize=1)
def delivery() -> BackgroundFlusher:
    return BackgroundFlusher(flush=lambda limit: outbox_flusher().flush(limit))


def request_delivery() -> None:
    """Ask the background thread to deliver the outbox now."""
    delivery().kick()


@lru_cache(maxsize=1)
def purchase_tracker() -> PurchaseTracker:
    return PurchaseTracker(
        gateway(),
        on_enqueued=lambda: request_delivery(),
        paid_status=PAID_STATUS,
        event_source_url=lambda: f"{public_base_url()}/checkout",
    )


def subscribe(bus: Optional[Any] = None) -> None:
    """Listen to order events. Idempotent: the bus ignores a handler that is already subscribed."""
    (bus or get_event_bus()).subscribe(ORDER_STATUS_CHANGED, purchase_tracker().on_order_status_changed)


def unsubscribe(bus: Optional[Any] = None) -> None:
    (bus or get_event_bus()).unsubscribe(ORDER_STATUS_CHANGED, purchase_tracker().on_order_status_changed)
