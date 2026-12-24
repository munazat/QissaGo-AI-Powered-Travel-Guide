/// A question a traveller asked about a stop, and the answer from its sources (FR-Q1).
class StopEvidence {
  final String text;
  final String title;
  final String url;

  const StopEvidence(this.text, this.title, this.url);
}

class StopAnswer {
  final String question;
  final String answer;
  final String status; // answered | not_available
  final String kind; // places_data | source | none
  final List<StopEvidence> evidence;
  final List<String> suggestions;
  final String licence;

  const StopAnswer({
    required this.question,
    required this.answer,
    required this.status,
    required this.kind,
    this.evidence = const [],
    this.suggestions = const [],
    this.licence = '',
  });

  bool get answered => status == 'answered';

  /// Where the answer came from, in words.
  String get sourceLabel {
    if (kind == 'places_data') return 'From QissaGo places data';
    final titles = {
      for (final e in evidence)
        if (e.title.isNotEmpty) e.title
    };
    if (titles.isEmpty) return '';
    return 'From ${titles.join(', ')}${licence.isEmpty ? '' : ' (Wikipedia, $licence)'}';
  }

  String get sourceUrl => evidence.map((e) => e.url).firstWhere((u) => u.isNotEmpty, orElse: () => '');

  factory StopAnswer.fromJson(Map<String, dynamic> j) => StopAnswer(
        question: (j['question'] ?? '').toString(),
        answer: (j['answer'] ?? '').toString(),
        status: (j['status'] ?? 'not_available').toString(),
        kind: (j['kind'] ?? 'none').toString(),
        evidence: [
          for (final e in (j['evidence'] as List? ?? const []))
            if (e is Map) StopEvidence('${e['text'] ?? ''}', '${e['title'] ?? ''}', '${e['url'] ?? ''}'),
        ],
        suggestions: [for (final s in (j['suggestions'] as List? ?? const [])) s.toString()],
        licence: (j['licence'] ?? '').toString(),
      );
}
