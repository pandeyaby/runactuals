# Changelog

All notable changes to this project are documented in this file.

## Unreleased

## [0.1.0a3] — 2027-01-02

Product and docs refresh since `v0.1.0a2` (PRs #8–#14).

- README: “How RunActuals differs” comparison section vs peer projects (#8)
- Anonymous GitHub evidence auth (`auth = "none"`), incremental `verify`, and
  `serve --verify-config` / `--verify-every` for background re-checks without a PAT (#9)
- Cancelled CI is inconclusive (not a false success); claims checked against the
  claimed branch/SHA; auto-recheck of cancel-only refutations (#10)
- README live-demo numbers refreshed from the Jan 1 8:47 PM PT recorder snapshot (#11)
- Gemini embedding tokens measured via free `models.countTokens` (chars/4 fallback),
  with `runactuals.usage.source` / report `embedding_cost_source` measured|estimated|mixed (#12)
- OpenAI SDK → Gemini OpenAI-compat drop-in example; proxy measures
  `/v1beta/openai/embeddings` via countTokens and remaps Bearer → `x-goog-api-key` (#13)
- `runactuals export-static --out DIR`: allowlisted redacted static dashboard +
  committed `site/` snapshot and inert GitHub Pages workflow (#14)

[0.1.0a3]: https://github.com/pandeyaby/runactuals/releases/tag/v0.1.0a3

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
