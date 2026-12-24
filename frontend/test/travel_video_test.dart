// Travel videos (FR-V1, FR-V2): choosing a style, following the video and its errors.
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:qissago/core/models.dart';
import 'package:qissago/core/travel_video.dart';
import 'package:qissago/screens/travel_video_screen.dart';

import 'helpers.dart';
import 'models_test.dart' show samplePlan;

final templates = [
  {
    'id': 'highlights',
    'name': 'Highlight reel',
    'description': 'A quick, upright reel.',
    'orientation': 'portrait',
    'seconds_per_stop': 3.5,
    'max_stops': 10,
    'estimated_seconds': 34,
  },
  {
    'id': 'story',
    'name': 'Story',
    'description': 'Slower.',
    'orientation': 'landscape',
    'seconds_per_stop': 7,
    'max_stops': 8,
    'estimated_seconds': 64,
  },
];

Map<String, dynamic> job(String status, {double progress = 0, String error = '', String template = 'story'}) => {
      'id': 'job1',
      'itinerary_id': 'it1',
      'template_id': template,
      'template_name': template == 'story' ? 'Story' : 'Highlight reel',
      'status': status,
      'progress': progress,
      'error': error,
      'duration_sec': status == 'done' ? 64.0 : 0,
      'size_bytes': status == 'done' ? 3 * 1024 * 1024 : 0,
      'created_at': '2026-12-25T10:00:00Z',
      'finished_at': null,
      'download_url': status == 'done' ? '/api/v1/video/jobs/job1/file?key=abc' : null,
      'captions': [],
    };

http.Client backend({
  List<Map<String, dynamic>> existing = const [],
  List<Map<String, dynamic>> polls = const [],
  int startStatus = 202,
  List<String>? started,
}) {
  final inner = fakeBackend();
  var poll = 0;
  return MockClient((req) async {
    final path = req.url.path.replaceFirst('/api/v1', '');
    if (path == '/video/templates') return http.Response(jsonEncode(templates), 200);
    if (path.endsWith('/videos')) return http.Response(jsonEncode(existing), 200);
    if (path.endsWith('/video') && req.method == 'POST') {
      started?.add((jsonDecode(req.body) as Map)['template_id'] as String);
      if (startStatus != 202) {
        return http.Response(
            jsonEncode(
                {'detail': 'Another video of yours is still being made. Wait for it to finish, then try again.'}),
            startStatus);
      }
      return http.Response(jsonEncode(job('queued')), 202);
    }
    if (path == '/video/jobs/job1') {
      final reply = polls.isEmpty ? job('queued') : polls[poll < polls.length ? poll : polls.length - 1];
      poll++;
      return http.Response(jsonEncode(reply), 200);
    }
    return req.method == 'POST'
        ? inner.post(req.url, headers: req.headers, body: req.body)
        : inner.get(req.url, headers: req.headers);
  });
}

Future<void> open(WidgetTester tester, http.Client client, {Duration poll = const Duration(milliseconds: 100)}) async {
  final state = await signedIn(client: client);
  final trip = Itinerary.fromJson(samplePlan()..['id'] = 'it1');
  await tester.pumpWidget(appWith(state, TravelVideoScreen(itinerary: trip, pollEvery: poll)));
  await tester.pumpAndSettle();
}

void main() {
  test('a finished video gives a link to play and to save, with its length and size', () {
    final v = TravelVideo.fromJson(job('done'));
    expect(v.ready, isTrue);
    expect(v.playUrl, endsWith('/api/v1/video/jobs/job1/file?key=abc'));
    expect(v.downloadUrl, endsWith('key=abc&download=true'));
    expect(v.details, '1 min 4 s · 3.0 MB');
    final working = TravelVideo.fromJson(job('rendering', progress: 0.42));
    expect(working.working, isTrue);
    expect(working.playUrl, isEmpty);
    expect(working.stage, 'Making your video… 42%');
    expect(TravelVideo.fromJson(job('rendering', progress: 1)).stage, endsWith('99%'));
    expect(VideoTemplate.fromJson(templates.first).shape, 'Upright, for phones');
  });

  testWidgets('styles are listed with their length and the first is chosen', (tester) async {
    await open(tester, backend());
    expect(find.text('Highlight reel'), findsOneWidget);
    expect(find.text('Upright, for phones · about 34 s'), findsOneWidget);
    expect(find.text('Wide, for screens · about 64 s'), findsOneWidget);
    expect(find.byIcon(Icons.radio_button_checked), findsOneWidget);
  });

  testWidgets('making a video follows its progress until it is ready', (tester) async {
    final started = <String>[];
    await open(
        tester,
        backend(started: started, polls: [
          job('rendering', progress: 0.5),
          job('done'),
        ]));
    await tester.tap(find.text('Story'));
    await tester.pump();
    await tester.tap(find.text('Make video'));
    await tester.pump();
    await tester.pump();
    expect(started, ['story']);
    expect(find.text('Waiting to start…'), findsWidgets);
    expect(find.text('Making a video…'), findsOneWidget); // the button waits too
    await tester.pump(const Duration(milliseconds: 120));
    await tester.pump();
    expect(find.text('Making your video… 50%'), findsWidgets);
    await tester.pump(const Duration(milliseconds: 120));
    await tester.pump();
    expect(find.text('Play'), findsOneWidget);
    expect(find.text('Download'), findsOneWidget);
    expect(find.text('1 min 4 s · 3.0 MB'), findsWidgets);
    expect(find.text('Make video'), findsOneWidget);
  });

  testWidgets('a video still being made is picked up again when the screen opens', (tester) async {
    await open(tester, backend(existing: [job('rendering', progress: 0.3)], polls: [job('done')]),
        poll: const Duration(seconds: 5));
    expect(find.text('Making your video… 30%'), findsWidgets);
    await tester.pump(const Duration(seconds: 5));
    await tester.pump();
    expect(find.text('Play'), findsOneWidget);
  });

  testWidgets('a failed video says why and another can be made', (tester) async {
    await open(tester, backend(existing: [job('failed', error: 'The video could not be encoded: disk full')]));
    expect(find.text('The video could not be encoded: disk full'), findsOneWidget);
    final button = tester.widget<FilledButton>(
        find.ancestor(of: find.text('Make video'), matching: find.byWidgetPredicate((w) => w is FilledButton)));
    expect(button.onPressed, isNotNull);
  });

  testWidgets('when another video is being made the server reason is shown', (tester) async {
    await open(tester, backend(startStatus: 409));
    await tester.tap(find.text('Make video'));
    await tester.pumpAndSettle();
    expect(find.textContaining('still being made'), findsOneWidget);
  });
}
