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
      case '/api/v1/itineraries/abc/replan/preview':
        previewCalls++;
        previewText = (jsonDecode(request.body) as Map)['request_text'] as String;
        if (failNextPreview) {
          failNextPreview = false;
          return _json({'detail': 'Preview unavailable'}, 503);
        }
        return _json(_result(0));
      case '/api/v1/itineraries/abc/replan':
        applyCalls++;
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
  await tester.tap(find.widgetWithText(FilledButton, 'Apply change'));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('blank requests do not call preview or apply', (tester) async {
    final backend = ReplanBackend();
    await openReplanning(tester, backend);
    await tester.enterText(find.byType(TextField), '   ');
    await tester.tap(find.widgetWithText(FilledButton, 'Apply change'));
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

  testWidgets('apply creates one update and refreshes the itinerary on return', (tester) async {
    final backend = ReplanBackend();
    await openReplanning(tester, backend);
    await preview(tester);
    await tester.tap(find.widgetWithText(FilledButton, 'Apply'));
    await tester.pumpAndSettle();
    expect(find.text('Version 1 created'), findsOneWidget);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(backend.applyCalls, 1);
    expect(backend.detailLoads, 1);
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
    await tester.tap(find.widgetWithText(FilledButton, 'Apply change'));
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
