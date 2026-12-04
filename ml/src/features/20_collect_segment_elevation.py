"""Collect terrain elevation profiles for the 29 Thu Duc road segments.

Source: Open-Meteo Elevation API (Copernicus DEM GLO-90, ~90m resolution),
https://api.open-meteo.com/v1/elevation.
Caches results under data/processed/segment_elevation.{csv,json} so the backend
does not query external APIs per request.
"""

from __future__ import annotations

import json
import math
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
GEOJSON_PATH = ROOT / "backend" / "db" / "road_segments.geojson"
OUT_CSV = ROOT / "data" / "processed" / "segment_elevation.csv"
OUT_JSON = ROOT / "data" / "processed" / "segment_elevation.json"
ELEVATION_API_URL = "https://api.open-meteo.com/v1/elevation"
BATCH_SIZE = 80
MAX_SAMPLES_PER_SEGMENT = 5


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _sample_points(coords: list[list[float]], max_samples: int = MAX_SAMPLES_PER_SEGMENT) -> list[tuple[float, float]]:
    if len(coords) <= max_samples:
        return [(float(lat), float(lon)) for lon, lat in coords]
    idxs = sorted({round(i * (len(coords) - 1) / (max_samples - 1)) for i in range(max_samples)})
    return [(float(coords[i][1]), float(coords[i][0])) for i in idxs]


def _fetch_elevations_batch(client: httpx.Client, coords: list[tuple[float, float]]) -> list[float]:
    lats = ",".join(f"{lat:.6f}" for lat, _ in coords)
    lons = ",".join(f"{lon:.6f}" for _, lon in coords)
    for attempt in range(4):
        resp = client.get(ELEVATION_API_URL, params={"latitude": lats, "longitude": lons})
        if resp.status_code != 429:
            resp.raise_for_status()
            payload = resp.json()
            elevations = payload.get("elevation")
            if not isinstance(elevations, list) or len(elevations) != len(coords):
                raise ValueError(
                    f"Unexpected elevation payload size: {len(elevations or [])} != {len(coords)}"
                )
            return [float(v) for v in elevations]
        time.sleep(1.5 * (attempt + 1))
    resp.raise_for_status()
    return []


def collect_segment_elevations() -> list[dict]:
    fc = json.loads(GEOJSON_PATH.read_text(encoding="utf-8"))
    features = fc["features"]

    all_points: list[tuple[float, float]] = []
    seg_slices: list[tuple[dict, int, int]] = []
    for feat in features:
        coords = feat["geometry"]["coordinates"]  # [lon, lat]
        start = len(all_points)
        all_points.extend(_sample_points(coords))
        seg_slices.append((feat, start, len(all_points)))

    elevations: list[float] = []
    with httpx.Client(timeout=20.0) as client:
        for i in range(0, len(all_points), BATCH_SIZE):
            if i > 0:
                time.sleep(0.5)
            batch = all_points[i : i + BATCH_SIZE]
            elevations.extend(_fetch_elevations_batch(client, batch))

    records: list[dict] = []
    for feat, start, end in seg_slices:
        props = feat["properties"]
        pts = all_points[start:end]
        seg_elevs = elevations[start:end]

        # Compute length from geometry if missing or verify
        geom_len = sum(
            _haversine_m(pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1])
            for k in range(len(pts) - 1)
        )
        length_m = float(props.get("length_m") or geom_len or 1.0)
        elev_min = min(seg_elevs)
        elev_max = max(seg_elevs)
        elev_mean = statistics.mean(seg_elevs)
        elev_std = statistics.pstdev(seg_elevs) if len(seg_elevs) > 1 else 0.0
        elev_range = elev_max - elev_min
        slope_pct = (elev_range / max(length_m, 1.0)) * 100.0
        low_lying_score = round(1.0 / (1.0 + max(elev_min, 0.0) / 5.0), 4)
        mid = pts[len(pts) // 2]

        records.append({
            "segment_id": props["segment_id"],
            "name": props["name"],
            "road_name": props["road_name"],
            "length_m": round(length_m, 1),
            "n_points": len(pts),
            "center_lat": round(mid[0], 6),
            "center_lon": round(mid[1], 6),
            "elev_min_m": round(elev_min, 2),
            "elev_max_m": round(elev_max, 2),
            "elev_mean_m": round(elev_mean, 2),
            "elev_std_m": round(elev_std, 2),
            "elev_range_m": round(elev_range, 2),
            "slope_pct": round(slope_pct, 4),
            "low_lying_score": low_lying_score,
        })

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(records).to_csv(OUT_CSV, index=False, encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps(
            {
                "source": "Open-Meteo Elevation API (Copernicus DEM GLO-90)",
                "api_url": ELEVATION_API_URL,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "segments": {r["segment_id"]: r for r in records},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return records


if __name__ == "__main__":
    rows = collect_segment_elevations()
    print(f"Saved {len(rows)} segment elevation profiles -> {OUT_CSV}")
    for r in sorted(rows, key=lambda x: x["elev_min_m"])[:10]:
        print(
            f"  {r['segment_id']} {r['name']}: min={r['elev_min_m']}m "
            f"mean={r['elev_mean_m']}m slope={r['slope_pct']}%"
        )
