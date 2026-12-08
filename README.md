# Aster & Oak — Campaign Intelligence API

A small backend service that takes a **messy marketing export** (`data/campaigns_raw.json`, ~14 ad campaigns from Meta, Google, YouTube, email, SMS and influencers), **cleans** it, uses an **LLM** to turn each campaign into structured intelligence (canonical channel, objective, health score 0–100 and a one-line rationale), **stores** it in PostgreSQL and serves it through a **FastAPI** API.

**Stack:** Python 3.11+ · FastAPI · SQLAlchemy 2 · PostgreSQL (SQLite for tests and quick local runs) · Pydantic v2 · Anthropic / OpenAI SDKs (plus any OpenAI-compatible API such as Groq or xAI Grok)

---

## Table of contents

1. [What it does, in one picture](#1-what-it-does-in-one-picture)
2. [Requirements coverage](#2-requirements-coverage)
3. [How to run](#3-how-to-run)
4. [Configuration and API keys](#4-configuration-and-api-keys)
5. [Using the API (with real responses)](#5-using-the-api-with-real-responses)
6. [Project structure](#6-project-structure)
7. [How a row flows through the pipeline](#7-how-a-row-flows-through-the-pipeline)
8. [Data cleaning policy](#8-data-cleaning-policy)
9. [Database schema](#9-database-schema)
10. [AI & prompt choices](#10-ai--prompt-choices)
11. [Failure handling](#11-failure-handling)
12. [Tests](#12-tests)
13. [Postgres vs SQLite](#13-postgres-vs-sqlite)
14. [What I'd do with more time](#14-what-id-do-with-more-time)

---

## 1. What it does, in one picture

```
data/campaigns_raw.json
        │
        ▼
POST /campaigns/ingest
        │
        ├─ 1. clean_row()        deterministic Python: parse "42,500" → 42500, reject junk,
        │                        flag missing/odd values, compute CTR/CVR/CPA/CPM/ROAS
        ├─ 2. dedupe             same id twice in one file → keep first, reject second
        ├─ 3. content hash       row unchanged since last run? → skip the LLM call
        ├─ 4. LLM tool call      model must call `record_campaign_enrichment`
        │                        → {channel, objective, health_score, health_rationale}
        ├─ 5. validate + retry   Pydantic validation; on error, feed the error back (×2)
        ├─ 6. fallback           still failing → rule-based enrichment, row is never lost
        ├─ 7. self-check eval    rule-based channel vs LLM channel, ROAS-vs-score sanity
        └─ 8. upsert             one DB transaction per row + audit trail of the run
        │
        ▼
PostgreSQL  ──►  GET /campaigns  (filters)
                 GET /campaigns/{id}
                 GET /campaigns/insights  (SQL aggregates → LLM → 2–3 observations)
```

---

## 2. Requirements coverage

| Requirement | Status | Where |
|---|---|---|
| **Core 1:** `POST /campaigns/ingest` reads raw campaigns and processes each one | ✅ | [`app/main.py`](app/main.py), [`app/ingest.py`](app/ingest.py) |
| **Core 2:** LLM enrichment via structured output (channel, objective, health_score 0–100, rationale) | ✅ Forced tool calling + Pydantic | [`app/llm.py`](app/llm.py), [`app/schemas.py`](app/schemas.py) |
| **Core 3:** Persistence in PostgreSQL, schema designed | ✅ | [`app/models.py`](app/models.py), [`docker-compose.yml`](docker-compose.yml) |
| **Core 4:** `GET /campaigns` with filters + `GET /campaigns/{id}` | ✅ channel, objective, min/max score, enrichment source, paging | [`app/main.py`](app/main.py) |
| **Core 5:** Failure handling, per-row success/failure summary | ✅ retry → fallback, every row reported with a reason | [`app/llm.py`](app/llm.py), [`app/ingest.py`](app/ingest.py) |
| **Stretch:** `GET /campaigns/insights` | ✅ | [`app/main.py`](app/main.py), [`app/llm.py`](app/llm.py) |
| **Stretch:** Lightweight eval / self-check | ✅ channel cross-check + score sanity flag | [`app/rules.py`](app/rules.py), [`app/ingest.py`](app/ingest.py) |
| **Stretch:** Idempotent re-ingest | ✅ upsert by id + content hash skip | [`app/ingest.py`](app/ingest.py) |
| **Stretch:** Tests for parsing/validation | ✅ 41 tests, no API key needed | [`tests/`](tests/) |

---

## 3. How to run

### Prerequisites
- Python 3.11 or newer
- One of: Docker (for local Postgres) **or** a free hosted Postgres (Neon / Supabase) **or** nothing (SQLite, see §13)
- An LLM API key (optional: without one, the app runs with an offline `mock` model)

### Step 1 — Install

```bash
git clone https://github.com/ridaparveen/fullStack-AI.git
cd fullStack-AI

python -m venv .venv
.venv\Scripts\activate              # Windows
# source .venv/bin/activate         # macOS / Linux

pip install -r requirements.txt
```

### Step 2 — Start a database (pick one)

| Option | Command / action | `DATABASE_URL` in `.env` |
|---|---|---|
| **Docker Postgres** (default) | `docker compose up -d db` | `postgresql+psycopg://postgres:postgres@localhost:5432/campaigns` |
| **Neon / Supabase** | Create a free project, copy its connection string | `postgresql+psycopg://USER:PASS@HOST/DB?sslmode=require` |
| **SQLite** (no install) | nothing | `sqlite:///./campaigns.db` |

Tables are created automatically on startup.

### Step 3 — Configure

```bash
copy .env.example .env              # Windows
# cp .env.example .env              # macOS / Linux
```

Open `.env` and set your API key and model (see §4). **Never put a real key in `.env.example`**. Only `.env` is git-ignored.

### Step 4 — Run the API

```bash
uvicorn app.main:app --reload
```

Open **http://localhost:8000/docs** (Swagger UI). In VS Code you can also use the **"Run API (uvicorn)"** launch config and the ready-made calls in [`requests.http`](requests.http).

> `--reload` restarts on `.py` changes only. After editing `.env`, stop (Ctrl+C) and start the server again.

### Step 5 — Try it

```bash
curl -X POST localhost:8000/campaigns/ingest
curl "localhost:8000/campaigns?channel=meta&min_score=60"
curl localhost:8000/campaigns/cmp_012
curl localhost:8000/campaigns/insights
pytest -q
```

---

## 4. Configuration and API keys

All configuration comes from environment variables, loaded from `.env` by [`app/config.py`](app/config.py). **Keys are never hardcoded.**

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | local Docker Postgres | SQLAlchemy URL |
| `LLM_PROVIDER` | `auto` | `auto` \| `anthropic` \| `openai` \| `mock` |
| `LLM_MODEL` | provider default | Model name, e.g. the one given for the exercise |
| `ANTHROPIC_API_KEY` | empty | Anthropic key |
| `OPENAI_API_KEY` | empty | OpenAI key **or** the key of any OpenAI-compatible provider |
| `OPENAI_BASE_URL` | empty (= api.openai.com) | Point the OpenAI client at another provider |
| `LLM_TEMPERATURE` | `0` | Leave empty if the model rejects `temperature` |
| `LLM_MAX_RETRIES` | `2` | Content-level retries before fallback |
| `LLM_TIMEOUT_SECONDS` | `30` | Per-request timeout |
| `LLM_CONCURRENCY` | `4` | Parallel LLM calls during ingest |
| `CAMPAIGNS_FILE` | `data/campaigns_raw.json` | File read when ingest has no body |

**How the provider is chosen (`LLM_PROVIDER=auto`):** Anthropic if `ANTHROPIC_API_KEY` is set → otherwise OpenAI(-compatible) if `OPENAI_API_KEY` is set → otherwise `mock`.

### Example `.env` per provider

```env
# OpenAI
LLM_PROVIDER=auto
OPENAI_API_KEY=sk-...
LLM_MODEL=gpt-4o-mini

# Anthropic
LLM_PROVIDER=auto
ANTHROPIC_API_KEY=sk-ant-...
LLM_MODEL=<model you were given>

# Groq (OpenAI-compatible; used while developing this project)
LLM_PROVIDER=openai
OPENAI_API_KEY=gsk_...
OPENAI_BASE_URL=https://api.groq.com/openai/v1
LLM_MODEL=openai/gpt-oss-120b

# xAI Grok (OpenAI-compatible)
LLM_PROVIDER=openai
OPENAI_API_KEY=xai-...
OPENAI_BASE_URL=https://api.x.ai/v1
LLM_MODEL=<a grok model from console.x.ai>
```

**Check which model is live:** `GET /health` → `{"status":"ok","llm_model":"openai/gpt-oss-120b"}`. If it says `"mock"`, no key was picked up.

---

## 5. Using the API (with real responses)

The responses below come from a real run against Groq `openai/gpt-oss-120b`. LLM wording and scores can differ by a point or two between runs; counts and IDs are deterministic.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness + active model |
| POST | `/campaigns/ingest` | Clean, enrich and store campaigns; returns a per-row summary |
| GET | `/campaigns` | List with filters |
| GET | `/campaigns/{id}` | One campaign (404 if unknown) |
| GET | `/campaigns/insights` | Portfolio aggregates + 2–3 LLM observations |

### `POST /campaigns/ingest`

The body is optional. **With no body** it reads `CAMPAIGNS_FILE`. You can also send `{"campaigns": [...]}` or a bare list `[...]`. (In Swagger, leave the request body box **empty**.)

```json
{
  "run_id": 1,
  "total_rows": 15,
  "succeeded": 13,
  "failed": 2,
  "counts": { "created": 13, "rejected": 2 },
  "rows": [
    { "row_index": 0, "campaign_id": "cmp_001", "status": "created", "reason": null,
      "enrichment_source": "llm", "flags": [] },
    { "row_index": 5, "campaign_id": "cmp_006", "status": "created", "reason": null,
      "enrichment_source": "llm", "flags": ["zero_spend"] },
    { "row_index": 12, "campaign_id": "cmp_013", "status": "rejected",
      "reason": "junk/test row (name or description marks it as draft/test)",
      "enrichment_source": null, "flags": [] },
    { "row_index": 13, "campaign_id": "cmp_008", "status": "rejected",
      "reason": "duplicate id in batch; first occurrence (row 7) kept",
      "enrichment_source": null, "flags": [] }
  ]
}
```

Row `status` values:

| Status | Meaning |
|---|---|
| `created` | New campaign stored |
| `updated` | Existing campaign re-enriched (data changed, or the previous run had used the fallback) |
| `unchanged` | Same content as last time and already LLM-enriched, so **no model call** was made |
| `rejected` | Failed validation; `reason` says why |

Running ingest a second time returns `"counts": {"unchanged": 13, "rejected": 2}`, so there are no duplicates and no wasted LLM calls.

### `GET /campaigns`

Query parameters (all optional, combined with AND):

| Param | Example | Notes |
|---|---|---|
| `channel` | `meta` | `meta, google, youtube, email, sms, influencer, other` |
| `objective` | `conversion` | `awareness, consideration, conversion, retention` |
| `min_score` / `max_score` | `60` | 0–100; outside the range returns 422 |
| `enrichment_source` | `fallback` | `llm` or `fallback`, useful to find degraded rows |
| `limit` / `offset` | `50` / `0` | Paging; ordered by score (high → low) |

Results from a real run:

| Query | Result |
|---|---|
| `?channel=google` | 3: `cmp_004` (95), `cmp_005` (75), `cmp_010` (75) |
| `?channel=meta&min_score=60` | 4: `cmp_001` (92), `cmp_002` (92), `cmp_007` (85), `cmp_008` (84) |
| `?objective=awareness` | 3: `cmp_003` (35), `cmp_011` (25), `cmp_012` (20) |
| `?max_score=40` | 3: `cmp_003`, `cmp_011`, `cmp_012` |
| `?channel=google&objective=awareness` | `[]`: correct, all Google campaigns are conversion |
| `?min_score=150` | **422** validation error |

### `GET /campaigns/{id}`

`GET /campaigns/cmp_012`:

```json
{
  "id": "cmp_012",
  "name": "Influencer flat-fee — mega creator (one-off)",
  "raw_channel": "influencer",
  "channel": "influencer",
  "objective": "awareness",
  "health_score": 20,
  "health_rationale": "No tracking flag limits measurability; performance cannot be evaluated.",
  "enrichment_source": "llm",
  "llm_model": "openai/gpt-oss-120b",
  "enrichment_error": null,
  "spend": 350000.0,
  "impressions": null, "clicks": null, "conversions": null, "revenue": null,
  "ctr": null, "cvr": null, "cpa": null, "cpm": null, "roas": null,
  "flags": ["no_tracking"],
  "eval_rule_channel": "influencer",
  "eval_channel_agrees": true
}
```

`GET /campaigns/cmp_999` → **404** `{"detail": "campaign 'cmp_999' not found"}`

### `GET /campaigns/insights`

Aggregates are computed in SQL/Python, and only those numbers are sent to the LLM.

```json
{
  "source": "llm",
  "error": null,
  "aggregates": {
    "totals": { "spend": 1341000.0, "revenue": 13515000.0, "blended_roas": 10.08 },
    "by_channel": { "google": { "campaigns": 3, "spend": 337000.0, "revenue": 4126000.0, "roas": 12.24 }, "...": {} }
  },
  "observations": [
    { "title": "Influencer flat-fee campaign delivering no measurable revenue",
      "detail": "The mega-creator deal (cmp_012) spent INR 350,000 (~26% of total media spend) with no tracking and no attributable revenue...",
      "campaign_ids": ["cmp_012"] },
    { "title": "YouTube awareness ads under-performing",
      "detail": "Combined YouTube spend of INR 136,000 returned INR 84,000 (ROAS 0.62)...",
      "campaign_ids": ["cmp_003", "cmp_011"] },
    { "title": "High-ROAS Google branded search and Meta retargeting ripe for scaling",
      "detail": "cmp_004 at ROAS 70 and cmp_002 at ROAS 34.6...",
      "campaign_ids": ["cmp_004", "cmp_002"] }
  ]
}
```

If the LLM fails, `source` is `"fallback"`, `error` holds the reason, and the observations come from deterministic rules.

---

## 6. Project structure

```
app/
  main.py       FastAPI app and the 5 endpoints (thin: parse request → call service → return)
  config.py     Settings from environment variables / .env
  db.py         Engine, session, table creation (Postgres or SQLite from DATABASE_URL)
  models.py     SQLAlchemy tables: campaigns, ingest_runs, ingest_row_results
  schemas.py    Pydantic contracts: LLM output (strict), tool JSON schemas, API responses
  cleaning.py   Deterministic parsing/validation: clean_row(), parse_number(), derived metrics
  rules.py      Rule-based channel/objective/health: used for fallback AND the eval self-check
  llm.py        Provider adapters (Anthropic / OpenAI-compatible / mock), prompts, retry loop
  ingest.py     Orchestration: dedupe, hash skip, parallel enrichment, eval, upsert, audit
data/
  campaigns_raw.json   The messy input
tests/
  test_cleaning.py     Parsing / rejection / flag rules
  test_llm.py          Retry-with-feedback, fallback, schema validation (fake LLM clients)
  test_api.py          End-to-end through FastAPI on SQLite + mock LLM
requests.http          Click-to-run demo calls (VS Code REST Client)
docker-compose.yml     Postgres 16
```

---

## 7. How a row flows through the pipeline

1. **Load.** No body → read `data/campaigns_raw.json`.
2. **Clean** (`clean_row`, pure Python, no LLM):
   - numbers given as strings with commas (`"42,500"`) → `42500`
   - junk/test rows → raise `RowRejected("...reason...")`
   - impossible values (negative clicks) → reject
   - suspicious but usable values → keep, set to NULL, add a **flag**
   - derived metrics computed here: CTR, CVR, CPA, CPM, ROAS (NULL when the denominator is missing/zero)
3. **Dedupe** inside the batch: first occurrence wins, later ones are rejected with the row number kept.
4. **Hash check:** if the raw row's SHA-256 matches what is stored **and** it was LLM-enriched last time → `unchanged`, no model call.
5. **Enrich** (in parallel, `LLM_CONCURRENCY` workers): one LLM call per campaign, forced to call the tool.
6. **Validate** the tool arguments with Pydantic. On failure → retry with the error message → after 2 retries → rule-based fallback.
7. **Eval self-check:** compare the LLM channel with the rule channel; check ROAS vs score.
8. **Upsert** with **one transaction per row**, so one bad row can't roll back others. Every row's outcome is also written to `ingest_row_results`.

---

## 8. Data cleaning policy

The data is intentionally messy. There's no single correct cleaning, so these are the choices and why:

| Case | Decision | Why |
|---|---|---|
| `"42,500"` spend | Clean to `42500` | Formatting noise; the value is clear. |
| `cmp_013` (`"lots"`, `"many"`, "DO NOT USE") | **Reject** | Junk/test row; numbers are unusable. |
| Duplicate `cmp_008` | **Reject the 2nd occurrence**, flag the 1st `duplicate_id_in_source` | Numbers differ slightly, so they can't be merged safely. First wins; the duplicate shows in the summary. |
| `cmp_014` spend `-1200` | Keep, set spend **NULL**, flag `negative_spend_nulled` | Looks like a refund/credit. The rest is plausible; −1200 would corrupt ROAS. |
| Negative clicks / impressions / conversions | **Reject** | Physically impossible. |
| `cmp_012` influencer, all metrics null | Keep, flag `no_tracking`; prompt caps score ≤ 25 | ₹3.5L of real, unmeasurable spend, which is exactly what the business needs to see. |
| `cmp_006` spend 0 (owned email) | Keep, flag `zero_spend`, ROAS NULL | No divide-by-zero; ROAS isn't meaningful for owned channels. |
| Blank name (`cmp_011`) | NULL, flag `missing_name` | The description still gives enough context. |
| SMS impressions null | Keep, flag `missing_impressions` | Normal for SMS; CTR left NULL. |

**Rule:** NULL always means *unknown*. Unknown values are never silently turned into 0.

---

## 9. Database schema

**`campaigns`** holds one row per campaign. The source id is the primary key, so re-ingest is an upsert.

| Column group | Columns | Notes |
|---|---|---|
| Identity | `id` (PK), `name`, `description`, `raw_channel` | `raw_channel` kept as-is for lineage |
| Enrichment | `channel`, `objective`, `health_score`, `health_rationale` | `CHECK (health_score BETWEEN 0 AND 100)`; indexed |
| Provenance | `enrichment_source` (`llm`/`fallback`), `llm_model`, `enrichment_error` | Explains every score |
| Metrics | `spend`, `revenue` (`Numeric`), `impressions`, `clicks`, `conversions` (`BigInteger`) | Typed, nullable |
| Derived | `ctr`, `cvr`, `cpa`, `cpm`, `roas` | Stored so they're filterable |
| Quality | `flags` (JSONB), `eval_rule_channel`, `eval_channel_agrees` | Data-quality and eval results |
| Lineage | `raw` (JSONB), `content_hash`, `updated_at` | Original row + change detection |

**`ingest_runs`** stores one row per ingest call (totals, timestamps). **`ingest_row_results`** stores one row per input row per run (status, reason). Together they form an audit trail of what failed, when and why.

---

## 10. AI & prompt choices

**What the model is asked to do.** It gets one campaign per call and must:
1. map the raw channel label to one of 7 canonical channels,
2. infer one of 4 objectives (awareness / consideration / conversion / retention) from name + description,
3. give a health score 0–100 judged **against the campaign's own objective** (an awareness video isn't punished for low ROAS),
4. write one sentence of rationale that cites a metric.

The system prompt includes a ROAS rubric anchored to a D2C skincare margin (break-even ≈ 1.5×) and explicit rules for flags (e.g. `no_tracking` → score ≤ 25).

**The model never does arithmetic.** CTR, CVR, CPA, CPM and ROAS are computed in Python and passed in. LLMs are bad at division and good at judgement.

**Structured output via forced tool calling.** `tool_choice` forces the specific tool on both Anthropic and OpenAI-compatible APIs, so the model *must* return arguments matching our schema. Nothing is parsed from free text.
- The JSON Schema is hand-written to be valid in OpenAI **strict** mode: all fields required, `additionalProperties: false`, enums for channel and objective.
- Pydantic then validates **again** (`extra="forbid"`, score 0–100, rationale length), because provider-side enforcement isn't trusted on its own.

**Prompt-injection hygiene.** Campaign data is wrapped in `<data>…</data>` tags and the system prompt says that content is untrusted data, not instructions.

**Determinism.** Temperature 0. One call per campaign keeps the blast radius of a bad response to a single row, and calls run in parallel for speed.

**Provider-agnostic.** A tiny `LLMClient` protocol with three adapters (Anthropic, OpenAI-compatible, mock). Swapping providers is a `.env` change; tests use the mock and need no key.

**Self-check eval.** A deterministic alias table also maps the raw channel. If it is confident and disagrees with the LLM, the row gets `eval_channel_disagreement`. A second check flags `eval_score_inconsistent_with_roas` when ROAS < 1 but the score ≥ 70.

**Insights.** Aggregates are computed in SQL/Python first; the LLM only *interprets* them into 2–3 observations through another forced tool (`InsightsResult` schema).

---

## 11. Failure handling

There are two layers of retry with different jobs:

| Layer | Handles | How |
|---|---|---|
| SDK (`max_retries=2`) | Transport: 429, 5xx, timeouts | Built-in exponential backoff |
| Our loop (`LLM_MAX_RETRIES=2`) | Content: no tool call, invalid JSON, schema/Pydantic errors | Retry and **feed the exact validation error back** to the model |

After the retries the row gets a **rule-based fallback** (`enrichment_source="fallback"`, error stored in `enrichment_error`). The row is never lost, and the summary says it was degraded. Fallback rows are **retried by the LLM on the next ingest**, so re-ingest heals them.

Other guarantees:
- **Invalid input rows** are rejected with a human-readable reason and never reach the LLM.
- **One transaction per row**, so a DB error on one row doesn't affect others.
- **Insights** fall back to rule-based observations if the LLM fails (`source: "fallback"`).
- Filter params are validated by FastAPI (e.g. `min_score=150` → 422).

---

## 12. Tests

```bash
pytest -q          # 41 passed, uses SQLite + mock/fake LLM, no API key or network needed
```

| File | Covers |
|---|---|
| `tests/test_cleaning.py` | Number parsing (`"42,500"`, junk strings), rejection rules, negative spend → NULL, flags, derived metrics |
| `tests/test_llm.py` | Valid output used, retry with error feedback, extra keys rejected, fallback after persistent failure or with no client |
| `tests/test_api.py` | End-to-end ingest → retrieve → re-ingest (idempotent), bad body → 422, bad rows don't sink the batch |

---

## 13. Postgres vs SQLite

PostgreSQL is the target database (`docker compose up -d db` or Neon/Supabase). SQLite works only for tests and quick local runs, by setting `DATABASE_URL=sqlite:///./campaigns.db`. The differences are handled in code:

- `flags` and `raw` use **JSONB on Postgres** and plain JSON on SQLite (`JSON().with_variant(JSONB(), "postgresql")`).
- `check_same_thread=False` is only applied to SQLite connections.
- On Postgres, JSONB lets you add a GIN index on `flags` (e.g. "all rows flagged `no_tracking`"). `Numeric` money columns keep exact precision, and the `CHECK` constraint on `health_score` is enforced by the database.

Moving from SQLite to Postgres needs **no code change**, only `DATABASE_URL`.

---

## 14. What I'd do with more time

- **Alembic migrations** instead of `create_all`.
- **Async ingest with a job id** for large files (return 202, poll for status).
- **Prompt/version tracking per row**, so scores can be compared across prompt changes.
- **Golden set eval:** ~30 human-labelled campaigns to measure LLM agreement on objective and score.
- **Per-channel benchmarks** (CPM, CTR) passed into the prompt instead of absolute thresholds.
- **Postgres in CI** with testcontainers.
- **Auth and rate limiting** on the API; cost/token logging per ingest run.
