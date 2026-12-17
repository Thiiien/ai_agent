import 'dart:io';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:aegis_companion/platform_adapters/method_channel_adapters.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('DeviceLocationStatus & DeviceLocationResult', () {
    test('parses all wire status values and falls back to unavailable', () {
      expect(DeviceLocationStatus.parse('ok'), DeviceLocationStatus.ok);
      expect(
        DeviceLocationStatus.parse('permission_denied'),
        DeviceLocationStatus.permissionDenied,
      );
      expect(
        DeviceLocationStatus.parse('service_disabled'),
        DeviceLocationStatus.serviceDisabled,
      );
      expect(
        DeviceLocationStatus.parse('unavailable'),
        DeviceLocationStatus.unavailable,
      );
      expect(
        DeviceLocationStatus.parse('  PERMISSION_DENIED '),
        DeviceLocationStatus.permissionDenied,
      );
      expect(
        DeviceLocationStatus.parse('unknown_status'),
        DeviceLocationStatus.unavailable,
      );
      expect(DeviceLocationStatus.parse(null), DeviceLocationStatus.unavailable);
    });

    test('parses valid ok payload with coordinates and trims locality', () {
      final DeviceLocationResult parsed = DeviceLocationResult.fromJson(
        <String, dynamic>{
          'status': 'ok',
          'latitude': 21.0285,
          'longitude': 105.8542,
          'locality_name': '  Hà Nội  ',
        },
      );

      expect(parsed.status, DeviceLocationStatus.ok);
      expect(parsed.isOk, isTrue);
      expect(parsed.latitude, 21.0285);
      expect(parsed.longitude, 105.8542);
      expect(parsed.localityName, 'Hà Nội');
      expect(
        parsed,
        equals(
          const DeviceLocationResult(
            status: DeviceLocationStatus.ok,
            latitude: 21.0285,
            longitude: 105.8542,
            localityName: 'Hà Nội',
          ),
        ),
      );
    });

    test('accepts valid boundary coordinates and normalizes blank locality to null', () {
      final DeviceLocationResult parsed = DeviceLocationResult.fromJson(
        <String, dynamic>{
          'status': 'ok',
          'latitude': -90,
          'longitude': 180,
          'locality_name': '   ',
        },
      );

      expect(parsed.status, DeviceLocationStatus.ok);
      expect(parsed.isOk, isTrue);
      expect(parsed.latitude, -90.0);
      expect(parsed.longitude, 180.0);
      expect(parsed.localityName, isNull);
    });

    test('degrades to unavailable when ok payload has invalid or out-of-range coordinates', () {
      final List<Map<String, dynamic>> invalidPayloads = <Map<String, dynamic>>[
        <String, dynamic>{'status': 'ok'},
        <String, dynamic>{'status': 'ok', 'latitude': 21.0},
        <String, dynamic>{'status': 'ok', 'latitude': double.nan, 'longitude': 105.8},
        <String, dynamic>{'status': 'ok', 'latitude': double.infinity, 'longitude': 105.8},
        <String, dynamic>{'status': 'ok', 'latitude': 21.0, 'longitude': double.negativeInfinity},
        <String, dynamic>{'status': 'ok', 'latitude': 90.0001, 'longitude': 105.8},
        <String, dynamic>{'status': 'ok', 'latitude': -90.0001, 'longitude': 105.8},
        <String, dynamic>{'status': 'ok', 'latitude': 21.0, 'longitude': 180.0001},
        <String, dynamic>{'status': 'ok', 'latitude': 21.0, 'longitude': -180.0001},
        <String, dynamic>{'status': 'ok', 'latitude': '21.0', 'longitude': '105.8'},
      ];

      for (final Map<String, dynamic> payload in invalidPayloads) {
        final DeviceLocationResult result = DeviceLocationResult.fromJson(payload);
        expect(
          result.status,
          DeviceLocationStatus.unavailable,
          reason: 'Expected unavailable for payload $payload',
        );
        expect(result.isOk, isFalse);
        expect(result.latitude, isNull);
        expect(result.longitude, isNull);
        expect(result.localityName, isNull);
      }
    });

    test('strips coordinates when status is non-ok', () {
      final DeviceLocationResult denied = DeviceLocationResult.fromJson(
        <String, dynamic>{
          'status': 'permission_denied',
          'latitude': 21.0,
          'longitude': 105.8,
          'locality_name': 'Hà Nội',
        },
      );
      expect(denied.status, DeviceLocationStatus.permissionDenied);
      expect(denied.isOk, isFalse);
      expect(denied.latitude, isNull);
      expect(denied.longitude, isNull);
      expect(denied.localityName, isNull);
    });
  });

  group('InMemoryLocationAdapter', () {
    test('does not grant permission until requestPermission is true', () async {
      final InMemoryLocationAdapter adapter = InMemoryLocationAdapter(
        permissionGranted: false,
        grantPermissionOnRequest: true,
        nextResult: const DeviceLocationResult(
          status: DeviceLocationStatus.ok,
          latitude: 10.7769,
          longitude: 106.7009,
          localityName: 'TP. Hồ Chí Minh',
        ),
      );

      final DeviceLocationResult silent = await adapter.getCurrentLocation(
        requestPermission: false,
      );
      expect(silent.status, DeviceLocationStatus.permissionDenied);
      expect(adapter.permissionGranted, isFalse);
      expect(adapter.lastRequestPermission, isFalse);

      final DeviceLocationResult prompted = await adapter.getCurrentLocation(
        requestPermission: true,
      );
      expect(prompted.status, DeviceLocationStatus.ok);
      expect(prompted.localityName, 'TP. Hồ Chí Minh');
      expect(adapter.permissionGranted, isTrue);
      expect(adapter.lastRequestPermission, isTrue);
      expect(adapter.getCurrentLocationCalls, 2);
    });

    test('remains permissionDenied when grantPermissionOnRequest is false', () async {
      final InMemoryLocationAdapter adapter = InMemoryLocationAdapter(
        permissionGranted: false,
        grantPermissionOnRequest: false,
      );

      final DeviceLocationResult result = await adapter.getCurrentLocation(
        requestPermission: true,
      );
      expect(result.status, DeviceLocationStatus.permissionDenied);
      expect(adapter.permissionGranted, isFalse);
    });
  });

  group('MethodChannelLocationAdapter', () {
    final TestDefaultBinaryMessenger messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

    tearDown(() {
      messenger.setMockMethodCallHandler(PlatformChannelNames.location, null);
    });

    test('forwards requestPermission flag and decodes ok, permission_denied, service_disabled, unavailable', () async {
      final List<bool> receivedFlags = <bool>[];
      Map<String, Object?> nextWireResponse = <String, Object?>{
        'status': 'permission_denied',
      };

      messenger.setMockMethodCallHandler(
        PlatformChannelNames.location,
        (MethodCall call) async {
          expect(call.method, 'getCurrentLocation');
          final Map<Object?, Object?> args =
              call.arguments as Map<Object?, Object?>;
          receivedFlags.add(args['requestPermission'] as bool);
          return nextWireResponse;
        },
      );

      final MethodChannelLocationAdapter adapter =
          MethodChannelLocationAdapter();

      final DeviceLocationResult denied = await adapter.getCurrentLocation(
        requestPermission: false,
      );
      expect(denied.status, DeviceLocationStatus.permissionDenied);

      nextWireResponse = <String, Object?>{
        'status': 'ok',
        'latitude': 16.0544,
        'longitude': 108.2022,
        'locality_name': 'Đà Nẵng',
      };
      final DeviceLocationResult ok = await adapter.getCurrentLocation(
        requestPermission: true,
      );
      expect(ok.status, DeviceLocationStatus.ok);
      expect(ok.latitude, 16.0544);
      expect(ok.longitude, 108.2022);
      expect(ok.localityName, 'Đà Nẵng');

      nextWireResponse = <String, Object?>{'status': 'service_disabled'};
      final DeviceLocationResult disabled = await adapter.getCurrentLocation();
      expect(disabled.status, DeviceLocationStatus.serviceDisabled);

      nextWireResponse = <String, Object?>{'status': 'unavailable'};
      final DeviceLocationResult unavailable =
          await adapter.getCurrentLocation();
      expect(unavailable.status, DeviceLocationStatus.unavailable);

      expect(receivedFlags, equals(<bool>[false, true, false, false]));
    });

    test('degrades cleanly to unavailable on MissingPluginException, PlatformException, null, or invalid coordinates', () async {
      final MethodChannelLocationAdapter adapter =
          MethodChannelLocationAdapter();

      // 1. No handler registered -> MissingPluginException
      expect(
        (await adapter.getCurrentLocation()).status,
        DeviceLocationStatus.unavailable,
      );

      // 2. PlatformException
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.location,
        (MethodCall call) async {
          throw PlatformException(
            code: 'LOCATION_ERROR',
            message: 'Sensor fault',
          );
        },
      );
      expect(
        (await adapter.getCurrentLocation()).status,
        DeviceLocationStatus.unavailable,
      );

      // 3. Null response
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.location,
        (MethodCall call) async => null,
      );
      expect(
        (await adapter.getCurrentLocation()).status,
        DeviceLocationStatus.unavailable,
      );

      // 4. Out-of-range coordinates from native layer
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.location,
        (MethodCall call) async => <String, Object?>{
          'status': 'ok',
          'latitude': 120.5,
          'longitude': 200.0,
          'locality_name': 'Invalid',
        },
      );
      final DeviceLocationResult invalid = await adapter.getCurrentLocation();
      expect(invalid.status, DeviceLocationStatus.unavailable);
      expect(invalid.latitude, isNull);
      expect(invalid.longitude, isNull);
    });
  });

  test('CompanionController accepts optional LocationPort without breaking existing callers', () {
    final InMemoryLocationAdapter location = InMemoryLocationAdapter();
    final CompanionController controller = CompanionController(
      vault: InMemorySecureVault(),
      transport: FakeAssistantTransport(),
      voice: InMemoryVoiceAdapter(),
      biometric: InMemoryBiometricAdapter(),
      capabilities: InMemoryDeviceCapabilityAdapter(),
      qrScanner: InMemoryQrScanner(),
      location: location,
    );

    expect(controller.location, same(location));
  });

  test(
    'Android and iOS native host wiring declare coarse-only location, zero Play Services, and teardown cleanup',
    () {
      final String manifest = File(
        'android/app/src/main/AndroidManifest.xml',
      ).readAsStringSync();
      expect(
        manifest,
        contains('android.permission.ACCESS_COARSE_LOCATION'),
      );
      expect(
        manifest,
        contains('android.permission.ACCESS_FINE_LOCATION'),
      );
      expect(
        manifest,
        isNot(contains('android.permission.ACCESS_BACKGROUND_LOCATION')),
      );

      final String gradle = File(
        'android/app/build.gradle.kts',
      ).readAsStringSync();
      expect(gradle, isNot(contains('play-services-location')));
      expect(gradle, isNot(contains('com.google.android.gms')));

      final String providerKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/DeviceLocationProvider.kt',
      ).readAsStringSync();
      expect(providerKt, contains('vn.aegis.companion/location'));
      expect(providerKt, contains('LocationManager'));
      expect(providerKt, contains('Geocoder'));
      expect(providerKt, contains('ACCESS_COARSE_LOCATION'));
      expect(providerKt, contains('SecurityException'));
      expect(providerKt, contains('CancellationSignal'));
      expect(providerKt, contains('removeUpdates'));
      expect(providerKt, contains('fun dispose()'));
      expect(providerKt, isNot(contains('com.google.android.gms')));

      final String mainActivityKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/MainActivity.kt',
      ).readAsStringSync();
      expect(mainActivityKt, contains('DeviceLocationProvider.METHOD_CHANNEL'));
      expect(mainActivityKt, contains('locationProvider.onRequestPermissionsResult'));
      expect(mainActivityKt, contains('locationProvider.dispose()'));

      final String appDelegateSwift = File(
        'ios/Runner/AppDelegate.swift',
      ).readAsStringSync();
      expect(appDelegateSwift, contains('vn.aegis.companion/location'));
      expect(appDelegateSwift, contains('"status": "unavailable"'));
    },
  );
}
