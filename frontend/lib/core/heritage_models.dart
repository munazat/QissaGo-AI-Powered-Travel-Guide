// Historical trails: Trail -> Place (main chapter) -> Sub-chapter -> script -> audio.

String _s(dynamic v) => v == null ? '' : v.toString();
int _i(dynamic v) => (v as num?)?.toInt() ?? 0;
List<Map<String, dynamic>> _maps(dynamic v) =>
    (v as List? ?? const []).map((e) => (e as Map).cast<String, dynamic>()).toList();

/// Where one narration audio file stands for the chosen voice. Only [isReady] audio has a [url].
class AudioInfo {
  final String status; // ready | pending | generating | failed | not_generated | no_script
  final String url;
  final int durationMs;
  final List<(int, int)> segments; // start/end of each sentence, in ms

  const AudioInfo({required this.status, this.url = '', this.durationMs = 0, this.segments = const []});

  bool get isReady => status == 'ready' && url.isNotEmpty;
  bool get isQueued => status == 'pending' || status == 'generating';

  factory AudioInfo.fromJson(Map<String, dynamic> j) => AudioInfo(
        status: _s(j['status']),
        url: _s(j['url']),
        durationMs: _i(j['duration_ms']),
        segments: _maps(j['segments']).map((s) => (_i(s['start_ms']), _i(s['end_ms']))).toList(),
      );

  static const none = AudioInfo(status: 'not_generated');
}

class PlaceSummary {
  final String id;
  final String title;
  final String location;
  final String intro;
  final String image;
  final String imageCredit;
  final String trailId;
  final int chapterCount;
  final String cityId;

  const PlaceSummary({
    required this.id,
    required this.title,
    required this.location,
    required this.intro,
    required this.image,
    required this.imageCredit,
    required this.trailId,
    required this.chapterCount,
    this.cityId = '',
  });

  factory PlaceSummary.fromJson(Map<String, dynamic> j) => PlaceSummary(
        id: _s(j['id']),
        title: _s(j['title']),
        location: _s(j['location']),
        intro: _s(j['intro']),
        image: _s(j['image']),
        imageCredit: _s(j['image_credit']),
        trailId: _s(j['trail_id']),
        chapterCount: _i(j['chapter_count']),
        cityId: _s(j['city_id']),
      );
}

class Trail {
  final String id;
  final String title;
  final String region;
  final String tagline;
  final List<PlaceSummary> places;

  const Trail(
      {required this.id, required this.title, required this.region, required this.tagline, required this.places});

  factory Trail.fromJson(Map<String, dynamic> j) => Trail(
        id: _s(j['id']),
        title: _s(j['title']),
        region: _s(j['region']),
        tagline: _s(j['tagline']),
        places: _maps(j['places']).map(PlaceSummary.fromJson).toList(),
      );
}

class ChapterSummary {
  final String id;
  final String title;
  final String image;
  final bool hasScript;
  final int scriptVersion;
  final AudioInfo audio;

  const ChapterSummary({
    required this.id,
    required this.title,
    this.image = '',
    required this.hasScript,
    required this.scriptVersion,
    required this.audio,
  });

  factory ChapterSummary.fromJson(Map<String, dynamic> j) => ChapterSummary(
        id: _s(j['id']),
        title: _s(j['title']),
        image: _s(j['image']),
        hasScript: j['has_script'] == true,
        scriptVersion: _i(j['script_version']),
        audio: AudioInfo.fromJson((j['audio'] as Map? ?? {}).cast<String, dynamic>()),
      );
}

class PlaceDetail {
  final PlaceSummary summary;
  final String trailTitle;
  final List<ChapterSummary> chapters;

  const PlaceDetail({required this.summary, required this.trailTitle, required this.chapters});

  String get id => summary.id;

  factory PlaceDetail.fromJson(Map<String, dynamic> j) => PlaceDetail(
        summary: PlaceSummary.fromJson(j),
        trailTitle: _s(j['trail_title']),
        chapters: _maps(j['chapters']).map(ChapterSummary.fromJson).toList(),
      );
}

class ScriptSentence {
  final String text;
  final String origin; // model | source | persona
  final String role; // hook | fact | closing

  const ScriptSentence(this.text, this.origin, this.role);
}

class SourceReference {
  final String title;
  final String url;
  final int? revision;
  final String licence;

  const SourceReference({required this.title, required this.url, this.revision, required this.licence});
}

/// One sub-chapter: its script (with sources) and its audio in the chosen voice.
class ChapterDetail {
  final String placeId;
  final String placeTitle;
  final String id;
  final String title;
  final String image;
  final String imageCredit;
  final int scriptVersion;
  final String generatedBy;
  final List<ScriptSentence> sentences;
  final List<SourceReference> references;
  final AudioInfo audio;

  const ChapterDetail({
    required this.placeId,
    required this.placeTitle,
    required this.id,
    required this.title,
    this.image = '',
    this.imageCredit = '',
    required this.scriptVersion,
    required this.generatedBy,
    required this.sentences,
    required this.references,
    required this.audio,
  });

  bool get hasScript => scriptVersion > 0;

  factory ChapterDetail.fromJson(Map<String, dynamic> j) {
    final script = (j['script'] as Map?)?.cast<String, dynamic>();
    return ChapterDetail(
      placeId: _s(j['place_id']),
      placeTitle: _s(j['place_title']),
      id: _s(j['id']),
      title: _s(j['title']),
      image: _s(j['image']),
      imageCredit: _s(j['image_credit']),
      scriptVersion: _i(script?['version']),
      generatedBy: _s(script?['generated_by']),
      sentences: _maps(script?['sentences'])
          .map((s) => ScriptSentence(_s(s['text']), _s(s['origin']), _s(s['role'])))
          .toList(),
      references: _maps(script?['references'])
          .map((r) => SourceReference(
                title: _s(r['title']),
                url: _s(r['url']),
                revision: (r['revision'] as num?)?.toInt(),
                licence: _s(r['licence']),
              ))
          .toList(),
      audio: AudioInfo.fromJson((j['audio'] as Map? ?? {}).cast<String, dynamic>()),
    );
  }
}

/// A narrator voice. Characteristics are suggestions until someone has listened ([reviewed]).
class NarratorVoice {
  final String id;
  final String name;
  final String gender;
  final String accent;
  final String grade;
  final List<String> characteristics;
  final String style;
  final bool reviewed;
  final bool available;
  final AudioInfo preview;

  const NarratorVoice({
    required this.id,
    required this.name,
    required this.gender,
    required this.accent,
    required this.grade,
    required this.characteristics,
    required this.style,
    required this.reviewed,
    required this.available,
    required this.preview,
  });

  factory NarratorVoice.fromJson(Map<String, dynamic> j) => NarratorVoice(
        id: _s(j['id']),
        name: _s(j['name']),
        gender: _s(j['gender']),
        accent: _s(j['accent']),
        grade: _s(j['grade']),
        characteristics: (j['characteristics'] as List? ?? const []).map((e) => e.toString()).toList(),
        style: _s(j['style']),
        reviewed: j['reviewed'] == true,
        available: j['available'] == true,
        preview: AudioInfo.fromJson((j['preview'] as Map? ?? {}).cast<String, dynamic>()),
      );
}

class VoiceList {
  final String defaultVoice;
  final List<NarratorVoice> voices;

  const VoiceList(this.defaultVoice, this.voices);

  NarratorVoice? byId(String id) => voices.where((v) => v.id == id).firstOrNull;

  factory VoiceList.fromJson(Map<String, dynamic> j) =>
      VoiceList(_s(j['default_voice']), _maps(j['voices']).map(NarratorVoice.fromJson).toList());
}
