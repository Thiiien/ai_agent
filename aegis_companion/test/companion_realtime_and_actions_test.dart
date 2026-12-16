import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

void main() {
  PairedCredentials aliceCreds() => const PairedCredentials(
    baseUrl: 'http://192.168.1.10:8001',
    userId: 'alice',
    token: 'ag_alice_token_01',
  );

  List<DeviceCapabilityDescriptor> androidEnabledCapabilities() =>
      const <DeviceCapabilityDescriptor>[
        DeviceCapabilityDescriptor(
          id: 'notifications.read',
          title: 'Đọc thông báo đến',
          description: 'Tóm tắt thông báo mới kèm tự động che mã OTP.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'calendar.read',
          title: 'Đọc lịch biểu',
          description: 'Xem lịch trình trong ngày.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'calendar.write',
          title: 'Tạo sự kiện lịch',
          description: 'Thêm lịch hẹn mới vào lịch hệ thống.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'medium',
        ),
        DeviceCapabilityDescriptor(
          id: 'contacts.search',
          title: 'Tìm kiếm danh bạ',
          description: 'Tra cứu liên hệ cục bộ theo từ khóa tên.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'alarms.set',
          title: 'Báo thức & Hẹn giờ',
          description: 'Đặt báo thức hoặc bộ đếm giờ hệ thống.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'apps.launch',
          title: 'Mở ứng dụng & Bản đồ',
          description: 'Khởi chạy ứng dụng cài sẵn hoặc chỉ đường.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
      ];

  test(
    'registers Companion Device, attaches X-Companion-Device-Id to chat, and scrubs 4-8 digit OTP codes before returning notifications.read action.result',
    () async {
      final FakeAssistantTransport transport = FakeAssistantTransport();
      final InMemoryDeviceCapabilityAdapter capabilities =
          InMemoryDeviceCapabilityAdapter(
            deviceProfile: const CompanionDeviceProfile(
              deviceId: 'android-pixel8-alice',
              deviceName: 'Pixel 8 Pro',
              platform: 'android',
              supportsBackgroundNotificationCollector: true,
              backgroundNotificationCollectorEnabled: false,
            ),
            initialCapabilities: androidEnabledCapabilities(),
            actionHandler:
                (String action, Map<String, Object?> arguments) async {
                  if (action == 'notifications.read') {
                    return <String, Object?>{
                      'notifications': <Map<String, Object?>>[
                        <String, Object?>{
                          'app_name': 'Ngân hàng ACB',
                          'package_name': 'mobile.acb.com.vn',
                          'title': 'Mã xác thực giao dịch',
                          'text':
                              'Mã xác thực OTP của Quý khách là 482910. Hiệu lực 2 phút. Hotline 0901234567.',
                        },
                        <String, Object?>{
                          'app_name': 'GitHub',
                          'package_name': 'com.github.android',
                          'title': 'Security alert',
                          'text':
                              '7391 is your verification code for login at 10:30.',
                        },
                      ],
                      'count': 2,
                    };
                  }
                  return const <String, Object?>{};
                },
          );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: capabilities,
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await controller.initialize();

      // Verified device registration with Assistant Core
      expect(transport.registeredDevices, hasLength(1));
      final Map<String, Object?> reg = transport.registeredDevices.single;
      expect(reg['device_id'], 'android-pixel8-alice');
      expect(reg['device_name'], 'Pixel 8 Pro');
      expect(reg['platform'], 'android');
      expect(
        reg['capabilities'],
        containsAll(<String>[
          'notifications.read',
          'calendar.read',
          'calendar.write',
          'contacts.search',
          'alarms.set',
          'apps.launch',
        ]),
      );
      expect(controller.isRealtimeConnected, isTrue);

      // Chat stream carries X-Companion-Device-Id for the registered device
      await controller.sendChatMessage('Kiểm tra thông báo mới');
      expect(transport.lastChatCompanionDeviceId, 'android-pixel8-alice');

      // Server dispatches action.invoke for notifications.read
      final Map<String, Object?> resultFrame = await transport
          .simulateServerActionInvoke(
            requestId: 'act_otp_01',
            action: 'notifications.read',
            arguments: const <String, Object?>{'limit': 5, 'app_filter': ''},
          );

      expect(resultFrame['type'], 'action.result');
      expect(resultFrame['request_id'], 'act_otp_01');
      expect(resultFrame['ok'], isTrue);

      final Map<String, Object?> payload =
          resultFrame['result'] as Map<String, Object?>;
      final List<Object?> items = payload['notifications'] as List<Object?>;
      final Map<String, Object?> first = items[0] as Map<String, Object?>;
      final Map<String, Object?> second = items[1] as Map<String, Object?>;

      final String firstText = first['text'] as String;
      final String secondText = second['text'] as String;

      // 4-8 digit OTPs are masked, while 10-digit hotline and 10:30 time remain intact
      expect(firstText, isNot(contains('482910')));
      expect(firstText, contains('[REDACTED-OTP]'));
      expect(firstText, contains('0901234567'));

      expect(secondText, isNot(contains('7391')));
      expect(secondText, contains('[REDACTED-OTP]'));
      expect(secondText, contains('10:30'));

      // Unaccented Vietnamese & activation OTP phrases stay in sync with OtpRedactor.kt
      expect(
        redactOtpCodes('MA DANG NHAP: 778899'),
        'MA DANG NHAP: [REDACTED-OTP]',
      );
      expect(
        redactOtpCodes('Ma kich hoat cua ban la 654321'),
        'Ma kich hoat cua ban la [REDACTED-OTP]',
      );
      expect(
        redactOtpCodes('112233 la ma xac thuc cua ban'),
        '[REDACTED-OTP] la ma xac thuc cua ban',
      );
      expect(
        redactOtpCodes('223344 là mã kích hoạt'),
        '[REDACTED-OTP] là mã kích hoạt',
      );
      expect(
        redactOtpCodes('445566 (ma xac thuc)'),
        '[REDACTED-OTP] (ma xac thuc)',
      );
    },
  );

  test(
    'executes calendar, keyword-filtered contacts.search, alarms.set, and apps.launch actions while rejecting disabled capabilities and empty contact dumps',
    () async {
      final FakeAssistantTransport transport = FakeAssistantTransport();
      final InMemoryDeviceCapabilityAdapter capabilities =
          InMemoryDeviceCapabilityAdapter(
            deviceProfile: const CompanionDeviceProfile(
              deviceId: 'android-s24-alice',
              deviceName: 'Galaxy S24',
              platform: 'android',
              supportsBackgroundNotificationCollector: true,
              backgroundNotificationCollectorEnabled: false,
            ),
            initialCapabilities: androidEnabledCapabilities(),
            actionHandler:
                (String action, Map<String, Object?> arguments) async {
                  switch (action) {
                    case 'calendar.read':
                      return <String, Object?>{
                        'events': <Map<String, Object?>>[
                          <String, Object?>{
                            'event_id': 'evt_1',
                            'title': 'Họp kiến trúc Aegis',
                            'start_time': '2026-12-15T14:00:00Z',
                            'end_time': '2026-12-15T15:00:00Z',
                          },
                        ],
                        'count': 1,
                      };
                    case 'calendar.write':
                      return <String, Object?>{
                        'created': true,
                        'event_id': 'evt_2',
                        'title': arguments['title'],
                        'start_time': arguments['start_time'],
                      };
                    case 'contacts.search':
                      // Simulate an over-broad native provider response to verify companion_core never leaks non-matching contacts
                      return <String, Object?>{
                        'contacts': <Map<String, Object?>>[
                          <String, Object?>{
                            'display_name': 'Nguyễn Văn An',
                            'phones': <String>['0901 112 233'],
                          },
                          <String, Object?>{
                            'display_name': 'Trần Đức Bình',
                            'phones': <String>['+84 909-998-877'],
                          },
                          <String, Object?>{
                            'display_name': 'Phạm Hoàng Anh',
                            'phones': <String>['0912345678'],
                          },
                        ],
                        'count': 3,
                      };
                    case 'alarms.set':
                      return <String, Object?>{
                        'scheduled': true,
                        'kind': arguments['kind'],
                        'hour': arguments['hour'],
                        'minute': arguments['minute'],
                        'duration_seconds': arguments['duration_seconds'],
                        'label': arguments['label'],
                      };
                    case 'apps.launch':
                      return <String, Object?>{
                        'launched': true,
                        'target_type': arguments['target_type'],
                        'resolved_target':
                            (arguments['target_type'] == 'map')
                            ? 'geo:0,0?q=${arguments['destination']}'
                            : arguments['app_name_or_id'],
                      };
                    default:
                      return const <String, Object?>{};
                  }
                },
          );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: capabilities,
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      // 1. calendar.read & calendar.write
      final Map<String, Object?> calRead = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cal_r',
            action: 'calendar.read',
            arguments: const <String, Object?>{
              'date_from': '2026-12-15',
              'date_to': '2026-12-16',
              'limit': 10,
            },
          );
      expect(calRead['ok'], isTrue);
      expect(
        ((calRead['result'] as Map<String, Object?>)['events'] as List<Object?>)
            .length,
        1,
      );

      final Map<String, Object?> calWrite = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cal_w',
            action: 'calendar.write',
            arguments: const <String, Object?>{
              'title': 'Khám sức khỏe',
              'start_time': '2026-12-16T09:00:00Z',
              'end_time': '2026-12-16T10:00:00Z',
              'location': 'Bệnh viện Đại học Y',
              'notes': 'Nhịn ăn sáng',
            },
          );
      expect(calWrite['ok'], isTrue);
      expect(
        (calWrite['result'] as Map<String, Object?>)['created'],
        isTrue,
      );

      // 2. contacts.search rejects empty query without calling adapter, and filters non-matching contacts
      final int callsBeforeEmpty = capabilities.executedActions.length;
      final Map<String, Object?> emptyContacts = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cnt_empty',
            action: 'contacts.search',
            arguments: const <String, Object?>{'query': '   ', 'limit': 5},
          );
      expect(emptyContacts['ok'], isFalse);
      expect(capabilities.executedActions.length, callsBeforeEmpty);

      final Map<String, Object?> matchedContacts = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cnt_an',
            action: 'contacts.search',
            arguments: const <String, Object?>{'query': 'an', 'limit': 5},
          );
      expect(matchedContacts['ok'], isTrue);
      final Map<String, Object?> contactsPayload =
          matchedContacts['result'] as Map<String, Object?>;
      final List<Object?> contactItems =
          contactsPayload['contacts'] as List<Object?>;
      expect(contactItems, hasLength(2));
      expect(contactsPayload['count'], 2);
      expect(
        contactItems
            .map((Object? c) => (c as Map<String, Object?>)['display_name'])
            .toList(),
        equals(<String>['Nguyễn Văn An', 'Phạm Hoàng Anh']),
      );

      // Vietnamese accented case-insensitive match (ĐỨC -> Trần Đức Bình)
      final Map<String, Object?> vietnameseNameMatch = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cnt_vn_case',
            action: 'contacts.search',
            arguments: const <String, Object?>{'query': 'ĐỨC', 'limit': 5},
          );
      expect(vietnameseNameMatch['ok'], isTrue);
      final List<Object?> vnItems =
          (vietnameseNameMatch['result'] as Map<String, Object?>)['contacts']
              as List<Object?>;
      expect(vnItems, hasLength(1));
      expect(
        (vnItems.single as Map<String, Object?>)['display_name'],
        'Trần Đức Bình',
      );

      // Phone number segment match ignores formatting spaces/dashes and respects limit
      final Map<String, Object?> phoneSegmentMatch = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cnt_phone',
            action: 'contacts.search',
            arguments: const <String, Object?>{'query': '112233', 'limit': 1},
          );
      expect(phoneSegmentMatch['ok'], isTrue);
      final List<Object?> phoneItems =
          (phoneSegmentMatch['result'] as Map<String, Object?>)['contacts']
              as List<Object?>;
      expect(phoneItems, hasLength(1));
      expect(
        (phoneItems.single as Map<String, Object?>)['display_name'],
        'Nguyễn Văn An',
      );

      // Vietnamese E.164 (+84) <-> local (0) phone matching in both directions
      final Map<String, Object?> localToE164Match = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cnt_vn_e164_local',
            action: 'contacts.search',
            arguments: const <String, Object?>{
              'query': '0909998877',
              'limit': 5,
            },
          );
      expect(localToE164Match['ok'], isTrue);
      final List<Object?> e164Items =
          (localToE164Match['result'] as Map<String, Object?>)['contacts']
              as List<Object?>;
      expect(e164Items, hasLength(1));
      expect(
        (e164Items.single as Map<String, Object?>)['display_name'],
        'Trần Đức Bình',
      );

      final Map<String, Object?> e164ToLocalMatch = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cnt_vn_local_e164',
            action: 'contacts.search',
            arguments: const <String, Object?>{
              'query': '+84 901 112 233',
              'limit': 5,
            },
          );
      expect(e164ToLocalMatch['ok'], isTrue);
      final List<Object?> localItems =
          (e164ToLocalMatch['result'] as Map<String, Object?>)['contacts']
              as List<Object?>;
      expect(localItems, hasLength(1));
      expect(
        (localItems.single as Map<String, Object?>)['display_name'],
        'Nguyễn Văn An',
      );

      // 3. alarms.set (alarm & timer) and apps.launch (app & map)
      final Map<String, Object?> alarmRes = await transport
          .simulateServerActionInvoke(
            requestId: 'req_alarm',
            action: 'alarms.set',
            arguments: const <String, Object?>{
              'kind': 'alarm',
              'hour': 6,
              'minute': 30,
              'label': 'Tập thể dục',
            },
          );
      expect(alarmRes['ok'], isTrue);
      expect((alarmRes['result'] as Map<String, Object?>)['hour'], 6);

      final Map<String, Object?> timerRes = await transport
          .simulateServerActionInvoke(
            requestId: 'req_timer',
            action: 'alarms.set',
            arguments: const <String, Object?>{
              'kind': 'timer',
              'duration_seconds': 900,
              'label': 'Pha trà',
            },
          );
      expect(timerRes['ok'], isTrue);
      expect(
        (timerRes['result'] as Map<String, Object?>)['duration_seconds'],
        900,
      );

      final Map<String, Object?> mapRes = await transport
          .simulateServerActionInvoke(
            requestId: 'req_map',
            action: 'apps.launch',
            arguments: const <String, Object?>{
              'target_type': 'map',
              'destination': 'Sân bay Nội Bài',
            },
          );
      expect(mapRes['ok'], isTrue);
      expect(
        (mapRes['result'] as Map<String, Object?>)['resolved_target'],
        contains('Sân bay Nội Bài'),
      );

      // 4. Disabling calendar.write syncs capabilities and blocks subsequent invocation
      await controller.toggleCapability('calendar.write', false);
      expect(controller.activeCapabilityIds, isNot(contains('calendar.write')));
      final Map<String, Object?> blockedWrite = await transport
          .simulateServerActionInvoke(
            requestId: 'req_cal_blocked',
            action: 'calendar.write',
            arguments: const <String, Object?>{
              'title': 'Không được phép',
              'start_time': '2026-12-17T09:00:00Z',
            },
          );
      expect(blockedWrite['ok'], isFalse);
    },
  );

  test(
    'pauses realtime WebSocket in background by default, keeps alive when Android background collector is enabled, captures bridge.alert.v1, and unpairs on device.revoked',
    () async {
      final InMemorySecureVault vault = InMemorySecureVault(
        initialCredentials: aliceCreds(),
      );
      final FakeAssistantTransport transport = FakeAssistantTransport();
      final InMemoryDeviceCapabilityAdapter capabilities =
          InMemoryDeviceCapabilityAdapter(
            deviceProfile: const CompanionDeviceProfile(
              deviceId: 'android-collector-01',
              deviceName: 'Pixel 9',
              platform: 'android',
              supportsBackgroundNotificationCollector: true,
              backgroundNotificationCollectorEnabled: false,
            ),
            initialCapabilities: androidEnabledCapabilities(),
          );

      final CompanionController controller = CompanionController(
        vault: vault,
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: capabilities,
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(controller.isRealtimeConnected, isTrue);

      // Heartbeat ping -> pong updates lastPongAt
      expect(controller.lastPongAt, isNull);
      await controller.sendHeartbeatPing();
      await Future<void>.delayed(Duration.zero);
      expect(controller.lastPongAt, isNotNull);

      // Incoming bridge.alert.v1 stored on controller
      transport.simulateServerFrame(const <String, Object?>{
        'type': 'bridge.alert.v1',
        'bridge_id': 'office_bridge',
        'device_id': 'office_bridge:door_sensor',
        'severity': 'critical',
        'title': 'Cửa văn phòng mở ngoài giờ',
        'message': 'Phát hiện mở cửa lúc 23:15',
        'timestamp': '2026-12-15T23:15:00Z',
      });
      await Future<void>.delayed(Duration.zero);
      expect(controller.bridgeAlerts, hasLength(1));
      expect(
        controller.bridgeAlerts.single.title,
        'Cửa văn phòng mở ngoài giờ',
      );
      expect(controller.bridgeAlerts.single.severity, 'critical');

      // Default battery-saving mode: backgrounding closes realtime WebSocket
      await controller.setAppForegroundState(false);
      expect(controller.isRealtimeConnected, isFalse);
      expect(transport.hasOpenRealtimeSession, isFalse);

      // Resuming foreground reconnects automatically
      await controller.setAppForegroundState(true);
      expect(controller.isRealtimeConnected, isTrue);
      expect(transport.hasOpenRealtimeSession, isTrue);

      // Enabling optional Android background notification collector keeps WebSocket alive when backgrounded
      await controller.setBackgroundNotificationCollectorEnabled(true);
      expect(
        controller.deviceProfile.backgroundNotificationCollectorEnabled,
        isTrue,
      );
      await controller.setAppForegroundState(false);
      expect(controller.isRealtimeConnected, isTrue);
      expect(transport.hasOpenRealtimeSession, isTrue);

      // Turning background collector OFF while still backgrounded disconnects immediately
      await controller.setBackgroundNotificationCollectorEnabled(false);
      expect(controller.isRealtimeConnected, isFalse);

      // Resume foreground, then receive device.revoked -> unpairs & wipes vault
      await controller.setAppForegroundState(true);
      expect(controller.isRealtimeConnected, isTrue);

      await transport.simulateServerRevoke('android-collector-01');
      await Future<void>.delayed(Duration.zero);

      expect(controller.isPaired, isFalse);
      expect(controller.isRealtimeConnected, isFalse);
      expect(await vault.readCredentials(), isNull);
      expect(controller.pairingError, contains('thu hồi'));
    },
  );

  test(
    'keeps realtime WebSocket alive while chat stream is active even if app backgrounds, then disconnects on completion',
    () async {
      final InMemorySecureVault vault = InMemorySecureVault(
        initialCredentials: aliceCreds(),
      );
      final FakeAssistantTransport transport = FakeAssistantTransport();
      final Completer<void> finishStream = Completer<void>();
      transport.sseWireBuilder = (String message, String? sessionId) async* {
        yield 'event: token\ndata: {"text":"Đang đặt báo thức..."}\n\n';
        await finishStream.future;
        yield 'event: done\ndata: {"session_id":"sess_bg_1","tool_calls":[],"citations":[]}\n\n';
      };
      final InMemoryDeviceCapabilityAdapter capabilities =
          InMemoryDeviceCapabilityAdapter(
            deviceProfile: const CompanionDeviceProfile(
              deviceId: 'android-chat-bg-01',
              deviceName: 'Galaxy A16',
              platform: 'android',
              supportsBackgroundNotificationCollector: true,
              backgroundNotificationCollectorEnabled: false,
            ),
            initialCapabilities: androidEnabledCapabilities(),
          );
      final CompanionController controller = CompanionController(
        vault: vault,
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: capabilities,
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(controller.isRealtimeConnected, isTrue);

      // Simulate transient WebSocket drop before sending chat -> sendChatMessage must reconnect
      await transport.simulateServerDisconnect();
      await Future<void>.delayed(Duration.zero);
      expect(controller.isRealtimeConnected, isFalse);

      final Future<void> chatFuture = controller.sendChatMessage(
        'Đặt báo thức 7h',
      );
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(controller.isStreamingChat, isTrue);
      expect(controller.isRealtimeConnected, isTrue);

      // App goes to background mid-chat -> WebSocket MUST stay open until chat completes
      await controller.setAppForegroundState(false);
      expect(controller.isRealtimeConnected, isTrue);
      expect(transport.hasOpenRealtimeSession, isTrue);

      finishStream.complete();
      await chatFuture;
      expect(controller.isStreamingChat, isFalse);
      // Once chat ends while still backgrounded (no bg collector), WebSocket closes cleanly
      expect(controller.isRealtimeConnected, isFalse);
      expect(transport.hasOpenRealtimeSession, isFalse);
    },
  );
}
