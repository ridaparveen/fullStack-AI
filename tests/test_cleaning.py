import pytest

from app.cleaning import RowRejected, clean_row, parse_number
from app.rules import rule_channel
from app.schemas import Channel

BASE = {"id": "x1", "name": "Promo", "channel": "fb", "description": "d",
        "spend": 1000, "impressions": 10000, "clicks": 100, "conversions": 10, "revenue": 5000}


def row(**kw):
    return {**BASE, **kw}


@pytest.mark.parametrize("value,expected", [
    ("42,500", 42500.0), (" 1,000.5 ", 1000.5), (7, 7.0), ("N/A", None), ("", None), (None, None)])
def test_parse_number_ok(value, expected):
    assert parse_number(value, "f") == expected


@pytest.mark.parametrize("value", ["lots", "many", True])
def test_parse_number_garbage(value):
    with pytest.raises(ValueError):
        parse_number(value, "f")


def test_string_spend_is_cleaned():
    assert clean_row(row(spend="42,500")).spend == 42500


def test_junk_row_rejected():
    with pytest.raises(RowRejected):
        clean_row(row(name="Test — DO NOT USE (draft row)"))


def test_unparseable_numbers_rejected_with_all_reasons():
    with pytest.raises(RowRejected) as e:
        clean_row(row(name="ok", description="ok", impressions="lots", conversions="many"))
    assert "impressions" in str(e.value) and "conversions" in str(e.value)


def test_negative_clicks_rejected():
    with pytest.raises(RowRejected):
        clean_row(row(clicks=-5))


def test_negative_spend_nulled_and_flagged():
    c = clean_row(row(spend=-1200))
    assert c.spend is None and "negative_spend_nulled" in c.flags and c.metrics["roas"] is None


def test_missing_name_and_no_tracking_flags():
    c = clean_row(row(name="", impressions=None, clicks=None, conversions=None, revenue=None))
    assert c.name is None
    assert {"missing_name", "no_tracking"} <= set(c.flags)


def test_metrics():
    m = clean_row(BASE).metrics
    assert m == {"ctr": 0.01, "cvr": 0.1, "cpa": 100.0, "cpm": 100.0, "roas": 5.0}


def test_zero_spend_no_division_error():
    c = clean_row(row(spend=0))
    assert c.metrics["roas"] is None and "zero_spend" in c.flags


@pytest.mark.parametrize("raw,expected", [
    ("fb", Channel.meta), ("Meta", Channel.meta), ("IG", Channel.meta), ("Facebook Ads", Channel.meta),
    ("meta ads", Channel.meta), ("google", Channel.google), ("adwords", Channel.google),
    ("Google Ads", Channel.google), ("YouTube", Channel.youtube), ("yt", Channel.youtube),
    ("Klaviyo email", Channel.email), ("email", Channel.email), ("sms", Channel.sms),
    ("influencer", Channel.influencer), ("???", Channel.other), (None, Channel.other)])
def test_rule_channel(raw, expected):
    assert rule_channel(raw) == expected
