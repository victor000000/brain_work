"""FIX 14: a low budget pauses new submits without dropping the accepted batch,
and a CONCURRENT probe ends the pass without a failure."""

from types import SimpleNamespace

import pytest

from runner.explore_loop import fill, loop
from tests.test_runner_fixes.test_fill_backoff_helpers import install_generator, make_state


def test_low_budget_keeps_batch_and_pauses(monkeypatch):
    batch = {"idx": 0, "budget_low": True, "budget_remaining": 10}
    calls = install_generator(monkeypatch, [batch])
    state = make_state()

    fill.fill_slots(None, state, None, max_concurrent=4)

    assert state["inflight"] == [batch]  # accepted batch stays in flight
    assert state["budget_exhausted"] is True
    assert len(calls) == 1  # paused, no further submits


def test_budget_result_pauses(monkeypatch):
    calls = install_generator(monkeypatch, ["BUDGET"])
    state = make_state()

    fill.fill_slots(None, state, None, max_concurrent=4)

    assert state["budget_exhausted"] is True
    assert len(calls) == 1


def test_concurrent_still_probes_next_pass(monkeypatch):
    calls = install_generator(monkeypatch, ["CONCURRENT"])
    state = make_state()

    fill.fill_slots(None, state, None, max_concurrent=4)

    assert state["concurrent"] is True
    assert len(calls) == 1
    assert state["inflight"] == []


def test_budget_tail_reserves_pending_batches_and_admits_one(monkeypatch):
    pending = {"idx": 1, "exprs": ["open", "close"]}
    accepted = {"idx": 2, "exprs": ["volume"]}
    state = make_state(inflight=[pending], batch_idx=2)
    monkeypatch.setattr(fill.budget, "get_state", lambda: SimpleNamespace(current_remaining=lambda: 3))
    monkeypatch.setattr(fill, "ingest_probe_requests", lambda _: None)
    monkeypatch.setattr(fill.time, "sleep", lambda _: None)
    capacities = []

    def generate(session, conn, batch_idx, *, max_expressions):
        capacities.append(max_expressions)
        assert batch_idx == 2
        return accepted

    monkeypatch.setattr(fill, "generate_and_submit", generate)
    fill.fill_slots(None, state, None, max_concurrent=8)

    assert capacities == [1]
    assert state["inflight"] == [pending, accepted]
    assert state["budget_exhausted"] is False


@pytest.mark.parametrize("pending", [{"idx": 1, "exprs": ["open", "close"]}, {"idx": 1}])
def test_budget_tail_waits_when_pending_charge_cannot_be_covered(monkeypatch, pending):
    state = make_state(inflight=[pending], batch_idx=2)
    monkeypatch.setattr(fill.budget, "get_state", lambda: SimpleNamespace(current_remaining=lambda: 2))
    monkeypatch.setattr(fill, "ingest_probe_requests", lambda _: None)
    calls = install_generator(monkeypatch, [])

    fill.fill_slots(None, state, None, max_concurrent=8)

    assert calls == []
    assert state["inflight"] == [pending]


def test_explorer_resumes_after_budget_reset_with_an_accepted_job(monkeypatch):
    pending = {"idx": 1, "exprs": ["open"]}
    state = make_state(inflight=[pending], budget_exhausted=True, concurrent=False)
    monkeypatch.setattr(loop, "_initial_state", lambda: state)
    monkeypatch.setattr(loop, "_startup_checks", lambda *_: None)
    monkeypatch.setattr(loop, "recover_reattached", lambda *_: None)
    monkeypatch.setattr(loop, "poll_inflight", lambda *_: 0)
    monkeypatch.setattr(loop, "drop_stale", lambda *_: None)
    monkeypatch.setattr(loop, "periodic_maintenance", lambda *_: None)
    monkeypatch.setattr(loop, "error_paused", lambda _: False)
    monkeypatch.setattr(loop, "sleep_after_pass", lambda _: None)
    monkeypatch.setattr(loop.budget, "is_exhausted", lambda: False)

    def stop_after_admission(session, current_state, conn, max_concurrent):
        assert current_state["inflight"] == [pending]
        assert current_state["budget_exhausted"] is False
        raise KeyboardInterrupt

    monkeypatch.setattr(loop, "fill_slots", stop_after_admission)
    with pytest.raises(KeyboardInterrupt):
        loop.run_explore_loop(None, None)
