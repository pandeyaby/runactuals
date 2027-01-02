# Changelog

All notable changes to this project are documented in this file.

## Unreleased

- `runactuals export-static --out DIR`: write a redacted, self-contained static
  dashboard (HTML + JSON) from the SQLite db for offline / GitHub Pages hosting.
  Allowlist-only export drops previews, headers, prompts, completions, tool-call
  arguments, and URL query strings.
- GitHub Pages workflow (`.github/workflows/pages.yml`) deploys committed `site/`
  on push to `main` and `workflow_dispatch` (inert until Pages is enabled).
- Drop-in example: official OpenAI Python SDK → RunActuals proxy → Gemini
  OpenAI-compatible API (`examples/openai_sdk_gemini.py`, `examples/README.md`)
- Proxy: measure OpenAI-compatible Gemini `/v1beta/openai/embeddings` via
  `models.countTokens` when the response omits usage; remap OpenAI-compat
  `Authorization: Bearer` to `x-goog-api-key` for that native countTokens call
- Gemini embedding spans: measure input tokens with free `models.countTokens` after
  responding (no client latency), fall back to chars/4 only on failure, and mark
  `runactuals.usage.source` as measured or estimated. Reports/dashboard/README label
  embedding cost measured, estimated, or mixed.

## [0.1.0a2] — 2027-01-02

Docs and packaging refresh so PyPI shows the live install path.

- README Install/Quickstart now points at the published PyPI package (`pip install --pre runactuals`), with checkout-only examples labeled separately
- Packaging metadata for PyPI: `project.urls`, keywords, author, PyPI badge, and DataCat link

[0.1.0a2]: https://github.com/pandeyaby/runactuals/releases/tag/v0.1.0a2

## [0.1.0a1] — 2027-01-01

First public alpha on PyPI.

- OTLP/HTTP ingest (protobuf or JSON, gzip OK), SQLite store, four claimed-vs-actual checks, GitHub commit+CI evidence adapter, dashboard, and synthetic `demo` path
- `runactuals replay` for read-only back-tests from TOML case files; CI evidence taken from the pushed head in the run window
- Recording HTTP proxy and MCP stdio wrapper for OpenAI, Anthropic, Gemini, and MCP traffic (tokens, latency, price-table cost; keys forwarded upstream and stripped from stored data)
- Real Gemini traffic fixes: decode compressed responses before parsing usage, estimate embedding tokens when the provider returns none, count thinking tokens as output, and compare agent cost claims with recorded spend
- Launch hygiene: CI badge, `python -m runactuals` as the documented CLI, optional `[dev]` extra for `opentelemetry-proto`, sdk-ts marked as a v0.2 stub
- Measured live Why Next? demo numbers and screenshots in the README
- Packaging for the alpha release: version bump to `0.1.0a1`, PyPI trusted-publishing (OIDC) release workflow, and release docs

[0.1.0a1]: https://github.com/pandeyaby/runactuals/releases/tag/v0.1.0a1
