import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/location.dart';
import 'package:qissago/screens/chat_screen.dart';

import 'helpers.dart';

void main() {
  late List<Map<String, dynamic>> started, sent;

  Future<void> open(WidgetTester tester, Future<Point?> Function() where) async {
    setScreen(tester, 500, 900);
    started = [];
    sent = [];
    final state = await signedIn(client: fakeBackend(chatSent: sent, chatStarted: started));
    locate = where;
    await tester.pumpWidget(appWith(state, const ChatScreen()));
    await tester.pumpAndSettle();
  }

  Future<void> answer(WidgetTester tester) async {
    await tester.tap(find.text('Lahore'));
    await tester.pumpAndSettle();
  }

  testWidgets('device location goes with the chat start', (tester) async {
    await open(tester, () async => (lat: 33.69, lon: 73.05));
    expect(started.single, {'current_lat': 33.69, 'current_lon': 73.05});
    await answer(tester);
    expect(sent.single['text'], 'Lahore');
    expect(sent.single.containsKey('patch'), isFalse); // already known
  });

  testWidgets('no location when permission is denied', (tester) async {
    await open(tester, () async => null);
    expect(started.single, isEmpty);
    await answer(tester);
    expect(sent.single.containsKey('patch'), isFalse);
  });

  testWidgets('a slow location starts the chat without it and goes with the next answer', (tester) async {
    final later = Completer<Point?>();
    await open(tester, () => later.future);
    await tester.pump(const Duration(seconds: 7));
    await tester.pumpAndSettle();
    expect(started.single, isEmpty);
    later.complete((lat: 33.69, lon: 73.05));
    await tester.pumpAndSettle();
    await answer(tester);
    expect(sent.single['patch'], {'current_lat': 33.69, 'current_lon': 73.05, 'current_city': 'islamabad'});
  });
}
