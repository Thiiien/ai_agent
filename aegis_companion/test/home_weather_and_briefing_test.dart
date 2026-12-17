import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

class _DelayedLocationAdapter implements LocationPort {
  _DelayedLocationAdapter(this.completer);

  final Completer<DeviceLocationResult> completer;
  int calls = 0;
  bool? lastRequestPermission;

  @override
  Future<DeviceLocationResult> getCurrentLocation({
    bool requestPermission = false,
  }) {
    calls += 1;
    lastRequestPermission = requestPermission;
    return completer.future;
  }
}

void main() {
  PairedCredentials aliceCreds() => const PairedCredentials(
    baseUrl: 'http://192.168.1.10:8001',
    userId: 'alice',
    token: 'ag_alice_token_01',
  );

  WeatherSnapshot sampleWeather({
    String conditionLabel = 'Có mây',
    String iconKey = 'partly_cloudy',
    String locationName = 'Hà Nội',
    double temperatureC = 27.4,
    double apparentTemperatureC = 29.8,
    int humidityPercent = 72,
    double windSpeedKmh = 11.6,
    double pressureHpa = 1011.2,
  }) => WeatherSnapshot(
    temperatureC: temperatureC,
    apparentTemperatureC: apparentTemperatureC,
    humidityPercent: humidityPercent,
    windSpeedKmh: windSpeedKmh,
    pressureHpa: pressureHpa,
    weatherCode: 2,
    isDay: true,
    conditionLabel: conditionLabel,
    iconKey: iconKey,
    locationName: locationName,
    latitude: 21.03,
    longitude: 105.85,
    updatedAt: '2026-12-17T02:30:00Z',
    cached: false,
  );

  test(
    'CompanionController refreshes weather asynchronously without blocking refreshWorkspace, tolerates failures without marking Core offline, retains prior weather on transient error, and clears on unpair',
    () async {
      final Completer<DeviceLocationResult> locationGate =
          Completer<DeviceLocationResult>();
      final _DelayedLocationAdapter delayedLocation = _DelayedLocationAdapter(
        locationGate,
      );
      final FakeAssistantTransport transport = FakeAssistantTransport()
        ..weatherSnapshot = sampleWeather();
      transport.tasks.add(
        const TaskItem(
          id: 1,
          title: 'Kiểm tra lịch hôm nay',
          status: 'pending',
          dueDate: '2026-12-17',
        ),
      );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        location: delayedLocation,
      );
      addTearDown(controller.dispose);

      // refreshWorkspace completes even while location lookup is still pending
      await controller.initialize();
      expect(controller.tasks, hasLength(1));
      expect(controller.isCoreOnline, isTrue);
      expect(delayedLocation.calls, 1);
      expect(delayedLocation.lastRequestPermission, isFalse);
      expect(controller.isLoadingWeather, isTrue);
      expect(controller.weather, isNull);

      // Complete location lookup -> weather loads asynchronously
      locationGate.complete(
        const DeviceLocationResult(
          status: DeviceLocationStatus.ok,
          latitude: 21.0285,
          longitude: 105.8542,
          localityName: 'Hà Nội',
        ),
      );
      await Future<void>.delayed(Duration.zero);
      await Future<void>.delayed(Duration.zero);

      expect(controller.isLoadingWeather, isFalse);
      expect(controller.weatherLocationStatus, DeviceLocationStatus.ok);
      expect(controller.weather, isNotNull);
      expect(controller.weather!.locationName, 'Hà Nội');
      expect(controller.isCoreOnline, isTrue);

      // Subsequent weather transport failure NEVER marks Core offline and retains prior weather
      transport.weatherError = const AssistantOfflineException(
        'Weather gateway offline',
      );
      await controller.refreshWeather(requestPermission: false);
      expect(controller.isCoreOnline, isTrue);
      expect(controller.isLoadingWeather, isFalse);
      expect(controller.weather, isNotNull);
      expect(controller.weather!.locationName, 'Hà Nội');

      // Transient null snapshot also retains prior weather
      transport.weatherError = null;
      transport.weatherSnapshot = null;
      await controller.refreshWeather(requestPermission: false);
      expect(controller.isCoreOnline, isTrue);
      expect(controller.weather, isNotNull);

      // Unpair clears weather state cleanly
      await controller.unpair();
      expect(controller.weather, isNull);
      expect(controller.weatherLocationStatus, isNull);
      expect(controller.isLoadingWeather, isFalse);
    },
  );

  testWidgets(
    'Unified Home Briefing panel integrates weather block at top above divider with >= 48dp refresh control, all 4 sub-metrics, fallback location, all 10 icon keys, Light & Dark modes, and zero overflow at 360px @ 1.4x Dynamic Type',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(360, 740));
      addTearDown(() {
        tester.binding.setSurfaceSize(null);
        tester.platformDispatcher.clearPlatformBrightnessTestValue();
      });

      final FakeAssistantTransport transport = FakeAssistantTransport()
        ..weatherSnapshot = sampleWeather();
      transport.connectedDevices.add(
        const ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:living_temp',
          externalId: 'sensor.living_temp',
          name: 'Cảm biến phòng khách',
          area: 'Phòng khách',
          controlType: 'sensor',
          state: '24.5',
          attributes: <String, Object?>{'value': 24.5, 'unit': '°C'},
          riskTier: 'low',
        ),
      );
      transport.tasks.add(
        const TaskItem(
          id: 10,
          title: 'Chuẩn bị tài liệu họp',
          status: 'pending',
          dueDate: '2026-12-17',
        ),
      );

      final InMemoryLocationAdapter location = InMemoryLocationAdapter(
        permissionGranted: true,
        nextResult: const DeviceLocationResult(
          status: DeviceLocationStatus.ok,
          latitude: 21.0285,
          longitude: 105.8542,
          localityName: 'Hà Nội',
        ),
      );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        location: location,
      );
      addTearDown(controller.dispose);

      Future<void> pumpForBrightness(Brightness brightness) async {
        tester.platformDispatcher.platformBrightnessTestValue = brightness;
        await tester.pumpWidget(
          MediaQuery(
            data: MediaQueryData(
              size: const Size(360, 740),
              textScaler: const TextScaler.linear(1.4),
              platformBrightness: brightness,
            ),
            child: AegisCompanionApp(
              controller: controller,
              clock: () => DateTime(2026, 12, 17, 9, 0),
            ),
          ),
        );
        await tester.pumpAndSettle();
      }

      // Dark Mode (Midnight Slate) @ 360px & 1.4x Dynamic Type
      await pumpForBrightness(Brightness.dark);
      expect(tester.takeException(), isNull);

      final Finder greetingFinder = find.text('Chào buổi sáng!');
      final Finder weatherCardFinder = find.byKey(
        const Key('home_weather_card'),
      );
      final Finder briefingCardFinder = find.byKey(
        const Key('home_briefing_card'),
      );
      final Finder dividerFinder = find.byKey(
        const Key('home_weather_briefing_divider'),
      );
      final Finder actionTileFinder = find.byKey(
        const Key('home_briefing_action_tile'),
      );
      expect(greetingFinder, findsOneWidget);
      expect(briefingCardFinder, findsOneWidget);
      expect(
        find.descendant(of: briefingCardFinder, matching: weatherCardFinder),
        findsOneWidget,
      );
      expect(
        find.descendant(of: briefingCardFinder, matching: dividerFinder),
        findsOneWidget,
      );
      expect(
        find.descendant(of: briefingCardFinder, matching: actionTileFinder),
        findsOneWidget,
      );

      // Unified panel order: Greeting -> Briefing Card containing Weather -> Divider -> Briefing Action Tile
      final double greetingY = tester.getTopLeft(greetingFinder).dy;
      final double briefingY = tester.getTopLeft(briefingCardFinder).dy;
      final double weatherY = tester.getTopLeft(weatherCardFinder).dy;
      final double dividerY = tester.getTopLeft(dividerFinder).dy;
      final double actionTileY = tester.getTopLeft(actionTileFinder).dy;
      expect(briefingY, greaterThan(greetingY));
      expect(weatherY, greaterThanOrEqualTo(briefingY));
      expect(dividerY, greaterThan(weatherY));
      expect(actionTileY, greaterThan(dividerY));

      // >= 48dp refresh control inside weather block refreshes weather on tap
      final Finder refreshButtonFinder = find.descendant(
        of: weatherCardFinder,
        matching: find.byKey(const Key('home_weather_refresh_button')),
      );
      expect(refreshButtonFinder, findsOneWidget);
      final Size refreshSize = tester.getSize(refreshButtonFinder);
      expect(refreshSize.width, greaterThanOrEqualTo(48));
      expect(refreshSize.height, greaterThanOrEqualTo(48));

      // Weather Hero Card displays vector icon, Vietnamese condition, location, temp, and all 4 sub-metrics
      expect(
        find.descendant(
          of: weatherCardFinder,
          matching: find.byType(Icon),
        ),
        findsWidgets,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('Có mây')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('Hà Nội')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('27°C')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('Cảm nhận')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('30°C')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('Độ ẩm')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('72%')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('Gió')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('12 km/h')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('Áp suất')),
        findsOneWidget,
      );
      expect(
        find.descendant(of: weatherCardFinder, matching: find.text('1011 hPa')),
        findsOneWidget,
      );

      // Streamlined Home Briefing: deleted tiles absent; Task hôm nay + indoor Nhiệt độ phòng coexist with outdoor weather
      expect(find.byKey(const Key('briefing_metric_approvals')), findsNothing);
      expect(
        find.byKey(const Key('briefing_metric_active_devices')),
        findsNothing,
      );
      expect(find.text('Chờ duyệt'), findsNothing);
      expect(find.text('Thiết bị bật'), findsNothing);
      expect(find.text('Phiên chat'), findsNothing);
      expect(
        find.descendant(
          of: find.byKey(const Key('briefing_metric_tasks')),
          matching: find.text('Task hôm nay'),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: find.byKey(const Key('briefing_metric_environment')),
          matching: find.text('Nhiệt độ phòng'),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: find.byKey(const Key('briefing_metric_environment')),
          matching: find.text('24.5 °C'),
        ),
        findsOneWidget,
      );

      // Light Mode @ 360px & 1.4x Dynamic Type + refresh button tap loads updated weather with fallback location name
      transport.weatherSnapshot = sampleWeather(
        locationName: '',
        iconKey: 'sunny',
        conditionLabel: 'Trời quang',
        temperatureC: 31.0,
      );
      await tester.tap(refreshButtonFinder);
      await tester.pumpAndSettle();
      await pumpForBrightness(Brightness.light);
      expect(tester.takeException(), isNull);
      expect(
        find.descendant(
          of: weatherCardFinder,
          matching: find.text('Vị trí hiện tại'),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: weatherCardFinder,
          matching: find.text('31°C'),
        ),
        findsOneWidget,
      );

      // Verify all 10 WeatherIconKey values render cleanly with vector icons
      const List<String> allIconKeys = <String>[
        'sunny',
        'clear_night',
        'partly_cloudy',
        'partly_cloudy_night',
        'cloudy',
        'fog',
        'drizzle',
        'rain',
        'snow',
        'thunderstorm',
      ];
      for (final String key in allIconKeys) {
        transport.weatherSnapshot = sampleWeather(iconKey: key);
        await controller.refreshWeather(requestPermission: false);
        await tester.pumpAndSettle();
        expect(tester.takeException(), isNull);
        expect(
          find.descendant(
            of: weatherCardFinder,
            matching: find.byKey(const Key('home_weather_condition_icon')),
          ),
          findsOneWidget,
        );
      }
    },
  );

  testWidgets(
    'Permission-denied CTA requests location permission and loads weather; serviceDisabled offers retry CTA without marking Core offline',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(360, 740));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport()
        ..weatherSnapshot = sampleWeather(locationName: 'Đà Nẵng');
      final InMemoryLocationAdapter location = InMemoryLocationAdapter(
        permissionGranted: false,
        grantPermissionOnRequest: true,
        nextResult: const DeviceLocationResult(
          status: DeviceLocationStatus.ok,
          latitude: 16.0544,
          longitude: 108.2022,
          localityName: 'Đà Nẵng',
        ),
      );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        location: location,
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(
        MediaQuery(
          data: const MediaQueryData(
            size: Size(360, 740),
            textScaler: TextScaler.linear(1.4),
          ),
          child: AegisCompanionApp(
            controller: controller,
            clock: () => DateTime(2026, 12, 17, 10, 0),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Permission denied on initial non-prompt refresh -> inline CTA strip inside unified briefing panel, Core stays online
      expect(tester.takeException(), isNull);
      expect(controller.isCoreOnline, isTrue);
      expect(location.lastRequestPermission, isFalse);
      final Finder briefingCard = find.byKey(const Key('home_briefing_card'));
      expect(
        find.descendant(
          of: briefingCard,
          matching: find.byKey(const Key('home_weather_permission_card')),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: briefingCard,
          matching: find.byKey(const Key('home_weather_briefing_divider')),
        ),
        findsOneWidget,
      );
      expect(find.byKey(const Key('home_weather_card')), findsNothing);

      final Finder ctaButton = find.byKey(
        const Key('home_weather_enable_location_button'),
      );
      expect(ctaButton, findsOneWidget);
      final Size ctaSize = tester.getSize(ctaButton);
      expect(ctaSize.width, greaterThanOrEqualTo(48));
      expect(ctaSize.height, greaterThanOrEqualTo(48));

      // Tapping CTA requests permission (requestPermission: true) -> weather block loads inside same unified panel
      await tester.tap(ctaButton);
      await tester.pumpAndSettle();
      expect(location.lastRequestPermission, isTrue);
      expect(
        find.descendant(
          of: briefingCard,
          matching: find.byKey(const Key('home_weather_card')),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: briefingCard,
          matching: find.byKey(const Key('home_weather_briefing_divider')),
        ),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('home_weather_permission_card')),
        findsNothing,
      );
      expect(find.text('Đà Nẵng'), findsOneWidget);

      // Now test serviceDisabled flow on a fresh controller
      final InMemoryLocationAdapter disabledLocation = InMemoryLocationAdapter(
        permissionGranted: true,
        nextResult: const DeviceLocationResult(
          status: DeviceLocationStatus.serviceDisabled,
        ),
      );
      final CompanionController controller2 = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        location: disabledLocation,
      );
      addTearDown(controller2.dispose);

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller2,
          clock: () => DateTime(2026, 12, 17, 10, 0),
        ),
      );
      await tester.pumpAndSettle();

      expect(
        find.descendant(
          of: briefingCard,
          matching: find.byKey(const Key('home_weather_permission_card')),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: briefingCard,
          matching: find.byKey(const Key('home_weather_briefing_divider')),
        ),
        findsOneWidget,
      );
      expect(find.byKey(const Key('home_weather_card')), findsNothing);

      // User turns on location services and taps retry -> requestPermission: false -> weather loads inside unified panel
      disabledLocation.nextResult = const DeviceLocationResult(
        status: DeviceLocationStatus.ok,
        latitude: 16.0544,
        longitude: 108.2022,
        localityName: 'Đà Nẵng',
      );
      await tester.tap(
        find.byKey(const Key('home_weather_enable_location_button')),
      );
      await tester.pumpAndSettle();
      expect(disabledLocation.lastRequestPermission, isFalse);
      expect(
        find.descendant(
          of: briefingCard,
          matching: find.byKey(const Key('home_weather_card')),
        ),
        findsOneWidget,
      );
      expect(controller2.isCoreOnline, isTrue);
    },
  );

  testWidgets(
    'Omits weather card cleanly when location port is null or unavailable, and shows Cảnh báo tile in Home Briefing when bridge alerts exist without a temp sensor',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.deviceAlerts.add(
        const BridgeAlertEvent(
          alertId: 'alrt_home_1',
          bridgeId: 'b1',
          deviceId: 'b1:smoke_1',
          severity: 'warning',
          title: 'Cảnh báo nhiệt bếp',
          message: 'Nhiệt độ khu vực bếp tăng cao',
          timestamp: '2026-12-17T08:00:00Z',
        ),
      );

      final InMemoryLocationAdapter unavailableLocation =
          InMemoryLocationAdapter(
            permissionGranted: true,
            nextResult: const DeviceLocationResult(
              status: DeviceLocationStatus.unavailable,
            ),
          );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        location: unavailableLocation,
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          clock: () => DateTime(2026, 12, 17, 9, 0),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('home_briefing_card')), findsOneWidget);
      expect(find.byKey(const Key('home_weather_card')), findsNothing);
      expect(
        find.byKey(const Key('home_weather_permission_card')),
        findsNothing,
      );
      expect(
        find.byKey(const Key('home_weather_briefing_divider')),
        findsNothing,
      );
      expect(find.byKey(const Key('briefing_metric_tasks')), findsOneWidget);
      expect(
        find.descendant(
          of: find.byKey(const Key('briefing_metric_environment')),
          matching: find.text('Cảnh báo'),
        ),
        findsOneWidget,
      );
      expect(find.text('Chờ duyệt'), findsNothing);
      expect(find.text('Thiết bị bật'), findsNothing);
      expect(find.text('Phiên chat'), findsNothing);

      // Also verify location == null collapses weather & divider cleanly
      final CompanionController nullLocationController = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(nullLocationController.dispose);

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: nullLocationController,
          clock: () => DateTime(2026, 12, 17, 9, 0),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('home_briefing_card')), findsOneWidget);
      expect(find.byKey(const Key('home_weather_card')), findsNothing);
      expect(
        find.byKey(const Key('home_weather_permission_card')),
        findsNothing,
      );
      expect(
        find.byKey(const Key('home_weather_briefing_divider')),
        findsNothing,
      );
    },
  );

  testWidgets(
    'Revoking location permission or disabling location after weather loaded clears stale weather and reveals permission card',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport()
        ..weatherSnapshot = sampleWeather(locationName: 'Hà Nội');
      final InMemoryLocationAdapter location = InMemoryLocationAdapter(
        permissionGranted: true,
        nextResult: const DeviceLocationResult(
          status: DeviceLocationStatus.ok,
          latitude: 21.0285,
          longitude: 105.8542,
          localityName: 'Hà Nội',
        ),
      );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        location: location,
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          clock: () => DateTime(2026, 12, 17, 9, 0),
        ),
      );
      await tester.pumpAndSettle();

      expect(controller.weather, isNotNull);
      expect(find.byKey(const Key('home_weather_card')), findsOneWidget);
      expect(
        find.byKey(const Key('home_weather_permission_card')),
        findsNothing,
      );

      // 1. Revoking permission clears weather and shows permission CTA card
      location.permissionGranted = false;
      await controller.refreshWeather(requestPermission: false);
      await tester.pumpAndSettle();

      expect(controller.weather, isNull);
      expect(
        controller.weatherLocationStatus,
        DeviceLocationStatus.permissionDenied,
      );
      expect(find.byKey(const Key('home_weather_card')), findsNothing);
      expect(
        find.byKey(const Key('home_weather_permission_card')),
        findsOneWidget,
      );

      // Reload weather, then disable device location service
      location.permissionGranted = true;
      await controller.refreshWeather(requestPermission: false);
      await tester.pumpAndSettle();
      expect(controller.weather, isNotNull);
      expect(find.byKey(const Key('home_weather_card')), findsOneWidget);

      // 2. Disabling location service also clears weather and reveals CTA card
      location.nextResult = const DeviceLocationResult(
        status: DeviceLocationStatus.serviceDisabled,
      );
      await controller.refreshWeather(requestPermission: false);
      await tester.pumpAndSettle();

      expect(controller.weather, isNull);
      expect(
        controller.weatherLocationStatus,
        DeviceLocationStatus.serviceDisabled,
      );
      expect(find.byKey(const Key('home_weather_card')), findsNothing);
      expect(
        find.byKey(const Key('home_weather_permission_card')),
        findsOneWidget,
      );
    },
  );

  test(
    'Concurrent refreshWorkspace while refreshWeather(requestPermission: true) is awaiting permission does not cancel or override permission request',
    () async {
      final Completer<DeviceLocationResult> permissionGate =
          Completer<DeviceLocationResult>();
      final List<bool> locationCalls = <bool>[];
      final _QueueLocationAdapter location = _QueueLocationAdapter(
        (bool requestPermission) {
          locationCalls.add(requestPermission);
          if (requestPermission) {
            return permissionGate.future;
          }
          return Future<DeviceLocationResult>.value(
            const DeviceLocationResult(
              status: DeviceLocationStatus.permissionDenied,
            ),
          );
        },
      );
      final FakeAssistantTransport transport = FakeAssistantTransport()
        ..weatherSnapshot = sampleWeather(locationName: 'Huế');

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        location: location,
      );
      addTearDown(controller.dispose);

      await controller.initialize();
      await Future<void>.delayed(Duration.zero);
      expect(locationCalls, <bool>[false]);
      expect(
        controller.weatherLocationStatus,
        DeviceLocationStatus.permissionDenied,
      );

      // Start interactive permission request (OS dialog pending)
      final Future<void> permissionRefresh = controller.refreshWeather(
        requestPermission: true,
      );
      expect(locationCalls, <bool>[false, true]);
      expect(controller.isLoadingWeather, isTrue);

      // Background refreshWorkspace fires while OS permission dialog is open
      await controller.refreshWorkspace();
      await Future<void>.delayed(Duration.zero);

      // Background refreshWeather(requestPermission: false) was ignored; no extra call
      expect(locationCalls, <bool>[false, true]);
      expect(controller.isLoadingWeather, isTrue);

      // User grants permission -> original request completes and loads weather
      permissionGate.complete(
        const DeviceLocationResult(
          status: DeviceLocationStatus.ok,
          latitude: 16.4637,
          longitude: 107.5909,
          localityName: 'Huế',
        ),
      );
      await permissionRefresh;

      expect(controller.isLoadingWeather, isFalse);
      expect(controller.weatherLocationStatus, DeviceLocationStatus.ok);
      expect(controller.weather, isNotNull);
      expect(controller.weather!.locationName, 'Huế');
    },
  );
}

class _QueueLocationAdapter implements LocationPort {
  _QueueLocationAdapter(this._onGetCurrentLocation);

  final Future<DeviceLocationResult> Function(bool requestPermission)
  _onGetCurrentLocation;

  @override
  Future<DeviceLocationResult> getCurrentLocation({
    bool requestPermission = false,
  }) => _onGetCurrentLocation(requestPermission);
}
