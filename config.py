"""Plugin configuration read from the store ``extra_settings`` (SRP: parsing only, no I/O).

Catalog contract shared with the Meta Catalog plugin: products are identified by ``str(product.id)``
with ``content_type = "product_group"`` (the catalog uses the product id as ``item_group_id``).
"""

from dataclasses import dataclass
from typing import Any, Mapping

from app.core.security import decrypt_field

PIXEL_ID_KEY = "meta_tracking_pixel_id"
ACCESS_TOKEN_KEY = "meta_tracking_access_token"  # "access_token" in the key: stored encrypted and masked by the core
GRAPH_VERSION_KEY = "meta_tracking_graph_version"
TEST_EVENT_CODE_KEY = "meta_tracking_test_event_code"
BROWSER_EVENTS_KEY = "meta_tracking_browser_events"
SERVER_EVENTS_KEY = "meta_tracking_server_events"

DEFAULT_GRAPH_VERSION = "v24.0"
CONTENT_TYPE = "product_group"


def _clean_version(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) > 1 and text[0] == "v" and text[1:].replace(".", "", 1).isdigit():
        return text
    return DEFAULT_GRAPH_VERSION


def _as_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def clean_pixel_id(value: Any) -> str:
    """Pixel (dataset) ids are numeric: anything else is treated as not configured."""
    text = str(value or "").strip()
    return text if text.isdigit() and 5 <= len(text) <= 20 else ""


def clean_test_event_code(value: Any) -> str:
    """Events Manager's copy button gives "test_event_code: TEST123": keep only the code."""
    return str(value or "").split(":")[-1].strip()[:64]


@dataclass(frozen=True)
class MetaTrackingConfig:
    pixel_id: str = ""
    access_token: str = ""
    graph_version: str = DEFAULT_GRAPH_VERSION
    test_event_code: str = ""
    browser_events: bool = True
    server_events: bool = True

    @property
    def pixel_ready(self) -> bool:
        return bool(self.pixel_id and self.browser_events)

    @property
    def conversions_api_ready(self) -> bool:
        return bool(self.pixel_id and self.access_token and self.server_events)

    @classmethod
    def from_settings(cls, extra: Mapping[str, Any]) -> "MetaTrackingConfig":
        extra = extra or {}
        return cls(
            pixel_id=clean_pixel_id(extra.get(PIXEL_ID_KEY)),
            access_token=(decrypt_field(extra.get(ACCESS_TOKEN_KEY) or "") or "").strip(),
            graph_version=_clean_version(extra.get(GRAPH_VERSION_KEY)),
            test_event_code=clean_test_event_code(extra.get(TEST_EVENT_CODE_KEY)),
            browser_events=_as_bool(extra.get(BROWSER_EVENTS_KEY), default=True),
            server_events=_as_bool(extra.get(SERVER_EVENTS_KEY), default=True),
        )
