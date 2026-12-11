"""The orphan scan's SQL: find parent rows still worth re-attaching.

Split out of `runner/explore_loop/reattach_scan.py` (itself split from
`runner/explore_loop/reattach.py`), which re-exports `query_orphan_rows`.
"""

import time

from core import reconciliation
from runner.explore_loop.constants import elog

# Stored timestamps are written by the submit path as text.
_TS_FORMAT = "%Y-%m-%d %H:%M:%S UTC"


def query_orphan_rows(conn, limit, max_age_sec, now, known_live_parents=()):
    """SELECT the SUBMITTED parents that are still re-attachable.

    A parent qualifies when it is still SUBMITTED, has not stored a single-sim
    alpha, and either falls inside the generic staleness window or has a
    durable SUBMITTED probe receipt or is an explicitly verified handle.
    The reconciliation ledger identifies parents already removed from active
    polling. Completed children do not
    exclude a multi-sim parent because a restart can interrupt result storage.

    Explicit handles first, then most recent, capped at `limit`. An unreadable
    scan yields no rows so the caller can continue startup.
    """
    cutoff = time.strftime(_TS_FORMAT, time.gmtime(now - max_age_sec))
    known_live_parents = list(known_live_parents)
    reconciled_parents = [
        entry["parent"]
        for entry in reconciliation.load()
        if isinstance(entry, dict)
        and isinstance(entry.get("parent"), str)
        and entry.get("reason") in (reconciliation.REASON_GONE, reconciliation.REASON_UNREADABLE)
    ]
    try:
        return conn.execute(
            """
            SELECT s.sim_id, s.batch_idx, s.region, s.universe, s.delay,
                   s.expression, s.raw_settings, s.completed_at
              FROM simulations AS s
             WHERE s.status = 'SUBMITTED'
               AND s.parent_id IS NULL
               AND s.completed_at IS NOT NULL
               AND NOT list_contains(?::VARCHAR[], s.sim_id)
               AND (
                     s.completed_at >= ?
                     OR list_contains(?::VARCHAR[], s.sim_id)
                     OR EXISTS (
                           SELECT 1 FROM probe_batches AS p
                            WHERE p.parent_id = s.sim_id AND p.state = 'SUBMITTED'
                        )
                   )
               AND NOT EXISTS (
                     SELECT 1 FROM alpha_results AS a WHERE a.sim_id = s.sim_id
                   )
             ORDER BY list_contains(?::VARCHAR[], s.sim_id) DESC, s.rowid DESC
             LIMIT ?
            """,
            (reconciled_parents, cutoff, known_live_parents, known_live_parents, limit),
        ).fetchall()
    except Exception as e:
        elog.warning("Re-attach scan failed: %s", e)
        return []
