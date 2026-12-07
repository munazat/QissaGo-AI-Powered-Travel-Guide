import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:qissago/core/app_state.dart';
import 'package:qissago/core/location.dart';
import 'package:qissago/core/narration_player.dart';
import 'package:qissago/theme.dart';
import 'package:qissago/widgets/media.dart';
import 'package:shared_preferences/shared_preferences.dart';

const testUser = {'id': 1, 'name': 'Ayesha Khan', 'email': 'ayesha@example.com'};

const testMeta = {
  'cities': [
    {'id': 'lahore', 'name': 'Lahore', 'province': 'Punjab', 'image': '', 'description': '', 'places': 28},
    {'id': 'karachi', 'name': 'Karachi', 'province': 'Sindh', 'image': '', 'description': '', 'places': 27},
  ],
  'interests': [
    {'id': 'history', 'label': 'History'},
  ],
  'needs': [
    {'id': 'no_stay', 'label': 'No hotel'},
  ],
};

// ----------------------------------------------------------------------------- narration fixtures

Map<String, dynamic> testAudio(String url, {int ms = 30000}) => {
      'status': 'ready',
      'url': url,
      'duration_ms': ms,
      'segments': [
        {'start_ms': 400, 'end_ms': 4000},
        {'start_ms': 4500, 'end_ms': 12000},
        {'start_ms': 12500, 'end_ms': 20000},
      ],
    };

const notGenerated = {'status': 'not_generated', 'url': '', 'duration_ms': 0, 'segments': []};

Map<String, dynamic> testVoice(String id, String name, String gender, {bool available = true}) => {
      'id': id,
      'name': name,
      'provider': 'kokoro',
      'gender': gender,
      'accent': 'British',
      'grade': 'B',
      'characteristics': ['calm'],
      'style': '$name style',
      'reviewed': false,
      'available': available,
      'preview': available ? testAudio('/static/audio/previews/$id.mp3', ms: 10000) : notGenerated,
    };

final testVoices = {
  'default_voice': 'heart',
  'voices': [
    testVoice('heart', 'Heart', 'female'),
    testVoice('emma', 'Emma', 'female', available: false),
    testVoice('george', 'George', 'male'),
  ],
  'providers': <String, dynamic>{},
};

Map<String, dynamic> testPlaceSummary(String id, String title, {int chapters = 2}) => {
      'id': id,
      'title': title,
      'location': 'Lahore, Punjab',
      'intro': '$title is a citadel in Lahore.',
      'image': '',
      'image_credit': 'A. Photographer',
      'trail_id': 'lahore',
      'chapter_count': chapters,
    };

/// Chapter 1 exists in every voice; chapter 2 only in Heart's voice.
Map<String, dynamic> testChapterAudio(String chapter, String voice) =>
    chapter == 'gate' || voice == 'heart' ? testAudio('/static/audio/$chapter-$voice.mp3') : notGenerated;

Map<String, dynamic> testPlaceDetail(String voice) => {
      ...testPlaceSummary('lahore_fort', 'Lahore Fort'),
      'trail_title': 'The Lahore Trail',
      'chapters': [
        {
          'id': 'gate',
          'title': 'Alamgiri Gate',
          'has_script': true,
          'script_version': 1,
          'audio': testChapterAudio('gate', voice)
        },
        {
          'id': 'wall',
          'title': 'The Picture Wall',
          'has_script': true,
          'script_version': 2,
          'audio': testChapterAudio('wall', voice)
        },
      ],
    };

Map<String, dynamic> testChapter(String chapter, String voice) => {
      'place_id': 'lahore_fort',
      'place_title': 'Lahore Fort',
      'id': chapter,
      'title': chapter == 'gate' ? 'Alamgiri Gate' : 'The Picture Wall',
      'voice': testVoice(voice, voice, 'female'),
      'script': {
        'version': chapter == 'gate' ? 1 : 2,
        'status': 'draft',
        'generated_by': 'qwen2.5:3b',
        'written_on': '2026-12-05',
        'sentences': [
          {'text': 'Stop here for a moment, and listen.', 'origin': 'model', 'role': 'hook'},
          {'text': 'Jahangir ordered the Picture Wall.', 'origin': 'model', 'role': 'fact'},
          {'text': 'Remember what you have heard here.', 'origin': 'persona', 'role': 'closing'},
        ],
        'references': [
          {
            'title': 'Lahore Fort',
            'url': 'https://en.wikipedia.org/wiki/Lahore_Fort',
            'revision': 1,
            'licence': 'CC BY-SA 4.0'
          }
        ],
      },
      'audio': testChapterAudio(chapter, voice),
    };

/// Plays nothing; records what it was asked to do.
class FakeAudioEngine implements AudioEngine {
  final loaded = <String>[];
  final seeks = <Duration>[];
  bool playing = false;
  int stops = 0;
  final _positions = StreamController<Duration>.broadcast();
  final _done = StreamController<void>.broadcast();

  void finish() => _done.add(null);
  void moveTo(Duration d) => _positions.add(d);

  @override
  Stream<Duration> get positions => _positions.stream;
  @override
  Stream<void> get completions => _done.stream;
  @override
  Future<Duration?> load(String url) async {
    loaded.add(url);
    return const Duration(seconds: 30);
  }

  @override
  Future<void> play() async => playing = true;
  @override
  Future<void> pause() async => playing = false;
  @override
  Future<void> seek(Duration to) async => seeks.add(to);
  @override
  Future<void> stop() async {
    playing = false;
    stops++;
  }

  @override
  Future<void> dispose() async {}
}

/// Answers the API calls the app makes, without a server.
http.Client fakeBackend({
  List<Map<String, dynamic>> saved = const [],
  List<Map<String, dynamic>> recent = const [],
  String chatAwaiting = 'city',
  List<Map<String, dynamic>>? generated,
  List<Map<String, dynamic>>? chatSent,
  List<Map<String, dynamic>>? chatStarted,
}) {
  return MockClient((req) async {
    final path = req.url.path.replaceFirst('/api/v1', '');
    Object? body;
    if (path == '/auth/login') {
      body = {'token': 't1', 'user': testUser};
    } else if (path == '/auth/forgot-password') {
      body = {'detail': 'sent'};
    } else if (path == '/auth/reset-password') {
      final code = (jsonDecode(req.body) as Map)['code'];
      if (code != '123456') return http.Response(jsonEncode({'detail': 'Invalid code'}), 400);
      body = {'detail': 'Password updated'};
    } else if (path == '/auth/me') {
      body = testUser;
    } else if (path == '/meta') {
      body = testMeta;
    } else if (path == '/itineraries') {
      body = saved;
    } else if (path == '/itineraries/recent') {
      body = recent;
    } else if (path == '/itineraries/generate') {
      generated?.add(jsonDecode(req.body) as Map<String, dynamic>);
      body = {'batch_id': 'b1', 'itineraries': [], 'trace': [], 'weather_source': 'seasonal'};
    } else if (path == '/location/resolve') {
      body = {'city_id': 'islamabad', 'city_name': 'Islamabad', 'in_city': true};
    } else if (path == '/chat/sessions/s1/messages') {
      chatSent?.add(jsonDecode(req.body) as Map<String, dynamic>);
      body = {
        'session_id': 's1',
        'reply': 'How many days?',
        'suggestions': ['2 days'],
        'awaiting': 'days',
        'ready': false,
        'action': '',
        'preferences': <String, dynamic>{},
      };
    } else if (path == '/narration/voices') {
      body = testVoices;
    } else if (path == '/heritage/trails') {
      body = [
        {
          'id': 'lahore',
          'title': 'The Lahore Trail',
          'region': 'Punjab',
          'tagline': 'Mughal courts.',
          'places': [testPlaceSummary('lahore_fort', 'Lahore Fort')],
        }
      ];
    } else if (path == '/heritage/places') {
      body = [
        {...testPlaceSummary('lhr_minar', 'Minar-e-Pakistan', chapters: 1), 'trail_id': ''},
      ];
    } else if (path.startsWith('/heritage/places/')) {
      final parts = path.split('/'); // ['', 'heritage', 'places', id, 'chapters', chapter, ('audio')]
      final voice = req.url.queryParameters['voice'] ?? 'heart';
      if (parts.length == 4) {
        body = testPlaceDetail(voice);
      } else if (parts.length == 7) {
        body = {'status': 'pending', 'url': '', 'duration_ms': 0, 'segments': []};
      } else {
        body = testChapter(parts[5], voice);
      }
    } else if (path == '/chat/sessions' && req.method == 'GET') {
      body = [
        {
          'session_id': 'old1',
          'city_id': 'lahore',
          'city_name': 'Lahore',
          'start_date': '2026-12-20',
          'status': 'planned',
          'created_at': '2026-12-01T10:00:00Z',
        }
      ];
    } else if (path == '/chat/sessions/old1') {
      body = {
        'session_id': 'old1',
        'reply': 'Creating your plans now.',
        'suggestions': [],
        'awaiting': 'confirm',
        'missing': [],
        'ready': true,
        'action': '',
        'preferences': {'city': 'lahore', 'days': 2},
        'messages': [
          {'role': 'bot', 'content': 'Where would you like to go?', 'created_at': '2026-12-01T10:00:00Z'},
          {'role': 'user', 'content': '2 days in Lahore', 'created_at': '2026-12-01T10:00:05Z'},
          {'role': 'bot', 'content': 'Creating your plans now.', 'created_at': '2026-12-01T10:00:09Z'},
        ],
        'plans': [],
      };
    } else if (path == '/chat/sessions') {
      chatStarted?.add(jsonDecode(req.body) as Map<String, dynamic>);
      body = {
        'session_id': 's1',
        'reply': 'Where would you like to go?',
        'suggestions': ['Lahore', 'Karachi'],
        'awaiting': chatAwaiting,
        'ready': false,
        'action': '',
        'preferences': <String, dynamic>{},
      };
    } else {
      return http.Response(jsonEncode({'detail': 'Not found'}), 404);
    }
    return http.Response(jsonEncode(body), 200, headers: {'content-type': 'application/json'});
  });
}

/// A logged-in AppState talking to [fakeBackend].
Future<AppState> signedIn({http.Client? client}) async {
  SharedPreferences.setMockInitialValues({});
  googleFontsEnabled = false;
  videosEnabled = false;
  locate = () async => null;
  createAudioEngine = FakeAudioEngine.new;
  final state = AppState(client: client ?? fakeBackend());
  await state.init();
  await state.login('ayesha@example.com', 'secret1');
  return state;
}

Widget appWith(AppState state, Widget home, {NarrationPlayer? player}) => ChangeNotifierProvider.value(
      value: state,
      child: ChangeNotifierProvider<NarrationPlayer>(
        create: (_) => player ?? NarrationPlayer(state.api),
        child: MaterialApp(theme: buildTheme(), home: home),
      ),
    );

/// Sets the test window to [width] x [height] logical pixels for one test.
void setScreen(WidgetTester tester, double width, double height) {
  tester.view.physicalSize = Size(width, height);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
}
