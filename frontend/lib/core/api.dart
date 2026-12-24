import 'dart:convert';

import 'package:http/http.dart' as http;

import 'config.dart';
import 'heritage_models.dart';
import 'models.dart';
import 'stop_questions.dart';
import 'travel_video.dart';

class ApiException implements Exception {
  final String message;
  final int status;

  ApiException(this.message, [this.status = 0]);

  @override
  String toString() => message;
}

class ReplanChoice {
  const ReplanChoice(this.label, this.changes);

  final String label;
  final List<Map<String, dynamic>> changes;

  static List<ReplanChoice> fromList(List<dynamic> items) => [
        for (final item in items.whereType<Map>())
          if (item['label'] is String && item['changes'] is List && (item['changes'] as List).isNotEmpty)
            ReplanChoice(item['label'] as String, (item['changes'] as List).cast<Map<String, dynamic>>()),
      ];
}

class ReplanClarification extends ApiException {
  ReplanClarification(super.message, super.status, this.choices);

  final List<ReplanChoice> choices;
}

/// Every call to the backend goes through this class.
class ApiClient {
  ApiClient({required this.tokenProvider, http.Client? client}) : _http = client ?? http.Client();

  final String? Function() tokenProvider;
  final http.Client _http;
  static const _timeout = Duration(seconds: 60);
  static const _planTimeout = Duration(seconds: 120); // plans look up hotels and food, and write text

  Uri _uri(String path) => Uri.parse('${AppConfig.apiBase}/api/v1$path');

  Map<String, String> get _headers {
    final token = tokenProvider();
    return {
      'Content-Type': 'application/json',
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
    };
  }

  Future<dynamic> _send(Future<http.Response> Function() request, [Duration timeout = _timeout]) async {
    http.Response r;
    try {
      r = await request().timeout(timeout);
    } catch (_) {
      throw ApiException('Cannot reach the server');
    }
    final body = r.body.isEmpty ? null : jsonDecode(utf8.decode(r.bodyBytes));
    if (r.statusCode >= 200 && r.statusCode < 300) return body;
    var message = 'Something went wrong';
    if (body is Map && body['detail'] != null) {
      final d = body['detail'];
      if (d is String) {
        message = d;
      } else if (d is Map && d['message'] is String) {
        message = d['message'] as String;
        if (d['choices'] is List) {
          final choices = ReplanChoice.fromList(d['choices'] as List);
          if (choices.isNotEmpty) throw ReplanClarification(message, r.statusCode, choices);
        }
      } else if (d is List && d.isNotEmpty && d.first is Map) {
        message = (d.first as Map)['msg']?.toString() ?? message;
      }
    }
    throw ApiException(message, r.statusCode);
  }

  Future<dynamic> get(String path) => _send(() => _http.get(_uri(path), headers: _headers));

  Future<dynamic> post(String path, [Object? body, Duration timeout = _timeout]) =>
      _send(() => _http.post(_uri(path), headers: _headers, body: jsonEncode(body ?? {})), timeout);

  Future<dynamic> delete(String path) => _send(() => _http.delete(_uri(path), headers: _headers));

  // ---------------------------------------------------------------- auth
  Future<(String, AppUser)> login(String email, String password) async {
    final j = await post('/auth/login', {'email': email, 'password': password});
    return (j['token'] as String, AppUser.fromJson(j['user']));
  }

  Future<(String, AppUser)> register(String name, String email, String password) async {
    final j = await post('/auth/register', {'name': name, 'email': email, 'password': password});
    return (j['token'] as String, AppUser.fromJson(j['user']));
  }

  Future<void> forgotPassword(String email) => post('/auth/forgot-password', {'email': email});

  Future<void> resetPassword(String email, String code, String newPassword) =>
      post('/auth/reset-password', {'email': email, 'code': code, 'new_password': newPassword});

  Future<AppUser> me() async => AppUser.fromJson(await get('/auth/me'));

  // ---------------------------------------------------------------- data
  Future<Meta> meta() async => Meta.fromJson(await get('/meta'));

  // ---------------------------------------------------------------- places
  Future<Map<String, dynamic>> resolveLocation(double lat, double lon) async =>
      (await post('/location/resolve', {'lat': lat, 'lon': lon}) as Map).cast<String, dynamic>();

  // ---------------------------------------------------------------- chat
  /// Starts a chat. With the device location the first message says where the user is.
  Future<ChatTurn> startChat({double? lat, double? lon}) async => ChatTurn.fromJson(await post('/chat/sessions', {
        if (lat != null && lon != null) ...{'current_lat': lat, 'current_lon': lon}
      }));

  /// The last chats (up to 5), newest first.
  Future<List<ChatHistoryItem>> chatHistory() async => [
        for (final e in (await get('/chat/sessions') as List))
          ChatHistoryItem.fromJson((e as Map).cast<String, dynamic>()),
      ];

  /// One chat with its messages and the plans made from it.
  Future<ChatSessionView> openChat(String sessionId) async =>
      ChatSessionView.fromJson((await get('/chat/sessions/$sessionId') as Map).cast<String, dynamic>());

  Future<ChatTurn> sendChat(String sessionId, {String? text, Map<String, dynamic>? patch}) async {
    final j = await post('/chat/sessions/$sessionId/messages', {
      if (text != null) 'text': text,
      if (patch != null) 'patch': patch,
    });
    return ChatTurn.fromJson(j);
  }

  // ---------------------------------------------------------------- itineraries
  Future<List<Itinerary>> generate({String? sessionId, Map<String, dynamic>? preferences}) async {
    final j = await post(
        '/itineraries/generate',
        {
          if (sessionId != null) 'session_id': sessionId,
          if (preferences != null) 'preferences': preferences,
        },
        _planTimeout);
    return (j['itineraries'] as List).map((e) => Itinerary.fromJson(e as Map<String, dynamic>)).toList();
  }

  Future<List<Itinerary>> saved() async =>
      (await get('/itineraries') as List).map((e) => Itinerary.fromJson(e as Map<String, dynamic>)).toList();

  /// Best option of each recent plan batch.
  Future<List<Itinerary>> recent() async =>
      (await get('/itineraries/recent') as List).map((e) => Itinerary.fromJson(e as Map<String, dynamic>)).toList();

  Future<List<Itinerary>> batch(String batchId) async => (await get('/itineraries/batch/$batchId') as List)
      .map((e) => Itinerary.fromJson(e as Map<String, dynamic>))
      .toList();

  Future<Itinerary> itinerary(String id) async => Itinerary.fromJson(await get('/itineraries/$id'));

  Future<void> save(String id) => post('/itineraries/$id/save');

  Future<void> unsave(String id) => delete('/itineraries/$id/save');

  Future<ReplanResult> replan(String id, String requestText,
          {List<Map<String, dynamic>> changes = const [], String? previewToken}) async =>
      ReplanResult.fromJson(await post('/itineraries/$id/replan', {
        'request_text': requestText,
        if (previewToken != null) 'preview_token': previewToken,
        if (changes.isNotEmpty) 'changes': changes,
      }));

  Future<ReplanResult> previewReplan(String id, String requestText,
          {List<Map<String, dynamic>> changes = const []}) async =>
      ReplanResult.fromJson(await post('/itineraries/$id/replan/preview', {
        'request_text': requestText,
        if (changes.isNotEmpty) 'changes': changes,
      }));

  Future<Map<String, dynamic>> replanChat(
    String id,
    String text, {
    required List<ChatMessage> messages,
    Map<String, dynamic>? lighterDay,
    int? selectedDay,
    Map<String, double>? location,
    required List<Map<String, dynamic>> draft,
  }) async {
    final path = '/itineraries/$id/replan';
    try {
      return await post('$path/chat', {
        'request_text': text,
        'messages': [
          for (final message in messages) {'role': message.fromUser ? 'user' : 'assistant', 'text': message.text},
        ],
        if (selectedDay != null) 'selected_day': selectedDay,
        if (location != null) 'location': location,
        if (lighterDay != null) 'lighter_day': lighterDay,
        if (draft.isNotEmpty) 'draft': draft,
      }) as Map<String, dynamic>;
    } on ApiException catch (error) {
      // The web and backend deployments can finish at different times.
      if (error.status != 404 || error.message != 'Not Found') rethrow;
      return {
        'preview': await post('$path/preview', {'request_text': text})
      };
    }
  }

  Future<Map<String, dynamic>> updateProgress(String id, Map<String, dynamic> progress) async =>
      (await _send(() => _http.put(_uri('/itineraries/$id/progress'), headers: _headers, body: jsonEncode(progress)))
              as Map)
          .cast<String, dynamic>();

  Future<Map<String, dynamic>> progress(String id) async =>
      (await get('/itineraries/$id/progress') as Map).cast<String, dynamic>();

  Future<List<Map<String, dynamic>>> weatherSuggestions(String id) async =>
      ((await get('/itineraries/$id/weather-suggestions') as Map)['suggestions'] as List)
          .map((e) => (e as Map).cast<String, dynamic>())
          .toList();

  Future<List<Map<String, dynamic>>> replanHistory(String id) async =>
      (await get('/itineraries/$id/replan/history') as List).map((e) => (e as Map).cast<String, dynamic>()).toList();

  Future<List<Map<String, dynamic>>> versions(String id) async =>
      (await get('/itineraries/$id/versions') as List).map((e) => (e as Map).cast<String, dynamic>()).toList();

  Future<ReplanResult> restoreVersion(String id, int version) async => ReplanResult.fromJson(
        await post('/itineraries/$id/versions/restore', {'version': version}),
      );

  // ---------------------------------------------------------------- questions about a stop (FR-Q1)
  // Travel videos (FR-V1, FR-V2)
  Future<List<VideoTemplate>> videoTemplates(String itineraryId) async => [
        for (final t in await get('/video/templates?itinerary_id=${Uri.encodeComponent(itineraryId)}') as List)
          VideoTemplate.fromJson(t as Map<String, dynamic>)
      ];

  Future<TravelVideo> makeVideo(String itineraryId, String templateId) async => TravelVideo.fromJson(
      await post('/itineraries/$itineraryId/video', {'template_id': templateId}) as Map<String, dynamic>);

  Future<TravelVideo> videoJob(String jobId) async =>
      TravelVideo.fromJson(await get('/video/jobs/$jobId') as Map<String, dynamic>);

  Future<List<TravelVideo>> planVideos(String itineraryId) async => [
        for (final v in await get('/itineraries/$itineraryId/videos') as List)
          TravelVideo.fromJson(v as Map<String, dynamic>)
      ];

  Future<StopAnswer> askAboutStop(String placeId, String question) async => StopAnswer.fromJson(
      (await post('/stops/${Uri.encodeComponent(placeId)}/questions', {'question': question}) as Map)
          .cast<String, dynamic>());

  Future<List<StopAnswer>> stopQuestions(String placeId) async =>
      (await get('/stops/${Uri.encodeComponent(placeId)}/questions') as List)
          .map((e) => StopAnswer.fromJson((e as Map).cast<String, dynamic>()))
          .toList();

  // ---------------------------------------------------------------- narration (historical trails)
  // Audio is generated ahead of time on the server; these calls only read it (or ask for it).
  String _voiceQuery(String? voice) => voice == null ? '' : '?voice=${Uri.encodeQueryComponent(voice)}';

  Future<VoiceList> voices() async =>
      VoiceList.fromJson((await get('/narration/voices') as Map).cast<String, dynamic>());

  Future<List<Trail>> trails() async =>
      (await get('/heritage/trails') as List).map((e) => Trail.fromJson((e as Map).cast<String, dynamic>())).toList();

  /// Every other narrated QissaGo place (one story each).
  Future<List<PlaceSummary>> narratedPlaces() async => (await get('/heritage/places') as List)
      .map((e) => PlaceSummary.fromJson((e as Map).cast<String, dynamic>()))
      .toList();

  /// A trail place, or a QissaGo place id (one a trail covers opens the trail place).
  Future<PlaceDetail> heritagePlace(String placeId, {String? voice}) async =>
      PlaceDetail.fromJson((await get('/heritage/places/${Uri.encodeComponent(placeId)}${_voiceQuery(voice)}') as Map)
          .cast<String, dynamic>());

  Future<ChapterDetail> chapter(String placeId, String chapterId, {String? voice}) async => ChapterDetail.fromJson(
      (await get('/heritage/places/${Uri.encodeComponent(placeId)}/chapters/${Uri.encodeComponent(chapterId)}'
              '${_voiceQuery(voice)}') as Map)
          .cast<String, dynamic>());

  /// Asks the server to generate audio that does not exist yet for this voice.
  Future<AudioInfo> requestAudio(String placeId, String chapterId, {String? voice}) async => AudioInfo.fromJson(
      (await post('/heritage/places/${Uri.encodeComponent(placeId)}/chapters/${Uri.encodeComponent(chapterId)}'
              '/audio${_voiceQuery(voice)}') as Map)
          .cast<String, dynamic>());
}
