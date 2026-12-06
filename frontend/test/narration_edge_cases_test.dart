// Edge cases for the narration player and screens: boundaries, missing data and failures.
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:qissago/core/heritage_models.dart';
import 'package:qissago/core/narration_player.dart';
import 'package:qissago/screens/narration/trails_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'helpers.dart';

/// [fakeBackend], except the listed paths answer with [status] (and an error body).
http.Client failing(Set<String> paths, {int status = 500}) {
  final inner = fakeBackend();
  return MockClient((req) async {
    final path = req.url.path.replaceFirst('/api/v1', '');
    if (paths.any(path.startsWith)) {
      return http.Response(jsonEncode({'detail': 'Server error'}), status);
    }
    return req.method == 'POST' ? inner.post(req.url, headers: req.headers) : inner.get(req.url, headers: req.headers);
  });
}

Future<(NarrationPlayer, FakeAudioEngine)> player({http.Client? client}) async {
  final state = await signedIn(client: client);
  final engine = FakeAudioEngine();
  final p = NarrationPlayer(state.api, engine: engine);
  await p.loadVoices();
  return (p, engine);
}

PlaceDetail fort([String voice = 'heart']) => PlaceDetail.fromJson(testPlaceDetail(voice));

void main() {
  test('next at the last chapter and previous at the first stay put', () async {
    final (p, engine) = await player();
    await p.playPlace(fort(), start: 1);
    await p.next(); // already the last chapter
    expect(p.current!.id, 'wall');
    await p.playChapterAt(0);
    await p.previous(); // first chapter, at its start: restarts it
    expect(p.current!.id, 'gate');
    expect(engine.seeks.last, Duration.zero);
  });

  test('out-of-range chapter numbers are ignored', () async {
    final (p, _) = await player();
    await p.playPlace(fort());
    await p.playChapterAt(99);
    await p.playChapterAt(-1);
    expect(p.current!.id, 'gate');
  });

  test('a place with no chapters plays nothing', () async {
    final (p, engine) = await player();
    final empty = PlaceDetail.fromJson({...testPlaceDetail('heart'), 'chapters': <dynamic>[]});
    await p.playPlace(empty);
    expect(p.active, false);
    expect(engine.loaded, isEmpty);
  });

  test('controls do nothing when there is no audio', () async {
    final (p, engine) = await player();
    await p.setVoice('george');
    await p.playPlace(fort('george'), start: 1); // not recorded for George
    await p.togglePlay();
    await p.seekTo(0.5);
    await p.replay();
    expect(engine.playing, false);
    expect(engine.seeks, isEmpty);
    expect(p.sentenceIndex, -1); // no timings without audio
    expect(p.progress, 0);
  });

  test('a server error while loading a chapter is reported, not a crash', () async {
    final (p, engine) = await player(client: failing({'/heritage/places/lahore_fort/chapters'}));
    await p.playPlace(fort());
    expect(p.problem, contains('Could not load this chapter'));
    expect(p.loading, false);
    expect(p.playing, false);
    expect(engine.loaded, isEmpty);
  });

  test('choosing the narrator already selected changes nothing', () async {
    final (p, engine) = await player();
    await p.playPlace(fort());
    final loads = engine.loaded.length;
    await p.setVoice('heart');
    expect(engine.loaded.length, loads);
    expect(p.playing, true);
  });

  test('a saved narrator that is no longer offered falls back to the default', () async {
    final state = await signedIn();
    SharedPreferences.setMockInitialValues({NarrationPlayer.voiceKey: 'fenrir'});
    final p = NarrationPlayer(state.api, engine: FakeAudioEngine());
    await p.restoreVoice();
    expect(p.voiceId, 'fenrir');
    await p.loadVoices();
    expect(p.voiceId, 'heart');
    expect(p.voice!.name, 'Heart');
  });

  test('the last chapter ending stops at the end instead of looping', () async {
    final (p, engine) = await player();
    await p.playPlace(fort(), start: 1);
    engine.finish();
    await Future<void>.delayed(Duration.zero);
    expect(p.current!.id, 'wall');
    expect(p.playing, false);
    expect(p.progress, 1);
  });

  test('audio JSON with missing fields is read safely', () {
    final a = AudioInfo.fromJson(<String, dynamic>{});
    expect(a.isReady, false);
    expect(a.segments, isEmpty);
    final c = ChapterDetail.fromJson(<String, dynamic>{'id': 'x', 'script': null});
    expect(c.hasScript, false);
    expect(c.sentences, isEmpty);
    expect(VoiceList.fromJson(<String, dynamic>{}).voices, isEmpty);
  });

  testWidgets('trails screen shows a retry on a server error and recovers', (tester) async {
    setScreen(tester, 420, 1000);
    var fail = true;
    final inner = fakeBackend();
    final client = MockClient((req) async {
      if (fail && req.url.path.endsWith('/heritage/trails')) return http.Response('{"detail":"Server error"}', 500);
      return inner.get(req.url, headers: req.headers);
    });
    final state = await signedIn(client: client);
    await tester.pumpWidget(appWith(state, const TrailsScreen()));
    await tester.pumpAndSettle();
    expect(find.text('Retry'), findsOneWidget);
    expect(find.text('The Lahore Trail'), findsNothing);

    fail = false;
    await tester.tap(find.text('Retry'));
    await tester.pumpAndSettle();
    expect(find.text('The Lahore Trail'), findsOneWidget);
  });

  testWidgets('without other places the "More stories" section is left out', (tester) async {
    setScreen(tester, 420, 1600);
    final inner = fakeBackend();
    final client = MockClient((req) async {
      if (req.url.path.endsWith('/heritage/places')) return http.Response('[]', 200);
      return inner.get(req.url, headers: req.headers);
    });
    final state = await signedIn(client: client);
    await tester.pumpWidget(appWith(state, const TrailsScreen()));
    await tester.pumpAndSettle();
    expect(find.text('The Lahore Trail'), findsOneWidget);
    expect(find.text('More stories across Pakistan'), findsNothing);
  });
}
