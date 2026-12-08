import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/app_state.dart';
import '../core/models.dart';
import '../widgets/common.dart';

class VersionHistoryScreen extends StatefulWidget {
  const VersionHistoryScreen({super.key, required this.itinerary});

  final Itinerary itinerary;

  @override
  State<VersionHistoryScreen> createState() => _VersionHistoryScreenState();
}

class _VersionHistoryScreenState extends State<VersionHistoryScreen> {
  List<Map<String, dynamic>> _versions = [];
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final values = await context.read<AppState>().api.versions(widget.itinerary.id);
      if (mounted) setState(() => _versions = values);
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _restore(int version) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text('Restore version $version?'),
        content: const Text('Your current plan will be saved in history before this version is restored.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(context, true), child: const Text('Restore version')),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    try {
      await context.read<AppState>().api.restoreVersion(widget.itinerary.id, version);
      if (mounted) Navigator.of(context).pop(true);
    } catch (error) {
      if (mounted) showError(context, error);
    }
  }

  void _compare(Map<String, dynamic> version) {
    final oldPlan = (version['plan'] as Map?)?.cast<String, dynamic>() ?? {};
    final activePlan = widget.itinerary.plan;
    final oldTotals = (oldPlan['totals'] as Map?)?.cast<String, dynamic>() ?? {};
    final activeTotals = (activePlan['totals'] as Map?)?.cast<String, dynamic>() ?? {};
    final oldDays = _stopsByDay(oldPlan);
    final activeDays = _stopsByDay(activePlan);
    final dayNumbers = {...oldDays.keys, ...activeDays.keys}.toList()..sort();
    showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text('Compare with version ${version['version']}'),
        content: SizedBox(
          width: 520,
          child: SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(version['reason']?.toString().trim().isNotEmpty == true
                    ? version['reason'].toString()
                    : 'Saved itinerary snapshot'),
                const SizedBox(height: 16),
                _summary('Saved version', oldPlan, oldTotals),
                const SizedBox(height: 8),
                _summary('Current plan', activePlan, activeTotals),
                const SizedBox(height: 16),
                const Text('Stops by day', style: TextStyle(fontWeight: FontWeight.w700)),
                const SizedBox(height: 8),
                for (final day in dayNumbers)
                  Card(
                    margin: const EdgeInsets.only(bottom: 8),
                    child: Padding(
                      padding: const EdgeInsets.all(12),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text('Day $day', style: const TextStyle(fontWeight: FontWeight.w700)),
                          const SizedBox(height: 4),
                          Text('Saved: ${_names(oldDays[day] ?? const [])}'),
                          Text('Current: ${_names(activeDays[day] ?? const [])}'),
                        ],
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
        actions: [TextButton(onPressed: () => Navigator.pop(context), child: const Text('Close'))],
      ),
    );
  }

  Widget _summary(String label, Map<String, dynamic> plan, Map<String, dynamic> totals) {
    final days = plan['days'] as List? ?? const [];
    final stopCount = days.fold<int>(
      0,
      (sum, day) =>
          sum + ((day as Map)['items'] as List? ?? const []).where((item) => (item as Map)['kind'] == 'stop').length,
    );
    final total = totals['total'] ?? 0;
    final budget = totals['budget'] ?? widget.itinerary.preferences['budget'] ?? 0;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        border: Border.all(color: Theme.of(context).colorScheme.outlineVariant),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(label, style: const TextStyle(fontWeight: FontWeight.w700)),
          Text('${days.length} days · $stopCount stops'),
          Text('Total cost: Rs ${_number(total)} · Budget: Rs ${_number(budget)}'),
        ],
      ),
    );
  }

  Map<int, List<String>> _stopsByDay(Map<String, dynamic> plan) {
    final result = <int, List<String>>{};
    for (final rawDay in plan['days'] as List? ?? const []) {
      final day = (rawDay as Map).cast<String, dynamic>();
      final number = day['day'] as int? ?? result.length + 1;
      result[number] = [
        for (final rawItem in day['items'] as List? ?? const [])
          if ((rawItem as Map)['kind'] == 'stop') ((rawItem['name'] ?? rawItem['title'] ?? 'Unnamed stop').toString()),
      ];
    }
    return result;
  }

  String _names(List<String> names) => names.isEmpty ? 'No stops' : names.join(' · ');

  String _number(Object? value) {
    final number = value is num ? value.round() : int.tryParse(value?.toString() ?? '') ?? 0;
    return number.toString().replaceAllMapped(RegExp(r'\B(?=(\d{3})+(?!\d))'), (_) => ',');
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Plan history')),
        body: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 760),
            child: _loading
                ? const Center(child: CircularProgressIndicator())
                : _error != null
                    ? ErrorRetry(message: _error!, onRetry: _load)
                    : _versions.isEmpty
                        ? const Center(
                            child: Padding(
                              padding: EdgeInsets.all(24),
                              child: Text('No previous versions yet. Applied plan changes will appear here.'),
                            ),
                          )
                        : ListView(
                            padding: const EdgeInsets.all(16),
                            children: [
                              const Text(
                                'Compare a saved plan with your current itinerary, or restore it. Restoring keeps the current plan in history.',
                                style: TextStyle(height: 1.4),
                              ),
                              const SizedBox(height: 12),
                              for (final version in _versions)
                                Card(
                                  child: Padding(
                                    padding: const EdgeInsets.all(12),
                                    child: Column(
                                      crossAxisAlignment: CrossAxisAlignment.start,
                                      children: [
                                        Text('Version ${version['version']}',
                                            style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
                                        if (version['reason']?.toString().trim().isNotEmpty == true)
                                          Padding(
                                            padding: const EdgeInsets.only(top: 4),
                                            child: Text(version['reason'].toString()),
                                          ),
                                        if (version['created_at'] != null)
                                          Padding(
                                            padding: const EdgeInsets.only(top: 4),
                                            child: Text(
                                              _date(version['created_at'].toString()),
                                              style: Theme.of(context).textTheme.bodySmall,
                                            ),
                                          ),
                                        const SizedBox(height: 8),
                                        Wrap(
                                          spacing: 8,
                                          children: [
                                            TextButton.icon(
                                              onPressed: () => _compare(version),
                                              icon: const Icon(Icons.compare_arrows),
                                              label: const Text('Compare'),
                                            ),
                                            OutlinedButton.icon(
                                              onPressed: () => _restore(version['version'] as int),
                                              icon: const Icon(Icons.restore),
                                              label: const Text('Restore'),
                                            ),
                                          ],
                                        ),
                                      ],
                                    ),
                                  ),
                                ),
                            ],
                          ),
          ),
        ),
      );

  String _date(String value) {
    final date = DateTime.tryParse(value)?.toLocal();
    if (date == null) return value;
    return '${date.year}-${date.month.toString().padLeft(2, '0')}-${date.day.toString().padLeft(2, '0')} '
        '${date.hour.toString().padLeft(2, '0')}:${date.minute.toString().padLeft(2, '0')}';
  }
}
