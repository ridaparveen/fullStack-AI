"""Deterministic validation + cleaning. Runs BEFORE the LLM.

Policy (what we clean / reject / flag):
  CLEAN : "42,500" -> 42500, "N/A"/"" -> NULL, whitespace, blank name -> NULL
  REJECT: missing id, junk/test rows, unparseable numbers ("lots", "many"),
          negative impressions/clicks/conversions/revenue (physically impossible)
  FLAG  : negative spend (nulled - looks like a credit/refund adjustment),
          zero spend, missing name, no tracking, clicks > impressions, conversions > clicks,
          duplicate id in source
"""
import hashlib
import json
import re
from dataclasses import dataclass, field

NULL_TOKENS = {"", "n/a", "na", "null", "none", "-", "nan"}
JUNK_PATTERN = re.compile(r"(do not use|draft row|\btest\b.*\bignore\b|asdf)", re.IGNORECASE)
COUNT_FIELDS = ("impressions", "clicks", "conversions")
MONEY_FIELDS = ("spend", "revenue")


class RowRejected(ValueError):
    pass


def parse_number(value, field_name: str) -> float | None:
    """Return float, None for null-ish values, raise ValueError for garbage."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name}: boolean is not a number")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        s = value.strip().replace(",", "").replace("₹", "").replace("INR", "").strip()
        if s.lower() in NULL_TOKENS:
            return None
        try:
            return float(s)
        except ValueError:
            raise ValueError(f"{field_name}: non-numeric value {value!r}") from None
    raise ValueError(f"{field_name}: unsupported type {type(value).__name__}")


def _ratio(num, den, digits=4):
    if num is None or den is None or den <= 0:
        return None
    return round(num / den, digits)


@dataclass
class CleanCampaign:
    id: str
    name: str | None
    description: str | None
    raw_channel: str | None
    spend: float | None
    impressions: int | None
    clicks: int | None
    conversions: int | None
    revenue: float | None
    flags: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    content_hash: str = ""

    @property
    def metrics(self) -> dict:
        return {
            "ctr": _ratio(self.clicks, self.impressions),
            "cvr": _ratio(self.conversions, self.clicks),
            "cpa": _ratio(self.spend, self.conversions, 2),
            "cpm": round(self.spend / self.impressions * 1000, 2)
            if self.spend is not None and self.impressions
            else None,
            "roas": _ratio(self.revenue, self.spend, 2),
        }

    def llm_payload(self) -> dict:
        """What the model sees: cleaned facts + precomputed metrics (the model never does arithmetic)."""
        return {
            "id": self.id,
            "name": self.name,
            "raw_channel": self.raw_channel,
            "description": self.description,
            "spend_inr": self.spend,
            "impressions": self.impressions,
            "clicks": self.clicks,
            "conversions": self.conversions,
            "revenue_inr": self.revenue,
            "metrics": self.metrics,
            "data_quality_flags": self.flags,
        }


def _text(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def content_hash(raw: dict) -> str:
    return hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()


def clean_row(raw: dict) -> CleanCampaign:
    if not isinstance(raw, dict):
        raise RowRejected("row is not a JSON object")

    cid = _text(raw.get("id"))
    if not cid:
        raise RowRejected("missing id")

    name = _text(raw.get("name"))
    description = _text(raw.get("description"))
    raw_channel = _text(raw.get("channel"))

    if JUNK_PATTERN.search(f"{name or ''} {description or ''}"):
        raise RowRejected("junk/test row (name or description marks it as draft/test)")

    errors, nums = [], {}
    for f in MONEY_FIELDS + COUNT_FIELDS:
        try:
            nums[f] = parse_number(raw.get(f), f)
        except ValueError as e:
            errors.append(str(e))
    if errors:
        raise RowRejected("; ".join(errors))

    flags: list[str] = []

    for f in COUNT_FIELDS + ("revenue",):
        if nums[f] is not None and nums[f] < 0:
            raise RowRejected(f"{f}: negative value {nums[f]:g} is impossible")
    for f in COUNT_FIELDS:
        if nums[f] is not None:
            if nums[f] != int(nums[f]):
                raise RowRejected(f"{f}: count must be a whole number, got {nums[f]}")
            nums[f] = int(nums[f])

    if nums["spend"] is not None and nums["spend"] < 0:
        flags.append("negative_spend_nulled")
        nums["spend"] = None
    elif nums["spend"] == 0:
        flags.append("zero_spend")

    if not name:
        flags.append("missing_name")
    if not raw_channel or not re.search(r"[a-z]", raw_channel, re.IGNORECASE):
        flags.append("missing_channel")
    if all(nums[f] is None for f in ("impressions", "clicks", "conversions", "revenue")):
        flags.append("no_tracking")
    if nums["impressions"] is None and nums["clicks"] is not None:
        flags.append("missing_impressions")
    if nums["impressions"] and nums["clicks"] is not None and nums["clicks"] > nums["impressions"]:
        flags.append("clicks_exceed_impressions")
    if nums["clicks"] is not None and nums["conversions"] is not None and nums["conversions"] > nums["clicks"]:
        flags.append("conversions_exceed_clicks")

    return CleanCampaign(
        id=cid,
        name=name,
        description=description,
        raw_channel=raw_channel,
        flags=flags,
        raw=raw,
        content_hash=content_hash(raw),
        **nums,
    )
