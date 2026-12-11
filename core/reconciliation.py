"""Durable reconciliation ledger (design 2026-11-05, P1).

Why this exists
---------------
A job the platform has forgotten (HTTP 404 on its simulation handle) used to be
treated as "still running" forever: `_note_not_200` always returned False, so
the poll loop re-polled it every few seconds until the process was restarted -
and even the restart re-attached it, because reattachment only considers parents
younger than six hours. Two production stalls this week (B734, then B1281/B1022)
cost hours and needed a manual DELETE plus a restart.

The design's requirement is to separate *active polling* from *unresolved-owner
retention*: a slow/404/unknown job moves OUT of active polling, is retained
durably across restarts, stays visible as unresolved, and is resolved only by
evidence. Age or a stationary progress figure is never proof of death, so
nothing here cancels anything on a clock - it only stops paying poll traffic for
an answer the platform will not give.

The ledger is a JSON file so it survives a crash without touching the live
DuckDB that the runner owns.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

_log = logging.getLogger(__name__)

DEFAULT_PATH = Path("brain_logs/reconciliation_queue.json")

# Reasons a job leaves active polling.
REASON_GONE = "http_404"  # the platform no longer knows the handle
REASON_UNREADABLE = "unreadable"  # repeatedly answered without usable content


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def load(path=None):
    """All retained entries, oldest first. Never raises."""
    path = path or DEFAULT_PATH
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _save(entries, path):
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(entries, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except Exception as exc:
        _log.warning("could not persist reconciliation ledger to %s: %s", path, exc)


def add(entry, *, path=None):
    """Retain one unresolved owner. Idempotent on `key`.

    `entry` must carry a stable `key` (the batch index plus its parent id) so a
    restart cannot duplicate the same owner.
    """
    path = path or DEFAULT_PATH
    key = entry.get("key")
    if not key:
        raise ValueError("reconciliation entry needs a stable 'key'")
    entries = load(path)
    for existing in entries:
        if existing.get("key") == key:
            existing.update({k: v for k, v in entry.items() if v is not None})
            existing["updated_at"] = _now()
            _save(entries, path)
            return existing
    entry = dict(entry)
    entry.setdefault("added_at", _now())
    entry["updated_at"] = entry["added_at"]
    entries.append(entry)
    _save(entries, path)
    return entry


def resolve(key, *, evidence=None, path=None):
    """Remove an owner only on evidence (a fetched result, a definitive outcome)."""
    path = path or DEFAULT_PATH
    entries = load(path)
    kept, removed = [], None
    for e in entries:
        if e.get("key") == key:
            removed = e
            continue
        kept.append(e)
    if removed is not None:
        _save(kept, path)
    return removed


def pending(path=None):
    """The retained owners, for reporting and for retrying reconciliation."""
    return load(path)


def keys(path=None):
    return [e.get("key") for e in load(path)]
