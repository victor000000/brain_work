"""Startup recovery resumes unfinished parents, including partially stored batches."""

import time
from unittest.mock import MagicMock

from core import reconciliation
from runner import poll_batch as pb
from runner.explore_loop.reattach import (
    REATTACH_MAX_AGE_SEC,
    find_orphan_batches,
    reattach_orphans,
)
from storage.store_sim import store_sim
from tests.test_runner_fixes.helpers import FakeResponse, batch_settings
from tests.test_runner_fixes.test_reattach_helpers import parent, ts


def test_orphan_found_with_reconstructed_location(conn):
    now = time.time()
    parent(conn, "P1", 7, ts(now))

    batches = find_orphan_batches(conn, limit=8, now=now)

    assert [b["pid"] for b in batches] == ["P1"]
    b = batches[0]
    assert b["loc"] == "https://api.worldquantbrain.com/simulations/P1"
    assert b["idx"] == 7
    assert b["exprs"] == ["rank(x)"]
    assert b["settings"]["region"] == "USA"
    assert b["reattached"] is True


def test_completed_child_with_missing_alpha_keeps_parent_recoverable(conn):
    now = time.time()
    parent(conn, "P1", 1, ts(now))
    store_sim(conn, "C1", "P1", 1, "rank(x)", "USA", "TOP3000", 1, "COMPLETE", "A1", None, batch_settings(), ts(now))

    assert [b["pid"] for b in find_orphan_batches(conn, limit=8, now=now)] == ["P1"]


def test_partially_stored_batch_is_recovered_and_finished(conn, monkeypatch):
    now = time.time()
    exprs = ("rank(x)", "rank(y)")
    parent(conn, "P1", 1, ts(now), exprs=exprs)
    store_sim(conn, "C1", "P1", 1, exprs[0], "USA", "TOP3000", 1, "COMPLETE", "A1", None, batch_settings(), ts(now))
    conn.execute(
        "INSERT INTO alpha_results (alpha_id, sim_id, expression, region) VALUES ('A1', 'C1', ?, 'USA')",
        (exprs[0],),
    )
    conn.commit()

    batches = find_orphan_batches(conn, limit=8, now=now)
    assert len(batches) == 1, "one fetched child must not strand the rest of its batch"

    bodies = {
        "simulations/P1": {"children": ["C1", "C2"]},
        "simulations/C1": {"status": "COMPLETE", "alpha": "A1"},
        "simulations/C2": {"status": "COMPLETE", "alpha": "A2"},
        "alphas/A1": {"id": "A1", "is": {"sharpe": 1.0}, "status": "UNSUBMITTED"},
        "alphas/A2": {"id": "A2", "is": {"sharpe": 2.0}, "status": "UNSUBMITTED"},
    }
    session = MagicMock()
    session.get.side_effect = lambda url, **kwargs: FakeResponse(json_data=bodies[url.split(".com/")[1]])
    monkeypatch.setattr("runner.poll_children.time.sleep", lambda *_: None)

    assert pb.poll_batch(session, batches[0], conn) is True
    assert conn.execute("SELECT alpha_id, expression FROM alpha_results ORDER BY alpha_id").fetchall() == [
        ("A1", exprs[0]),
        ("A2", exprs[1]),
    ]
    assert conn.execute("SELECT status FROM simulations WHERE sim_id='P1'").fetchone() == ("COMPLETE",)


def test_stored_alpha_excludes_parent(conn):
    now = time.time()
    parent(conn, "P1", 1, ts(now))
    conn.execute(
        "INSERT INTO alpha_results (alpha_id, sim_id, expression, region, universe, delay, status) "
        "VALUES ('A1', 'P1', 'rank(x)', 'USA', 'TOP3000', 1, 'UNSUBMITTED')"
    )
    conn.commit()

    assert find_orphan_batches(conn, limit=8, now=now) == []


def test_stale_and_terminal_parents_excluded(conn):
    now = time.time()
    parent(conn, "OLD", 1, ts(now - REATTACH_MAX_AGE_SEC - 60))
    parent(conn, "DONE", 2, ts(now), status="COMPLETE")

    assert find_orphan_batches(conn, limit=8, now=now) == []


def test_older_durable_probe_recovers_its_original_parent(conn):
    now = time.time()
    parent(conn, "PROBE", 1, ts(now - 25 * 3600))
    parent(conn, "ORDINARY", 2, ts(now - 25 * 3600))
    conn.execute(
        "INSERT INTO probe_batches (probe_id, expressions, settings, template_tags, state, parent_id, created_at) "
        "VALUES ('probe', '[]', '{}', '[]', 'SUBMITTED', 'PROBE', ?)",
        (ts(now - 25 * 3600),),
    )

    assert [b["pid"] for b in find_orphan_batches(conn, limit=8, now=now)] == ["PROBE"]


def test_explicit_live_handle_recovers_only_matching_old_parent(conn, monkeypatch):
    now = time.time()
    old = ts(now - REATTACH_MAX_AGE_SEC - 60)
    parent(conn, "VERIFIED", 1, old)
    parent(conn, "UNVERIFIED", 2, old)
    parent(conn, "DONE", 3, old, status="COMPLETE")
    parent(conn, "RECENT", 4, ts(now))
    monkeypatch.setenv("BRAIN_REATTACH_PARENTS", "VERIFIED DONE VERIFIED")

    batches = reattach_orphans(conn, limit=2, now=now)
    assert [batch["pid"] for batch in batches] == ["VERIFIED", "RECENT"]
    assert [batch["pid"] for batch in reattach_orphans(conn, limit=1, now=now)] == ["VERIFIED"]


def test_parents_in_reconciliation_do_not_consume_recovery_slots(conn):
    now = time.time()
    parent(conn, "LIVE", 1, ts(now - 60))
    for index, reason in enumerate((reconciliation.REASON_GONE, reconciliation.REASON_UNREADABLE), start=2):
        parent_id = f"HELD{index}"
        parent(conn, parent_id, index, ts(now))
        reconciliation.add({"key": f"{parent_id}:{index}", "parent": parent_id, "reason": reason})

    assert [b["pid"] for b in find_orphan_batches(conn, limit=1, now=now)] == ["LIVE"]


def test_newest_first_and_limit(conn):
    now = time.time()
    parent(conn, "P1", 1, ts(now - 10))
    parent(conn, "P2", 2, ts(now - 5))
    parent(conn, "P3", 3, ts(now))

    batches = find_orphan_batches(conn, limit=2, now=now)

    assert [b["pid"] for b in batches] == ["P3", "P2"]
