import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:qissago/core/models.dart';
import 'package:qissago/screens/plan_detail_screen.dart';

import 'helpers.dart';
import 'models_test.dart' show samplePlan;

class ReplanBackend {
  final original = samplePlan()..['image'] = '';
  var committed = false;
  var failNextPreview = false;
  var failNextApply = false;
  var detailLoads = 0;
  var previewCalls = 0;
  var applyCalls = 0;
  String? previewText;
  Object? previewChanges;
  Object? submittedChanges;
  Map<String, dynamic>? clarification;
  Map<String, dynamic>? chatReply;
  Map? lastChatBody;
  List<Map<String, dynamic>> weatherSuggestions = [];

  Map<String, dynamic> get updated {
    final trip = samplePlan()..['image'] = '';
    final day = (trip['plan']['days'] as List).first as Map;
    (day['items'] as List).removeAt(0);
    return trip;
  }

  late final http.Client client = MockClient((request) async {
    switch (request.url.path) {
      case '/api/v1/auth/login':
        return _json({'token': 't1', 'user': testUser});
      case '/api/v1/meta':
        return _json(testMeta);
      case '/api/v1/itineraries/abc':
        detailLoads++;
        return _json(committed ? updated : original);
      case '/api/v1/itineraries/abc/progress':
        return _json({});
      case '/api/v1/itineraries/abc/replan/history':
      case '/api/v1/itineraries/abc/versions':
        return _json([]);
      case '/api/v1/itineraries/abc/weather-suggestions':
        return _json({'suggestions': weatherSuggestions});
      case '/api/v1/itineraries/abc/replan/chat':
      case '/api/v1/itineraries/abc/replan/preview':
        previewCalls++;
        final body = jsonDecode(request.body) as Map;
        previewText = body['request_text'] as String;
        previewChanges = body['changes'];
        if (failNextPreview) {
          failNextPreview = false;
          return _json({'detail': 'Preview unavailable'}, 503);
        }
        if (clarification != null && previewChanges == null) return _json({'detail': clarification}, 400);
        if (request.url.path.endsWith('/chat')) {
          lastChatBody = body;
          final reply = chatReply;
          chatReply = null;
          return _json(reply ?? {'preview': _result(0)});
        }
        return _json(_result(0));
      case '/api/v1/itineraries/abc/replan':
        applyCalls++;
        submittedChanges = (jsonDecode(request.body) as Map)['changes'];
        if (failNextApply) {
          failNextApply = false;
          return _json({'detail': 'Apply unavailable'}, 503);
        }
        committed = true;
        return _json(_result(1));
      default:
        throw StateError('Unexpected request: ${request.method} ${request.url}');
    }
  });

  Map<String, dynamic> _result(int version) => {
        'itinerary_id': 'abc',
        'version': version,
        'plan': updated['plan'],
        'resolved_changes': [
          {'kind': 'remove', 'day': 1, 'place_id': 'lhr_fort'},
        ],
        'diff': {
          'affected_days': [1],
          'removed': ['Lahore Fort'],
          if (previewText?.contains('lhr_museum') ?? false) 'added': ['Lahore Museum'],
        },
      };

  http.Response _json(Object body, [int status = 200]) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});
}

Future<void> openReplanning(WidgetTester tester, ReplanBackend backend) async {
  setScreen(tester, 420, 1600);
  final state = await signedIn(client: backend.client);
  await state.setShow('map', false);
  await state.setShow('photos', false);
  await tester.pumpWidget(appWith(state, PlanDetailScreen(itinerary: Itinerary.fromJson(backend.original))));
  await tester.pumpAndSettle();
  final update = find.widgetWithText(OutlinedButton, 'Update plan');
  await tester.ensureVisible(update);
  await tester.tap(update);
  await tester.pumpAndSettle();
}

Future<void> preview(WidgetTester tester) async {
  await tester.enterText(find.byType(TextField), 'Remove Lahore Fort on day 1');
  await tester.tap(find.widgetWithText(FilledButton, 'Send'));
  await tester.pumpAndSettle();
}

const _clarification = {
  'message': 'Which stop on Day 2 should I remove?',
  'choices': [
    {
      'label': 'Lahore Fort (Day 2)',
      'changes': [
        {'kind': 'remove', 'day': 2, 'place_id': 'lhr_fort'},
      ],
    },
    {
      'label': 'Lahore Museum (Day 2)',
      'changes': [
        {'kind': 'remove', 'day': 2, 'place_id': 'lhr_museum'},
      ],
    },
  ],
};

void main() {
  testWidgets('replan chat remembers its question and previews a typed follow-up without applying', (tester) async {
    final backend = ReplanBackend()
      ..chatReply = {
        'message': 'Which stop should I keep on Day 1?',
        'lighter_day': {'day': 1},
      };
    await openReplanning(tester, backend);
    await tester.enterText(find.byType(TextField), 'Can we do fewer stops on Day 1?');
    await tester.tap(find.widgetWithText(FilledButton, 'Send'));
    await tester.pumpAndSettle();
    expect(find.text('Which stop should I keep on Day 1?'), findsOneWidget);
    expect(tester.widget<TextField>(find.byType(TextField)).controller!.text, isEmpty);
    expect(backend.applyCalls, 0);

    await tester.enterText(find.byType(TextField), 'Keep the museum');
    await tester.tap(find.widgetWithText(FilledButton, 'Send'));
    await tester.pumpAndSettle();
    expect(backend.lastChatBody?['lighter_day'], {'day': 1});
    expect(backend.lastChatBody?['messages'], [
      {'role': 'user', 'text': 'Can we do fewer stops on Day 1?'},
      {'role': 'assistant', 'text': 'Which stop should I keep on Day 1?'},
    ]);
    expect(find.text('Apply this change?'), findsOneWidget);
    await tester.tap(find.widgetWithText(TextButton, 'Cancel'));
    await tester.pumpAndSettle();
    expect(backend.applyCalls, 0);

    await tester.enterText(find.byType(TextField), 'Actually, keep the fort');
    await tester.tap(find.widgetWithText(FilledButton, 'Send'));
    await tester.pumpAndSettle();
    expect(backend.lastChatBody?['draft'], isNotEmpty);
    expect(backend.applyCalls, 0);
  });

  testWidgets('choosing a clarification opens preview before anything is saved', (tester) async {
    final backend = ReplanBackend()..clarification = _clarification;
    await openReplanning(tester, backend);
    await tester.enterText(find.byType(TextField), 'Remove the place on day 2');
    await tester.tap(find.widgetWithText(FilledButton, 'Send'));
    await tester.pumpAndSettle();
    expect(find.widgetWithText(ActionChip, 'Lahore Museum (Day 2)'), findsOneWidget);
    expect(find.text('Retry'), findsNothing);
    expect(backend.applyCalls, 0);

    await tester.tap(find.widgetWithText(ActionChip, 'Lahore Fort (Day 2)'));
    await tester.pumpAndSettle();
    expect(backend.previewText, 'Remove the place on day 2');
    expect(backend.previewChanges, [
      {'kind': 'remove', 'day': 2, 'place_id': 'lhr_fort'},
    ]);
    expect(find.text('Apply this change?'), findsOneWidget);
    expect(backend.applyCalls, 0);
    await tester.tap(find.widgetWithText(TextButton, 'Cancel'));
    await tester.pumpAndSettle();
    expect(backend.applyCalls, 0);
  });

  testWidgets('editing the original request hides choices from the previous question', (tester) async {
    final backend = ReplanBackend()..clarification = _clarification;
    await openReplanning(tester, backend);
    await tester.enterText(find.byType(TextField), 'Remove the place on day 2');
    await tester.tap(find.widgetWithText(FilledButton, 'Send'));
    await tester.pumpAndSettle();
    expect(find.widgetWithText(ActionChip, 'Lahore Museum (Day 2)'), findsOneWidget);

    await tester.enterText(find.byType(TextField), 'Start day 1 later');
    await tester.pumpAndSettle();
    expect(find.widgetWithText(ActionChip, 'Lahore Museum (Day 2)'), findsNothing);
    expect(backend.previewCalls, 1);
  });

  testWidgets('stop suggestions follow the selected itinerary day', (tester) async {
    final backend = ReplanBackend();
    final plan = jsonDecode(jsonEncode(backend.original['plan'])) as Map<String, dynamic>;
    final days = plan['days'] as List;
    days.add(<String, dynamic>{
      ...(days.first as Map),
      'day': 2,
      'items': [
        <String, dynamic>{
          ...((days.first as Map)['items'].first as Map),
          'id': 'lahore_museum',
          'name': 'Lahore Museum'
        },
      ],
    });
    backend.original['plan'] = plan;
    backend.original['days'] = 2;
    await openReplanning(tester, backend);
    expect(find.widgetWithText(ActionChip, 'Remove Lahore Fort'), findsOneWidget);
    await tester.tap(find.widgetWithText(ChoiceChip, 'Day 2'));
    await tester.pumpAndSettle();
    expect(find.widgetWithText(ActionChip, 'Remove Lahore Fort'), findsNothing);
    await tester.tap(find.widgetWithText(ActionChip, 'Remove Lahore Museum'));
    expect(tester.widget<TextField>(find.byType(TextField)).controller!.text, 'Remove stop lahore_museum on day 2');
    expect(find.widgetWithText(ActionChip, 'Clear Day 2 stops'), findsOneWidget);
  });

  testWidgets('blank requests do not call preview or apply', (tester) async {
    final backend = ReplanBackend();
    await openReplanning(tester, backend);
    await tester.enterText(find.byType(TextField), '   ');
    await tester.tap(find.widgetWithText(FilledButton, 'Send'));
    await tester.pumpAndSettle();
    expect(backend.previewCalls, 0);
    expect(backend.applyCalls, 0);
  });

  testWidgets('cancel after preview leaves the itinerary untouched', (tester) async {
    final backend = ReplanBackend();
    await openReplanning(tester, backend);
    await preview(tester);
    expect(find.text('Apply this change?'), findsOneWidget);
    await tester.tap(find.widgetWithText(TextButton, 'Cancel'));
    await tester.pumpAndSettle();
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(backend.previewCalls, 1);
    expect(backend.applyCalls, 0);
    expect(backend.detailLoads, 0);
    expect(find.text('Lahore Fort'), findsOneWidget);
  });

  testWidgets('apply updates the itinerary in place and on return without refetching', (tester) async {
    final backend = ReplanBackend();
    await openReplanning(tester, backend);
    await preview(tester);
    await tester.tap(find.widgetWithText(FilledButton, 'Apply'));
    await tester.pumpAndSettle();
    expect(find.text('Version 1 created'), findsOneWidget);
    expect(find.text('Updated itinerary'), findsOneWidget);
    expect(find.text('No stops scheduled'), findsOneWidget);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(backend.applyCalls, 1);
    expect(backend.submittedChanges, [
      {'kind': 'remove', 'day': 1, 'place_id': 'lhr_fort'},
    ]);
    expect(backend.detailLoads, 0);
    expect(find.text('Lahore Fort'), findsNothing);
  });

  testWidgets('a weather suggestion previews both sides of the replacement', (tester) async {
    final backend = ReplanBackend()
      ..weatherSuggestions = [
        {
          'day': 1,
          'stop_id': 'lhr_fort',
          'stop_name': 'Lahore Fort',
          'message': 'Rain is likely on day 1.',
          'suggested_place_id': 'lhr_museum',
        },
      ];
    await openReplanning(tester, backend);
    await tester.tap(find.byTooltip('Use suggestion'));
    await tester.tap(find.widgetWithText(FilledButton, 'Send'));
    await tester.pumpAndSettle();

    expect(backend.previewText, 'remove stop lhr_fort on day 1; then add lhr_museum on day 1');
    expect(find.textContaining('Remove: Lahore Fort'), findsOneWidget);
    expect(find.textContaining('Add: Lahore Museum'), findsOneWidget);
    expect(backend.applyCalls, 0);
  });

  testWidgets('a failed preview shows the error and retries without applying', (tester) async {
    final backend = ReplanBackend()..failNextPreview = true;
    await openReplanning(tester, backend);
    await preview(tester);
    expect(find.text('Preview unavailable'), findsOneWidget);
    await tester.tap(find.text('Retry'));
    await tester.pumpAndSettle();
    expect(find.text('Apply this change?'), findsOneWidget);
    expect(backend.previewCalls, 2);
    expect(backend.applyCalls, 0);
  });

  testWidgets('a failed apply does not show an updated version and can be retried', (tester) async {
    final backend = ReplanBackend()..failNextApply = true;
    await openReplanning(tester, backend);
    await preview(tester);
    await tester.tap(find.widgetWithText(FilledButton, 'Apply'));
    await tester.pumpAndSettle();
    expect(find.text('Apply unavailable'), findsOneWidget);
    expect(find.text('Version 1 created'), findsNothing);
    await tester.tap(find.text('Retry'));
    await tester.pumpAndSettle();
    expect(find.text('Apply this change?'), findsOneWidget);
    expect(backend.applyCalls, 1);
    await tester.tap(find.widgetWithText(FilledButton, 'Apply'));
    await tester.pumpAndSettle();
    expect(find.text('Version 1 created'), findsOneWidget);
    expect(backend.applyCalls, 2);
  });
}
