import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../core/config.dart';
import '../../core/heritage_models.dart';
import '../../core/narration_player.dart';
import '../../theme.dart';

/// Opens the narrator picker. Choosing a voice keeps the current chapter and sentence.
Future<void> showVoicePicker(BuildContext context) => showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Heritage.night,
      showDragHandle: true,
      builder: (_) => const VoicePicker(),
    );

class VoicePicker extends StatefulWidget {
  const VoicePicker({super.key});

  @override
  State<VoicePicker> createState() => _VoicePickerState();
}

class _VoicePickerState extends State<VoicePicker> with SingleTickerProviderStateMixin {
  late final TabController _tabs = TabController(length: 2, vsync: this);
  final AudioEngine _preview = createAudioEngine();
  StreamSubscription? _done;
  String? _previewing;
  String? _error;

  @override
  void initState() {
    super.initState();
    _done = _preview.completions.listen((_) {
      if (mounted) setState(() => _previewing = null);
    });
    final player = context.read<NarrationPlayer>();
    player.loadVoices(force: true).then((v) {
      final current = player.voice;
      if (mounted && current?.gender == 'male') _tabs.index = 1;
    }).catchError((e) {
      if (mounted) setState(() => _error = e.toString());
    });
  }

  @override
  void dispose() {
    _done?.cancel();
    _preview.dispose();
    _tabs.dispose();
    super.dispose();
  }

  Future<void> _togglePreview(NarratorVoice v) async {
    if (_previewing == v.id) {
      await _preview.stop();
      setState(() => _previewing = null);
      return;
    }
    final player = context.read<NarrationPlayer>();
    if (player.playing) await player.togglePlay(); // one voice at a time
    setState(() => _previewing = v.id);
    await _preview.load(AppConfig.media(v.preview.url));
    await _preview.play();
  }

  Future<void> _choose(NarratorVoice v) async {
    await _preview.stop();
    if (!mounted) return;
    final player = context.read<NarrationPlayer>();
    Navigator.of(context).pop();
    await player.setVoice(v.id);
  }

  @override
  Widget build(BuildContext context) {
    final player = context.watch<NarrationPlayer>();
    final voices = player.voices;
    return SafeArea(
      child: SizedBox(
        height: MediaQuery.sizeOf(context).height * 0.82,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 0, 24, 4),
              child: Text('Choose your narrator', style: display(30, color: Heritage.ivory)),
            ),
            const Padding(
              padding: EdgeInsets.fromLTRB(24, 0, 24, 8),
              child: Text(
                'Every story is read by the same script; only the voice changes. Listen first, then choose.',
                style: TextStyle(color: Heritage.parchment, height: 1.4),
              ),
            ),
            TabBar(
              controller: _tabs,
              labelColor: Heritage.gold,
              unselectedLabelColor: Heritage.sandstone,
              indicatorColor: Heritage.gold,
              dividerColor: Heritage.umber,
              tabs: const [Tab(text: 'Female voices'), Tab(text: 'Male voices')],
            ),
            Expanded(
              child: _error != null
                  ? Center(child: Text(_error!, style: const TextStyle(color: Heritage.parchment)))
                  : voices == null
                      ? const Center(child: CircularProgressIndicator(color: Heritage.gold))
                      : TabBarView(
                          controller: _tabs,
                          children: [
                            for (final gender in ['female', 'male'])
                              ListView(
                                padding: const EdgeInsets.fromLTRB(16, 12, 16, 24),
                                children: [
                                  for (final v in voices.voices.where((v) => v.gender == gender))
                                    _VoiceCard(
                                      voice: v,
                                      selected: v.id == player.voice?.id,
                                      previewing: _previewing == v.id,
                                      onPreview: v.preview.isReady ? () => _togglePreview(v) : null,
                                      onChoose: v.available ? () => _choose(v) : null,
                                    ),
                                ],
                              ),
                          ],
                        ),
            ),
          ],
        ),
      ),
    );
  }
}

class _VoiceCard extends StatelessWidget {
  const _VoiceCard({
    required this.voice,
    required this.selected,
    required this.previewing,
    required this.onPreview,
    required this.onChoose,
  });

  final NarratorVoice voice;
  final bool selected;
  final bool previewing;
  final VoidCallback? onPreview;
  final VoidCallback? onChoose;

  @override
  Widget build(BuildContext context) {
    return AnimatedContainer(
      duration: const Duration(milliseconds: 250),
      margin: const EdgeInsets.only(bottom: 12),
      decoration: BoxDecoration(
        color: Heritage.umber,
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: selected ? Heritage.gold : Colors.transparent, width: 1.4),
      ),
      child: InkWell(
        borderRadius: BorderRadius.circular(20),
        onTap: onChoose,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(18, 14, 10, 14),
          child: Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Wrap(
                      spacing: 10,
                      runSpacing: 4,
                      crossAxisAlignment: WrapCrossAlignment.center,
                      children: [
                        Text(voice.name, style: display(24, color: Heritage.ivory)),
                        if (selected)
                          const _Tag('Your narrator', color: Heritage.gold)
                        else if (!voice.available)
                          const _Tag('Not available yet', color: Heritage.sandstone),
                      ],
                    ),
                    const SizedBox(height: 4),
                    Text(voice.style, style: const TextStyle(color: Heritage.parchment, fontWeight: FontWeight.w600)),
                    const SizedBox(height: 6),
                    Text(
                      [voice.accent, ...voice.characteristics, if (voice.grade.isNotEmpty) 'grade ${voice.grade}']
                          .join('  ·  '),
                      style: const TextStyle(color: Heritage.sandstone, fontSize: 12),
                    ),
                    if (!voice.reviewed)
                      const Padding(
                        padding: EdgeInsets.only(top: 4),
                        child: Text('Description not yet confirmed by listening',
                            style: TextStyle(color: Heritage.sandstone, fontSize: 11, fontStyle: FontStyle.italic)),
                      ),
                  ],
                ),
              ),
              IconButton(
                tooltip: previewing ? 'Stop preview of ${voice.name}' : 'Preview ${voice.name}',
                onPressed: onPreview,
                iconSize: 34,
                color: Heritage.gold,
                disabledColor: Heritage.bronze,
                icon: Icon(previewing ? Icons.stop_circle_outlined : Icons.play_circle_outline),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _Tag extends StatelessWidget {
  const _Tag(this.text, {required this.color});

  final String text;
  final Color color;

  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
        decoration: BoxDecoration(border: Border.all(color: color), borderRadius: BorderRadius.circular(20)),
        child: Text(text, style: TextStyle(color: color, fontSize: 11, fontWeight: FontWeight.w700)),
      );
}
