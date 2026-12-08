import 'package:flutter/material.dart';

import '../core/format.dart';
import '../core/models.dart';
import '../theme.dart';

class CostPart {
  final String label;
  final int amount;
  final Color color;

  const CostPart(this.label, this.amount, this.color);
}

String hotelLabel(Totals t) => const {'mid': 'Mid-range hotel', 'luxury': 'Luxury hotel'}[t.hotel] ?? 'Hotel';

String travelLabel(Totals t) => t.travelLabel.isNotEmpty
    ? t.travelLabel
    : const {'car': 'Fuel to the city', 'taxi': 'Taxi to the city'}[t.travelMode] ?? 'Bus to the city';

/// The parts of the trip's total, largest first, leaving out anything that costs nothing
/// and anything the user left out of the total.
List<CostPart> costParts(Totals t) {
  final parts = [
    if (!t.notIncluded.containsKey('stay')) CostPart(hotelLabel(t), t.stay, Palette.slate),
    if (!t.notIncluded.containsKey('travel_to_city')) CostPart(travelLabel(t), t.travelToCity, Palette.primaryDeep),
    if (!t.notIncluded.containsKey('meals')) CostPart('Food', t.meals, Palette.primary),
    CostPart('Entry', t.entries, Palette.terracotta),
    CostPart('Local transport', t.transport, Palette.terracottaDeep),
    CostPart('Jeep hire', t.jeep, Palette.stone),
  ].where((p) => p.amount > 0).toList()
    ..sort((a, b) => b.amount.compareTo(a.amount));
  return parts;
}

/// Lines the user left out of the total, shown apart under "Not in total".
List<CostPart> leftOutParts(Totals t) => [
      if ((t.notIncluded['meals'] ?? 0) > 0) CostPart('Food', t.notIncluded['meals']!, Palette.muted),
      if ((t.notIncluded['stay'] ?? 0) > 0) CostPart(hotelLabel(t), t.notIncluded['stay']!, Palette.muted),
      if ((t.notIncluded['travel_to_city'] ?? 0) > 0)
        CostPart(travelLabel(t), t.notIncluded['travel_to_city']!, Palette.muted),
    ];

/// Total, a stacked bar of where the money goes, and a legend.
class CostBreakdown extends StatelessWidget {
  const CostBreakdown({super.key, required this.totals});

  final Totals totals;

  @override
  Widget build(BuildContext context) {
    final t = totals;
    final parts = costParts(t);
    final sum = parts.fold<int>(0, (a, p) => a + p.amount);
    return Container(
      padding: const EdgeInsets.all(20),
      decoration: BoxDecoration(color: Palette.paper, borderRadius: BorderRadius.circular(28)),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Text('TOTAL', style: labelStyle),
                    const SizedBox(height: 4),
                    Text(rupees(t.total), style: display(34)),
                  ],
                ),
              ),
              Column(
                crossAxisAlignment: CrossAxisAlignment.end,
                children: [
                  const Text('PER PERSON', style: labelStyle),
                  const SizedBox(height: 4),
                  Text(rupees(t.perPerson), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w800)),
                ],
              ),
            ],
          ),
          const SizedBox(height: 16),
          if (sum > 0)
            ClipRRect(
              borderRadius: BorderRadius.circular(8),
              child: SizedBox(
                height: 14,
                child: Row(
                  children: [
                    for (final p in parts)
                      Expanded(
                        flex: (p.amount * 1000 / sum).round().clamp(1, 1000),
                        child: Container(color: p.color),
                      ),
                  ],
                ),
              ),
            ),
          const SizedBox(height: 14),
          for (final p in parts)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 4),
              child: Row(
                children: [
                  Container(
                    width: 12,
                    height: 12,
                    decoration: BoxDecoration(color: p.color, borderRadius: BorderRadius.circular(4)),
                  ),
                  const SizedBox(width: 10),
                  Expanded(child: Text(p.label, style: const TextStyle(fontWeight: FontWeight.w600))),
                  Text(rupees(p.amount), style: const TextStyle(fontWeight: FontWeight.w700)),
                ],
              ),
            ),
          if (leftOutParts(t).isNotEmpty) ...[
            const Divider(height: 24),
            const Text('NOT IN TOTAL', style: labelStyle),
            const SizedBox(height: 6),
            for (final p in leftOutParts(t))
              Padding(
                key: const ValueKey('not-in-total'),
                padding: const EdgeInsets.symmetric(vertical: 3),
                child: Row(
                  children: [
                    Expanded(child: Text(p.label, style: const TextStyle(color: Palette.muted))),
                    Text(rupees(p.amount), style: const TextStyle(color: Palette.muted, fontWeight: FontWeight.w700)),
                  ],
                ),
              ),
          ],
          if (t.busOption > 0) ...[
            const SizedBox(height: 6),
            Row(
              children: [
                const Expanded(child: Text('By bus instead', style: TextStyle(fontWeight: FontWeight.w600))),
                Text(rupees(t.busOption), style: const TextStyle(fontWeight: FontWeight.w700)),
              ],
            ),
          ],
          if (t.perDay.length > 1) ...[
            const Divider(height: 24),
            const Text('PER DAY', style: labelStyle),
            const SizedBox(height: 6),
            for (final d in t.perDay)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 3),
                child: Row(
                  children: [
                    Expanded(child: Text('Day ${d.day}', style: const TextStyle(fontWeight: FontWeight.w600))),
                    Text(rupees(d.total), style: const TextStyle(fontWeight: FontWeight.w700)),
                  ],
                ),
              ),
            if (t.travelToCity > 0 && !t.notIncluded.containsKey('travel_to_city'))
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 3),
                child: Row(
                  children: [
                    const Expanded(
                      child: Text('Travel between cities', style: TextStyle(fontWeight: FontWeight.w600)),
                    ),
                    Text(rupees(t.travelToCity), style: const TextStyle(fontWeight: FontWeight.w700)),
                  ],
                ),
              ),
          ],
          if (t.budget > 0) ...[
            const Divider(height: 24),
            Row(
              children: [
                Expanded(
                  child: Text(t.budgetScope == 'places_food' ? 'Budget · places and food' : 'Budget',
                      style: const TextStyle(fontWeight: FontWeight.w600)),
                ),
                Text(rupees(t.budget), style: const TextStyle(fontWeight: FontWeight.w700)),
              ],
            ),
            const SizedBox(height: 6),
            Row(
              children: [
                Expanded(
                  child: Text(t.left >= 0 ? 'Left over' : 'Over budget',
                      style: const TextStyle(fontWeight: FontWeight.w800)),
                ),
                Text(rupees(t.left.abs()), style: const TextStyle(fontWeight: FontWeight.w800)),
              ],
            ),
          ],
        ],
      ),
    );
  }
}
