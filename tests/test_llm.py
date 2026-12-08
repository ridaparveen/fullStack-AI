from app.cleaning import clean_row
from app.llm import enrich_campaign

CAMPAIGN = clean_row({"id": "c1", "name": "Retarget cart abandoners", "channel": "Meta",
                      "description": "DPA", "spend": 1000, "impressions": 10000,
                      "clicks": 100, "conversions": 10, "revenue": 5000})
GOOD = {"channel": "meta", "objective": "conversion", "health_score": 80,
        "health_rationale": "ROAS 5x is strong for retargeting."}


class ScriptedClient:
    """Returns / raises the scripted responses in order, records prompts it saw."""
    model = "scripted"

    def __init__(self, *responses):
        self.responses, self.prompts = list(responses), []

    def call_tool(self, system, user, tool_name, tool_description, schema):
        self.prompts.append(user)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_valid_output_used():
    e, source, err = enrich_campaign(ScriptedClient(GOOD), CAMPAIGN, max_retries=2)
    assert source == "llm" and e.health_score == 80 and err is None


def test_invalid_then_valid_retries_with_feedback():
    bad = {**GOOD, "health_score": 150, "channel": "facebook"}
    client = ScriptedClient(bad, GOOD)
    e, source, _ = enrich_campaign(client, CAMPAIGN, max_retries=2)
    assert source == "llm" and len(client.prompts) == 2
    assert "rejected" in client.prompts[1]  # error fed back to the model


def test_extra_keys_rejected():
    client = ScriptedClient({**GOOD, "confidence": 0.9}, GOOD)
    _, source, _ = enrich_campaign(client, CAMPAIGN, max_retries=1)
    assert source == "llm" and len(client.prompts) == 2


def test_persistent_failure_falls_back_to_rules():
    client = ScriptedClient(RuntimeError("timeout"), {"nope": 1}, RuntimeError("500"))
    e, source, err = enrich_campaign(client, CAMPAIGN, max_retries=2)
    assert source == "fallback" and e.channel.value == "meta" and "500" in err


def test_no_client_falls_back():
    _, source, _ = enrich_campaign(None, CAMPAIGN)
    assert source == "fallback"
