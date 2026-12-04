import 'package:latlong2/latlong.dart';

/// Result of POST /api/v1/uploads/analyze.
class ImageAnalysisResult {
  final String? aiFloodLevel;
  final double? aiConfidence;
  final bool aiVerified;
  final String mode;
  final String? message;

  ImageAnalysisResult({
    this.aiFloodLevel,
    this.aiConfidence,
    this.aiVerified = false,
    required this.mode,
    this.message,
  });

  bool get hasPrediction => aiFloodLevel != null;

  factory ImageAnalysisResult.fromJson(Map<String, dynamic> j) => ImageAnalysisResult(
        aiFloodLevel: j['ai_flood_level'] as String?,
        aiConfidence: (j['ai_confidence'] as num?)?.toDouble(),
        aiVerified: (j['ai_verified'] as bool?) ?? false,
        mode: (j['mode'] as String?) ?? 'model_missing',
        message: j['message'] as String?,
      );
}

/// One item of GET /api/v1/reports.
class Report {
  final int id;
  final String? segmentId;
  final LatLng location;
  final String floodLevel;
  final String status;
  final int ageMinutes;
  final String? note;
  final String? imageUrl;
  final String? aiFloodLevel;
  final double? aiConfidence;
  final bool aiVerified;

  Report(
    this.id,
    this.segmentId,
    this.location,
    this.floodLevel,
    this.status,
    this.ageMinutes,
    this.note,
    this.imageUrl, {
    this.aiFloodLevel,
    this.aiConfidence,
    this.aiVerified = false,
  });

  bool get active => status == 'new' || status == 'verified';

  factory Report.fromJson(Map<String, dynamic> j) => Report(
        j['id'] as int,
        j['segment_id'] as String?,
        LatLng((j['lat'] as num).toDouble(), (j['lon'] as num).toDouble()),
        j['flood_level'] as String,
        j['status'] as String,
        (j['age_minutes'] as int?) ?? 0,
        j['note'] as String?,
        j['image_url'] as String?,
        aiFloodLevel: j['ai_flood_level'] as String?,
        aiConfidence: (j['ai_confidence'] as num?)?.toDouble(),
        aiVerified: (j['ai_verified'] as bool?) ?? false,
      );
}
