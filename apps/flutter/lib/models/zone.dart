/// A zone: rooms that show in the Spotify app as one speaker (0.6.22).
///
/// Picking the zone in Spotify groups its rooms automatically.
class Zone {
  const Zone({
    required this.id,
    required this.name,
    required this.memberIds,
    this.hostId,
    this.active = false,
    this.delayMs,
  });

  factory Zone.fromJson(Map<String, dynamic> json) => Zone(
        id: json['id'] as String,
        name: json['name'] as String? ?? '',
        memberIds: [for (final m in (json['members'] as List<dynamic>? ?? const [])) m as String],
        hostId: json['host_id'] as String?,
        active: json['active'] as bool? ?? false,
        delayMs: (json['delay_ms'] as num?)?.toInt(),
      );

  final String id;
  final String name;
  final List<String> memberIds;

  /// The player that shows this zone in Spotify (null: all its rooms are off).
  final String? hostId;

  /// Someone is playing to this zone in Spotify right now.
  final bool active;

  /// Zones with Sonos speakers (0.6.23): how much later the FreeSounder rooms
  /// play, so they line up with the Sonos.
  final int? delayMs;
}
