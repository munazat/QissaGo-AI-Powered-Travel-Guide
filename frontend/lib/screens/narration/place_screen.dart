import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../core/app_state.dart';
import '../../core/heritage_models.dart';
import '../../core/narration_player.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import 'ask_place.dart';
import 'player_screens.dart';

/// Opens a place's chapters. Accepts a trail place id or any QissaGo place id.
Future<void> openPlace(BuildContext context, String placeId) => Navigator.of(context).push(PageRouteBuilder(
      transitionDuration: const Duration(milliseconds: 500),
      pageBuilder: (_, __, ___) => PlaceScreen(placeId: placeId),
      transitionsBuilder: (_, a, __, child) => FadeTransition(opacity: a, child: child),
    ));

/// One historical place: its introduction and its sub-chapters, ready to play.
class PlaceScreen extends StatefulWidget {
  const PlaceScreen({super.key, required this.placeId});

  final String placeId;

  @override
  State<PlaceScreen> createState() => _PlaceScreenState();
}

class _PlaceScreenState extends State<PlaceScreen> {
  PlaceDetail? _place;
  String? _error;
  String? _loadedFor; // the voice the chapter statuses were loaded for

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final voice = context.watch<NarrationPlayer>().voiceId;
    if (_loadedFor != voice || (_place == null && _error == null)) {
      _loadedFor = voice;
      _load();
    }
  }

  Future<void> _load() async {
    final player = context.read<NarrationPlayer>();
    try {
      final place = await context.read<AppState>().api.heritagePlace(widget.placeId, voice: player.voiceId);
      if (mounted) {
        setState(() {
          _place = place;
          _error = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => _error = e.toString());
    }
  }

  Future<void> _play(int start) async {
    final player = context.read<NarrationPlayer>();
    await player.playPlace(_place!, start: start);
    if (mounted) openNowPlaying(context);
  }

  @override
  Widget build(BuildContext context) {
    final place = _place;
    final player = context.watch<NarrationPlayer>();
    final wide = MediaQuery.sizeOf(context).width >= 700;
    final side = wide ? 56.0 : 24.0;
    return Scaffold(
      backgroundColor: Heritage.night,
      bottomNavigationBar: const MiniPlayer(),
      body: _error != null
          ? Theme(data: ThemeData.dark(), child: ErrorRetry(message: _error!, onRetry: _load))
          : place == null
              ? const Center(child: CircularProgressIndicator(color: Heritage.gold))
              : CustomScrollView(
                  slivers: [
                    SliverAppBar(
                      expandedHeight: wide ? 520 : 420,
                      pinned: true,
                      backgroundColor: Heritage.night,
                      foregroundColor: Heritage.ivory,
                      flexibleSpace: FlexibleSpaceBar(
                        background: Stack(
                          fit: StackFit.expand,
                          children: [
                            Hero(
                              tag: 'heritage-${widget.placeId}',
                              child: NetImage(path: place.summary.image, label: place.summary.title),
                            ),
                            DecoratedBox(decoration: BoxDecoration(gradient: Heritage.shade(top: 0.1, bottom: 1))),
                            Padding(
                              padding: EdgeInsets.fromLTRB(side, 0, side, 24),
                              child: Column(
                                mainAxisAlignment: MainAxisAlignment.end,
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    [if (place.trailTitle.isNotEmpty) place.trailTitle, place.summary.location]
                                        .join('  ·  ')
                                        .toUpperCase(),
                                    style: const TextStyle(
                                        color: Heritage.gold,
                                        letterSpacing: 2,
                                        fontSize: 11,
                                        fontWeight: FontWeight.w800),
                                  ),
                                  const SizedBox(height: 8),
                                  Text(place.summary.title, style: display(wide ? 76 : 50, color: Heritage.ivory)),
                                ],
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                    SliverToBoxAdapter(
                      child: Center(
                        child: ConstrainedBox(
                          constraints: const BoxConstraints(maxWidth: 860),
                          child: Padding(
                            padding: EdgeInsets.fromLTRB(side, 20, side, 8),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                if (place.summary.intro.isNotEmpty)
                                  Text(place.summary.intro,
                                      style: const TextStyle(color: Heritage.parchment, fontSize: 18, height: 1.6)),
                                if (place.summary.imageCredit.isNotEmpty)
                                  Padding(
                                    padding: const EdgeInsets.only(top: 10),
                                    child: Text('Photograph: ${place.summary.imageCredit}',
                                        style: const TextStyle(color: Heritage.sandstone, fontSize: 11)),
                                  ),
                                const SizedBox(height: 22),
                                Wrap(
                                  spacing: 12,
                                  runSpacing: 12,
                                  crossAxisAlignment: WrapCrossAlignment.center,
                                  children: [
                                    FilledButton.icon(
                                      style: FilledButton.styleFrom(
                                          backgroundColor: Heritage.gold, foregroundColor: Heritage.night),
                                      onPressed: place.chapters.isEmpty ? null : () => _play(0),
                                      icon: const Icon(Icons.play_arrow),
                                      label: const Text('Play from the beginning'),
                                    ),
                                    const NarratorButton(),
                                    OutlinedButton.icon(
                                      style: OutlinedButton.styleFrom(
                                          foregroundColor: Heritage.ivory,
                                          side: const BorderSide(color: Heritage.sandstone)),
                                      onPressed: () => askAboutPlace(context, widget.placeId, place.summary.title),
                                      icon: const Icon(Icons.question_answer_outlined),
                                      label: const Text('Ask a question'),
                                    ),
                                  ],
                                ),
                                const SizedBox(height: 30),
                                const Text('CHAPTERS',
                                    style: TextStyle(
                                        color: Heritage.bronze,
                                        letterSpacing: 2,
                                        fontSize: 11,
                                        fontWeight: FontWeight.w800)),
                                const SizedBox(height: 6),
                                for (var i = 0; i < place.chapters.length; i++)
                                  _ChapterRow(
                                    number: i + 1,
                                    chapter: place.chapters[i],
                                    voiceName: player.voice?.name ?? 'this narrator',
                                    nowPlaying: player.place?.id == place.id && player.index == i,
                                    onTap: () => _play(i),
                                  ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    ),
                    const SliverToBoxAdapter(child: SizedBox(height: 40)),
                  ],
                ),
    );
  }
}

class _ChapterRow extends StatelessWidget {
  const _ChapterRow({
    required this.number,
    required this.chapter,
    required this.voiceName,
    required this.nowPlaying,
    required this.onTap,
  });

  final int number;
  final ChapterSummary chapter;
  final String voiceName;
  final bool nowPlaying;
  final VoidCallback onTap;

  String get _status {
    final a = chapter.audio;
    if (!chapter.hasScript) return 'No script yet';
    if (a.isReady) return clock(Duration(milliseconds: a.durationMs));
    if (a.status == 'generating') return 'Being recorded in $voiceName\'s voice';
    if (a.isQueued) return 'Requested in $voiceName\'s voice';
    return 'Not recorded in $voiceName\'s voice yet';
  }

  @override
  Widget build(BuildContext context) {
    final color = nowPlaying ? Heritage.gold : Heritage.ivory;
    return InkWell(
      onTap: chapter.hasScript ? onTap : null,
      child: Container(
        padding: const EdgeInsets.symmetric(vertical: 16),
        decoration: const BoxDecoration(border: Border(bottom: BorderSide(color: Heritage.umber))),
        child: Row(
          children: [
            SizedBox(
              width: 44,
              child: Text(number.toString().padLeft(2, '0'),
                  style: display(26, color: nowPlaying ? Heritage.gold : Heritage.bronze)),
            ),
            if (chapter.image.isNotEmpty) ...[
              SizedBox(width: 64, height: 48, child: NetImage(path: chapter.image, label: chapter.title, radius: 10)),
              const SizedBox(width: 14),
            ],
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(chapter.title, style: TextStyle(color: color, fontSize: 18, fontWeight: FontWeight.w600)),
                  const SizedBox(height: 3),
                  Text(nowPlaying ? 'Playing now' : _status,
                      style: TextStyle(color: nowPlaying ? Heritage.gold : Heritage.sandstone, fontSize: 13)),
                ],
              ),
            ),
            Icon(
              nowPlaying ? Icons.graphic_eq : (chapter.audio.isReady ? Icons.play_circle_outline : Icons.schedule),
              color: nowPlaying || chapter.audio.isReady ? Heritage.gold : Heritage.sandstone,
            ),
          ],
        ),
      ),
    );
  }
}
