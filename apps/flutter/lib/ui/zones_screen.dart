import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../api/control_client.dart';
import '../api/errors.dart';
import '../models/room.dart';
import '../models/zone.dart';
import '../state/playback_store.dart';

/// Zones (0.6.22): saved groups of rooms that show in the Spotify app as one
/// speaker. Picking a zone in Spotify groups its rooms automatically.
Future<void> showZonesScreen(BuildContext context) {
  return Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => const ZonesScreen()));
}

class ZonesScreen extends ConsumerStatefulWidget {
  const ZonesScreen({super.key, this.client});

  /// For tests; normally the connected player.
  final ControlApiClient? client;

  @override
  ConsumerState<ZonesScreen> createState() => _ZonesScreenState();
}

class _ZonesScreenState extends ConsumerState<ZonesScreen> {
  List<Zone>? _zones;
  String? _error;

  ControlApiClient? get _client => widget.client ?? ref.read(playbackProvider.notifier).client;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final client = _client;
    if (client == null) {
      setState(() {
        _zones = const [];
        _error = 'Connect to your players to set up zones.';
      });
      return;
    }
    try {
      final zones = await client.listZones();
      if (!mounted) return;
      setState(() {
        _zones = zones;
        _error = null;
      });
    } catch (err) {
      if (!mounted) return;
      setState(() {
        _zones ??= const [];
        _error = userMessageFor(err);
      });
    }
  }

  List<Room> _rooms() => [for (final r in ref.read(playbackProvider).rooms) if (!r.isGroup) r];

  Future<void> _edit([Zone? zone]) async {
    final client = _client;
    if (client == null) return;
    final changed = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (_) => ZoneEditor(client: client, rooms: _rooms(), zone: zone),
    );
    if (changed == true) await _load();
  }

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final scheme = Theme.of(context).colorScheme;
    final names = {for (final r in ref.watch(playbackProvider).rooms) r.id: r.name};
    final zones = _zones;
    return Scaffold(
      appBar: AppBar(title: const Text('Zones')),
      floatingActionButton: _client == null
          ? null
          : FloatingActionButton.extended(
              key: const Key('add-zone'),
              onPressed: () => _edit(),
              icon: const Icon(Icons.add),
              label: const Text('New zone'),
            ),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(20, 8, 20, 96),
          children: [
            Text(
              'A zone is a set of rooms that shows in the Spotify app as one speaker. '
              'Pick the zone in Spotify and its rooms group by themselves and play together.',
              style: text.bodyMedium?.copyWith(color: scheme.onSurfaceVariant),
            ),
            const SizedBox(height: 16),
            if (_error != null)
              Padding(
                padding: const EdgeInsets.only(bottom: 12),
                child: Text(_error!, style: text.bodyMedium?.copyWith(color: scheme.error)),
              ),
            if (zones == null)
              const Center(child: Padding(padding: EdgeInsets.all(24), child: CircularProgressIndicator()))
            else if (zones.isEmpty && _error == null)
              Text('No zones yet. Tap "New zone" to make one, for example "Downstairs".', style: text.bodyMedium)
            else
              for (final zone in zones)
                Card(
                  elevation: 0,
                  color: scheme.surfaceContainerLow,
                  child: ListTile(
                    key: Key('zone-${zone.id}'),
                    leading: Icon(Icons.speaker_group_outlined, color: zone.active ? scheme.primary : null),
                    title: Text(zone.name),
                    subtitle: Text(
                      [
                        zone.memberIds.map((id) => names[id] ?? 'Removed room').join(', '),
                        if (zone.delayMs != null)
                          'Sonos in time: rooms ${(zone.delayMs! / 1000).toStringAsFixed(1)} s later',
                        if (zone.active) 'Playing from Spotify',
                        if (zone.hostId == null) 'All its rooms are off',
                      ].join('\n'),
                    ),
                    isThreeLine: zone.active || zone.hostId == null || zone.delayMs != null,
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => _edit(zone),
                  ),
                ),
          ],
        ),
      ),
    );
  }
}

/// Where the Sonos delay starts (a typical Sonos live-stream buffer).
const defaultSonosDelayMs = 3000;

/// Create or change a zone: a name and at least two rooms.
class ZoneEditor extends StatefulWidget {
  const ZoneEditor({super.key, required this.client, required this.rooms, this.zone});

  final ControlApiClient client;
  final List<Room> rooms;
  final Zone? zone;

  @override
  State<ZoneEditor> createState() => _ZoneEditorState();
}

class _ZoneEditorState extends State<ZoneEditor> {
  late final TextEditingController _name = TextEditingController(text: widget.zone?.name ?? '');
  late final List<String> _members = [...?widget.zone?.memberIds];
  late double _delay = (widget.zone?.delayMs ?? defaultSonosDelayMs) / 1000;
  var _busy = false;
  String? _error;

  @override
  void dispose() {
    _name.dispose();
    super.dispose();
  }

  bool get _hasSonos => widget.rooms.any((r) => r.isSonos && _members.contains(r.id));

  bool get _valid =>
      _name.text.trim().isNotEmpty &&
      _members.length >= 2 &&
      widget.rooms.any((r) => !r.isSonos && _members.contains(r.id));

  int? get _delayMs => _hasSonos ? (_delay * 1000).round() : null;

  /// Moving the slider on a saved zone applies at once, so it can be tuned
  /// by ear while the zone plays.
  Future<void> _applyDelay() async {
    final zone = widget.zone;
    if (zone == null || !_valid) return;
    try {
      await widget.client.updateZone(zone.id, _name.text.trim(), _members, delayMs: _delayMs);
    } catch (err) {
      if (mounted) setState(() => _error = userMessageFor(err));
    }
  }

  Future<void> _save() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final zone = widget.zone;
      if (zone == null) {
        await widget.client.createZone(_name.text.trim(), _members, delayMs: _delayMs);
      } else {
        await widget.client.updateZone(zone.id, _name.text.trim(), _members, delayMs: _delayMs);
      }
      if (mounted) Navigator.of(context).pop(true);
    } catch (err) {
      if (mounted) {
        setState(() {
          _busy = false;
          _error = userMessageFor(err);
        });
      }
    }
  }

  Future<void> _delete() async {
    final zone = widget.zone!;
    final sure = await showDialog<bool>(
      context: context,
      builder: (dialog) => AlertDialog(
        title: Text('Delete ${zone.name}?'),
        content: const Text('It disappears from the Spotify app. The rooms stay as they are.'),
        actions: [
          TextButton(onPressed: () => Navigator.of(dialog).pop(false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.of(dialog).pop(true), child: const Text('Delete')),
        ],
      ),
    );
    if (sure != true) return;
    setState(() => _busy = true);
    try {
      await widget.client.deleteZone(zone.id);
      if (mounted) Navigator.of(context).pop(true);
    } catch (err) {
      if (mounted) {
        setState(() {
          _busy = false;
          _error = userMessageFor(err);
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final scheme = Theme.of(context).colorScheme;
    // Rooms in the zone first (in zone order: the first one that is on shows
    // the zone in Spotify), then the others.
    final byId = {for (final r in widget.rooms) r.id: r};
    final ordered = [
      for (final id in _members)
        if (byId[id] != null) byId[id]!,
      for (final r in widget.rooms)
        if (!_members.contains(r.id)) r,
    ];
    return Padding(
      padding: EdgeInsets.fromLTRB(20, 0, 20, 20 + MediaQuery.viewInsetsOf(context).bottom),
      child: SingleChildScrollView(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(widget.zone == null ? 'New zone' : 'Edit zone', style: text.titleLarge),
            const SizedBox(height: 12),
            TextField(
              key: const Key('zone-name'),
              controller: _name,
              enabled: !_busy,
              maxLength: 40,
              textCapitalization: TextCapitalization.words,
              decoration: const InputDecoration(
                labelText: 'Name in Spotify',
                hintText: 'Downstairs',
                border: OutlineInputBorder(),
              ),
              onChanged: (_) => setState(() {}),
            ),
            const SizedBox(height: 4),
            Text('Rooms (at least two)', style: text.titleSmall),
            for (final room in ordered)
              CheckboxListTile(
                key: Key('zone-room-${room.id}'),
                contentPadding: EdgeInsets.zero,
                value: _members.contains(room.id),
                title: Text(room.name),
                subtitle: !room.available
                    ? const Text('Off')
                    : room.isSonos
                    ? const Text('Sonos')
                    : null,
                onChanged: _busy
                    ? null
                    : (on) => setState(() {
                          if (on == true) {
                            _members.add(room.id);
                          } else {
                            _members.remove(room.id);
                          }
                        }),
              ),
            if (_hasSonos) ...[
              const SizedBox(height: 12),
              Text('Sonos delay: ${_delay.toStringAsFixed(1)} s', style: text.titleSmall),
              Text(
                'Sonos plays a few seconds behind. The FreeSounder rooms in this zone wait this '
                'long so they play in time with it. Play to the zone in Spotify and move the slider '
                'until they sound together. Pause and skip then take this long in those rooms.',
                style: text.bodySmall?.copyWith(color: scheme.onSurfaceVariant),
              ),
              Slider(
                key: const Key('zone-delay'),
                value: _delay,
                min: 0,
                max: 8,
                divisions: 80,
                label: '${_delay.toStringAsFixed(1)} s',
                onChanged: _busy ? null : (v) => setState(() => _delay = v),
                onChangeEnd: (_) => _applyDelay(),
              ),
            ],
            if (_error != null) ...[
              const SizedBox(height: 8),
              Text(_error!, style: text.bodyMedium?.copyWith(color: scheme.error)),
            ],
            const SizedBox(height: 12),
            Row(
              children: [
                if (widget.zone != null)
                  TextButton.icon(
                    key: const Key('zone-delete'),
                    onPressed: _busy ? null : _delete,
                    icon: const Icon(Icons.delete_outline),
                    label: const Text('Delete'),
                  ),
                const Spacer(),
                FilledButton(
                  key: const Key('zone-save'),
                  onPressed: _busy || !_valid ? null : _save,
                  child: const Text('Save'),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
