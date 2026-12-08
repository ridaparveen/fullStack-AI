"""Pydantic contracts: LLM output schemas + API response models."""
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class Channel(str, Enum):
    meta = "meta"            # Facebook, Instagram, Meta Ads
    google = "google"        # Google Search / Ads / Performance Max
    youtube = "youtube"      # YouTube video (Google-owned, reported separately)
    email = "email"          # Klaviyo etc.
    sms = "sms"
    influencer = "influencer"
    other = "other"


class Objective(str, Enum):
    awareness = "awareness"
    consideration = "consideration"
    conversion = "conversion"
    retention = "retention"


# ---------- LLM output contracts (validated strictly, extra keys rejected) ----------

class Enrichment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Channel
    objective: Objective
    health_score: int = Field(ge=0, le=100)
    health_rationale: str = Field(min_length=5, max_length=300)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=120)
    detail: str = Field(min_length=10, max_length=600)
    campaign_ids: list[str] = Field(default_factory=list)


class InsightsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observations: list[Observation] = Field(min_length=2, max_length=3)


def _enum_values(e: type[Enum]) -> list[str]:
    return [m.value for m in e]


# JSON Schemas handed to the model as tool/function parameters.
# Written by hand so they are compatible with both Anthropic tool use and OpenAI strict mode
# (all fields required, additionalProperties false). Numeric bounds are enforced by Pydantic.
ENRICH_TOOL_NAME = "record_campaign_enrichment"
ENRICH_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "channel": {
            "type": "string",
            "enum": _enum_values(Channel),
            "description": "Canonical channel for the raw channel label.",
        },
        "objective": {
            "type": "string",
            "enum": _enum_values(Objective),
            "description": "Primary marketing objective inferred from name + description.",
        },
        "health_score": {
            "type": "integer",
            "description": "Integer 0-100. Performance judged against the campaign's own objective.",
        },
        "health_rationale": {
            "type": "string",
            "description": "ONE sentence, max ~25 words, citing the key metric behind the score.",
        },
    },
    "required": ["channel", "objective", "health_score", "health_rationale"],
    "additionalProperties": False,
}

INSIGHTS_TOOL_NAME = "record_portfolio_insights"
INSIGHTS_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "observations": {
            "type": "array",
            "description": "2 to 3 portfolio-level observations, most important first.",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short headline."},
                    "detail": {
                        "type": "string",
                        "description": "1-3 sentences with specific numbers from the data.",
                    },
                    "campaign_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Campaign ids this observation is about.",
                    },
                },
                "required": ["title", "detail", "campaign_ids"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["observations"],
    "additionalProperties": False,
}


# ---------- API response models ----------

class CampaignOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str | None
    description: str | None
    raw_channel: str | None
    channel: Channel
    objective: Objective
    health_score: int
    health_rationale: str
    enrichment_source: str
    llm_model: str | None
    enrichment_error: str | None
    spend: float | None
    impressions: int | None
    clicks: int | None
    conversions: int | None
    revenue: float | None
    ctr: float | None
    cvr: float | None
    cpa: float | None
    cpm: float | None
    roas: float | None
    flags: list[str]
    eval_rule_channel: str | None
    eval_channel_agrees: bool | None
    updated_at: datetime | None


class IngestRowOut(BaseModel):
    row_index: int
    campaign_id: str | None
    status: str
    reason: str | None = None
    enrichment_source: str | None = None
    flags: list[str] = Field(default_factory=list)


class IngestSummary(BaseModel):
    run_id: int
    total_rows: int
    succeeded: int
    failed: int
    counts: dict[str, int]
    rows: list[IngestRowOut]


class InsightsOut(BaseModel):
    source: str  # "llm" | "fallback"
    error: str | None = None
    aggregates: dict
    observations: list[Observation]
