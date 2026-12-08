import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db, init_db
from app.ingest import portfolio_data, run_ingest
from app.llm import generate_insights, get_client
from app.models import Campaign
from app.schemas import CampaignOut, Channel, IngestSummary, InsightsOut, Objective

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    app.state.llm = get_client()
    logging.getLogger(__name__).info("LLM client: %s", getattr(app.state.llm, "model", None))
    yield


app = FastAPI(title="Aster & Oak Campaign Intelligence", version="1.0", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok", "llm_model": getattr(app.state.llm, "model", None)}


@app.post("/campaigns/ingest", response_model=IngestSummary)
def ingest(payload: Any = Body(default=None), db: Session = Depends(get_db)):
    """Body is optional. No body -> reads CAMPAIGNS_FILE. Accepts {"campaigns": [...]} or a bare list."""
    if payload is None:
        path = Path(get_settings().campaigns_file)
        if not path.exists():
            raise HTTPException(400, f"no body given and {path} not found")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise HTTPException(400, f"{path} is not valid JSON: {e}")
    rows = payload.get("campaigns") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise HTTPException(422, "expected a list of campaigns or {'campaigns': [...]}")
    return run_ingest(db, rows, app.state.llm)


@app.get("/campaigns", response_model=list[CampaignOut])
def list_campaigns(
    channel: Channel | None = None,
    objective: Objective | None = None,
    min_score: int | None = Query(None, ge=0, le=100),
    max_score: int | None = Query(None, ge=0, le=100),
    enrichment_source: str | None = Query(None, pattern="^(llm|fallback)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    q = select(Campaign)
    if channel:
        q = q.where(Campaign.channel == channel.value)
    if objective:
        q = q.where(Campaign.objective == objective.value)
    if min_score is not None:
        q = q.where(Campaign.health_score >= min_score)
    if max_score is not None:
        q = q.where(Campaign.health_score <= max_score)
    if enrichment_source:
        q = q.where(Campaign.enrichment_source == enrichment_source)
    q = q.order_by(Campaign.health_score.desc(), Campaign.id).limit(limit).offset(offset)
    return db.scalars(q).all()


# declared before /campaigns/{campaign_id} so "insights" isn't treated as an id
@app.get("/campaigns/insights", response_model=InsightsOut)
def insights(db: Session = Depends(get_db)):
    data = portfolio_data(db)
    if not data["campaigns"]:
        raise HTTPException(404, "no campaigns ingested yet; call POST /campaigns/ingest first")
    result, source, err = generate_insights(app.state.llm, data)
    return InsightsOut(source=source, error=err,
                       aggregates={"totals": data["totals"], "by_channel": data["by_channel"]},
                       observations=result.observations)


@app.get("/campaigns/{campaign_id}", response_model=CampaignOut)
def get_campaign(campaign_id: str, db: Session = Depends(get_db)):
    row = db.get(Campaign, campaign_id)
    if not row:
        raise HTTPException(404, f"campaign {campaign_id!r} not found")
    return row
