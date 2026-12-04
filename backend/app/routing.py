"""Shared flood-aware Dijkstra routing for both real segments and demo simulation."""

from __future__ import annotations

import heapq
import json
import math
from functools import lru_cache
from pathlib import Path

from . import config

RISK_ORDER = ["green", "yellow", "orange", "red"]
MULTIPLIERS = {"green": 1.0, "yellow": 1.4, "orange": 4.0, "red": float("inf")}

_GEOJSON_PATH = config.BACKEND_DIR / "db" / "road_segments.geojson"


def max_level(lvl1: str | None, lvl2: str | None) -> str:
    idx1 = RISK_ORDER.index(lvl1) if lvl1 in RISK_ORDER else -1
    idx2 = RISK_ORDER.index(lvl2) if lvl2 in RISK_ORDER else -1
    return RISK_ORDER[max(idx1, idx2)] if max(idx1, idx2) >= 0 else "green"


def haversine_m(c1: list[float] | tuple[float, float], c2: list[float] | tuple[float, float]) -> float:
    """Distance in meters between two [lon, lat] coordinates."""
    r = 6_371_000.0
    lon1, lat1 = math.radians(c1[0]), math.radians(c1[1])
    lon2, lat2 = math.radians(c2[0]), math.radians(c2[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def run_dijkstra(
    adj: dict[str, list[dict]],
    node_ids: list[str] | set[str],
    start_id: str,
    end_id: str,
    use_risk_cost: bool = True,
) -> tuple[list[dict] | None, float]:
    """Shortest or risk-penalized path using MULTIPLIERS and dead_end alley rules."""
    pq: list[tuple[float, int, str, list[dict]]] = [(0.0, 0, start_id, [])]
    best_cost = {nid: float("inf") for nid in node_ids}
    best_cost[start_id] = 0.0
    tie = 0

    while pq:
        cost, _, u, path = heapq.heappop(pq)
        if cost > best_cost[u]:
            continue
        if u == end_id:
            return path, cost

        for edge in adj.get(u, ()):
            v = edge["to"]
            if edge.get("dead_end") and start_id not in (edge["from"], edge["to"]) and end_id not in (edge["from"], edge["to"]):
                continue

            mult = MULTIPLIERS.get(edge["level"], 1.0) if use_risk_cost else 1.0
            if mult == float("inf"):
                continue

            new_cost = cost + float(edge["length_m"]) * mult
            if new_cost < best_cost.get(v, float("inf")):
                best_cost[v] = new_cost
                tie += 1
                heapq.heappush(pq, (new_cost, tie, v, path + [edge]))

    return None, float("inf")


def build_path_payload(path_edges: list[dict] | None) -> dict | None:
    if not path_edges:
        return None
    total_len = sum(float(e["length_m"]) for e in path_edges)
    eta = round(max(1.0, total_len / 500.0), 1)  # 500 m/min = 30 km/h
    worst = "green"
    coords: list[list[float]] = []
    edge_ids: list[str] = []
    for i, e in enumerate(path_edges):
        edge_ids.append(e["id"])
        worst = max_level(worst, e["level"])
        c_list = e["coordinates"]
        if i > 0 and c_list:
            c_list = c_list[1:]
        coords.extend(c_list)
    return {
        "length_m": round(total_len, 1),
        "eta_min": eta,
        "max_level": worst,
        "edges": edge_ids,
        "geometry": {"type": "LineString", "coordinates": coords},
    }


@lru_cache(maxsize=1)
def _load_real_topology() -> dict:
    """Build a connected real-road graph over the 29 GeoJSON segments + ring connectors."""
    fc = json.loads(_GEOJSON_PATH.read_text(encoding="utf-8"))
    nodes: list[dict] = []  # {id, coord}
    edges: list[dict] = []
    route_points: list[dict] = []

    def get_or_create_node(coord: list[float], merge_radius_m: float = 25.0) -> str:
        for n in nodes:
            if haversine_m(n["coord"], coord) <= merge_radius_m:
                return n["id"]
        nid = f"N_{len(nodes):03d}"
        nodes.append({"id": nid, "coord": [round(float(coord[0]), 6), round(float(coord[1]), 6)]})
        return nid

    seg_endpoints: list[tuple[str, str, str]] = []  # (seg_id, start_nid, end_nid)
    for feat in fc["features"]:
        props = feat["properties"]
        coords = feat["geometry"]["coordinates"]
        sid = props["segment_id"]
        u = get_or_create_node(coords[0])
        v = get_or_create_node(coords[-1])
        length_m = float(props.get("length_m") or sum(
            haversine_m(coords[k], coords[k + 1]) for k in range(len(coords) - 1)
        ))
        edges.append({
            "id": sid,
            "segment_id": sid,
            "name": props["name"],
            "from_node": u,
            "to_node": v,
            "length_m": round(length_m, 1),
            "coordinates": coords,
            "kind": "main",
            "dead_end": False,
        })
        seg_endpoints.append((sid, u, v))
        route_points.append({
            "id": sid,
            "node_id": u,
            "name": props["name"],
            "coordinates": nodes[int(u.split("_")[1])]["coord"],
        })

    # Track union-find components, then link both ends of each disjoint corridor to nearest neighbors
    # to avoid single-edge bottlenecks and allow real alternative detours around flooded roads.
    node_map = {n["id"]: n for n in nodes}
    comp = {n["id"]: n["id"] for n in nodes}

    def find(x: str) -> str:
        while comp[x] != x:
            comp[x] = comp[comp[x]]
            x = comp[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            comp[rb] = ra

    for e in edges:
        union(e["from_node"], e["to_node"])

    added_pairs: set[tuple[str, str]] = set()

    def add_connector(u: str, v: str) -> None:
        key = (min(u, v), max(u, v))
        if u == v or key in added_pairs:
            return
        added_pairs.add(key)
        c1, c2 = node_map[u]["coord"], node_map[v]["coord"]
        dist = max(20.0, haversine_m(c1, c2) * 1.2)
        edges.append({
            "id": f"LINK_{u}_{v}",
            "segment_id": None,
            "name": "Tuyến kết nối khu vực",
            "from_node": u,
            "to_node": v,
            "length_m": round(dist, 1),
            "coordinates": [c1, c2],
            "kind": "connector",
            "dead_end": False,
        })
        union(u, v)

    # First ensure single connected graph via Kruskal-style closest inter-component links
    all_pairs: list[tuple[float, str, str]] = []
    node_ids = [n["id"] for n in nodes]
    for i in range(len(node_ids)):
        for j in range(i + 1, len(node_ids)):
            u, v = node_ids[i], node_ids[j]
            all_pairs.append((haversine_m(node_map[u]["coord"], node_map[v]["coord"]), u, v))
    all_pairs.sort()

    for _, u, v in all_pairs:
        if find(u) != find(v):
            add_connector(u, v)

    # Add ring connectors for every node with degree == 1 (corridor outer tips) so detours exist
    deg: dict[str, int] = {nid: 0 for nid in node_ids}
    for e in edges:
        deg[e["from_node"]] += 1
        deg[e["to_node"]] += 1
    for nid in node_ids:
        if deg[nid] == 1:
            # connect to nearest non-adjacent node > 150m away
            for _, u, v in all_pairs:
                other = v if u == nid else (u if v == nid else None)
                if other and (min(nid, other), max(nid, other)) not in added_pairs:
                    if not any(
                        (e["from_node"] == nid and e["to_node"] == other)
                        or (e["to_node"] == nid and e["from_node"] == other)
                        for e in edges
                    ):
                        add_connector(nid, other)
                        deg[nid] += 1
                        deg[other] += 1
                        break

    return {"nodes": nodes, "edges": edges, "route_points": route_points}


def get_real_route_points() -> list[dict]:
    return list(_load_real_topology()["route_points"])


def compute_real_route(
    from_point: str,
    to_point: str,
    segment_states: dict[str, dict],
    horizon: int | None = None,
) -> dict:
    """Compute shortest & flood-aware recommended routes using live segment risks."""
    topo = _load_real_topology()
    pts = {p["id"]: p for p in topo["route_points"]}
    node_ids = {n["id"] for n in topo["nodes"]}

    start_node_id = pts[from_point]["node_id"] if from_point in pts else (
        from_point if from_point in node_ids else None
    )
    end_node_id = pts[to_point]["node_id"] if to_point in pts else (
        to_point if to_point in node_ids else None
    )
    if not start_node_id or not end_node_id:
        raise ValueError(f"Không tìm thấy điểm đi/đến '{from_point}' hoặc '{to_point}'.")

    adj: dict[str, list[dict]] = {nid: [] for nid in node_ids}
    for e in topo["edges"]:
        sid = e["segment_id"]
        st = segment_states.get(sid, {}) if sid else {}
        lvl = st.get("risk_level") or "green"
        blocked = lvl == "red"
        info = {
            **e,
            "from": e["from_node"],
            "to": e["to_node"],
            "level": lvl,
            "blocked": blocked,
            "risk_score": st.get("risk_score"),
        }
        adj[e["from_node"]].append(info)
        rev = {
            **info,
            "from": e["to_node"],
            "to": e["from_node"],
            "coordinates": list(reversed(e["coordinates"])),
        }
        adj[e["to_node"]].append(rev)

    rec_path, _ = run_dijkstra(adj, node_ids, start_node_id, end_node_id, use_risk_cost=True)
    short_path, _ = run_dijkstra(adj, node_ids, start_node_id, end_node_id, use_risk_cost=False)

    rec_payload = build_path_payload(rec_path)
    short_payload = build_path_payload(short_path)
    blocked_in_shortest = [e["id"] for e in (short_path or []) if e["blocked"]]
    if short_payload:
        short_payload["blocked_edges"] = blocked_in_shortest

    avoided_segments: list[str] = []
    if rec_payload is None:
        status = "unreachable"
        messages = [
            "Không tìm thấy tuyến đường an toàn vì các hướng đi đều có đoạn nguy cơ Rất cao (mức Đỏ)."
        ]
    else:
        rec_edges = set(rec_payload["edges"])
        avoided_segments = [
            e["name"]
            for e in (short_path or [])
            if e["id"] not in rec_edges and e["level"] in ("orange", "red")
        ]
        if avoided_segments:
            status = "detour"
            messages = [
                f"Đã tìm tuyến vòng tránh đoạn rủi ro cao: {', '.join(dict.fromkeys(avoided_segments))}."
            ]
        elif rec_payload["max_level"] in ("orange", "yellow"):
            status = "warning"
            messages = [
                "Tuyến đi qua đoạn có nguy cơ trung bình/cao, chú ý quan sát mặt đường khi di chuyển."
            ]
        else:
            status = "ok"
            messages = ["Tuyến đường thông suốt, chưa ghi nhận đoạn có rủi ro ngập nghiêm trọng."]

    return {
        "status": status,
        "scenario": "live",
        "from_point": from_point,
        "to_point": to_point,
        "horizon": horizon,
        "recommended": rec_payload,
        "shortest": short_payload,
        "avoided_segments": list(dict.fromkeys(avoided_segments)),
        "messages": messages,
        "disclaimer": (
            "Định tuyến dựa trên điểm nguy cơ từng đoạn (địa hình DEM + thời tiết Open-Meteo + báo cáo cộng đồng) "
            "và kết nối sơ bộ giữa các trục đường; chỉ mang tính tham khảo."
        ),
        "is_demo": False,
    }
