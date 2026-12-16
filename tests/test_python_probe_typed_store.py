"""Typed persistence declarations are parsed, never executed by preflight."""

import pytest

from runner.python_probe_source import validate_python_source

SOURCE = """import numpy as np
from brain.alphas import alpha
@alpha(data=["returns"], store=[
    {"name":"cohorts", "dims":"xi", "extend":np.float32(0)},
    {"name":"counter", "dims":"x", "extend":np.int64(0)}
])
def signal(data, store):
    if store.cohorts is None:
        store.cohorts = np.zeros((6, data.returns.shape[1]), dtype=np.float32)
        store.counter = np.zeros(1, dtype=np.int64)
    store.counter[0] += 1
    return store.cohorts.mean(axis=0)
"""


def test_declared_typed_store_preserves_field_scope():
    assert validate_python_source(SOURCE, {"returns"}) == ("returns",)


@pytest.mark.parametrize("dtype", ["float32", "float64"])
def test_floating_missing_extension(dtype):
    source = SOURCE.replace("np.float32(0)", f"np.{dtype}(np.nan)")
    assert validate_python_source(source, {"returns"}) == ("returns",)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('"dims":"xi"', '"dims":"ii"'),
        ('"dims":"xi"', '"dims":make_dims()'),
        ('"name":"cohorts"', '"name":"_private"'),
        ('"name":"counter"', '"name":"cohorts"'),
        ('"name":"counter"', '"name":get_name()'),
        ('"extend":np.float32(0)', '"extend":0'),
        ('"extend":np.float32(0)', '"extend":np.nan'),
        ('"extend":np.float32(0)', '"extend":np.float32(1)'),
        ('"extend":np.float32(0)', '"extend":np.float32(False)'),
        ('"extend":np.float32(0)', '"extend":np.float32(__import__("os"))'),
        ('"extend":np.float32(0)', '"extend":np.float32(0, extra=True)'),
        ('"extend":np.float32(0)', '"extend":np.load("secret")'),
        ('"extend":np.int64(0)', '"extend":np.int64(np.nan)'),
        ('"name":"cohorts"', '["name"]:"cohorts"'),
        ('"dims":"xi",', '"dims":"xi", "extra":0,'),
        ("return store.cohorts.mean(axis=0)", "return store.undeclared"),
        ("return store.cohorts.mean(axis=0)", 'return getattr(store, "cohorts")'),
        ("return store.cohorts.mean(axis=0)", "alias=store\n    return alias.cohorts"),
        ("return store.cohorts.mean(axis=0)", "del store.cohorts\n    return data.returns[-1]"),
        ("store.counter", "store.cohorts"),
        ("data.returns.shape", "data.sales.shape"),
    ],
)
def test_unsupported_or_ambiguous_store_contract_rejected(before, after):
    with pytest.raises(ValueError):
        validate_python_source(SOURCE.replace(before, after), {"returns"})


def test_empty_store_cannot_hide_persistent_reads():
    source = """import numpy as np
from brain.alphas import alpha
@alpha(data=["returns"], store=[])
def signal(data, store):
    return data.returns[-1] + store.hidden
"""
    with pytest.raises(ValueError, match="declared persistent"):
        validate_python_source(source, {"returns"})


def test_typed_source_duplicate_preserves_uncertain_owner(monkeypatch):
    import json

    from core.db import connect, init_tables
    from runner import probe_validation
    from runner.probe_queue_store import enqueue_probe, set_probe_state
    from runner.settings_factory import make_settings

    monkeypatch.setattr(probe_validation, "validate_atom_datasets", lambda *a: "pv1")
    monkeypatch.setattr(probe_validation, "target_pools", lambda *args: ({"returns"}, set(), set()))
    config = make_settings("USA", "TOP3000", 1, neutralization="MARKET", decay=0, truncation=0.08)
    config.update(language="PYTHON", lookback=130)
    for key in ("unitHandling", "nanHandling"):
        config.pop(key, None)
    with connect(":memory:") as db:
        init_tables(db)
        owner, inserted = enqueue_probe(db, [SOURCE], config, ["typed:original"])
        assert inserted
        set_probe_state(db, owner, "UNCERTAIN", error="no receipt")
        assert enqueue_probe(db, ["# reformatted\n" + SOURCE], config, ["typed:renamed"]) == (owner, False)
        state, source = db.execute("SELECT state,expressions FROM probe_batches WHERE probe_id=?", [owner]).fetchone()
        assert state == "UNCERTAIN" and json.loads(source) == [SOURCE]


def test_state_variable_name_does_not_attribute_fundamental_category(monkeypatch):
    import importlib

    from storage.store_alpha import store_alpha
    from tests.test_storage.conftest import alpha_data, conn, settings

    module = importlib.import_module("storage.store_alpha")
    monkeypatch.setattr(module, "_FIELD_CAT_CACHE", {"returns": "pv", "sales": "fundamental"})
    source = SOURCE.replace("cohorts", "sales")
    db = conn()
    try:
        store_alpha(
            db,
            "typed_sim",
            source,
            "USA",
            "TOP3000",
            1,
            {**settings(), "language": "PYTHON", "lookback": 130},
            alpha_data("typed"),
        )
        assert db.execute("SELECT pyramid_categories FROM alpha_results WHERE alpha_id='typed'").fetchone() == (
            '["pv"]',
        )
    finally:
        db.close()
