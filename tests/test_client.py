import pytest

from email_cleaner.gmail.client import RateLimiter


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_spaces_requests():
    clock = Clock()
    limiter = RateLimiter(units_per_minute=600, clock=clock)  # 10 units/s
    assert limiter.reserve(5) == 0
    assert limiter.reserve(5) == 0
    assert limiter.reserve(5) == pytest.approx(0.5)
    clock.now += 0.5
    assert limiter.reserve(5) == 0


def test_does_not_save_up_idle_time():
    clock = Clock()
    limiter = RateLimiter(units_per_minute=600, clock=clock)
    clock.now += 3600
    assert limiter.reserve(10) == 0
    assert limiter.reserve(5) > 0


def test_calls_dearer_than_the_bucket_are_repaid():
    clock = Clock()
    limiter = RateLimiter(units_per_minute=60, clock=clock)  # 1 unit/s
    assert limiter.reserve(20) == 0
    assert limiter.reserve(1) == pytest.approx(20)


def test_backs_off_and_slows_down_once_per_burst():
    clock = Clock()
    limiter = RateLimiter(units_per_minute=600, clock=clock)
    assert limiter.back_off(30) == pytest.approx(480)
    assert limiter.back_off(10) == pytest.approx(480)  # same burst: no further slowdown
    assert limiter.reserve(5) == pytest.approx(30)
    clock.now += 30
    assert limiter.reserve(5) == 0
    assert limiter.back_off(5) == pytest.approx(384)
