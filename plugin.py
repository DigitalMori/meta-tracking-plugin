from typing import Any, Dict, List, Optional

from fastapi import APIRouter
from sqlalchemy.orm import Session

from app.core.i18n import N_
from app.core.plugins import BasePlugin
from app.plugins.meta_tracking import runtime
from app.plugins.meta_tracking.config import (
    ACCESS_TOKEN_KEY,
    BROWSER_EVENTS_KEY,
    DEFAULT_GRAPH_VERSION,
    GRAPH_VERSION_KEY,
    PIXEL_ID_KEY,
    SERVER_EVENTS_KEY,
    TEST_EVENT_CODE_KEY,
    MetaTrackingConfig,
)
from app.plugins.meta_tracking.models import MetaTrackingEventORM, MetaTrackingVisitorORM
from app.plugins.meta_tracking.router import MANAGE_PERMISSION
from app.plugins.meta_tracking.router import router as meta_tracking_router

STOREFRONT_SCRIPT = "meta_tracking/templates/storefront.jinja2"
ADMIN_TEMPLATE = "meta_tracking/templates/admin.jinja2"
PIXEL_SCRIPT_ORIGIN = "https://connect.facebook.net"
PIXEL_ENDPOINT_ORIGIN = "https://www.facebook.com"


class MetaTrackingPlugin(BasePlugin):
    """Meta Pixel in the browser (after marketing consent) and Purchase through the Conversions API."""

    id = "meta_tracking"
    name = "Meta Pixel & Conversions API"
    version = "1.0.0"
    description = "Measures Facebook and Instagram ads: Meta Pixel with consent, purchases sent server-side."
    author = "ZenShop Team"

    def __init__(self) -> None:
        runtime.subscribe()

    def on_uninstall(self, session: Session) -> None:
        runtime.unsubscribe()

    def _config(self) -> MetaTrackingConfig:
        gateway = runtime.gateway()
        try:
            with gateway.unit_of_work() as uow:
                return gateway.config(uow)
        except Exception:
            return MetaTrackingConfig()

    def get_permissions(self) -> List[Dict[str, str]]:
        return [{"code": MANAGE_PERMISSION, "description": N_("Monitor and retry Meta Conversions API events")}]

    def get_models(self) -> List[Any]:
        return [MetaTrackingVisitorORM, MetaTrackingEventORM]

    def get_api_router(self) -> Optional[APIRouter]:
        return meta_tracking_router

    def get_storefront_scripts(self) -> List[str]:
        return [STOREFRONT_SCRIPT]

    def get_storefront_hooks(self) -> Dict[str, List[str]]:
        return {"storefront_scripts": [STOREFRONT_SCRIPT]}

    def get_consent_purposes(self) -> List[Dict[str, str]]:
        config = self._config()
        if not (config.pixel_ready or config.conversions_api_ready):
            return []  # nothing to ask until the store connects a pixel
        return [{
            "category": "marketing",
            "vendor": "Meta (Facebook, Instagram)",
            "description": N_("Measures the effectiveness of our ads and shows you relevant ones."),
        }]

    def get_storefront_csp_sources(self) -> Dict[str, List[str]]:
        if not self._config().pixel_ready:
            return {}
        return {"script-src": [PIXEL_SCRIPT_ORIGIN], "connect-src": [PIXEL_ENDPOINT_ORIGIN, PIXEL_SCRIPT_ORIGIN]}

    def get_navigation_items(self) -> List[Dict[str, Any]]:
        return [{
            "url": "/backoffice/plugins/meta_tracking/events",
            "title": N_("Meta events"),
            "icon": "ti ti-brand-meta",
            "active_view": "meta_tracking",
            "permission": MANAGE_PERMISSION,
        }]

    def get_backoffice_pages(self) -> List[Dict[str, Any]]:
        return [{"slug": "events", "template": ADMIN_TEMPLATE, "permission": MANAGE_PERMISSION, "active_view": "meta_tracking"}]

    def get_extra_settings_schema(self) -> List[Dict[str, Any]]:
        return [
            {
                "key": PIXEL_ID_KEY,
                "label": N_("Meta Pixel ID"),
                "type": "text",
                "default": "",
                "description": N_("Dataset (pixel) ID from Meta Events Manager. The pixel loads only after the visitor accepts marketing cookies."),
            },
            {
                "key": ACCESS_TOKEN_KEY,
                "label": N_("Conversions API access token"),
                "type": "text",
                "default": "",
                "description": N_("Generated in Events Manager > Settings > Conversions API. Stored encrypted."),
            },
            {
                "key": TEST_EVENT_CODE_KEY,
                "label": N_("Test event code"),
                "type": "text",
                "default": "",
                "description": N_("Optional (TEST...): used only by the \"Send test event\" button of the Meta events page."),
            },
            {
                "key": BROWSER_EVENTS_KEY,
                "label": N_("Browser events (Pixel)"),
                "type": "boolean",
                "default": True,
                "description": N_("PageView, ViewContent, AddToCart and InitiateCheckout from the visitor's browser."),
            },
            {
                "key": SERVER_EVENTS_KEY,
                "label": N_("Server events (Conversions API)"),
                "type": "boolean",
                "default": True,
                "description": N_("Purchase sent by the server when an order is paid (status Processing), for customers who accepted marketing cookies."),
            },
            {
                "key": GRAPH_VERSION_KEY,
                "label": N_("Graph API version"),
                "type": "text",
                "default": DEFAULT_GRAPH_VERSION,
                "description": N_("Graph API version used by the Conversions API, e.g. v24.0."),
            },
        ]
