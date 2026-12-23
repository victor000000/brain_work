"""Single-owner quota state (design 2026-11-05, P1).

Acceptance: current response headers and dated observations drive the decision;
respect Retry-After and back off when no reset information exists; a clock
estimate never overrides a quota rejection.
"""

import calendar

from core import quota


def _epoch(y, m, d, hh=0, mm=0, ss=0):
    return calendar.timegm((y, m, d, hh, mm, ss, 0, 0, 0))


def test_retry_after_sets_the_block():
    now = 1_000_000.0
    st = quota.observe_response(429, {"Retry-After": "30"}, "DAILY_SIMULATION_LIMIT_EXCEEDED", now=now)
    assert st["blocked_until"] == now + 30
    assert st["source"] == "retry_after"
    ok, reason = quota.may_dispatch(st, now=now + 10)
    assert ok is False and "refused by platform" in reason


def test_x_ratelimit_reset_epoch_is_honoured():
    reset = _epoch(2026, 11, 5, 4, 59, 59)
    now = _epoch(2026, 11, 5, 4, 0, 0)
    st = quota.observe_response(429, {"X-RateLimit-Reset": str(reset)}, "", now=now)
    assert st["blocked_until"] == reset
    assert st["source"] == "x_ratelimit_reset"
    # The historical bug: a local 04:00 "reset" estimate.
    assert quota.may_dispatch(st, now=now)[0] is False
    assert quota.may_dispatch(st, now=now + 3598)[0] is False  # one second early
    assert quota.may_dispatch(st, now=reset + 1)[0] is True


def test_no_reset_information_backs_off_and_escalates():
    now = 1_000_000.0
    st = quota.observe_response(429, {}, "CONCURRENT_SIMULATION_LIMIT_EXCEEDED", now=now)
    assert st["source"] == "no_reset_information"
    assert st["blocked_until"] == now + quota.BASE_BACKOFF_SEC
    st2 = quota.observe_response(429, {}, "CONCURRENT_SIMULATION_LIMIT_EXCEEDED", prev=st, now=now + 61)
    assert st2["strikes"] == 2
    assert st2["blocked_until"] == now + 61 + 2 * quota.BASE_BACKOFF_SEC


def test_a_served_response_clears_the_block():
    now = 1_000_000.0
    st = quota.observe_response(429, {}, "DAILY_SIMULATION_LIMIT_EXCEEDED", now=now)
    assert quota.may_dispatch(st, now=now + 1)[0] is False
    cleared = quota.observe_response(201, {}, "", prev=st, now=now + 2)
    assert cleared["blocked_until"] is None
    assert quota.may_dispatch(cleared, now=now + 2) == (True, "no recorded refusal")


def test_state_persists_across_processes(tmp_path):
    p = tmp_path / "quota_state.json"
    now = 1_000_000.0
    quota.observe_response(429, {"Retry-After": "120"}, "DAILY_SIMULATION_LIMIT_EXCEEDED", now=now, path=p)
    ok, reason = quota.may_dispatch(path=p, now=now + 60)
    assert (ok is False and "retry" in reason.lower()) or "refused" in reason
    assert quota.may_dispatch(path=p, now=now + 121)[0] is True


def test_quota_body_detection():
    assert quota.note_quota_body('{"detail":"DAILY_SIMULATION_LIMIT_EXCEEDED"}')
    assert quota.note_quota_body('{"detail":"CONCURRENT_SIMULATION_LIMIT_EXCEEDED"}')
    assert not quota.note_quota_body('{"settings":{"neutralization":["bad"]}}')


def test_http_date_uses_observation_clock():
    now = _epoch(2000, 1, 1)
    state = quota.observe_response(429, {"Retry-After": "Sat, 01 Jan 2000 00:01:00 GMT"}, now=now)
    assert state["blocked_until"] == now + 60
    assert not quota.may_dispatch(state, now=now + 59)[0]
    assert quota.may_dispatch(state, now=now + 60)[0]


def test_invalid_retry_falls_back_to_reset():
    now = _epoch(2000, 1, 1)
    for raw in ("-inf", "inf", "NaN", "1e100"):
        state = quota.observe_response(429, {"Retry-After": raw, "X-RateLimit-Reset": str(now + 90)}, now=now)
        assert state["blocked_until"] == now + 90
        assert state["source"] == "x_ratelimit_reset"


def test_unrepresentable_reset_uses_backoff():
    now = _epoch(2000, 1, 1)
    for raw in ("inf", "1e100"):
        state = quota.observe_response(429, {"X-RateLimit-Reset": raw}, now=now)
        assert state["blocked_until"] == now + quota.BASE_BACKOFF_SEC
        assert not quota.may_dispatch(state, now=now)[0]
