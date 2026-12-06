import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/location.dart';
import 'package:qissago/screens/quick_plan_screen.dart';

import 'helpers.dart';

void main() {
  // The fake backend places the device in Islamabad.
  Future<List<Map<String, dynamic>>> open(WidgetTester tester, {bool located = true}) async {
    setScreen(tester, 420, 2600);
    final sent = <Map<String, dynamic>>[];
    final state = await signedIn(client: fakeBackend(generated: sent));
    if (located) locate = () async => (lat: 33.69, lon: 73.05);
    await tester.pumpWidget(appWith(state, const QuickPlanScreen()));
    await tester.pumpAndSettle();
    await tester.tap(find.descendant(of: find.byType(CityPicker), matching: find.text('Karachi')));
    await tester.pump();
    return sent;
  }

  Future<void> create(WidgetTester tester) async {
    await tester.tap(find.text('Create plans'));
    await tester.pumpAndSettle();
  }

  Map<String, dynamic> prefsOf(List<Map<String, dynamic>> sent) => sent.single['preferences'] as Map<String, dynamic>;

  testWidgets('asks to start from the device city and uses it', (tester) async {
    final sent = await open(tester);
    await create(tester);
    expect(find.text('Travelling from Islamabad to Karachi?'), findsOneWidget);
    await tester.tap(find.text('Yes'));
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(prefsOf(sent)['home_city'], 'islamabad');
    expect(prefsOf(sent)['current_city'], 'islamabad');
  });

  testWidgets('already in the trip city: no road trip', (tester) async {
    final sent = await open(tester);
    await create(tester);
    await tester.tap(find.text('Already in Karachi'));
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(prefsOf(sent).containsKey('home_city'), isFalse);
  });

  testWidgets('another city: stays on the form to pick it', (tester) async {
    final sent = await open(tester);
    await create(tester);
    await tester.tap(find.text('Another city'));
    await tester.pumpAndSettle();
    expect(sent, isEmpty);
    await tester.tap(find.widgetWithText(ChoiceChip, 'Lahore'));
    await tester.pump();
    await create(tester); // no second question once picked
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(prefsOf(sent)['home_city'], 'lahore');
  });

  testWidgets('no question without a location', (tester) async {
    final sent = await open(tester, located: false);
    await create(tester);
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(find.byType(AlertDialog), findsNothing);
    expect(prefsOf(sent).containsKey('home_city'), isFalse);
  });

  testWidgets('hotel, budget cover, transport and food go with the plan', (tester) async {
    final sent = await open(tester, located: false);
    for (final label in ['Luxury', 'Places and food', 'Taxi', 'Vegetarian']) {
      await tester.tap(find.widgetWithText(ChoiceChip, label));
      await tester.pump();
    }
    await create(tester);
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    final p = prefsOf(sent);
    expect(p['hotel_tier'], 'luxury');
    expect(p['budget_scope'], 'places_food');
    expect(p['travel_mode'], 'taxi');
    expect(p['food_pref'], 'vegetarian');
    expect(p['needs'], isNot(contains('no_stay')));
  });

  testWidgets('no hotel adds no_stay and sends no hotel type', (tester) async {
    final sent = await open(tester, located: false);
    await tester.tap(find.widgetWithText(ChoiceChip, 'No hotel'));
    await tester.pump();
    await create(tester);
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(prefsOf(sent)['needs'], contains('no_stay'));
    expect(prefsOf(sent).containsKey('hotel_tier'), isFalse);
  });
}
