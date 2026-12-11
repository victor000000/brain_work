"""Decide whether a finished-without-result body writes the batch off.

Split out of `runner/poll_batch.py`, which re-exports `_write_off_no_result`.
"""

import logging

from core.log import get_file_logger
from runner.poll_batch_errors import _ERROR_STATUSES, MIN_ERROR_AGE_SEC, _record_batch_error

plog = get_file_logger("poll")
log = logging.getLogger("brain")


def _write_off_no_result(conn, info, data, status, children, alpha_id, age, now) -> bool | None:
    """Write off a no-result body; True terminal, False re-poll, None other.

    None means the body carries a result (children or an alpha) and the caller
    should keep going down the normal completion path.
    """
    # Even explicit ERROR labels can appear briefly while a young request's
    # artifacts are being created. Keep the existing age/repeated-observation
    # guard, but only apply it to explicit failure verdicts, never missing data.
    #
    # `not children` guards the ERROR status: the platform labels a multi-sim
    # parent ERROR while still listing its children, and those children are
    # fetched separately and carry the real result. Writing the batch off on
    # the parent's label alone discards simulations the budget has already
    # paid for — measured 2026-10-06, 13 of 25 written-off batches still had
    # their 10 children under the ERROR parent. An alpha ID also provides an
    # artifact to fetch before deciding the outcome.
    if children or alpha_id:
        return None
    # Missing artifacts, an empty body or a COMPLETE label without a result do
    # not prove failure, however old the request is. Preserve its owner until
    # an actual terminal verdict or retrievable artifact resolves it.
    if status not in _ERROR_STATUSES:
        info.pop("error_strikes", None)
        return False
    if age < MIN_ERROR_AGE_SEC:
        plog.debug(
            "B%d: no-result body (status=%s) age=%.0fs < %ds — re-polling",
            info["idx"],
            status or "NONE",
            age,
            MIN_ERROR_AGE_SEC,
        )
        return False
    strikes = info.get("error_strikes", 0) + 1
    info["error_strikes"] = strikes
    if strikes < 2:
        plog.warning(
            "B%d: no-result body (status=%s) strike %d — re-polling",
            info["idx"],
            status or "NONE",
            strikes,
        )
        return False
    msg = data.get("message") or data.get("detail") or f"simulation finished without result (status={status or 'NONE'})"
    _record_batch_error(conn, info, str(msg), now)
    plog.error("B%d done (error): %s age=%.0fs", info["idx"], str(msg)[:160], age)
    log.error("B%d error: %s", info["idx"], str(msg)[:120])
    # Marks the batch for the incident breaker (see explore_loop/error_breaker).
    info["failed"] = True
    return True
