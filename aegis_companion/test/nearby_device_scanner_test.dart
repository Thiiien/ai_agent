import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:aegis_companion/platform_adapters/method_channel_adapters.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  group('Nearby scanner core models', () {
    test('DiscoveredNearbyDevice serializes to match candidate JSON for Wi-Fi and BLE', () {
      const DiscoveredNearbyDevice wifiDevice = DiscoveredNearbyDevice(
        id: 'wifi:192.168.1.42:6053',
        transport: NearbyTransport.wifi,
        displayName: 'Living Room Proxy',
        host: '192.168.1.42',
        port: 6053,
        serviceType: '_esphomelib._tcp',
        protocolHint: 'esphome',
        txtRecords: <String, String>{'mac': 'aabbccddeeff', 'version': '2026.2.0'},
      );

      final Map<String, Object?> wifiCandidate = wifiDevice.toMatchCandidateJson();
      expect(wifiCandidate['candidate_id'], 'wifi:192.168.1.42:6053');
      expect(wifiCandidate['transport'], 'wifi');
      expect(wifiCandidate['name'], 'Living Room Proxy');
      expect(wifiCandidate['host'], '192.168.1.42');
      expect(wifiCandidate['port'], 6053);
      expect(wifiCandidate['mdns_service'], '_esphomelib._tcp');
      expect(wifiCandidate['protocol_hint'], 'esphome');
      expect(wifiCandidate.containsKey('rssi'), isFalse);
      expect(wifiCandidate.containsKey('ble_address'), isFalse);

      const DiscoveredNearbyDevice ssdpDevice = DiscoveredNearbyDevice(
        id: 'wifi:ssdp:192.168.1.10:80',
        transport: NearbyTransport.wifi,
        displayName: 'IpBridge/1.26.0',
        host: '192.168.1.10',
        port: 80,
        serviceType: 'ssdp:urn:schemas-upnp-org:device:basic:1',
        protocolHint: 'upnp',
        txtRecords: <String, String>{
          'server': 'Linux/3.14 UPnP/1.0 IpBridge/1.26.0',
          'usn': 'uuid:hue-bridge-01',
        },
      );
      final Map<String, Object?> ssdpCandidate = ssdpDevice.toMatchCandidateJson();
      expect(ssdpCandidate['candidate_id'], 'wifi:ssdp:192.168.1.10:80');
      expect(ssdpCandidate['ssdp_st'], 'urn:schemas-upnp-org:device:basic:1');
      expect(
        ssdpCandidate['ssdp_server'],
        'Linux/3.14 UPnP/1.0 IpBridge/1.26.0',
      );
      expect(ssdpCandidate['ssdp_usn'], 'uuid:hue-bridge-01');
      expect(ssdpCandidate.containsKey('mdns_service'), isFalse);

      const DiscoveredNearbyDevice bleDevice = DiscoveredNearbyDevice(
        id: 'ble:AA:BB:CC:DD:EE:FF',
        transport: NearbyTransport.bluetooth,
        displayName: 'ShellyBLU Button1',
        rssi: -61,
        serviceUuids: <String>['fcd2'],
        manufacturerIds: <int>[0x0BA9],
        protocolHint: 'bthome',
      );

      final Map<String, Object?> bleCandidate = bleDevice.toMatchCandidateJson();
      expect(bleCandidate['candidate_id'], 'ble:AA:BB:CC:DD:EE:FF');
      expect(bleCandidate['transport'], 'bluetooth');
      expect(bleCandidate['name'], 'ShellyBLU Button1');
      expect(bleCandidate['ble_address'], 'AA:BB:CC:DD:EE:FF');
      expect(bleCandidate['rssi'], -61);
      expect(bleCandidate['ble_service_uuids'], <String>['fcd2']);
      expect(bleCandidate['protocol_hint'], 'bthome');
      expect(bleCandidate.containsKey('host'), isFalse);
      expect(bleCandidate.containsKey('port'), isFalse);
    });

    test('NearbyRadioStatus and NearbyScanEvent round-trip JSON cleanly', () {
      const NearbyRadioStatus status = NearbyRadioStatus(
        wifiState: NearbyRadioState.scanning,
        bluetoothState: NearbyRadioState.permissionDenied,
        wifiMessage: 'Scanning Wi-Fi mDNS/SSDP',
        bluetoothMessage: 'Bluetooth scan permission denied',
      );

      expect(status.wifiAvailable, isTrue);
      expect(status.bluetoothAvailable, isFalse);
      expect(status.anyAvailable, isTrue);
      expect(status.anyPermissionDenied, isTrue);

      const NearbyScanEvent event = NearbyScanEvent(
        isScanning: true,
        isDone: false,
        radioStatus: status,
        devices: <DiscoveredNearbyDevice>[
          DiscoveredNearbyDevice(
            id: 'wifi:192.168.1.10:80',
            transport: NearbyTransport.wifi,
            displayName: 'Philips Hue Bridge',
            host: '192.168.1.10',
            port: 80,
            serviceType: '_hue._tcp',
            protocolHint: 'hue',
          ),
        ],
        elapsedMs: 1200,
        durationMs: 9000,
      );

      final NearbyScanEvent parsed = NearbyScanEvent.fromJson(
        Map<String, dynamic>.from(event.toJson()),
      );
      expect(parsed.isScanning, isTrue);
      expect(parsed.isDone, isFalse);
      expect(parsed.radioStatus.wifiState, NearbyRadioState.scanning);
      expect(
        parsed.radioStatus.bluetoothState,
        NearbyRadioState.permissionDenied,
      );
      expect(parsed.radioStatus.bluetoothMessage, 'Bluetooth scan permission denied');
      expect(parsed.devices, hasLength(1));
      expect(parsed.devices.first.displayName, 'Philips Hue Bridge');
      expect(parsed.elapsedMs, 1200);
      expect(parsed.durationMs, 9000);
    });
  });

  group('NearbyDeviceClassifier', () {
    test('classifies BLE protocol hints from Service UUIDs, manufacturer IDs, and name prefixes', () {
      // BTHome v2 via 128-bit Bluetooth Base UUID (0xFCD2)
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'Sensor',
          serviceUuids: const <String>['0000FCD2-0000-1000-8000-00805F9B34FB'],
        ),
        'bthome',
      );
      // Matter over BLE (0xFFF6)
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'Smart Plug',
          serviceUuids: const <String>['0000fff6-0000-1000-8000-00805f9b34fb'],
        ),
        'matter_ble',
      );
      // SwitchBot via 16-bit UUID (0xFD3D) and via manufacturer ID (0x0969)
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'WoHand',
          serviceUuids: const <String>['fd3d'],
        ),
        'switchbot',
      );
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'Curtain',
          manufacturerIds: const <int>[0x0969],
        ),
        'switchbot',
      );
      // Govee via name prefix and via manufacturer ID
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'Govee_H6159_1A2B',
        ),
        'govee',
      );
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'GVH5075_3421',
          manufacturerIds: const <int>[0xEC88],
        ),
        'govee',
      );
      // Xiaomi MiBeacon via UUID 0xFE95 and via name prefix
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'TempSensor',
          serviceUuids: const <String>['fe95'],
        ),
        'xiaomi_mibeacon',
      );
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'LYWSD03MMC',
        ),
        'xiaomi_mibeacon',
      );
      // Generic fallback
      expect(
        NearbyDeviceClassifier.classifyBleProtocol(
          displayName: 'Unknown Peripheral',
          serviceUuids: const <String>['180f'],
        ),
        'generic_ble',
      );
    });

    test('normalizes mDNS and SSDP service types and classifies Wi-Fi protocol hints', () {
      expect(
        NearbyDeviceClassifier.normalizeServiceType('_esphomelib._tcp.local.'),
        '_esphomelib._tcp',
      );
      expect(
        NearbyDeviceClassifier.normalizeServiceType(' _GoogleCast._TCP. '),
        '_googlecast._tcp',
      );
      expect(
        NearbyDeviceClassifier.normalizeServiceType(
          'urn:schemas-upnp-org:device:Basic:1',
          isSsdp: true,
        ),
        'ssdp:urn:schemas-upnp-org:device:basic:1',
      );
      expect(
        NearbyDeviceClassifier.classifyWifiProtocol('_esphomelib._tcp.'),
        'esphome',
      );
      expect(
        NearbyDeviceClassifier.classifyWifiProtocol('_hue._tcp.'),
        'hue',
      );
      expect(
        NearbyDeviceClassifier.classifyWifiProtocol('_wled._tcp'),
        'wled',
      );
      expect(
        NearbyDeviceClassifier.classifyWifiProtocol('_hap._tcp'),
        'homekit',
      );
      expect(
        NearbyDeviceClassifier.classifyWifiProtocol('_matter._tcp'),
        'matter',
      );
      expect(
        NearbyDeviceClassifier.classifyWifiProtocol('_shelly._tcp'),
        'shelly',
      );
      expect(
        NearbyDeviceClassifier.classifyWifiProtocol(
          'ssdp:urn:schemas-upnp-org:device:basic:1',
        ),
        'upnp',
      );
    });

    test('deduplicates and merges devices deterministically keeping strongest RSSI and resolved host', () {
      final List<DiscoveredNearbyDevice> merged =
          NearbyDeviceClassifier.deduplicateAndMerge(
            const <DiscoveredNearbyDevice>[
              DiscoveredNearbyDevice(
                id: 'ble:aa:bb:cc:dd:ee:ff',
                transport: NearbyTransport.bluetooth,
                displayName: 'AA:BB:CC:DD:EE:FF',
                rssi: -82,
                serviceUuids: <String>['0000FCD2-0000-1000-8000-00805F9B34FB'],
              ),
              DiscoveredNearbyDevice(
                id: 'ble:AA:BB:CC:DD:EE:FF',
                transport: NearbyTransport.bluetooth,
                displayName: 'ShellyBLU H&T',
                rssi: -59,
                serviceUuids: <String>['180F'],
                manufacturerIds: <int>[0x0BA9],
              ),
              DiscoveredNearbyDevice(
                id: 'wifi:_esphomelib._tcp:office-proxy',
                transport: NearbyTransport.wifi,
                displayName: 'office-proxy',
                serviceType: '_esphomelib._tcp.',
              ),
              DiscoveredNearbyDevice(
                id: 'wifi:_esphomelib._tcp:office-proxy',
                transport: NearbyTransport.wifi,
                displayName: 'Office Bluetooth Proxy',
                host: '192.168.1.77',
                port: 6053,
                serviceType: '_esphomelib._tcp.local.',
                txtRecords: <String, String>{'mac': '112233445566'},
              ),
              DiscoveredNearbyDevice(
                id: 'ble:11:22:33:44:55:66',
                transport: NearbyTransport.bluetooth,
                displayName: 'SwitchBot Bot',
                rssi: -48,
                serviceUuids: <String>['fd3d'],
              ),
            ],
          );

      // Deterministic order: Wi-Fi first, then BLE sorted by strongest RSSI descending.
      expect(merged, hasLength(3));

      final DiscoveredNearbyDevice wifi = merged[0];
      expect(wifi.transport, NearbyTransport.wifi);
      expect(wifi.displayName, 'Office Bluetooth Proxy');
      expect(wifi.host, '192.168.1.77');
      expect(wifi.port, 6053);
      expect(wifi.serviceType, '_esphomelib._tcp');
      expect(wifi.protocolHint, 'esphome');
      expect(wifi.txtRecords['mac'], '112233445566');

      final DiscoveredNearbyDevice bleStrongest = merged[1];
      expect(bleStrongest.displayName, 'SwitchBot Bot');
      expect(bleStrongest.rssi, -48);
      expect(bleStrongest.protocolHint, 'switchbot');

      final DiscoveredNearbyDevice bleMerged = merged[2];
      expect(bleMerged.id, 'ble:aa:bb:cc:dd:ee:ff');
      expect(bleMerged.displayName, 'ShellyBLU H&T');
      expect(bleMerged.rssi, -59);
      expect(bleMerged.serviceUuids, <String>['180f', 'fcd2']);
      expect(bleMerged.manufacturerIds, <int>[0x0BA9]);
      expect(bleMerged.protocolHint, 'bthome');
    });

    test('merges Wi-Fi mDNS and SSDP hits sharing host and port preferring mDNS specificity', () {
      final List<DiscoveredNearbyDevice> merged =
          NearbyDeviceClassifier.deduplicateAndMerge(
            const <DiscoveredNearbyDevice>[
              DiscoveredNearbyDevice(
                id: 'wifi:ssdp:192.168.1.10:80',
                transport: NearbyTransport.wifi,
                displayName: '192.168.1.10',
                host: '192.168.1.10',
                port: 80,
                serviceType: 'ssdp:urn:schemas-upnp-org:device:basic:1',
                txtRecords: <String, String>{'server': 'Linux/3.14 UPnP/1.0 IpBridge/1.26.0'},
              ),
              DiscoveredNearbyDevice(
                id: 'wifi:_hue._tcp:philips-hue',
                transport: NearbyTransport.wifi,
                displayName: 'Philips Hue Bridge',
                host: '192.168.1.10',
                port: 80,
                serviceType: '_hue._tcp.',
                txtRecords: <String, String>{'bridgeid': '001788FFFE123456'},
              ),
            ],
          );

      expect(merged, hasLength(1));
      expect(merged.first.displayName, 'Philips Hue Bridge');
      expect(merged.first.serviceType, '_hue._tcp');
      expect(merged.first.protocolHint, 'hue');
      expect(merged.first.txtRecords['bridgeid'], '001788FFFE123456');
      expect(
        merged.first.txtRecords['server'],
        'Linux/3.14 UPnP/1.0 IpBridge/1.26.0',
      );
    });
  });

  group('InMemoryNearbyDeviceScanner', () {
    test('enforces bounded scan lifecycle, deduplicates updates, and cleans up on stop', () async {
      final InMemoryNearbyDeviceScanner scanner = InMemoryNearbyDeviceScanner(
        radioStatus: const NearbyRadioStatus(
          wifiState: NearbyRadioState.scanning,
          bluetoothState: NearbyRadioState.scanning,
        ),
        autoComplete: false,
      );

      final List<NearbyScanEvent> events = <NearbyScanEvent>[];
      final StreamSubscription<NearbyScanEvent> sub = scanner
          .scanNearby(duration: const Duration(seconds: 30))
          .listen(events.add);

      await Future<void>.delayed(Duration.zero);
      expect(scanner.isScanning, isTrue);
      expect(scanner.startScanCalls, 1);
      expect(scanner.lastRequestedDuration, const Duration(seconds: 15));

      scanner.emitDevices(const <DiscoveredNearbyDevice>[
        DiscoveredNearbyDevice(
          id: 'ble:aa:bb:cc:dd:ee:01',
          transport: NearbyTransport.bluetooth,
          displayName: 'Govee_H5075',
          rssi: -75,
        ),
      ]);
      scanner.emitDevices(const <DiscoveredNearbyDevice>[
        DiscoveredNearbyDevice(
          id: 'ble:AA:BB:CC:DD:EE:01',
          transport: NearbyTransport.bluetooth,
          displayName: 'Govee_H5075',
          rssi: -52,
          manufacturerIds: <int>[0xEC88],
        ),
      ]);
      await Future<void>.delayed(Duration.zero);

      expect(events.last.isScanning, isTrue);
      expect(events.last.devices, hasLength(1));
      expect(events.last.devices.first.rssi, -52);
      expect(events.last.devices.first.protocolHint, 'govee');

      await scanner.stopScan();
      await Future<void>.delayed(Duration.zero);

      expect(scanner.isScanning, isFalse);
      expect(scanner.stopScanCalls, 1);
      expect(events.last.isDone, isTrue);
      expect(events.last.isScanning, isFalse);
      await sub.cancel();
    });

    test('reports partial radio availability and full permission denial cleanly', () async {
      final InMemoryNearbyDeviceScanner partialScanner =
          InMemoryNearbyDeviceScanner(
            radioStatus: const NearbyRadioStatus(
              wifiState: NearbyRadioState.scanning,
              bluetoothState: NearbyRadioState.permissionDenied,
              bluetoothMessage: 'Chưa cấp quyền quét Bluetooth.',
            ),
            initialDevices: const <DiscoveredNearbyDevice>[
              DiscoveredNearbyDevice(
                id: 'wifi:192.168.1.30:80',
                transport: NearbyTransport.wifi,
                displayName: 'WLED Strip',
                host: '192.168.1.30',
                port: 80,
                serviceType: '_wled._tcp',
              ),
            ],
          );

      final List<NearbyScanEvent> partialEvents = await partialScanner
          .scanNearby()
          .toList();
      expect(partialEvents, isNotEmpty);
      expect(partialEvents.last.isDone, isTrue);
      expect(partialEvents.last.radioStatus.wifiState, NearbyRadioState.ready);
      expect(
        partialEvents.last.radioStatus.bluetoothState,
        NearbyRadioState.permissionDenied,
      );
      expect(partialEvents.last.devices, hasLength(1));
      expect(partialEvents.last.devices.first.protocolHint, 'wled');

      final InMemoryNearbyDeviceScanner deniedScanner =
          InMemoryNearbyDeviceScanner(
            radioStatus: const NearbyRadioStatus(
              wifiState: NearbyRadioState.permissionDenied,
              bluetoothState: NearbyRadioState.permissionDenied,
              wifiMessage: 'Wi-Fi nearby permission denied',
              bluetoothMessage: 'Bluetooth permission denied',
            ),
          );

      final List<NearbyScanEvent> deniedEvents = await deniedScanner
          .scanNearby()
          .toList();
      expect(deniedEvents, hasLength(1));
      expect(deniedEvents.single.isDone, isTrue);
      expect(deniedEvents.single.isScanning, isFalse);
      expect(deniedEvents.single.radioStatus.anyAvailable, isFalse);
      expect(deniedEvents.single.radioStatus.anyPermissionDenied, isTrue);
    });
  });

  group('MethodChannelNearbyDeviceScanner', () {
    const String eventChannelName = 'vn.aegis.companion/nearby_scanner_events';
    final TestDefaultBinaryMessenger messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

    tearDown(() {
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.nearbyScanner,
        null,
      );
      messenger.setMockMethodCallHandler(
        const MethodChannel(eventChannelName),
        null,
      );
    });

    test('invokes startScan/stopScan over MethodChannel, deduplicates EventChannel snapshots, and stops on cancel', () async {
      final List<MethodCall> recordedCalls = <MethodCall>[];
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.nearbyScanner,
        (MethodCall call) async {
          recordedCalls.add(call);
          return null;
        },
      );

      bool eventListening = false;
      messenger.setMockMethodCallHandler(
        const MethodChannel(eventChannelName),
        (MethodCall call) async {
          if (call.method == 'listen') {
            eventListening = true;
          } else if (call.method == 'cancel') {
            eventListening = false;
          }
          return null;
        },
      );

      Future<void> emitNativeEvent(Map<String, Object?> payload) async {
        final ByteData encoded = const StandardMethodCodec().encodeSuccessEnvelope(
          payload,
        );
        await messenger.handlePlatformMessage(
          eventChannelName,
          encoded,
          (ByteData? _) {},
        );
      }

      final MethodChannelNearbyDeviceScanner scanner =
          MethodChannelNearbyDeviceScanner();
      final List<NearbyScanEvent> received = <NearbyScanEvent>[];

      // Request 1s -> clamped to 3000ms minimum bound.
      final StreamSubscription<NearbyScanEvent> sub = scanner
          .scanNearby(duration: const Duration(seconds: 1))
          .listen(received.add);

      await Future<void>.delayed(Duration.zero);
      expect(eventListening, isTrue);
      expect(recordedCalls.map((MethodCall c) => c.method), contains('startScan'));
      final MethodCall startCall = recordedCalls.firstWhere(
        (MethodCall c) => c.method == 'startScan',
      );
      expect(
        (startCall.arguments as Map<Object?, Object?>)['durationMs'],
        3000,
      );

      await emitNativeEvent(<String, Object?>{
        'is_scanning': true,
        'is_done': false,
        'elapsed_ms': 400,
        'duration_ms': 3000,
        'radio_status': <String, Object?>{
          'wifi_state': 'scanning',
          'bluetooth_state': 'disabled',
          'bluetooth_message': 'Bluetooth đang tắt',
        },
        'devices': <Map<String, Object?>>[
          <String, Object?>{
            'id': 'ble:AA:11:22:33:44:55',
            'transport': 'bluetooth',
            'display_name': 'AA:11:22:33:44:55',
            'rssi': -78,
            'service_uuids': <String>['0000fff6-0000-1000-8000-00805f9b34fb'],
          },
          <String, Object?>{
            'id': 'ble:aa:11:22:33:44:55',
            'transport': 'bluetooth',
            'display_name': 'Matter Plug',
            'rssi': -60,
            'service_uuids': <String>['fff6'],
          },
        ],
      });

      await Future<void>.delayed(Duration.zero);
      expect(received, hasLength(1));
      expect(received.first.radioStatus.wifiState, NearbyRadioState.scanning);
      expect(
        received.first.radioStatus.bluetoothState,
        NearbyRadioState.disabled,
      );
      expect(received.first.devices, hasLength(1));
      expect(received.first.devices.first.displayName, 'Matter Plug');
      expect(received.first.devices.first.rssi, -60);
      expect(received.first.devices.first.protocolHint, 'matter_ble');

      // Cancelling stream must trigger native stopScan for battery safety.
      await sub.cancel();
      await Future<void>.delayed(Duration.zero);
      expect(recordedCalls.map((MethodCall c) => c.method), contains('stopScan'));
    });

    test('degrades gracefully when native plugin is missing', () async {
      final MethodChannelNearbyDeviceScanner scanner =
          MethodChannelNearbyDeviceScanner();

      final List<NearbyScanEvent> events = await scanner.scanNearby().toList();
      expect(events, hasLength(1));
      expect(events.single.isScanning, isFalse);
      expect(events.single.isDone, isTrue);
      expect(
        events.single.radioStatus.wifiState,
        NearbyRadioState.unavailable,
      );
      expect(
        events.single.radioStatus.bluetoothState,
        NearbyRadioState.unavailable,
      );
    });
  });
}
