"""Delivers the outbox to the Conversions API with exponential backoff (one event per request, so
one rejected event never blocks the others)."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Protocol

from app.core.utils import utc_now
from app.plugins.meta_tracking.capi_client import ConversionsApiError, IConversionsApiClient

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
BASE_DELAY = timedelta(minutes=1)
MAX_DELAY = timedelta(hours=6)


def retry_delay(attempts: int) -> timedelta:
    """1, 2, 4, ... minutes, capped at 6 hours (``attempts`` = failures so far, including this one)."""
    return min(BASE_DELAY * (2 ** max(attempts - 1, 0)), MAX_DELAY)


@dataclass
class FlushStats:
    sent: int = 0
    retried: int = 0
    discarded: int = 0


class IOutbox(Protocol):
    def claim_due(self, now: datetime, limit: int) -> list: ...

    def mark_sent(self, event, now: datetime) -> None: ...

    def mark_retry(self, event, error: str, next_attempt_at: datetime) -> None: ...

    def mark_discarded(self, event, error: str) -> None: ...


class OutboxDispatcher:
    def __init__(
        self,
        outbox: IOutbox,
        client: IConversionsApiClient,
        commit: Callable[[], None],
        test_event_code: str = "",
        clock: Callable[[], datetime] = utc_now,
        max_attempts: int = MAX_ATTEMPTS,
    ):
        self._outbox = outbox
        self._client = client
        self._commit = commit
        self._test_event_code = test_event_code
        self._clock = clock
        self._max_attempts = max_attempts

    def flush(self, limit: int = 50) -> FlushStats:
        stats = FlushStats()
        claimed = self._outbox.claim_due(self._clock(), limit)
        self._commit()  # the claim is visible to other workers before any slow network call
        for event in claimed:
            outcome = self._deliver(event)
            setattr(stats, outcome, getattr(stats, outcome) + 1)
            self._commit()
        return stats

    def _deliver(self, event) -> str:
        try:
            self._client.send([event.payload], test_event_code=self._test_event_code)
        except ConversionsApiError as exc:
            attempts = (event.attempts or 0) + 1
            if not exc.retryable or attempts >= self._max_attempts:
                logger.warning("Meta event %s discarded after %s attempt(s): %s", event.event_id, attempts, exc)
                self._outbox.mark_discarded(event, str(exc))
                return "discarded"
            self._outbox.mark_retry(event, str(exc), self._clock() + retry_delay(attempts))
            return "retried"
        self._outbox.mark_sent(event, self._clock())
        return "sent"
