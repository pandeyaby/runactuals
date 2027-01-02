"""Export a redacted, self-contained static dashboard from a SQLite store.

The export is allowlist-only: request/response previews, headers, prompts,
completions, tool-call arguments, URL query strings, and any attribute not on
the allowlist are dropped. The result works from ``file://`` or any static host.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from . import conventions as c
from .checks import Outcome, Report, build_report, run_cost
from .dashboard import render_index, render_run
from .model import Run
from .store import Store

# Attribute keys that may appear in exported span/resource JSON and HTML.
# Intentionally omits runactuals.run.status_message: the SDK stores exception
# text there, which can include prompt/error bodies.
ALLOWED_ATTR_KEYS = frozenset({
    "runactuals.run.title",
    c.GEN_AI_AGENT_NAME,
    c.RA_CLAIMED_STATUS,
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
    "status_message",
)

# Values that look like secrets. Bare ``sk-`` requires 20+ chars and must not
# start after ``-`` (so ``update-sk-learn-deps`` stays). Provider-prefixed forms
# stay at 8+. Underscore prefixes like ``token_sk-…`` still match.
_KEY_LIKE = re.compile(
    r"(?i)("
    r"\bBearer\s+\S+"
    r"|(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{8,}"
    r"|(?<![A-Za-z0-9])sk-proj-[A-Za-z0-9_-]{8,}"
    r"|(?<![A-Za-z0-9-])sk-[A-Za-z0-9_-]{20,}"
    r"|(?<![A-Za-z0-9])AIza[A-Za-z0-9_-]{20,}"
    r"|(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9_]{20,}"
    r"|(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}"
    r"|(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|(?<![A-Za-z0-9])AKIA[A-Z0-9]{16}"
    r")"
)

_SAFE_TRACE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_PUBLIC_URL_SCHEMES = frozenset({"http", "https"})
# Absolute URLs with ``scheme://`` (http, ftp, file, ssh, javascript, …).
_ANY_SCHEME_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s\"'<>]+")
# Protocol-relative URLs (may carry userinfo). Match any ``//…`` that is not
# the slash pair in ``scheme://`` (negative lookbehind for ``:``).
_PROTO_REL_URL = re.compile(r"(?i)(?<!:)//[^\s\"'<>]+")
# Opaque dangerous schemes that omit ``://``.
_OPAQUE_DANGEROUS = re.compile(r"(?i)\b(?:javascript|data|vbscript):[^\s\"'<>]*")
# Path- or host-like tokens that may carry a query string.
_PATHISH_QUERY = re.compile(
    r"(?i)((?:[a-z][a-z0-9+.-]*://|//|/|(?:[a-z0-9-]+\.)+[a-z]{2,}/)[^\s\"'<>?]*)\?[^\s\"'<>]*"
)
_CTRL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]+")  # C0 controls except tab/space
_HAS_SCHEME = re.compile(r"(?i)^[a-z][a-z0-9+.-]*:")


def _normalize_url_candidate(url: str) -> str:
    """Strip C0 controls browsers ignore in schemes; normalize backslashes."""
    return _CTRL.sub("", str(url)).replace("\\", "/").replace("\t", "").replace(" ", "")


def public_url(url: str | None) -> str:
    """Keep absolute http(s) host/path only; drop credentials, query, and other schemes.

    Relative paths are allowed only when they begin with a single ``/`` (not ``//``).
    Path contents are never rewritten by key-like patterns (public CI/commit URLs stay intact).
    """
    if not url:
        return ""
    try:
        raw = _normalize_url_candidate(url)
        if not raw:
            return ""
        p = urlparse(raw)
        scheme = (p.scheme or "").lower()
        if scheme and scheme not in _PUBLIC_URL_SCHEMES:
            return ""  # ftp:, file:, javascript:, data:, …
        if not scheme and p.netloc:
            return ""  # protocol-relative
        if not scheme and not p.netloc:
            path = raw.split("?", 1)[0].split("#", 1)[0]
            # Single-slash paths only; reject protocol-relative and any ``//`` form.
            if not path.startswith("/") or path.startswith("//") or "//" in path:
                return ""
            return path
        host = p.hostname or ""
        try:
            port = p.port
        except ValueError:
            return ""
        if port:
            host = f"{host}:{port}"
        if not host:
            return ""
        return urlunparse((scheme, host, p.path, "", "", ""))
    except (ValueError, TypeError):
        return ""


def public_text(value: Any, *, allow_empty: bool = True) -> str:
    """Stringify a public field; redact secrets, drop non-http URLs, strip queries."""
    if value is None:
        return ""
    text = str(value)
    if not allow_empty and not text:
        return ""
    text = _KEY_LIKE.sub("", text)
    text = _OPAQUE_DANGEROUS.sub("", text)
    text = _PROTO_REL_URL.sub("", text)

    def _scrub_scheme_url(m: re.Match[str]) -> str:
        # Keep sanitized http(s); drop every other scheme (including userinfo).
        return public_url(m.group(0)) or ""

    text = _ANY_SCHEME_URL.sub(_scrub_scheme_url, text)
    # Strip query strings from path-like / host-like tokens (incl. relative paths).
    text = _PATHISH_QUERY.sub(r"\1", text)
    text = _KEY_LIKE.sub("", text)
    return text.strip()


def safe_trace_filename(trace_id: str) -> str | None:
    """Return a basename-safe trace id, or None if it cannot be used as a path segment."""
    tid = str(trace_id or "")
    if not _SAFE_TRACE_ID.match(tid):
        return None
    if tid in {".", ".."} or "/" in tid or "\\" in tid:
        return None
    return tid


def _blocked_attr_key(key: str) -> bool:
    compact = key.lower().replace("-", "_")
    return any(part in compact for part in BLOCKED_ATTR_KEY_PARTS)


def _is_standalone_url(value: str) -> bool:
    """True when the whole string is a single URL/path, not free text mentioning one."""
    s = value.strip()
    if not s or any(ch.isspace() for ch in s):
        return False
    n = _normalize_url_candidate(s)
    if _HAS_SCHEME.match(n) or n.startswith("//") or n.startswith("/"):
        return True
    # Schemeless host/path with a query, e.g. example.com/hook?token=…
    if "/" in n and "?" in n and "." in n.split("/", 1)[0]:
        return True
    return False


def filter_attrs(attrs: dict | None) -> dict:
    """Allowlist span/resource attributes; drop previews, headers, prompts, etc."""
    out: dict[str, Any] = {}
    for k, v in (attrs or {}).items():
        if k not in ALLOWED_ATTR_KEYS or _blocked_attr_key(k):
            continue
        if k == c.RA_CLAIMED_STATUS:
            # Falsy means absent (same as Run.claimed_status); omit rather than invent.
            if not v:
                continue
            out[k] = _claimed_status(v)
            continue
        if isinstance(v, str):
            if _is_standalone_url(v):
                cleaned = public_url(v)
                if not cleaned:
                    n = _normalize_url_candidate(v.strip())
                    # Never fall back for scheme:// or //… (userinfo / non-http).
                    if _HAS_SCHEME.match(n) or n.startswith("//") or "//" in n:
                        continue
                    cleaned = public_text(v)
                    if not cleaned or "//" in cleaned:
                        continue
                # Attr values: drop rather than rewrite if a key-like secret is present.
                # Evidence URLs use scrub_evidence_row and keep public commit/CI links.
                if _KEY_LIKE.search(cleaned):
                    continue
                out[k] = cleaned
            else:
                cleaned = public_text(v)
                if cleaned == "" and v != "":
                    continue
                out[k] = cleaned
        else:
            out[k] = v
    return out


def scrub_span(span: dict) -> dict:
    """Copy a span keeping only allowlisted attributes; drop events entirely."""
    return {
        "trace_id": span.get("trace_id", ""),
        "span_id": span.get("span_id", ""),
        "parent_span_id": span.get("parent_span_id", ""),
        "name": public_text(span.get("name", "")),
        "start_ns": int(span.get("start_ns", 0) or 0),
        "end_ns": int(span.get("end_ns", 0) or 0),
        "status_code": int(span.get("status_code", 0) or 0),
        "status_message": "",  # never export OTLP / SDK status text
        "attributes": filter_attrs(span.get("attributes")),
        "events": [],
        "resource": filter_attrs(span.get("resource")),
    }


def scrub_evidence_row(row: dict) -> dict:
    # Public commit/CI links stay intact after credential/query stripping;
    # do not drop them for key-like path false positives.
    return {
        "adapter": public_text(row.get("adapter") or ""),
        "status": public_text(row.get("status") or ""),
        "summary": public_text(row.get("summary") or ""),
        "url": public_url(row.get("url")),
    }


def _as_int(value: Any) -> int:
    try:
        if value is None or value is False:
            return 0
        if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
            return 0
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            f = float(value)
            if f != f or f in (float("inf"), float("-inf")):
                return 0
            return int(f)
        except (TypeError, ValueError, OverflowError):
            return 0


def _as_float(value: Any) -> float:
    try:
        if value is None or value is False:
            return 0.0
        f = float(value)
        if f != f or f in (float("inf"), float("-inf")):
            return 0.0
        return f
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _claimed_status(value: Any) -> str:
    """Normalize to the public claimed-status enum; never keep free-form originals."""
    text = str(value or "").strip().lower()
    if text in {c.CLAIMED_SUCCEEDED, c.CLAIMED_FAILED, c.CLAIMED_INTERRUPTED}:
        return text
    return "unknown"


def _normalize_claimed_spans(spans: list[dict]) -> list[dict]:
    """Normalize claimed_status before outcomes/cost; preserve Run's falsy→status fallback."""
    out: list[dict] = []
    for s in spans:
        attrs = dict(s.get("attributes") or {})
        if c.RA_CLAIMED_STATUS in attrs:
            raw = attrs[c.RA_CLAIMED_STATUS]
            # Match Run.claimed_status: falsy means absent → fall back to span status.
            if not raw:
                attrs.pop(c.RA_CLAIMED_STATUS, None)
            else:
                attrs[c.RA_CLAIMED_STATUS] = _claimed_status(raw)
        out.append({**s, "attributes": attrs})
    return out


def public_report_json(report: Report) -> dict:
    """Aggregate/structural JSON for the static site (allowlist only)."""
    runs_out = []
    for r in report.runs:
        o = report.outcomes[r.trace_id]
        spans = [scrub_span(s) for s in r.spans]
        root_attrs = spans and next(
            (s["attributes"] for s in spans if s["span_id"] == r.root["span_id"]),
            spans[0]["attributes"],
        ) or {}
        title = public_text(root_attrs.get("runactuals.run.title") or r.title)
        agent = public_text(root_attrs.get(c.GEN_AI_AGENT_NAME) or r.agent) or "unknown"
        claimed = _claimed_status(root_attrs.get(c.RA_CLAIMED_STATUS) or o.claimed)
        models, tokens_in, tokens_out, usage_sources = [], 0, 0, set()
        for s in spans:
            a = s["attributes"]
            if a.get(c.GEN_AI_REQUEST_MODEL):
                models.append(str(a[c.GEN_AI_REQUEST_MODEL]))
            tokens_in += _as_int(a.get(c.GEN_AI_INPUT_TOKENS))
            tokens_out += _as_int(a.get(c.GEN_AI_OUTPUT_TOKENS))
            if a.get(c.RA_USAGE_SOURCE):
                usage_sources.add(str(a[c.RA_USAGE_SOURCE]))
        runs_out.append({
            "trace_id": r.trace_id,
            "title": title,
            "agent": agent,
            "start_ns": r.start_ns,
            "claimed": claimed,
            "actual": o.actual,
            "verdict": o.mismatch or "consistent",
            "cost_usd": round(run_cost(r), 6),
            "models": sorted(set(models)),
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "usage_sources": sorted(usage_sources),
            "evidence": [scrub_evidence_row(e) for e in o.evidence],
            "warnings": [
                {
                    "kind": public_text(w.get("kind")),
                    "count": _as_int(w.get("count")),
                    "message": public_text(w.get("message")),
                }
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
                "agent": public_text(e["agent"]),
                "action": public_text(e["action"]),
                "spend_usd": e["spend_usd"],
                "flag": public_text(e["flag"]) if e["flag"] else None,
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
        # Drop status_message; force claimed_status to the public enum for HTML badges.
        root_attrs = dict(root["attributes"])
        root_attrs.pop(c.RA_STATUS_MESSAGE, None)
        root_attrs[c.RA_CLAIMED_STATUS] = _claimed_status(
            root_attrs.get(c.RA_CLAIMED_STATUS) or report.outcomes[r.trace_id].claimed)
        root = {**root, "attributes": root_attrs, "status_message": ""}
        agent = public_text(root_attrs.get(c.GEN_AI_AGENT_NAME) or r.agent) or "unknown"
        scrubbed_runs.append(Run(trace_id=r.trace_id, agent=agent, root=root, spans=spans))
    outcomes = {
        tid: Outcome(
            claimed=_claimed_status(o.claimed),
            actual=o.actual, mismatch=o.mismatch,
            evidence=[scrub_evidence_row(e) for e in o.evidence])
        for tid, o in report.outcomes.items()
    }
    # Audit: drop target / approval_ref; scrub agent/action text.
    audit = [{
        "time_ns": e["time_ns"], "trace_id": e["trace_id"],
        "agent": public_text(e["agent"]),
        "action": public_text(e["action"]), "target": "",
        "actor": public_text(e["actor"]),
        "approval_ref": "", "spend_usd": e["spend_usd"],
        "flag": public_text(e["flag"]) if e["flag"] else None,
    } for e in report.audit]
    # Warnings: scrub free-text messages (keep kinds for badges).
    warnings = {
        tid: [
            {
                "kind": public_text(w.get("kind")),
                "count": _as_int(w.get("count")),
                "message": public_text(w.get("message")),
            }
            for w in ws
        ]
        for tid, ws in report.warnings.items()
    }
    return Report(runs=scrubbed_runs, outcomes=outcomes, warnings=warnings,
                  cost=report.cost, audit=audit)


def export_static(store: Store, out_dir: str | Path) -> Path:
    """Write ``index.html``, ``runs/<id>.html``, and ``data/report.json`` under ``out_dir``.

    The ``runs/`` directory is replaced on each export so stale pages from a prior
    snapshot cannot remain on disk for Pages to publish.
    """
    out = Path(out_dir)
    runs_dir = out / "runs"
    data_dir = out / "data"
    if runs_dir.exists():
        shutil.rmtree(runs_dir)
    runs_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    # Normalize claims first so badges, verdicts, and claimed-success counts agree.
    report = build_report(_normalize_claimed_spans(store.spans()), store.latest_evidence())
    payload = public_report_json(report)
    (data_dir / "report.json").write_text(
        json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    html_report = _report_for_html(report)
    banner = (
        '<p class="tag"><strong>Static snapshot</strong> — read-only export. '
        "Sensitive fields (previews, headers, prompts) are omitted.</p>"
    )

    def run_href(tid: str) -> str:
        safe = safe_trace_filename(tid)
        return f"runs/{safe}.html" if safe else "#"

    index = render_index(
        html_report,
        run_href=run_href,
        extra_header_html=banner,
    )
    (out / "index.html").write_text(index, encoding="utf-8")

    for r in html_report.runs:
        safe = safe_trace_filename(r.trace_id)
        if not safe:
            continue
        page = render_run(
            html_report, r.trace_id,
            home_href="../index.html",
            extra_header_html=banner,
        )
        if page:
            dest = (runs_dir / f"{safe}.html").resolve()
            if not str(dest).startswith(str(runs_dir.resolve())):
                continue
            dest.write_text(page, encoding="utf-8")

    return out


def assert_export_is_public(text: str) -> None:
    """Raise AssertionError if blocked content appears in exported text."""
    lowered = text.lower()
    for needle in (
        "request_preview", "response_preview", "request_headers", "response_headers",
        "gen_ai.prompt", "gen_ai.completion", "gen_ai.input.messages",
        "gen_ai.output.messages", "tool.call.arguments", "authorization",
        "javascript:", "data:text",
    ):
        if needle in lowered:
            raise AssertionError(f"blocked field leaked into export: {needle}")
    if _KEY_LIKE.search(text):
        raise AssertionError("key-like secret string leaked into export")
    # Query strings on http(s) URLs should have been stripped.
    if re.search(r"https?://[^\s\"']+\?[^\s\"']+", text):
        raise AssertionError("URL query string leaked into export")
    if re.search(r"https?://[^/\s\"']+@", text):
        raise AssertionError("URL userinfo leaked into export")
