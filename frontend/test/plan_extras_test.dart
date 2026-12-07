import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/models.dart';
import 'package:qissago/screens/plan_detail_screen.dart';
import 'package:qissago/widgets/cost_breakdown.dart';

import 'helpers.dart';
import 'models_test.dart' show samplePlan;

Map<String, dynamic> richPlan() {
  final j = samplePlan()..['image'] = '';
  final plan = j['plan'] as Map<String, dynamic>;
  plan['overview'] = 'Forts and food in the old city.';
  plan['hotels'] = [
    {
      'name': 'Mall Inn',
      'kind': 'guest_house',
      'km': 0.8,
      'tier': 'budget',
      'price_per_night': 6000,
      'estimated': true
    },
  ];
  plan['on_the_way'] = [
    {'name': 'Bhera Rest Area', 'kind': 'restaurant', 'km': 1.2, 'meal_pp': 700, 'estimated': true},
  ];
  plan['totals'] = {
    ...plan['totals'] as Map,
    'hotel': 'luxury',
    'travel_mode': 'taxi',
    'travel_to_city': 30000,
    'budget_scope': 'places_food',
    'per_day': [
      {'day': 1, 'total': 41000},
      {'day': 2, 'total': 33100},
    ],
  };
  final day = (plan['days'] as List).first as Map<String, dynamic>;
  day['directions'] = 'Start at Gulberg, then Lahore Fort (6.2 km, 22 min).';
  day['food'] = [
    {'name': 'Tikka House', 'kind': 'restaurant', 'km': 0.4, 'meal_pp': 700, 'estimated': true},
  ];
  final items = day['items'] as List;
  items.insert(0, {'kind': 'start', 'type': 'start', 'title': 'Gulberg', 'start': '09:00', 'end': '09:00'});
  (items[1] as Map)['leg'] = {'km': 6.2, 'minutes': 22, 'cost': 1240};
  items.add({
    'kind': 'return',
    'type': 'return',
    'title': 'Back to Gulberg',
    'start': '17:00',
    'end': '17:30',
    'leg': {'km': 6.5, 'minutes': 30, 'cost': 1300},
  });
  return j;
}

Future<void> openPlan(WidgetTester tester, Map<String, dynamic> j) async {
  setScreen(tester, 420, 3000);
  final state = await signedIn();
  await state.setShow('map', false);
  await state.setShow('photos', false);
  await tester.pumpWidget(appWith(state, PlanDetailScreen(itinerary: Itinerary.fromJson(j))));
  await tester.pumpAndSettle();
}

void main() {
  test('new plan fields are read', () {
    final it = Itinerary.fromJson(richPlan());
    expect(it.overview, 'Forts and food in the old city.');
    expect(it.hotels.single.price, 6000);
    expect(it.hotels.single.isHotel, isTrue);
    expect(it.onTheWay.single.isHotel, isFalse);
    expect(it.totals.travelMode, 'taxi');
    expect(it.totals.budgetScope, 'places_food');
    expect(it.totals.perDay.map((d) => d.total), [41000, 33100]);
    expect(it.dayPlans.single.food.single.name, 'Tikka House');
  });

  test('old plans without the new fields still load', () {
    final it = Itinerary.fromJson(samplePlan());
    expect(it.hotels, isEmpty);
    expect(it.overview, '');
    expect(it.totals.perDay, isEmpty);
    expect(it.dayPlans.single.directions, '');
  });

  testWidgets('plan shows overview, directions, food and hotels with ~ prices', (tester) async {
    await openPlan(tester, richPlan());
    expect(find.text('Forts and food in the old city.'), findsOneWidget);
    expect(find.text('Start at Gulberg, then Lahore Fort (6.2 km, 22 min).'), findsOneWidget);
    expect(find.text('Food nearby'), findsOneWidget);
    expect(find.text('Tikka House'), findsOneWidget);
    expect(find.text('Hotels'), findsOneWidget);
    expect(find.text('Mall Inn'), findsOneWidget);
    expect(find.text('/ night'), findsOneWidget);
    expect(find.text('/ meal'), findsNWidgets(2));
    expect(find.textContaining('est.'), findsNothing);
    expect(find.textContaining('~Rs'), findsWidgets);
    expect(find.text('On the way'), findsOneWidget);
    expect(find.text('Gulberg'), findsOneWidget);
    expect(find.text('Back to Gulberg'), findsOneWidget);
  });

  testWidgets('city to city travel shows time, distance and fare', (tester) async {
    final j = richPlan();
    final items = ((j['plan']['days'] as List).first['items'] as List);
    items.insert(0, {
      'kind': 'travel',
      'type': 'travel',
      'title': 'Lahore to Islamabad',
      'start': '',
      'end': '',
      'leg': {'km': 291, 'minutes': 240, 'cost': 8000},
    });
    await openPlan(tester, j);
    expect(find.text('Lahore to Islamabad'), findsOneWidget);
    expect(find.byIcon(Icons.directions_bus_outlined), findsOneWidget);
  });

  testWidgets('no hotel sections when none were found', (tester) async {
    final j = samplePlan()..['image'] = '';
    (j['plan'] as Map)['extras_note'] = 'Hotel and food suggestions are not available right now.';
    await openPlan(tester, j);
    expect(find.text('Hotels'), findsNothing);
    expect(find.text('Hotel and food suggestions are not available right now.'), findsOneWidget);
  });

  testWidgets('cost breakdown labels taxi, luxury, scope and days', (tester) async {
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(child: CostBreakdown(totals: Itinerary.fromJson(richPlan()).totals)),
      ),
    ));
    expect(find.text('Luxury hotel'), findsOneWidget);
    expect(find.text('Taxi to the city'), findsOneWidget);
    expect(find.text('Budget · places and food'), findsOneWidget);
    expect(find.text('Day 1'), findsOneWidget);
    expect(find.text('Day 2'), findsOneWidget);
  });
}
