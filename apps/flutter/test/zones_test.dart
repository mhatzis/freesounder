import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:freesounder/api/control_client.dart';
import 'package:freesounder/models/room.dart';
import 'package:freesounder/models/zone.dart';
import 'package:freesounder/state/playback_store.dart';
import 'package:freesounder/ui/zones_screen.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  test('Zone.fromJson reads the player answer', () {
    final zone = Zone.fromJson({
      'id': 'z1',
      'name': 'Downstairs',
      'members': ['a', 'b'],
      'host_id': 'a',
      'active': true,
    });
    expect(zone.name, 'Downstairs');
    expect(zone.memberIds, ['a', 'b']);
    expect(zone.hostId, 'a');
    expect(zone.active, isTrue);
  });

  testWidgets('lists zones and creates a new one', (tester) async {
    final sent = <(String, String, Object?)>[];
    var zones = <Map<String, dynamic>>[
      {'id': 'z1', 'name': 'Downstairs', 'members': ['lounge', 'kitchen'], 'host_id': 'lounge', 'active': true},
    ];
    final client = ControlApiClient(
      baseUrl: 'http://10.0.0.2:8080',
      httpClient: MockClient((r) async {
        if (r.url.path == '/api/v2/zones' && r.method == 'GET') {
          return http.Response(jsonEncode(zones), 200);
        }
        final body = r.body.isEmpty ? null : jsonDecode(r.body);
        sent.add((r.method, r.url.path, body));
        if (r.method == 'POST') {
          zones = [
            ...zones,
            {'id': 'z2', 'name': 'Upstairs', 'members': (body as Map)['members'], 'host_id': 'bed', 'active': false},
          ];
        }
        return http.Response('{}', 200);
      }),
    );
    await tester.pumpWidget(
      ProviderScope(
        overrides: [appConfigProvider.overrideWithValue(const AppConfig(discoveryTimeout: Duration.zero))],
        child: MaterialApp(home: ZonesScreen(client: client)),
      ),
    );
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
    await tester.pumpAndSettle();
    expect(find.text('Downstairs'), findsOneWidget);
    expect(find.textContaining('Playing from Spotify'), findsOneWidget);

    await tester.tap(find.byKey(const Key('add-zone')));
    await tester.pumpAndSettle();
    expect(find.text('New zone'), findsWidgets);
    await tester.enterText(find.byKey(const Key('zone-name')), 'Upstairs');
    await tester.pump();
    // No rooms in this test's home list: Save stays off without two rooms.
    final save = tester.widget<FilledButton>(find.byKey(const Key('zone-save')));
    expect(save.onPressed, isNull);
  });

  testWidgets('editor saves name and rooms', (tester) async {
    final sent = <(String, String, Object?)>[];
    final client = ControlApiClient(
      baseUrl: 'http://10.0.0.2:8080',
      httpClient: MockClient((r) async {
        sent.add((r.method, r.url.path, r.body.isEmpty ? null : jsonDecode(r.body)));
        return http.Response('{}', 200);
      }),
    );
    const rooms = [Room(id: 'bed', name: 'Bedroom'), Room(id: 'study', name: 'Study'), Room(id: 'bath', name: 'Bath')];
    bool? result;
    await tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () async {
                result = await showModalBottomSheet<bool>(
                  context: context,
                  isScrollControlled: true,
                  builder: (_) => ZoneEditor(client: client, rooms: rooms),
                );
              },
              child: const Text('open'),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('open'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('zone-name')), 'Upstairs');
    await tester.tap(find.byKey(const Key('zone-room-bed')));
    await tester.pump();
    expect(tester.widget<FilledButton>(find.byKey(const Key('zone-save'))).onPressed, isNull);
    await tester.tap(find.byKey(const Key('zone-room-study')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('zone-save')));
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
    await tester.pumpAndSettle();
    expect(result, isTrue);
    expect(sent, hasLength(1));
    expect(sent.single.$1, 'POST');
    expect(sent.single.$2, '/api/v2/zones');
    expect(sent.single.$3, {
      'name': 'Upstairs',
      'members': ['bed', 'study'],
    });
  });

  testWidgets('a zone with a Sonos shows the delay slider and sends it', (tester) async {
    final sent = <(String, String, Object?)>[];
    final client = ControlApiClient(
      baseUrl: 'http://10.0.0.2:8080',
      httpClient: MockClient((r) async {
        sent.add((r.method, r.url.path, r.body.isEmpty ? null : jsonDecode(r.body)));
        return http.Response('{}', 200);
      }),
    );
    const rooms = [
      Room(id: 'lounge', name: 'Lounge'),
      Room(id: 'sonos-P', name: 'Patio', kind: 'sonos'),
    ];
    await tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () => showModalBottomSheet<bool>(
                context: context,
                isScrollControlled: true,
                builder: (_) => ZoneEditor(client: client, rooms: rooms),
              ),
              child: const Text('open'),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('open'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('zone-name')), 'Out back');
    await tester.tap(find.byKey(const Key('zone-room-lounge')));
    await tester.pump();
    expect(find.byKey(const Key('zone-delay')), findsNothing);
    await tester.tap(find.byKey(const Key('zone-room-sonos-P')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('zone-delay')), findsOneWidget);
    expect(find.text('Sonos delay: 3.0 s'), findsOneWidget);
    await tester.ensureVisible(find.byKey(const Key('zone-save')));
    await tester.tap(find.byKey(const Key('zone-save')));
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
    await tester.pumpAndSettle();
    expect(sent.single.$3, {
      'name': 'Out back',
      'members': ['lounge', 'sonos-P'],
      'delay_ms': 3000,
    });
  });
}
