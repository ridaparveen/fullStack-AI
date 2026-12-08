"""Deterministic rules. Used for (a) the self-check eval of the LLM's channel and
(b) the fallback enrichment when the LLM keeps failing, so one bad model response never sinks a row."""
import re

from app.cleaning import CleanCampaign
from app.schemas import Channel, Enrichment, Objective

CHANNEL_ALIASES: dict[str, Channel] = {
    "fb": Channel.meta, "facebook": Channel.meta, "facebook ads": Channel.meta,
    "meta": Channel.meta, "meta ads": Channel.meta, "ig": Channel.meta,
    "instagram": Channel.meta, "insta": Channel.meta,
    "google": Channel.google, "google ads": Channel.google, "adwords": Channel.google,
    "google search": Channel.google, "pmax": Channel.google,
    "youtube": Channel.youtube, "yt": Channel.youtube,
    "email": Channel.email, "klaviyo": Channel.email, "klaviyo email": Channel.email,
    "sms": Channel.sms, "text": Channel.sms,
    "influencer": Channel.influencer, "creator": Channel.influencer,
}
KEYWORDS = [  # substring fallback, checked in order
    ("youtube", Channel.youtube), ("facebook", Channel.meta), ("instagram", Channel.meta),
    ("meta", Channel.meta), ("google", Channel.google), ("adwords", Channel.google),
    ("klaviyo", Channel.email), ("email", Channel.email), ("sms", Channel.sms),
    ("influencer", Channel.influencer),
]


def rule_channel(raw_channel: str | None) -> Channel:
    if not raw_channel:
        return Channel.other
    key = re.sub(r"\s+", " ", raw_channel.strip().lower())
    if key in CHANNEL_ALIASES:
        return CHANNEL_ALIASES[key]
    for kw, ch in KEYWORDS:
        if kw in key:
            return ch
    return Channel.other


def rule_objective(c: CleanCampaign) -> Objective:
    text = f"{c.name or ''} {c.description or ''}".lower()
    if re.search(r"winback|lapsed|loyalty|vip|retention|repeat", text):
        return Objective.retention
    if re.search(r"awareness|reach|bumper|top-of-funnel only", text):
        return Objective.awareness
    if re.search(r"consideration|ugc|creator|influencer", text):
        return Objective.consideration
    return Objective.conversion


def rule_health(c: CleanCampaign) -> tuple[int, str]:
    roas = c.metrics["roas"]
    if "no_tracking" in c.flags:
        return 15, "No tracking on this campaign, so return on spend cannot be measured."
    if roas is None:
        if c.revenue:
            return 70, f"Revenue ₹{c.revenue:,.0f} with no reliable spend; ROAS not computable."
        return 30, "Insufficient data to compute ROAS."
    if roas >= 10:
        score = 90
    elif roas >= 5:
        score = 78
    elif roas >= 3:
        score = 62
    elif roas >= 1.5:
        score = 45
    elif roas >= 1:
        score = 30
    else:
        score = 15
    return score, f"Rule-based score from ROAS {roas:.2f}x."


def fallback_enrichment(c: CleanCampaign) -> Enrichment:
    score, why = rule_health(c)
    return Enrichment(
        channel=rule_channel(c.raw_channel),
        objective=rule_objective(c),
        health_score=score,
        health_rationale=why,
    )
