import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:aegis_companion/platform_adapters/ios_device_capability_adapter.dart';
import 'package:aegis_companion/platform_adapters/method_channel_adapters.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

void main() {
  PairedCredentials aliceCreds() => const PairedCredentials(
    baseUrl: 'http://192.168.1.10:8001',
    userId: 'alice',
    token: 'ag_alice_token_01',
  );

  List<DeviceCapabilityDescriptor> androidCapabilityCatalog() =>
      const <DeviceCapabilityDescriptor>[
        DeviceCapabilityDescriptor(
          id: 'notifications.read',
          title: 'Đọc thông báo đến',
          description: 'Tóm tắt thông báo ứng dụng mới (tự che mã OTP).',
          supportedOnPlatform: true,
          enabled: false,
          permissionGranted: false,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'calendar.read',
          title: 'Đọc lịch biểu',
          description: 'Kiểm tra lịch trình trên điện thoại.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'calendar.write',
          title: 'Tạo sự kiện lịch',
          description: 'Ghi lịch hẹn mới vào lịch hệ thống.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'medium',
        ),
        DeviceCapabilityDescriptor(
          id: 'contacts.search',
          title: 'Tìm kiếm danh bạ',
          description: 'Tra cứu liên hệ theo từ khóa tên.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'alarms.set',
          title: 'Báo thức & Hẹn giờ',
          description: 'Đặt báo thức và bộ đếm giờ hệ thống.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'apps.launch',
          title: 'Mở ứng dụng & Bản đồ',
          description: 'Mở ứng dụng cài sẵn và chỉ đường bản đồ.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
      ];

  testWidgets(
    'Android capability profile renders all 5 capability groups plus background notification collector toggle and syncs permission/toggle changes to Assistant Core',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(900, 1400));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      final InMemoryDeviceCapabilityAdapter androidCaps =
          InMemoryDeviceCapabilityAdapter(
            deviceProfile: const CompanionDeviceProfile(
              deviceId: 'android-pixel-ui',
              deviceName: 'Pixel 8',
              platform: 'android',
              supportsBackgroundNotificationCollector: true,
              backgroundNotificationCollectorEnabled: false,
            ),
            initialCapabilities: androidCapabilityCatalog(),
          );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: androidCaps,
        qrScanner: InMemoryQrScanner(),
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('nav_tab_profile')));
      await tester.pumpAndSettle();

      // Android-only background notification collector toggle is rendered via profile descriptor
      expect(find.text('Chạy nền gom thông báo'), findsOneWidget);
      expect(
        find.byKey(const Key('background_notification_collector_switch')),
        findsOneWidget,
      );

      // All 5 capability groups (6 capability IDs) are rendered, with zero deferred Calls/SMS/Direct Reply
      for (final String capId in const <String>[
        'notifications.read',
        'calendar.read',
        'calendar.write',
        'contacts.search',
        'alarms.set',
        'apps.launch',
      ]) {
        expect(find.byKey(Key('capability_switch_$capId')), findsOneWidget);
      }
      expect(find.textContaining('SMS'), findsNothing);
      expect(find.textContaining('Direct Reply'), findsNothing);

      // notifications.read initially lacks OS permission -> permission button is visible
      expect(
        find.byKey(const Key('capability_permission_button_notifications.read')),
        findsOneWidget,
      );

      // Grant OS permission + enable notifications.read -> syncs to Assistant Core
      await tester.tap(
        find.byKey(const Key('capability_switch_notifications.read')),
      );
      await tester.pumpAndSettle();

      expect(controller.activeCapabilityIds, contains('notifications.read'));
      expect(
        transport.registeredDevices.single['capabilities'],
        contains('notifications.read'),
      );
      expect(
        find.byKey(const Key('capability_permission_button_notifications.read')),
        findsNothing,
      );

      // Toggle Android background notification collector ON
      await tester.tap(
        find.byKey(const Key('background_notification_collector_switch')),
      );
      await tester.pumpAndSettle();
      expect(
        controller.deviceProfile.backgroundNotificationCollectorEnabled,
        isTrue,
      );
    },
  );

  testWidgets(
    'IosDeviceCapabilityAdapter hides notifications.read and background collector automatically in companion_ui and executes symmetric EventKit/Contacts/Notification/Maps contracts',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(900, 1400));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final TestDefaultBinaryMessenger messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

      final Map<String, bool> iosEnabled = <String, bool>{
        'calendar.read': true,
        'calendar.write': true,
        'contacts.search': true,
        'alarms.set': true,
        'apps.launch': true,
      };
      final List<Map<String, Object?>> iosNativeActionCalls =
          <Map<String, Object?>>[];

      messenger.setMockMethodCallHandler(
        PlatformChannelNames.capabilities,
        (MethodCall call) async {
          switch (call.method) {
            case 'getDeviceProfile':
              return <String, Object?>{
                'deviceId': 'ios-iphone16-alice',
                'deviceName': 'iPhone 16 Pro',
                'platform': 'ios',
                'supportsBackgroundNotificationCollector': false,
                'backgroundNotificationCollectorEnabled': false,
              };
            case 'getSupportedCapabilities':
              return <Map<String, Object?>>[
                <String, Object?>{
                  'id': 'notifications.read',
                  'title': 'Đọc thông báo đến',
                  'description': 'iOS giới hạn đọc thông báo ứng dụng thứ ba.',
                  'supportedOnPlatform': false,
                  'enabled': false,
                  'permissionGranted': false,
                  'riskTier': 'low',
                },
                <String, Object?>{
                  'id': 'calendar.read',
                  'title': 'Đọc lịch biểu (EventKit)',
                  'description': 'Xem sự kiện lịch trên iPhone.',
                  'supportedOnPlatform': true,
                  'enabled': iosEnabled['calendar.read'] ?? true,
                  'permissionGranted': true,
                  'riskTier': 'low',
                },
                <String, Object?>{
                  'id': 'calendar.write',
                  'title': 'Tạo sự kiện lịch (EventKit)',
                  'description': 'Tạo lịch hẹn mới trên iPhone.',
                  'supportedOnPlatform': true,
                  'enabled': iosEnabled['calendar.write'] ?? true,
                  'permissionGranted': true,
                  'riskTier': 'medium',
                },
                <String, Object?>{
                  'id': 'contacts.search',
                  'title': 'Tìm kiếm danh bạ (Contacts)',
                  'description': 'Tìm liên hệ theo tên cục bộ trên iPhone.',
                  'supportedOnPlatform': true,
                  'enabled': iosEnabled['contacts.search'] ?? true,
                  'permissionGranted': true,
                  'riskTier': 'low',
                },
                <String, Object?>{
                  'id': 'alarms.set',
                  'title': 'Nhắc nhở chuông báo & Hẹn giờ',
                  'description': 'EventKit Reminder & UNUserNotificationCenter.',
                  'supportedOnPlatform': true,
                  'enabled': iosEnabled['alarms.set'] ?? true,
                  'permissionGranted': true,
                  'riskTier': 'low',
                },
                <String, Object?>{
                  'id': 'apps.launch',
                  'title': 'Mở ứng dụng & Bản đồ',
                  'description': 'Universal Links & Apple/Google Maps URL.',
                  'supportedOnPlatform': true,
                  'enabled': iosEnabled['apps.launch'] ?? true,
                  'permissionGranted': true,
                  'riskTier': 'low',
                },
              ];
            case 'setCapabilityEnabled':
              final Map<Object?, Object?> args =
                  call.arguments as Map<Object?, Object?>;
              final String id = args['id'] as String;
              final bool en = args['enabled'] as bool;
              iosEnabled[id] = en;
              return <String, Object?>{
                'id': id,
                'title': id,
                'description': id,
                'supportedOnPlatform': id != 'notifications.read',
                'enabled': id != 'notifications.read' && en,
                'permissionGranted': id != 'notifications.read',
                'riskTier': id == 'calendar.write' ? 'medium' : 'low',
              };
            case 'executeAction':
              final Map<Object?, Object?> args =
                  call.arguments as Map<Object?, Object?>;
              final String action = args['action'] as String;
              final Map<String, Object?> actionArgs = Map<String, Object?>.from(
                args['arguments'] as Map<Object?, Object?>,
              );
              iosNativeActionCalls.add(<String, Object?>{
                'action': action,
                'arguments': actionArgs,
              });
              return <String, Object?>{
                'executed_on': 'ios',
                'action': action,
                'resolved_url': actionArgs['resolved_ios_url'],
              };
            default:
              return null;
          }
        },
      );
      addTearDown(() {
        messenger.setMockMethodCallHandler(
          PlatformChannelNames.capabilities,
          null,
        );
      });

      final IosDeviceCapabilityAdapter iosAdapter =
          IosDeviceCapabilityAdapter();
      final FakeAssistantTransport transport = FakeAssistantTransport();
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: iosAdapter,
        qrScanner: InMemoryQrScanner(),
      );

      // Verify shared iOS App Intents quick-assist deep link contract
      final QuickAssistRoute? intentRoute = QuickAssistRoute.tryParse(
        IosDeviceCapabilityAdapter.quickAssistDeepLink,
      );
      expect(intentRoute, isNotNull);
      expect(intentRoute!.autoStartVoice, isTrue);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Registered with Assistant Core as platform == 'ios' and WITHOUT notifications.read
      expect(transport.registeredDevices, hasLength(1));
      expect(transport.registeredDevices.single['platform'], 'ios');
      expect(
        transport.registeredDevices.single['capabilities'],
        isNot(contains('notifications.read')),
      );
      expect(
        transport.registeredDevices.single['capabilities'],
        containsAll(<String>[
          'calendar.read',
          'calendar.write',
          'contacts.search',
          'alarms.set',
          'apps.launch',
        ]),
      );

      // Open Cá nhân & Thiết bị tab: notifications.read & background collector are automatically hidden!
      await tester.tap(find.byKey(const Key('nav_tab_profile')));
      await tester.pumpAndSettle();

      expect(find.text('Chạy nền gom thông báo'), findsNothing);
      expect(
        find.byKey(const Key('background_notification_collector_switch')),
        findsNothing,
      );
      expect(
        find.byKey(const Key('capability_switch_notifications.read')),
        findsNothing,
      );
      for (final String supportedIosCap in const <String>[
        'calendar.read',
        'calendar.write',
        'contacts.search',
        'alarms.set',
        'apps.launch',
      ]) {
        expect(
          find.byKey(Key('capability_switch_$supportedIosCap')),
          findsOneWidget,
        );
      }

      // Server invoking apps.launch map navigation routes through IosDeviceCapabilityAdapter with Apple Maps URL fallback
      final Map<String, Object?> mapResult = await transport
          .simulateServerActionInvoke(
            requestId: 'ios_map_01',
            action: 'apps.launch',
            arguments: const <String, Object?>{
              'target_type': 'map',
              'destination': 'Hồ Hoàn Kiếm',
            },
          );
      expect(mapResult['ok'], isTrue);
      expect(
        iosNativeActionCalls.where(
          (Map<String, Object?> c) => c['action'] == 'apps.launch',
        ),
        hasLength(1),
      );
      expect(
        (mapResult['result'] as Map<String, Object?>)['resolved_url'],
        contains('maps.apple.com'),
      );
    },
  );
}
