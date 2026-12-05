import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:just_audio/just_audio.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'api.dart';
import 'config.dart';
import 'heritage_models.dart';

/// Plays one audio file. The app uses [JustAudioEngine]; tests use a fake.
abstract class AudioEngine {
  Stream<Duration> get positions;

  /// Fires when the current file has played to its end.
  Stream<void> get completions;

  Future<Duration?> load(String url);
  Future<void> play();
  Future<void> pause();
  Future<void> seek(Duration to);
  Future<void> stop();
  Future<void> dispose();
}

/// Which [AudioEngine] the app uses. Tests replace it.
AudioEngine Function() createAudioEngine = JustAudioEngine.new;

class JustAudioEngine implements AudioEngine {
  final AudioPlayer _player = AudioPlayer();

  @override
  Stream<Duration> get positions => _player.positionStream;

  @override
  Stream<void> get completions =>
      _player.playerStateStream.where((s) => s.processingState == ProcessingState.completed).map((_) {});

  @override
  Future<Duration?> load(String url) => _player.setUrl(url);

  @override
  Future<void> play() async {
    // just_audio's play() completes only when playback stops, so do not wait for it.
    unawaited(_player.play());
  }

  @override
  Future<void> pause() => _player.pause();

  @override
  Future<void> seek(Duration to) => _player.seek(to);

  @override
  Future<void> stop() => _player.stop();

  @override
  Future<void> dispose() => _player.dispose();
}

/// The one narration player for the whole app: what is playing, in which voice, and where.
///
/// Playback context (place, sub-chapter, position) survives moving between screens and changing
/// the narrator. Audio only plays when the server says it is ready; a sub-chapter whose audio was
/// not generated for the chosen voice is reported as such (and can be requested), never faked.
class NarrationPlayer extends ChangeNotifier {
  NarrationPlayer(this._api, {AudioEngine? engine}) : _engine = engine ?? createAudioEngine() {
    _subs = [
      _engine.positions.listen((p) {
        position = p;
        notifyListeners();
      }),
      _engine.completions.listen((_) => _onCompleted()),
    ];
  }

  final ApiClient _api;
  final AudioEngine _engine;
  late final List<StreamSubscription> _subs;

  static const voiceKey = 'narrator_voice';

  String? voiceId;
  PlaceDetail? place;
  int index = -1;
  ChapterDetail? chapter;
  bool playing = false;
  bool loading = false;
  Duration position = Duration.zero;

  /// Why the current sub-chapter cannot play (no audio in this voice yet, network...), or null.
  String? problem;

  bool get active => place != null && index >= 0;
  ChapterSummary? get current => active ? place!.chapters[index] : null;
  bool get hasNext => active && index + 1 < place!.chapters.length;
  bool get hasPrevious => active && index > 0;
  Duration get duration => Duration(milliseconds: chapter?.audio.durationMs ?? 0);
  double get progress =>
      duration.inMilliseconds == 0 ? 0 : (position.inMilliseconds / duration.inMilliseconds).clamp(0.0, 1.0);

  /// Index of the sentence being spoken now, from the audio's sentence timings.
  int get sentenceIndex {
    final segs = chapter?.audio.segments ?? const [];
    final ms = position.inMilliseconds;
    for (var i = segs.length - 1; i >= 0; i--) {
      if (ms >= segs[i].$1) return i;
    }
    return segs.isEmpty ? -1 : 0;
  }

  /// The narrators the server offers, loaded once.
  VoiceList? voices;

  NarratorVoice? get voice => voices?.byId(voiceId ?? voices!.defaultVoice);

  Future<void> restoreVoice() async {
    final prefs = await SharedPreferences.getInstance();
    voiceId ??= prefs.getString(voiceKey);
    notifyListeners();
  }

  Future<VoiceList> loadVoices({bool force = false}) async {
    if (voices == null || force) {
      voices = await _api.voices();
      if (voiceId != null && voices!.byId(voiceId!) == null) voiceId = null; // a voice that was removed
      voiceId ??= voices!.defaultVoice;
      notifyListeners();
    }
    return voices!;
  }

  /// Starts a place at a sub-chapter and plays on through the following ones.
  Future<void> playPlace(PlaceDetail detail, {int start = 0}) async {
    place = detail;
    await _open(start, autoplay: true);
  }

  Future<void> playChapterAt(int i) => _open(i, autoplay: true);

  Future<void> next() async {
    if (hasNext) await _open(index + 1, autoplay: true);
  }

  Future<void> previous() async {
    // Like most players: go to the start of this sub-chapter first, then to the previous one.
    if (position > const Duration(seconds: 3) || !hasPrevious) {
      await replay();
    } else {
      await _open(index - 1, autoplay: true);
    }
  }

  Future<void> replay() async {
    if (chapter?.audio.isReady != true) return;
    await _engine.seek(Duration.zero);
    position = Duration.zero;
    if (!playing) await togglePlay();
    notifyListeners();
  }

  Future<void> togglePlay() async {
    if (chapter?.audio.isReady != true) return;
    if (playing) {
      await _engine.pause();
      playing = false;
    } else {
      await _engine.play();
      playing = true;
    }
    notifyListeners();
  }

  Future<void> seekTo(double fraction) async {
    if (chapter?.audio.isReady != true) return;
    final to = Duration(milliseconds: (duration.inMilliseconds * fraction).round());
    await _engine.seek(to);
    position = to;
    notifyListeners();
  }

  /// Changes the narrator and keeps your place: same sub-chapter, from the same sentence.
  Future<void> setVoice(String id) async {
    if (id == voiceId) return;
    final sentence = sentenceIndex;
    final wasPlaying = playing;
    voiceId = id;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(voiceKey, id);
    if (active) {
      await _open(index, autoplay: wasPlaying, sentence: sentence);
    } else {
      notifyListeners();
    }
  }

  /// Asks the server for this sub-chapter's audio in the current voice.
  Future<AudioInfo?> requestCurrentAudio() async {
    final c = chapter;
    if (c == null) return null;
    final info = await _api.requestAudio(c.placeId, c.id, voice: voiceId);
    problem = _describe(info);
    notifyListeners();
    return info;
  }

  Future<void> stop() async {
    await _engine.stop();
    playing = false;
    place = null;
    chapter = null;
    index = -1;
    position = Duration.zero;
    problem = null;
    notifyListeners();
  }

  Future<void> _open(int i, {required bool autoplay, int sentence = -1}) async {
    final p = place;
    if (p == null || i < 0 || i >= p.chapters.length) return;
    index = i;
    loading = true;
    problem = null;
    playing = false;
    position = Duration.zero;
    chapter = null;
    notifyListeners();
    await _engine.stop();
    try {
      final c = await _api.chapter(p.id, p.chapters[i].id, voice: voiceId);
      if (index != i) return; // the listener moved on meanwhile
      chapter = c;
      if (!c.audio.isReady) {
        problem = _describe(c.audio);
      } else {
        await _engine.load(AppConfig.media(c.audio.url));
        if (sentence >= 0 && sentence < c.audio.segments.length) {
          position = Duration(milliseconds: c.audio.segments[sentence].$1);
          await _engine.seek(position);
        }
        if (autoplay) {
          await _engine.play();
          playing = true;
        }
      }
    } catch (e) {
      problem = 'Could not load this chapter: $e';
    }
    loading = false;
    notifyListeners();
  }

  void _onCompleted() {
    playing = false;
    if (hasNext) {
      _open(index + 1, autoplay: true);
    } else {
      position = duration;
      notifyListeners();
    }
  }

  String? _describe(AudioInfo a) => switch (a.status) {
        'ready' => null,
        'no_script' => 'This chapter has no narration script yet.',
        'pending' || 'generating' => 'This narrator\'s audio for this chapter has been requested and is not ready yet.',
        'failed' => 'Generating this narrator\'s audio failed. You can ask for it again.',
        _ => 'This chapter has not been recorded in this narrator\'s voice yet.',
      };

  @override
  void dispose() {
    for (final s in _subs) {
      s.cancel();
    }
    _engine.dispose();
    super.dispose();
  }
}
