# RunActuals

[![CI](https://github.com/pandeyaby/runactuals/actions/workflows/ci.yml/badge.svg)](https://github.com/pandeyaby/runactuals/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/runactuals.svg)](https://pypi.org/project/runactuals/)

**Claims versus actuals, for every agent run.**

RunActuals is an open-source, self-hosted flight recorder for AI agents. It takes
OpenTelemetry traces and stops trusting what the agent says about itself. For every
run it answers four questions:

| | Question | How RunActuals answers it |
|---|---|---|
| 1 | **Did the run really succeed?** | Compares the claimed status with evidence from the outside world (a commit on the branch, a green CI run). It catches *false failures*, where a run was marked failed but actually shipped, and *false successes*, where a run says it's done but the evidence says otherwise. |
| 2 | **What did each result cost?** | Reports cost per **verified** outcome, not tokens per call. That's model cost plus recorded spend, divided by outcomes that were actually verified. If the agent reports a cost (a `cost` claim), it's compared with what was recorded. |
| 3 | **Is it stuck or drifting?** | Flags repeated identical tool calls, retry storms, tool storms, and quality that keeps dropping across scheduled runs. |
| 4 | **What did it touch?** | Keeps an audit timeline of approvals, sends, writes, posts, deletes, and spend. Any sensitive action with no approval reference gets flagged. |

It speaks OTLP/HTTP (protobuf or JSON, gzip OK) and follows the
[OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai).
It can also send the same stream on to
[DataCat](https://github.com/replit/datacat), Grafana, or any other OTLP backend.
RunActuals is meant to sit next to your APM, not replace it.

> Status: v0.1.0a3 (alpha). The Python package has no runtime dependencies (stdlib only).

## Install

```bash
pip install --pre runactuals
# or pin the alpha: pip install runactuals==0.1.0a3
```

`--pre` is required while only alpha versions exist on PyPI. An exact `==0.1.0a3`
pin also works without `--pre`.

## Quickstart (~60 seconds)

No clone needed. From any directory with Python 3.11+:

```bash
pip install --pre runactuals
python -m runactuals --db demo.db demo     # load synthetic lesson-builder runs and print the report
python -m runactuals --db demo.db serve    # dashboard + OTLP receiver
# open http://127.0.0.1:4318/
```

The `runactuals` console script works the same way once pip's script directory
(e.g. `~/.local/bin`) is on your `PATH`.

### From a repo checkout

Git clone + local install:

```bash
git clone https://github.com/pandeyaby/runactuals && cd runactuals
pip install .
python -m runactuals --db demo.db demo
python -m runactuals --db demo.db serve
```

Docker Compose (also needs a checkout):

```bash
git clone https://github.com/pandeyaby/runactuals && cd runactuals
docker compose up --build
open http://localhost:4318/      # dashboard, pre-seeded with synthetic demo runs
```

The demo output looks like this:

```
run                                    claimed      verified   verdict            cost  warnings
Build lesson: Thunder and Lightning    succeeded    succeeded  consistent     $ 0.0270
Build lesson: K-Pg Extinction          interrupted  succeeded  false_failure  $ 0.0270  repeated_tool_call
Build lesson: Mixed Numbers            failed       succeeded  false_failure  $ 0.0270
Build lesson: Telescopes               succeeded    failed     false_success  $ 0.0270
Build lesson: Tectonic Plates          failed       failed     consistent     $ 0.0370  repeated_tool_call, retry_storm
Build lesson: Area of Compound Shapes  succeeded    succeeded  consistent     $ 0.0270  quality_drift

runs=6 claimed_successes=3 verified_outcomes=4 false_failures=2 false_successes=1
total=$0.1720 cost_per_verified_outcome=$0.0430 (naive per claimed success $0.0573)
```

The demo data is synthetic (fake SHAs and CI run IDs, plus a fixture GitHub API), but
it runs through the real path: SDK → OTLP/HTTP → recorder → SQLite → evidence adapter
→ checks → dashboard.

## Live demo: real runs

[Live demo (snapshot, Jan 1, 2027)](https://pandeyaby.github.io/runactuals/) — redacted, read-only snapshot of real data.

Measured on the live recorder (exported Jan 1, 2027, 8:47 PM PT) from **Why Next?**
lesson-builder Gemini steps recorded through the RunActuals proxy. Window: first run
start **2026-11-29 16:52:35 PST** through last run start **2027-01-01 06:22:06 PST**
(from each run's `start_ns`). Summary numbers below are copied exactly from the
live `/api/report` payload ([trimmed summary](docs/demo/report-summary.json)).

![RunActuals live dashboard — 209 real Why Next? lesson-builder runs](docs/img/live-dashboard.png)

| Metric | Value |
|---|---|
| `runs` | 209 |
| `claimed_successes` | 175 |
| `verified_outcomes` | 87 |
| `total_usd` | 0.659094 |
| `cost_per_claimed_success` | 0.003766 |
| `cost_per_verified_outcome` | 0.007576 |
| `false_failures` | 0 |
| `false_successes` | 4 |

**Read the headline carefully.** **87 of 175** claimed successes have verified
outcomes (CI evidence). Cost per verified outcome (**$0.007576**) sits above the
naive cost per claimed success (**$0.003766**) because the verified denominator is
smaller. Latest evidence per run: **87 verified**, **4 refuted** (real CI failures),
and **2 unknown** (CI was cancelled, so the result is inconclusive). All **93** runs
that claim a commit now have evidence. The **114** `vectors` runs claim no commit and
stay unverified by design.

Gemini embedding responses carry no usage metadata. The proxy measures embedding
input tokens with the free `models.countTokens` call (after responding, so it does
not add latency), and falls back to a **4 characters per token** estimate only when
measurement fails. Spans are marked `runactuals.usage.source = measured|estimated`;
reports and the dashboard label embedding cost as measured, estimated, or mixed.
Chat tokens come from Gemini `usageMetadata`. A full-page capture of the same
dashboard is at [`docs/img/live-dashboard-full.png`](docs/img/live-dashboard-full.png).

## How RunActuals differs

RunActuals is an open-source project that checks what an agent or build run
*claims* (success, cost, commit) against external evidence—GitHub commit + CI,
and measured proxy cost—then surfaces false successes, false failures, and cost
per verified outcome. It ingests OTLP/HTTP traces and can forward that same
stream to other OTLP backends.

Use the projects below for tracing and LLM observability; use RunActuals for
claims-versus-evidence. They compose over OTLP.

| Project | Use it for |
|---|---|
| [Langfuse](https://langfuse.com/docs/observability/overview) | Open-source LLM observability and application tracing (prompts, responses, tokens, tools), built on OpenTelemetry. |
| [Arize Phoenix](https://arize.com/docs/phoenix) | Open-source platform to trace, evaluate, and improve AI agents on OpenTelemetry. |
| [OpenLLMetry](https://www.traceloop.com/docs/openllmetry/introduction) (Traceloop) | OpenTelemetry extensions that instrument LLM apps so you can export traces to Traceloop or your existing observability stack. |
| RunActuals | Claims vs evidence: false success/failure, cost per verified outcome; OTLP ingest and forward. |

## Why

Here's the case that started it. A scheduled lesson-building agent pushes a lesson
commit, then waits about 20 minutes for an end-to-end CI job. The scheduler times the
run out and marks it **failed/interrupted**, even though the commit already landed and
CI went green. Trace tools show a red span. RunActuals shows a **FALSE FAILURE** with
the commit SHA and the CI run ID as proof.

## Instrument an agent

### Python SDK (zero dependencies)

```python
from runactuals.sdk import Recorder

rec = Recorder("http://localhost:4318", service_name="lesson-builder")
with rec.run("lesson-builder", title="Build lesson: Telescopes") as run:
    run.llm("grok-4", input_tokens=9000, output_tokens=3500, cost_usd=0.0089)
    run.tool("git_push", {"branch": "visual-draft"})
    run.claim("git_commit", branch="visual-draft", revision=sha)      # optional: adapters can find it anyway
    run.audit("write", "github:org/repo@visual-draft", approval_ref="standing rule: drafts only")
    run.audit("spend", "Guide eval", approval_ref="under 5c a run", spend_usd=0.015)
    run.quality(27 / 27)
# A normal exit ends the run as "succeeded". An exception ends it as "failed";
# KeyboardInterrupt/SystemExit end it as "interrupted". Or call run.end(status, message).
```

### Any OpenTelemetry SDK

Point your OTLP/HTTP exporter at `http://localhost:4318/v1/traces`. One trace is one
run. The root span is the agent invocation. RunActuals reads these attributes:

| Attribute | Where | Meaning |
|---|---|---|
| `gen_ai.operation.name` | all | `invoke_agent` (root), `execute_tool`, `chat` |
| `gen_ai.agent.name` | root | agent name, which is matched against config |
| `gen_ai.tool.name`, `gen_ai.tool.call.arguments` | tool spans | loop detection |
| `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` | chat spans | usage |
| `runactuals.run.claimed_status` | root | `succeeded` / `failed` / `interrupted` (falls back to span status) |
| `runactuals.cost.usd` | any | model cost |
| `runactuals.quality.score` | root | 0..1, used for drift |
| `runactuals.retry` | tool spans | marks a retry |
| `runactuals.claim.kind`, `vcs.ref.head.name`, `vcs.ref.head.revision` | claim spans | what the agent says it produced |
| `runactuals.audit.action`, `.target`, `.actor`, `.approval_ref`, `runactuals.spend.usd` | audit spans | what it touched |

Every `gen_ai.*` attribute upstream is still marked *Development*, so names may change.
See `src/runactuals/conventions.py`.

## Evidence adapters

Adapters are configured per agent in TOML. See
[`examples/lesson-builder.toml`](examples/lesson-builder.toml):

```toml
[[agents]]
name = "lesson-builder"

[agents.evidence]
adapter = "github_commit_ci"
repo = "pandeyaby/why-next"
branch = "visual-draft"
message_regex = "^lesson: "
workflows = ["CI"]
grace_minutes = 45
```

**`github_commit_ci`** verifies that a commit landed on a branch and that its GitHub
Actions runs finished green. If the run claimed a SHA, the adapter checks that SHA on
the branch the claim named (falling back to the configured `branch`). If the run didn't
claim one (the usual case when a run gets killed), it looks for a matching commit on the
configured `branch` inside the run's time window plus `grace_minutes`.
Results:

- `verified`: the commit is on the branch and CI is green.
- `refuted`: no commit was found after the grace window, the commit isn't on the branch, or CI failed.
- `pending`: CI is still running, or the window is still open.
- `unknown`: the API call failed, or the latest CI attempt was **cancelled** (inconclusive — not counted as a false success). A later rerun of the same workflow on the same commit is preferred when one exists.

GitHub Actions runs only on the pushed head, not on every commit in a push. So the
CI verdict comes from the newest commit in the run's window, at or after the matched
commit, that has a workflow run. That's the run's final state. Auth options:

- `auth = "token"` (default): send `Authorization: Bearer $GITHUB_TOKEN` when set
  (needed for private repos).
- `auth = "gh"`: use the GitHub CLI's login; no token in env or config.
- `auth = "none"`: anonymous GitHub REST for **public** repos only. Never sends an
  Authorization header. Limited to **60 requests/hour**; when the rate limit is
  exhausted, verify stops cleanly and leaves remaining runs `pending` (not failed).
  Commit→CI lookups are cached so repeated runs on the same SHA cost one call.

For agents whose normal output isn't a commit (evals, indexers), set
`claims_only = true`: only runs that claim a commit are checked, instead of every
run without one being refuted. A run that claims a commit on a branch other than
the configured `branch` is still checked on the claimed branch (never silently
skipped).

`verify` is incremental: it skips runs that already have a final `verified` /
`refuted` evidence row and re-checks `pending` / `unknown` ones. Rows that were
`refuted` solely because CI was cancelled are also re-checked automatically (so
stored false successes from that case can heal without a full `--recheck`).
Pass `--recheck` to re-check every final row, or `--limit N` to bound a pass.
`serve --verify-config PATH --verify-every MINUTES` runs that same incremental
verify in a background thread (errors are logged; ingest keeps serving).
`--config` remains an alias for `--verify-config`.

From a repo checkout (the `examples/` configs are not shipped in the PyPI wheel):

```bash
runactuals --db runactuals.db verify --config examples/lesson-builder.toml --limit 20
runactuals --db runactuals.db serve --verify-config examples/lesson-builder.toml --verify-every 5
```

## Back-test on real history: `runactuals replay`

Before you instrument an agent, replay its past runs from a case file. Each case
gives a start time and the status the scheduler reported. The evidence adapter then
checks the real repository, read-only. See
[`examples/why-next-replay.toml`](examples/why-next-replay.toml): it covers 18 real
Why Next? lesson-builder runs from Nov 6–17, 2026. Eleven were marked failed or
interrupted, and seven were marked succeeded as controls.

From a repo checkout:

```bash
runactuals --db replay.db replay examples/why-next-replay.toml
```

Result ([`examples/why-next-replay.out.txt`](examples/why-next-replay.out.txt)):
- All 11 runs marked failed were flagged as false failures, each with its lesson
  commits and the green `validate` run.
- All 7 runs marked succeeded stayed consistent.
- For all 14 cases with ground truth, the pushed head matched the green tip that the
  builder's own later report named.

## Fan-out to DataCat / Grafana

```bash
runactuals serve --forward http://datacat:4318/v1/traces --forward http://alloy:4318/v1/traces
```

Each request body is forwarded as-is, with the same content type and encoding.


## Record every LLM and MCP call, without per-bot hooks

Point your SDKs at a recording proxy instead of instrumenting each bot. The
proxy forwards the request to the real provider, then writes a span to the
same store the dashboard already uses: model (or MCP tool), latency, token
counts, and cost from a price table. API keys are forwarded upstream and
stripped from everything that is stored.

```bash
# terminal 1: dashboard + OTLP collector
runactuals --db runactuals.db serve --proxy-port 8787

# or run the proxy as its own process (ships spans to the collector by default)
runactuals proxy --port 8787
```

Then aim the client at the proxy, not the provider:

```bash
export OPENAI_BASE_URL=http://127.0.0.1:8787/openai/v1
export ANTHROPIC_BASE_URL=http://127.0.0.1:8787/anthropic
# Google GenAI (Gemini API):
#   client = genai.Client(http_options={"base_url": "http://127.0.0.1:8787/gemini"})
# OpenAI Python SDK → Gemini OpenAI-compatible API
#   (https://ai.google.dev/gemini-api/docs/openai):
#   OpenAI(base_url="http://127.0.0.1:8787/gemini/v1beta/openai/")
```

Drop-in script + install/run steps:
[`examples/openai_sdk_gemini.py`](examples/openai_sdk_gemini.py) and
[`examples/README.md`](examples/README.md).

Paths the proxy accepts:

| Prefix | Default upstream | Typical client base URL |
|---|---|---|
| `/openai/...` | `https://api.openai.com` | `http://127.0.0.1:8787/openai/v1` |
| `/anthropic/...` | `https://api.anthropic.com` | `http://127.0.0.1:8787/anthropic` |
| `/gemini/...` | `https://generativelanguage.googleapis.com` | `http://127.0.0.1:8787/gemini` (native GenAI) or `…/gemini/v1beta/openai/` ([OpenAI-compatible](https://ai.google.dev/gemini-api/docs/openai)) |
| `/mcp/...` | none (set `--mcp-upstream`) | your MCP streamable-HTTP client |
| `/v1/chat/completions`, `/v1/embeddings`, `/v1/responses` | OpenAI upstream | `http://127.0.0.1:8787/v1` |
| `/v1/messages` | Anthropic upstream | |

Override an upstream with `--openai-upstream`, `--anthropic-upstream`,
`--gemini-upstream`, or `--mcp-upstream` (OpenAI-compatible hosts such as a
local vLLM work the same way). The proxy only talks to those configured
origins; it is not an open proxy.

Each call becomes a `chat` or `embeddings` span (`execute_tool` for MCP
`tools/call`) with:

- `gen_ai.request.model` / `gen_ai.tool.name`
- `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` when the provider reports them
- `runactuals.cost.usd` from the [price table](src/runactuals/prices.py) (USD per 1M tokens; unknown models leave cost unset)
- latency, HTTP status, and redacted request/response previews

If the request carries a W3C `traceparent` (or `x-runactuals-trace-id`), the
span joins that run. Otherwise the proxy opens a new run. Set
`x-runactuals-agent` to name the bot (default `proxy`). Streaming responses
are fully buffered so usage on the final chunk can be recorded; the client
still receives the complete stream.

Usage details that matter on real traffic:

- Compressed responses are decoded for recording only; the client gets the
  original bytes. The proxy asks upstream only for encodings it can decode
  (gzip, deflate), so brotli/zstd are dropped from `Accept-Encoding`.
- Gemini thinking tokens (`thoughtsTokenCount`) are counted as output, since
  they're billed as output.
- Gemini `embedContent` / `batchEmbedContents` responses carry no usage, and
  OpenAI-compatible `/v1beta/openai/embeddings` responses often omit usage too.
  The proxy calls `models.countTokens` on the same embedding model (free
  GetTokens; supports `gemini-embedding-001` and other embed models on the
  Developer API) after the client response, using the client's API key without
  storing it. Spans are marked `runactuals.usage.source = "measured"` and cost
  uses that count. If counting fails, input tokens fall back to 4 characters
  per token with `runactuals.usage.source = "estimated"` and
  `runactuals.usage.estimated = "chars/4"`.
- Reports, the dashboard, and `/api/report` expose `embedding_cost_source` as
  `measured`, `estimated`, or `mixed` when a run set includes embedding spans.
- A call with no usage at all gets `runactuals.cost.no_usage`, not $0.

### Cost claims

If an agent reports what a run cost, record it as a claim and RunActuals checks
it against the recorded cost (proxy price-table cost plus recorded spend):

```python
run.claim("cost", summary="builder's estimate", usd=0.015)
```

A claim off by more than 25% (and more than $0.0001) adds a
`cost_claim_mismatch` warning, e.g. `claimed $0.0150 but recorded $0.0078
(over-reported by $0.0072)`. Runs with nothing recorded aren't judged.

Cost rates go stale. Override them with a JSON file:

```bash
export RUNACTUALS_PRICES=./my-prices.json   # {"gemini-2.5-flash": {"input": 0.30, "output": 2.50}}
```

### MCP stdio wrapper

For servers that speak MCP over stdio (Content-Length framing or NDJSON):

```bash
runactuals wrap --agent lesson-builder -- my-mcp-server --flag
```

The wrapper sits between the client and the child, records `tools/call` (and
other JSON-RPC methods), and exits with the child's status.

### Routing Why Next? lesson-builder Gemini calls

The lesson builder can keep its existing Gemini client and only change the
base URL (the API key stays in the environment and is never written to the
store):

```python
from google import genai
client = genai.Client(http_options={"base_url": "http://127.0.0.1:8787/gemini"})
```

Each `generateContent` / `embedContent` call then shows up on the RunActuals
dashboard with token counts and price-table cost, so reports no longer need a
per-run Gemini estimate. To attach those calls to the builder's own run,
propagate a `traceparent` header from the SDK span, or set
`x-runactuals-trace-id` and `x-runactuals-agent: lesson-builder`.

Scripts that call `fetch` with a hard-coded Gemini URL (as the Why Next? Guide
eval and vector builder do) can be routed without code changes using
[`examples/why-next-proxy/gemini-preload.mjs`](examples/why-next-proxy/gemini-preload.mjs)
(from a repo checkout):

```bash
RA_TRACEPARENT=00-<trace>-<span>-01 RA_AGENT=guide-eval \
  node --import ./examples/why-next-proxy/gemini-preload.mjs scripts/eval/guide_eval.mjs
```

Measured on real Why Next? traffic (Nov 29, 2026): recorded chat tokens and cost
matched Gemini's own `usageMetadata` exactly. Embedding calls now prefer the same
provider `countTokens` numbers (with chars/4 only as fallback). See
[`examples/why-next-proxy/RESULTS.md`](examples/why-next-proxy/RESULTS.md).

## API

- `POST /v1/traces`: OTLP/HTTP. Set `RUNACTUALS_INGEST_TOKEN` to require `Authorization: Bearer …`.
- `GET /`: dashboard. `GET /runs/<trace_id>`: one run.
- `GET /api/report`: the four checks as JSON. `GET /healthz`.
- Proxy (default `http://127.0.0.1:8787`, or `serve --proxy-port`): `GET /healthz`, plus the path prefixes in the proxy section above.

## Development

From a repo checkout:

```bash
pip install -e ".[dev]"   # includes opentelemetry-proto so local unittest matches CI (0 skips)
cd tests && python3 -m unittest -v
```

The TypeScript SDK in `sdk-ts/` is planned for v0.2 and is not usable yet (stub only).

## Roadmap

- More evidence adapters: Vercel deployments, email/Slack send receipts, card spend, files on disk.
- Drift and false-failure alerts, sent out as OTLP metrics or webhooks.
- TypeScript SDK, plus auto-instrumentation for common agent frameworks.
- Optional Postgres storage.
- True streamed (not buffered) proxy responses; Azure OpenAI path mapping; live price feeds.

## License

Apache-2.0
