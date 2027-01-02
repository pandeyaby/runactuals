#!/usr/bin/env python3
"""Drop-in OpenAI SDK → RunActuals proxy → Gemini OpenAI-compatible API.

Google documents Gemini's OpenAI-compatible endpoint at
https://ai.google.dev/gemini-api/docs/openai
(base URL ``https://generativelanguage.googleapis.com/v1beta/openai/``,
``chat.completions`` and ``embeddings``).

The only change from a normal OpenAI-SDK + Gemini client is ``base_url``:

    base_url="http://127.0.0.1:8787/gemini/v1beta/openai/"

Requires ``GEMINI_API_KEY`` in the environment. The key is sent to the proxy
(and forwarded upstream) and is never printed.
"""

from __future__ import annotations

import os
import sys

from openai import OpenAI

AGENT = "openai-sdk-gemini"
PROXY_BASE = "http://127.0.0.1:8787/gemini/v1beta/openai/"
# gemini-2.0-flash is shut down; use a current priced model (see ai.google.dev/gemini-api/docs/models).
CHAT_MODEL = "gemini-3.5-flash-lite"
EMBED_MODEL = "gemini-embedding-001"


def main() -> int:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("Set GEMINI_API_KEY to a real Gemini API key, then re-run.", file=sys.stderr)
        return 1

    client = OpenAI(
        api_key=api_key,
        base_url=PROXY_BASE,
        default_headers={"x-runactuals-agent": AGENT},
    )

    chat = client.chat.completions.create(
        model=CHAT_MODEL,
        messages=[
            {"role": "system", "content": "Reply in one short sentence."},
            {"role": "user", "content": "What is RunActuals in one sentence?"},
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
