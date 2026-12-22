"""Gmail API client. With the gmail.readonly scope Google itself blocks any change;
only the trash and restore commands sign in with gmail.modify."""
import logging
import random
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..errors import UserError
from .auth import Credentials

API = "https://gmail.googleapis.com/gmail/v1/users/me/"
WORKERS = 4
# Standard Tier quota: 6,000 units per user per minute, and each call has a cost:
# https://developers.google.com/workspace/gmail/api/reference/quota
# Aim at 90 %: Google's minute window does not line up exactly with ours.
UNITS_PER_MINUTE = 5_400
COST_PROFILE, COST_LIST, COST_GET, COST_GET_FULL, COST_BATCH_MODIFY = 1, 5, 20, 60, 50
RETRIES = 8
RETRYABLE = {429, 500, 502, 503, 504}
RATE_LIMITS = {"rateLimitExceeded", "userRateLimitExceeded"}

log = logging.getLogger(__name__)


class Cancelled(Exception):
    """A worker thread stopped because the download was interrupted."""


class RateLimiter:
    """Token bucket shared by every thread, to stay under Gmail's per-user quota."""

    def __init__(self, units_per_minute: float, clock: Callable[[], float] = time.monotonic):
        self.rate = units_per_minute / 60
        self.capacity = self.rate  # bursts of at most one second
        self.tokens = self.capacity
        self.clock = clock
        self.updated = clock()
        self.paused_until = 0.0
        self.lock = threading.Lock()

    def reserve(self, cost: float) -> float:
        """Take cost units. Returns 0, or how many seconds to wait before asking again."""
        with self.lock:
            now = self.clock()
            if now < self.paused_until:
                return self.paused_until - now
            self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
            self.updated = now
            # A call dearer than the whole bucket still goes through, leaving a debt to repay.
            needed = min(cost, self.capacity)
            if self.tokens >= needed:
                self.tokens -= cost
                return 0.0
            return (needed - self.tokens) / self.rate

    def back_off(self, seconds: float) -> float:
        """Google rejected a call for quota: pause every thread and slow down by 20 %.

        Threads rejected during the same pause only extend it, so one burst of
        rejections slows down once. Returns the new rate in units per minute.
        """
        with self.lock:
            now = self.clock()
            if now >= self.paused_until:
                self.rate = max(self.rate * 0.8, 1.0)
                self.capacity = self.rate
            self.paused_until = max(self.paused_until, now + seconds)
            self.tokens, self.updated = 0.0, now
            return self.rate * 60


def _error(response: httpx.Response) -> tuple[str, set[str]]:
    try:
        error = response.json()["error"]
        return error.get("message", ""), {e.get("reason") for e in error.get("errors", [])}
    except (ValueError, KeyError, TypeError, AttributeError):
        return response.text[:200], set()


def _retry_after(response: httpx.Response) -> float:
    try:
        return float(response.headers.get("Retry-After", 0))
    except ValueError:
        return 0.0


class Gmail:
    def __init__(self, credentials: Credentials, transport: httpx.BaseTransport | None = None,
                 units_per_minute: float = UNITS_PER_MINUTE,
                 wait: Callable[[float], None] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.credentials = credentials
        self.http = httpx.Client(base_url=API, timeout=60, transport=transport)
        self.limiter = RateLimiter(units_per_minute, clock)
        self.stopping = threading.Event()
        self._wait = wait or self._interruptible_wait

    def _interruptible_wait(self, seconds: float) -> None:
        # Short slices so Ctrl+C reaches the main thread and workers notice the stop at once.
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            if self.stopping.wait(min(left, 0.5)):
                raise Cancelled

    def _throttle(self, cost: float) -> None:
        while wait := self.limiter.reserve(cost):
            self._wait(wait)

    def get(self, path: str, cost: float, **params: object) -> dict | None:
        """GET with retries, spending cost quota units. Returns None if it no longer exists."""
        params = {k: v for k, v in params.items() if v is not None}
        return self._request("GET", path, cost, params=params)

    def post(self, path: str, cost: float, body: dict) -> dict:
        """POST with retries. Only for idempotent calls, since a retry may repeat it."""
        return self._request("POST", path, cost, body=body) or {}

    def _request(self, method: str, path: str, cost: float, params: dict | None = None,
                 body: dict | None = None) -> dict | None:
        refreshed = False
        for attempt in range(RETRIES):
            self._throttle(cost)
            wait = min(2 ** attempt, 60) + random.random()
            try:
                response = self.http.request(method, path, params=params, json=body, headers={
                    "Authorization": f"Bearer {self.credentials.token()}"})
            except httpx.TransportError as e:
                problem = str(e) or type(e).__name__
            else:
                if response.status_code in (200, 204):
                    return response.json() if response.content else {}
                if response.status_code == 404:
                    return None
                message, reasons = _error(response)
                if response.status_code == 401 and not refreshed:
                    self.credentials.refresh()
                    refreshed = True
                    continue
                rate_limited = response.status_code == 429 or bool(reasons & RATE_LIMITS)
                if not rate_limited and response.status_code not in RETRYABLE:
                    raise UserError(f"Gmail API error {response.status_code}: {message}")
                problem = f"{response.status_code} {message}".strip()
                if rate_limited:
                    # Back off every thread together, or the others keep hitting the limit.
                    wait = max(wait, _retry_after(response))
                    rate = self.limiter.back_off(wait)
                    problem = f"Gmail quota reached, slowing down to {rate:,.0f} units/min"
            if attempt == RETRIES - 1:
                raise UserError(f"Gmail keeps failing ({problem}). Everything downloaded is "
                                "saved: run again and it will resume where it left off.")
            log.warning("Gmail request failed (%s); retrying in %.0f s...", problem, wait)
            self._wait(wait)

    def profile(self) -> dict:
        return self.get("profile", COST_PROFILE)

    def list_ids(self, **params: object) -> list[str]:
        """IDs of every message matching params, newest first. Excludes Spam and Trash."""
        ids, token = [], None
        while True:
            page = self.get("messages", COST_LIST, maxResults=500, pageToken=token,
                            **params) or {}
            ids += [m["id"] for m in page.get("messages", [])]
            token = page.get("nextPageToken")
            if not token:
                return ids

    def get_messages(self, ids: Iterable[str], cost: float = COST_GET,
                     **params: object) -> Iterator[dict]:
        """Fetch messages in parallel. Skips the ones deleted in the meantime."""
        pool = ThreadPoolExecutor(WORKERS)
        try:
            for message in pool.map(lambda i: self.get(f"messages/{i}", cost, **params), ids):
                if message is not None:
                    yield message
        except BaseException:
            # Error or Ctrl+C: wake the sleeping workers so they stop instead of finishing.
            self.stopping.set()
            raise
        finally:
            pool.shutdown(cancel_futures=True)

    def close(self) -> None:
        self.http.close()
