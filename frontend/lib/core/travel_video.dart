import 'config.dart';

/// A video style the server offers (FR-V1).
class VideoTemplate {
  final String id;
  final String name;
  final String description;
  final bool portrait;
  final int? estimatedSeconds;

  const VideoTemplate({
    required this.id,
    required this.name,
    required this.description,
    required this.portrait,
    this.estimatedSeconds,
  });

  factory VideoTemplate.fromJson(Map<String, dynamic> j) => VideoTemplate(
        id: j['id'] as String,
        name: j['name'] as String? ?? '',
        description: j['description'] as String? ?? '',
        portrait: j['orientation'] == 'portrait',
        estimatedSeconds: (j['estimated_seconds'] as num?)?.round(),
      );

  String get shape => portrait ? 'Upright, for phones' : 'Wide, for screens';
}

/// A travel video being made, or made (FR-V2).
class TravelVideo {
  final String id;
  final String templateId;
  final String templateName;
  final String status; // queued | rendering | done | failed | expired
  final double progress;
  final String error;
  final double durationSec;
  final int sizeBytes;
  final String downloadPath;
  final DateTime? createdAt;

  const TravelVideo({
    required this.id,
    required this.templateId,
    required this.templateName,
    required this.status,
    this.progress = 0,
    this.error = '',
    this.durationSec = 0,
    this.sizeBytes = 0,
    this.downloadPath = '',
    this.createdAt,
  });

  factory TravelVideo.fromJson(Map<String, dynamic> j) => TravelVideo(
        id: j['id'] as String,
        templateId: j['template_id'] as String? ?? '',
        templateName: j['template_name'] as String? ?? '',
        status: j['status'] as String? ?? 'failed',
        progress: (j['progress'] as num?)?.toDouble() ?? 0,
        error: j['error'] as String? ?? '',
        durationSec: (j['duration_sec'] as num?)?.toDouble() ?? 0,
        sizeBytes: (j['size_bytes'] as num?)?.toInt() ?? 0,
        downloadPath: j['download_url'] as String? ?? '',
        createdAt: DateTime.tryParse(j['created_at'] as String? ?? '')?.toLocal(),
      );

  bool get working => status == 'queued' || status == 'rendering';
  bool get ready => status == 'done' && downloadPath.isNotEmpty;

  /// The file to play; the link carries its own short-lived key.
  String get playUrl => ready ? AppConfig.media(downloadPath) : '';
  String get downloadUrl => ready ? '$playUrl&download=true' : '';

  String get stage => switch (status) {
        'queued' => 'Waiting to start…',
        'rendering' => 'Making your video… ${(progress * 100).clamp(0, 99).round()}%',
        'done' => 'Ready',
        'expired' => 'Replaced by newer videos',
        _ => 'Could not be made',
      };

  String get details {
    if (!ready) return '';
    final mb = sizeBytes / (1024 * 1024);
    final secs = durationSec.round();
    final length = secs >= 60 ? '${secs ~/ 60} min ${secs % 60} s' : '$secs s';
    return '$length · ${mb < 1 ? '${(sizeBytes / 1024).round()} KB' : '${mb.toStringAsFixed(1)} MB'}';
  }
}
