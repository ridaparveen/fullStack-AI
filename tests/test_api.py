from fastapi.testclient import TestClient

from app.main import app


def test_end_to_end_ingest_retrieve_reingest():
    with TestClient(app) as client:
        r = client.post("/campaigns/ingest")
        assert r.status_code == 200
        s = r.json()
        assert s["total_rows"] == 15
        rejected = {(x["campaign_id"], x["status"]) for x in s["rows"] if x["status"] == "rejected"}
        assert rejected == {("cmp_013", "rejected"), ("cmp_008", "rejected")}  # junk + duplicate
        assert s["counts"]["created"] == 13

        # one campaign
        c = client.get("/campaigns/cmp_002").json()
        assert c["spend"] == 42500 and c["channel"] == "meta"
        assert "duplicate_id_in_source" in client.get("/campaigns/cmp_008").json()["flags"]
        assert "no_tracking" in client.get("/campaigns/cmp_012").json()["flags"]
        assert client.get("/campaigns/nope").status_code == 404

        # filters
        metas = client.get("/campaigns", params={"channel": "meta"}).json()
        assert {x["id"] for x in metas} == {"cmp_001", "cmp_002", "cmp_007", "cmp_008"}
        assert all(x["health_score"] >= 60 for x in client.get("/campaigns", params={"min_score": 60}).json())
        assert client.get("/campaigns", params={"channel": "tiktok"}).status_code == 422

        # idempotent re-ingest: no duplicates, no new model calls
        s2 = client.post("/campaigns/ingest").json()
        assert s2["counts"]["unchanged"] == 13
        assert len(client.get("/campaigns", params={"limit": 200}).json()) == 13

        # insights
        ins = client.get("/campaigns/insights").json()
        assert 2 <= len(ins["observations"]) <= 3


def test_bad_body_returns_422():
    with TestClient(app) as client:
        assert client.post("/campaigns/ingest", json={"foo": 1}).status_code == 422


def test_body_with_bad_rows_does_not_sink_batch():
    with TestClient(app) as client:
        body = {"campaigns": [
            "not an object",
            {"id": "", "spend": 1},
            {"id": "ok_1", "name": "Search", "channel": "google", "description": "x",
             "spend": "1,000", "impressions": 100, "clicks": 10, "conversions": 1, "revenue": 3000},
        ]}
        s = client.post("/campaigns/ingest", json=body).json()
        assert [r["status"] for r in s["rows"]] == ["rejected", "rejected", "created"]
