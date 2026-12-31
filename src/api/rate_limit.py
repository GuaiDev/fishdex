"""A small in-memory sliding-window rate limit, for the one public lookup that needs it.

The API has per-user daily limits for the paid model calls, but the place search is read
before an account exists, so it is limited by who is asking (their address) and, for what
reaches the upstream service, by a single shared allowance. State lives in this process
and resets on a restart; that is enough for a small invite-only beta on one machine, and
the upstream's own rules are kept by the shared allowance regardless of who asks.
"""

import math
import threading
import time
from collections import deque
from collections.abc import Callable

MAX_KEYS = 5_000


class SlidingWindowLimiter:
    """At most `limit` events per `window_s` seconds, per key."""

    def __init__(
        self, limit: int, window_s: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str = "") -> tuple[bool, int]:
        """Record an event for `key` if it is within the limit.

        Returns (allowed, retry_after_seconds); retry_after is 0 when allowed. A refused
        event is not recorded, so being refused never extends the wait.
        """
        now = self._clock()
        with self._lock:
            events = self._events.get(key)
            if events is None:
                if len(self._events) >= MAX_KEYS:
                    self._forget_expired(now)
                if len(self._events) >= MAX_KEYS:
                    self._events.pop(next(iter(self._events)))
                events = self._events[key] = deque()
            while events and now - events[0] >= self.window_s:
                events.popleft()
            if len(events) >= self.limit:
                return False, max(1, math.ceil(self.window_s - (now - events[0])))
            events.append(now)
            return True, 0

    def _forget_expired(self, now: float) -> None:
        for key in [k for k, e in self._events.items() if not e or now - e[-1] >= self.window_s]:
            del self._events[key]
