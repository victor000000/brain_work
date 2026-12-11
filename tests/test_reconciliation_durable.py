"""Durable reconciliation (design 2026-11-05, P1).

A job the platform has forgotten must leave active polling, be retained across
restarts, and be resolved only on evidence - never cancelled on age or a
stationary progress figure.
"""

from core import reconciliation


def _entry(**kw):
    base = {"key": "PID1:7", "batch_idx": 7, "parent": "PID1", "region": "USA", "universe": "TOP3000"}
    base.update(kw)
    return base


def test_add_then_pending(tmp_path):
    p = tmp_path / "q.json"
    reconciliation.add(_entry(reason=reconciliation.REASON_GONE), path=p)
    pending = reconciliation.pending(path=p)
    assert len(pending) == 1
    assert pending[0]["key"] == "PID1:7"
    assert pending[0]["reason"] == "http_404"
    assert pending[0]["added_at"] and pending[0]["updated_at"]


def test_add_is_idempotent_on_key(tmp_path):
    p = tmp_path / "q.json"
    reconciliation.add(_entry(), path=p)
    reconciliation.add(_entry(age_sec=99), path=p)
    pending = reconciliation.pending(path=p)
    assert len(pending) == 1, "a restart must not duplicate the same owner"
    assert pending[0]["age_sec"] == 99


def test_resolution_requires_evidence_and_removes_only_that_key(tmp_path):
    p = tmp_path / "q.json"
    reconciliation.add(_entry(key="A:1"), path=p)
    reconciliation.add(_entry(key="B:2"), path=p)
    removed = reconciliation.resolve("A:1", evidence={"result": "fetched"}, path=p)
    assert removed["key"] == "A:1"
    assert reconciliation.keys(path=p) == ["B:2"]


def test_a_missing_file_is_an_empty_ledger(tmp_path):
    assert reconciliation.pending(path=tmp_path / "absent.json") == []


def test_an_entry_without_a_key_is_rejected(tmp_path):
    import pytest

    with pytest.raises(ValueError):
        reconciliation.add({"region": "USA"}, path=tmp_path / "q.json")


def test_a_404_stops_polling_and_is_retained(tmp_path, monkeypatch):
    """The production stall: 404 was treated as 'still running' forever."""
    from runner import poll_batch_pace

    monkeypatch.setattr(reconciliation, "DEFAULT_PATH", tmp_path / "q.json")
    monkeypatch.setattr(poll_batch_pace, "reconciliation", reconciliation)

    class R:
        status_code = 404
        headers = {}

    info = {"idx": 7, "pid": "PID1", "settings": {"region": "USA", "universe": "TOP3000"}}
    done = poll_batch_pace._note_not_200(info, R(), age=3600)
    assert done is True, "a 404 must leave active polling"
    assert info.get("needs_reconciliation") is True
    assert info.get("failed") is True, "the incident breaker must see a failure"
    keys = reconciliation.keys(path=tmp_path / "q.json")
    assert keys == ["PID1:7"]


def test_a_500_keeps_polling(tmp_path, monkeypatch):
    from runner import poll_batch_pace

    monkeypatch.setattr(reconciliation, "DEFAULT_PATH", tmp_path / "q.json")

    class R:
        status_code = 500
        headers = {}

    info = {"idx": 8, "pid": "PID1", "settings": {"region": "USA", "universe": "TOP3000"}}
    assert poll_batch_pace._note_not_200(info, R(), age=100) is False
    assert reconciliation.keys(path=tmp_path / "q.json") == []
