import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:qissago/core/api.dart';
import 'package:qissago/core/heritage_models.dart';
import 'package:qissago/core/models.dart';
import 'package:qissago/core/narration_player.dart';
import 'package:qissago/screens/narration/place_screen.dart';
import 'package:qissago/screens/narration/player_screens.dart';
import 'package:qissago/screens/narration/trails_screen.dart';
import 'package:qissago/screens/narration/voice_picker.dart';
import 'package:qissago/screens/plan_detail_screen.dart';

import 'helpers.dart';
import 'models_test.dart' show samplePlan;

/// [fakeBackend] that also records every URL it was asked for.
http.Client recording(List<Uri> seen) {
  final inner = fakeBackend();
  return MockClient((req) async {
    seen.add(req.url);
    return req.method == 'POST' ? inner.post(req.url, headers: req.headers) : inner.get(req.url, headers: req.headers);
  });
}

Future<(NarrationPlayer, FakeAudioEngine, List<Uri>)> newPlayer() async {
  final seen = <Uri>[];
  final state = await signedIn(client: recording(seen));
  final engine = FakeAudioEngine();
  final player = NarrationPlayer(state.api, engine: engine);
  await player.loadVoices();
  return (player, engine, seen);
}

void main() {
  group('models', () {
    test('a place, its chapters and their audio are read', () {
      final p = PlaceDetail.fromJson(testPlaceDetail('george'));
      expect(p.trailTitle, 'The Lahore Trail');
      expect(p.chapters.map((c) => c.audio.isReady), [true, false]);
      final c = ChapterDetail.fromJson(testChapter('wall', 'heart'));
      expect(c.scriptVersion, 2);
      expect(c.audio.segments.first, (400, 4000));
      expect(c.references.single.licence, 'CC BY-SA 4.0');
    });

    test('voices know which are available', () {
      final v = VoiceList.fromJson(testVoices);
      expect(v.voices.where((x) => x.gender == 'male').single.name, 'George');
      expect(v.byId('emma')!.available, false);
    });
  });

  test('API asks for the voice and encodes ids', () async {
    final seen = <Uri>[];
    final api = ApiClient(tokenProvider: () => 't1', client: recording(seen));
    await api.heritagePlace('lhr_fort', voice: 'george');
    await api.chapter('lahore_fort', 'wall');
    final pending = await api.requestAudio('lahore_fort', 'wall', voice: 'emma');
    expect(seen[0].path, '/api/v1/heritage/places/lhr_fort');
    expect(seen[0].queryParameters, {'voice': 'george'});
    expect(seen[1].query, '');
    expect(seen[2].path, '/api/v1/heritage/places/lahore_fort/chapters/wall/audio');
    expect(pending.isQueued, true);
  });

  group('player', () {
    test('plays a place chapter by chapter', () async {
      final (player, engine, _) = await newPlayer();
      await player.playPlace(PlaceDetail.fromJson(testPlaceDetail('heart')));
      expect(player.current!.id, 'gate');
      expect(engine.loaded.last, endsWith('/static/audio/gate-heart.mp3'));
      expect(player.playing && engine.playing, true);

      engine.finish(); // the first chapter ends: the next one starts by itself
      await Future<void>.delayed(Duration.zero);
      await Future<void>.delayed(Duration.zero);
      expect(player.current!.id, 'wall');
      expect(engine.loaded.last, endsWith('/static/audio/wall-heart.mp3'));
      expect(player.hasNext, false);

      await player.togglePlay();
      expect(player.playing || engine.playing, false);
      await player.previous(); // near the start: goes back a chapter
      expect(player.current!.id, 'gate');
      engine.moveTo(const Duration(seconds: 10));
      await Future<void>.delayed(Duration.zero);
      await player.previous(); // later on: restarts this chapter
      expect(player.current!.id, 'gate');
      expect(engine.seeks.last, Duration.zero);
    });

    test('knows which sentence is being spoken', () async {
      final (player, engine, _) = await newPlayer();
      await player.playPlace(PlaceDetail.fromJson(testPlaceDetail('heart')));
      engine.moveTo(const Duration(milliseconds: 13000));
      await Future<void>.delayed(Duration.zero);
      expect(player.sentenceIndex, 2);
      expect(player.progress, closeTo(13 / 30, 0.001));
    });

    test('changing narrator keeps the chapter and the sentence', () async {
      final (player, engine, _) = await newPlayer();
      await player.playPlace(PlaceDetail.fromJson(testPlaceDetail('heart')));
      engine.moveTo(const Duration(milliseconds: 6000)); // second sentence
      await Future<void>.delayed(Duration.zero);
      await player.setVoice('george');
      expect(player.voiceId, 'george');
      expect(player.current!.id, 'gate');
      expect(engine.loaded.last, endsWith('/static/audio/gate-george.mp3'));
      expect(engine.seeks.last, const Duration(milliseconds: 4500));
      expect(player.playing, true);
    });

    test('audio missing in a voice is reported, not faked, and can be requested', () async {
      final (player, engine, seen) = await newPlayer();
      await player.setVoice('george');
      await player.playPlace(PlaceDetail.fromJson(testPlaceDetail('george')), start: 1);
      expect(player.chapter!.audio.isReady, false);
      expect(player.problem, contains('not been recorded'));
      expect(player.playing, false);
      expect(engine.loaded, isEmpty);
      await player.togglePlay(); // nothing to play
      expect(engine.playing, false);

      await player.requestCurrentAudio();
      expect(seen.last.path, endsWith('/chapters/wall/audio'));
      expect(player.problem, contains('requested'));
    });
  });

  testWidgets('trails screen shows trails, places and the narrator', (tester) async {
    setScreen(tester, 420, 1600);
    final state = await signedIn();
    await tester.pumpWidget(appWith(state, const TrailsScreen()));
    await tester.pumpAndSettle();
    expect(find.text('The Lahore Trail'), findsOneWidget);
    expect(find.text('Lahore Fort'), findsOneWidget);
    expect(find.text('Narrator: Heart'), findsOneWidget);
    expect(find.text('More stories across Pakistan'), findsOneWidget);

    await tester.tap(find.text('Lahore Fort'));
    await tester.pumpAndSettle();
    expect(find.byType(PlaceScreen), findsOneWidget);
  });

  testWidgets('place screen lists chapters with their status in the chosen voice', (tester) async {
    setScreen(tester, 420, 1400);
    final state = await signedIn();
    final player = NarrationPlayer(state.api, engine: FakeAudioEngine());
    await player.loadVoices();
    await player.setVoice('george');
    await tester.pumpWidget(appWith(state, const PlaceScreen(placeId: 'lahore_fort'), player: player));
    await tester.pumpAndSettle();

    expect(find.text('Alamgiri Gate'), findsOneWidget);
    expect(find.text('0:30'), findsOneWidget); // recorded in George's voice
    expect(find.text("Not recorded in George's voice yet"), findsOneWidget);
    expect(find.text('Photograph: A. Photographer'), findsOneWidget);

    await tester.tap(find.text('Play from the beginning'));
    await tester.pumpAndSettle();
    expect(find.byType(NowPlayingScreen), findsOneWidget);
    expect(find.text('Jahangir ordered the Picture Wall.'), findsOneWidget);
    expect(find.textContaining('Lahore Fort · Wikipedia · CC BY-SA 4.0'), findsOneWidget);
    expect(find.byTooltip('Pause'), findsOneWidget);

    await tester.tap(find.byTooltip('Next chapter'));
    await tester.pumpAndSettle();
    expect(find.text("This chapter has not been recorded in this narrator's voice yet."), findsOneWidget);
    expect(find.text('Ask for this recording'), findsOneWidget);
  });

  testWidgets('on a phone the story and its sources show even before the audio exists', (tester) async {
    setScreen(tester, 390, 760);
    final state = await signedIn();
    final player = NarrationPlayer(state.api, engine: FakeAudioEngine());
    await player.loadVoices();
    await player.setVoice('george');
    await player.playPlace(PlaceDetail.fromJson(testPlaceDetail('george')), start: 1); // not recorded for George
    await tester.pumpWidget(appWith(state, const NowPlayingScreen(), player: player));
    await tester.pumpAndSettle();

    expect(find.text("This chapter has not been recorded in this narrator's voice yet."), findsOneWidget);
    final story = find.text('Jahangir ordered the Picture Wall.');
    await tester.scrollUntilVisible(story, 200, scrollable: find.byType(Scrollable).first);
    expect(story.hitTestable(), findsOneWidget);
    final sources = find.textContaining('CC BY-SA 4.0');
    await tester.scrollUntilVisible(sources, 200, scrollable: find.byType(Scrollable).first);
    await tester.ensureVisible(sources);
    await tester.pumpAndSettle();
    expect(sources.hitTestable(), findsOneWidget);
  });

  testWidgets('voice picker separates female and male voices and previews them', (tester) async {
    setScreen(tester, 420, 1000);
    final state = await signedIn();
    final engine = FakeAudioEngine();
    createAudioEngine = () => engine;
    final player = NarrationPlayer(state.api, engine: FakeAudioEngine());
    await tester.pumpWidget(appWith(state, Builder(builder: (c) {
      return Scaffold(body: TextButton(onPressed: () => showVoicePicker(c), child: const Text('open')));
    }), player: player));
    await tester.tap(find.text('open'));
    await tester.pumpAndSettle();

    expect(find.text('Heart'), findsOneWidget);
    expect(find.text('Your narrator'), findsOneWidget);
    expect(find.text('Emma'), findsNothing); // not every story is recorded in Emma's voice: not offered
    await tester.tap(find.byTooltip('Preview Heart'));
    await tester.pumpAndSettle();
    expect(engine.loaded.single, endsWith('/static/audio/previews/heart.mp3'));

    await tester.tap(find.text('Male voices'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('George'));
    await tester.pumpAndSettle();
    expect(player.voiceId, 'george');
    expect(find.byType(VoicePicker), findsNothing);
  });

  testWidgets('the stop sheet opens the place narration', (tester) async {
    setScreen(tester, 400, 1200);
    final j = samplePlan()..['image'] = '';
    (((j['plan']['days'] as List).first['items'] as List).first as Map)['description'] = 'Lahore Fort is a citadel.';
    final state = await signedIn();
    await state.setShow('map', false);
    await tester.pumpWidget(appWith(state, PlanDetailScreen(itinerary: Itinerary.fromJson(j))));
    await tester.pumpAndSettle();

    await tester.scrollUntilVisible(find.text('Lahore Fort'), 300, scrollable: find.byType(Scrollable).first);
    await tester.tap(find.text('Lahore Fort'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Listen to its story'));
    await tester.pumpAndSettle();
    expect(find.byType(PlaceScreen), findsOneWidget);
    expect(find.text('Alamgiri Gate'), findsOneWidget);
  });
}
