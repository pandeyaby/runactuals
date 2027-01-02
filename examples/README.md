# Examples

## OpenAI SDK → RunActuals proxy → Gemini

[`openai_sdk_gemini.py`](openai_sdk_gemini.py) uses the official
[`openai`](https://pypi.org/project/openai/) Python SDK with a one-line
`base_url` change so traffic goes through the RunActuals recording proxy to
Gemini's OpenAI-compatible API
([Google docs](https://ai.google.dev/gemini-api/docs/openai):
`https://generativelanguage.googleapis.com/v1beta/openai/`,
`chat.completions` and `embeddings`).

### Install

```bash
pip install --pre runactuals openai
# from a checkout you can instead: pip install -e . && pip install openai
```

### Run

Terminal 1 — dashboard + proxy (same SQLite store):

```bash
runactuals --db runactuals.db serve --proxy-port 8787
```

Terminal 2 — one real chat completion and one real embedding
(reads `GEMINI_API_KEY`; never prints the key):

```bash
export GEMINI_API_KEY=your-real-key
python examples/openai_sdk_gemini.py
```

The script sets `x-runactuals-agent: openai-sdk-gemini` and uses:

```python
OpenAI(base_url="http://127.0.0.1:8787/gemini/v1beta/openai/")
```

Chat and embeddings share one W3C `traceparent` from a `runactuals.sdk.Recorder`
run (OTLP to `:4318`), so the proxy attaches both calls to a single agent run
instead of two. A bare shared `traceparent` without an SDK root also joins the
spans into one trace, but then the report has no `invoke_agent` root / agent
name — the Recorder root is what makes `runs=1` show up as `openai-sdk-gemini`.

The chat prompt includes a short factual blurb about RunActuals and asks for a
one-sentence summary (so the model does not invent a product description).

Then inspect what was recorded:

```bash
runactuals --db runactuals.db report
# dashboard: http://127.0.0.1:4318/
```

### Measured run

Real run of `e07271c`, Jan 1, 2027 at 10:06 PM PT, fresh db, real Gemini key.
The chat model's wording varies from run to run; numbers below are from this run.

stdout:

```
chat model: gemini-3.5-flash-lite
chat: RunActuals is an open-source, self-hosted flight recorder for AI agents that ingests OpenTelemetry traces, records LLM calls via a local proxy, and verifies agent claims against external evidence like GitHub and CI.
embedding model: gemini-embedding-001
embedding: dim=3072 preview=[0.002490370301529765, 0.021650755777955055, 0.03601684048771858, -0.07600630819797516]
trace: b073a85a20f21f747225dcb7bcfc9643
```

`runactuals report`:

```
run                                    claimed      verified   verdict            cost  warnings
OpenAI SDK → Gemini via proxy          succeeded    unverified consistent     $ 0.0001  

runs=1 claimed_successes=1 verified_outcomes=0 false_failures=0 false_successes=0
total=$0.0001 cost_per_verified_outcome=n/a (naive per claimed success $0.0001)
embedding cost measured (embedding_cost_source=measured)
audit_events=0 flagged=0
```

Spans from the db: chat `gemini-3.5-flash-lite` had input_tokens 120 and
output_tokens 45, costing $0.0001485. Embeddings `gemini-embedding-001` had
input_tokens 12 (`usage.source` measured), costing $0.0000018. Both are under
`invoke_agent openai-sdk-gemini`.

### Same one-line change on other SDKs

These proxy prefixes are covered by RunActuals proxy unit tests (fake upstream).
This repo's live drop-in script above is Gemini-only.

**OpenAI SDK → OpenAI** (proxy-tested; not exercised by `openai_sdk_gemini.py`):

```python
OpenAI(base_url="http://127.0.0.1:8787/openai/v1")
```

**Anthropic SDK → Anthropic** (proxy-tested; not exercised by `openai_sdk_gemini.py`):

```python
Anthropic(base_url="http://127.0.0.1:8787/anthropic")
```

**Google GenAI SDK → Gemini native** (see main README / why-next-proxy):

```python
genai.Client(http_options={"base_url": "http://127.0.0.1:8787/gemini"})
```

## Other examples in this directory

- [`lesson-builder.toml`](lesson-builder.toml) — evidence-adapter config
- [`why-next-replay.toml`](why-next-replay.toml) — replay cases
- [`why-next-proxy/`](why-next-proxy/) — Node preload that routes Why Next? Gemini `fetch` calls through the proxy
