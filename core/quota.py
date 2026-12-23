"""One owner for quota state (design 2026-11-05, P1).

Two failures motivated this module:

1. **A clock estimate overrode a real rejection.** The runner and several scripts
   assumed the simulation allowance resets at 04:00 UTC. The platform's own
   `budget.log` carries reset epoch 1793854799, which is 2026-11-05 04:59:59 UTC
   (DST-consistent). Dispatching at 04:00 was refused every time. A local
   estimate must never be able to say "it should be fine now" over a recorded
   refusal.

2. **Nothing persisted the refusal.** Each process re-derived quota state from
   scratch, so a 429 in one place was invisible to the next.

The contract: `observe_response` records what the platform actually said, with a
timestamp and the header it came from. `may_dispatch` answers only from that
record. When a refusal carries no reset information, the backoff grows and is
still enforced - absence of evidence is not evidence of capacity.
"""

from __future__ import annotations

import json
import logging
import math
import time
from datetime import UTC
from email.utils import parsedate_to_datetime
from pathlib import Path

_log = logging.getLogger(__name__)

DEFAULT_PATH = Path("brain_logs/quota_state.json")

# First wait when the platform refuses without telling us for how long.
BASE_BACKOFF_SEC = 60
MAX_BACKOFF_SEC = 3600

QUOTA_DETAILS = (
    "DAILY_SIMULATION_LIMIT_EXCEEDED",
    "CONCURRENT_SIMULATION_LIMIT_EXCEEDED",
)


def _valid_epoch(value):
    """Only persist deadlines we can render in may_dispatch."""
    try:
        time.gmtime(value)
    except (ValueError, OverflowError, OSError):
        return False
    return True


def _retry_after(headers, now):
    """Seconds from a Retry-After header (int or HTTP date), else None."""
    raw = (headers or {}).get("Retry-After")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = float(text)
    except (TypeError, ValueError):
        pass
    else:
        return max(value, 0.0) if math.isfinite(value) and _valid_epoch(now + max(value, 0.0)) else None
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(when.timestamp() - now, 0.0)


def _reset_epoch(headers):
    """Absolute reset epoch from X-RateLimit-Reset, else None."""
    raw = (headers or {}).get("X-RateLimit-Reset")
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    # A small value is a duration, not an epoch.
    return value if value > 10_000_000 and _valid_epoch(value) else None


def load(path=DEFAULT_PATH):
    """Read the persisted quota state, or an empty state when absent."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save(state, path=DEFAULT_PATH):
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(state, indent=1), encoding="utf-8")
    except Exception as exc:
        _log.warning("could not persist quota state to %s: %s", path, exc)


def observe_response(status, headers=None, body="", *, prev=None, now=None, path=None):
    """Fold one response into the quota state and return it.

    A non-429 clears the block: the platform served us, which is the only
    evidence of capacity that exists.
    """
    now = time.time() if now is None else now
    prev = dict(prev or {})
    state = {
        "last_status": status,
        "last_body": str(body)[:200],
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "observed_epoch": now,
    }
    if status != 429:
        state.update({"blocked_until": None, "source": None, "strikes": 0})
        if path is not None:
            save(state, path)
        return state

    retry = _retry_after(headers, now)
    reset = _reset_epoch(headers)
    strikes = int(prev.get("strikes") or 0) + 1
    if retry is not None:
        blocked_until, source = now + retry, "retry_after"
    elif reset is not None:
        blocked_until, source = reset, "x_ratelimit_reset"
    else:
        # No reset information: back off, and keep backing off on repeats.
        wait = min(BASE_BACKOFF_SEC * (2 ** (strikes - 1)), MAX_BACKOFF_SEC)
        blocked_until, source = now + wait, "no_reset_information"
    state.update({"blocked_until": blocked_until, "source": source, "strikes": strikes})
    if path is not None:
        save(state, path)
    return state


def may_dispatch(state=None, *, now=None, path=DEFAULT_PATH):
    """(allowed, reason) decided only from what the platform told us."""
    state = load(path) if state is None else state
    now = time.time() if now is None else now
    until = state.get("blocked_until")
    if not until:
        return True, "no recorded refusal"
    if now >= float(until):
        return True, "recorded block expired"
    return False, (
        f"refused by platform until {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(float(until)))} "
        f"(source={state.get('source')}, strikes={state.get('strikes')})"
    )


def note_quota_body(body):
    """True when a response body names a simulation allowance refusal."""
    text = str(body or "").upper()
    return any(detail in text for detail in QUOTA_DETAILS)
