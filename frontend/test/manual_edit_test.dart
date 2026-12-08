import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/api.dart';
import 'package:qissago/core/models.dart';
import 'package:qissago/widgets/manual_edit.dart';

void main() {
  testWidgets('buttons send the same changes the planner understands', (tester) async {
    final sent = <ReplanChoice>[];
    final typed = <String>[];
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: ManualEdit(
          day: 2,
          dayCount: 3,
          stops: [
            PlanItem.fromJson({'kind': 'stop', 'id': 'lhr_fort', 'name': 'Lahore Fort', 'start': '09:00'})
          ],
          enabled: true,
          onChange: sent.add,
          onText: typed.add,
        ),
      ),
    ));

    await tester.tap(find.text('Remove stop'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Lahore Fort'));
    await tester.pumpAndSettle();
    expect(sent.single.changes.single, {'kind': 'remove', 'place_id': 'lhr_fort', 'day': 2});

    await tester.tap(find.text('People'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), '5');
    await tester.tap(find.text('Preview'));
    await tester.pumpAndSettle();
    expect(sent.last.changes.single, {
      'kind': 'trip_settings',
      'trip': {'group_size': 5}
    });

    await tester.tap(find.text('Add place'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), 'museum');
    await tester.tap(find.text('Preview'));
    await tester.pumpAndSettle();
    expect(typed, ['add museum on day 2']);
  });
}
