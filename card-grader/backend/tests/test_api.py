import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import app
from app.pricing import market
from app.vision import ai_assessor
from tests.helpers import synthetic_card

client = TestClient(app)

AI_JSON = {
    "identity": {"name": "Charizard ex", "set_name": "151", "card_number": "199/165", "variant": "holofoil",
                 "language": "English", "year": "2023", "confidence": 0.9},
    "image_quality": "good",
    "image_issues": [],
    "corners": {"score": 9.5, "notes": "sharp"},
    "edges": {"score": 9.0, "notes": "faint whitening bottom edge"},
    "surface": {"score": 9.5, "notes": "clean"},
    "front_centering": {"left_right": "57/43", "top_bottom": "52/48"},
    "back_centering": {"left_right": "", "top_bottom": ""},
    "defects": [{"side": "front", "location": "bottom edge", "kind": "whitening", "severity": "minor"}],
    "authenticity_concerns": [],
    "overall_notes": "Strong copy.",
    "uncertainty": "medium",
}

FAKE_CARD = {"id": "sv3pt5-199", "name": "Charizard ex", "set_name": "151", "number": "199", "printed_total": 165,
             "release_year": 2023, "variants": {"holofoil": 320.0}, "prices_updated": "2026/10/15"}


def test_health():
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["ai_enabled"] is False


def test_manual_estimate_with_price():
    resp = client.post("/api/estimate", json={"corners": 9.5, "edges": 9.5, "surface": 9.5,
                                              "centering_front": "52/48", "raw_price": 250, "release_year": 2023})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body["grades"]) == {"PSA", "CGC", "BGS", "SGC", "TAG"}
    assert body["valuation"]["raw"]["near_mint_market_price"] == 250
    assert body["condition"]["sources"]["corners"] == "entered"


def test_estimate_without_price_warns():
    body = client.post("/api/estimate", json={"corners": 9, "edges": 9, "surface": 9}).json()
    assert body["valuation"] is None
    assert any("market price" in w for w in body["warnings"])


def test_analyze_photo_without_ai(monkeypatch):
    monkeypatch.setattr(market, "find_card", lambda *a, **k: [FAKE_CARD])
    resp = client.post("/api/analyze",
                       files={"front": ("front.jpg", synthetic_card(30, 40, 35, 45), "image/jpeg")},
                       data={"card_name": "Charizard ex", "corners": "9", "edges": "9", "surface": "9"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    cen = body["condition"]["centering"]
    assert cen["front_source"] == "measured"
    assert abs(cen["front_worst_share"] - 40 / 70) < 0.02
    assert body["valuation"]["raw"]["near_mint_market_price"] == 320.0
    assert body["condition"]["ai_status"] == "no_credentials"


def test_analyze_with_mocked_ai(monkeypatch):
    monkeypatch.setattr(market, "find_card", lambda *a, **k: [FAKE_CARD])
    monkeypatch.setattr(ai_assessor, "ai_enabled", lambda: True)
    captured = {}

    class FakeMessages:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(stop_reason="end_turn",
                                   content=[SimpleNamespace(type="thinking", thinking=""),
                                            SimpleNamespace(type="text", text=json.dumps(AI_JSON))])

    class FakeClient:
        def __init__(self, *a, **k):
            self.beta = SimpleNamespace(messages=FakeMessages())

    monkeypatch.setattr(ai_assessor.anthropic, "Anthropic", FakeClient)
    resp = client.post("/api/analyze",
                       files={"front": ("front.jpg", synthetic_card(35, 35, 40, 40), "image/jpeg")})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["condition"]["ai_status"] == "ok"
    assert body["card"]["identified"]["name"] == "Charizard ex"
    # no back photo -> corners/edges nudged down
    assert body["condition"]["corners"] == 9.25
    assert body["condition"]["sources"]["surface"] == "ai"
    # request shape
    assert captured["model"] == ai_assessor.MODEL
    assert captured["output_config"]["format"]["type"] == "json_schema"
    assert captured["fallbacks"] == "default"
    images = [b for b in captured["messages"][0]["content"] if b["type"] == "image"]
    assert len(images) == 1 and images[0]["source"]["media_type"] == "image/jpeg"


def test_ai_refusal_degrades_gracefully(monkeypatch):
    monkeypatch.setattr(ai_assessor, "ai_enabled", lambda: True)

    class FakeClient:
        def __init__(self, *a, **k):
            self.beta = SimpleNamespace(messages=SimpleNamespace(
                create=lambda **kw: SimpleNamespace(stop_reason="refusal", content=[])))

    monkeypatch.setattr(ai_assessor.anthropic, "Anthropic", FakeClient)
    resp = client.post("/api/analyze", files={"front": ("f.jpg", synthetic_card(35, 35, 40, 40), "image/jpeg")},
                       data={"raw_price": "40"})
    body = resp.json()
    assert body["condition"]["ai_status"] == "error"
    assert body["valuation"] is not None


def test_rejects_non_image():
    resp = client.post("/api/analyze", files={"front": ("x.txt", b"hello", "text/plain")})
    assert resp.status_code == 415
