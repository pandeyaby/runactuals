# RunActuals on real Why Next? traffic (Nov 29, 2026)

Three real Gemini workloads from [pandeyaby/why-next](https://github.com/pandeyaby/why-next)
`main` at `53fbe597`, each run inside a RunActuals SDK run, with every Gemini call going
through `runactuals proxy` (via `gemini-preload.mjs`, no why-next code changes).
"Provider" means Gemini's own numbers: `usageMetadata` on `generateContent` responses,
and the free `countTokens` endpoint for embedding text (embedding responses carry no usage).
Costs are list prices, paid tier, from `src/runactuals/prices.py`.

## Before this fix (main @ 3a1f0fcf)

Two-case Guide eval smoke run, 4 real calls:

| | recorded | provider |
|---|---|---|
| chat tokens in / out | 0 / 0 | 1,481 / 123 |
| chat cost | none (`unknown_model`) | $0.000555 |
| embedding cost | $0.00 ("free") | 23 tokens, $0.0000035 |

Causes: Node's `fetch` asks for gzip, so the proxy parsed compressed bytes and found no
usage; `gemini-3.1-flash-lite` wasn't in the price table; embedding responses have no usage.

## After (this branch)

| workload | calls | recorded tokens | recorded cost | provider tokens | provider cost | script / agent estimate |
|---|---|---|---|---|---|---|
| Live Guide eval, 27 cases: chat `gemini-3.1-flash-lite` | 27 | 20,775 in / 1,693 out | $0.0077333 | 20,775 in / 1,693 out | $0.0077333 | none printed by the script; the lesson builder usually reports "~1–2¢" |
| Live Guide eval: query embeddings `gemini-embedding-001` | 27 | 295 (chars/4, estimated)* | $0.0000443 | 269 | $0.0000404 | — |
| Vector build, 1 lesson + 1 query: `batchEmbedContents` | 2 | 1,158 (chars/4, estimated)* | $0.0001737 | 1,100 | $0.0001650 | script: ~1,159 tokens, "~$0.0002" |

\* Recorded under the older chars/4 path before the proxy measured embeddings via
`countTokens`. Current proxy behavior marks those spans `runactuals.usage.source =
measured` when `countTokens` succeeds (cost uses the measured count) and
`estimated` only on measurement failure; reports label embedding cost measured /
estimated / mixed to match.

Chat usage matched the provider exactly. Embedding estimates ran +9.7% and +5.3% over
`countTokens`. The lesson builder's usual 1–2¢ estimate for the live eval is about 2x the
recorded $0.0078.

## The checks on those runs

Evidence: `probe.toml` (`github_commit_ci`, branch `main`, workflow `validate`, `claims_only`).

| run | claim | verdict |
|---|---|---|
| Live Guide eval | ran against `53fbe597` on main | verified: on main, CI `validate` green (run 46326511269) |
| Live Guide eval | cost $0.015 (builder's estimate) | `cost_claim_mismatch`: over-reported by $0.0072 |
| Vector build | built from `53fbe597` on main | verified |
| Vector build | cost $0.0002 (script's own line) | consistent (within $0.0001 of $0.000174) |
| Smoke eval, **deliberately false** | `14c36050` (visual-draft critique fixes) is on main | refuted, `FALSE SUCCESS`: "claimed commit 14c36050 is not on main" |
| Smoke eval, **deliberately false** | cost $0.00, "no paid calls" | `cost_claim_mismatch`: under-reported by $0.0006 |
| Drift | 63 real past eval pass rates (backfilled from result files) + today's 26/27 | no drift (0.96 steady), correct |
| Drift, counterfactual | same, plus the stubbed 5/27 result file from 12:16 PM PT | `quality_drift`: 0.96 → 0.70 |

Total paid Gemini usage for this whole exercise, at list price: about $0.0090.
