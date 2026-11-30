import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;
import 'package:web_socket_channel/web_socket_channel.dart';

import '../models/bluetooth_output.dart';
import '../models/library.dart';
import '../models/now_playing.dart';
import '../models/player_settings.dart';
import '../models/podcast.dart';
import '../models/radio_station.dart';
import '../models/room.dart';
import '../models/zone.dart';

/// HTTP + WebSocket client for a player's freesounderd v2 API.
///
/// Every player is equal: the app talks to any one of them and that player
/// forwards room or group requests to the right player (the group leader for
/// playback, the room's own player for its volume and settings). Room ids work
/// anywhere a group id is expected; the player resolves the room's group.
class ControlApiClient {
  ControlApiClient({
    required this.baseUrl,
    http.Client? httpClient,
    Duration requestTimeout = const Duration(seconds: 15),
  }) : _http = TimeoutClient(httpClient ?? http.Client(), requestTimeout);

  final String baseUrl;
  final http.Client _http;
  WebSocketChannel? _channel;

  static const _json = {'Content-Type': 'application/json'};

  Uri _uri(String path, [Map<String, String>? query]) {
    final root = baseUrl.endsWith('/') ? baseUrl.substring(0, baseUrl.length - 1) : baseUrl;
    return Uri.parse('$root$path').replace(queryParameters: query);
  }

  Future<dynamic> _getJson(String path, [Map<String, String>? query]) async {
    http.Response response;
    try {
      response = await _http.get(_uri(path, query));
    } on http.ClientException catch (err) {
      // A kept-alive connection the player had just closed ("Connection reset
      // by peer" / "closed before full header"): a GET is safe to send again.
      if (!isStaleConnection(err)) rethrow;
      response = await _http.get(_uri(path, query));
    }
    _ensureOk(response);
    return jsonDecode(response.body);
  }

  Future<dynamic> _send(String method, String path, [Object? body, bool slow = false]) async {
    final request = http.Request(method, _uri(path))
      ..headers.addAll(_json)
      ..headers.addAll(slow ? const {TimeoutClient.slowHeader: '1'} : const {})
      ..body = jsonEncode(body ?? const <String, dynamic>{});
    final response = await http.Response.fromStream(await _http.send(request));
    _ensureOk(response);
    return response.body.isEmpty ? null : jsonDecode(response.body);
  }

  Future<SystemHealth> health() async {
    return SystemHealth.fromJson(await _getJson('/health') as Map<String, dynamic>);
  }

  /// This player's identity (`state` is `unclaimed` or `ready`).
  Future<Map<String, dynamic>> info() async => await _getJson('/api/v2/info') as Map<String, dynamic>;

  /// The home's join code, for a phone that has joined to show (0.6.19).
  Future<String> joinCode() async =>
      (await _getJson('/api/v2/household/join-code') as Map<String, dynamic>)['code'] as String;

  /// Check a code typed on a phone that has not joined this home yet.
  Future<void> joinHousehold(String code) => _send('POST', '/api/v2/household/join', {'code': code});

  Future<List<Room>> listRooms() async {
    final data = await _getJson('/api/v2/rooms') as List<dynamic>;
    return [for (final item in data) Room.fromJson(item as Map<String, dynamic>)];
  }

  Future<NowPlaying> nowPlaying(String playerId) async {
    final data = await _getJson('/api/v2/now-playing', {'player_id': playerId});
    return NowPlaying.fromJson(data as Map<String, dynamic>);
  }

  Future<void> play(String roomOrGroupId) => _send('POST', '/api/v2/groups/$roomOrGroupId/play');

  Future<void> pause(String roomOrGroupId) => _send('POST', '/api/v2/groups/$roomOrGroupId/pause');

  Future<void> next(String roomOrGroupId) => _send('POST', '/api/v2/groups/$roomOrGroupId/next');

  Future<void> previous(String roomOrGroupId) =>
      _send('POST', '/api/v2/groups/$roomOrGroupId/previous');

  Future<void> stop(String roomOrGroupId) => _send('POST', '/api/v2/groups/$roomOrGroupId/stop');

  /// One room's volume (0-100).
  Future<void> setVolume(String playerId, int level) =>
      _send('POST', '/api/v2/rooms/$playerId/volume', {'volume': level});

  Future<void> setMuted(String playerId, bool muted) =>
      _send('POST', '/api/v2/rooms/$playerId/volume', {'muted': muted});

  /// Group volume: moves every room in the group by the same amount.
  Future<void> setGroupVolume(String groupId, int level) =>
      _send('POST', '/api/v2/groups/$groupId/volume', {'volume': level});

  /// Put [playerId] into [groupId] (a group id or any room id in that group).
  Future<void> joinGroup(String groupId, String playerId) =>
      _send('POST', '/api/v2/rooms/$playerId/join', {'group': groupId});

  /// Take [playerId] out of its group. A playing leader keeps serving the
  /// others ("relay mode") until the music stops.
  Future<void> leaveGroup(String groupId, String playerId) =>
      _send('POST', '/api/v2/rooms/$playerId/leave');

  /// Forget an offline room (a player that was reset or removed).
  Future<void> forgetRoom(String playerId) => _send('DELETE', '/api/v2/rooms/$playerId');

  /// Player diagnostics: boot reason, power/throttle flags, previous-boot errors.
  Future<Map<String, dynamic>> diagnostics(String playerId) async =>
      await _getJson('/api/v2/rooms/$playerId/diagnostics') as Map<String, dynamic>;

  Future<void> setGroupMembers(String groupId, List<String> memberIds) =>
      _send('PUT', '/api/v2/groups/$groupId/members', {'members': memberIds});

  /// Zones: rooms that show in Spotify as one speaker (0.6.22).
  Future<List<Zone>> listZones() async {
    final data = await _getJson('/api/v2/zones') as List<dynamic>;
    return [for (final item in data) Zone.fromJson(item as Map<String, dynamic>)];
  }

  Future<void> createZone(String name, List<String> memberIds, {int? delayMs}) =>
      _send('POST', '/api/v2/zones', {'name': name, 'members': memberIds, 'delay_ms': ?delayMs});

  Future<void> updateZone(String id, String name, List<String> memberIds, {int? delayMs}) => _send(
        'PUT',
        '/api/v2/zones/${Uri.encodeComponent(id)}',
        {'name': name, 'members': memberIds, 'delay_ms': ?delayMs},
      );

  Future<void> deleteZone(String id) => _send('DELETE', '/api/v2/zones/${Uri.encodeComponent(id)}');

  Future<List<RadioStation>> searchRadio({String? query, String? country, String? tag}) async {
    final data = await _getJson('/api/v2/radio/search', {
      if (query != null && query.isNotEmpty) 'q': query,
      'country': ?country,
      'tag': ?tag,
    }) as List<dynamic>;
    return [for (final item in data) RadioStation.fromJson(item as Map<String, dynamic>)];
  }

  Future<List<RadioStation>> recentRadio() async {
    final data = await _getJson('/api/v2/radio/favourites') as List<dynamic>;
    return [for (final item in data) RadioStation.fromJson(item as Map<String, dynamic>)];
  }

  Future<void> playRadio(String roomOrGroupId, RadioStation station) =>
      _send('POST', '/api/v2/groups/$roomOrGroupId/radio', station.toPlayJson());

  // ---- music library (NAS / USB) -------------------------------------------
  // Every call can go to any player: it forwards to the library's player.

  Future<LibrarySummary> librarySummary() async =>
      LibrarySummary.fromJson(await _getJson('/api/v2/library') as Map<String, dynamic>);

  /// Mounts and saves a share (slow: the player tries it first). The password
  /// stays on the player and is never sent back.
  Future<LibraryShare> addLibraryShare(Map<String, dynamic> body) async {
    final data = await _send('POST', '/api/v2/library/shares', body, true) as Map<String, dynamic>;
    return LibraryShare.fromJson(data['share'] as Map<String, dynamic>);
  }

  Future<void> removeLibraryShare(String id) => _send('DELETE', '/api/v2/library/shares/${Uri.encodeComponent(id)}');

  Future<void> rescanLibrary() => _send('POST', '/api/v2/library/rescan');

  Future<List<UsbDrive>> usbDrives() async {
    final data = await _getJson('/api/v2/library/usb');
    final items = data is Map ? (data['drives'] as List? ?? const []) : (data as List? ?? const []);
    return [for (final d in items) UsbDrive.fromJson(d as Map<String, dynamic>)];
  }

  Future<List<String>> libraryArtists() async =>
      [for (final a in await _getJson('/api/v2/library/artists') as List<dynamic>) a as String];

  Future<List<LibraryAlbum>> libraryAlbums({String? artist}) async => [
        for (final a in await _getJson('/api/v2/library/albums', {'artist': ?artist}) as List<dynamic>)
          LibraryAlbum.fromJson(a as Map<String, dynamic>),
      ];

  Future<List<LibraryTrack>> libraryAlbum(String album, {String? artist}) async => [
        for (final t in await _getJson('/api/v2/library/album', {'album': album, 'artist': ?artist}) as List<dynamic>)
          LibraryTrack.fromJson(t as Map<String, dynamic>),
      ];

  Future<LibraryListing> libraryFolder(String path) async =>
      LibraryListing.fromJson(await _getJson('/api/v2/library/folder', {'path': path}) as Map<String, dynamic>);

  Future<LibrarySearchResult> librarySearch(String query) async =>
      LibrarySearchResult.fromJson(await _getJson('/api/v2/library/search', {'q': query}) as Map<String, dynamic>);

  /// Cover art (embedded, else folder.jpg); the player redirects to the
  /// library's player.
  String libraryArtUrl({String? uri, String? album, String? artist}) =>
      _uri('/api/v2/library/art', {'uri': ?uri, 'album': ?album, 'artist': ?artist}).toString();

  Future<void> playLibrary(String roomOrGroupId, List<LibraryTrack> tracks, {int start = 0, String? contextName}) =>
      _send('POST', '/api/v2/groups/$roomOrGroupId/library/play', {
        'tracks': [for (final t in tracks) t.toJson()],
        'start': start,
        'context_name': ?contextName,
      });

  // ---- podcasts ----------------------------------------------------------------

  Future<List<Podcast>> searchPodcasts(String query) async => [
        for (final p in await _getJson('/api/v2/podcasts/search', {'q': query}) as List<dynamic>)
          Podcast.fromJson(p as Map<String, dynamic>),
      ];

  Future<List<Podcast>> podcastSubscriptions() async {
    final data = await _getJson('/api/v2/podcasts') as Map<String, dynamic>;
    return [for (final p in (data['subscriptions'] as List? ?? const [])) Podcast.fromJson(p as Map<String, dynamic>)];
  }

  Future<void> subscribePodcast(Podcast podcast) => _send('POST', '/api/v2/podcasts/subscriptions', podcast.toJson());

  Future<void> unsubscribePodcast(String feed) =>
      _send('DELETE', '/api/v2/podcasts/subscriptions?feed=${Uri.encodeQueryComponent(feed)}');

  Future<PodcastFeed> podcastFeed(String feed, {bool fresh = false}) async => PodcastFeed.fromJson(
        await _getJson('/api/v2/podcasts/feed', {'url': feed, if (fresh) 'fresh': 'true'}) as Map<String, dynamic>,
      );

  /// Plays an episode; [position] null resumes where the home left off.
  Future<void> playPodcast(String roomOrGroupId, PodcastEpisode episode, Podcast podcast, {double? position}) =>
      _send('POST', '/api/v2/groups/$roomOrGroupId/podcast/play', {
        'episode': episode.toJson(),
        'podcast': podcast.toJson(),
        'position': ?position,
      });

  /// Seek the group's Spotify playback (milliseconds).
  /// Plays left / right / both tones through this room's full audio chain.
  Future<Map<String, dynamic>> testTone(String playerId) async {
    final data = await _send('POST', '/api/v2/rooms/$playerId/test-tone', null, true);
    return (data as Map?)?.cast<String, dynamic>() ?? const {};
  }

  /// Restart a player (to load a new audio board overlay).
  Future<void> rebootPlayer(String playerId) async {
    await _send('POST', '/api/v2/rooms/$playerId/reboot');
  }

  /// Software factory reset: the player forgets Wi-Fi, the home and the
  /// room, then restarts into Bluetooth setup mode.
  Future<void> factoryResetPlayer(String playerId) async {
    await _send('POST', '/api/v2/rooms/$playerId/factory-reset', {'confirm': true});
  }

  /// Active output device, EQ chain self-test, snapclient and stream state.
  Future<Map<String, dynamic>> roomAudio(String playerId) async {
    final data = await _send('GET', '/api/v2/rooms/$playerId/audio');
    return (data as Map?)?.cast<String, dynamic>() ?? const {};
  }

  // ------------------------------------------- EXPERIMENTAL: Bluetooth speaker output
  Future<BtOutputStatus> bluetoothStatus(String playerId) async =>
      BtOutputStatus.fromJson(await _getJson('/api/v2/rooms/$playerId/bluetooth') as Map<String, dynamic>);

  /// Classic Bluetooth discovery on the player (about 8 s).
  Future<List<BtSpeaker>> bluetoothScan(String playerId, {double seconds = 8}) async {
    final data = await _send('POST', '/api/v2/rooms/$playerId/bluetooth/scan', {'seconds': seconds}, true);
    final list = (data as Map?)?['speakers'];
    return [
      if (list is List)
        for (final item in list) BtSpeaker.fromJson(Map<String, dynamic>.from(item as Map)),
    ];
  }

  /// Pair (if needed), trust, connect and use the speaker as the room's output.
  Future<BtOutputStatus> bluetoothConnect(String playerId, BtSpeaker speaker) async => BtOutputStatus.fromJson(
        await _send('POST', '/api/v2/rooms/$playerId/bluetooth/connect', {'mac': speaker.mac, if (speaker.hasName) 'name': speaker.name}, true)
            as Map<String, dynamic>,
      );

  Future<BtOutputStatus> bluetoothUse(String playerId, {required bool enabled}) async => BtOutputStatus.fromJson(
        await _send('POST', '/api/v2/rooms/$playerId/bluetooth/output', {'enabled': enabled}, true)
            as Map<String, dynamic>,
      );

  Future<BtOutputStatus> bluetoothLatency(String playerId, int latencyMs) async => BtOutputStatus.fromJson(
        await _send('POST', '/api/v2/rooms/$playerId/bluetooth/latency', {'latency_ms': latencyMs})
            as Map<String, dynamic>,
      );

  Future<BtOutputStatus> bluetoothKeepalive(String playerId, {required bool enabled}) async =>
      BtOutputStatus.fromJson(
        await _send('POST', '/api/v2/rooms/$playerId/bluetooth/keepalive', {'enabled': enabled})
            as Map<String, dynamic>,
      );

  Future<BtOutputStatus> bluetoothQuality(String playerId, String quality) async => BtOutputStatus.fromJson(
        await _send('POST', '/api/v2/rooms/$playerId/bluetooth/quality', {'quality': quality}, true)
            as Map<String, dynamic>,
      );

  Future<BtOutputStatus> bluetoothForget(String playerId) async => BtOutputStatus.fromJson(
        await _send('DELETE', '/api/v2/rooms/$playerId/bluetooth', null, true) as Map<String, dynamic>,
      );

  Future<void> seek(String roomOrGroupId, int positionMs) =>
      _send('POST', '/api/v2/groups/$roomOrGroupId/seek', {'position_ms': positionMs});

  /// The group leader's Spotify Connect device and sign-in state.
  Future<PlayerSpotify> spotifyInfo(String roomOrGroupId) async {
    final data = await _send('POST', '/api/v2/groups/$roomOrGroupId/spotify');
    return PlayerSpotify.fromJson(data as Map<String, dynamic>);
  }

  /// Sign the group's Spotify device in with the app's token (used once; the
  /// player keeps go-librespot's own stored credentials, not the token).
  /// Start (or look at) a spotify.com/pair sign-in on the group's speaker.
  Future<PlayerSpotify> spotifyPair(String roomOrGroupId) async => PlayerSpotify.fromJson(
        await _send('POST', '/api/v2/groups/$roomOrGroupId/spotify/pair', const <String, dynamic>{}, true)
            as Map<String, dynamic>,
      );

  Future<PlayerSpotify> spotifyPairCancel(String roomOrGroupId) async => PlayerSpotify.fromJson(
        await _send('POST', '/api/v2/groups/$roomOrGroupId/spotify/pair/cancel') as Map<String, dynamic>,
      );

  Future<PlayerSpotify> spotifyLogin(String roomOrGroupId, {required String username, required String accessToken}) async {
    final data = await _send(
      'POST',
      '/api/v2/groups/$roomOrGroupId/spotify/login',
      {'username': username, 'access_token': accessToken},
      true,
    );
    return PlayerSpotify.fromJson(data as Map<String, dynamic>);
  }

  /// Play a Spotify URI (album, playlist, artist, show or track) on the group.
  /// [skipToUri] starts a context at that track.
  Future<void> spotifyPlay(String roomOrGroupId, String uri, {String? skipToUri}) =>
      _send('POST', '/api/v2/groups/$roomOrGroupId/spotify/play', {'uri': uri, 'skip_to_uri': ?skipToUri});

  /// Track list of a context from go-librespot (works for playlists the Web
  /// API won't list in development mode).
  Future<List<Map<String, dynamic>>> spotifyContextTracks(String roomOrGroupId, String uri) async {
    final data = await _send('POST', '/api/v2/groups/$roomOrGroupId/spotify/context-tracks', {'uri': uri});
    final tracks = (data as Map<String, dynamic>)['tracks'] as List? ?? const [];
    return [for (final t in tracks) t as Map<String, dynamic>];
  }

  Future<List<UnclaimedPlayer>> listUnclaimed() async {
    final data = await _getJson('/api/v2/players/unclaimed') as List<dynamic>;
    return [for (final item in data) UnclaimedPlayer.fromJson(item as Map<String, dynamic>)];
  }

  /// Ask this (set up) player to set up a new player into the household.
  /// The household key goes player to player; the app never sees it.
  Future<Map<String, dynamic>> adoptPlayer({
    required String name,
    String? id,
    String? url,
    String? role,
    String? ip,
  }) async {
    // The new player always serves the v2 API on :8080, whatever port the
    // Improv redirect named, so send its address rather than the URL.
    final host = ip ?? (url == null ? null : Uri.tryParse(url.contains('://') ? url : 'http://$url')?.host);
    final body = (host != null && host.isNotEmpty) ? {'room': name, 'ip': host} : {'room': name, 'url': ?url};
    // The player id lets the adopting player find the board over mDNS if the
    // IP is stale; the player keeps retrying for up to ~45 s, so wait longer.
    if (id != null && id.isNotEmpty && !id.contains(':')) {
      body['id'] = id;
    }
    final data = await _send('POST', '/api/v2/players/adopt', body, true);
    return data as Map<String, dynamic>;
  }

  Future<PlayerSettings> getSettings(String playerId) async {
    final data = await _getJson('/api/v2/rooms/$playerId/settings');
    return PlayerSettings.fromJson(data as Map<String, dynamic>);
  }

  Future<PlayerSettings> patchSettings(String playerId, Map<String, dynamic> patch) async {
    final data = await _send('PATCH', '/api/v2/rooms/$playerId/settings', patch);
    return PlayerSettings.fromJson(data as Map<String, dynamic>);
  }

  Future<SshDeveloperStatus> getSsh(String playerId) async {
    final data = await _getJson('/api/v2/rooms/$playerId/developer/ssh');
    return SshDeveloperStatus.fromJson(data as Map<String, dynamic>);
  }

  Future<SshDeveloperStatus> setSsh(
    String playerId, {
    required bool enabled,
    bool confirm = false,
    String? publicKey,
  }) async {
    // Slow: the first enable may create SSH host keys (seconds on a Pi Zero).
    final data = await _send(
      'POST',
      '/api/v2/rooms/$playerId/developer/ssh',
      {
        'enabled': enabled,
        'confirm': confirm,
        if (publicKey != null && publicKey.isNotEmpty) 'public_key': publicKey,
      },
      true,
    );
    return SshDeveloperStatus.fromJson(data as Map<String, dynamic>);
  }

  Stream<Map<String, dynamic>> connectEvents() {
    final httpUri = Uri.parse(baseUrl);
    final scheme = httpUri.scheme == 'https' ? 'wss' : 'ws';
    final wsUri = httpUri.replace(scheme: scheme, path: '/api/v2/ws');
    // A resume or reconnect replaces the old socket; close it so it can't
    // linger half-open after the app was suspended.
    unawaited(_channel?.sink.close());
    _channel = WebSocketChannel.connect(wsUri);
    return _channel!.stream.map((raw) {
      if (raw is String) {
        return jsonDecode(raw) as Map<String, dynamic>;
      }
      return {'type': 'event', 'event': 'unknown', 'data': raw};
    });
  }

  Future<void> close() async {
    await _channel?.sink.close();
    _http.close();
  }

  void _ensureOk(http.Response response) => ensureOk(response);
}

/// Throw a [ControlApiException] carrying the status and the server's detail.
void ensureOk(http.Response response) {
  if (response.statusCode >= 200 && response.statusCode < 300) {
    return;
  }
  String? detail;
  String? maState;
  String? maDetail;
  try {
    final data = jsonDecode(response.body);
    if (data is Map<String, dynamic>) {
      final raw = data['detail'];
      detail = raw is String ? raw : (raw == null ? null : jsonEncode(raw));
      maState = data['ma_state'] as String?;
      maDetail = data['ma_detail'] as String?;
    }
  } on FormatException {
    detail = null;
  }
  final body = response.body.length > 300 ? '${response.body.substring(0, 300)}…' : response.body;
  throw ControlApiException(
    'HTTP ${response.statusCode}: ${detail ?? body}',
    statusCode: response.statusCode,
    detail: detail,
    maState: maState,
    maDetail: maDetail,
    url: response.request?.url.toString(),
  );
}

class ControlApiException implements Exception {
  ControlApiException(
    this.message, {
    this.statusCode,
    this.detail,
    this.maState,
    this.maDetail,
    this.url,
  });
  final String message;
  final int? statusCode;
  final String? detail;

  /// Set by pre-v2 systems that answered 503 while Music Assistant started.
  final String? maState;
  final String? maDetail;
  final String? url;

  bool get systemStarting => statusCode == 503 || maState != null;

  @override
  String toString() => 'ControlApiException: $message';
}

/// /health from a player. `state` is `unclaimed` or `ready`.
class SystemHealth {
  const SystemHealth({
    required this.ok,
    this.state,
    this.maState,
    this.maDetail,
    this.version,
    this.api,
  });

  final bool ok;
  final String? state;

  /// Only set by pre-v2 (Music Assistant) systems.
  final String? maState;
  final String? maDetail;
  final String? version;
  final String? api;

  bool get maConnected => maState == null || maState == 'connected';

  factory SystemHealth.fromJson(Map<String, dynamic> json) {
    return SystemHealth(
      ok: json['status'] == 'ok',
      state: json['state'] as String?,
      maState: json['ma_state'] as String?,
      maDetail: json['ma_detail'] as String?,
      version: json['version'] as String?,
      api: json['api'] as String?,
    );
  }
}

/// Every request gets a deadline, so a player that stops answering mid-request
/// (for example while it restarts a service) can never hang the app.
class TimeoutClient extends http.BaseClient {
  TimeoutClient(this._inner, this.timeout);

  /// Request header (stripped before sending) for calls that may take a minute.
  static const slowHeader = 'x-fs-slow';

  final http.Client _inner;
  final Duration timeout;

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) {
    final slow = request.headers.remove(slowHeader) != null;
    final limit = slow ? const Duration(seconds: 90) : timeout;
    return _inner.send(request).timeout(
          limit,
          onTimeout: () => throw TimeoutException(
            '${request.method} ${request.url} did not answer within ${limit.inSeconds}s',
            limit,
          ),
        );
  }

  @override
  void close() => _inner.close();
}

/// A group's Spotify Connect device as its leader reports it.
class PlayerSpotify {
  const PlayerSpotify({
    required this.leaderId,
    this.deviceId,
    this.deviceName,
    this.loggedIn = false,
    this.username,
    this.pairing,
  });

  final String leaderId;
  final String? deviceId;
  final String? deviceName;
  final bool loggedIn;
  final String? username;

  /// While the speaker waits for approval at spotify.com/pair (0.6.19).
  final SpotifyPairing? pairing;

  factory PlayerSpotify.fromJson(Map<String, dynamic> json) {
    final pairing = json['pairing'];
    return PlayerSpotify(
      leaderId: json['leader_id'] as String? ?? '',
      deviceId: json['device_id'] as String?,
      deviceName: json['device_name'] as String?,
      loggedIn: json['logged_in'] as bool? ?? false,
      username: json['username'] as String?,
      pairing: pairing is Map<String, dynamic> ? SpotifyPairing.fromJson(pairing) : null,
    );
  }
}

/// A pairing code for a speaker's Spotify sign-in (go-librespot device_auth).
class SpotifyPairing {
  const SpotifyPairing({required this.code, required this.url});

  final String code;

  /// Usually already carries the code, so the user only confirms there.
  final String url;

  factory SpotifyPairing.fromJson(Map<String, dynamic> json) => SpotifyPairing(
        code: json['code'] as String? ?? '',
        url: json['url'] as String? ?? 'https://www.spotify.com/pair',
      );
}

/// The socket was closed under a reused keep-alive connection.
bool isStaleConnection(http.ClientException err) {
  final m = err.message.toLowerCase();
  return m.contains('connection reset') || m.contains('closed before full header') || m.contains('broken pipe');
}
