"""Regressions found by routing real Why Next? Gemini traffic through the proxy (Nov 29, 2026).

The response shapes below are copied from real gemini-3.1-flash-lite / gemini-embedding-001
responses (values only, no content):
- Node's fetch asks for gzip, so the provider answers gzip-compressed. The proxy used to parse
  the compressed bytes, find no usage, and record 0 tokens and no cost for every call.
- embedContent / batchEmbedContents return no usageMetadata at all. The proxy used to record
  those calls as $0.00, i.e. free.
- gemini-3.1-flash-lite (the Guide's default model) was missing from the price table.
"""

from __future__ import annotations

import gzip
import json
import os
import tempfile
import unittest
import zlib

from runactuals import conventions as c
from runactuals.adapters import build_adapter
from runactuals.checks import build_report, cost_claim_warnings
from runactuals.model import group_runs
from runactuals.prices import cost_usd, lookup
from runactuals.proxy import (accept_encoding_for_upstream, build_spans, decode_body,
                              gemini_count_tokens_path, request_text_chars)

from helpers import root, span
from test_proxy import ProxyHarness

GEN_RESPONSE = {
    "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [{"text": "ok"}]}}],
    "usageMetadata": {"promptTokenCount": 641, "candidatesTokenCount": 56, "totalTokenCount": 697,
                      "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 641}],
                      "serviceTier": "standard"},
    "modelVersion": "gemini-3.1-flash-lite",
}
EMBED_RESPONSE = {"embedding": {"values": [0.01] * 8}}  # real shape: no usageMetadata
BATCH_EMBED_RESPONSE = {"embeddings": [{"values": [0.01] * 8}, {"values": [0.02] * 8}]}


def spans_for(path, req, resp_body, resp_headers=None, status=200):
    return build_spans("gemini", "POST", path, {"content-type": "application/json"},
                       json.dumps(req).encode(), status, resp_headers or {"Content-Type": "application/json"},
                       resp_body, 0, 1_000_000, "bot")


def child(spans):
    return [s for s in spans if s["attributes"].get(c.GEN_AI_OPERATION) != c.OP_INVOKE_AGENT][0]["attributes"]


class DecodeTest(unittest.TestCase):
    def test_gzip_deflate_and_identity(self):
        raw = b'{"a": 1}'
        self.assertEqual(decode_body(gzip.compress(raw), {"Content-Encoding": "gzip"}), raw)
        self.assertEqual(decode_body(zlib.compress(raw), {"content-encoding": "deflate"}), raw)
        raw_deflate = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        body = raw_deflate.compress(raw) + raw_deflate.flush()
        self.assertEqual(decode_body(body, {"content-encoding": "deflate"}), raw)
        self.assertEqual(decode_body(raw, {}), raw)
        self.assertIsNone(decode_body(b"\x00\x01", {"content-encoding": "br"}))
        self.assertIsNone(decode_body(b"not gzip", {"content-encoding": "gzip"}))

    def test_accept_encoding_keeps_only_what_we_can_decode(self):
        self.assertEqual(accept_encoding_for_upstream("gzip, deflate, br, zstd"), "gzip, deflate")
        self.assertEqual(accept_encoding_for_upstream("br"), "identity")
        self.assertEqual(accept_encoding_for_upstream(None), "identity")

    def test_request_text_chars(self):
        self.assertEqual(request_text_chars({"content": {"parts": [{"text": "abcd"}, {"text": "ef"}]}}), 6)
        self.assertEqual(request_text_chars({"requests": [{"content": {"parts": [{"text": "abc"}]}},
                                                          {"content": {"parts": [{"text": "de"}]}}]}), 5)
        self.assertEqual(request_text_chars({"input": ["ab", "cde"]}), 5)


class GeminiUsageTest(unittest.TestCase):
    def test_gzipped_generate_content_records_usage_and_cost(self):
        body = gzip.compress(json.dumps(GEN_RESPONSE).encode())
        a = child(spans_for("/v1beta/models/gemini-3.1-flash-lite:generateContent", {"contents": []},
                            body, {"Content-Type": "application/json", "Content-Encoding": "gzip"}))
        self.assertEqual(a[c.GEN_AI_INPUT_TOKENS], 641)
        self.assertEqual(a[c.GEN_AI_OUTPUT_TOKENS], 56)
        self.assertAlmostEqual(a[c.RA_COST_USD], 641 * 0.25e-6 + 56 * 1.50e-6, places=12)
        self.assertNotIn("runactuals.cost.unknown_model", a)
        self.assertIn("usageMetadata", a["runactuals.proxy.response_preview"])

    def test_thinking_tokens_are_billed_as_output(self):
        resp = json.loads(json.dumps(GEN_RESPONSE))
        resp["usageMetadata"]["thoughtsTokenCount"] = 100
        a = child(spans_for("/v1beta/models/gemini-3.1-flash-lite:generateContent", {}, json.dumps(resp).encode()))
        self.assertEqual(a[c.GEN_AI_OUTPUT_TOKENS], 156)

    def test_embed_without_usage_is_estimated_not_free(self):
        text = "x" * 400
        a = child(spans_for("/v1beta/models/gemini-embedding-001:embedContent",
                            {"content": {"parts": [{"text": text}]}}, json.dumps(EMBED_RESPONSE).encode()))
        self.assertEqual(a[c.GEN_AI_INPUT_TOKENS], 100)
        self.assertEqual(a[c.RA_USAGE_SOURCE], c.USAGE_ESTIMATED)
        self.assertEqual(a[c.RA_USAGE_ESTIMATED], "chars/4")
        self.assertAlmostEqual(a[c.RA_COST_USD], 100 * 0.15e-6, places=12)

    def test_embed_with_measured_count_tokens_overrides_estimate(self):
        text = "x" * 400
        spans = build_spans(
            "gemini", "POST", "/v1beta/models/gemini-embedding-001:embedContent",
            {"content-type": "application/json"},
            json.dumps({"content": {"parts": [{"text": text}]}}).encode(),
            200, {"Content-Type": "application/json"}, json.dumps(EMBED_RESPONSE).encode(),
            0, 1_000_000, "bot", embedding_tokens=87)
        a = child(spans)
        self.assertEqual(a[c.GEN_AI_INPUT_TOKENS], 87)
        self.assertEqual(a[c.RA_USAGE_SOURCE], c.USAGE_MEASURED)
        self.assertNotIn(c.RA_USAGE_ESTIMATED, a)
        self.assertAlmostEqual(a[c.RA_COST_USD], 87 * 0.15e-6, places=12)

    def test_batch_embed_without_usage_is_estimated(self):
        req = {"requests": [{"model": "models/gemini-embedding-001", "content": {"parts": [{"text": "y" * 80}]}},
                            {"model": "models/gemini-embedding-001", "content": {"parts": [{"text": "z" * 40}]}}]}
        a = child(spans_for("/v1beta/models/gemini-embedding-001:batchEmbedContents", req,
                            json.dumps(BATCH_EMBED_RESPONSE).encode()))
        self.assertEqual(a[c.GEN_AI_INPUT_TOKENS], 30)
        self.assertEqual(a[c.GEN_AI_REQUEST_MODEL], "gemini-embedding-001")
        self.assertEqual(a[c.RA_USAGE_SOURCE], c.USAGE_ESTIMATED)

    def test_count_tokens_path_mapping(self):
        self.assertEqual(
            gemini_count_tokens_path("/v1beta/models/gemini-embedding-001:embedContent?key=SECRET"),
            "/v1beta/models/gemini-embedding-001:countTokens?key=SECRET")
        self.assertEqual(
            gemini_count_tokens_path("/v1beta/models/text-embedding-004:batchEmbedContents"),
            "/v1beta/models/text-embedding-004:countTokens")
        self.assertIsNone(gemini_count_tokens_path("/v1beta/models/gemini-2.0-flash:generateContent"))
        self.assertEqual(
            gemini_count_tokens_path("/v1beta/openai/embeddings", "gemini-embedding-001"),
            "/v1beta/models/gemini-embedding-001:countTokens")
        self.assertIsNone(gemini_count_tokens_path("/v1beta/openai/embeddings"))

    def test_no_usage_on_chat_is_unknown_not_zero(self):
        a = child(spans_for("/v1beta/models/gemini-3.1-flash-lite:generateContent", {},
                            json.dumps({"candidates": []}).encode()))
        self.assertNotIn(c.RA_COST_USD, a)
        self.assertTrue(a["runactuals.cost.no_usage"])

    def test_undecodable_body_is_flagged(self):
        a = child(spans_for("/v1beta/models/gemini-3.1-flash-lite:generateContent", {}, b"\x8b\x00junk",
                            {"Content-Type": "application/json", "Content-Encoding": "br"}))
        self.assertTrue(a["runactuals.usage.undecodable_encoding"])
        self.assertNotIn(c.RA_COST_USD, a)

    def test_price_rows(self):
        self.assertEqual(lookup("gemini-3.1-flash-lite"), {"input": 0.25, "output": 1.50})
        self.assertEqual(lookup("models/gemini-3.1-pro-preview")["output"], 12.00)
        self.assertEqual(lookup("gemini-3.5-flash-lite")["input"], 0.30)
        self.assertEqual(lookup("gemini-3-flash-preview")["input"], 0.50)  # unchanged
        self.assertEqual(cost_usd("gemini-embedding-001", 1_000_000), 0.15)


class GzipThroughProxyTest(unittest.TestCase):
    """End to end: a client that asks for gzip gets gzip back, and usage is still recorded."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.h = ProxyHarness(os.path.join(self.tmp.name, "ra.db"))

        def handler(method, path, headers, body):
            raw = json.dumps(GEN_RESPONSE).encode()
            accept = {k.lower(): v for k, v in headers.items()}.get("accept-encoding", "")
            self.seen_accept = accept
            if "gzip" in accept:
                return 200, {"Content-Type": "application/json", "Content-Encoding": "gzip"}, gzip.compress(raw)
            return 200, {"Content-Type": "application/json"}, raw
        self.h.fake.handler = handler

    def tearDown(self):
        self.h.close()
        self.tmp.cleanup()

    def test_gzip_round_trip(self):
        st, hdrs, body = self.h.request("/gemini/v1beta/models/gemini-3.1-flash-lite:generateContent",
                                        {"contents": [{"parts": [{"text": "hi"}]}]},
                                        headers={"Accept-Encoding": "gzip, deflate, br"})
        self.assertEqual(st, 200)
        self.assertEqual(self.seen_accept, "gzip, deflate")  # br stripped
        self.assertEqual(hdrs.get("Content-Encoding"), "gzip")
        self.assertEqual(json.loads(gzip.decompress(body))["usageMetadata"]["promptTokenCount"], 641)
        a = [s["attributes"] for s in self.h.store.spans() if c.GEN_AI_INPUT_TOKENS in s["attributes"]][0]
        self.assertEqual((a[c.GEN_AI_INPUT_TOKENS], a[c.GEN_AI_OUTPUT_TOKENS]), (641, 56))


class CostClaimTest(unittest.TestCase):
    def _run(self, claimed_usd, recorded=0.0078):
        return group_runs([
            root(),
            span(**{c.GEN_AI_OPERATION: c.OP_CHAT, c.RA_COST_USD: recorded}),
            span(**{c.RA_CLAIM_KIND: "cost", "runactuals.claim.usd": claimed_usd}),
        ])[0]

    def test_over_and_under_reporting_are_flagged(self):
        over = cost_claim_warnings(self._run(0.015))
        self.assertEqual(over[0]["kind"], "cost_claim_mismatch")
        self.assertIn("over-reported", over[0]["message"])
        self.assertIn("under-reported", cost_claim_warnings(self._run(0.0))[0]["message"])

    def test_close_claim_passes(self):
        self.assertEqual(cost_claim_warnings(self._run(0.0080)), [])
        self.assertEqual(cost_claim_warnings(self._run(0.0002, recorded=0.000174)), [])  # within $0.0001

    def test_nothing_recorded_is_not_judged(self):
        self.assertEqual(cost_claim_warnings(self._run(0.015, recorded=0.0)), [])

    def test_in_report(self):
        r = self._run(0.0)
        spans = [r.root] + r.spans
        rep = build_report(spans, {})
        self.assertEqual(rep.warnings[r.trace_id][0]["kind"], "cost_claim_mismatch")


class ClaimsOnlyTest(unittest.TestCase):
    def test_runs_without_a_claimed_commit_are_skipped(self):
        def fetch(path):
            raise AssertionError("should not call GitHub: " + path)
        a = build_adapter({"adapter": "github_commit_ci", "repo": "o/r", "branch": "main",
                           "claims_only": True}, fetch=fetch, now=lambda: 2e9)
        self.assertIsNone(a.check(group_runs([root()])[0]))

    def test_claimed_commit_is_still_checked(self):
        calls = []

        def fetch(path):
            calls.append(path)
            if "/commits?" in path:
                return []
            if "/compare/" in path:
                return {"status": "diverged"}
            raise AssertionError(path)
        a = build_adapter({"adapter": "github_commit_ci", "repo": "o/r", "branch": "main",
                           "claims_only": True}, fetch=fetch, now=lambda: 2e9)
        run = group_runs([root(), span(**{c.RA_CLAIM_KIND: "git_commit", c.VCS_REF_HEAD_NAME: "main",
                                          c.VCS_REF_HEAD_REVISION: "14c36050"})])[0]
        e = a.check(run)
        self.assertEqual(e.status, "refuted")
        self.assertIn("not on main", e.summary)

    def test_claim_on_other_branch_is_checked_not_skipped(self):
        calls = []

        def fetch(path):
            calls.append(path)
            if "/commits?" in path:
                return []
            if "/compare/" in path:
                return {"status": "diverged"}
            raise AssertionError(path)
        a = build_adapter({"adapter": "github_commit_ci", "repo": "o/r", "branch": "visual-draft",
                           "claims_only": True}, fetch=fetch, now=lambda: 2e9)
        run = group_runs([root(), span(**{c.RA_CLAIM_KIND: "git_commit", c.VCS_REF_HEAD_NAME: "main",
                                          c.VCS_REF_HEAD_REVISION: "69f24ab9"})])[0]
        self.assertTrue(a.applies(run))
        e = a.check(run)
        self.assertEqual(e.status, "refuted")
        self.assertIn("not on main", e.summary)
        self.assertTrue(any("/compare/main..." in p for p in calls))


if __name__ == "__main__":
    unittest.main()
