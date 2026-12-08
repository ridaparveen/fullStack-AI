"""Ingestion pipeline: clean -> dedupe -> (skip unchanged) -> LLM enrich in parallel -> eval -> upsert per row."""
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cleaning import CleanCampaign, RowRejected, clean_row
from app.config import get_settings
from app.llm import LLMClient, enrich_campaign
from app.models import Campaign, IngestRowResult, IngestRun
from app.rules import rule_channel
from app.schemas import Enrichment, IngestRowOut, IngestSummary

log = logging.getLogger(__name__)
SUCCESS = {"created", "updated", "unchanged"}


def _apply(row: Campaign, c: CleanCampaign, e: Enrichment, source: str, model: str | None, err: str | None):
    m = c.metrics
    rule_ch = rule_channel(c.raw_channel)
    flags = list(c.flags)
    agrees = None
    if rule_ch.value != "other":  # self-check only when the deterministic rule is confident
        agrees = rule_ch == e.channel
        if not agrees:
            flags.append("eval_channel_disagreement")
    roas = m["roas"]
    if roas is not None and roas < 1 and e.health_score >= 70:
        flags.append("eval_score_inconsistent_with_roas")

    row.name, row.description, row.raw_channel = c.name, c.description, c.raw_channel
    row.channel, row.objective = e.channel.value, e.objective.value
    row.health_score, row.health_rationale = e.health_score, e.health_rationale
    row.enrichment_source, row.llm_model, row.enrichment_error = source, model, err
    row.spend, row.impressions, row.clicks = c.spend, c.impressions, c.clicks
    row.conversions, row.revenue = c.conversions, c.revenue
    row.ctr, row.cvr, row.cpa, row.cpm, row.roas = m["ctr"], m["cvr"], m["cpa"], m["cpm"], m["roas"]
    row.flags = flags
    row.eval_rule_channel, row.eval_channel_agrees = rule_ch.value, agrees
    row.raw, row.content_hash = c.raw, c.content_hash
    return flags


def run_ingest(db: Session, rows: list, client: LLMClient | None) -> IngestSummary:
    settings = get_settings()
    run = IngestRun(total_rows=len(rows))
    db.add(run)
    db.commit()

    results: list[IngestRowOut | None] = [None] * len(rows)
    id_counts = Counter(str(r.get("id")).strip() for r in rows if isinstance(r, dict) and r.get("id"))
    first_seen: dict[str, int] = {}
    to_enrich: list[tuple[int, CleanCampaign]] = []

    # 1) deterministic validation, dedupe, idempotency check
    for idx, raw in enumerate(rows):
        cid = raw.get("id") if isinstance(raw, dict) else None
        try:
            c = clean_row(raw)
        except RowRejected as e:
            results[idx] = IngestRowOut(row_index=idx, campaign_id=cid, status="rejected", reason=str(e))
            continue
        if c.id in first_seen:
            results[idx] = IngestRowOut(
                row_index=idx, campaign_id=c.id, status="rejected",
                reason=f"duplicate id in batch; first occurrence (row {first_seen[c.id]}) kept")
            continue
        first_seen[c.id] = idx
        if id_counts[c.id] > 1:
            c.flags.append("duplicate_id_in_source")

        existing = db.get(Campaign, c.id)
        if existing and existing.content_hash == c.content_hash and existing.enrichment_source == "llm":
            results[idx] = IngestRowOut(row_index=idx, campaign_id=c.id, status="unchanged",
                                        reason="identical row already enriched by LLM; skipped model call",
                                        enrichment_source="llm", flags=existing.flags or [])
            continue
        to_enrich.append((idx, c))

    # 2) LLM enrichment in parallel (no DB access in workers); enrich_campaign never raises
    model = getattr(client, "model", None)
    with ThreadPoolExecutor(max_workers=settings.llm_concurrency) as pool:
        enriched = list(pool.map(lambda item: enrich_campaign(client, item[1]), to_enrich))

    # 3) persist each row in its own transaction -> one bad row can't sink the batch
    for (idx, c), (e, source, err) in zip(to_enrich, enriched):
        try:
            row = db.get(Campaign, c.id)
            status = "updated" if row else "created"
            if row is None:
                row = Campaign(id=c.id)
                db.add(row)
            flags = _apply(row, c, e, source, model if source == "llm" else None, err)
            db.commit()
            reason = f"LLM failed, used rule-based fallback: {err}" if source == "fallback" else None
            results[idx] = IngestRowOut(row_index=idx, campaign_id=c.id, status=status, reason=reason,
                                        enrichment_source=source, flags=flags)
        except Exception as ex:  # DB constraint etc.
            db.rollback()
            log.exception("persist failed for %s", c.id)
            results[idx] = IngestRowOut(row_index=idx, campaign_id=c.id, status="failed",
                                        reason=f"persist error: {type(ex).__name__}: {ex}")

    # 4) record the run summary
    counts = Counter(r.status for r in results)
    run.succeeded = sum(v for k, v in counts.items() if k in SUCCESS)
    run.failed = len(rows) - run.succeeded
    for r in results:
        db.add(IngestRowResult(run_id=run.id, row_index=r.row_index, campaign_id=r.campaign_id,
                               status=r.status, reason=r.reason, enrichment_source=r.enrichment_source))
    db.commit()
    return IngestSummary(run_id=run.id, total_rows=len(rows), succeeded=run.succeeded,
                         failed=run.failed, counts=dict(counts), rows=results)


def portfolio_data(db: Session) -> dict:
    by_channel = db.execute(
        select(Campaign.channel, func.count(), func.sum(Campaign.spend), func.sum(Campaign.revenue),
               func.sum(Campaign.conversions)).group_by(Campaign.channel)
    ).all()
    agg = {}
    for ch, n, spend, rev, conv in by_channel:
        agg[ch] = {"campaigns": n, "spend": float(spend or 0), "revenue": float(rev or 0),
                   "conversions": int(conv or 0),
                   "roas": round(float(rev) / float(spend), 2) if spend and rev else None}
    total_spend = sum(v["spend"] for v in agg.values())
    total_rev = sum(v["revenue"] for v in agg.values())
    rows = db.scalars(select(Campaign).order_by(Campaign.spend.desc())).all()
    return {
        "totals": {"spend": total_spend, "revenue": total_rev,
                   "blended_roas": round(total_rev / total_spend, 2) if total_spend else None},
        "by_channel": agg,
        "campaigns": [
            {"id": r.id, "name": r.name, "channel": r.channel, "objective": r.objective,
             "spend": r.spend, "revenue": r.revenue, "roas": r.roas, "cpa": r.cpa,
             "health_score": r.health_score, "flags": r.flags}
            for r in rows
        ],
    }
