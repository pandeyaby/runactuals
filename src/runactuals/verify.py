"""Run the configured evidence adapters over stored runs."""

from __future__ import annotations

import tomllib

from .adapters import build_adapter
from .adapters.github import INCONCLUSIVE_CONCLUSIONS, OK_CONCLUSIONS, RateLimited
from .model import group_runs
from .store import Store

# Final outcomes: skip on later passes unless --recheck.
# "refuted" is the failed evidence verdict (claim did not hold).
FINAL = {"verified", "refuted"}


def load_config(path: str) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def cancelled_only_refutation(prev: dict) -> bool:
    """True when stored evidence was refuted solely because CI was cancelled.

    Safe to re-check without a full ``--recheck``: cancelled is inconclusive, not
    a real failure. Older adapters treated cancelled as ``bad`` even when sibling
    workflows were green, so a row with mixed ``cancelled`` + OK conclusions is
    also eligible. Real failure conclusions stay final. Detects from
    ``details.ci`` when present, else from summary.
    """
    if prev.get("status") != "refuted":
        return False
    rows = (prev.get("details") or {}).get("ci") or []
    if rows:
        completed = [r for r in rows if r.get("status") == "completed"]
        if not completed:
            return False
        conclusions = {r.get("conclusion") for r in completed}
        if not (conclusions & INCONCLUSIVE_CONCLUSIONS):
            return False
        # Any non-OK, non-cancelled conclusion (failure, timed_out, …) is a real refute.
        return not (conclusions - OK_CONCLUSIONS - INCONCLUSIVE_CONCLUSIONS)
    summary = (prev.get("summary") or "").lower()
    return "cancelled" in summary and "ci " in summary


def verify_runs(store: Store, config: dict, recheck: bool = False,
                limit: int | None = None, **adapter_kwargs) -> list[dict]:
    """Check runs whose agent has evidence configured. Incremental and idempotent.

    Skips runs that already have a final ``verified`` / ``refuted`` evidence row
    (unless ``recheck``). Re-checks ``pending`` / ``unknown``, and also re-checks
    ``refuted`` rows that were caused solely by cancelled CI (inconclusive).
    Stops when ``limit`` checks have been recorded. On GitHub rate-limit
    exhaustion, records ``pending`` for the current and remaining eligible runs
    and returns without marking them failed.
    """
    agents = {a["name"]: a for a in config.get("agents", [])}
    latest = store.latest_evidence()
    adapters: dict[str, list] = {}
    recorded = []
    checked = 0
    pending_rest: list[tuple[object, object]] | None = None

    work: list[tuple[object, object]] = []
    for run in group_runs(store.spans()):
        spec = agents.get(run.agent)
        if not spec:
            continue
        if run.agent not in adapters:
            specs = spec.get("evidence", [])
            specs = [specs] if isinstance(specs, dict) else specs
            adapters[run.agent] = [build_adapter(s, **adapter_kwargs) for s in specs]
        for adapter in adapters[run.agent]:
            prev = latest.get(run.trace_id, {}).get(adapter.name)
            if prev and prev["status"] in FINAL and not recheck:
                if not cancelled_only_refutation(prev):
                    continue
            # Skip adapters that would return None (e.g. claims_only with no claim)
            # so a rate-limit stop cannot invent pending rows for them.
            applies = getattr(adapter, "applies", None)
            if callable(applies) and not applies(run):
                continue
            work.append((run, adapter))

    for i, (run, adapter) in enumerate(work):
        if limit is not None and checked >= limit:
            break
        try:
            ev = adapter.check(run)
        except RateLimited as exc:
            summary = exc.summary()
            store.add_evidence(run.trace_id, adapter.name, "pending", summary, "",
                               {"rate_limited": True})
            recorded.append({"trace_id": run.trace_id, "agent": run.agent, "status": "pending",
                             "summary": summary})
            pending_rest = work[i + 1:]
            break
        if ev is None:  # adapter has nothing to check for this run
            continue
        store.add_evidence(run.trace_id, ev.adapter, ev.status, ev.summary, ev.url, ev.details)
        recorded.append({"trace_id": run.trace_id, "agent": run.agent, "status": ev.status,
                         "summary": ev.summary})
        checked += 1
        latest.setdefault(run.trace_id, {})[adapter.name] = {
            "status": ev.status, "adapter": adapter.name}

    if pending_rest:
        summary = recorded[-1]["summary"] if recorded else "GitHub API rate limit exhausted"
        for run, adapter in pending_rest:
            store.add_evidence(run.trace_id, adapter.name, "pending", summary, "",
                               {"rate_limited": True})
            recorded.append({"trace_id": run.trace_id, "agent": run.agent, "status": "pending",
                             "summary": summary})
    return recorded