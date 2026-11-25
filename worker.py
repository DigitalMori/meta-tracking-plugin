"""Background delivery thread: woken when an event is queued, and every few minutes for retries."""

import logging
import threading
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SECONDS = 300
BATCH_SIZE = 50


class BackgroundFlusher:
    def __init__(
        self,
        flush: Callable[[int], Any],
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        thread_factory: Callable[..., threading.Thread] = threading.Thread,
    ):
        self._flush = flush
        self._interval = interval_seconds
        self._thread_factory = thread_factory
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def kick(self) -> None:
        """Deliver as soon as possible (starts the thread on first use)."""
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = self._thread_factory(target=self._run, name="meta-tracking-outbox", daemon=True)
                self._thread.start()
        self._wake.set()

    def _run(self) -> None:
        while True:
            self._wake.wait(timeout=self._interval)
            self._wake.clear()
            self.run_once()

    def run_once(self) -> None:
        try:
            while True:
                stats = self._flush(BATCH_SIZE)
                handled = (stats.sent + stats.retried + stats.discarded) if stats else 0
                if handled < BATCH_SIZE:
                    return
        except Exception as exc:  # the thread must survive database or network errors
            logger.error("Meta tracking outbox delivery failed: %s", exc, exc_info=True)
