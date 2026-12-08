import 'package:flutter/material.dart';

import '../core/api.dart';
import '../core/models.dart';

/// Changing the plan with buttons, without typing a sentence. Every button goes through the
/// same preview and "Apply" step as a typed request.
class ManualEdit extends StatelessWidget {
  const ManualEdit({
    super.key,
    required this.day,
    required this.dayCount,
    required this.stops,
    required this.enabled,
    required this.onChange,
    required this.onText,
  });

  /// The day selected on the screen and its stops that are still ahead.
  final int day;
  final int dayCount;
  final List<PlanItem> stops;
  final bool enabled;

  /// A ready-made change, and a sentence for the cases that need a place name.
  final void Function(ReplanChoice choice) onChange;
  final void Function(String text) onText;

  Future<T?> _pick<T>(BuildContext context, String title, Map<String, T> options) => showDialog<T>(
        context: context,
        builder: (context) => SimpleDialog(
          title: Text(title),
          children: [
            for (final option in options.entries)
              SimpleDialogOption(
                onPressed: () => Navigator.pop(context, option.value),
                child: Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Text(option.key)),
              ),
          ],
        ),
      );

  Future<String?> _type(BuildContext context, String title, String hint, {bool number = false}) {
    var value = '';
    return showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(title),
        content: TextField(
          autofocus: true,
          keyboardType: number ? TextInputType.number : TextInputType.text,
          decoration: InputDecoration(hintText: hint),
          onChanged: (text) => value = text,
          onSubmitted: (text) => Navigator.pop(context, text),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(context, value), child: const Text('Preview')),
        ],
      ),
    );
  }

  void _change(String label, Map<String, dynamic> change) => onChange(ReplanChoice(label, [change]));

  void _trip(String label, Map<String, dynamic> settings) =>
      _change(label, {'kind': 'trip_settings', 'trip': settings});

  Future<PlanItem?> _stop(BuildContext context, String title) =>
      _pick(context, title, {for (final stop in stops) stop.name: stop});

  Future<void> _add(BuildContext context) async {
    final name = (await _type(context, 'Add a place to Day $day', 'Place name, or a type like museum'))?.trim();
    if (name != null && name.isNotEmpty) onText('add $name on day $day');
  }

  Future<void> _remove(BuildContext context) async {
    final stop = await _stop(context, 'Remove which stop?');
    if (stop != null) _change('Remove ${stop.name}', {'kind': 'remove', 'place_id': stop.id, 'day': day});
  }

  Future<void> _replace(BuildContext context) async {
    final stop = await _stop(context, 'Swap which stop for another place?');
    if (stop != null) _change('Replace ${stop.name}', {'kind': 'replace', 'place_id': stop.id, 'day': day});
  }

  Future<void> _move(BuildContext context) async {
    final stop = await _stop(context, 'Move which stop?');
    if (stop == null || !context.mounted) return;
    final target = await _pick(context, 'Move it to', {
      for (var n = 1; n <= dayCount; n++)
        if (n != day) 'Day $n': n,
    });
    if (target != null) {
      _change(
          'Move ${stop.name} to Day $target', {'kind': 'move', 'place_id': stop.id, 'day': day, 'target_day': target});
    }
  }

  Future<void> _length(BuildContext context) async {
    final delta = await _pick(context, 'Trip length', {'Add a day': 1, 'Remove the last day': -1});
    if (delta != null) _trip(delta > 0 ? 'Add a day' : 'Remove the last day', {'days_delta': delta});
  }

  Future<void> _number(BuildContext context, String title, String hint, String field, String label) async {
    final text = await _type(context, title, hint, number: true);
    final value = int.tryParse((text ?? '').replaceAll(RegExp(r'[^0-9]'), ''));
    if (value != null && value > 0) _trip('$label $value', {field: value});
  }

  Future<void> _hotel(BuildContext context) async {
    final choice = await _pick<Map<String, dynamic>>(context, 'Hotel', {
      'Budget': {'hotel_tier': 'budget'},
      'Mid-range': {'hotel_tier': 'mid'},
      'Luxury': {'hotel_tier': 'luxury'},
      'No hotel needed': {'no_stay': true},
    });
    if (choice != null) _trip('Change hotel', choice);
  }

  Future<void> _transport(BuildContext context) async {
    final mode = await _pick(context, 'How will you travel?', {'Bus': 'bus', 'Own car': 'car', 'Taxi': 'taxi'});
    if (mode != null) _trip('Travel by $mode', {'travel_mode': mode});
  }

  Future<void> _delay(BuildContext context) async {
    final shift =
        await _pick(context, 'Delay the remaining days by', {'1 day': 1, '2 days': 2, '3 days': 3, '1 week': 7});
    if (shift != null) _change('Delay by $shift day(s)', {'kind': 'postpone', 'shift_days': shift});
  }

  @override
  Widget build(BuildContext context) {
    final hasStops = enabled && stops.isNotEmpty;
    Widget button(String label, IconData icon, VoidCallback? onPressed) =>
        OutlinedButton.icon(onPressed: onPressed, icon: Icon(icon, size: 18), label: Text(label));
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Text('Edit by hand', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            button('Add place', Icons.add_location_alt_outlined, enabled ? () => _add(context) : null),
            button('Remove stop', Icons.remove_circle_outline, hasStops ? () => _remove(context) : null),
            button('Swap stop', Icons.autorenew, hasStops ? () => _replace(context) : null),
            if (dayCount > 1) button('Move stop', Icons.swap_vert, hasStops ? () => _move(context) : null),
            button('Days', Icons.event_outlined, enabled ? () => _length(context) : null),
            button(
              'People',
              Icons.group_outlined,
              enabled ? () => _number(context, 'How many people?', 'e.g. 4', 'group_size', 'People:') : null,
            ),
            button(
              'Budget',
              Icons.payments_outlined,
              enabled ? () => _number(context, 'New total budget (Rs)', 'e.g. 80000', 'budget', 'Budget Rs') : null,
            ),
            button('Hotel', Icons.hotel_outlined, enabled ? () => _hotel(context) : null),
            button('Transport', Icons.directions_bus_outlined, enabled ? () => _transport(context) : null),
            button('Delay', Icons.schedule, enabled ? () => _delay(context) : null),
          ],
        ),
      ],
    );
  }
}
