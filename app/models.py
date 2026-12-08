"""PostgreSQL schema.

campaigns          -> one row per canonical campaign id (upserted, so re-ingest is idempotent)
ingest_runs        -> one row per POST /campaigns/ingest call
ingest_row_results -> per-row outcome of each run (what failed and why), kept for audit
"""
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

# JSONB on Postgres, plain JSON elsewhere (sqlite in tests)
JSONType = JSON().with_variant(JSONB(), "postgresql")
Money = Numeric(14, 2, asdecimal=False)


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = (
        CheckConstraint("health_score BETWEEN 0 AND 100", name="ck_health_score_range"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    raw_channel: Mapped[str | None] = mapped_column(String(128))

    # LLM enrichment (validated against enums before it gets here)
    channel: Mapped[str] = mapped_column(String(32), index=True)
    objective: Mapped[str] = mapped_column(String(32), index=True)
    health_score: Mapped[int] = mapped_column(Integer, index=True)
    health_rationale: Mapped[str] = mapped_column(Text)
    enrichment_source: Mapped[str] = mapped_column(String(16))  # "llm" | "fallback"
    llm_model: Mapped[str | None] = mapped_column(String(128))
    enrichment_error: Mapped[str | None] = mapped_column(Text)

    # Cleaned raw metrics (INR). NULL = unknown, never silently 0.
    spend: Mapped[float | None] = mapped_column(Money)
    impressions: Mapped[int | None] = mapped_column(BigInteger)
    clicks: Mapped[int | None] = mapped_column(BigInteger)
    conversions: Mapped[int | None] = mapped_column(BigInteger)
    revenue: Mapped[float | None] = mapped_column(Money)

    # Deterministically derived metrics
    ctr: Mapped[float | None] = mapped_column(Float)
    cvr: Mapped[float | None] = mapped_column(Float)
    cpa: Mapped[float | None] = mapped_column(Float)
    cpm: Mapped[float | None] = mapped_column(Float)
    roas: Mapped[float | None] = mapped_column(Float)

    # Data-quality flags + self-check results
    flags: Mapped[list] = mapped_column(JSONType, default=list)
    eval_rule_channel: Mapped[str | None] = mapped_column(String(32))
    eval_channel_agrees: Mapped[bool | None] = mapped_column(Boolean)

    raw: Mapped[dict] = mapped_column(JSONType)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class IngestRun(Base):
    __tablename__ = "ingest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    succeeded: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    results: Mapped[list["IngestRowResult"]] = relationship(back_populates="run")


class IngestRowResult(Base):
    __tablename__ = "ingest_row_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("ingest_runs.id"), index=True)
    row_index: Mapped[int] = mapped_column(Integer)
    campaign_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))  # created|updated|unchanged|rejected|failed
    reason: Mapped[str | None] = mapped_column(Text)
    enrichment_source: Mapped[str | None] = mapped_column(String(16))
    run: Mapped[IngestRun] = relationship(back_populates="results")
