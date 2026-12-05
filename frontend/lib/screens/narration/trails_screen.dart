import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../core/app_state.dart';
import '../../core/heritage_models.dart';
import '../../core/narration_player.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/media.dart';
import '../shell.dart';
import 'place_screen.dart';
import 'player_screens.dart';

/// Narration tab: the historical trails, then every other narrated place by city.
class TrailsScreen extends StatefulWidget {
  const TrailsScreen({super.key});

  @override
  State<TrailsScreen> createState() => _TrailsScreenState();
}

class _TrailsScreenState extends State<TrailsScreen> {
  List<Trail>? _trails;
  List<PlaceSummary> _places = const [];
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final api = context.read<AppState>().api;
    final player = context.read<NarrationPlayer>();
    setState(() => _error = null);
    try {
      final trails = await api.trails();
      final places = await api.narratedPlaces();
      player.loadVoices().ignore();
      if (mounted) {
        setState(() {
          _trails = trails;
          _places = places;
        });
      }
    } catch (e) {
      if (mounted) setState(() => _error = e.toString());
    }
  }

  @override
  Widget build(BuildContext context) {
    final trails = _trails;
    final wide = MediaQuery.sizeOf(context).width >= wideBreakpoint;
    return Scaffold(
      backgroundColor: Heritage.night,
      bottomNavigationBar: const MiniPlayer(),
      body: _error != null
          ? Theme(
              data: ThemeData.dark(),
              child: ErrorRetry(message: _error!, onRetry: _load),
            )
          : trails == null
              ? const Center(child: CircularProgressIndicator(color: Heritage.gold))
              : CustomScrollView(
                  slivers: [
                    SliverToBoxAdapter(child: _Hero(trails: trails, wide: wide)),
                    for (var i = 0; i < trails.length; i++)
                      SliverToBoxAdapter(
                          child: Appear(index: i, child: _TrailSection(trail: trails[i], number: i + 1))),
                    if (_places.isNotEmpty) SliverToBoxAdapter(child: _AllPlaces(places: _places)),
                    const SliverToBoxAdapter(child: SizedBox(height: 40)),
                  ],
                ),
    );
  }
}

class _Hero extends StatelessWidget {
  const _Hero({required this.trails, required this.wide});

  final List<Trail> trails;
  final bool wide;

  @override
  Widget build(BuildContext context) {
    final image = trails.expand((t) => t.places).map((p) => p.image).firstWhere((i) => i.isNotEmpty, orElse: () => '');
    final chapters = trails.expand((t) => t.places).fold<int>(0, (n, p) => n + p.chapterCount);
    // At least this tall, and taller when the text needs it (large text sizes, narrow phones).
    return ConstrainedBox(
      constraints: BoxConstraints(minHeight: wide ? 520 : 440),
      child: Stack(
        children: [
          Positioned.fill(child: NetImage(path: image, label: 'QissaGo')),
          Positioned.fill(
            child: DecoratedBox(decoration: BoxDecoration(gradient: Heritage.shade(top: 0.2, bottom: 1))),
          ),
          const SafeArea(child: Align(alignment: Alignment.topRight, child: ProfileAvatar(light: true))),
          SafeArea(
            child: Padding(
              padding: EdgeInsets.fromLTRB(wide ? 56 : 24, wide ? 200 : 150, 24, 28),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text('QISSAGO NARRATION',
                      style:
                          TextStyle(color: Heritage.gold, letterSpacing: 3, fontSize: 12, fontWeight: FontWeight.w800)),
                  const SizedBox(height: 10),
                  Text('Stories in stone', style: display(wide ? 84 : 54, color: Heritage.ivory)),
                  const SizedBox(height: 10),
                  ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 560),
                    child: Text(
                      '${trails.length} trails, ${trails.expand((t) => t.places).length} places and $chapters '
                      'short chapters, each told only from its historical sources.',
                      style: const TextStyle(color: Heritage.parchment, fontSize: 16, height: 1.45),
                    ),
                  ),
                  const SizedBox(height: 18),
                  const NarratorButton(),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _TrailSection extends StatelessWidget {
  const _TrailSection({required this.trail, required this.number});

  final Trail trail;
  final int number;

  @override
  Widget build(BuildContext context) {
    final wide = MediaQuery.sizeOf(context).width >= wideBreakpoint;
    return Padding(
      padding: EdgeInsets.fromLTRB(wide ? 56 : 24, 40, 0, 0),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('TRAIL ${number.toString().padLeft(2, '0')}  ·  ${trail.region.toUpperCase()}',
              style:
                  const TextStyle(color: Heritage.bronze, letterSpacing: 2, fontSize: 11, fontWeight: FontWeight.w800)),
          const SizedBox(height: 6),
          Text(trail.title, style: display(wide ? 44 : 34, color: Heritage.ivory)),
          Padding(
            padding: const EdgeInsets.only(top: 6, right: 24),
            child: Text(trail.tagline, style: const TextStyle(color: Heritage.parchment, fontSize: 15)),
          ),
          const SizedBox(height: 18),
          SizedBox(
            height: wide ? 380 : 330,
            child: ListView.separated(
              scrollDirection: Axis.horizontal,
              padding: const EdgeInsets.only(right: 24),
              itemCount: trail.places.length,
              separatorBuilder: (_, __) => const SizedBox(width: 14),
              itemBuilder: (_, i) => _PlaceCard(place: trail.places[i], width: wide ? 300 : 240),
            ),
          ),
        ],
      ),
    );
  }
}

class _PlaceCard extends StatelessWidget {
  const _PlaceCard({required this.place, required this.width});

  final PlaceSummary place;
  final double width;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: width,
      child: Semantics(
        button: true,
        label: '${place.title}, ${place.chapterCount} chapters',
        child: InkWell(
          borderRadius: BorderRadius.circular(22),
          onTap: () => openPlace(context, place.id),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(22),
            child: Stack(
              fit: StackFit.expand,
              children: [
                Hero(tag: 'heritage-${place.id}', child: NetImage(path: place.image, label: place.title)),
                DecoratedBox(decoration: BoxDecoration(gradient: Heritage.shade(top: 0, bottom: 0.95))),
                Padding(
                  padding: const EdgeInsets.all(18),
                  child: Column(
                    mainAxisAlignment: MainAxisAlignment.end,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(place.location.toUpperCase(),
                          style: const TextStyle(
                              color: Heritage.gold, fontSize: 10, letterSpacing: 1.6, fontWeight: FontWeight.w800)),
                      const SizedBox(height: 4),
                      Text(place.title, style: display(28, color: Heritage.ivory)),
                      const SizedBox(height: 6),
                      Text('${place.chapterCount} chapters',
                          style: const TextStyle(color: Heritage.parchment, fontSize: 13)),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _AllPlaces extends StatelessWidget {
  const _AllPlaces({required this.places});

  final List<PlaceSummary> places;

  @override
  Widget build(BuildContext context) {
    final wide = MediaQuery.sizeOf(context).width >= wideBreakpoint;
    final byCity = <String, List<PlaceSummary>>{};
    for (final p in places) {
      byCity.putIfAbsent(p.location, () => []).add(p);
    }
    return Padding(
      padding: EdgeInsets.fromLTRB(wide ? 56 : 24, 48, wide ? 56 : 24, 0),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text('EVERY PLACE',
              style: TextStyle(color: Heritage.bronze, letterSpacing: 2, fontSize: 11, fontWeight: FontWeight.w800)),
          const SizedBox(height: 6),
          Text('More stories across Pakistan', style: display(wide ? 40 : 30, color: Heritage.ivory)),
          const Padding(
            padding: EdgeInsets.only(top: 6, bottom: 10),
            child: Text('Shorter stories for the other places in QissaGo, told from their stored descriptions.',
                style: TextStyle(color: Heritage.parchment)),
          ),
          Theme(
            data: Theme.of(context).copyWith(dividerColor: Colors.transparent),
            child: Column(
              children: [
                for (final entry in byCity.entries)
                  ExpansionTile(
                    tilePadding: EdgeInsets.zero,
                    iconColor: Heritage.gold,
                    collapsedIconColor: Heritage.sandstone,
                    title: Text(entry.key, style: display(24, color: Heritage.ivory)),
                    subtitle: Text('${entry.value.length} places', style: const TextStyle(color: Heritage.sandstone)),
                    children: [
                      for (final p in entry.value)
                        ListTile(
                          contentPadding: EdgeInsets.zero,
                          leading: SizedBox(
                              width: 52, height: 52, child: NetImage(path: p.image, label: p.title, radius: 12)),
                          title:
                              Text(p.title, style: const TextStyle(color: Heritage.ivory, fontWeight: FontWeight.w600)),
                          trailing: const Icon(Icons.headphones_outlined, color: Heritage.gold),
                          onTap: () => openPlace(context, p.id),
                        ),
                    ],
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
