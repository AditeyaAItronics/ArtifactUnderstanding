"""Per-user rate limits, so one user can't use up the shared AI quota or the server.

In memory, so correct for one instance only (the app already runs as a single replica
because its analysis queue lives in the process). Move to Postgres or Redis before scaling out.
"""

import math
import time
from collections.abc import Callable, Hashable
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from app.auth.deps import CurrentUser, current_user
from app.config import Settings
from app.waits import describe_wait


class RateLimiter:
    """Token bucket: `limit` actions at once, refilled evenly over `per_seconds`."""

    def __init__(
        self,
        limit: int,
        per_seconds: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self._limit = limit
        self._rate = limit / per_seconds if limit > 0 else 0.0
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: dict[Hashable, tuple[float, float]] = {}  # key -> (tokens, updated_at)

    def __len__(self) -> int:
        return len(self._buckets)

    def take(self, key: Hashable) -> float | None:
        """Use one action. None if allowed, otherwise how many seconds until one is available."""
        if self._limit <= 0:
            return None
        now = self._clock()
        tokens, updated = self._buckets.get(key, (float(self._limit), now))
        tokens = min(float(self._limit), tokens + (now - updated) * self._rate)
        if tokens >= 1:
            self._buckets[key] = (tokens - 1, now)
            self._forget_idle(now)
            return None
        self._buckets[key] = (tokens, now)
        return (1 - tokens) / self._rate

    def _forget_idle(self, now: float) -> None:
        if len(self._buckets) <= self._max_keys:
            return
        full = float(self._limit)
        self._buckets = {
            key: (tokens, updated)
            for key, (tokens, updated) in self._buckets.items()
            if tokens + (now - updated) * self._rate < full
        }


def build_limits(settings: Settings) -> dict[str, RateLimiter]:
    return {
        "upload": RateLimiter(settings.rate_limit_uploads_per_hour, 3600),
        "reanalyze": RateLimiter(settings.rate_limit_reanalyze_per_hour, 3600),
        "chat": RateLimiter(settings.rate_limit_chats_per_minute, 60),
    }


def rate_limited(name: str) -> Callable[..., None]:
    """A route dependency: 429 with Retry-After when the signed-in user is over limit `name`."""

    async def check(request: Request, user: Annotated[CurrentUser, Depends(current_user)]) -> None:
        limiter: RateLimiter = request.app.state.limits[name]
        wait = limiter.take(user.id)
        if wait is not None:
            raise HTTPException(
                status_code=429,
                detail=f"You're going too fast. Try again in {describe_wait(wait)}.",
                headers={"Retry-After": str(max(1, math.ceil(wait)))},
            )

    return check  # type: ignore[return-value]


__all__ = ["RateLimiter", "build_limits", "rate_limited"]
