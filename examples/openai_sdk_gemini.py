#!/usr/bin/env python3
"""Drop-in OpenAI SDK → RunActuals proxy → Gemini OpenAI-compatible API.

Google documents Gemini's OpenAI-compatible endpoint at
https://ai.google.dev/gemini-api/docs/openai
(base URL ``https://generativelanguage.googleapis.com/v1beta/openai/``,
``chat.completions`` and ``embeddings``).

The only change from a normal OpenAI-SDK + Gemini client is ``base_url``:

    base_url="http://127.0.0.1:8787/gemini/v1beta/openai/"

Both calls share one W3C ``traceparent`` from a ``runactuals.sdk.Recorder``
run so the proxy attaches them to a single agent run (chat + embeddings,
combined cost). Requires ``runactuals serve --proxy-port 8787`` so OTLP
ingest (4318) and the proxy (8787) share a store.

Requires ``GEMINI_API_KEY`` in the environment. The key is sent to the proxy
(and forwarded upstream) and is never printed.
"""

from __future__ import annotations

import os
import sys

from openai import OpenAI

from runactuals.sdk import Recorder

AGENT = "openai-sdk-gemini"
PROXY_BASE = "http://127.0.0.1:8787/gemini/v1beta/openai/"
OTLP_ENDPOINT = "http://127.0.0.1:4318"
# gemini-2.0-flash is shut down; use a current priced model (see ai.google.dev/gemini-api/docs/models).
CHAT_MODEL = "gemini-3.5-flash-lite"
EMBED_MODEL = "gemini-embedding-001"

# Short factual blurb so the model summarizes RunActuals instead of guessing.
RUNACTUALS_BLURB = (
    "RunActuals is an open-source, self-hosted flight recorder for AI agents. "
    "It ingests OpenTelemetry traces, records LLM calls through a local proxy "
    "(tokens, latency, price-table cost), and checks what a run claims "
    "(success, cost, commit) against external evidence such as GitHub commit "
    "and CI — surfacing false successes, false failures, and cost per "
    "verified outcome."
)


def main() -> int:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("Set GEMINI_API_KEY to a real Gemini API key, then re-run.", file=sys.stderr)
        return 1

    # One invoke_agent root on the collector; proxy spans join via traceparent.
    rec = Recorder(OTLP_ENDPOINT, service_name=AGENT)
    with rec.run(AGENT, title="OpenAI SDK → Gemini via proxy") as run:
        traceparent = f"00-{run.trace_id}-{run.span_id}-01"
        client = OpenAI(
            api_key=api_key,
            base_url=PROXY_BASE,
            default_headers={
                "x-runactuals-agent": AGENT,
                "traceparent": traceparent,
            },
        )

        chat = client.chat.completions.create(
            model=CHAT_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Summarize only the facts in the user message. "
                        "Reply in exactly one short sentence. Do not invent details."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Facts about RunActuals:\n{RUNACTUALS_BLURB}\n\n"
                        "Summarize RunActuals in one sentence."
                    ),
                },
            ],
        )
        print("chat model:", chat.model)
        print("chat:", (chat.choices[0].message.content or "").strip())

        emb = client.embeddings.create(
            model=EMBED_MODEL,
            input="RunActuals records LLM calls through a local proxy.",
        )
        vector = emb.data[0].embedding
        print("embedding model:", emb.model)
        print(f"embedding: dim={len(vector)} preview={vector[:4]}")
        print("trace:", run.trace_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
