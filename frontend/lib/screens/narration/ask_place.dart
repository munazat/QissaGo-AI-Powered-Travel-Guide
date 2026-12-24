import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../core/app_state.dart';
import '../../core/stop_questions.dart';
import '../../theme.dart';

const _starters = ['Who built it?', 'When was it built?', 'What are the timings?', 'How much is the entry fee?'];

/// Opens the questions sheet for a stop (a QissaGo place id or a trail place id).
Future<void> askAboutPlace(BuildContext context, String placeId, String placeName) => showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (_) => AskPlaceSheet(placeId: placeId, placeName: placeName),
    );

/// Ask a question about a stop. Answers come only from the place's sources; when they do not
/// say, the sheet says so instead of guessing.
class AskPlaceSheet extends StatefulWidget {
  const AskPlaceSheet({super.key, required this.placeId, required this.placeName});

  final String placeId;
  final String placeName;

  @override
  State<AskPlaceSheet> createState() => _AskPlaceSheetState();
}

class _AskPlaceSheetState extends State<AskPlaceSheet> {
  final _input = TextEditingController();
  final _scroll = ScrollController();
  final List<StopAnswer> _answers = [];
  String? _pending; // the question waiting for its answer
  String? _error;

  @override
  void initState() {
    super.initState();
    _loadHistory();
  }

  @override
  void dispose() {
    _input.dispose();
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _loadHistory() async {
    try {
      final earlier = await context.read<AppState>().api.stopQuestions(widget.placeId);
      if (mounted && earlier.isNotEmpty) setState(() => _answers.insertAll(0, earlier));
      _toEnd();
    } catch (_) {
      // Earlier questions are a convenience; asking still works without them.
    }
  }

  void _toEnd() => WidgetsBinding.instance.addPostFrameCallback((_) {
        if (_scroll.hasClients) {
          _scroll.animateTo(_scroll.position.maxScrollExtent,
              duration: const Duration(milliseconds: 250), curve: Curves.easeOut);
        }
      });

  Future<void> _ask([String? text]) async {
    final question = (text ?? _input.text).trim();
    if (question.length < 2 || _pending != null) return;
    setState(() {
      _pending = question;
      _error = null;
    });
    _input.clear();
    _toEnd();
    try {
      final answer = await context.read<AppState>().api.askAboutStop(widget.placeId, question);
      if (!mounted) return;
      setState(() {
        _answers.add(answer);
        _pending = null;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e.toString();
        _pending = null;
        _input.text = question; // keep it, so a retry is one tap
      });
    }
    _toEnd();
  }

  List<String> get _suggestions {
    final last = _answers.isEmpty ? null : _answers.last;
    final offered = last != null && !last.answered && last.suggestions.isNotEmpty ? last.suggestions : _starters;
    final asked = {for (final a in _answers) a.question.toLowerCase()};
    return [
      for (final s in offered)
        if (!asked.contains(s.toLowerCase())) s
    ];
  }

  @override
  Widget build(BuildContext context) {
    final inset = MediaQuery.viewInsetsOf(context).bottom;
    return SafeArea(
      child: Padding(
        padding: EdgeInsets.only(bottom: inset),
        child: ConstrainedBox(
          constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.85, maxWidth: 720),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(20, 0, 20, 4),
                child: Text('Ask about ${widget.placeName}', style: display(26)),
              ),
              const Padding(
                padding: EdgeInsets.fromLTRB(20, 0, 20, 8),
                child: Text('Answers come only from this place\'s sources. If they don\'t say, I\'ll tell you.',
                    style: TextStyle(color: Palette.muted, fontSize: 13)),
              ),
              Flexible(
                child: ListView(
                  controller: _scroll,
                  shrinkWrap: true,
                  padding: const EdgeInsets.fromLTRB(20, 4, 20, 8),
                  children: [
                    for (final a in _answers) ...[_Question(a.question), _Reply(a)],
                    if (_pending != null) ...[
                      _Question(_pending!),
                      const Padding(
                        padding: EdgeInsets.symmetric(vertical: 10),
                        child: Row(children: [
                          SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2)),
                          SizedBox(width: 10),
                          Text('Looking through the sources…', style: TextStyle(color: Palette.muted)),
                        ]),
                      ),
                    ],
                    if (_error != null)
                      Padding(
                        padding: const EdgeInsets.symmetric(vertical: 8),
                        child: Text(_error!, style: const TextStyle(color: Palette.terracottaDeep)),
                      ),
                  ],
                ),
              ),
              if (_suggestions.isNotEmpty && _pending == null)
                SizedBox(
                  height: 44,
                  child: ListView(
                    scrollDirection: Axis.horizontal,
                    padding: const EdgeInsets.symmetric(horizontal: 20),
                    children: [
                      for (final s in _suggestions)
                        Padding(
                          padding: const EdgeInsets.only(right: 8),
                          child: ActionChip(label: Text(s), onPressed: () => _ask(s)),
                        ),
                    ],
                  ),
                ),
              Padding(
                padding: const EdgeInsets.fromLTRB(20, 8, 12, 12),
                child: Row(
                  children: [
                    Expanded(
                      child: TextField(
                        controller: _input,
                        maxLength: 300,
                        minLines: 1,
                        maxLines: 3,
                        textInputAction: TextInputAction.send,
                        onSubmitted: (_) => _ask(),
                        decoration: const InputDecoration(
                          hintText: 'e.g. Who built it?',
                          counterText: '',
                          border: OutlineInputBorder(),
                          isDense: true,
                        ),
                      ),
                    ),
                    const SizedBox(width: 6),
                    IconButton.filled(
                      tooltip: 'Ask',
                      onPressed: _pending == null ? () => _ask() : null,
                      icon: const Icon(Icons.send),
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

class _Question extends StatelessWidget {
  const _Question(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Align(
        alignment: Alignment.centerRight,
        child: Container(
          margin: const EdgeInsets.only(top: 10, left: 48),
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          decoration: BoxDecoration(color: Palette.sage, borderRadius: BorderRadius.circular(16)),
          child: Text(text),
        ),
      );
}

class _Reply extends StatelessWidget {
  const _Reply(this.answer);

  final StopAnswer answer;

  @override
  Widget build(BuildContext context) {
    final label = answer.sourceLabel;
    final url = answer.sourceUrl;
    return Container(
      margin: const EdgeInsets.only(top: 8, right: 32),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: answer.answered ? Palette.paper : Palette.sand,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Palette.line),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (!answer.answered)
            const Padding(
              padding: EdgeInsets.only(bottom: 6),
              child: Row(children: [
                Icon(Icons.info_outline, size: 16, color: Palette.muted),
                SizedBox(width: 6),
                Text('Not in the sources', style: TextStyle(color: Palette.muted, fontWeight: FontWeight.w600)),
              ]),
            ),
          Text(answer.answer, style: const TextStyle(height: 1.45, fontSize: 15)),
          if (label.isNotEmpty) ...[
            const SizedBox(height: 8),
            InkWell(
              onTap: url.isEmpty ? null : () => launchUrl(Uri.parse(url), mode: LaunchMode.externalApplication),
              child: Text(
                label,
                style: TextStyle(
                  fontSize: 12,
                  color: Palette.muted,
                  decoration: url.isEmpty ? null : TextDecoration.underline,
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }
}
