import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import '../core/format.dart';
import '../core/models.dart';
import '../theme.dart';
import 'common.dart';

const tierLabels = {'budget': 'Budget', 'mid': 'Mid-range', 'luxury': 'Luxury'};

/// Hotels or food places with distance and an estimated price.
class NearbyList extends StatelessWidget {
  const NearbyList({super.key, required this.title, required this.places});

  final String title;
  final List<NearbyPlace> places;

  @override
  Widget build(BuildContext context) {
    if (places.isEmpty) return const SizedBox.shrink();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        SectionTitle(title),
        for (final p in places)
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
            child: NearbyTile(place: p),
          ),
      ],
    );
  }
}

class NearbyTile extends StatelessWidget {
  const NearbyTile({super.key, required this.place});

  final NearbyPlace place;

  @override
  Widget build(BuildContext context) {
    final p = place;
    return Material(
      color: Palette.paper,
      borderRadius: BorderRadius.circular(20),
      child: InkWell(
        borderRadius: BorderRadius.circular(20),
        onTap: p.mapUrl.isEmpty ? null : () => launchUrl(Uri.parse(p.mapUrl), mode: LaunchMode.externalApplication),
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Row(
            children: [
              Container(
                width: 40,
                height: 40,
                decoration: const BoxDecoration(color: Palette.sage, shape: BoxShape.circle),
                child:
                    Icon(p.isHotel ? Icons.hotel_outlined : Icons.restaurant_outlined, size: 20, color: Palette.slate),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(p.name,
                        style: const TextStyle(fontWeight: FontWeight.w800),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis),
                    const SizedBox(height: 4),
                    Wrap(
                      spacing: 6,
                      runSpacing: 4,
                      children: [
                        Pill('${p.km.toStringAsFixed(1)} km', icon: Icons.near_me_outlined),
                        if (p.isHotel) Pill(tierLabels[p.tier] ?? titleCase(p.tier)),
                      ],
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 8),
              Column(
                crossAxisAlignment: CrossAxisAlignment.end,
                children: [
                  Text(rupees(p.price), style: const TextStyle(fontWeight: FontWeight.w800)),
                  Text(p.isHotel ? '/ night · est.' : '/ meal · est.',
                      style: const TextStyle(color: Palette.muted, fontSize: 12, fontWeight: FontWeight.w600)),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
