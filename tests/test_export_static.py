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
    public_url,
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
                c.RA_STATUS_MESSAGE: "ok",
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
                c.GEN_AI_INPUT_TOKENS: 5,
                c.GEN_AI_OUTPUT_TOKENS: 7,
                c.RA_COST_USD: 0.0004,
                "http.url": f"https://generativelanguage.googleapis.com/v1/models?key={GOOGLE}",
                "extra.secret": SECRET,
            },
        ),
    ])
    store.add_evidence(
        "poison", "github_commit_ci", "verified",
        summary="commit abc123 on visual-draft",
        url=f"https://github.com/pandeyaby/why-next/commit/abc123?token={SECRET}&key={GOOGLE}",
        details={"authorization": BEARER, "raw": PREVIEW},
    )
    return store


class ExportStaticTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "ra.db")
        self.out = os.path.join(self.tmp.name, "site")

    def tearDown(self):
        self.tmp.cleanup()

    def test_public_url_strips_query_and_fragment(self):
        self.assertEqual(
            public_url("https://github.com/o/r/commit/abc?token=sekrit#L1"),
            "https://github.com/o/r/commit/abc",
        )
        self.assertEqual(public_url("/path?x=1"), "/path")

    def test_filter_attrs_drops_blocked_and_unknown(self):
        kept = filter_attrs({
            c.GEN_AI_REQUEST_MODEL: "m",
            "runactuals.proxy.request_preview": PREVIEW,
            "runactuals.proxy.request_headers": BEARER,
            "gen_ai.prompt": "p",
            c.GEN_AI_TOOL_CALL_ARGS: '{"api_key":"x"}',
            "not.on.allowlist": "nope",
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
        self.assertNotIn("http.url", kept)  # not allowlisted
        blob = json.dumps(kept)
        self.assertNotIn(SECRET, blob)
        self.assertNotIn("Bearer", blob)
        self.assertNotIn(GOOGLE, blob)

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
        self.assertEqual(run["evidence"][0]["url"],
                         "https://github.com/pandeyaby/why-next/commit/abc123")
        # Only allowlisted attr keys appear under spans.
        for s in run["spans"]:
            for key in s["attributes"]:
                self.assertIn(key, ALLOWED_ATTR_KEYS)
            self.assertEqual(s["events"], [])
            self.assertEqual(s["status_message"], "")

        self.assertIn("Poisoned run", index)
        self.assertIn("runs/poison.html", index)
        self.assertIn("../index.html", run_html)
        self.assertIn("Static snapshot", index)

    def test_cli_export_static(self):
        store = _poisoned_db(self.db)
        store.close()
        rc = main(["--db", self.db, "export-static", "--out", self.out])
        self.assertEqual(rc, 0)
        self.assertTrue(Path(self.out, "data", "report.json").is_file())
        assert_export_is_public(Path(self.out, "data", "report.json").read_text())


if __name__ == "__main__":
    unittest.main()
