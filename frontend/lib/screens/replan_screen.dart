import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/models.dart';
import '../widgets/common.dart';

class ReplanScreen extends StatefulWidget {
  const ReplanScreen({super.key, required this.itinerary, this.initialDay = 1, this.onApplied});

  final Itinerary itinerary;
  final int initialDay;
  final ValueChanged<ReplanResult>? onApplied;

  @override
  State<ReplanScreen> createState() => _ReplanScreenState();
}

class _ReplanScreenState extends State<ReplanScreen> {
  final _input = TextEditingController();
  bool _busy = false;
  String? _error;
  VoidCallback? _retry;
  ({String requestText, String inputAtResponse, ReplanClarification detail})? _clarification;
  final List<ChatMessage> _thread = [];
  Map<String, dynamic>? _lighterDay;
  List<Map<String, dynamic>> _draft = [];
  ReplanResult? _result;
  ChatMessage? _latestReply;
  late Map<String, dynamic> _plan;
  late int _day;
  List<Map<String, dynamic>> _suggestions = [];
  List<Map<String, dynamic>> _versions = [];
  final List<ChatMessage> _messages = [];

  @override
  void initState() {
    super.initState();
    _plan = widget.itinerary.plan;
    _day = widget.initialDay;
    _loadSuggestions();
    _loadVersions();
    _loadHistory();
  }

  @override
  void dispose() {
    _input.dispose();
    super.dispose();
  }

  Future<void> _loadSuggestions() async {
    try {
      final values = await context.read<AppState>().api.weatherSuggestions(widget.itinerary.id);
      if (mounted) setState(() => _suggestions = values);
    } catch (_) {}
  }

  Future<void> _loadVersions() async {
    try {
      final values = await context.read<AppState>().api.versions(widget.itinerary.id);
      if (mounted) setState(() => _versions = values);
    } catch (_) {}
  }

  Future<void> _loadHistory() async {
    try {
      final values = await context.read<AppState>().api.replanHistory(widget.itinerary.id);
      if (!mounted) return;
      setState(() {
        _messages.insertAll(
          0,
          values.expand(
            (entry) => [
              ChatMessage(fromUser: true, text: entry['request_text']?.toString() ?? ''),
              ChatMessage(
                fromUser: false,
                text: entry['status'] == 'applied' ? 'This update was applied.' : 'This update is ${entry['status']}.',
              ),
            ],
          ),
        );
      });
    } catch (_) {}
  }

  Future<void> _submit({ReplanChoice? choice, String? submittedText, bool retry = false}) async {
    final text = submittedText ?? _input.text.trim();
    if (text.isEmpty || _busy) return;
    final itineraryId = widget.itinerary.id;
    final onApplied = widget.onApplied;
    final message = ChatMessage(fromUser: true, text: choice?.label ?? text);
    final recent = _thread.skip(_thread.length > 6 ? _thread.length - 6 : 0).toList();
    setState(() {
      _busy = true;
      _error = null;
      _retry = null;
      _clarification = null;
      _result = null;
      _latestReply = null;
      if (!retry) _messages.add(message);
    });
    try {
      final api = context.read<AppState>().api;
      final ReplanResult preview;
      if (choice != null) {
        preview = await api.previewReplan(itineraryId, text, changes: choice.changes);
      } else {
        final reply = await api.replanChat(
          itineraryId,
          text,
          messages: recent,
          lighterDay: _lighterDay,
          draft: _draft,
        );
        if (!mounted) return;
        _lighterDay = reply['lighter_day'] as Map<String, dynamic>?;
        if (reply['message'] case final String answer) {
          final choices = ReplanChoice.fromList(reply['choices'] as List? ?? []);
          final response = ChatMessage(fromUser: false, text: answer);
          _input.clear();
          setState(() {
            _thread.addAll([message, response]);
            _messages.add(response);
            _latestReply = response;
            if (choices.isNotEmpty) {
              _clarification = (
                requestText: text,
                inputAtResponse: '',
                detail: ReplanClarification(answer, 200, choices),
              );
            }
          });
          return;
        }
        preview = ReplanResult.fromJson(reply['preview']);
      }
      if (!mounted) return;
      _draft = preview.resolvedChanges;
      final affected = (preview.diff['affected_days'] as List? ?? []).join(', ');
      final changes = [
        if (affected.isNotEmpty) 'Days to update: $affected',
        if (preview.diff['removed_days'] case final List days when days.isNotEmpty)
          'Remove trip days ${days.join(', ')}. The trip will be ${(preview.plan['days'] as List).length} day(s).',
        if (preview.diff['cleared_days'] case final List days when days.isNotEmpty)
          'Trip dates stay the same. Only upcoming stops will be cleared.',
        for (final (key, label) in [
          ('removed', 'Remove'),
          ('added', 'Add'),
          ('moved', 'Move'),
          ('visited', 'Mark visited')
        ])
          if (preview.diff[key] case final List names when names.isNotEmpty) '$label: ${names.join(', ')}',
        if (preview.diff['budget_amount'] case final int budget) 'Remaining budget: Rs $budget',
        for (final change in preview.resolvedChanges)
          if (change['kind'] == 'start_later') 'Day ${change['day']} starts ${change['minutes']} minutes later.',
        for (final change in preview.resolvedChanges) ...costChangeLines(change),
        if (preview.diff['message'] case final String note when note.isNotEmpty) note,
        'Completed stops stay locked.',
      ];
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('Apply this change?'),
          content: Text(changes.join('\n')),
          actions: [
            TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('Cancel')),
            FilledButton(onPressed: () => Navigator.pop(context, true), child: const Text('Apply')),
          ],
        ),
      );
      if (!mounted) return;
      if (confirmed != true) {
        const response = ChatMessage(fromUser: false, text: 'You can revise this preview by sending a follow-up.');
        _input.clear();
        setState(() {
          _thread.addAll([message, response]);
          _messages.add(response);
          _latestReply = response;
        });
        return;
      }
      final result = await api.replan(itineraryId, text, changes: preview.resolvedChanges);
      onApplied?.call(result);
      if (mounted) {
        final affected = (result.diff['affected_days'] as List? ?? []).join(', ');
        final removedDays = result.diff['removed_days'] as List? ?? [];
        setState(() {
          _result = result;
          _draft = [];
          _lighterDay = null;
          _thread.clear();
          _input.clear();
          if (result.plan.isNotEmpty) {
            _plan = result.plan;
            final dayCount = (_plan['days'] as List?)?.length ?? _day;
            _day = _day.clamp(1, dayCount > 0 ? dayCount : 1);
          }
          _messages.add(
            ChatMessage(
              fromUser: false,
              text: removedDays.isNotEmpty
                  ? 'Trip shortened to ${(result.plan['days'] as List).length} day(s).'
                  : affected.isEmpty
                      ? 'Trip updated.'
                      : 'Updated day(s) $affected.',
            ),
          );
        });
      }
      await _loadVersions();
    } catch (e) {
      if (mounted) {
        setState(() {
          if (e is ReplanClarification) {
            _clarification = (requestText: text, inputAtResponse: _input.text.trim(), detail: e);
            final response = ChatMessage(fromUser: false, text: e.message);
            _latestReply = response;
            _messages.add(response);
          } else {
            _error = e.toString();
            if (e is! ApiException || e.status == 0 || e.status >= 500) {
              _retry = () => _submit(choice: choice, submittedText: text, retry: true);
            }
            _messages.add(ChatMessage(fromUser: false, text: 'I could not apply that request: ${e.toString()}'));
          }
        });
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _restore(int version) async {
    try {
      final result = await context.read<AppState>().api.restoreVersion(widget.itinerary.id, version);
      if (mounted) {
        widget.onApplied?.call(result);
        Navigator.of(context).pop();
      }
    } catch (e) {
      if (mounted) showError(context, e);
    }
  }

  @override
  Widget build(BuildContext context) {
    final days =
        (_plan['days'] as List? ?? []).map((day) => PlanDay.fromJson((day as Map).cast<String, dynamic>())).toList();
    final execution = _plan['execution'] as Map? ?? {};
    final locked = {
      ...(execution['completed_stop_ids'] as List? ?? []),
      ...(execution['skipped_stop_ids'] as List? ?? []),
    };
    final activeDay = days.where((day) => day.day == _day).firstOrNull;
    final upcoming = activeDay?.stops.where((stop) => !locked.contains(stop.id)).toList() ?? [];
    return Scaffold(
      appBar: AppBar(title: const Text('Update your plan')),
      body: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 760),
          child: ListView(
            padding: const EdgeInsets.all(20),
            children: [
              const Text('Replan with QissaGo', style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700)),
              const SizedBox(height: 8),
              const Text('Choose a stop below or describe a change. Youâ€™ll see a preview before anything is saved.'),
              const SizedBox(height: 12),
              if (days.length > 1) ...[
                Wrap(
                  spacing: 8,
                  children: [
                    for (final day in days)
                      ChoiceChip(
                        label: Text('Day ${day.day}'),
                        selected: _day == day.day,
                        onSelected: _busy ? null : (_) => setState(() => _day = day.day),
                      ),
                  ],
                ),
                const SizedBox(height: 8),
              ],
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  for (final stop in upcoming)
                    ActionChip(
                      label: Text('Remove ${stop.name}'),
                      onPressed: _busy ? null : () => _input.text = 'Remove stop ${stop.id} on day $_day',
                    ),
                  if (days.length > 1 && _day == days.last.day)
                    ActionChip(
                      label: Text('Remove Day $_day'),
                      onPressed: _busy ? null : () => _input.text = 'Remove day $_day',
                    ),
                  if (upcoming.isNotEmpty)
                    ActionChip(
                      label: Text('Clear Day $_day stops'),
                      onPressed: _busy ? null : () => _input.text = 'Clear stops on day $_day',
                    ),
                ],
              ),
              const SizedBox(height: 16),
              if (_latestReply case final reply?) ...[
                Text(reply.text),
                const SizedBox(height: 12),
              ],
              TextField(
                controller: _input,
                enabled: !_busy,
                maxLength: 1000,
                maxLines: 3,
                decoration: const InputDecoration(border: OutlineInputBorder(), hintText: 'What should change?'),
              ),
              const SizedBox(height: 12),
              FilledButton.icon(
                onPressed: _busy ? null : _submit,
                icon: const Icon(Icons.send_outlined),
                label: Text(_busy ? 'Thinking…' : 'Send'),
              ),
              if (_clarification case final clarification?)
                ValueListenableBuilder<TextEditingValue>(
                  valueListenable: _input,
                  builder: (context, value, _) {
                    if (value.text.trim() != clarification.inputAtResponse) return const SizedBox.shrink();
                    return Padding(
                      padding: const EdgeInsets.only(top: 16),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Wrap(
                            spacing: 8,
                            runSpacing: 8,
                            children: [
                              for (final choice in clarification.detail.choices)
                                ActionChip(
                                  label: Text(choice.label),
                                  onPressed: () => _submit(choice: choice, submittedText: clarification.requestText),
                                ),
                            ],
                          ),
                        ],
                      ),
                    );
                  },
                ),
              if (_error != null) ...[
                const SizedBox(height: 16),
                if (_retry != null)
                  ErrorRetry(message: _error!, onRetry: _retry!)
                else
                  Text(_error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
              ],
              if (_result != null) ...[
                const SizedBox(height: 20),
                Card(
                  child: ListTile(
                    leading: const Icon(Icons.check_circle_outline),
                    title: Text('Version ${_result!.version} created'),
                    subtitle: Text(
                      (_result!.diff['removed_days'] as List? ?? []).isNotEmpty
                          ? 'Trip days: ${(_result!.plan['days'] as List).length}'
                          : 'Affected days: ${(_result!.diff['affected_days'] as List? ?? []).join(', ')}',
                    ),
                  ),
                ),
              ],
              if (_messages.isNotEmpty) ...[
                const SizedBox(height: 20),
                const Text('Conversation', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
                for (final message in _messages.where((message) => message != _latestReply))
                  Align(
                    alignment: message.fromUser ? Alignment.centerRight : Alignment.centerLeft,
                    child: Card(
                      color: message.fromUser ? Theme.of(context).colorScheme.primaryContainer : null,
                      child: Padding(
                        padding: const EdgeInsets.all(12),
                        child: Text(message.text),
                      ),
                    ),
                  ),
              ],
              if (_suggestions.isNotEmpty) ...[
                const SizedBox(height: 24),
                const Text('Weather suggestions', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
                for (final suggestion in _suggestions)
                  Card(
                    child: ListTile(
                      title: Text('${suggestion['stop_name']} Â· Day ${suggestion['day']}'),
                      subtitle: Text('${suggestion['message']}'),
                      trailing: suggestion['suggested_place_id'] == null
                          ? null
                          : IconButton(
                              tooltip: 'Use suggestion',
                              icon: const Icon(Icons.arrow_forward),
                              onPressed: () {
                                final day = suggestion['day'];
                                _input.text = 'remove stop ${suggestion['stop_id']} on day $day; '
                                    'then add ${suggestion['suggested_place_id']} on day $day';
                              },
                            ),
                    ),
                  ),
              ],
              if (_versions.isNotEmpty) ...[
                const SizedBox(height: 24),
                const Text('Previous versions', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
                for (final version in _versions)
                  ListTile(
                    title: Text('Version ${version['version']}'),
                    subtitle: Text('${version['reason'] ?? ''}'),
                    trailing: TextButton(
                      onPressed: () => _restore(version['version'] as int),
                      child: const Text('Restore'),
                    ),
                  ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}

/// Plain lines for a change to what the total counts ("Do not include fuel").
List<String> costChangeLines(Map<String, dynamic> change) {
  if (change['kind'] != 'update_costs') return const [];
  final context = (change['context'] as Map?) ?? const {};
  const names = {'include_fuel': 'Fuel', 'include_travel': 'Travel to the city', 'include_stay': 'Hotels'};
  return [
    for (final e in names.entries)
      if (context[e.key] is bool) '${e.value} ${context[e.key] == true ? 'counted in' : 'left out of'} the total.',
  ];
}
