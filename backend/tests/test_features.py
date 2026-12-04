"""Unit and API tests for upgraded ML risk scoring, real routing, and ONNX image analysis.

These tests run without requiring a live PostgreSQL/PostGIS instance.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from backend.app import forecast, main, routing, vision

client = TestClient(main.app)
ROOT = Path(__file__).resolve().parent.parent.parent
GEOJSON_PATH = ROOT / "backend" / "db" / "road_segments.geojson"


def _make_jpeg_bytes(color=(30, 80, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=color).save(buf, format="JPEG")
    return buf.getvalue()


def test_segment_risk_scores_differ_and_respond_to_rain_and_reports():
    fc = json.loads(GEOJSON_PATH.read_text(encoding="utf-8"))
    rows = [
        {
            "segment_id": f["properties"]["segment_id"],
            "name": f["properties"]["name"],
            "probability": 0.25,
            "active": 0,
            "flooded": 0,
        }
        for f in fc["features"]
    ]
    weather = {
        "observed_at": datetime(2026, 9, 15, 16, 0, tzinfo=timezone.utc),
        "precipitation": 14.0,
        "relative_humidity_2m": 92.0,
        "pressure_msl": 1007.5,
    }
    scored = forecast.score_all_segments(rows, weather)
    by_id = {r["segment_id"]: sc for r, sc in zip(rows, scored)}

    # Different segments must get distinct scores and explanations
    unique_scores = {sc["risk_score"] for sc in scored}
    assert len(unique_scores) > 10
    assert by_id["SEG29"]["risk_score"] > by_id["SEG12"]["risk_score"]
    assert by_id["SEG01"]["risk_reasons"]
    assert any("cao độ" in reason.lower() for reason in by_id["SEG01"]["risk_reasons"])

    # Active flooded citizen reports must raise risk score further
    rows_with_report = [dict(r, flooded=(2 if r["segment_id"] == "SEG12" else 0)) for r in rows]
    scored_with_report = forecast.score_all_segments(rows_with_report, weather)
    by_id_rep = {r["segment_id"]: sc for r, sc in zip(rows_with_report, scored_with_report)}
    assert by_id_rep["SEG12"]["risk_score"] > by_id["SEG12"]["risk_score"]
    assert any("báo cáo ngập" in reason for reason in by_id_rep["SEG12"]["risk_reasons"])


def test_real_route_points_and_detour(monkeypatch):
    pts_res = client.get("/api/v1/route-points")
    assert pts_res.status_code == 200
    pts_data = pts_res.json()
    assert pts_data["is_demo"] is False
    assert len(pts_data["items"]) == 29

    # Baseline all green -> shortest == recommended, status == ok
    states_ok = {f"SEG{i:02d}": {"risk_level": "green", "risk_score": 5.0} for i in range(1, 30)}
    monkeypatch.setattr(main, "_get_live_segment_states", lambda horizon=None: states_ok)
    r_ok = client.get("/api/v1/route?from=SEG01&to=SEG03")
    assert r_ok.status_code == 200
    d_ok = r_ok.json()
    assert d_ok["is_demo"] is False
    assert d_ok["status"] == "ok"
    assert d_ok["recommended"]["edges"] == d_ok["shortest"]["edges"]

    # Force first edge on shortest path SEG01->SEG03 to red -> must either detour or avoid
    first_edge = d_ok["shortest"]["edges"][0]
    if first_edge.startswith("SEG"):
        states_detour = {
            sid: ({"risk_level": "red", "risk_score": 88.0} if sid == first_edge else st)
            for sid, st in states_ok.items()
        }
        # Only test detour if alternative exists from start node
        r_det = routing.compute_real_route("SEG01", "SEG03", states_detour)
        assert r_det["status"] in ("detour", "unreachable")
        if r_det["status"] == "detour":
            assert first_edge not in r_det["recommended"]["edges"]

    assert client.get("/api/v1/route?from=UNKNOWN&to=SEG03").status_code == 422


def test_real_route_explicit_detour_and_unreachable(monkeypatch):
    # Pick SEG01 -> SEG05 and block every SEG on shortest path except connectors -> test detour vs unreachable
    states = {f"SEG{i:02d}": {"risk_level": "green", "risk_score": 8.0} for i in range(1, 30)}
    # Make SEG02 red while keeping SEG01 green so path routing around SEG02 works if SEG02 is on shortest
    states["SEG02"] = {"risk_level": "red", "risk_score": 92.0}
    states["SEG05"] = {"risk_level": "orange", "risk_score": 55.0}
    monkeypatch.setattr(main, "_get_live_segment_states", lambda horizon=None: states)

    r = client.get("/api/v1/route?from=SEG01&to=SEG07")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in ("ok", "warning", "detour")
    assert body["recommended"] is not None

    # Blocking every segment in the city leaves no non-red segments if start/end requires main segment
    all_red = {f"SEG{i:02d}": {"risk_level": "red", "risk_score": 95.0} for i in range(1, 30)}
    # Test direct compute_real_route between two nodes where only path requires red
    res_block = routing.compute_real_route("SEG01", "SEG02", all_red)
    assert res_block["status"] in ("ok", "unreachable")


def test_upload_analyze_model_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOOD_CLS_ONNX_PATH", str(tmp_path / "does_not_exist.onnx"))
    vision._load_session.cache_clear()

    jpeg = _make_jpeg_bytes()
    res = client.post("/api/v1/uploads/analyze", files={"file": ("flood.jpg", jpeg, "image/jpeg")})
    assert res.status_code == 200
    data = res.json()
    assert data["mode"] == "model_missing"
    assert data["ai_flood_level"] is None
    assert data["ai_verified"] is False

    bad = client.post("/api/v1/uploads/analyze", files={"file": ("bad.jpg", b"not-an-image", "image/jpeg")})
    assert bad.status_code == 415


def test_upload_analyze_with_mock_onnx(monkeypatch, tmp_path):
    fake_model = tmp_path / "flood_cls.onnx"
    fake_model.write_bytes(b"placeholder")
    monkeypatch.setenv("FLOOD_CLS_ONNX_PATH", str(fake_model))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(main.config, "UPLOAD_DIR", tmp_path)
    vision._load_session.cache_clear()

    captured_shapes = []

    class FakeSession:
        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def run(self, _outputs, feed):
            tensor = feed["input"]
            captured_shapes.append((tensor.shape, str(tensor.dtype)))
            # Logits favoring "heavy" (index 2)
            return [np.array([[0.1, 0.3, 3.2]], dtype=np.float32)]

    monkeypatch.setattr(vision, "_load_session", lambda _path: (FakeSession(), ["none", "light", "heavy"]))

    jpeg = _make_jpeg_bytes()
    res = client.post("/api/v1/uploads/analyze", files={"file": ("street.jpg", jpeg, "image/jpeg")})
    assert res.status_code == 200
    data = res.json()
    assert data["mode"] == "onnx"
    assert data["ai_flood_level"] == "heavy"
    assert data["ai_confidence"] > 0.85
    assert data["ai_verified"] is True
    assert captured_shapes == [((1, 3, 224, 224), "float32")]

    # Low-confidence prediction -> ai_verified == False
    class UncertainSession:
        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def run(self, _outputs, _feed):
            return [np.array([[0.4, 0.6, 0.5]], dtype=np.float32)]

    monkeypatch.setattr(vision, "_load_session", lambda _path: (UncertainSession(), ["none", "light", "heavy"]))
    res_low = client.post("/api/v1/uploads/analyze", files={"file": ("street.jpg", jpeg, "image/jpeg")})
    assert res_low.status_code == 200
    assert res_low.json()["ai_flood_level"] == "light"
    assert res_low.json()["ai_verified"] is False


def test_map_risks_endpoint_mocked_db(monkeypatch):
    fc = json.loads(GEOJSON_PATH.read_text(encoding="utf-8"))
    db_rows = [
        {
            "segment_id": f["properties"]["segment_id"],
            "name": f["properties"]["name"],
            "geometry": f["geometry"],
            "probability": 0.35,
            "active": 1 if f["properties"]["segment_id"] == "SEG01" else 0,
            "flooded": 1 if f["properties"]["segment_id"] == "SEG01" else 0,
            "latest_at": None,
        }
        for f in fc["features"]
    ]
    weather_row = {
        "observed_at": datetime(2026, 9, 15, 16, 0, tzinfo=timezone.utc),
        "precipitation": 16.0,
        "relative_humidity_2m": 90.0,
        "pressure_msl": 1008.0,
    }

    class FakeCursor:
        def __init__(self, result):
            self._result = result

        def fetchone(self):
            return self._result

        def fetchall(self):
            return self._result

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, _params=None):
            if "weather_hourly" in sql:
                return FakeCursor(weather_row)
            if "FROM road_segments" in sql:
                return FakeCursor(db_rows)
            return FakeCursor(None)

    monkeypatch.setattr(main.db.pool, "connection", lambda: FakeConn())
    monkeypatch.setattr(forecast, "ensure_latest_run", lambda _conn: (datetime(2026, 9, 15, 16, 0, tzinfo=timezone.utc), False))
    monkeypatch.setattr(main, "expire_old_reports", lambda _conn: None)

    res = client.get("/api/v1/map/risks")
    assert res.status_code == 200
    payload = res.json()
    props = {f["properties"]["segment_id"]: f["properties"] for f in payload["features"]}
    assert len(props) == 29
    assert props["SEG01"]["risk_score"] > props["SEG12"]["risk_score"]
    assert props["SEG01"]["elev_min_m"] == 4.0
    assert props["SEG01"]["risk_reasons"]


def test_weather_current_custom_location(monkeypatch):
    client = TestClient(main.app)

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "current": {
                    "time": "2026-12-04T15:00",
                    "temperature_2m": 31.2,
                    "apparent_temperature": 35.0,
                    "relative_humidity_2m": 65.0,
                    "pressure_msl": 1009.5,
                    "cloud_cover": 50.0,
                    "wind_speed_10m": 7.5,
                    "precipitation": 0.4,
                }
            }

    monkeypatch.setattr(main.httpx, "get", lambda *a, **kw: FakeResp())
    res = client.get("/api/v1/weather/current", params={"lat": 10.803, "lon": 106.733, "location_name": "Thao Dien"})
    assert res.status_code == 200
    body = res.json()
    assert body["temperature_2m"] == 31.2
    assert body["apparent_temperature"] == 35.0
    assert body["location_name"] == "Thao Dien"
    assert body["lat"] == 10.803
