// Asking about a stop (FR-Q1): answers with their source, "not in the sources", history and errors.
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:qissago/core/stop_questions.dart';
import 'package:qissago/screens/narration/ask_place.dart';

import 'helpers.dart';

Map<String, dynamic> reply(String question, {bool answered = true}) => {
      'place_id': 'lhr_badshahi',
      'place_name': 'Badshahi Mosque',
      'question': question,
      'status': answered ? 'answered' : 'not_available',
      'answer': answered
          ? 'It was constructed between 1671 and 1673 by the Mughal emperor Aurangzeb.'
          : "The sources I have for Badshahi Mosque don't say, so I won't guess.",
      'kind': answered ? 'source' : 'none',
      'generated_by': answered ? 'source-text' : 'none',
      'evidence': answered
          ? [
              {'text': 'It was constructed ...', 'title': 'Badshahi Mosque', 'url': 'https://en.wikipedia.org/wiki/x'}
            ]
          : [],
      'suggestions': answered ? [] : ['When was it built?'],
      'licence': answered ? 'CC BY-SA 4.0' : '',
      'duration_ms': 12,
    };

http.Client backend({List<Map<String, dynamic>> history = const [], List<String>? asked, int status = 200}) {
  final inner = fakeBackend();
  return MockClient((req) async {
    final path = req.url.path.replaceFirst('/api/v1', '');
    if (path == '/stops/lhr_badshahi/questions') {
      if (req.method == 'GET') return http.Response(jsonEncode(history), 200);
      if (status != 200) return http.Response(jsonEncode({'detail': 'Server error'}), status);
      final q = (jsonDecode(req.body) as Map)['question'] as String;
      asked?.add(q);
      return http.Response(jsonEncode(reply(q, answered: !q.contains('parking'))), 200);
    }
    return req.method == 'POST'
        ? inner.post(req.url, headers: req.headers, body: req.body)
        : inner.get(req.url, headers: req.headers);
  });
}

Future<void> open(WidgetTester tester, http.Client client) async {
  final state = await signedIn(client: client);
  await tester.pumpWidget(
      appWith(state, const Scaffold(body: AskPlaceSheet(placeId: 'lhr_badshahi', placeName: 'Badshahi Mosque'))));
  await tester.pumpAndSettle();
}

void main() {
  test('answers say where they come from', () {
    final a = StopAnswer.fromJson(reply('who built it?'));
    expect(a.answered, isTrue);
    expect(a.sourceLabel, 'From Badshahi Mosque (Wikipedia, CC BY-SA 4.0)');
    expect(a.sourceUrl, 'https://en.wikipedia.org/wiki/x');
    expect(StopAnswer.fromJson({...reply('timings'), 'kind': 'places_data'}).sourceLabel, 'From QissaGo places data');
    expect(StopAnswer.fromJson(reply('parking', answered: false)).sourceLabel, '');
  });

  testWidgets('typing a question shows the answer and its source', (tester) async {
    final asked = <String>[];
    await open(tester, backend(asked: asked));
    await tester.enterText(find.byType(TextField), '  who built it?  ');
    await tester.tap(find.byTooltip('Ask'));
    await tester.pumpAndSettle();
    expect(asked, ['who built it?']);
    expect(find.text('who built it?'), findsOneWidget);
    expect(find.textContaining('Aurangzeb'), findsOneWidget);
    expect(find.textContaining('Wikipedia, CC BY-SA 4.0'), findsOneWidget);
  });

  testWidgets('a question the sources cannot answer says so and offers others', (tester) async {
    await open(tester, backend());
    await tester.enterText(find.byType(TextField), 'is there parking?');
    await tester.testTextInput.receiveAction(TextInputAction.send);
    await tester.pumpAndSettle();
    expect(find.text('Not in the sources'), findsOneWidget);
    expect(find.widgetWithText(ActionChip, 'When was it built?'), findsOneWidget);
    await tester.tap(find.widgetWithText(ActionChip, 'When was it built?'));
    await tester.pumpAndSettle();
    expect(find.textContaining('Aurangzeb'), findsOneWidget);
  });

  testWidgets('earlier questions are shown and empty input is ignored', (tester) async {
    final asked = <String>[];
    await open(tester, backend(history: [reply('Who built it?')], asked: asked));
    expect(find.text('Who built it?'), findsOneWidget);
    expect(find.widgetWithText(ActionChip, 'Who built it?'), findsNothing); // already asked
    await tester.enterText(find.byType(TextField), ' ');
    await tester.tap(find.byTooltip('Ask'));
    await tester.pumpAndSettle();
    expect(asked, isEmpty);
  });

  testWidgets('a failed request keeps the question for a retry', (tester) async {
    await open(tester, backend(status: 500));
    await tester.enterText(find.byType(TextField), 'who built it?');
    await tester.tap(find.byTooltip('Ask'));
    await tester.pumpAndSettle();
    expect(find.text('Server error'), findsOneWidget);
    expect(tester.widget<TextField>(find.byType(TextField)).controller!.text, 'who built it?');
  });
}
