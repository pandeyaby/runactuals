"""Export a redacted, self-contained static dashboard from a SQLite store.

The export is allowlist-only: request/response previews, headers, prompts,
completions, tool-call arguments, URL query strings, and any attribute not on
the allowlist are dropped. The result works from ``file://`` or any static host.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from . import conventions as c
from .checks import Outcome, Report, build_report, run_cost
from .dashboard import render_index, render_run
from .model import Run
from .store import Store

# Attribute keys that may appear in exported span/resource JSON and HTML.
ALLOWED_ATTR_KEYS = frozenset({
    "runactuals.run.title",
    c.GEN_AI_AGENT_NAME,
    c.RA_CLAIMED_STATUS,
    c.RA_STATUS_MESSAGE,
    c.GEN_AI_REQUEST_MODEL,
    c.GEN_AI_INPUT_TOKENS,
    c.GEN_AI_OUTPUT_TOKENS,
    c.GEN_AI_PROVIDER,
    c.GEN_AI_OPERATION,
    c.GEN_AI_TOOL_NAME,
    c.RA_COST_USD,
    c.RA_SPEND_USD,
    c.RA_USAGE_SOURCE,
    c.RA_USAGE_ESTIMATED,
    c.RA_QUALITY,
    c.RA_RETRY,
    c.RA_CLAIM_KIND,
    "runactuals.claim.usd",
    c.VCS_REF_HEAD_NAME,
    c.VCS_REF_HEAD_REVISION,
    c.VCS_REPOSITORY_NAME,
    "service.name",
    c.RA_AUDIT_ACTION,
    c.RA_AUDIT_ACTOR,
})

# Attribute key substrings / exact names that must never appear, even if someone
# expands the allowlist carelessly. Used by tests and as a hard drop filter.
BLOCKED_ATTR_KEY_PARTS = (
    "preview", "header", "prompt", "completion", "arguments",
    "authorization", "cookie", "api_key", "apikey", "access_token",
)

# Values that look like secrets or credentials must not survive the export.
_KEY_LIKE = re.compile(
    r"(?i)("
    r"Bearer\s+\S+"
    r"|sk-[A-Za-z0-9_-]{8,}"
    r"|sk-ant-[A-Za-z0-9_-]{8,}"
    r"|sk-proj-[A-Za-z0-9_-]{8,}"
    r"|AIza[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9_]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[A-Z0-9]{16}"
    r")"
)


def public_url(url: str | None) -> str:
    """Keep scheme/host/path only; drop query strings and fragments."""
    if not url:
        return ""
    p = urlparse(str(url))
    if not p.scheme and not p.netloc:
        # Relative or bare path — still strip ?query.
        path = str(url).split("?", 1)[0].split("#", 1)[0]
        return path
    return urlunparse((p.scheme, p.netloc, p.path, "", "", ""))


def _blocked_attr_key(key: str) -> bool:
    compact = key.lower().replace("-", "_")
    return any(part in compact for part in BLOCKED_ATTR_KEY_PARTS)


def filter_attrs(attrs: dict | None) -> dict:
    """Allowlist span/resource attributes; drop previews, headers, prompts, etc."""
    out: dict[str, Any] = {}
    for k, v in (attrs or {}).items():
        if k not in ALLOWED_ATTR_KEYS or _blocked_attr_key(k):
            continue
        if isinstance(v, str):
            if _KEY_LIKE.search(v):
                continue
            # Strip query strings from any URL-shaped values.
            if "://" in v or "?" in v:
                v = public_url(v)
        out[k] = v
    return out


def scrub_span(span: dict) -> dict:
    """Copy a span keeping only allowlisted attributes; drop events entirely."""
    return {
        "trace_id": span.get("trace_id", ""),
        "span_id": span.get("span_id", ""),
        "parent_span_id": span.get("parent_span_id", ""),
        "name": span.get("name", ""),
        "start_ns": int(span.get("start_ns", 0)),
        "end_ns": int(span.get("end_ns", 0)),
        "status_code": int(span.get("status_code", 0)),
        "status_message": "",  # raw OTLP status text can carry prompt/error bodies
        "attributes": filter_attrs(span.get("attributes")),
        "events": [],
        "resource": filter_attrs(span.get("resource")),
    }


def scrub_evidence_row(row: dict) -> dict:
    return {
        "adapter": str(row.get("adapter") or ""),
        "status": str(row.get("status") or ""),
        "summary": str(row.get("summary") or ""),
        "url": public_url(row.get("url")),
    }


def public_report_json(report: Report) -> dict:
    """Aggregate/structural JSON for the static site (allowlist only)."""
    runs_out = []
    for r in report.runs:
        o = report.outcomes[r.trace_id]
        spans = [scrub_span(s) for s in r.spans]
        models, tokens_in, tokens_out, costs, usage_sources = [], 0, 0, 0.0, set()
        for s in spans:
            a = s["attributes"]
            if a.get(c.GEN_AI_REQUEST_MODEL):
                models.append(str(a[c.GEN_AI_REQUEST_MODEL]))
            tokens_in += int(a.get(c.GEN_AI_INPUT_TOKENS) or 0)
            tokens_out += int(a.get(c.GEN_AI_OUTPUT_TOKENS) or 0)
            costs += float(a.get(c.RA_COST_USD) or 0) + float(a.get(c.RA_SPEND_USD) or 0)
            if a.get(c.RA_USAGE_SOURCE):
                usage_sources.add(str(a[c.RA_USAGE_SOURCE]))
        runs_out.append({
            "trace_id": r.trace_id,
            "title": r.title,
            "agent": r.agent,
            "start_ns": r.start_ns,
            "claimed": o.claimed,
            "actual": o.actual,
            "verdict": o.mismatch or "consistent",
            "cost_usd": round(run_cost(r), 6),
            "models": sorted(set(models)),
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "usage_sources": sorted(usage_sources),
            "evidence": [scrub_evidence_row(e) for e in o.evidence],
            "warnings": [
                {"kind": w.get("kind"), "count": w.get("count"), "message": w.get("message")}
                for w in report.warnings.get(r.trace_id, [])
            ],
            "spans": spans,
        })
    return {
        "snapshot": True,
        "summary": {
            "total_usd": report.cost.total_usd,
            "runs": report.cost.runs,
            "claimed_successes": report.cost.claimed_successes,
            "verified_outcomes": report.cost.verified_outcomes,
            "cost_per_claimed_success": report.cost.cost_per_claimed_success,
            "cost_per_verified_outcome": report.cost.cost_per_verified_outcome,
            "unverified_usd": report.cost.unverified_usd,
            "embedding_cost_source": report.cost.embedding_cost_source,
            "false_failures": len(report.false_failures),
            "false_successes": len(report.false_successes),
        },
        "runs": runs_out,
        "audit": [
            {
                "time_ns": e["time_ns"],
                "agent": e["agent"],
                "action": e["action"],
                "spend_usd": e["spend_usd"],
                "flag": e["flag"],
            }
            for e in report.audit
        ],
    }


def _report_for_html(report: Report) -> Report:
    """Clone the report with scrubbed spans so the HTML never shows blocked attrs."""
    scrubbed_runs = []
    for r in report.runs:
        spans = [scrub_span(s) for s in r.spans]
        root = next((s for s in spans if s["span_id"] == r.root["span_id"]), spans[0])
        # Preserve title/claimed via allowlisted attrs already on root.
        scrubbed_runs.append(Run(trace_id=r.trace_id, agent=r.agent, root=root, spans=spans))
    # Outcomes still reference original evidence; scrub URLs for HTML links.
    outcomes = {
        tid: Outcome(
            claimed=o.claimed, actual=o.actual, mismatch=o.mismatch,
            evidence=[scrub_evidence_row(e) for e in o.evidence])
        for tid, o in report.outcomes.items()
    }
    # Audit: drop target / approval_ref (paths and refs are out of allowlist).
    audit = [{
        "time_ns": e["time_ns"], "trace_id": e["trace_id"], "agent": e["agent"],
        "action": e["action"], "target": "", "actor": e["actor"],
        "approval_ref": "", "spend_usd": e["spend_usd"], "flag": e["flag"],
    } for e in report.audit]
    return Report(runs=scrubbed_runs, outcomes=outcomes, warnings=report.warnings,
                  cost=report.cost, audit=audit)


def export_static(store: Store, out_dir: str | Path) -> Path:
    """Write ``index.html``, ``runs/<id>.html``, and ``data/report.json`` under ``out_dir``."""
    out = Path(out_dir)
    runs_dir = out / "runs"
    data_dir = out / "data"
    runs_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    report = build_report(store.spans(), store.latest_evidence())
    payload = public_report_json(report)
    (data_dir / "report.json").write_text(
        json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    html_report = _report_for_html(report)
    banner = (
        '<p class="tag"><strong>Static snapshot</strong> — read-only export. '
        "Sensitive fields (previews, headers, prompts) are omitted.</p>"
    )
    index = render_index(
        html_report,
        run_href=lambda tid: f"runs/{tid}.html",
        extra_header_html=banner,
    )
    (out / "index.html").write_text(index, encoding="utf-8")

    for r in html_report.runs:
        page = render_run(
            html_report, r.trace_id,
            home_href="../index.html",
            extra_header_html=banner,
        )
        if page:
            (runs_dir / f"{r.trace_id}.html").write_text(page, encoding="utf-8")

    return out


def assert_export_is_public(text: str) -> None:
    """Raise AssertionError if blocked content appears in exported text."""
    lowered = text.lower()
    for needle in (
        "request_preview", "response_preview", "request_headers", "response_headers",
        "gen_ai.prompt", "gen_ai.completion", "gen_ai.input.messages",
        "gen_ai.output.messages", "tool.call.arguments", "authorization",
    ):
        if needle in lowered:
            raise AssertionError(f"blocked field leaked into export: {needle}")
    if _KEY_LIKE.search(text):
        raise AssertionError("key-like secret string leaked into export")
    # Query strings on http(s) URLs should have been stripped.
    if re.search(r"https?://[^\s\"']+\?[^\s\"']+", text):
        raise AssertionError("URL query string leaked into export")
