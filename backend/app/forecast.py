"""Model serving: one inference per clock hour, stored for every road segment.

Reuses the ML team's live pipeline (Open-Meteo fetch -> 30 training features ->
6 XGBoost models + calibrators + SHAP) from ml/src/models/19_live_api.py, so serving
uses exactly the training preprocessing. The model has a single input point
(10.85, 106.77), so every segment of a run gets the same probabilities.
"""

import hashlib
import importlib
import json
import logging
import threading
from datetime import datetime, timedelta
from functools import lru_cache

from psycopg.types.json import Jsonb

from . import config

live = importlib.import_module("ml.src.models.19_live_api")
predict = live.predict_module
log = logging.getLogger(__name__)

WEATHER_FIELDS = [
    "temperature_2m", "relative_humidity_2m", "pressure_msl", "surface_pressure",
    "cloud_cover", "wind_speed_10m", "wind_gusts_10m", "wind_direction_10m", "precipitation",
]

_lock = threading.Lock()


class ForecastUnavailable(RuntimeError):
    pass


@lru_cache(maxsize=1)
def model_version():
    """Content hash of the deployed model files: changes whenever a model is retrained."""
    files = sorted(predict.MODEL_DIR.glob("*")) + sorted(predict.CALIBRATOR_DIR.glob("*"))
    digest = hashlib.sha256()
    for f in files:
        digest.update(f.name.encode() + f.read_bytes())
    return f"xgb-final-{digest.hexdigest()[:12]}"


def risk_level(probability):
    return next((lvl for limit, lvl in config.RISK_BANDS if probability < limit), "red")


def _infer(reference_time):
    """Run the ML pipeline for one reference hour. Returns (weather dict | None, results)."""
    weather = live.weather_module
    payload, _ = weather.fetch_api_response(reference_time)
    hourly = weather.parse_api_hourly(payload)
    features = weather.build_features(hourly, reference_time, live.get_season_mapping())
    result = predict.predict_features(
        features, observed_at=reference_time.strftime("%Y-%m-%d %H:%M:%S"), top_n=5
    )
    row = hourly.loc[hourly["time"] == reference_time]
    weather_row = None if row.empty else {k: float(row.iloc[0][k]) for k in WEATHER_FIELDS}
    return weather_row, result["results"]


def _run_exists(conn, issued_at, version):
    return conn.execute(
        "SELECT 1 FROM prediction_explanations WHERE issued_at = %s AND model_version = %s",
        (issued_at, version),
    ).fetchone() is not None


def _store(conn, issued_at, version, weather_row, results):
    with conn.transaction():
        if weather_row:
            cols = ", ".join(WEATHER_FIELDS)
            conn.execute(
                f"INSERT INTO weather_hourly (observed_at, {cols}) "
                f"VALUES (%s, {', '.join(['%s'] * len(WEATHER_FIELDS))}) "
                "ON CONFLICT (observed_at) DO NOTHING",
                (issued_at, *weather_row.values()),
            )
        for r in results:
            h, p = int(r["horizon"]), float(r["calibrated_event_probability"])
            conn.execute(
                "INSERT INTO prediction_explanations (issued_at, horizon, model_version, top_features) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (issued_at, h, version,
                 Jsonb(r["top_shap_features"], dumps=lambda o: json.dumps(o, default=float))),
            )
            conn.execute(
                "INSERT INTO predictions (segment_id, issued_at, horizon, probability, risk_level, model_version) "
                "SELECT segment_id, %s, %s, %s, %s, %s FROM road_segments ON CONFLICT DO NOTHING",
                (issued_at, h, p, risk_level(p), version),
            )


def ensure_latest_run(conn):
    """Return (issued_at, stale). Runs + stores inference once per hour; history is never overwritten."""
    reference_time = live.get_reference_time()
    issued_at = reference_time.to_pydatetime().replace(tzinfo=live.LOCAL_TZ)
    version = model_version()
    if _run_exists(conn, issued_at, version):
        return issued_at, False
    with _lock:  # one inference at a time; concurrent callers reuse its result
        if _run_exists(conn, issued_at, version):
            return issued_at, False
        try:
            weather_row, results = _infer(reference_time)
        except Exception as exc:
            log.exception("Live inference failed")
            latest = conn.execute(
                "SELECT max(issued_at) AS t FROM prediction_explanations WHERE model_version = %s",
                (version,),
            ).fetchone()["t"]
            if latest and issued_at - latest <= timedelta(hours=config.STALE_FORECAST_HOURS):
                return latest, True
            raise ForecastUnavailable("Live inference unavailable and no recent stored run") from exc
        _store(conn, issued_at, version, weather_row, results)
        log.info("Stored run %s (%s)", issued_at.isoformat(), version)
    return issued_at, False


# ------------------------------------------------------------
# SHAP features in plain Vietnamese for the explanation screen
# ------------------------------------------------------------

FEATURE_LABELS = {
    "temperature_2m": ("Nhiệt độ", "°C"),
    "relative_humidity_2m": ("Độ ẩm tương đối", "%"),
    "pressure_msl": ("Áp suất mực nước biển", " hPa"),
    "surface_pressure": ("Áp suất bề mặt", " hPa"),
    "cloud_cover": ("Độ che phủ mây", "%"),
    "wind_speed_10m": ("Tốc độ gió", " km/h"),
    "wind_gusts_10m": ("Gió giật", " km/h"),
    **{f"rain_last_{n}h": (f"Tổng mưa {n} giờ qua", " mm") for n in (1, 3, 6, 12, 24)},
    **{f"rain_lag_{n}h": (f"Lượng mưa {n} giờ trước", " mm") for n in (1, 2, 3)},
    "humidity_lag_1h": ("Độ ẩm 1 giờ trước", "%"),
    "humidity_change_1h": ("Thay đổi độ ẩm trong 1 giờ", "%"),
    "humidity_mean_3h": ("Độ ẩm trung bình 3 giờ", "%"),
    "pressure_lag_1h": ("Áp suất 1 giờ trước", " hPa"),
    "pressure_change_1h": ("Thay đổi áp suất trong 1 giờ", " hPa"),
    "pressure_mean_3h": ("Áp suất trung bình 3 giờ", " hPa"),
    "wind_speed_lag_1h": ("Tốc độ gió 1 giờ trước", " km/h"),
    "wind_speed_change_1h": ("Thay đổi tốc độ gió trong 1 giờ", " km/h"),
    "wind_direction_sin": ("Hướng gió (sin)", ""),
    "wind_direction_cos": ("Hướng gió (cos)", ""),
    "hour_sin": ("Giờ trong ngày (sin)", ""),
    "hour_cos": ("Giờ trong ngày (cos)", ""),
    "month_sin": ("Tháng trong năm (sin)", ""),
    "month_cos": ("Tháng trong năm (cos)", ""),
    "rainy_season": ("Đang trong mùa mưa (1 = có)", ""),
}


def explain_feature(item):
    label, unit = FEATURE_LABELS.get(item["feature"], (item["feature"], ""))
    impact = float(item["shap_log_odds"])
    value = float(item["input_value"])
    direction = "increases" if impact > 0 else "decreases" if impact < 0 else "neutral"
    verb = {"increases": "làm tăng", "decreases": "làm giảm", "neutral": "không ảnh hưởng"}[direction]
    return {
        "feature": item["feature"],
        "label": label,
        "value": value,
        "impact": impact,
        "direction": direction,
        "text": f"{label} = {value:.4g}{unit} → {verb} nguy cơ",
    }


def now_local():
    return datetime.now(live.LOCAL_TZ)


# ------------------------------------------------------------
# Per-segment terrain + ML risk scoring (0-100)
# ------------------------------------------------------------

_ELEVATION_JSON = config.BACKEND_DIR.parent / "data" / "processed" / "segment_elevation.json"
_RISK_MODEL_PATH = config.BACKEND_DIR.parent / "ml" / "saved_models" / "segment_risk_model.joblib"


@lru_cache(maxsize=1)
def load_segment_elevations() -> dict[str, dict]:
    if not _ELEVATION_JSON.is_file():
        return {}
    payload = json.loads(_ELEVATION_JSON.read_text(encoding="utf-8"))
    return payload.get("segments", {})


@lru_cache(maxsize=1)
def load_segment_risk_bundle() -> dict | None:
    if not _RISK_MODEL_PATH.is_file():
        return None
    import joblib
    return joblib.load(_RISK_MODEL_PATH)


def _segment_reasons(
    elev: dict,
    tier: int,
    rain_1h: float,
    hum: float,
    base_prob: float,
    flooded_reports: int,
) -> list[str]:
    reasons: list[str] = []
    if elev:
        emin = float(elev.get("elev_min_m", 10.0))
        slope = float(elev.get("slope_pct", 0.5))
        if emin <= 5.5:
            reasons.append(f"Địa hình trũng thấp (cao độ min {emin:.1f} m, dốc {slope:.2f}%)")
        elif emin <= 10.0:
            reasons.append(f"Cao độ trung bình thấp ({emin:.1f} m, dốc {slope:.2f}%)")
        else:
            reasons.append(f"Cao độ cao hơn mặt bằng ({emin:.1f} m, dốc {slope:.2f}%)")

    if tier >= 2:
        reasons.append("Thuộc trục đường hay ngập cục bộ tại TP Thủ Đức")
    elif tier == 1:
        reasons.append("Có điểm thoát nước cục bộ cần lưu ý khi mưa lớn")

    if rain_1h > 0.2:
        reasons.append(f"Mưa hiện tại {rain_1h:.1f} mm/h · Độ ẩm {hum:.0f}%")
    elif base_prob >= 0.15:
        reasons.append(f"Dự báo khả năng mưa lớn khu vực {round(base_prob * 100)}%")

    if flooded_reports > 0:
        reasons.append(f"Có {flooded_reports} báo cáo ngập đang hiệu lực")
    return reasons


def score_all_segments(rows: list[dict], weather_row: dict | None = None) -> list[dict]:
    """Enrich map_risks DB rows with per-segment risk_score (0-100), risk_level and reasons."""
    elevs = load_segment_elevations()
    bundle = load_segment_risk_bundle()
    tiers = (bundle or {}).get("hotspot_tiers", {})
    reg = (bundle or {}).get("score_regressor") if bundle else None
    feature_cols = (bundle or {}).get("feature_cols", [])

    rain_1h = max(0.0, float((weather_row or {}).get("precipitation") or 0.0))
    hum = float((weather_row or {}).get("relative_humidity_2m") or 80.0)
    pressure = float((weather_row or {}).get("pressure_msl") or 1009.0)
    obs = (weather_row or {}).get("observed_at")
    month = getattr(obs, "month", now_local().month)
    rainy_season = 1 if 5 <= month <= 11 else 0

    feature_rows = []
    valid_indices = []
    for idx, r in enumerate(rows):
        base_p = r.get("probability")
        sid = r["segment_id"]
        if base_p is None:
            continue
        ev = elevs.get(sid)
        if not ev or reg is None:
            continue
        road_name = ev.get("road_name", "")
        tier = int(tiers.get(road_name, 0))
        # Blend live observed rain with forecast rain probability signal
        eff_rain_1h = max(rain_1h, float(base_p) * 12.0)
        eff_rain_3h = max(rain_1h * 2.2, float(base_p) * 32.0)
        eff_rain_6h = eff_rain_3h * 1.45
        eff_rain_24h = eff_rain_6h * 1.35
        feature_rows.append([
            float(ev["elev_min_m"]),
            float(ev["elev_mean_m"]),
            float(ev["elev_std_m"]),
            float(ev["elev_range_m"]),
            float(ev["slope_pct"]),
            float(ev["low_lying_score"]),
            float(tier),
            eff_rain_1h,
            eff_rain_3h,
            eff_rain_6h,
            eff_rain_24h,
            hum,
            pressure,
            float(rainy_season),
        ])
        valid_indices.append(idx)

    predicted_scores: dict[int, float] = {}
    if feature_rows and reg is not None and len(feature_cols) == 14:
        import numpy as np
        import pandas as pd

        x_mat = pd.DataFrame(feature_rows, columns=feature_cols)
        preds = np.clip(reg.predict(x_mat), 0.0, 100.0)
        for row_idx, val in zip(valid_indices, preds):
            predicted_scores[row_idx] = float(val)

    enriched = []
    for idx, r in enumerate(rows):
        sid = r["segment_id"]
        base_p = r.get("probability")
        flooded = int(r.get("flooded") or 0)
        ev = elevs.get(sid, {})
        tier = int(tiers.get(ev.get("road_name", ""), 0))

        if base_p is None:
            enriched.append({
                "probability": None,
                "risk_score": None,
                "risk_level": None,
                "risk_reasons": [],
                "elev_min_m": ev.get("elev_min_m"),
                "elev_mean_m": ev.get("elev_mean_m"),
            })
            continue

        raw_score = predicted_scores.get(idx, float(base_p) * 100.0)
        if flooded > 0:
            raw_score = min(100.0, raw_score + min(35.0, flooded * 15.0))
        risk_score = round(min(100.0, max(0.0, raw_score)), 1)
        eff_prob = round(risk_score / 100.0, 4)
        lvl = risk_level(eff_prob)
        if flooded >= 2 and lvl == "green":
            lvl = "yellow"

        reasons = _segment_reasons(ev, tier, rain_1h, hum, float(base_p), flooded)
        enriched.append({
            "probability": eff_prob,
            "risk_score": risk_score,
            "risk_level": lvl,
            "risk_reasons": reasons,
            "elev_min_m": ev.get("elev_min_m"),
            "elev_mean_m": ev.get("elev_mean_m"),
        })
    return enriched
