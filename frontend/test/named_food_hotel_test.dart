import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/models.dart';
import 'package:qissago/core/trip_pdf.dart';

import 'models_test.dart' show samplePlan;
import 'pdf_test.dart' show fontsOnly, pageCount;
import 'plan_extras_test.dart' show openPlan;

/// A plan whose lunch, road trip and hotel carry named places, as the backend sends them.
Map<String, dynamic> namedPlan() {
  final j = samplePlan()..['image'] = '';
  final plan = j['plan'] as Map<String, dynamic>;
  const hotel = {
    'name': 'Hotel Crown Inn',
    'kind': 'hotel',
    'tier': 'mid',
    'km': 0.6,
    'price_per_night': 14000,
    'map': 'https://www.openstreetmap.org/?mlat=31.5&mlon=74.3',
  };
  plan['hotel_pick'] = hotel;
  final day = (plan['days'] as List).first as Map<String, dynamic>;
  final items = day['items'] as List;
  items.insert(0, {
    'kind': 'travel',
    'type': 'travel',
    'title': 'Islamabad to Lahore',
    'leg': {'km': 375, 'minutes': 290, 'cost': 9000},
    'place': {'name': 'Bhera Rest Area', 'kind': 'restaurant', 'km': 0.2, 'meal_pp': 700},
    'near': 'in Bahawalpur',
    'meal_cost': 1400,
  });
  items.insert(1,
      {'kind': 'start', 'type': 'start', 'title': 'Hotel Crown Inn', 'start': '09:00', 'end': '09:00', 'place': hotel});
  items.add({
    'kind': 'break',
    'type': 'dinner',
    'title': 'Dinner at Tikka House',
    'start': '19:00',
    'end': '20:00',
    'place': {'name': 'Tikka House', 'kind': 'restaurant', 'km': 0.3, 'meal_pp': 800},
    'near': 'Badshahi Mosque',
    'meal_cost': 1600,
  });
  items.insert(3, {
    'kind': 'break',
    'type': 'lunch',
    'title': 'Lunch at Butt Karahi',
    'start': '12:30',
    'end': '13:15',
    'place': {'name': 'Butt Karahi', 'kind': 'restaurant', 'km': 0.4, 'meal_pp': 700},
    'near': 'Lahore Fort',
    'meal_cost': 1400,
  });
  return j;
}

void main() {
  test('named places are read', () {
    final it = Itinerary.fromJson(namedPlan());
    final items = it.dayPlans.first.items;
    expect(it.hotelPick?.name, 'Hotel Crown Inn');
    final lunch = items.firstWhere((i) => i.type == 'lunch');
    expect((lunch.place?.name, lunch.mealCost, lunch.near), ('Butt Karahi', 1400, 'Lahore Fort'));
    expect(items.firstWhere((i) => i.kind == 'start').isHotel, isTrue);
    expect(items.first.place?.name, 'Bhera Rest Area');
  });

  test('plans without named places still load', () {
    final it = Itinerary.fromJson(samplePlan());
    expect(it.hotelPick, isNull);
    expect(it.dayPlans.first.items.every((i) => i.place == null && i.mealCost == 0), isTrue);
  });

  testWidgets('timeline shows the lunch place, the road trip meal and the hotel', (tester) async {
    await openPlan(tester, namedPlan());
    expect(find.text('Lunch at Butt Karahi'), findsOneWidget);
    expect(find.text('Rs 1,400 · est.  ·  0.4 km from Lahore Fort'), findsOneWidget);
    expect(find.text('Bhera Rest Area  ·  Rs 1,400 · est.  ·  in Bahawalpur'), findsOneWidget);
    expect(find.text('Hotel Crown Inn'), findsOneWidget);
    expect(find.text('Dinner at Tikka House'), findsOneWidget);
    expect(find.text('Rs 1,600 · est.  ·  0.3 km from Badshahi Mosque'), findsOneWidget);
    expect(find.text('Rs 14,000 / night · est.  ·  0.6 km'.split('  ·  ').first), findsOneWidget);
  });

  test('the PDF builds with named places', () async {
    final bytes = await buildTripPdf(Itinerary.fromJson(namedPlan()), fontsOnly(), compress: false);
    expect(pageCount(bytes), greaterThanOrEqualTo(1));
  });
}
