import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../core/heritage_models.dart';
import '../../core/narration_player.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../plan_detail_screen.dart' show openLink;
import 'voice_picker.dart';

String clock(Duration d) {
  final s = d.inSeconds;
  return '${s ~/ 60}:${(s % 60).toString().padLeft(2, '0')}';
}

/// The current narrator, tappable to change it.
class NarratorButton extends StatelessWidget {
  const NarratorButton({super.key});

  @override
  Widget build(BuildContext context) {
    final voice = context.watch<NarrationPlayer>().voice;
    // Small phones: just the narrator's name, so it fits beside other buttons.
    final narrow = MediaQuery.sizeOf(context).width < 380;
    final name = voice?.name ?? 'Narrator';
    return OutlinedButton.icon(
      style: OutlinedButton.styleFrom(
        foregroundColor: Heritage.ivory,
        side: const BorderSide(color: Heritage.bronze),
        minimumSize: const Size(0, 40),
        padding: EdgeInsets.symmetric(horizontal: narrow ? 10 : 14),
      ),
      onPressed: () => showVoicePicker(context),
      icon: const Icon(Icons.record_voice_over_outlined, size: 18, color: Heritage.gold),
      label: Text(narrow || voice == null ? name : 'Narrator: $name'),
    );
  }
}

/// Small player kept at the bottom of the narration screens while something is playing.
class MiniPlayer extends StatelessWidget {
  const MiniPlayer({super.key});

  @override
  Widget build(BuildContext context) {
    final player = context.watch<NarrationPlayer>();
    if (!player.active) return const SizedBox.shrink();
    final place = player.place!;
    return Material(
      color: Heritage.umber,
      child: InkWell(
        onTap: () => openNowPlaying(context),
        child: SafeArea(
          top: false,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              LinearProgressIndicator(
                value: player.progress,
                minHeight: 2,
                color: Heritage.gold,
                backgroundColor: Heritage.night,
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(12, 8, 4, 8),
                child: Row(
                  children: [
                    SizedBox(
                      width: 44,
                      height: 44,
                      child: NetImage(path: place.summary.image, label: place.summary.title, radius: 10),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(player.current?.title ?? '',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(color: Heritage.ivory, fontWeight: FontWeight.w700)),
                          Text(
                            player.problem != null ? 'Not available in this voice' : place.summary.title,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(color: Heritage.sandstone, fontSize: 12),
                          ),
                        ],
                      ),
                    ),
                    if (player.loading)
                      const Padding(
                        padding: EdgeInsets.all(12),
                        child: SizedBox(
                            width: 20,
                            height: 20,
                            child: CircularProgressIndicator(strokeWidth: 2, color: Heritage.gold)),
                      )
                    else
                      IconButton(
                        tooltip: player.playing ? 'Pause' : 'Play',
                        color: Heritage.gold,
                        onPressed: player.chapter?.audio.isReady == true ? player.togglePlay : null,
                        icon: Icon(player.playing ? Icons.pause : Icons.play_arrow),
                      ),
                    IconButton(
                      tooltip: 'Next chapter',
                      color: Heritage.parchment,
                      onPressed: player.hasNext ? player.next : null,
                      icon: const Icon(Icons.skip_next),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

// Full screen, above the tab bar, like a music player; closing it returns to the same tab.
void openNowPlaying(BuildContext context) => Navigator.of(context, rootNavigator: true).push(PageRouteBuilder(
      transitionDuration: const Duration(milliseconds: 420),
      pageBuilder: (_, __, ___) => const NowPlayingScreen(),
      transitionsBuilder: (_, a, __, child) => SlideTransition(
        position: Tween(begin: const Offset(0, 1), end: Offset.zero)
            .animate(CurvedAnimation(parent: a, curve: Curves.easeOutCubic)),
        child: child,
      ),
    ));

/// Full player: the chapter's words as they are spoken, controls, narrator and sources.
class NowPlayingScreen extends StatelessWidget {
  const NowPlayingScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final player = context.watch<NarrationPlayer>();
    final place = player.place;
    if (place == null) {
      return const Scaffold(backgroundColor: Heritage.night, body: SizedBox.shrink());
    }
    final chapter = player.chapter;
    final wide = MediaQuery.sizeOf(context).width >= 900;
    final controls = _Controls(player: player);
    final words = _Script(player: player, chapter: chapter);
    return Scaffold(
      backgroundColor: Heritage.night,
      appBar: AppBar(
        backgroundColor: Heritage.night,
        foregroundColor: Heritage.ivory,
        leading: IconButton(
          tooltip: 'Close player',
          icon: const Icon(Icons.keyboard_arrow_down, size: 30),
          onPressed: () => Navigator.of(context).pop(),
        ),
        actions: [
          IconButton(
            tooltip: 'All chapters',
            icon: const Icon(Icons.format_list_numbered),
            onPressed: () => _showChapters(context, player),
          ),
          const Padding(padding: EdgeInsets.only(right: 12), child: NarratorButton()),
        ],
      ),
      body: Stack(
        fit: StackFit.expand,
        children: [
          // The playing chapter's own photo (its place's when it has none).
          AnimatedSwitcher(
            duration: const Duration(milliseconds: 600),
            child: Opacity(
              key: ValueKey(chapter?.image ?? place.summary.image),
              opacity: 0.45,
              child: NetImage(
                path: (chapter?.image.isNotEmpty ?? false) ? chapter!.image : place.summary.image,
                label: place.summary.title,
              ),
            ),
          ),
          DecoratedBox(decoration: BoxDecoration(gradient: Heritage.shade(top: 0.55, bottom: 1))),
          SafeArea(
            child: Center(
              child: ConstrainedBox(
                constraints: BoxConstraints(maxWidth: wide ? 1100 : 720),
                child: wide
                    ? Row(
                        crossAxisAlignment: CrossAxisAlignment.end,
                        children: [
                          Expanded(child: Padding(padding: const EdgeInsets.all(32), child: controls)),
                          Expanded(child: words),
                        ],
                      )
                    // Phones: one scrolling page - the controls, then the story and its sources below.
                    : ListView(
                        children: [
                          controls,
                          const Padding(
                            padding: EdgeInsets.fromLTRB(24, 8, 24, 10),
                            child: Text('THE STORY',
                                style: TextStyle(
                                    color: Heritage.bronze,
                                    fontSize: 11,
                                    letterSpacing: 1.6,
                                    fontWeight: FontWeight.w800)),
                          ),
                          _Script(player: player, chapter: chapter, inline: true),
                        ],
                      ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  void _showChapters(BuildContext context, NarrationPlayer player) {
    showModalBottomSheet(
      context: context,
      backgroundColor: Heritage.night,
      showDragHandle: true,
      builder: (_) => ListView(
        shrinkWrap: true,
        padding: const EdgeInsets.only(bottom: 24),
        children: [
          for (var i = 0; i < player.place!.chapters.length; i++)
            ListTile(
              leading: Text('${i + 1}'.padLeft(2, '0'),
                  style: display(20, color: i == player.index ? Heritage.gold : Heritage.bronze)),
              title: Text(player.place!.chapters[i].title,
                  style: TextStyle(color: i == player.index ? Heritage.gold : Heritage.ivory)),
              onTap: () {
                Navigator.of(context).pop();
                player.playChapterAt(i);
              },
            ),
        ],
      ),
    );
  }
}

class _Controls extends StatelessWidget {
  const _Controls({required this.player});

  final NarrationPlayer player;

  @override
  Widget build(BuildContext context) {
    final place = player.place!;
    final ready = player.chapter?.audio.isReady == true;
    return Padding(
      padding: const EdgeInsets.fromLTRB(24, 8, 24, 20),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '${place.trailTitle.isEmpty ? place.summary.location : place.trailTitle}  ·  '
                    'Chapter ${player.index + 1} of ${place.chapters.length}'
                .toUpperCase(),
            style: const TextStyle(
                color: Heritage.sandstone, fontSize: 11, letterSpacing: 1.6, fontWeight: FontWeight.w700),
          ),
          const SizedBox(height: 6),
          Text(place.summary.title, style: const TextStyle(color: Heritage.parchment, fontSize: 15)),
          const SizedBox(height: 2),
          Text(player.current?.title ?? '', style: display(34, color: Heritage.ivory)),
          const SizedBox(height: 14),
          if (player.problem != null) _Problem(player: player),
          SliderTheme(
            data: SliderTheme.of(context).copyWith(
              trackHeight: 2.5,
              activeTrackColor: Heritage.gold,
              inactiveTrackColor: Heritage.umber,
              thumbColor: Heritage.gold,
              overlayColor: Heritage.gold.withValues(alpha: 0.15),
              thumbShape: const RoundSliderThumbShape(enabledThumbRadius: 6),
            ),
            child: Slider(value: player.progress, onChanged: ready ? player.seekTo : null),
          ),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 8),
            child: Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Text(clock(player.position), style: const TextStyle(color: Heritage.sandstone, fontSize: 12)),
                Text(clock(player.duration), style: const TextStyle(color: Heritage.sandstone, fontSize: 12)),
              ],
            ),
          ),
          const SizedBox(height: 8),
          // Scales down a little on the smallest phones instead of overflowing.
          FittedBox(
            fit: BoxFit.scaleDown,
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                IconButton(
                  tooltip: 'Previous chapter',
                  iconSize: 32,
                  color: Heritage.parchment,
                  onPressed: player.active ? player.previous : null,
                  icon: const Icon(Icons.skip_previous),
                ),
                IconButton(
                  tooltip: 'Replay this chapter',
                  iconSize: 28,
                  color: Heritage.parchment,
                  onPressed: ready ? player.replay : null,
                  icon: const Icon(Icons.replay),
                ),
                const SizedBox(width: 8),
                SizedBox(
                  width: 76,
                  height: 76,
                  child: player.loading
                      ? const Padding(
                          padding: EdgeInsets.all(22),
                          child: CircularProgressIndicator(color: Heritage.gold, strokeWidth: 2.5))
                      : IconButton.filled(
                          tooltip: player.playing ? 'Pause' : 'Play',
                          style: IconButton.styleFrom(
                            backgroundColor: Heritage.gold,
                            foregroundColor: Heritage.night,
                            disabledBackgroundColor: Heritage.umber,
                          ),
                          iconSize: 40,
                          onPressed: ready ? player.togglePlay : null,
                          icon: Icon(player.playing ? Icons.pause : Icons.play_arrow),
                        ),
                ),
                const SizedBox(width: 8),
                const SizedBox(width: 48),
                IconButton(
                  tooltip: 'Next chapter',
                  iconSize: 32,
                  color: Heritage.parchment,
                  onPressed: player.hasNext ? player.next : null,
                  icon: const Icon(Icons.skip_next),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _Problem extends StatelessWidget {
  const _Problem({required this.player});

  final NarrationPlayer player;

  @override
  Widget build(BuildContext context) {
    final status = player.chapter?.audio.status ?? '';
    final canRequest = player.chapter?.hasScript == true && (status == 'not_generated' || status == 'failed');
    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(color: Heritage.umber, borderRadius: BorderRadius.circular(14)),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(player.problem!, style: const TextStyle(color: Heritage.parchment, height: 1.4)),
          if (canRequest)
            TextButton(
              style: TextButton.styleFrom(foregroundColor: Heritage.gold, padding: EdgeInsets.zero),
              onPressed: player.requestCurrentAudio,
              child: const Text('Ask for this recording'),
            ),
        ],
      ),
    );
  }
}

class _Script extends StatelessWidget {
  const _Script({required this.player, required this.chapter, this.inline = false});

  final NarrationPlayer player;
  final ChapterDetail? chapter;

  /// Inside the phone page's own scroll view, instead of scrolling on its own.
  final bool inline;

  @override
  Widget build(BuildContext context) {
    final c = chapter;
    if (c == null) return const SizedBox.shrink();
    final lines = _lines(c);
    if (inline) {
      return Padding(
        padding: const EdgeInsets.fromLTRB(24, 0, 24, 32),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: lines),
      );
    }
    return ShaderMask(
      shaderCallback: (r) => const LinearGradient(
        begin: Alignment.topCenter,
        end: Alignment.bottomCenter,
        colors: [Colors.transparent, Colors.white, Colors.white, Colors.transparent],
        stops: [0, 0.08, 0.9, 1],
      ).createShader(r),
      blendMode: BlendMode.dstIn,
      child: ListView(padding: const EdgeInsets.fromLTRB(24, 80, 24, 24), children: lines),
    );
  }

  List<Widget> _lines(ChapterDetail c) {
    final now = player.sentenceIndex;
    return [
      for (var i = 0; i < c.sentences.length; i++)
        AnimatedDefaultTextStyle(
          duration: const Duration(milliseconds: 300),
          style: TextStyle(
            fontSize: 20,
            height: 1.55,
            fontStyle: c.sentences[i].role == 'fact' ? FontStyle.normal : FontStyle.italic,
            color: i == now && player.chapter?.audio.isReady == true
                ? Heritage.gold
                : (now >= 0 && i < now ? Heritage.sandstone : Heritage.ivory),
          ),
          child: Padding(padding: const EdgeInsets.only(bottom: 14), child: Text(c.sentences[i].text)),
        ),
      if (c.references.isNotEmpty) ...[
        const SizedBox(height: 12),
        const Text('SOURCES',
            style: TextStyle(color: Heritage.sandstone, fontSize: 11, letterSpacing: 1.6, fontWeight: FontWeight.w700)),
        const SizedBox(height: 6),
        for (final r in c.references)
          InkWell(
            onTap: r.url.isEmpty ? null : () => openLink(r.url),
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 4),
              child: Text(
                [r.title, if (r.url.isNotEmpty) 'Wikipedia', if (r.licence.isNotEmpty) r.licence].join(' · '),
                style: const TextStyle(color: Heritage.parchment, decoration: TextDecoration.underline, fontSize: 13),
              ),
            ),
          ),
        Padding(
          padding: const EdgeInsets.only(top: 8),
          child: Text(
            'Script v${c.scriptVersion}, retold by ${c.generatedBy} from these sources only.',
            style: const TextStyle(color: Heritage.sandstone, fontSize: 12),
          ),
        ),
      ],
    ];
  }
}
