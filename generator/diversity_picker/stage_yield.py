"""Stage-aware cell reward (design 2026-11-05, P1).

The picker multiplied the pyramid gap by a *headline* yield posterior, so a cell
that produced many alphas scored well even when none of them survived the gates.
The design replaces that with measured funnel stages:

    requested -> terminal -> admissible -> native-qualified -> accepted

`admissible` means the alpha''s recorded categories are inside the research scope
(pv/option only). `native-qualified` means a check summary exists with no failing
check. `accepted` means the platform took it.

Two consequences the design asks for explicitly:

* **Completed cells need a portfolio question.** A cell already holding its
  three alphas keeps a share through the picker''s filled-cell floor, not through
  a fabricated yield.
* **Unseen cells retain bounded exploration.** A cell with no history gets the
  prior mean, never zero, so it cannot be starved out of the draw.

Everything here degrades to the prior when the tables are missing: the picker
must never fail because a fresh database has no summaries yet.
"""

from __future__ import annotations

# Smoothing: an unseen cell sits at the prior mean rather than 0 or 1.
PRIOR_ACCEPTED = 0.02
PRIOR_WEIGHT = 20.0

IN_SCOPE_CATEGORIES = ("pv", "option")


def _in_scope_categories(raw):
    """True when a stored `pyramid_categories` JSON list is entirely in scope."""
    text = str(raw or "")
    if not text:
        return False
    try:
        import json

        cats = json.loads(text)
    except Exception:
        return False
    if not cats:
        return False
    return all(str(c).split("-", 1)[0] in IN_SCOPE_CATEGORIES for c in cats)


def cell_funnel(conn):
    """Measured funnel per (region, delay).

    Returns {cell: {requested, terminal, admissible, qualified, accepted}}.
    Missing tables yield an empty dict; callers fall back to the prior.
    """
    try:
        rows = conn.execute(
            """
            SELECT region, delay, pyramid_categories, status,
                   (SELECT COUNT(*) FROM alpha_check_summary s
                     WHERE s.alpha_id = a.alpha_id AND s.fail_count = 0) AS qualified
            FROM alpha_results a
            """
        ).fetchall()
    except Exception:
        return {}
    out = {}
    for region, delay, cats, status, qualified in rows:
        cell = (region, delay)
        rec = out.setdefault(cell, {"requested": 0, "terminal": 0, "admissible": 0, "qualified": 0, "accepted": 0})
        rec["requested"] += 1
        if status in ("SUBMITTED", "REJECTED"):
            rec["terminal"] += 1
        if _in_scope_categories(cats):
            rec["admissible"] += 1
        if qualified:
            rec["qualified"] += 1
        if status == "SUBMITTED":
            rec["accepted"] += 1
    return out


def stage_rate(funnel, cell):
    """Smoothed accepted-per-requested rate for one cell.

    Blends the measured rate with the prior so a cell with one unlucky draw
    cannot be zeroed out, and an unseen cell gets the prior mean.
    """
    rec = (funnel or {}).get(cell)
    if not rec or not rec.get("requested"):
        return PRIOR_ACCEPTED
    accepted = rec.get("accepted", 0)
    return (accepted + PRIOR_ACCEPTED * PRIOR_WEIGHT) / (rec["requested"] + PRIOR_WEIGHT)


def describe(funnel):
    """Human-readable funnel by cell, for the design''s reporting requirement."""
    lines = []
    for cell in sorted(funnel or {}):
        r = funnel[cell]
        lines.append(
            "{}/d{}: requested={requested} terminal={terminal} admissible={admissible} "
            "qualified={qualified} accepted={accepted}".format(cell[0], cell[1], **r)
        )
    return "\n".join(lines)
