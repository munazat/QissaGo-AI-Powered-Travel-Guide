// Narration screens fit on phones: no overflow at small and common phone sizes, or on a tablet.
// Flutter reports any layout overflow as a test failure, so each screen is pumped at each size.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/heritage_models.dart';
import 'package:qissago/core/narration_player.dart';
import 'package:qissago/screens/narration/place_screen.dart';
import 'package:qissago/screens/narration/player_screens.dart';
import 'package:qissago/screens/narration/trails_screen.dart';
import 'package:qissago/screens/narration/voice_picker.dart';

import 'helpers.dart';

const sizes = <String, Size>{
  'small phone 320x568': Size(320, 568),
  'phone 360x640': Size(360, 640),
  'phone 390x844': Size(390, 844),
  'landscape phone 740x360': Size(740, 360),
  'tablet 768x1024': Size(768, 1024),
};

Future<NarrationPlayer> playing(dynamic state, {String voice = 'heart', int start = 0}) async {
  final p = NarrationPlayer(state.api, engine: FakeAudioEngine());
  await p.loadVoices();
  await p.setVoice(voice);
  await p.playPlace(PlaceDetail.fromJson(testPlaceDetail(voice)), start: start);
  return p;
}

void main() {
  for (final entry in sizes.entries) {
    final size = entry.value;
    group(entry.key, () {
      testWidgets('trails screen fits', (tester) async {
        setScreen(tester, size.width, size.height);
        final state = await signedIn();
        await tester.pumpWidget(appWith(state, const TrailsScreen()));
        await tester.pumpAndSettle();
        expect(find.text('Stories in stone'), findsOneWidget);
        await tester.drag(find.byType(CustomScrollView), const Offset(0, -1500));
        await tester.pumpAndSettle();
        expect(tester.takeException(), isNull);
      });

      testWidgets('place screen fits, with the mini player', (tester) async {
        setScreen(tester, size.width, size.height);
        final state = await signedIn();
        final player = await playing(state);
        await tester.pumpWidget(appWith(state, const PlaceScreen(placeId: 'lahore_fort'), player: player));
        await tester.pumpAndSettle();
        await tester.drag(find.byType(CustomScrollView), const Offset(0, -1500));
        await tester.pumpAndSettle();
        expect(find.byType(MiniPlayer), findsOneWidget);
        expect(tester.takeException(), isNull);
      });

      testWidgets('player fits, playing and with no audio in the voice', (tester) async {
        setScreen(tester, size.width, size.height);
        final state = await signedIn();
        final player = await playing(state);
        await tester.pumpWidget(appWith(state, const NowPlayingScreen(), player: player));
        await tester.pumpAndSettle();
        expect(find.byTooltip('Pause'), findsOneWidget);
        // A chapter not recorded in this voice shows a message box as well.
        await player.setVoice('george');
        await player.playChapterAt(1);
        await tester.pumpAndSettle();
        expect(find.text('Ask for this recording'), findsOneWidget);
        expect(tester.takeException(), isNull);
      });

      testWidgets('narrator picker fits', (tester) async {
        setScreen(tester, size.width, size.height);
        final state = await signedIn();
        final player = NarrationPlayer(state.api, engine: FakeAudioEngine());
        await tester.pumpWidget(appWith(state, Builder(builder: (c) {
          return Scaffold(body: TextButton(onPressed: () => showVoicePicker(c), child: const Text('open')));
        }), player: player));
        await tester.tap(find.text('open'));
        await tester.pumpAndSettle();
        expect(find.text('Choose your narrator'), findsOneWidget);
        await tester.tap(find.text('Male voices'));
        await tester.pumpAndSettle();
        expect(tester.takeException(), isNull);
      });
    });
  }
}
