"""Static export must be allowlist-only: no previews, headers, or key-like secrets."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from runactuals import conventions as c
from runactuals.cli import main
from runactuals.export_static import (
    ALLOWED_ATTR_KEYS,
    assert_export_is_public,
    export_static,
    filter_attrs,
    public_text,
    public_url,
    safe_trace_filename,
)
from runactuals.store import Store

from helpers import root, span, tool


SECRET = "sk-ant-aaaaaaaaaaaaaaaaSECRET"
BEARER = "Bearer sk-live-ccccccccSECRETKEY"
GOOGLE = "AIzaSyFakeTestKeyAAAAAAAAAAAaa"
PREVIEW = (
    '{"messages":[{"role":"user","content":"secret prompt text"}],'
    + f'"api_key":"{SECRET}"' + "}"
)


def _poisoned_db(path: str) -> Store:
    """DB whose spans carry every class of field the export must drop."""
    store = Store(path)
    store.add_spans([
        root(
            "poison", agent="lesson-builder", claimed="succeeded",
            start=1_700_000_000_000_000_000, end=1_700_000_000_100_000_000,
            **{
                "runactuals.run.title": "Poisoned run",
                c.RA_STATUS_MESSAGE: f"Exception: prompt leaked {SECRET}",
                c.GEN_AI_REQUEST_MODEL: "gemini-2.0-flash",
                c.GEN_AI_INPUT_TOKENS: 12,
                c.GEN_AI_OUTPUT_TOKENS: 34,
                c.RA_COST_USD: 0.0012,
                c.RA_USAGE_SOURCE: "measured",
                "runactuals.proxy.request_preview": PREVIEW,
                "runactuals.proxy.response_preview": PREVIEW,
                "runactuals.proxy.request_headers": json.dumps({
                    "Authorization": BEARER,
                    "x-api-key": SECRET,
                    "x-goog-api-key": GOOGLE,
                }),
                "gen_ai.prompt": "do not export this prompt",
                "gen_ai.completion": "do not export this completion",
                "gen_ai.input.messages": PREVIEW,
                "gen_ai.output.messages": PREVIEW,
            },
        ),
        tool(
            "poison", name="search",
            args=json.dumps({"q": "secret", "api_key": SECRET}),
            start=1_700_000_000_050_000_000,
            **{
                c.GEN_AI_TOOL_NAME: "search",
                "runactuals.proxy.response_preview": f"results {SECRET}",
            },
        ),
        span(
            "poison", name="chat", parent="root",
            start=1_700_000_000_060_000_000, end=1_700_000_000_070_000_000,
            **{
                c.GEN_AI_OPERATION: "chat",
                c.GEN_AI_REQUEST_MODEL: "gemini-2.0-flash",
                c.GEN_AI_INPUT_TOKENS: "5",  # non-int string must not abort export
                c.GEN_AI_OUTPUT_TOKENS: "not-a-number",
                c.RA_COST_USD: 0.0004,
                "http.url": f"https://generativelanguage.googleapis.com/v1/models?key={GOOGLE}",
                "extra.secret": SECRET,
            },
        ),
    ])
    store.add_evidence(
        "poison", "github_commit_ci", "verified",
        summary=f"commit abc123 token={SECRET}",
        url=f"https://user:{SECRET}@github.com/pandeyaby/why-next/commit/abc123?token={SECRET}&key={GOOGLE}",
        details={"authorization": BEARER, "raw": PREVIEW},
    )
    store.add_evidence(
        "poison", "evil", "verified",
        summary="looks fine",
        url="javascript:alert(1)",
    )
    return store


class ExportStaticTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "ra.db")
        self.out = os.path.join(self.tmp.name, "site")

    def tearDown(self):
        self.tmp.cleanup()

    def test_public_url_strips_query_credentials_and_bad_schemes(self):
        self.assertEqual(
            public_url("https://github.com/o/r/commit/abc?token=sekrit#L1"),
            "https://github.com/o/r/commit/abc",
        )
        self.assertEqual(
            public_url(f"https://user:{SECRET}@github.com/o/r/commit/abc"),
            "https://github.com/o/r/commit/abc",
        )
        self.assertEqual(public_url("/path?x=1"), "/path")
        self.assertEqual(public_url("javascript:alert(1)"), "")
        self.assertEqual(public_url("java\tscript:alert(1)"), "")
        self.assertEqual(public_url("data:text/html,hi"), "")
        self.assertEqual(public_url("\\\\evil.example/x"), "")
        self.assertEqual(public_url("/\\evil.example/x"), "")
        self.assertEqual(public_url("https://example.com:notaport/x"), "")
        self.assertEqual(public_url("//evil.example/x"), "")
        self.assertEqual(public_url("ftp://user:pass@files.example/a"), "")
        # Public evidence URLs keep path segments that look like sk-* slugs.
        self.assertEqual(
            public_url("https://github.com/o/r/commit/sk-ant-aaaaaaaaaaaaaaaa"),
            "https://github.com/o/r/commit/sk-ant-aaaaaaaaaaaaaaaa",
        )
        # Paths that would become protocol-relative after scrubbing are dropped.
        self.assertEqual(public_url(f"/{SECRET}//evil.example/x"), "")

    def test_public_text_and_safe_trace_id(self):
        # Redact the secret in place; keep surrounding ordinary text.
        self.assertEqual(public_text(f"ok {SECRET}"), "ok")
        self.assertEqual(public_text(f"token_{SECRET}"), "token_")
        self.assertEqual(public_text("fine"), "fine")
        self.assertEqual(public_text("risk-assessment"), "risk-assessment")
        self.assertEqual(public_text("update-sk-learn-deps"), "update-sk-learn-deps")
        self.assertEqual(public_text("Deploy https://github.com/org/repo"),
                         "Deploy https://github.com/org/repo")
        self.assertNotIn("token=", public_text("HTTPS://ex.com/x?token=sekrit"))
        # Relative / schemeless path queries and non-http credentials must go.
        self.assertNotIn("token=", public_text("see /runs/x.html?token=sekrit"))
        self.assertNotIn("token=", public_text("hook at example.com/h?token=sekrit"))
        self.assertNotIn("pass@", public_text("mirror ftp://user:pass@files.example/a"))
        self.assertNotIn("secret@", public_text("file://user:secret@/tmp/x"))
        self.assertNotIn("sekrit@", public_text("ssh://git:sekrit@github.com/o/r.git"))
        self.assertNotIn("javascript:", public_text("click javascript:alert(1)"))
        self.assertEqual(safe_trace_filename("abc123"), "abc123")
        self.assertIsNone(safe_trace_filename("../etc/passwd"))
        self.assertIsNone(safe_trace_filename("/tmp/x"))
        self.assertIsNone(safe_trace_filename("a/b"))

    def test_filter_attrs_keeps_free_text_with_question_mark(self):
        kept = filter_attrs({
            "runactuals.run.title": "Ready? Ship it",
            c.GEN_AI_REQUEST_MODEL: f"m {SECRET}?x=1",
        })
        self.assertEqual(kept["runactuals.run.title"], "Ready? Ship it")
        self.assertNotIn(SECRET, kept.get(c.GEN_AI_REQUEST_MODEL, ""))
        self.assertNotIn("sk-ant-", kept.get(c.GEN_AI_REQUEST_MODEL, ""))
        # Standalone non-http / schemeless query values are scrubbed or dropped.
        kept2 = filter_attrs({
            "runactuals.run.title": "ftp://user:pass@files.example/a?token=x",
            c.GEN_AI_AGENT_NAME: "example.com/hook?token=sekrit",
        })
        self.assertNotIn("pass@", json.dumps(kept2))
        self.assertNotIn("token=", json.dumps(kept2))
        self.assertEqual(kept2.get(c.GEN_AI_AGENT_NAME), "example.com/hook")
        # Protocol-relative userinfo must not fall back into the export.
        kept3 = filter_attrs({
            "runactuals.run.title": "//user:pass@evil.example/path",
            c.GEN_AI_REQUEST_MODEL: f"https://example.com/m/{SECRET}",
        })
        self.assertNotIn("runactuals.run.title", kept3)
        # Attr URLs with embedded key-like secrets are dropped (not rewritten).
        self.assertNotIn(c.GEN_AI_REQUEST_MODEL, kept3)
        self.assertNotIn("pass@", json.dumps(kept3))
        self.assertNotIn(SECRET, json.dumps(kept3))
        self.assertNotIn("user:", public_text("//user:pass@evil.example/x"))
        self.assertNotIn("pass@", public_text("see (//user:pass@evil.example/x)"))
        self.assertNotIn("pass@", public_text('link="//user:pass@evil.example/x"'))

    def test_filter_attrs_drops_blocked_and_unknown(self):
        kept = filter_attrs({
            c.GEN_AI_REQUEST_MODEL: "m",
            "runactuals.proxy.request_preview": PREVIEW,
            "runactuals.proxy.request_headers": BEARER,
            "gen_ai.prompt": "p",
            c.GEN_AI_TOOL_CALL_ARGS: '{"api_key":"x"}',
            "not.on.allowlist": "nope",
            c.RA_STATUS_MESSAGE: "exception body",
            c.RA_COST_USD: 0.1,
            "http.url": f"https://example.com/x?key={GOOGLE}",
        })
        self.assertEqual(kept[c.GEN_AI_REQUEST_MODEL], "m")
        self.assertEqual(kept[c.RA_COST_USD], 0.1)
        self.assertNotIn("runactuals.proxy.request_preview", kept)
        self.assertNotIn("runactuals.proxy.request_headers", kept)
        self.assertNotIn("gen_ai.prompt", kept)
        self.assertNotIn(c.GEN_AI_TOOL_CALL_ARGS, kept)
        self.assertNotIn("not.on.allowlist", kept)
        self.assertNotIn(c.RA_STATUS_MESSAGE, kept)
        self.assertNotIn("http.url", kept)  # not allowlisted
        blob = json.dumps(kept)
        self.assertNotIn(SECRET, blob)
        self.assertNotIn("Bearer", blob)
        self.assertNotIn(GOOGLE, blob)
        self.assertNotIn("exception body", blob)

    def test_export_drops_previews_headers_prompts_and_secrets(self):
        store = _poisoned_db(self.db)
        export_static(store, self.out)
        store.close()

        out = Path(self.out)
        index = (out / "index.html").read_text(encoding="utf-8")
        run_html = (out / "runs" / "poison.html").read_text(encoding="utf-8")
        report = (out / "data" / "report.json").read_text(encoding="utf-8")

        for text in (index, run_html, report):
            assert_export_is_public(text)
            self.assertNotIn("secret prompt", text)
            self.assertNotIn("do not export", text)
            self.assertNotIn(SECRET, text)
            self.assertNotIn(BEARER, text)
            self.assertNotIn(GOOGLE, text)
            self.assertNotIn("request_preview", text)
            self.assertNotIn("response_preview", text)
            self.assertNotIn("request_headers", text)
            self.assertNotIn("Authorization", text)
            self.assertNotIn("x-api-key", text)
            self.assertNotIn("gen_ai.prompt", text)
            self.assertNotIn("gen_ai.completion", text)
            self.assertNotIn("tool.call.arguments", text)
            self.assertNotIn("?token=", text)
            self.assertNotIn("?key=", text)
            self.assertNotIn("Exception:", text)
            self.assertNotIn("javascript:", text)
            self.assertNotIn("user:", text)

        data = json.loads(report)
        self.assertTrue(data["snapshot"])
        self.assertEqual(data["summary"]["runs"], 1)
        run = data["runs"][0]
        self.assertEqual(run["title"], "Poisoned run")
        self.assertEqual(run["agent"], "lesson-builder")
        self.assertEqual(run["claimed"], "succeeded")
        self.assertEqual(run["actual"], "succeeded")
        self.assertEqual(run["models"], ["gemini-2.0-flash"])
        self.assertEqual(run["usage_sources"], ["measured"])
        self.assertEqual(run["input_tokens"], 17)  # 12 + 5 from string token
        self.assertEqual(run["output_tokens"], 34)  # bad token ignored as 0
        # Evidence summary with secret dropped; js URL dropped; creds stripped.
        urls = {e["url"] for e in run["evidence"]}
        self.assertIn("https://github.com/pandeyaby/why-next/commit/abc123", urls)
        self.assertNotIn("javascript:alert(1)", urls)
        for e in run["evidence"]:
            self.assertNotIn(SECRET, e["summary"])
            self.assertNotIn("sk-ant-", e["summary"])
        # Claimed status must never fall back to a secret-bearing original.
        self.assertIn(run["claimed"], {"succeeded", "failed", "interrupted", "unknown"})
        for s in run["spans"]:
            for key in s["attributes"]:
                self.assertIn(key, ALLOWED_ATTR_KEYS)
            self.assertEqual(s["events"], [])
            self.assertEqual(s["status_message"], "")
            self.assertNotIn(c.RA_STATUS_MESSAGE, s["attributes"])

        self.assertIn("Poisoned run", index)
        self.assertIn("runs/poison.html", index)
        self.assertIn("../index.html", run_html)
        self.assertIn("Static snapshot", index)
        self.assertNotIn("Exception:", index)

    def test_reexport_removes_stale_run_pages(self):
        store = _poisoned_db(self.db)
        export_static(store, self.out)
        stale = Path(self.out) / "runs" / "stale-old.html"
        stale.write_text("old", encoding="utf-8")
        export_static(store, self.out)
        store.close()
        self.assertFalse(stale.exists())
        self.assertTrue((Path(self.out) / "runs" / "poison.html").is_file())

    def test_unsafe_trace_id_does_not_escape_out_dir(self):
        store = Store(self.db)
        store.add_spans([
            root("../escape", agent="bot", claimed="succeeded",
                 start=1, end=2, **{"runactuals.run.title": "Escape"}),
        ])
        export_static(store, self.out)
        store.close()
        out = Path(self.out).resolve()
        self.assertEqual(list((out / "runs").glob("*.html")), [])
        self.assertFalse((out.parent / "escape.html").exists())
        self.assertFalse((out / "escape.html").exists())

    def test_cli_export_static(self):
        store = _poisoned_db(self.db)
        store.close()
        rc = main(["--db", self.db, "export-static", "--out", self.out])
        self.assertEqual(rc, 0)
        self.assertTrue(Path(self.out, "data", "report.json").is_file())
        assert_export_is_public(Path(self.out, "data", "report.json").read_text())

    def test_normalized_claim_agrees_with_summary_counts(self):
        store = Store(self.db)
        store.add_spans([
            root("cap", agent="bot", claimed="Succeeded",
                 start=1, end=2, **{"runactuals.run.title": "Caps"}),
        ])
        export_static(store, self.out)
        store.close()
        data = json.loads(Path(self.out, "data", "report.json").read_text())
        run = data["runs"][0]
        self.assertEqual(run["claimed"], "succeeded")
        self.assertEqual(data["summary"]["claimed_successes"], 1)
        index = Path(self.out, "index.html").read_text(encoding="utf-8")
        self.assertIn("succeeded", index.lower())

    def test_empty_claim_falls_back_to_span_status(self):
        store = Store(self.db)
        # Empty claimed_status must not become "unknown"; Run falls back to OK→succeeded.
        store.add_spans([
            root("empty", agent="bot", claimed="",
                 start=1, end=2, **{"runactuals.run.title": "Empty claim"}),
        ])
        export_static(store, self.out)
        store.close()
        data = json.loads(Path(self.out, "data", "report.json").read_text())
        self.assertEqual(data["runs"][0]["claimed"], "succeeded")
        self.assertEqual(data["summary"]["claimed_successes"], 1)


if __name__ == "__main__":
    unittest.main()
