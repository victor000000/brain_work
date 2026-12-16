"""Read staged probe plans, writer receipts, and optionally native results."""

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.auth import API_BASE, get_session
from core.log_config import LOG_DIR

ACCEPTED = re.compile(r"B(\d+): queued probe ([a-f0-9]{12}) accepted as parent ([A-Za-z0-9]+)")
NATIVE_ID = re.compile(r"[A-Za-z0-9]+")
STORED_ALPHA = re.compile(r"\bStoring alpha ([A-Za-z0-9]+) sim=([A-Za-z0-9]+)\s")


def read_plan(path, log_dir):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    request = log_dir / "probe_requests" / f"{digest}.plan.json"
    if request.read_bytes() != raw:
        raise ValueError(f"Intake payload differs from plan {path}")
    batches = json.loads(raw)["batches"]
    if any(batch["settings"]["language"] != "FASTEXPR" for batch in batches):
        raise ValueError("This observer compares Fast Expression probe plans")
    receipt_path = request.with_name(f"{digest}.receipt.json")
    receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
    report = {"plan": str(path), "sha256": digest, "state": "STAGED", "batches": []}
    if receipt is None:
        return report
    if receipt.get("plan_sha256") != digest:
        raise ValueError(f"Receipt digest differs from plan {path}")
    report["state"] = receipt["state"]
    if report["state"] == "REJECTED":
        report["error"] = receipt.get("error")
        return report
    if report["state"] != "APPLIED":
        raise ValueError(f"Unrecognized receipt state for {path}")
    for batch, entry in zip(batches, receipt["queue"], strict=True):
        identity = [sorted(batch["expressions"]), batch["settings"]]
        expected = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        if entry["probe_id"] != expected:
            raise ValueError(f"Receipt probe identity differs from plan {path}")
        report["batches"].append({"probe_id": expected, "expected": batch})
    return report


def find_parents(log_dir, prefixes):
    parents = {prefix: {} for prefix in prefixes}
    if not prefixes:
        return parents
    for path in sorted(log_dir.glob("submit.log*")):
        if not path.is_file():
            continue
        with path.open(errors="replace") as log:
            for line in log:
                match = ACCEPTED.search(line)
                if match and match[2] in parents:
                    parents[match[2]][match[3]] = int(match[1])
    return parents


def find_stored_alphas(log_dir, parent_ids):
    alphas = {parent_id: set() for parent_id in parent_ids}
    for path in sorted(log_dir.glob("simulate.log*")):
        if not path.is_file():
            continue
        with path.open(errors="replace") as log:
            for line in log:
                match = STORED_ALPHA.search(line)
                if match and match[2] in alphas:
                    alphas[match[2]].add(match[1])
    return alphas


def get_native(session, resource, identifier):
    if not isinstance(identifier, str) or not NATIVE_ID.fullmatch(identifier):
        raise ValueError(f"Unexpected native {resource} identifier")
    try:
        response = session.get(f"{API_BASE}/{resource}/{identifier}", timeout=(5, 20))
    except requests.RequestException as error:
        return {"http": None, "error": type(error).__name__}, {}
    observation = {"http": response.status_code, "retry_after": response.headers.get("Retry-After")}
    if response.status_code == 200 and response.content:
        try:
            data = response.json()
        except ValueError:
            observation["error"] = "invalid JSON"
        else:
            if isinstance(data, dict):
                return observation, data
    return observation, {}


def alpha_result(session, alpha_id, expected):
    transport, native = get_native(session, "alphas", alpha_id)
    result = {"id": alpha_id, **transport}
    if not native or transport.get("retry_after"):
        return result
    expressions = {
        expr.strip(): tag
        for expr, tag in zip(
            expected["expressions"],
            expected["template_tags"],
            strict=True,
        )
    }
    code = (native.get("regular") or {}).get("code") or ""
    settings = native.get("settings") or {}
    differences = []
    for key, value in expected["settings"].items():
        actual = settings.get(key)
        if key == "visualization":
            continue
        if (
            key == "truncation"
            and isinstance(actual, (int, float))
            and math.isclose(actual, value, rel_tol=0, abs_tol=1e-6)
        ):
            continue
        if actual != value:
            differences.append(key)
    stats = native.get("is") or {}
    test = native.get("test") or {}
    return {
        **result,
        "id_matches": native.get("id") == alpha_id,
        "tag": expressions.get(code.strip()),
        "settings_differences": differences,
        "status": native.get("status"),
        "date_submitted": native.get("dateSubmitted"),
        "is": {key: stats.get(key) for key in ("sharpe", "fitness", "margin", "turnover")},
        "test": {key: test.get(key) for key in ("sharpe", "margin", "turnover")},
        "checks": stats.get("checks") or [],
        "classifications": [item["id"] for item in native.get("classifications") or []],
    }


def observe_batch(session, batch):
    transport, native = get_native(session, "simulations", batch["parent_id"])
    batch["native_parent"] = {
        **transport,
        **{k: native[k] for k in ("status", "progress", "alpha", "children") if k in native},
    }
    batch["outcomes"] = []
    if transport.get("retry_after") or not native:
        return
    if native.get("alpha"):
        batch["outcomes"].append(alpha_result(session, native["alpha"], batch["expected"]))
        return
    for child_id in native.get("children") or []:
        receipt, child = get_native(session, "simulations", child_id)
        item = {"child_id": child_id, **receipt, "status": child.get("status")}
        batch["outcomes"].append(item)
        if child.get("alpha") and not receipt.get("retry_after"):
            item["alpha"] = alpha_result(session, child["alpha"], batch["expected"])
        if receipt["http"] == 429 or item.get("alpha", {}).get("http") == 429:
            break


def observe_worker_alpha(session, batch, alpha_ids):
    """Check the worker-recorded outcome when a single probe's handle expires."""
    candidates = sorted(alpha_ids)
    if len(candidates) > 1:
        batch["conflicting_worker_alpha_ids"] = candidates
    if len(candidates) == 1:
        batch["worker_recorded_alpha"] = alpha_result(session, candidates[0], batch["expected"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plans", nargs="+", type=Path)
    parser.add_argument("--native", action="store_true", help="GET recorded native handles once")
    args = parser.parse_args()
    log_dir = Path(LOG_DIR)
    reports = [read_plan(path, log_dir) for path in args.plans]
    batches = [batch for report in reports for batch in report["batches"]]
    parents = find_parents(log_dir, {batch["probe_id"][:12] for batch in batches})
    ready = []
    for batch in batches:
        hits = parents[batch["probe_id"][:12]]
        if len(hits) > 1:
            batch["conflicting_parents"] = hits
        elif hits:
            batch["parent_id"], batch["batch_index"] = next(iter(hits.items()))
            ready.append(batch)
    if args.native and ready:
        single_parents = {batch["parent_id"] for batch in ready if len(batch["expected"]["expressions"]) == 1}
        stored_alphas = None
        with get_session(raise_on_failure=True) as session:
            for batch in ready:
                observe_batch(session, batch)
                parent_http = batch["native_parent"]["http"]
                if parent_http == 404 and batch["parent_id"] in single_parents:
                    if stored_alphas is None:
                        stored_alphas = find_stored_alphas(log_dir, single_parents)
                    observe_worker_alpha(session, batch, stored_alphas[batch["parent_id"]])
                if (
                    parent_http == 429
                    or batch.get("worker_recorded_alpha", {}).get("http") == 429
                    or any(row["http"] == 429 or row.get("alpha", {}).get("http") == 429 for row in batch["outcomes"])
                ):
                    break
    print(json.dumps(reports, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
