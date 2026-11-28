"""Server events sent through the Conversions API (pure builders, no I/O)."""

import ipaddress
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.plugins.meta_tracking.config import CONTENT_TYPE
from app.plugins.meta_tracking.user_data import build_user_data

PURCHASE = "Purchase"
ONLINE_CHANNEL = "online"


def purchase_event_id(order_number: str) -> str:
    """Deduplication key shared by every sender of this order's Purchase."""
    return f"order-{order_number}"


def _contents(order: Any) -> List[Dict[str, Any]]:
    contents: List[Dict[str, Any]] = []
    for item in getattr(order, "items", None) or []:
        product_id = getattr(item, "product_id", None)
        if not product_id:
            continue
        contents.append({
            "id": str(product_id),
            "quantity": int(getattr(item, "quantity", 0) or 0),
            "item_price": round(float(getattr(item, "unit_price", 0.0) or 0.0), 2),
        })
    return contents


def build_purchase_event(
    order: Any,
    visitor: Any,
    store_currency: str,
    event_time: datetime,
    event_source_url: str,
) -> Optional[Dict[str, Any]]:
    """Purchase event for an order that has just been paid; None for in-store (POS) sales."""
    if (getattr(order, "channel", ONLINE_CHANNEL) or ONLINE_CHANNEL) != ONLINE_CHANNEL:
        return None
    contents = _contents(order)
    return {
        "event_name": PURCHASE,
        # When the payment was confirmed (offline payments can be confirmed days after the order).
        "event_time": int(event_time.timestamp()),
        "event_id": purchase_event_id(order.order_number),
        "action_source": "website",
        "event_source_url": event_source_url,
        "user_data": build_user_data(order, visitor),
        "custom_data": {
            "currency": (getattr(order, "base_currency", None) or store_currency or "EUR").upper(),
            "value": round(float(getattr(order, "total_amount", 0.0) or 0.0), 2),
            "order_id": order.order_number,
            "content_type": CONTENT_TYPE,
            "content_ids": [c["id"] for c in contents],
            "contents": contents,
            "num_items": sum(c["quantity"] for c in contents),
        },
    }


def _valid_ip(value: Optional[str]) -> Optional[str]:
    try:
        return str(ipaddress.ip_address((value or "").strip()))
    except ValueError:
        return None


def build_test_event(
    event_time: datetime,
    event_source_url: str,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> Dict[str, Any]:
    """A harmless PageView used by the backoffice "send test event" button (needs a test event code).

    Meta rejects ``website`` events without both ``client_ip_address`` and ``client_user_agent``
    (HTTP 400, code 100), so the test carries those of the admin pressing the button.
    """
    user_data: Dict[str, Any] = {"client_user_agent": (user_agent or "").strip()[:512] or "ZenShop test event"}
    ip = _valid_ip(client_ip)
    if ip:
        user_data["client_ip_address"] = ip
    return {
        "event_name": "PageView",
        "event_time": int(event_time.timestamp()),
        "event_id": f"test-{int(event_time.timestamp())}",
        "action_source": "website",
        "event_source_url": event_source_url,
        "user_data": user_data,
    }
