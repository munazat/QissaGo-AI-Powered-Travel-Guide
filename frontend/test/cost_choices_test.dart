import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/models.dart';
import 'package:qissago/core/trip_pdf.dart';
import 'package:qissago/screens/chat_screen.dart';
import 'package:qissago/screens/plan_detail_screen.dart';
import 'package:qissago/screens/replan_screen.dart';
import 'package:qissago/widgets/cost_breakdown.dart';

import 'helpers.dart';
import 'models_test.dart' show samplePlan;

Map<String, dynamic> roadTotals({Map<String, int> notIncluded = const {}}) => {
      'entries': 2000,
      'transport': 1000,
      'meals': 6000,
      'stay': 9000,
      'hotel': 'budget',
      'travel_to_city': 41300,
      'travel_mode': 'car',
      'home_city': 'islamabad',
      'travel_label': 'Fuel, Islamabad to Bahawalpur and back (1,244 km)',
      'bus_option': 6200,
      'not_included': notIncluded,
      'total':
          9000 + (notIncluded.containsKey('travel_to_city') ? 0 : 41300) + (notIncluded.containsKey('stay') ? 0 : 9000),
      'budget': 60000,
      'left': 1000,
      'per_person': 10000,
    };

void main() {
  group('what the total includes', () {
    test('the road trip uses its plain label', () {
      final t = Totals.fromJson(roadTotals());
      expect(costParts(t).first.label, 'Fuel, Islamabad to Bahawalpur and back (1,244 km)');
      expect(t.busOption, 6200);
      expect(leftOutParts(t), isEmpty);
      expect(costParts(t).fold<int>(0, (s, p) => s + p.amount), t.total);
    });

    test('lines left out are not in the total and are listed apart', () {
      final t = Totals.fromJson(roadTotals(notIncluded: {'travel_to_city': 41300, 'stay': 9000}));
      final labels = costParts(t).map((p) => p.label);
      expect(labels, isNot(contains('Hotel')));
      expect(labels.any((l) => l.startsWith('Fuel')), isFalse);
      expect(costParts(t).fold<int>(0, (s, p) => s + p.amount), t.total);
      expect(leftOutParts(t).map((p) => p.amount), [9000, 41300]);
      expect(pdfCostParts(t).map((p) => p.$1), labels);
    });

    test('only places: food is listed apart, not in the total', () {
      final j = roadTotals(notIncluded: {'meals': 6000})..['total'] = 3000 + 9000 + 41300;
      final t = Totals.fromJson(j);
      expect(costParts(t).map((p) => p.label), isNot(contains('Food')));
      expect(costParts(t).fold<int>(0, (s, p) => s + p.amount), t.total);
      expect(leftOutParts(t).map((p) => (p.label, p.amount)), [('Food', 6000)]);
      expect(pdfCostParts(t).map((p) => p.$1), isNot(contains('Food')));
    });

    test('older plans without the new fields still read', () {
      final t = Totals.fromJson({'stay': 100, 'total': 100});
      expect(t.notIncluded, isEmpty);
      expect(t.travelLabel, '');
      expect(t.busOption, 0);
      expect(costParts(t).single.label, 'Hotel');
    });

    testWidgets('cost card shows "Not in total" and the bus option', (tester) async {
      setScreen(tester, 420, 1400);
      final state = await signedIn();
      final t = Totals.fromJson(roadTotals(notIncluded: {'stay': 9000}));
      await tester.pumpWidget(appWith(state, Scaffold(body: SingleChildScrollView(child: CostBreakdown(totals: t)))));
      await tester.pumpAndSettle();
      expect(find.text('NOT IN TOTAL'), findsOneWidget);
      expect(find.byKey(const ValueKey('not-in-total')), findsOneWidget);
      expect(find.text('By bus instead'), findsOneWidget);
      expect(find.text('Fuel, Islamabad to Bahawalpur and back (1,244 km)'), findsOneWidget);
    });
  });

  group('plan notes', () {
    Map<String, dynamic> withNotes() {
      final j = samplePlan()..['image'] = '';
      (j['plan'] as Map)['price_notes'] = [
        {'kind': 'fuel', 'text': 'Fuel: petrol, Rs 398.30 per litre at 12 km per litre, price date not set.'},
        {'kind': 'entry', 'text': 'Entry fees: checked on 2026-11-01.'},
        {'kind': 'hotel', 'text': 'Hotels: ~Rs 4,500 a night.'},
        {'kind': 'estimate', 'text': 'Hotel and food prices are estimates.'},
      ];
      (j['plan'] as Map)['fit_notes'] = ['Long drive: about 15.0 hours on the road in one day.'];
      (j['plan'] as Map)['plans_note'] = 'Two of the plans visit the same places.';
      return j;
    }

    test('notes are read from the plan', () {
      final it = Itinerary.fromJson(withNotes());
      expect(it.priceNotes, hasLength(4));
      expect(it.fitNotes, [
        'Long drive: about 15.0 hours on the road in one day.',
        'Two of the plans visit the same places.',
      ]);
      expect(Itinerary.fromJson(samplePlan()).priceNotes, isEmpty);
    });

    testWidgets('plan screen shows the prices note and why fewer places fit', (tester) async {
      setScreen(tester, 420, 1400);
      final state = await signedIn();
      await state.setShow('map', false);
      await state.setShow('photos', false);
      await tester.pumpWidget(appWith(state, PlanDetailScreen(itinerary: Itinerary.fromJson(withNotes()))));
      await tester.pumpAndSettle();
      expect(find.text('Long drive: about 15.0 hours on the road in one day.'), findsOneWidget);
      await tester.scrollUntilVisible(find.byKey(const ValueKey('price-notes')), 300,
          scrollable: find.byType(Scrollable).first);
      expect(find.text('Prices'), findsOneWidget);
      expect(find.text('Hotel and food prices are estimates.'), findsOneWidget);
      expect(find.textContaining('price date not set'), findsOneWidget);
    });
  });

  group('chat history', () {
    testWidgets('new chat starts over', (tester) async {
      setScreen(tester, 500, 900);
      final started = <Map<String, dynamic>>[];
      final state = await signedIn(client: fakeBackend(chatStarted: started));
      await tester.pumpWidget(appWith(state, const ChatScreen()));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Lahore'));
      await tester.pumpAndSettle();
      expect(find.text('How many days?'), findsOneWidget);
      await tester.tap(find.byKey(const ValueKey('new-chat')));
      await tester.pumpAndSettle();
      expect(find.text('How many days?'), findsNothing);
      expect(started, hasLength(2));
    });

    testWidgets('history lists the last chats and opens one with its messages', (tester) async {
      setScreen(tester, 500, 900);
      final state = await signedIn();
      await tester.pumpWidget(appWith(state, const ChatScreen()));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('chat-history')));
      await tester.pumpAndSettle();
      expect(find.text('Recent chats'), findsOneWidget);
      expect(find.text('Lahore'), findsWidgets);
      await tester.tap(find.byKey(const ValueKey('history-old1')));
      await tester.pumpAndSettle();
      expect(find.text('2 days in Lahore'), findsOneWidget);
      expect(find.text('Creating your plans now.'), findsOneWidget);
    });

    test('a chat opened from history reads its plans', () {
      final view = ChatSessionView.fromJson({
        'session_id': 'old1',
        'reply': 'Done',
        'suggestions': [],
        'awaiting': 'confirm',
        'ready': true,
        'preferences': {},
        'messages': [
          {'role': 'user', 'content': 'Hi'},
          {'role': 'bot', 'content': 'Hello'},
        ],
        'plans': [samplePlan()],
      });
      expect(view.messages.first.fromUser, isTrue);
      expect(view.plans.single.title, 'Balanced Explorer');
      expect(ChatTurn.fromJson({'new_chat': true}).newChat, isTrue);
      expect(ChatTurn.fromJson({}).newChat, isFalse);
    });
  });

  test('replanning cost changes are described plainly', () {
    expect(
      costChangeLines({
        'kind': 'update_costs',
        'context': {'include_fuel': false, 'include_stay': true},
      }),
      ['Fuel left out of the total.', 'Hotels counted in the total.'],
    );
    expect(costChangeLines({'kind': 'remove', 'place_id': 'x'}), isEmpty);
  });
}
