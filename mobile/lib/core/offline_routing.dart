import 'dart:math' as math;

import 'package:latlong2/latlong.dart';

import '../data/models/demo.dart';
import '../data/models/road_segment.dart';

class _Edge {
  final String id;
  final String name;
  final String from;
  final String to;
  final double lengthM;
  final String level;
  final bool blocked;
  final bool connector;
  final List<LatLng> coords;

  const _Edge({
    required this.id,
    required this.name,
    required this.from,
    required this.to,
    required this.lengthM,
    required this.level,
    required this.blocked,
    required this.connector,
    required this.coords,
  });
}

/// Offline flood-aware Dijkstra router over cached/seeded Thu Duc segments.
class OfflineRouting {
  static const _riskOrder = ['green', 'yellow', 'orange', 'red'];
  static const _multipliers = {'green': 1.0, 'yellow': 1.4, 'orange': 4.0};

  static double _haversineM(LatLng a, LatLng b) {
    const r = 6371000.0;
    final lat1 = a.latitude * math.pi / 180.0;
    final lat2 = b.latitude * math.pi / 180.0;
    final dLat = (b.latitude - a.latitude) * math.pi / 180.0;
    final dLon = (b.longitude - a.longitude) * math.pi / 180.0;
    final sinLat = math.sin(dLat / 2);
    final sinLon = math.sin(dLon / 2);
    final h = sinLat * sinLat + math.cos(lat1) * math.cos(lat2) * sinLon * sinLon;
    return 2.0 * r * math.atan2(math.sqrt(h), math.sqrt(1.0 - h));
  }

  static String _maxLevel(String a, String b) {
    final ia = _riskOrder.indexOf(a);
    final ib = _riskOrder.indexOf(b);
    return _riskOrder[math.max(math.max(ia, ib), 0)];
  }

  static RouteResult computeRoute({
    required RiskMap map,
    required List<RoutePoint> points,
    required String fromId,
    required String toId,
    int? horizon,
    bool isDemo = false,
  }) {
    final nodes = <String, LatLng>{};
    final adj = <String, List<_Edge>>{};
    final segEndpoints = <String, (String, String)>{};

    String getOrCreateNode(LatLng pt) {
      for (final entry in nodes.entries) {
        if (_haversineM(entry.value, pt) <= 25.0) return entry.key;
      }
      final id = 'N_${nodes.length.toString().padLeft(3, '0')}';
      nodes[id] = pt;
      adj[id] = [];
      return id;
    }

    void addBidirectional(_Edge e) {
      adj[e.from]!.add(e);
      adj[e.to]!.add(_Edge(
        id: e.id,
        name: e.name,
        from: e.to,
        to: e.from,
        lengthM: e.lengthM,
        level: e.level,
        blocked: e.blocked,
        connector: e.connector,
        coords: e.coords.reversed.toList(),
      ));
    }

    for (final s in map.segments) {
      if (s.points.length < 2) continue;
      final u = getOrCreateNode(s.points.first);
      final v = getOrCreateNode(s.points.last);
      var len = 0.0;
      for (var i = 0; i < s.points.length - 1; i++) {
        len += _haversineM(s.points[i], s.points[i + 1]);
      }
      segEndpoints[s.id] = (u, v);
      addBidirectional(_Edge(
        id: s.id,
        name: s.name,
        from: u,
        to: v,
        lengthM: len.clamp(10.0, double.infinity),
        level: s.level ?? 'green',
        blocked: s.blocked || s.level == 'red',
        connector: false,
        coords: s.points,
      ));
    }

    // Connect disjoint road components via Kruskal MST + close junction links
    final parent = {for (final id in nodes.keys) id: id};
    String find(String x) => parent[x] == x ? x : (parent[x] = find(parent[x]!));
    final nodeIds = nodes.keys.toList();
    final pairs = <(double, String, String)>[];
    for (var i = 0; i < nodeIds.length; i++) {
      for (var j = i + 1; j < nodeIds.length; j++) {
        final a = nodeIds[i], b = nodeIds[j];
        pairs.add((_haversineM(nodes[a]!, nodes[b]!), a, b));
      }
    }
    pairs.sort((a, b) => a.$1.compareTo(b.$1));
    var connCount = 0;
    for (final (d, a, b) in pairs) {
      final ra = find(a), rb = find(b);
      if (ra != rb) {
        parent[ra] = rb;
        connCount++;
        addBidirectional(_Edge(
          id: 'CONN_$connCount',
          name: 'Đường nối khu vực',
          from: a,
          to: b,
          lengthM: math.max(20.0, d),
          level: 'green',
          blocked: false,
          connector: true,
          coords: [nodes[a]!, nodes[b]!],
        ));
      }
    }

    // Add one extra short link for degree-1 nodes so detours remain possible offline
    final connected = <(String, String)>{
      for (final eList in adj.values)
        for (final e in eList) (e.from, e.to),
    };
    for (final u in nodeIds) {
      if ((adj[u]?.length ?? 0) > 1) continue;
      String? bestV;
      var bestD = double.infinity;
      for (final v in nodeIds) {
        if (v == u || connected.contains((u, v))) continue;
        final d = _haversineM(nodes[u]!, nodes[v]!);
        if (d < bestD) {
          bestD = d;
          bestV = v;
        }
      }
      if (bestV != null) {
        connCount++;
        connected.add((u, bestV));
        connected.add((bestV, u));
        addBidirectional(_Edge(
          id: 'CONN_$connCount',
          name: 'Đường vòng khu vực',
          from: u,
          to: bestV,
          lengthM: math.max(20.0, bestD),
          level: 'green',
          blocked: false,
          connector: true,
          coords: [nodes[u]!, nodes[bestV]!],
        ));
      }
    }

    String? resolveNode(String pointId) {
      final exact = points.where((p) => p.id == pointId).firstOrNull;
      if (exact != null && nodes.containsKey(exact.nodeId)) return exact.nodeId;
      if (segEndpoints.containsKey(pointId)) return segEndpoints[pointId]!.$1;
      if (exact != null && nodes.isNotEmpty) {
        return nodeIds.reduce((a, b) =>
            _haversineM(nodes[a]!, exact.coordinates) <= _haversineM(nodes[b]!, exact.coordinates)
                ? a
                : b);
      }
      return null;
    }

    final start = resolveNode(fromId);
    final end = resolveNode(toId);
    if (start == null || end == null || start == end) {
      return RouteResult(
        status: 'unreachable',
        scenario: 'offline',
        fromPoint: fromId,
        toPoint: toId,
        horizon: horizon,
        messages: ['Không đủ tọa độ để tìm tuyến offline giữa 2 điểm này.'],
        disclaimer: 'Tính toán ngoại tuyến trên điện thoại từ dữ liệu đã lưu.',
        isDemo: isDemo,
      );
    }

    List<_Edge>? dijkstra({required bool useRisk}) {
      final dist = {for (final id in nodeIds) id: double.infinity};
      final prevEdge = <String, _Edge>{};
      final visited = <String>{};
      dist[start] = 0.0;

      while (visited.length < nodeIds.length) {
        String? u;
        var best = double.infinity;
        for (final id in nodeIds) {
          if (!visited.contains(id) && dist[id]! < best) {
            best = dist[id]!;
            u = id;
          }
        }
        if (u == null || u == end) break;
        visited.add(u);
        for (final e in adj[u]!) {
          final mult = useRisk ? (_multipliers[e.level] ?? double.infinity) : 1.0;
          if (mult.isInfinite) continue;
          final cand = dist[u]! + e.lengthM * mult;
          if (cand < dist[e.to]!) {
            dist[e.to] = cand;
            prevEdge[e.to] = e;
          }
        }
      }
      if (!prevEdge.containsKey(end)) return null;
      final path = <_Edge>[];
      var cur = end;
      while (cur != start) {
        final e = prevEdge[cur];
        if (e == null) return null;
        path.add(e);
        cur = e.from;
      }
      return path.reversed.toList();
    }

    RoutePath? toRoutePath(List<_Edge>? edges) {
      if (edges == null || edges.isEmpty) return null;
      var len = 0.0;
      var worst = 'green';
      final pts = <LatLng>[];
      final ids = <String>[];
      final blocked = <String>[];
      for (var i = 0; i < edges.length; i++) {
        final e = edges[i];
        len += e.lengthM;
        worst = _maxLevel(worst, e.level);
        ids.add(e.id);
        if (e.blocked) blocked.add(e.id);
        pts.addAll(i > 0 && e.coords.isNotEmpty ? e.coords.skip(1) : e.coords);
      }
      return RoutePath(
        lengthM: (len * 10).round() / 10.0,
        etaMin: math.max(1.0, ((len / 500.0) * 10).round() / 10.0),
        maxLevel: worst,
        edges: ids,
        blockedEdges: blocked,
        geometry: pts,
      );
    }

    final rec = toRoutePath(dijkstra(useRisk: true));
    final shortest = toRoutePath(dijkstra(useRisk: false));

    if (rec == null) {
      return RouteResult(
        status: 'unreachable',
        scenario: 'offline',
        fromPoint: fromId,
        toPoint: toId,
        horizon: horizon,
        shortest: shortest,
        messages: ['Tuyến đường hiện bị chặn bởi đoạn ngập mức Đỏ (ngoại tuyến).'],
        disclaimer: 'Tính toán ngoại tuyến trên điện thoại từ dữ liệu đã lưu.',
        isDemo: isDemo,
      );
    }

    final shortestEdges = shortest?.edges.toSet() ?? {};
    final recEdges = rec.edges.toSet();
    final isDetour = shortest != null &&
        (shortest.blockedEdges.isNotEmpty ||
            shortestEdges.length != recEdges.length ||
            !shortestEdges.containsAll(recEdges));
    final avoided = <String>[
      if (shortest != null)
        for (final id in shortest.edges)
          if (!recEdges.contains(id) && !id.startsWith('CONN_'))
            map.segmentName(id) ?? id,
    ];

    return RouteResult(
      status: isDetour ? 'detour' : 'ok',
      scenario: 'offline',
      fromPoint: fromId,
      toPoint: toId,
      horizon: horizon,
      recommended: rec,
      shortest: isDetour ? shortest : null,
      avoidedSegments: avoided,
      messages: [
        isDetour
            ? 'Định tuyến ngoại tuyến: gợi ý đường vòng tránh đoạn rủi ro cao.'
            : 'Định tuyến ngoại tuyến: tuyến đường thông suốt từ dữ liệu đã lưu.',
      ],
      disclaimer: 'Tính toán ngoại tuyến trên điện thoại từ dữ liệu đã lưu.',
      isDemo: isDemo,
    );
  }
}
