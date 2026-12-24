import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:video_player/video_player.dart';

import '../core/app_state.dart';
import '../core/models.dart';
import '../core/travel_video.dart';
import '../theme.dart';

/// Make a travel video of a plan (UC-18) and play or download it (UC-19).
///
/// The user picks a style, the server makes the video in the background, and this screen
/// follows its progress. Leaving the screen does not stop the video; it is listed here later.
class TravelVideoScreen extends StatefulWidget {
  const TravelVideoScreen({super.key, required this.itinerary, this.pollEvery = const Duration(seconds: 2)});

  final Itinerary itinerary;
  final Duration pollEvery;

  @override
  State<TravelVideoScreen> createState() => _TravelVideoScreenState();
}

class _TravelVideoScreenState extends State<TravelVideoScreen> {
  List<VideoTemplate> _templates = [];
  List<TravelVideo> _videos = [];
  String? _chosen;
  TravelVideo? _current;
  TravelVideo? _playing;
  bool _loading = true;
  bool _starting = false;
  String? _error;
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    final api = context.read<AppState>().api;
    try {
      final results = await Future.wait([api.videoTemplates(widget.itinerary.id), api.planVideos(widget.itinerary.id)]);
      if (!mounted) return;
      final videos = results[1] as List<TravelVideo>;
      setState(() {
        _templates = results[0] as List<VideoTemplate>;
        _videos = videos;
        _chosen ??= _templates.isEmpty ? null : _templates.first.id;
        _current = videos.where((v) => v.working).firstOrNull ?? videos.firstOrNull;
        _loading = false;
      });
      if (_current?.working ?? false) _follow();
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = '$e';
      });
    }
  }

  Future<void> _make() async {
    final template = _chosen;
    if (template == null || _starting) return;
    setState(() {
      _starting = true;
      _error = null;
      _playing = null;
    });
    try {
      final job = await context.read<AppState>().api.makeVideo(widget.itinerary.id, template);
      if (!mounted) return;
      setState(() {
        _current = job;
        _remember(job);
      });
      _follow();
    } catch (e) {
      if (mounted) setState(() => _error = '$e');
    } finally {
      if (mounted) setState(() => _starting = false);
    }
  }

  void _remember(TravelVideo job) {
    _videos = [job, ..._videos.where((v) => v.id != job.id)];
  }

  /// Asks the server how the video is doing until it is done or has failed.
  void _follow() {
    _timer?.cancel();
    _timer = Timer.periodic(widget.pollEvery, (_) async {
      final job = _current;
      if (job == null || !job.working) {
        _timer?.cancel();
        return;
      }
      try {
        final fresh = await context.read<AppState>().api.videoJob(job.id);
        if (!mounted) return;
        setState(() {
          _current = fresh;
          _remember(fresh);
        });
        if (!fresh.working) _timer?.cancel();
      } catch (_) {
        // a missed check is fine: the next one tries again
      }
    });
  }

  /// A video's link expires after a while, so ask for a fresh one before playing or saving it.
  Future<TravelVideo?> _fresh(TravelVideo video) async {
    try {
      final fresh = await context.read<AppState>().api.videoJob(video.id);
      if (mounted) setState(() => _remember(fresh));
      return fresh.ready ? fresh : null;
    } catch (e) {
      if (mounted) setState(() => _error = '$e');
      return null;
    }
  }

  Future<void> _play(TravelVideo video) async {
    final fresh = await _fresh(video);
    if (fresh != null && mounted) {
      setState(() {
        _current = fresh;
        _playing = fresh;
      });
    }
  }

  Future<void> _download(TravelVideo video) async {
    final fresh = await _fresh(video);
    if (fresh == null) return;
    final ok = await launchUrl(Uri.parse(fresh.downloadUrl), mode: LaunchMode.externalApplication);
    if (!ok && mounted) setState(() => _error = 'Could not open the download. Try again.');
  }

  @override
  Widget build(BuildContext context) {
    final trip = widget.itinerary;
    final current = _current;
    return Scaffold(
      appBar: AppBar(title: const Text('Travel video')),
      body: _loading
          ? const Center(child: CircularProgressIndicator())
          : RefreshIndicator(
              onRefresh: _load,
              child: ListView(
                padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
                children: [
                  Text('${trip.title} · ${trip.cityName}', style: display(20)),
                  const SizedBox(height: 4),
                  const Text(
                    'A short video of your stops with their photos, names and a line from their sources.',
                    style: TextStyle(color: Palette.muted),
                  ),
                  const SizedBox(height: 16),
                  if (_error != null) _Notice(text: _error!, onRetry: _templates.isEmpty ? _load : null),
                  if (current != null && current.status != 'expired')
                    _JobCard(
                      video: current,
                      playing: _playing?.id == current.id,
                      onPlay: () => _play(current),
                      onDownload: () => _download(current),
                    ),
                  if (_templates.isNotEmpty) ...[
                    const SizedBox(height: 8),
                    Text('Choose a style', style: Theme.of(context).textTheme.titleMedium),
                    const SizedBox(height: 8),
                    for (final t in _templates)
                      _TemplateTile(
                        template: t,
                        selected: t.id == _chosen,
                        onTap: (current?.working ?? false) ? null : () => setState(() => _chosen = t.id),
                      ),
                    const SizedBox(height: 12),
                    FilledButton.icon(
                      style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(48)),
                      onPressed: _chosen == null || _starting || (current?.working ?? false) ? null : _make,
                      icon: _starting
                          ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2.2))
                          : const Icon(Icons.movie_creation_outlined),
                      label: Text((current?.working ?? false) ? 'Making a video…' : 'Make video'),
                    ),
                  ],
                  if (_videos.isNotEmpty) ...[
                    const SizedBox(height: 24),
                    Text('Videos of this plan', style: Theme.of(context).textTheme.titleMedium),
                    const SizedBox(height: 4),
                    for (final v in _videos)
                      ListTile(
                        contentPadding: EdgeInsets.zero,
                        leading: Icon(
                          v.ready
                              ? Icons.play_circle_outline
                              : v.working
                                  ? Icons.hourglass_top
                                  : Icons.error_outline,
                          color: v.ready ? Palette.primaryDeep : Palette.muted,
                        ),
                        title: Text(v.templateName),
                        subtitle: Text(v.ready ? v.details : v.stage),
                        trailing: v.ready
                            ? IconButton(
                                tooltip: 'Download',
                                icon: const Icon(Icons.download_outlined),
                                onPressed: () => _download(v),
                              )
                            : null,
                        onTap: v.ready ? () => _play(v) : null,
                      ),
                  ],
                ],
              ),
            ),
    );
  }
}

class _TemplateTile extends StatelessWidget {
  const _TemplateTile({required this.template, required this.selected, required this.onTap});

  final VideoTemplate template;
  final bool selected;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final secs = template.estimatedSeconds;
    return Card(
      elevation: 0,
      margin: const EdgeInsets.only(bottom: 8),
      color: selected ? Palette.sage : Palette.paper,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14),
        side: BorderSide(color: selected ? Palette.primaryDeep : Palette.line),
      ),
      child: InkWell(
        borderRadius: BorderRadius.circular(14),
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Row(
            children: [
              Icon(template.portrait ? Icons.stay_current_portrait : Icons.stay_current_landscape,
                  color: Palette.primaryDeep),
              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(template.name, style: const TextStyle(fontWeight: FontWeight.w700)),
                    const SizedBox(height: 2),
                    Text(template.description, style: const TextStyle(color: Palette.muted, fontSize: 13)),
                    const SizedBox(height: 4),
                    Text(
                      [template.shape, if (secs != null) 'about $secs s'].join(' · '),
                      style: const TextStyle(color: Palette.muted, fontSize: 12),
                    ),
                  ],
                ),
              ),
              Icon(selected ? Icons.radio_button_checked : Icons.radio_button_off,
                  color: selected ? Palette.primaryDeep : Palette.muted),
            ],
          ),
        ),
      ),
    );
  }
}

class _JobCard extends StatelessWidget {
  const _JobCard({required this.video, required this.playing, required this.onPlay, required this.onDownload});

  final TravelVideo video;
  final bool playing;
  final VoidCallback onPlay;
  final VoidCallback onDownload;

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.only(bottom: 16),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: Palette.paper,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Palette.line),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(video.templateName, style: const TextStyle(fontWeight: FontWeight.w700)),
          const SizedBox(height: 6),
          if (video.working) ...[
            LinearProgressIndicator(value: video.status == 'queued' ? null : video.progress),
            const SizedBox(height: 6),
            Text(video.stage, style: const TextStyle(color: Palette.muted)),
            const Text('You can leave this screen; the video keeps being made.',
                style: TextStyle(color: Palette.muted, fontSize: 12)),
          ] else if (video.ready) ...[
            if (playing) _Player(url: video.playUrl),
            const SizedBox(height: 8),
            Text(video.details, style: const TextStyle(color: Palette.muted)),
            const SizedBox(height: 8),
            Wrap(spacing: 8, runSpacing: 8, children: [
              if (!playing)
                FilledButton.icon(onPressed: onPlay, icon: const Icon(Icons.play_arrow), label: const Text('Play')),
              OutlinedButton.icon(
                  onPressed: onDownload, icon: const Icon(Icons.download_outlined), label: const Text('Download')),
            ]),
          ] else
            Text(video.error.isEmpty ? video.stage : video.error,
                style: const TextStyle(color: Palette.terracottaDeep)),
        ],
      ),
    );
  }
}

class _Player extends StatefulWidget {
  const _Player({required this.url});

  final String url;

  @override
  State<_Player> createState() => _PlayerState();
}

class _PlayerState extends State<_Player> {
  late final VideoPlayerController _c = VideoPlayerController.networkUrl(Uri.parse(widget.url));
  bool _failed = false;

  @override
  void initState() {
    super.initState();
    _c.initialize().then((_) {
      if (mounted) {
        setState(() {});
        _c.play();
      }
    }).catchError((Object _) {
      if (mounted) setState(() => _failed = true);
    });
    _c.addListener(_changed);
  }

  void _changed() {
    if (mounted) setState(() {});
  }

  @override
  void dispose() {
    _c.removeListener(_changed);
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (_failed) {
      return const Padding(
        padding: EdgeInsets.symmetric(vertical: 12),
        child: Text('This device cannot play the video here. Use Download to watch it.',
            style: TextStyle(color: Palette.muted)),
      );
    }
    if (!_c.value.isInitialized) {
      return const SizedBox(height: 200, child: Center(child: CircularProgressIndicator()));
    }
    final ratio = _c.value.aspectRatio;
    return ConstrainedBox(
      constraints: const BoxConstraints(maxHeight: 520),
      child: AspectRatio(
        aspectRatio: ratio,
        child: GestureDetector(
          onTap: () => _c.value.isPlaying ? _c.pause() : _c.play(),
          child: Stack(alignment: Alignment.center, children: [
            ClipRRect(borderRadius: BorderRadius.circular(12), child: VideoPlayer(_c)),
            if (!_c.value.isPlaying)
              const CircleAvatar(
                  radius: 28, backgroundColor: Colors.black45, child: Icon(Icons.play_arrow, color: Colors.white)),
            Positioned(
              left: 0,
              right: 0,
              bottom: 0,
              child: VideoProgressIndicator(_c, allowScrubbing: true),
            ),
          ]),
        ),
      ),
    );
  }
}

class _Notice extends StatelessWidget {
  const _Notice({required this.text, this.onRetry});

  final String text;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(color: Palette.sand, borderRadius: BorderRadius.circular(12)),
      child: Row(children: [
        Expanded(child: Text(text, style: const TextStyle(color: Palette.terracottaDeep))),
        if (onRetry != null) TextButton(onPressed: onRetry, child: const Text('Try again')),
      ]),
    );
  }
}
