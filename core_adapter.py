"""The only module of the plugin that touches ZenShop internals (unit of work, settings, orders, consent)."""

from typing import Any, Optional

from app.core.collaborators import get_plugin_manager, order_details_for
from app.core.config import settings
from app.core.consent import CONSENT_COOKIE, ConsentCategory, consent_granted
from app.core.exceptions import EntityNotFoundError
from app.core.uow import SqlAlchemyUnitOfWork
from app.plugins.meta_tracking.config import MetaTrackingConfig

PLUGIN_ID = "meta_tracking"
PAID_STATUS = "processing"  # set by payment plugins on a confirmed payment, or by staff for offline payments


def public_base_url() -> str:
    return str(settings.PUBLIC_BASE_URL).rstrip("/")


class CoreTrackingGateway:
    """Implements ``ITrackingGateway`` on the core unit of work."""

    def unit_of_work(self) -> SqlAlchemyUnitOfWork:
        return SqlAlchemyUnitOfWork()

    def enabled(self, uow: Any) -> bool:
        return get_plugin_manager().is_enabled(PLUGIN_ID, session=uow.session)

    def _store(self, uow: Any) -> Any:
        return uow.settings.get_settings(1)

    def config(self, uow: Any) -> MetaTrackingConfig:
        store = self._store(uow)
        return MetaTrackingConfig.from_settings(getattr(store, "extra_settings", None) or {})

    def store_currency(self, uow: Any) -> str:
        return str(getattr(self._store(uow), "currency", None) or "EUR")

    def order(self, uow: Any, order_id: int) -> Optional[Any]:
        try:
            return order_details_for(uow)(order_id)
        except EntityNotFoundError:
            return None


def marketing_consent_given(raw_consent_cookie: Optional[str], session: Any) -> bool:
    """True when the visitor granted marketing consent for the purposes currently declared by plugins."""
    purposes = get_plugin_manager().get_active_consent_purposes(session=session)
    return consent_granted(raw_consent_cookie, ConsentCategory.MARKETING.value, purposes)


__all__ = ["CONSENT_COOKIE", "PAID_STATUS", "PLUGIN_ID", "CoreTrackingGateway", "marketing_consent_given", "public_base_url"]
