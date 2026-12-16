"""Selected GET observers retain error evidence without releasing ownership."""

import json
from unittest.mock import MagicMock

import pytest

from core.db import connect, init_tables
from storage.store_sim import store_sim
from tests.test_runner_fixes.helpers import FakeResponse, batch_settings
from tools.submit_selected_probe import poll_selected


def seed(db):
    expressions = json.dumps(["rank(x)"])
    settings = batch_settings()
    db.execute(
        "INSERT INTO probe_batches(probe_id,expressions,settings,template_tags,state,parent_id,created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ["owner", expressions, json.dumps(settings), '["fixed"]', "SUBMITTED", "P1", "2020-01-01"],
    )
    store_sim(
        db,
        "P1",
        None,
        1,
        expressions,
        "USA",
        "TOP3000",
        1,
        "SUBMITTED",
        None,
        None,
        settings,
        None,
        submitted_at="2020-01-01 00:00:00 UTC",
    )


def session(response):
    result = MagicMock()
    result.get.return_value = response
    return result


def error_response():
    return FakeResponse(200, json_data={"status": "ERROR", "message": "native execution failed"})


def test_error_observations_survive_connection_reopen_without_post(tmp_path):
    target = str(tmp_path / "observer.duckdb")
    db = connect(target)
    init_tables(db)
    seed(db)
    first_session = session(error_response())
    first = poll_selected(first_session, db, "owner")
    assert first["stored_status"] == "SUBMITTED" and first["error_strikes"] == 1
    db.close()

    db = connect(target)
    second_session = session(error_response())
    second = poll_selected(second_session, db, "owner")
    assert second["poll_complete"] is True and second["stored_status"] == "ERROR"
    assert db.execute("SELECT state,parent_id FROM probe_batches").fetchall() == [("SUBMITTED", "P1")]
    assert db.execute("SELECT expression FROM simulations WHERE sim_id='P1'").fetchone() == ('["rank(x)"]',)
    assert len(db.execute("SELECT * FROM sim_errors WHERE sim_id='P1'").fetchall()) == 1
    second_session.get.reset_mock()
    assert poll_selected(second_session, db, "owner")["stored_status"] == "ERROR"
    second_session.get.assert_not_called()
    first_session.post.assert_not_called()
    second_session.post.assert_not_called()
    db.close()


@pytest.mark.parametrize("body", [{}, {"status": "COMPLETE"}])
def test_missing_result_remains_unresolved_across_observer_calls(conn, body):
    seed(conn)
    caller = session(FakeResponse(200, json_data=body))
    for _ in range(5):
        result = poll_selected(caller, conn, "owner")
        assert result["stored_status"] == "SUBMITTED" and not result["poll_complete"]
    assert (
        conn.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='sim_errors'").fetchone()[0] == 0
    )
    caller.post.assert_not_called()


def test_progress_resets_prior_failure_observation(conn):
    seed(conn)
    caller = session(error_response())
    assert poll_selected(caller, conn, "owner")["error_strikes"] == 1
    caller.get.return_value = FakeResponse(200, json_data={"progress": 0.2}, headers={"Retry-After": "5"})
    assert poll_selected(caller, conn, "owner")["error_strikes"] == 0
    caller.get.return_value = error_response()
    assert poll_selected(caller, conn, "owner")["stored_status"] == "SUBMITTED"
    assert poll_selected(caller, conn, "owner")["stored_status"] == "ERROR"
    caller.post.assert_not_called()


def test_persisted_state_cannot_be_attached_to_another_parent(conn):
    seed(conn)
    caller = session(error_response())
    poll_selected(caller, conn, "owner")
    conn.execute("UPDATE selected_probe_poll_state SET parent_id='other'")
    caller.get.reset_mock()
    with pytest.raises(ValueError, match="owned parent"):
        poll_selected(caller, conn, "owner")
    caller.get.assert_not_called()
