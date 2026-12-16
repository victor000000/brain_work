"""A campaign can narrow new simulations while existing owners remain recoverable."""

import random

import pytest

from core.db import connect, init_tables
from generator.diversity_picker.pyramid3 import pyramid3_weighted_pick
from runner.explore_helpers.generate import generate_and_submit
from runner.explore_helpers.polish_queue import take_batch
from runner.explore_loop.reattach import find_orphan_batches
from runner.explorer_scope import configured_pyramids, field_categories
from runner.probe_queue_store import enqueue_probe, set_probe_state
from runner.settings_factory import make_settings
from runner.submit_batch import submit_batch
from tests.test_api_retry_helpers import FakeResponse, FakeSession, clean_budget  # noqa: F401
from tests.test_category_filter.conftest import make_target_conn
from tests.test_field_validation_pools import DDL, _field
from tests.test_python_probe_queue import SOURCE


@pytest.fixture
def catalog():
    conn = connect(":memory:")
    init_tables(conn)
    conn.executescript(DDL)
    conn.execute("INSERT INTO operators VALUES ('rank')")
    yield conn
    conn.close()


@pytest.mark.parametrize("value", ["", "USA/D1/pv,", "USA/D2/pv", "USA/D1/model", "ALL/D1/pv"])
def test_invalid_focus_admits_nothing(monkeypatch, value):
    monkeypatch.setenv("BRAIN_EXPLORER_PYRAMIDS", value)
    session = FakeSession([])
    with pytest.raises(ValueError, match="BRAIN_EXPLORER_PYRAMIDS"):
        generate_and_submit(session, None, 1)
    assert not session.calls


def test_focused_pick_uses_exact_pyramid_even_without_quarterly_score():
    usa, eur = ("USA", "TOP1000", 1), ("EUR", "TOP800", 1)
    rows = [("EUR", 1, "pv", 999), ("USA", 1, "pv", 999)]
    conn = make_target_conn(rows, [(*usa, "pv"), (*usa, "option-analytics"), (*eur, "pv")])
    try:
        assert pyramid3_weighted_pick(conn, [usa, eur], {("USA", 1, "option")}) == (usa, "option")
        assert pyramid3_weighted_pick(conn, [usa, eur], {("EUR", 0, "pv")}) == (None, None)
    finally:
        conn.close()


def _settings():
    return make_settings("USA", "TOP1000", 1, neutralization="SLOW", decay=5, truncation=0.05)


def _owner(conn, field):
    return enqueue_probe(conn, [f"rank({field})"], _settings(), ["test:focus"])[0]


def test_queue_skips_closed_owner_and_recovers_preexisting_parent(catalog, monkeypatch):
    _field(catalog, "close")
    _field(catalog, "volume")
    _field(catalog, "returns")
    _field(catalog, "option_iv", category="option-analytics")
    original = _owner(catalog, "volume")
    receipt = FakeResponse(201, {"Location": "/simulations/old"})
    assert generate_and_submit(FakeSession([receipt]), catalog, 0)["pid"] == "old"
    pending, uncertain, permitted = [_owner(catalog, k) for k in ("close", "returns", "option_iv")]
    set_probe_state(catalog, uncertain, "UNCERTAIN", error="retained for reconciliation")
    catalog.execute("UPDATE probe_batches SET created_at='earliest' WHERE probe_id=?", (pending,))
    catalog.execute("UPDATE probe_batches SET created_at='later' WHERE probe_id=?", (permitted,))
    monkeypatch.setenv("BRAIN_EXPLORER_PYRAMIDS", "USA/D1/option")
    session = FakeSession([FakeResponse(201, {"Location": "/simulations/new"})])
    assert generate_and_submit(session, catalog, 1)["pid"] == "new"
    assert len(session.calls) == 1
    states = dict(catalog.execute("SELECT probe_id,state FROM probe_batches").fetchall())
    assert states == {original: "SUBMITTED", pending: "PENDING", uncertain: "UNCERTAIN", permitted: "SUBMITTED"}
    assert {b["pid"] for b in find_orphan_batches(catalog, 64)} == {"old", "new"}


def test_transport_checks_entire_payload_before_post(catalog, monkeypatch):
    _field(catalog, "close")
    _field(catalog, "option_iv", category="option-analytics")
    monkeypatch.setenv("BRAIN_EXPLORER_PYRAMIDS", "USA/D1/option")
    session = FakeSession([])
    rejected = []
    assert (
        submit_batch(
            session,
            ["rank(option_iv)", "rank(close)"],
            _settings(),
            5,
            catalog,
            on_definitely_unsubmitted=lambda: rejected.append(True),
        )
        is None
    )
    assert rejected == [True] and not session.calls


def test_python_uses_actual_numeric_dependencies(catalog, monkeypatch):
    _field(catalog, "returns")
    monkeypatch.setenv("BRAIN_EXPLORER_PYRAMIDS", "USA/D1/option")
    settings = {**_settings(), "language": "PYTHON", "lookback": 59}
    settings.pop("unitHandling")
    settings.pop("nanHandling")
    session = FakeSession([FakeResponse(201, {"Location": "/simulations/python"})])
    assert submit_batch(session, [SOURCE], settings, 1, catalog) is None
    assert not session.calls
    monkeypatch.setenv("BRAIN_EXPLORER_PYRAMIDS", "USA/D1/pv")
    assert submit_batch(session, [SOURCE], settings, 2, catalog)["pid"] == "python"


def test_vector_only_pyramid_can_dispatch_a_valid_queued_probe(catalog, monkeypatch):
    _field(catalog, "option_volume", category="option-analytics", kind="VECTOR")
    catalog.execute("UPDATE data_fields SET region='IND', universe='TOP500', dataset_id='option1'")
    catalog.execute("INSERT INTO operators VALUES ('vec_avg')")
    settings = make_settings("IND", "TOP500", 1, neutralization="STATISTICAL", decay=5, truncation=0.05)
    enqueue_probe(catalog, ["rank(vec_avg(option_volume))"], settings, ["test:vector"])
    monkeypatch.setenv("BRAIN_EXPLORER_PYRAMIDS", "IND/D1/option")
    session = FakeSession([FakeResponse(201, {"Location": "/simulations/vector"})])
    assert generate_and_submit(session, catalog, 1)["pid"] == "vector"
    assert len(session.calls) == 1


def test_category_resolution_fails_closed_on_missing_or_conflicting_metadata(catalog):
    _field(catalog, "close")
    _field(catalog, "close", category="option-analytics")
    for fields in ({"close"}, {"absent"}):
        with pytest.raises(ValueError, match="missing or ambiguous"):
            field_categories(catalog, fields, "USA", "TOP1000", 1)


def test_refinement_skips_closed_sources_and_uses_permitted_destination(catalog, monkeypatch):
    from runner.explore_helpers import polish_cell

    _field(catalog, "close")
    _field(catalog, "option_iv", category="option-analytics")
    catalog.executemany(
        "INSERT INTO polish_candidates (alpha_id,expression,region,universe,delay,neutralization,created_at) "
        "VALUES (?,?,'USA','TOP1000',1,'SLOW','now')",
        [("first", "rank(close)"), ("second", "rank(option_iv)")],
    )
    monkeypatch.setenv("BRAIN_EXPLORER_PYRAMIDS", "USA/D1/option")
    monkeypatch.setattr(polish_cell, "cross_cell_target", lambda *a: ("EUR", "TOP800", 1))
    plan = take_batch(catalog, random.Random(12), 4, max_expressions=1, allowed_pyramids=configured_pyramids())
    assert (plan["region"], plan["delay"], plan["expressions"]) == ("USA", 1, ["rank(option_iv)"])
    assert dict(catalog.execute("SELECT alpha_id,attempts FROM polish_candidates").fetchall()) == {
        "first": 0,
        "second": 1,
    }
