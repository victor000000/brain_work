"""Prevent cross-dataset probes before queue writes or native transport."""

import pytest

from core.db import connect, init_tables
from runner import probe_validation
from runner.probe_dataset_scope import validate_atom_datasets
from runner.probe_queue_store import enqueue_probe
from runner.settings_factory import make_settings


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(
        probe_validation,
        "target_pools",
        lambda *a: ({"close", "volume", "other", "pv20_usd_fx_conversion_return_1573"}, set(), {"industry"}),
    )
    monkeypatch.setattr(probe_validation, "load_operator_names", lambda *a: {"rank", "group_rank"})
    with connect(":memory:") as conn:
        init_tables(conn)
        conn.execute(
            "CREATE TABLE data_fields (id TEXT, dataset_id TEXT, type TEXT, region TEXT, universe TEXT, delay INT)"
        )
        conn.executemany(
            "INSERT INTO data_fields VALUES (?,?,?,'USA','TOP3000',1)",
            [
                ("close", "pv1", "MATRIX"),
                ("volume", "pv1", "MATRIX"),
                ("pv20_usd_fx_conversion_return_1573", "pv1", "MATRIX"),
                ("other", "pv2", "MATRIX"),
                ("industry", "classifiers", "GROUP"),
            ],
        )
        yield conn


def settings(python=False):
    result = make_settings("USA", "TOP3000", 1, neutralization="MARKET", decay=0, truncation=0.08)
    if python:
        result.update(language="PYTHON", lookback=5)
        for key in ("unitHandling", "nanHandling"):
            result.pop(key, None)
    return result


def test_multiple_values_one_dataset_and_group_partition_are_allowed(db):
    owner, inserted = enqueue_probe(db, ["a=close/volume; group_rank(a,industry)"], settings(), ["atom:test"])
    assert inserted
    assert db.execute("SELECT state FROM probe_batches WHERE probe_id=?", [owner]).fetchone()[0] == "PENDING"


def test_known_fx_field_is_rejected_even_in_same_numeric_dataset(db):
    with pytest.raises(ValueError, match="out-of-scope numeric inputs: pv20_usd_fx_conversion_return_1573"):
        enqueue_probe(db, ["rank(close/pv20_usd_fx_conversion_return_1573)"], settings(), ["atom:test"])
    assert db.execute("SELECT COUNT(*) FROM probe_batches").fetchone()[0] == 0


@pytest.mark.parametrize("expression", ["rank(close/other)", "a=other; b=close/a; rank(b)"])
def test_cross_dataset_direct_or_bound_is_rejected_before_enqueue(db, expression):
    with pytest.raises(ValueError, match="requires one dataset"):
        enqueue_probe(db, [expression], settings(), ["atom:test"])
    assert db.execute("SELECT COUNT(*) FROM probe_batches").fetchone()[0] == 0


@pytest.mark.parametrize("dataset", [None, "", "   ", "pv2"])
def test_missing_or_conflicting_exact_cell_metadata_is_not_inferred(db, dataset):
    db.execute("INSERT INTO data_fields VALUES ('close',?,'MATRIX','USA','TOP3000',1)", [dataset])
    with pytest.raises(ValueError, match="missing or ambiguous"):
        validate_atom_datasets(db, ["close"], "USA", "TOP3000", 1)


def test_other_cell_cannot_supply_missing_identity(db):
    db.execute("UPDATE data_fields SET universe='TOP1000' WHERE id='close'")
    with pytest.raises(ValueError, match="missing or ambiguous"):
        validate_atom_datasets(db, ["close"], "USA", "TOP3000", 1)


def test_vector_dependency_counts_and_duplicate_same_dataset_rows_are_safe(db):
    db.execute("INSERT INTO data_fields VALUES ('v','pv2','VECTOR','USA','TOP3000',1)")
    db.execute("INSERT INTO data_fields VALUES ('close','pv1','MATRIX','USA','TOP3000',1)")
    assert validate_atom_datasets(db, ["close", "volume"], "USA", "TOP3000", 1) == "pv1"
    with pytest.raises(ValueError, match="requires one dataset"):
        validate_atom_datasets(db, ["close", "v"], "USA", "TOP3000", 1)


@pytest.mark.parametrize("second,allowed", [("volume", True), ("other", False)])
def test_python_declared_dependencies_use_same_metadata_gate(db, second, allowed):
    source = f'''from brain.alphas import alpha
@alpha(data=["close", "{second}"], store=[])
def signal(data, store):
    return data.close[-1] / data.{second}[-1]
'''
    if allowed:
        assert enqueue_probe(db, [source], settings(True), ["atom:python"])[1]
    else:
        with pytest.raises(ValueError, match="requires one dataset"):
            enqueue_probe(db, [source], settings(True), ["atom:python"])
        assert db.execute("SELECT COUNT(*) FROM probe_batches").fetchone()[0] == 0


def test_batch_can_contain_separate_atom_sources_from_different_datasets(db):
    assert enqueue_probe(db, ["rank(close)", "rank(other)"], settings(), ["atom:a", "atom:b"])[1]


def test_dispatch_rechecks_changed_metadata_without_post_or_uncertain_owner_reset(db, monkeypatch):
    from runner import probe_queue
    from runner.probe_queue_store import set_probe_state

    monkeypatch.setattr(probe_queue.budget, "is_exhausted", lambda: False)
    uncertain = enqueue_probe(db, ["rank(other)"], settings(), ["atom:uncertain"])[0]
    set_probe_state(db, uncertain, "UNCERTAIN", error="original acceptance unknown")
    selected = enqueue_probe(db, ["rank(close/volume)"], settings(), ["atom:selected"])[0]
    db.execute("UPDATE data_fields SET dataset_id='pv2' WHERE id='volume'")

    class NoTransport:
        def __getattr__(self, name):
            pytest.fail(f"Invalid ATOM source reached transport: {name}")

    assert probe_queue.submit_queued_probe(NoTransport(), db, 1, probe_id=selected) == (True, None)
    rows = dict(db.execute("SELECT probe_id,state FROM probe_batches").fetchall())
    assert rows == {selected: "INVALID", uncertain: "UNCERTAIN"}
    assert db.execute("SELECT error_message FROM probe_batches WHERE probe_id=?", [uncertain]).fetchone() == (
        "original acceptance unknown",
    )
