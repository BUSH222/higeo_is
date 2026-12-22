"""The per-IP token bucket limiter."""

import pytest

from helper.rate_limit import TokenBucketLimiter


def test_burst_passes_then_the_steady_rate_refills():
    limiter = TokenBucketLimiter(10, 60, burst=5)
    assert all(limiter.allow("1.2.3.4", now=0.0)[0] for _ in range(5))
    allowed, retry_after = limiter.allow("1.2.3.4", now=0.0)
    assert not allowed and retry_after == pytest.approx(6.0)  # 10 a minute is one token per 6 s
    assert limiter.allow("5.6.7.8", now=0.0)[0]  # another address has its own bucket
    assert limiter.allow("1.2.3.4", now=6.0)[0]
    assert not limiter.allow("1.2.3.4", now=6.0)[0]


def test_thirty_a_minute_bucket():
    limiter = TokenBucketLimiter(30, 60)
    assert [limiter.allow("ip", now=0.0)[0] for _ in range(31)] == [True] * 30 + [False]
    allowed, retry_after = limiter.allow("ip", now=0.0)
    assert not allowed and retry_after == pytest.approx(2.0)


def test_reset_forgets_all_buckets():
    limiter = TokenBucketLimiter(1, 60)
    assert limiter.allow("ip", now=0.0)[0]
    assert not limiter.allow("ip", now=0.0)[0]
    limiter.reset()
    assert limiter.allow("ip", now=0.0)[0]
