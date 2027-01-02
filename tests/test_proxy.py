"""LLM HTTP proxy: forwards to a local fake provider and records redacted spans."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from runactuals import conventions as c
from runactuals.model import group_runs
from runactuals.prices import cost_usd
from runactuals.proxy import (apply_measured_embedding_tokens, build_spans,
                              count_tokens_headers, embedding_contents,
                              gemini_count_tokens_path, infer_route, serve_proxy,
                              sse_payloads, upstream_url)
from runactuals.record import SpanWriter
from runactuals.redact import REDACTED
from runactuals.store import Store

FAKE_OPENAI_KEY = "sk-test-aaaaaaaaaaaaaaaa"
FAKE_ANT_KEY = "sk-ant-bbbbbbbbbbbbbbbb"
FAKE_GEMINI_KEY = "AIzaSyFakeTestKeyAAAAAAAAAAAaa"


def wait_spans(store: Store, pred, timeout: float = 2.0):
    """Proxy responds before recording; wait briefly for matching spans."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        spans = store.spans()
        try:
            return next(s for s in spans if pred(s))
        except StopIteration:
            time.sleep(0.01)
    raise AssertionError("timed out waiting for recorded spans")


class FakeAPI(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _FakeHandler)
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []
        self.handler = self._default

    def _default(self, method, path, headers, body):
        path_only = path.split("?")[0]
        if (path_only.startswith("/v1/chat/completions") or path_only.startswith("/v1/responses")
                or path_only.endswith("/openai/chat/completions")):
            # OpenAI native and Gemini OpenAI-compatible chat shapes.
            model = "gpt-4o-mini"
            if "/openai/" in path_only:
                try:
                    model = json.loads(body.decode()).get("model") or "gemini-3.5-flash-lite"
                except (ValueError, UnicodeDecodeError):
                    model = "gemini-3.5-flash-lite"
            if b'"stream": true' in body or b'"stream":true' in body:
                usage = (
                    '{"usage":{"prompt_tokens":10,"completion_tokens":20},'
                    f'"choices":[{{"delta":{{}},"finish_reason":"stop"}}],"model":"{model}"}}'
                )
                payload = (
                    b'data: {"id":"c","choices":[{"delta":{"content":"hi"}}]}\n\n'
                    + b"data: " + usage.encode() + b"\n\n"
                    + b"data: [DONE]\n\n"
                )
                return 200, {"Content-Type": "text/event-stream"}, payload
            return 200, {"Content-Type": "application/json"}, json.dumps({
                "id": "chatcmpl-1", "model": model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "hello"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            }).encode()
        if path_only.startswith("/v1/messages"):
            return 200, {"Content-Type": "application/json"}, json.dumps({
                "id": "msg_1", "model": "claude-sonnet-4-20250514", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "hello"}],
                "usage": {"input_tokens": 8, "output_tokens": 16},
            }).encode()
        if "generateContent" in path or "streamGenerateContent" in path:
            return 200, {"Content-Type": "application/json"}, json.dumps({
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "hello"}]}}],
                "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 3, "totalTokenCount": 5},
            }).encode()
        if "countTokens" in path:
            return 200, {"Content-Type": "application/json"}, json.dumps({
                "totalTokens": 7,
            }).encode()
        if (path_only.endswith("/openai/embeddings") or path_only == "/v1/embeddings"
                or path_only.startswith("/v1/embeddings")):
            # OpenAI-shaped embeddings. Gemini OpenAI-compat often omits usage; OpenAI includes it.
            payload = {"object": "list", "data": [{"embedding": [0.1, 0.2], "index": 0}],
                       "model": "text-embedding-3-small"}
            if "/openai/" not in path_only:
                payload["usage"] = {"prompt_tokens": 4, "total_tokens": 4}
            else:
                try:
                    payload["model"] = json.loads(body.decode()).get("model") or "gemini-embedding-001"
                except (ValueError, UnicodeDecodeError):
                    payload["model"] = "gemini-embedding-001"
            return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()
        if "embedContent" in path or "batchEmbedContents" in path:
            # Mirror real Gemini native embeddings: no usageMetadata on the embed response.
            return 200, {"Content-Type": "application/json"}, json.dumps({
                "embedding": {"values": [0.1, 0.2]},
            }).encode()
        return 404, {"Content-Type": "application/json"}, b'{"error":"not mocked"}'

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class _FakeHandler(BaseHTTPRequestHandler):
    server: FakeAPI

    def log_message(self, *args):
        pass

    def _handle(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        headers = {k: v for k, v in self.headers.items()}
        self.server.requests.append((method, self.path, headers, body))
        status, hdrs, data = self.server.handler(method, self.path, headers, body)
        self.send_response(status)
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


class ProxyHarness:
    def __init__(self, db):
        self.fake = FakeAPI()
        threading.Thread(target=self.fake.serve_forever, daemon=True).start()
        self.store = Store(db)
        writer = SpanWriter(store=self.store, service_name="test-proxy")
        origin = self.fake.origin
        self.proxy = serve_proxy(
            writer, "127.0.0.1", 0,
            upstreams={"openai": origin, "anthropic": origin, "gemini": origin, "mcp": origin},
            agent="lesson-builder", timeout=5,
        )
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.proxy.server_address[1]}"

    def request(self, path, body=None, headers=None, method="POST"):
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        hdrs = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def close(self):
        self.proxy.shutdown()
        self.proxy.server_close()
        self.fake.shutdown()
        self.fake.server_close()
        self.store.close()


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.h = ProxyHarness(os.path.join(self.tmp.name, "ra.db"))

    def tearDown(self):
        self.h.close()
        self.tmp.cleanup()

    def test_healthz_does_not_hit_upstream(self):
        status, _, body = self.h.request("/healthz", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["role"], "proxy")
        self.assertEqual(self.h.fake.requests, [])

    def test_openai_chat_records_tokens_cost_and_forwards_key(self):
        status, _, body = self.h.request("/openai/v1/chat/completions", {
            "model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}],
        }, headers={"Authorization": f"Bearer {FAKE_OPENAI_KEY}"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["usage"]["prompt_tokens"], 10)
        # The upstream saw the real key (needed to make the call).
        _method, path, headers, _ = self.h.fake.requests[-1]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers.get("Authorization"), f"Bearer {FAKE_OPENAI_KEY}")
        spans = self.h.store.spans()
        stored = json.dumps(spans)
        self.assertNotIn(FAKE_OPENAI_KEY, stored)
        self.assertNotIn("sk-test-", stored)
        chat = next(s for s in spans if s["attributes"].get(c.GEN_AI_OPERATION) == c.OP_CHAT)
        a = chat["attributes"]
        self.assertEqual(a[c.GEN_AI_REQUEST_MODEL], "gpt-4o-mini")
        self.assertEqual(a[c.GEN_AI_INPUT_TOKENS], 10)
        self.assertEqual(a[c.GEN_AI_OUTPUT_TOKENS], 20)
        self.assertEqual(a[c.GEN_AI_PROVIDER], "openai")
        self.assertEqual(a[c.RA_COST_USD], cost_usd("gpt-4o-mini", 10, 20))
        self.assertGreater(a["runactuals.proxy.latency_ms"], 0)
        self.assertIn(REDACTED, a["runactuals.proxy.request_headers"])
        runs = group_runs(spans)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].agent, "lesson-builder")

    def test_implicit_v1_path_and_streaming_usage(self):
        status, _, body = self.h.request("/v1/chat/completions", {
            "model": "gpt-4o-mini", "stream": True, "messages": [{"role": "user", "content": "hi"}],
        })
        self.assertEqual(status, 200)
        self.assertIn(b"data: [DONE]", body)
        self.assertEqual(len(sse_payloads(body)), 2)
        chat = next(s for s in self.h.store.spans() if s["attributes"].get(c.GEN_AI_OPERATION) == c.OP_CHAT)
        self.assertEqual(chat["attributes"][c.GEN_AI_INPUT_TOKENS], 10)
        self.assertEqual(chat["attributes"][c.GEN_AI_OUTPUT_TOKENS], 20)

    def test_anthropic_and_gemini_and_embeddings(self):
        st, _, _ = self.h.request("/anthropic/v1/messages", {
            "model": "claude-sonnet-4-20250514", "max_tokens": 64,
            "messages": [{"role": "user", "content": "hi"}],
        }, headers={"x-api-key": FAKE_ANT_KEY, "anthropic-version": "2023-06-01"})
        self.assertEqual(st, 200)
        st, _, _ = self.h.request(
            f"/gemini/v1beta/models/gemini-2.0-flash:generateContent?key={FAKE_GEMINI_KEY}",
            {"contents": [{"parts": [{"text": "hi"}]}]},
        )
        self.assertEqual(st, 200)
        st, _, _ = self.h.request(
            "/gemini/v1beta/models/text-embedding-004:embedContent?key=" + FAKE_GEMINI_KEY,
            {"content": {"parts": [{"text": "hi"}]}},
        )
        self.assertEqual(st, 200)
        stored = json.dumps(self.h.store.spans())
        self.assertNotIn(FAKE_ANT_KEY, stored)
        self.assertNotIn(FAKE_GEMINI_KEY, stored)
        self.assertNotIn("AIza", stored)
        by_model = {s["attributes"].get(c.GEN_AI_REQUEST_MODEL): s
                    for s in self.h.store.spans() if c.GEN_AI_REQUEST_MODEL in s["attributes"]}
        ant = by_model["claude-sonnet-4-20250514"]
        self.assertEqual(ant["attributes"][c.GEN_AI_PROVIDER], "anthropic")
        self.assertEqual(ant["attributes"][c.GEN_AI_INPUT_TOKENS], 8)
        self.assertEqual(ant["attributes"][c.RA_COST_USD], cost_usd("claude-sonnet-4-20250514", 8, 16))
        gem = by_model["gemini-2.0-flash"]
        self.assertEqual(gem["attributes"][c.GEN_AI_PROVIDER], "gemini")
        self.assertEqual(gem["attributes"][c.GEN_AI_INPUT_TOKENS], 2)
        self.assertEqual(gem["attributes"][c.GEN_AI_OUTPUT_TOKENS], 3)
        self.assertEqual(gem["attributes"][c.RA_COST_USD], cost_usd("gemini-2.0-flash", 2, 3))
        self.assertIn(f"key={REDACTED}", gem["attributes"]["url.path"])
        emb = wait_spans(
            self.h.store,
            lambda s: (s["attributes"].get(c.GEN_AI_REQUEST_MODEL) == "text-embedding-004"
                       and s["attributes"].get(c.RA_USAGE_SOURCE) == c.USAGE_MEASURED),
        )
        self.assertEqual(emb["attributes"][c.GEN_AI_OPERATION], "embeddings")
        # Measured via free models.countTokens (embed response has no usageMetadata).
        self.assertEqual(emb["attributes"][c.GEN_AI_INPUT_TOKENS], 7)
        self.assertEqual(emb["attributes"][c.RA_USAGE_SOURCE], c.USAGE_MEASURED)
        self.assertEqual(emb["attributes"][c.RA_COST_USD], cost_usd("text-embedding-004", 7, 0))
        count_calls = [r for r in self.h.fake.requests if "countTokens" in r[1]]
        self.assertEqual(len(count_calls), 1)
        self.assertIn(FAKE_GEMINI_KEY, count_calls[0][1])  # key forwarded on countTokens
        stored = json.dumps(self.h.store.spans())
        self.assertNotIn(FAKE_GEMINI_KEY, stored)

    def test_gemini_embed_count_tokens_failure_falls_back_to_estimate(self):
        def handler(method, path, headers, body):
            if "countTokens" in path:
                return 500, {"Content-Type": "application/json"}, b'{"error":"boom"}'
            if "embedContent" in path:
                return 200, {"Content-Type": "application/json"}, json.dumps({
                    "embedding": {"values": [0.1]},
                }).encode()
            return 404, {"Content-Type": "application/json"}, b'{"error":"not mocked"}'
        self.h.fake.handler = handler
        text = "a" * 40
        st, _, body = self.h.request(
            f"/gemini/v1beta/models/gemini-embedding-001:embedContent?key={FAKE_GEMINI_KEY}",
            {"content": {"parts": [{"text": text}]}},
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["embedding"]["values"], [0.1])
        emb = wait_spans(self.h.store, lambda s: s["attributes"].get(c.GEN_AI_OPERATION) == "embeddings")
        a = emb["attributes"]
        self.assertEqual(a[c.GEN_AI_INPUT_TOKENS], 10)  # chars/4
        self.assertEqual(a[c.RA_USAGE_SOURCE], c.USAGE_ESTIMATED)
        self.assertEqual(a[c.RA_USAGE_ESTIMATED], "chars/4")
        self.assertAlmostEqual(a[c.RA_COST_USD], cost_usd("gemini-embedding-001", 10, 0))
        stored = json.dumps(self.h.store.spans())
        self.assertNotIn(FAKE_GEMINI_KEY, stored)

    def test_batch_embed_measures_via_count_tokens(self):
        def handler(method, path, headers, body):
            if "countTokens" in path:
                req = json.loads(body.decode())
                self.assertEqual(len(req["contents"]), 2)
                return 200, {"Content-Type": "application/json"}, json.dumps({
                    "totalTokens": 42,
                }).encode()
            if "batchEmbedContents" in path:
                return 200, {"Content-Type": "application/json"}, json.dumps({
                    "embeddings": [{"values": [0.1]}, {"values": [0.2]}],
                }).encode()
            return 404, {"Content-Type": "application/json"}, b'{"error":"not mocked"}'
        self.h.fake.handler = handler
        st, _, _ = self.h.request(
            "/gemini/v1beta/models/gemini-embedding-001:batchEmbedContents",
            {"requests": [
                {"model": "models/gemini-embedding-001", "content": {"parts": [{"text": "one"}]}},
                {"model": "models/gemini-embedding-001", "content": {"parts": [{"text": "two"}]}},
            ]},
            headers={"x-goog-api-key": FAKE_GEMINI_KEY},
        )
        self.assertEqual(st, 200)
        emb = wait_spans(
            self.h.store,
            lambda s: (s["attributes"].get(c.GEN_AI_OPERATION) == "embeddings"
                       and s["attributes"].get(c.RA_USAGE_SOURCE) == c.USAGE_MEASURED
                       and s["attributes"].get(c.GEN_AI_INPUT_TOKENS) == 42),
        )
        a = emb["attributes"]
        self.assertEqual(a[c.GEN_AI_INPUT_TOKENS], 42)
        self.assertEqual(a[c.RA_USAGE_SOURCE], c.USAGE_MEASURED)
        count_calls = [r for r in self.h.fake.requests if "countTokens" in r[1]]
        self.assertEqual(len(count_calls), 1)
        forwarded = {k.lower(): v for k, v in count_calls[0][2].items()}
        self.assertEqual(forwarded.get("x-goog-api-key"), FAKE_GEMINI_KEY)
        self.assertNotIn(FAKE_GEMINI_KEY, json.dumps(self.h.store.spans()))

    def test_count_tokens_does_not_delay_client_response(self):
        count_entered = threading.Event()
        release_count = threading.Event()
        response_seen = threading.Event()

        def handler(method, path, headers, body):
            if "countTokens" in path:
                count_entered.set()
                # Stay blocked until the test confirms the client already got the embed.
                self.assertTrue(release_count.wait(5.0), "countTokens was never released")
                return 200, {"Content-Type": "application/json"}, json.dumps({
                    "totalTokens": 3,
                }).encode()
            if "embedContent" in path:
                return 200, {"Content-Type": "application/json"}, json.dumps({
                    "embedding": {"values": [0.5]},
                }).encode()
            return 404, {"Content-Type": "application/json"}, b'{"error":"not mocked"}'
        self.h.fake.handler = handler
        result: dict = {}

        def client():
            st, _, body = self.h.request(
                "/gemini/v1beta/models/gemini-embedding-001:embedContent",
                {"content": {"parts": [{"text": "latency"}]}},
                headers={"x-goog-api-key": FAKE_GEMINI_KEY},
            )
            result["status"] = st
            result["body"] = body
            response_seen.set()

        t = threading.Thread(target=client)
        t.start()
        self.assertTrue(count_entered.wait(2.0), "countTokens was not called")
        self.assertTrue(response_seen.wait(2.0),
                        "client response was delayed until countTokens finished")
        self.assertEqual(result.get("status"), 200)
        # Provisional estimated span is durable before countTokens completes.
        emb = wait_spans(self.h.store,
                         lambda s: s["attributes"].get(c.GEN_AI_OPERATION) == "embeddings")
        self.assertEqual(emb["attributes"].get(c.RA_USAGE_SOURCE), c.USAGE_ESTIMATED)
        release_count.set()
        t.join(5.0)
        self.assertFalse(t.is_alive())
        emb = wait_spans(
            self.h.store,
            lambda s: (s["attributes"].get(c.GEN_AI_OPERATION) == "embeddings"
                       and s["attributes"].get(c.RA_USAGE_SOURCE) == c.USAGE_MEASURED),
        )
        self.assertEqual(emb["attributes"][c.GEN_AI_INPUT_TOKENS], 3)
        self.assertEqual(emb["attributes"][c.RA_USAGE_SOURCE], c.USAGE_MEASURED)

    def test_apply_measured_embedding_tokens_upgrades_estimate(self):
        spans = build_spans(
            "gemini", "POST", "/v1beta/models/gemini-embedding-001:embedContent",
            {}, json.dumps({"content": {"parts": [{"text": "abcd" * 25}]}}).encode(),
            200, {"Content-Type": "application/json"},
            json.dumps({"embedding": {"values": [0.1]}}).encode(),
            0, 1, "bot")
        emb = next(s for s in spans if s["attributes"].get(c.GEN_AI_OPERATION) == "embeddings")
        self.assertEqual(emb["attributes"][c.RA_USAGE_SOURCE], c.USAGE_ESTIMATED)
        self.assertTrue(apply_measured_embedding_tokens(spans, 11))
        self.assertEqual(emb["attributes"][c.GEN_AI_INPUT_TOKENS], 11)
        self.assertEqual(emb["attributes"][c.RA_USAGE_SOURCE], c.USAGE_MEASURED)
        self.assertNotIn(c.RA_USAGE_ESTIMATED, emb["attributes"])
        self.assertEqual(emb["attributes"][c.RA_COST_USD], cost_usd("gemini-embedding-001", 11, 0))

    def test_span_writer_export_false_skips_otlp(self):
        exports: list = []

        class FakeRecorder:
            def export(self, spans):
                exports.extend(spans)

        writer = SpanWriter(store=self.h.store, service_name="test-proxy")
        writer.recorder = FakeRecorder()
        spans = build_spans(
            "gemini", "POST", "/v1beta/models/gemini-embedding-001:embedContent",
            {}, json.dumps({"content": {"parts": [{"text": "hi"}]}}).encode(),
            200, {"Content-Type": "application/json"},
            json.dumps({"embedding": {"values": [0.1]}}).encode(),
            0, 1, "bot")
        writer.write(spans, export=False)
        self.assertEqual(exports, [])
        writer.write(spans, export=True)
        self.assertEqual(len(exports), len(spans))

    def test_traceparent_attaches_without_new_root(self):
        trace = "ab" * 16
        parent = "cd" * 8
        self.h.request("/openai/v1/chat/completions", {
            "model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}],
        }, headers={"traceparent": f"00-{trace}-{parent}-01"})
        spans = self.h.store.spans()
        self.assertEqual({s["trace_id"] for s in spans}, {trace})
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0]["parent_span_id"], parent)
        self.assertEqual(spans[0]["attributes"][c.GEN_AI_OPERATION], c.OP_CHAT)

    def test_unknown_path_is_not_an_open_proxy(self):
        status, _, body = self.h.request("/secret-internal/foo", {"a": 1})
        self.assertEqual(status, 404)
        self.assertEqual(self.h.fake.requests, [])
        self.assertIn(b"unknown path", body)

    def test_upstream_error_is_recorded(self):
        def fail(method, path, headers, body):
            raise ConnectionResetError("boom")
        # Swap handler to a close-the-connection style by shutting path: return 500 from a side
        # we simulate by pointing at a closed port via a one-off writer test of build_spans.
        spans = build_spans(
            "openai", "POST", "/v1/chat/completions", {},
            b'{"model":"gpt-4o-mini"}', 502, {}, b'{"error":"upstream error: timed out"}',
            1_000, 2_000, "proxy",
        )
        chat = next(s for s in spans if s["attributes"].get(c.GEN_AI_OPERATION) == c.OP_CHAT)
        self.assertEqual(chat["status_code"], 2)
        self.assertIn("502", chat["status_message"])

    def test_absolute_url_does_not_change_upstream_host(self):
        self.assertEqual(
            upstream_url("https://api.openai.com", "http://evil.example/v1/chat"),
            "https://api.openai.com/v1/chat",
        )
        self.assertEqual(
            upstream_url("https://api.openai.com", "//evil.example/v1/chat?key=1"),
            "https://api.openai.com/v1/chat?key=1",
        )

    def test_infer_routes(self):
        self.assertEqual(infer_route("/openai/v1/chat/completions", {})[0], "openai")
        self.assertEqual(infer_route("/v1/messages", {})[0], "anthropic")
        self.assertEqual(infer_route("/v1beta/models/g:generateContent", {})[0], "gemini")
        self.assertEqual(infer_route("/v1/embeddings", {})[0], "openai")
        self.assertEqual(
            infer_route("/gemini/v1beta/openai/chat/completions", {}),
            ("gemini", "/v1beta/openai/chat/completions"),
        )
        self.assertEqual(
            infer_route("/gemini/v1beta/openai/embeddings", {}),
            ("gemini", "/v1beta/openai/embeddings"),
        )
        self.assertIsNone(infer_route("/admin", {})[0])

    def test_gemini_openai_compat_chat_records_usage_and_cost(self):
        """OpenAI SDK pointed at Gemini's OpenAI-compatible endpoint via /gemini prefix."""
        status, _, body = self.h.request("/gemini/v1beta/openai/chat/completions", {
            "model": "gemini-3.5-flash-lite",
            "messages": [{"role": "user", "content": "hi"}],
        }, headers={
            "Authorization": f"Bearer {FAKE_GEMINI_KEY}",
            "x-runactuals-agent": "openai-sdk-gemini",
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["usage"]["prompt_tokens"], 10)
        _method, path, headers, _ = self.h.fake.requests[-1]
        self.assertEqual(path, "/v1beta/openai/chat/completions")
        self.assertEqual(headers.get("Authorization"), f"Bearer {FAKE_GEMINI_KEY}")
        chat = next(s for s in self.h.store.spans()
                    if s["attributes"].get(c.GEN_AI_OPERATION) == c.OP_CHAT)
        a = chat["attributes"]
        self.assertEqual(a[c.GEN_AI_PROVIDER], "gemini")
        self.assertEqual(a[c.GEN_AI_REQUEST_MODEL], "gemini-3.5-flash-lite")
        self.assertEqual(a[c.GEN_AI_INPUT_TOKENS], 10)
        self.assertEqual(a[c.GEN_AI_OUTPUT_TOKENS], 20)
        self.assertEqual(a[c.RA_COST_USD], cost_usd("gemini-3.5-flash-lite", 10, 20))
        runs = group_runs(self.h.store.spans())
        self.assertEqual(runs[0].agent, "openai-sdk-gemini")
        self.assertNotIn(FAKE_GEMINI_KEY, json.dumps(self.h.store.spans()))

    def test_gemini_openai_compat_embeddings_measure_via_count_tokens(self):
        """OpenAI-compat /embeddings with no usage → countTokens on the embed model."""
        def handler(method, path, headers, body):
            if "countTokens" in path:
                self.assertEqual(
                    path.split("?")[0],
                    "/v1beta/models/gemini-embedding-001:countTokens")
                req = json.loads(body.decode())
                self.assertEqual(req["contents"][0]["parts"][0]["text"], "hello world")
                return 200, {"Content-Type": "application/json"}, json.dumps({
                    "totalTokens": 3,
                }).encode()
            if path.split("?")[0].endswith("/openai/embeddings"):
                return 200, {"Content-Type": "application/json"}, json.dumps({
                    "object": "list",
                    "data": [{"embedding": [0.1, 0.2], "index": 0}],
                    "model": "gemini-embedding-001",
                }).encode()
            return 404, {"Content-Type": "application/json"}, b'{"error":"not mocked"}'
        self.h.fake.handler = handler
        st, _, body = self.h.request("/gemini/v1beta/openai/embeddings", {
            "model": "gemini-embedding-001", "input": "hello world",
        }, headers={
            "Authorization": f"Bearer {FAKE_GEMINI_KEY}",
            "x-runactuals-agent": "openai-sdk-gemini",
        })
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["data"][0]["embedding"], [0.1, 0.2])
        emb = wait_spans(
            self.h.store,
            lambda s: (s["attributes"].get(c.GEN_AI_OPERATION) == "embeddings"
                       and s["attributes"].get(c.RA_USAGE_SOURCE) == c.USAGE_MEASURED
                       and s["attributes"].get(c.GEN_AI_INPUT_TOKENS) == 3),
        )
        a = emb["attributes"]
        self.assertEqual(a[c.GEN_AI_PROVIDER], "gemini")
        self.assertEqual(a[c.GEN_AI_REQUEST_MODEL], "gemini-embedding-001")
        self.assertEqual(a[c.RA_COST_USD], cost_usd("gemini-embedding-001", 3, 0))
        count_calls = [r for r in self.h.fake.requests if "countTokens" in r[1]]
        self.assertEqual(len(count_calls), 1)
        forwarded = {k.lower(): v for k, v in count_calls[0][2].items()}
        # Native countTokens needs x-goog-api-key; Bearer from OpenAI SDK is remapped.
        self.assertEqual(forwarded.get("x-goog-api-key"), FAKE_GEMINI_KEY)
        self.assertNotIn("authorization", forwarded)
        self.assertNotIn(FAKE_GEMINI_KEY, json.dumps(self.h.store.spans()))

    def test_openai_compat_embedding_helpers(self):
        self.assertEqual(
            embedding_contents({"input": "ab"}),
            [{"parts": [{"text": "ab"}]}],
        )
        self.assertEqual(
            embedding_contents({"input": ["a", "b"]}),
            [{"parts": [{"text": "a"}]}, {"parts": [{"text": "b"}]}],
        )
        self.assertEqual(
            gemini_count_tokens_path("/v1beta/openai/embeddings", "gemini-embedding-001"),
            "/v1beta/models/gemini-embedding-001:countTokens",
        )
        self.assertEqual(
            gemini_count_tokens_path(
                "/v1beta/openai/embeddings?key=SECRET", "models/gemini-embedding-001"),
            "/v1beta/models/gemini-embedding-001:countTokens?key=SECRET",
        )
        self.assertIsNone(gemini_count_tokens_path("/v1beta/openai/embeddings"))
        remapped = count_tokens_headers(
            "/v1beta/openai/embeddings",
            {"Authorization": f"Bearer {FAKE_GEMINI_KEY}", "Accept": "application/json"},
        )
        self.assertEqual(remapped.get("x-goog-api-key"), FAKE_GEMINI_KEY)
        self.assertNotIn("Authorization", remapped)
        native = count_tokens_headers(
            "/v1beta/models/gemini-embedding-001:embedContent",
            {"Authorization": f"Bearer {FAKE_GEMINI_KEY}"},
        )
        self.assertEqual(native.get("Authorization"), f"Bearer {FAKE_GEMINI_KEY}")
        self.assertNotIn("x-goog-api-key", native)


if __name__ == "__main__":
    unittest.main()
