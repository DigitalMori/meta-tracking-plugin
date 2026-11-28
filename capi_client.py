"""Conversions API client (POST /{pixel_id}/events)."""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol

import httpx

from app.plugins.meta_tracking.config import MetaTrackingConfig

GRAPH_BASE_URL = "https://graph.facebook.com"
TIMEOUT_SECONDS = 15.0
# Graph API error codes meaning "try again later" (throttling, temporary outages).
_TRANSIENT_GRAPH_CODES = {1, 2, 4, 17, 32, 341, 613}


def _error_message(error: Dict[str, Any]) -> str:
    """Meta's message plus its user-facing detail ("Invalid parameter" alone does not say which one)."""
    parts = [str(error.get(key) or "").strip() for key in ("message", "error_user_title", "error_user_msg")]
    return " - ".join(p for p in dict.fromkeys(parts) if p)[:400]


class ConversionsApiError(Exception):
    def __init__(self, message: str, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class SendResult:
    events_received: int
    fbtrace_id: str = ""


class IConversionsApiClient(Protocol):
    def send(self, events: List[Dict[str, Any]], test_event_code: str = "") -> SendResult: ...


class ConversionsApiClient:
    def __init__(self, config: MetaTrackingConfig, http: Optional[httpx.Client] = None):
        self._config = config
        self._http = http or httpx.Client(timeout=TIMEOUT_SECONDS)

    def send(self, events: List[Dict[str, Any]], test_event_code: str = "") -> SendResult:
        if not self._config.conversions_api_ready:
            raise ConversionsApiError("Conversions API not configured", retryable=False)
        body: Dict[str, Any] = {"data": events}
        if test_event_code:
            body["test_event_code"] = test_event_code
        url = f"{GRAPH_BASE_URL}/{self._config.graph_version}/{self._config.pixel_id}/events"
        try:
            response = self._http.post(url, params={"access_token": self._config.access_token}, json=body)
        except httpx.HTTPError as exc:
            raise ConversionsApiError(f"Conversions API unreachable: {exc.__class__.__name__}", retryable=True) from exc

        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code >= 400 or (isinstance(payload, dict) and "error" in payload):
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            code = error.get("code") if isinstance(error, dict) else None
            message = _error_message(error) if isinstance(error, dict) else ""
            retryable = response.status_code >= 500 or response.status_code == 429 or code in _TRANSIENT_GRAPH_CODES
            # Never echo the request (it carries the access token): status, code and Meta's message only.
            raise ConversionsApiError(f"HTTP {response.status_code}, code {code}: {message}", retryable=retryable)
        received = int(payload.get("events_received") or 0) if isinstance(payload, dict) else 0
        return SendResult(events_received=received, fbtrace_id=str(payload.get("fbtrace_id") or ""))
