# Aster & Oak — Campaign Intelligence API

FastAPI + PostgreSQL + LLM service. It ingests a messy ad-ops export (`data/campaigns_raw.json`), cleans and validates each row deterministically, uses an LLM with **forced tool calling** to normalise the channel, infer the objective and score health from 0 to 100, stores the result in Postgres and serves it through a small API.

## How to run

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt

docker compose up -d db           # Postgres 16 on localhost:5432 (or use a Neon/Supabase URL)
cp .env.example .env              # Windows: copy .env.example .env  -> then put your API key in .env

uvicorn app.main:app --reload
```
Open http://localhost:8000/docs (Swagger UI).

```bash
curl -X POST localhost:8000/campaigns/ingest                 # reads data/campaigns_raw.json
curl "localhost:8000/campaigns?channel=meta&min_score=60"
curl localhost:8000/campaigns/cmp_002
curl localhost:8000/campaigns/insights
pytest -q                                                    # 41 tests, SQLite + mock LLM, no key needed
```

`LLM_PROVIDER=auto` picks Anthropic if `ANTHROPIC_API_KEY` is set, otherwise OpenAI if `OPENAI_API_KEY` is set, otherwise an offline `mock`. Set `LLM_MODEL` to the model you were given. If that model rejects `temperature`, leave `LLM_TEMPERATURE` empty.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| POST | `/campaigns/ingest` | No body reads `CAMPAIGNS_FILE`. A body can be `{"campaigns":[...]}` or a list. Returns a success/failure summary for every row. |
| GET | `/campaigns` | Filters: `channel`, `objective`, `min_score`, `max_score`, `enrichment_source`, plus `limit`/`offset`. |
| GET | `/campaigns/{id}` | Returns 404 if the id is unknown. |
| GET | `/campaigns/insights` | Builds SQL aggregates, then asks the LLM for 2–3 portfolio observations (falls back to rules if the LLM fails). |
| GET | `/health` | Liveness check and the active model. |

## Pipeline

```
raw row ─► clean_row()  (deterministic: parse, reject, flag)
        ─► dedupe within batch (first wins, dupes reported)
        ─► content-hash check (unchanged + already LLM-enriched → skip, no model call)
        ─► LLM tool call ─► Pydantic validate ─► retry with error fed back (×2) ─► rule-based fallback
        ─► eval self-check (rule channel vs LLM channel, ROAS-vs-score sanity)
        ─► upsert, one transaction per row
```

## Key design choices

**Data cleaning policy.** The source data is messy, and these are the choices made for each case:

| Case | Decision | Why |
|---|---|---|
| `"42,500"` spend | Clean to `42500` | Formatting noise; the value is clear. |
| `cmp_013` (`"lots"`, `"many"`, "DO NOT USE") | **Reject** | Junk/test row. The numbers are unusable. |
| Duplicate `cmp_008` | **Reject the 2nd occurrence**, flag the 1st with `duplicate_id_in_source` | The numbers differ slightly, so they can't be merged safely. The first row wins and the duplicate shows up in the summary. |
| `cmp_014` spend `-1200` | Keep the row, set spend to **NULL**, flag `negative_spend_nulled` | Looks like a credit or refund adjustment. The rest of the row is plausible, and storing −1200 would corrupt ROAS. |
| Negative clicks / impressions / conversions | **Reject** | These are physically impossible. |
| `cmp_012` influencer, everything else null | Keep, flag `no_tracking`; the prompt caps its score at ≤25 | It's ₹3.5L of real spend that can't be measured, which is exactly what the business needs to see. |
| `cmp_006` spend 0 (owned email) | Keep, flag `zero_spend`, ROAS = NULL | No divide-by-zero. ROAS isn't meaningful for owned channels. |
| Blank name (`cmp_011`) | NULL, flag `missing_name` | The description still gives enough context. |
| SMS impressions null | Keep, flag `missing_impressions` | Normal for SMS. CTR is left NULL. |

NULL always means *unknown*. Unknown values are never silently turned into 0.

**Schema.** `campaigns` uses the source id as its primary key, so re-ingest is an upsert. Metrics are stored as typed columns (`Numeric` for money, `BigInteger` for counts). Derived metrics (CTR, CVR, CPA, CPM, ROAS) are stored too, so they can be filtered. `flags` is JSONB. The table also keeps `raw` JSONB for lineage, a `CHECK` constraint on 0–100 for health_score, and indexes on channel, objective and score. `ingest_runs` and `ingest_row_results` keep an audit trail of what failed in each run and why.

## AI & prompt choices

- **What the model is asked to do.** It gets one campaign per call. It has to map the raw channel to a 7-value enum, infer one of 4 objectives, and give a health score judged *against the campaign's own objective* (an awareness video isn't punished for low ROAS), plus a one-sentence rationale citing a metric. The prompt includes a ROAS rubric anchored to a D2C skincare margin (break-even ≈1.5×) and explicit rules for flags like `no_tracking`.
- **The model never does arithmetic.** CTR, CVR, CPA, CPM and ROAS are computed in Python and passed in. LLMs are bad at division and good at judgement.
- **Structured output via forced tool calling** (`tool_choice` forces the specific tool on both Anthropic and OpenAI). The JSON Schema is hand-written so it's valid in OpenAI strict mode too: all fields required, `additionalProperties: false`, enums for channel and objective. Pydantic then validates again (`extra="forbid"`, score 0–100), because the provider's schema enforcement isn't trusted on its own. Nothing is parsed from free text.
- **Prompt-injection hygiene.** Campaign data is wrapped in `<data>` tags, and the system prompt says it's untrusted data.
- **Failure handling.** There are two layers. The SDK retries transport errors (429, 5xx, timeouts). Our loop retries *content* errors: a validation failure or a missing tool call. Each retry feeds the exact validation error back to the model. After 2 retries the row falls back to a deterministic rule-based enrichment, marked `enrichment_source="fallback"` with the error stored. The row is never lost, and the summary says it was degraded. Fallback rows *are* retried by the LLM on the next ingest, so re-ingest heals them.
- **Self-check eval.** A deterministic alias table also maps the channel. If it's confident and disagrees with the LLM, the row gets the flag `eval_channel_disagreement`. A second check flags `eval_score_inconsistent_with_roas` when ROAS < 1 but the score is ≥ 70.
- **Temperature 0** for repeatable output. One call per campaign, run in parallel (`LLM_CONCURRENCY`), which keeps the blast radius of a bad response to a single row.

## What I'd do with more time

Alembic migrations instead of `create_all`. Async ingest with a job id for large files. Prompt and version tracking stored per row. A small golden set to measure LLM-vs-human agreement on objective and score. Per-channel benchmarks (CPM, CTR) passed into the prompt instead of absolute thresholds. Run tests against Postgres in CI with testcontainers. Auth and rate limiting on the API.
