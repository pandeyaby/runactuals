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

> **Placeholder — fill from a real run.**
>
> This section intentionally has no fabricated sample output, costs, token
> counts, or screenshots. After you run the commands above on a machine with a
> real `GEMINI_API_KEY`, paste the script stdout, a `runactuals report` excerpt
> for agent `openai-sdk-gemini`, and (optionally) a dashboard screenshot here.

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
