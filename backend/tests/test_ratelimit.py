from dataclasses import dataclass

import pytest

from app.ratelimit import RateLimiter


@dataclass
class Clock:
    now: float = 1000.0

    def __call__(self) -> float:
        return self.now


def test_allows_a_burst_then_says_how_long_to_wait() -> None:
    clock = Clock()
    limiter = RateLimiter(3, 60, clock=clock)

    assert [limiter.take("a") for _ in range(3)] == [None, None, None]
    assert limiter.take("a") == pytest.approx(20)  # one token every 60/3 seconds


def test_tokens_come_back_over_time() -> None:
    clock = Clock()
    limiter = RateLimiter(3, 60, clock=clock)
    for _ in range(3):
        limiter.take("a")

    clock.now += 19
    assert limiter.take("a") == pytest.approx(1)
    clock.now += 1
    assert limiter.take("a") is None
    assert limiter.take("a") == pytest.approx(20)


def test_a_long_pause_never_stores_more_than_the_limit() -> None:
    clock = Clock()
    limiter = RateLimiter(2, 60, clock=clock)
    limiter.take("a")
    clock.now += 10_000

    assert [limiter.take("a") for _ in range(2)] == [None, None]
    assert limiter.take("a") is not None


def test_keys_are_independent() -> None:
    limiter = RateLimiter(1, 60, clock=Clock())

    assert limiter.take("alice") is None
    assert limiter.take("alice") is not None
    assert limiter.take("bob") is None


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_of_zero_or_less_turns_it_off(limit: int) -> None:
    limiter = RateLimiter(limit, 60, clock=Clock())

    assert all(limiter.take("a") is None for _ in range(100))
    assert len(limiter) == 0


def test_idle_keys_are_forgotten_so_memory_stays_bounded() -> None:
    clock = Clock()
    limiter = RateLimiter(2, 60, clock=clock, max_keys=5)
    for n in range(6):
        limiter.take(f"user-{n}")
    assert len(limiter) == 6

    clock.now += 60  # everyone has refilled
    limiter.take("newcomer")

    assert len(limiter) == 1
