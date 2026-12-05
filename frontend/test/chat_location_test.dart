import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/location.dart';
import 'package:qissago/screens/chat_screen.dart';

import 'helpers.dart';

void main() {
  Future<List<Map<String, dynamic>>> answerFirstQuestion(WidgetTester tester, Future<Point?> Function() where) async {
    setScreen(tester, 500, 900);
    final sent = <Map<String, dynamic>>[];
    final state = await signedIn(client: fakeBackend(chatSent: sent));
    locate = where;
    await tester.pumpWidget(appWith(state, const ChatScreen()));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Lahore'));
    await tester.pumpAndSettle();
    return sent;
  }

  testWidgets('device location goes with the first answer', (tester) async {
    final sent = await answerFirstQuestion(tester, () async => (lat: 33.69, lon: 73.05));
    expect(sent.single['text'], 'Lahore');
    expect(sent.single['patch'], {'current_lat': 33.69, 'current_lon': 73.05, 'current_city': 'islamabad'});
  });

  testWidgets('no location when permission is denied', (tester) async {
    final sent = await answerFirstQuestion(tester, () async => null);
    expect(sent.single['text'], 'Lahore');
    expect(sent.single.containsKey('patch'), isFalse);
  });
}
