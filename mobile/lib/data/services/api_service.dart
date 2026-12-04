import 'dart:convert';
import 'dart:io';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart' show rootBundle;
import 'package:latlong2/latlong.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../core/offline_routing.dart';
import '../models/demo.dart';
import '../models/forecast.dart';
import '../models/report.dart';
import '../models/road_segment.dart';

/// Backend address. Default = host machine seen from the Android emulator.
/// Real phone: flutter run --dart-define=API_URL=http://192.168.1.10:8000
const apiBaseUrl = String.fromEnvironment('API_URL', defaultValue: 'http://10.0.2.2:8000');

class ApiException implements Exception {
  final String message;
  final int? status;

  ApiException(this.message, [this.status]);

  @override
  String toString() => message;
}

/// Client of the backend REST API (see backend/docs/architecture.md).
class ApiService {
  final Dio _dio;
  final bool enableOfflineFallback;
  final ValueNotifier<bool> offlineMode = ValueNotifier(false);
  Map<String, dynamic>? _seedCache;

  ApiService([Dio? dio, bool? enableOfflineFallback])
      : enableOfflineFallback = enableOfflineFallback ?? (dio == null),
        _dio = dio ??
            Dio(BaseOptions(
              baseUrl: apiBaseUrl,
              connectTimeout: const Duration(seconds: 8),
              receiveTimeout: const Duration(seconds: 20),
            ));

  String get baseUrl => _dio.options.baseUrl;

  set baseUrl(String url) {
    _dio.options.baseUrl = sanitizeApiUrl(url);
  }

  static String? validateApiUrl(String input) {
    final trimmed = input.trim();
    if (trimmed.isEmpty) return 'Vui lòng nhập URL máy chủ';
    if (!trimmed.startsWith('http://') && !trimmed.startsWith('https://')) {
      return 'URL phải bắt đầu bằng http:// hoặc https://';
    }
    try {
      final uri = Uri.parse(trimmed);
      if (!uri.hasAuthority || uri.host.isEmpty) {
        return 'Cấu trúc URL không hợp lệ';
      }
    } catch (_) {
      return 'Cấu trúc URL không hợp lệ';
    }
    return null;
  }

  static String sanitizeApiUrl(String input) {
    var trimmed = input.trim();
    while (trimmed.endsWith('/')) {
      trimmed = trimmed.substring(0, trimmed.length - 1);
    }
    return trimmed;
  }

  Future<Map<String, dynamic>> checkHealth([String? targetUrl]) async {
    final currentUrl = _dio.options.baseUrl;
    if (targetUrl != null && targetUrl.trim().isNotEmpty) {
      _dio.options.baseUrl = sanitizeApiUrl(targetUrl);
    }
    try {
      final res = await _dio.get('/health');
      if (res.data is Map) {
        return Map<String, dynamic>.from(res.data as Map);
      }
      throw ApiException('Máy chủ trả về dữ liệu không hợp lệ.');
    } on DioException catch (e) {
      throw ApiException(_message(e), e.response?.statusCode);
    } catch (e) {
      if (e is ApiException) rethrow;
      throw ApiException('Không kết nối được máy chủ. Kiểm tra mạng rồi thử lại.');
    } finally {
      if (targetUrl != null && targetUrl.trim().isNotEmpty) {
        _dio.options.baseUrl = currentUrl;
      }
    }
  }

  Future<void> _writeCache(String key, dynamic data) async {
    if (!enableOfflineFallback) return;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString('cache_$key', jsonEncode(data));
    } catch (_) {}
  }

  Future<dynamic> _readCache(String key) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString('cache_$key');
      if (raw != null && raw.isNotEmpty) return jsonDecode(raw);
    } catch (_) {}
    return null;
  }

  Future<dynamic> _seedSection(String section) async {
    try {
      _seedCache ??= jsonDecode(await rootBundle.loadString('assets/offline_seed.json'))
          as Map<String, dynamic>;
      return _seedCache![section];
    } catch (_) {
      return null;
    }
  }

  Future<T> _call<T>(Future<Response<dynamic>> Function() request, T Function(dynamic) parse) async {
    try {
      final data = (await request()).data;
      if (enableOfflineFallback) offlineMode.value = false;
      return parse(data);
    } on DioException catch (e) {
      throw ApiException(_message(e), e.response?.statusCode);
    }
  }

  Future<T> _callCached<T>(
    String cacheKey,
    Future<Response<dynamic>> Function() request,
    T Function(dynamic) parse, {
    Future<dynamic> Function()? seedFallback,
  }) async {
    try {
      final data = (await request()).data;
      await _writeCache(cacheKey, data);
      if (enableOfflineFallback) offlineMode.value = false;
      return parse(data);
    } on DioException catch (e) {
      if (enableOfflineFallback && e.response == null) {
        final cached = await _readCache(cacheKey) ?? await seedFallback?.call();
        if (cached != null) {
          offlineMode.value = true;
          return parse(cached);
        }
      }
      throw ApiException(_message(e), e.response?.statusCode);
    }
  }

  /// The backend answers errors as {"detail": text | {"message": text} | [{"msg": text}]}.
  static String _message(DioException e) {
    final data = e.response?.data;
    final detail = data is Map ? data['detail'] : null;
    if (detail is String) return detail;
    if (detail is Map && detail['message'] is String) return detail['message'] as String;
    if (detail is List && detail.isNotEmpty) {
      return '${detail.first['msg']}'.replaceFirst('Value error, ', '');
    }
    if (e.response == null) return 'Không kết nối được máy chủ. Kiểm tra mạng rồi thử lại.';
    return 'Máy chủ đang lỗi (${e.response!.statusCode}). Thử lại sau.';
  }

  Future<RiskMap> getRiskMap({int? horizon}) => _callCached(
      'map_risks_${horizon ?? "all"}',
      () => _dio.get('/api/v1/map/risks', queryParameters: {'horizon': ?horizon}),
      (d) => RiskMap.fromJson(d as Map<String, dynamic>),
      seedFallback: () async =>
          (horizon != null ? await _readCache('map_risks_all') : null) ??
          await _seedSection('map_risks'));

  Future<Forecast> getForecast(String segmentId) => _callCached(
        'forecast_$segmentId',
        () => _dio.get('/api/v1/forecast/$segmentId'),
        (d) => Forecast.fromJson(d as Map<String, dynamic>),
        seedFallback: () async {
          final sample = await _seedSection('sample_forecast');
          if (sample is! Map<String, dynamic>) return null;
          final map = await getRiskMap();
          final seg = map.segments.where((s) => s.id == segmentId).firstOrNull;
          if (seg == null) return sample;
          return {
            ...sample,
            'segment_id': seg.id,
            'name': seg.name,
            if (seg.probability != null)
              'horizons': [
                for (var h = 1; h <= 6; h++)
                  {'h': h, 'probability': seg.probability, 'level': seg.level},
              ],
          };
        },
      );

  Future<Explanation> getExplanation(String segmentId, int horizon) => _callCached(
        'explain_${segmentId}_$horizon',
        () => _dio.get('/api/v1/explain/$segmentId', queryParameters: {'horizon': horizon}),
        (d) => Explanation.fromJson(d as Map<String, dynamic>),
        seedFallback: () async => await _seedSection('sample_explain'),
      );

  Future<Weather> getWeather({double? lat, double? lon, String? locationName}) => _callCached(
        'weather_current',
        () => _dio.get('/api/v1/weather/current', queryParameters: {
          'lat': ?lat,
          'lon': ?lon,
          'location_name': ?locationName,
        }),
        (d) => Weather.fromJson(d as Map<String, dynamic>),
        seedFallback: () async {
          final base = await _seedSection('weather');
          if (base is! Map<String, dynamic>) return null;
          return {
            ...base,
            'location_name': ?locationName,
            'lat': ?lat,
            'lon': ?lon,
          };
        },
      );

  Future<List<Report>> getReports({String? segmentId}) => _callCached(
        segmentId == null ? 'reports_all' : 'reports_$segmentId',
        () => _dio.get('/api/v1/reports',
            queryParameters: {'limit': 100, 'segment_id': ?segmentId}),
        (d) => [for (final r in d['items'] as List) Report.fromJson(r as Map<String, dynamic>)],
        seedFallback: () async {
          final raw = await _readCache('reports_all') ?? await _seedSection('reports');
          if (raw is! Map<String, dynamic>) return null;
          if (segmentId == null) return raw;
          final items = (raw['items'] as List? ?? [])
              .where((e) => e is Map && e['segment_id'] == segmentId)
              .toList();
          return {'items': items};
        },
      );

  MultipartFile _photoPart(String imagePath) => MultipartFile.fromBytes(
        File(imagePath).readAsBytesSync(),
        filename: imagePath.split(RegExp(r'[/\\]')).last,
      );

  Future<ImageAnalysisResult> analyzeImage(String imagePath) => _call(
        () async => _dio.post(
          '/api/v1/uploads/analyze',
          data: FormData.fromMap({'file': _photoPart(imagePath)}),
        ),
        (d) => ImageAnalysisResult.fromJson(d as Map<String, dynamic>),
      );

  /// Uploads the photo first (if any), then sends the report. The server assigns the
  /// nearest road segment from the coordinates.
  Future<Report> sendReport({
    required LatLng at,
    required String floodLevel,
    String? note,
    String? imagePath,
    String? aiFloodLevel,
    double? aiConfidence,
    bool aiVerified = false,
  }) =>
      _call(() async {
        String? imageUrl;
        if (imagePath != null) {
          final upload = await _dio.post('/api/v1/uploads',
              data: FormData.fromMap({'file': _photoPart(imagePath)}));
          imageUrl = upload.data['image_url'] as String;
        }
        return _dio.post('/api/v1/reports', data: {
          'lat': at.latitude,
          'lon': at.longitude,
          'flood_level': floodLevel,
          if (note != null && note.isNotEmpty) 'note': note,
          'image_url': ?imageUrl,
          if (aiFloodLevel != null) ...{
            'ai_flood_level': aiFloodLevel,
            'ai_confidence': aiConfidence,
            'ai_verified': aiVerified,
          },
        });
      }, (d) => Report.fromJson(d as Map<String, dynamic>));

  Future<List<RoutePoint>> getRoutePoints() => _callCached(
        'route_points',
        () => _dio.get('/api/v1/route-points'),
        (d) => [for (final p in d['items'] as List) RoutePoint.fromJson(p as Map<String, dynamic>)],
        seedFallback: () => _seedSection('route_points'),
      );

  Future<RouteResult> getRoute({
    required String fromPoint,
    required String toPoint,
    int? horizon,
  }) async {
    final cacheKey = 'route_${fromPoint}_${toPoint}_${horizon ?? "all"}';
    try {
      final data = (await _dio.get('/api/v1/route', queryParameters: {
        'from': fromPoint,
        'to': toPoint,
        'horizon': ?horizon,
      }))
          .data;
      await _writeCache(cacheKey, data);
      if (enableOfflineFallback) offlineMode.value = false;
      return RouteResult.fromJson(data as Map<String, dynamic>);
    } on DioException catch (e) {
      if (enableOfflineFallback && e.response == null) {
        final cached = await _readCache(cacheKey);
        if (cached is Map<String, dynamic>) {
          offlineMode.value = true;
          return RouteResult.fromJson(cached);
        }
        // Offline Dijkstra fallback: compute between ANY 2 arbitrary points locally.
        final map = await getRiskMap(horizon: horizon);
        final points = await getRoutePoints();
        offlineMode.value = true;
        return OfflineRouting.computeRoute(
          map: map,
          points: points,
          fromId: fromPoint,
          toId: toPoint,
          horizon: horizon,
        );
      }
      throw ApiException(_message(e), e.response?.statusCode);
    }
  }

  /// Absolute URL of a report photo ("/uploads/x.jpg" in the API).
  String imageUrl(String path) => '${_dio.options.baseUrl}$path';

  // ------------------------------------------------------------
  // Demo simulation endpoints (/api/v1/demo/*)
  // ------------------------------------------------------------

  Future<List<DemoScenario>> getDemoScenarios() => _callCached(
        'demo_scenarios',
        () => _dio.get('/api/v1/demo/scenarios'),
        (d) => [for (final s in d['scenarios'] as List) DemoScenario.fromJson(s as Map<String, dynamic>)],
        seedFallback: () => _seedSection('demo_scenarios'),
      );

  Future<RiskMap> getDemoMap({String scenario = 'heavy', int? horizon}) => _callCached(
        'demo_map_${scenario}_${horizon ?? "all"}',
        () => _dio.get('/api/v1/demo/map', queryParameters: {
          'scenario': scenario,
          'horizon': ?horizon,
        }),
        (d) => RiskMap.fromJson(d as Map<String, dynamic>),
        seedFallback: () async =>
            await _readCache('demo_map_heavy_all') ?? await _seedSection('demo_map_heavy'),
      );

  Future<Forecast> getDemoForecast(String segmentId, {String scenario = 'heavy'}) => _callCached(
        'demo_forecast_${segmentId}_$scenario',
        () => _dio.get('/api/v1/demo/forecast/$segmentId', queryParameters: {'scenario': scenario}),
        (d) => Forecast.fromJson(d as Map<String, dynamic>),
        seedFallback: () => _seedSection('sample_forecast'),
      );

  Future<List<RoutePoint>> getDemoRoutePoints() => _callCached(
        'demo_route_points',
        () => _dio.get('/api/v1/demo/route-points'),
        (d) => [for (final p in d['items'] as List) RoutePoint.fromJson(p as Map<String, dynamic>)],
        seedFallback: () => _seedSection('demo_route_points'),
      );

  Future<RouteResult> getDemoRoute({
    String scenario = 'heavy',
    required String fromPoint,
    required String toPoint,
    int? horizon,
  }) async {
    final cacheKey = 'demo_route_${scenario}_${fromPoint}_${toPoint}_${horizon ?? "all"}';
    try {
      final data = (await _dio.get('/api/v1/demo/route', queryParameters: {
        'scenario': scenario,
        'from': fromPoint,
        'to': toPoint,
        'horizon': ?horizon,
      }))
          .data;
      await _writeCache(cacheKey, data);
      if (enableOfflineFallback) offlineMode.value = false;
      return RouteResult.fromJson(data as Map<String, dynamic>);
    } on DioException catch (e) {
      if (enableOfflineFallback && e.response == null) {
        final cached = await _readCache(cacheKey);
        if (cached is Map<String, dynamic>) {
          offlineMode.value = true;
          return RouteResult.fromJson(cached);
        }
        final map = await getDemoMap(scenario: scenario, horizon: horizon);
        final points = await getDemoRoutePoints();
        offlineMode.value = true;
        return OfflineRouting.computeRoute(
          map: map,
          points: points,
          fromId: fromPoint,
          toId: toPoint,
          horizon: horizon,
        );
      }
      throw ApiException(_message(e), e.response?.statusCode);
    }
  }
}
