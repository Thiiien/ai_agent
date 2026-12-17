import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

void main() {
  PairedCredentials aliceCreds() => const PairedCredentials(
    baseUrl: 'http://192.168.1.10:8001',
    userId: 'alice',
    token: 'ag_alice_token_01',
  );

  test(
    'CompanionController defaults to Home tab, supports 4 tabs + Assistant mode preserving session, and persists favoriteDeviceIds via PreferencesPort',
    () async {
      final InMemoryPreferencesAdapter prefs = InMemoryPreferencesAdapter();
      final FakeAssistantTransport transport = FakeAssistantTransport();
      final InMemoryVoiceAdapter voice = InMemoryVoiceAdapter();

      final CompanionController controller1 = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: voice,
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        preferences: prefs,
      );
      addTearDown(controller1.dispose);

      await controller1.initialize();

      // Default landing tab after pairing is Home (0)
      expect(controller1.selectedTabIndex, CompanionController.tabHome);
      expect(controller1.isAssistantOpen, isFalse);

      // Navigate across all 4 tabs
      controller1.selectTab(CompanionController.tabWorkspace);
      expect(controller1.selectedTabIndex, CompanionController.tabWorkspace);
      controller1.selectTab(CompanionController.tabAlerts);
      expect(controller1.selectedTabIndex, CompanionController.tabAlerts);
      controller1.selectTab(CompanionController.tabProfile);
      expect(controller1.selectedTabIndex, CompanionController.tabProfile);

      // Open Assistant full-screen & return to previous tab
      controller1.openAssistant();
      expect(controller1.isAssistantOpen, isTrue);
      expect(controller1.selectedTabIndex, CompanionController.tabAssistant);

      controller1.closeAssistant();
      expect(controller1.isAssistantOpen, isFalse);
      expect(controller1.selectedTabIndex, CompanionController.tabProfile);

      // Trigger Quick-Assist voice directly
      await controller1.triggerQuickAssistVoice();
      expect(controller1.isAssistantOpen, isTrue);
      expect(voice.isListening, isTrue);
      await controller1.stopVoiceListening();

      // Pin & unpin favorite Connected Devices -> persisted to PreferencesPort
      await controller1.toggleFavoriteDevice('bridge_a:lamp_1');
      await controller1.toggleFavoriteDevice('bridge_a:fan_2');
      expect(controller1.isFavoriteDevice('bridge_a:lamp_1'), isTrue);
      expect(controller1.isFavoriteDevice('bridge_a:fan_2'), isTrue);
      expect(
        await prefs.readFavoriteDeviceIds(),
        containsAll(<String>['bridge_a:lamp_1', 'bridge_a:fan_2']),
      );

      await controller1.toggleFavoriteDevice('bridge_a:fan_2');
      expect(controller1.isFavoriteDevice('bridge_a:fan_2'), isFalse);

      // Restart controller with same PreferencesPort -> restores favorites
      final CompanionController controller2 = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        preferences: prefs,
      );
      addTearDown(controller2.dispose);
      await controller2.initialize();

      expect(controller2.favoriteDeviceIds, equals(<String>{'bridge_a:lamp_1'}));
    },
  );

  testWidgets(
    'renders notched 4-tab BottomAppBar + center + Assistant FAB (tap preserves Session, long-press triggers Quick-Assist voice) with alerts badge and split Tab 2/3 views',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.pendingApprovals.add(
        const ApprovalRequestInfo(
          approvalId: 'appr_nav_1',
          sessionId: 'sess_nav_1',
          toolName: 'control_connected_device',
          arguments: <String, Object?>{
            'device_id': 'home_bridge:front_lock',
            'action': 'turn_on',
          },
          riskTier: 'high',
          expiresAt: '2026-12-16T12:00:00Z',
        ),
      );
      transport.deviceAlerts.add(
        const BridgeAlertEvent(
          alertId: 'alrt_nav_1',
          bridgeId: 'home_bridge',
          deviceId: 'home_bridge:smoke_1',
          severity: 'critical',
          title: 'Cảnh báo khói bếp',
          message: 'Nồng độ khói tăng bất thường',
          timestamp: '2026-12-16T10:00:00Z',
        ),
      );
      final InMemoryVoiceAdapter voice = InMemoryVoiceAdapter();
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: voice,
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Notched BottomAppBar + 4 tabs + center + FAB
      final BottomAppBar bar = tester.widget<BottomAppBar>(
        find.byType(BottomAppBar),
      );
      expect(bar.shape, isA<CircularNotchedRectangle>());
      expect(find.byKey(const Key('nav_tab_home')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_workspace')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_alerts')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_profile')), findsOneWidget);
      expect(find.byKey(const Key('nav_assistant_fab')), findsOneWidget);

      // No Smart Home hardcoded tab labels
      expect(find.text('Nhà thông minh'), findsNothing);
      expect(find.text('Smart Home'), findsNothing);

      // Alerts badge displays pendingApprovals (1) + bridgeAlerts (1) = 2
      expect(
        find.descendant(
          of: find.byKey(const Key('nav_tab_alerts')),
          matching: find.text('2'),
        ),
        findsOneWidget,
      );

      // Verify >= 48dp touch targets on all 4 tabs and center FAB
      for (final String keyName in const <String>[
        'nav_tab_home',
        'nav_tab_workspace',
        'nav_tab_alerts',
        'nav_tab_profile',
        'nav_assistant_fab',
      ]) {
        final Size size = tester.getSize(find.byKey(Key(keyName)));
        expect(size.width, greaterThanOrEqualTo(48));
        expect(size.height, greaterThanOrEqualTo(48));
      }

      // Tap center + FAB -> opens Assistant chat full-screen (bottom bar & FAB hidden, back button shown)
      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(find.byKey(const Key('chat_input_field')), findsOneWidget);
      expect(find.byKey(const Key('assistant_back_button')), findsOneWidget);
      expect(find.byType(BottomAppBar), findsNothing);
      expect(find.byKey(const Key('nav_assistant_fab')), findsNothing);

      // Send a message, return via back button -> switch to Tab 2 (Alerts) -> return via + FAB -> Session preserved!
      await tester.enterText(
        find.byKey(const Key('chat_input_field')),
        'Kiểm tra trạng thái hôm nay',
      );
      await tester.tap(find.byKey(const Key('chat_send_button')));
      await tester.pumpAndSettle();
      final String? activeSession = controller.activeSessionId;
      expect(activeSession, isNotNull);

      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);
      expect(controller.selectedTabIndex, CompanionController.tabHome);
      expect(find.byType(BottomAppBar), findsOneWidget);

      await tester.tap(find.byKey(const Key('nav_tab_alerts')));
      await tester.pumpAndSettle();
      expect(controller.selectedTabIndex, CompanionController.tabAlerts);
      expect(find.byKey(const Key('approval_card_appr_nav_1')), findsOneWidget);
      expect(find.byKey(const Key('bridge_alerts_section')), findsOneWidget);
      expect(find.text('Cảnh báo khói bếp'), findsOneWidget);

      // Tab 3 (Cá nhân & Thiết bị) hosts connection card + unpair_button, not alerts
      await tester.tap(find.byKey(const Key('nav_tab_profile')));
      await tester.pumpAndSettle();
      expect(controller.selectedTabIndex, CompanionController.tabProfile);
      expect(find.byKey(const Key('unpair_button')), findsOneWidget);

      // Tap + FAB again -> returns to Assistant with exact same Session intact
      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();
      expect(controller.activeSessionId, activeSession);
      expect(find.text('Chào bạn: Kiểm tra trạng thái hôm nay'), findsOneWidget);

      // Tap back button -> returns to prior tab (Profile), then go Home and long-press + FAB -> Quick-Assist voice!
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();
      expect(controller.selectedTabIndex, CompanionController.tabProfile);
      await tester.tap(find.byKey(const Key('nav_tab_home')));
      await tester.pumpAndSettle();
      expect(voice.isListening, isFalse);

      await tester.longPress(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(voice.isListening, isTrue);
      expect(find.byKey(const Key('voice_listening_banner')), findsOneWidget);
    },
  );

  testWidgets(
    'Home Briefing renders time-of-day greeting, prioritized real reminders with direct tap navigation, and real temperature vs fallback metric with zero fake weather',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(412, 915));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.tasks.add(
        const TaskItem(
          id: 1,
          title: 'Gửi báo cáo tuần',
          status: 'pending',
          dueDate: '2026-12-16',
        ),
      );
      transport.pendingApprovals.add(
        const ApprovalRequestInfo(
          approvalId: 'appr_brief_1',
          sessionId: 'sess_b1',
          toolName: 'control_connected_device',
          arguments: <String, Object?>{
            'device_id': 'home_bridge:front_lock',
            'action': 'turn_on',
          },
          riskTier: 'high',
          expiresAt: '2026-12-16T18:00:00Z',
        ),
      );

      final InMemoryDeviceCapabilityAdapter capabilities =
          InMemoryDeviceCapabilityAdapter(
            initialCapabilities: const <DeviceCapabilityDescriptor>[
              DeviceCapabilityDescriptor(
                id: 'calendar.read',
                title: 'Đọc lịch biểu',
                description: 'Đọc sự kiện sắp tới trên thiết bị.',
                supportedOnPlatform: true,
                enabled: true,
                permissionGranted: true,
                riskTier: 'low',
              ),
            ],
            actionHandler:
                (String action, Map<String, Object?> arguments) async {
                  if (action == 'calendar.read') {
                    return <String, Object?>{
                      'events': <Map<String, Object?>>[
                        <String, Object?>{
                          'event_id': 'evt_1',
                          'title': 'Họp đồng bộ sprint',
                          'start_time': '2026-12-16T10:30:00',
                          'location': 'Phòng họp A',
                        },
                      ],
                    };
                  }
                  return <String, Object?>{'ok': true};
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

      // Morning clock (08:30) with 0 devices -> no temp sensor, fallback metric is real status
      DateTime currentClock = DateTime(2026, 12, 16, 8, 30);
      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          clock: () => currentClock,
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('Chào buổi sáng!'), findsOneWidget);
      expect(find.textContaining('alice'), findsWidgets);
      expect(find.byKey(const Key('home_briefing_card')), findsOneWidget);

      // Sleek 0-device state: no empty smart-home grid
      expect(find.byKey(const Key('connected_devices_section')), findsNothing);
      expect(find.byKey(const Key('home_device_filter_bar')), findsNothing);

      // No temperature sensor & no alerts -> streamlined Home Briefing shows only Task hôm nay (no Chờ duyệt / Thiết bị bật / Phiên chat)
      expect(find.byKey(const Key('briefing_metric_tasks')), findsOneWidget);
      expect(find.byKey(const Key('briefing_metric_environment')), findsNothing);
      expect(find.byKey(const Key('briefing_metric_approvals')), findsNothing);
      expect(
        find.byKey(const Key('briefing_metric_active_devices')),
        findsNothing,
      );
      expect(find.text('Chờ duyệt'), findsNothing);
      expect(find.text('Thiết bị bật'), findsNothing);
      expect(find.text('Phiên chat'), findsNothing);
      expect(find.text('Trực tuyến'), findsNothing);
      expect(find.text('Trực tiếp'), findsNothing);
      expect(
        find.byKey(const Key('core_connection_indicator')),
        findsOneWidget,
      );

      // Priority 1: Pending Approval beats due-today Task; tapping navigates to Tab 2 (Alerts)
      expect(
        find.descendant(
          of: find.byKey(const Key('home_briefing_action_tile')),
          matching: find.textContaining('phê duyệt'),
        ),
        findsOneWidget,
      );
      await tester.tap(find.byKey(const Key('home_briefing_action_tile')));
      await tester.pumpAndSettle();
      expect(controller.selectedTabIndex, CompanionController.tabAlerts);

      // Clear pending approvals, add real temperature sensor + evening clock -> Priority 2: due-today Task!
      transport.pendingApprovals.clear();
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
      currentClock = DateTime(2026, 12, 16, 20, 15);
      await controller.refreshWorkspace();
      controller.selectTab(CompanionController.tabHome);
      await tester.pumpAndSettle();

      expect(find.text('Chào buổi tối!'), findsOneWidget);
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
      expect(
        find.descendant(
          of: find.byKey(const Key('home_briefing_action_tile')),
          matching: find.textContaining('Gửi báo cáo tuần'),
        ),
        findsOneWidget,
      );

      await tester.tap(find.byKey(const Key('home_briefing_action_tile')));
      await tester.pumpAndSettle();
      expect(controller.selectedTabIndex, CompanionController.tabWorkspace);

      // Clear due-today tasks -> Priority 3: local calendar upcoming event surfaces in Home Briefing!
      transport.tasks.clear();
      await controller.refreshWorkspace();
      controller.selectTab(CompanionController.tabHome);
      await tester.pumpAndSettle();

      expect(controller.upcomingCalendarEvents, hasLength(1));
      expect(
        find.descendant(
          of: find.byKey(const Key('home_briefing_action_tile')),
          matching: find.textContaining('Họp đồng bộ sprint'),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: find.byKey(const Key('home_briefing_action_tile')),
          matching: find.textContaining('10:30 • Phòng họp A'),
        ),
        findsOneWidget,
      );

      // Unpair clears upcomingCalendarEvents cleanly
      await controller.unpair();
      expect(controller.upcomingCalendarEvents, isEmpty);
    },
  );

  testWidgets(
    'Home Bento filter bar groups by Favorites, All, non-empty area, and auto-categories for empty area; Bento cards support quick toggle, HIGH approval redirect, favorite persistence, detail hook, and large font scale safety',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(360, 740));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final InMemoryPreferencesAdapter prefs = InMemoryPreferencesAdapter();
      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.connectedDevices.addAll(const <ConnectedDevice>[
        ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:light.living_ceiling',
          externalId: 'light.living_ceiling',
          name: 'Đèn trần phòng khách',
          area: 'Phòng khách',
          controlType: 'toggle',
          state: 'on',
          attributes: <String, Object?>{'value': true},
          riskTier: 'low',
        ),
        ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:light.hallway',
          externalId: 'light.hallway',
          name: 'Đèn hành lang',
          area: '',
          controlType: 'toggle',
          state: 'off',
          attributes: <String, Object?>{'value': false},
          riskTier: 'low',
        ),
        ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:fan.bedroom',
          externalId: 'fan.bedroom',
          name: 'Quạt đứng',
          area: '',
          controlType: 'toggle',
          state: 'off',
          attributes: <String, Object?>{'value': false},
          riskTier: 'low',
        ),
        ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:lock.front_door',
          externalId: 'lock.front_door',
          name: 'Khóa cửa chính',
          area: '',
          controlType: 'toggle',
          state: 'locked',
          attributes: <String, Object?>{
            'domain': 'lock',
            'value': true,
            'locked': true,
          },
          riskTier: 'high',
        ),
        ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:climate.living_ac',
          externalId: 'climate.living_ac',
          name: 'Điều hòa phòng khách',
          area: 'Phòng khách',
          controlType: 'slider',
          state: 'cool',
          attributes: <String, Object?>{
            'domain': 'climate',
            'hvac_mode': 'cool',
            'value': 24,
            'min': 16,
            'max': 30,
            'unit': '°C',
          },
          riskTier: 'low',
        ),
        ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:scene.movie',
          externalId: 'scene.movie',
          name: 'Kịch bản xem phim',
          area: 'Phòng khách',
          controlType: 'button',
          state: 'idle',
          attributes: <String, Object?>{'action_label': 'Chạy'},
          riskTier: 'low',
        ),
      ]);

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
        preferences: prefs,
      );
      addTearDown(controller.dispose);

      ConnectedDevice? openedDetail;
      await tester.pumpWidget(
        MediaQuery(
          data: const MediaQueryData(
            size: Size(360, 740),
            textScaler: TextScaler.linear(1.4),
          ),
          child: AegisCompanionApp(
            controller: controller,
            clock: () => DateTime(2026, 12, 16, 14, 0),
            onOpenDeviceDetail: (ConnectedDevice d) {
              openedDetail = d;
            },
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Afternoon greeting + zero overflow at 360px & 1.4x font scale
      expect(find.text('Chào buổi chiều!'), findsOneWidget);
      expect(tester.takeException(), isNull);

      // Streamlined Home Briefing omits Thiết bị bật / Chờ duyệt / Phiên chat tiles while keeping Task hôm nay
      expect(find.byKey(const Key('briefing_metric_tasks')), findsOneWidget);
      expect(find.byKey(const Key('briefing_metric_approvals')), findsNothing);
      expect(
        find.byKey(const Key('briefing_metric_active_devices')),
        findsNothing,
      );
      expect(find.text('Chờ duyệt'), findsNothing);
      expect(find.text('Thiết bị bật'), findsNothing);
      expect(find.text('Phiên chat'), findsNothing);

      // Verify >= 48dp accessible hit targets on Bento card Switch, Favorite IconButton, and Action Button
      final Size toggleSize = tester.getSize(
        find.byKey(const Key('connected_device_toggle_b1:light.living_ceiling')),
      );
      expect(toggleSize.width, greaterThanOrEqualTo(48));
      expect(toggleSize.height, greaterThanOrEqualTo(48));

      final Size favSize = tester.getSize(
        find.byKey(
          const Key('connected_device_favorite_b1:light.living_ceiling'),
        ),
      );
      expect(favSize.width, greaterThanOrEqualTo(48));
      expect(favSize.height, greaterThanOrEqualTo(48));

      final Finder verticalScrollable = find
          .byWidgetPredicate(
            (Widget w) =>
                w is Scrollable && w.axisDirection == AxisDirection.down,
          )
          .first;
      final Finder sceneBtn = find.byKey(
        const Key('connected_device_button_b1:scene.movie'),
      );
      await tester.scrollUntilVisible(
        sceneBtn,
        300,
        scrollable: verticalScrollable,
      );
      final Size btnSize = tester.getSize(sceneBtn);
      expect(btnSize.width, greaterThanOrEqualTo(48));
      expect(btnSize.height, greaterThanOrEqualTo(48));

      // Scroll back up to inspect and interact with the horizontal device filter bar
      await tester.scrollUntilVisible(
        find.byKey(const Key('home_device_filter_bar')),
        -300,
        scrollable: verticalScrollable,
      );

      // Horizontal filter bar has Yêu thích, Tất cả, non-empty area (Phòng khách), and auto-categories for empty area (Đèn, Điều hòa & Quạt, An ninh)
      expect(find.byKey(const Key('home_device_filter_bar')), findsOneWidget);
      expect(find.byKey(const Key('home_filter_favorites')), findsOneWidget);
      expect(find.byKey(const Key('home_filter_all')), findsOneWidget);
      expect(find.byKey(const Key('home_filter_active_diamond')), findsOneWidget);
      expect(
        find.byKey(const Key('home_filter_area_Phòng khách')),
        findsOneWidget,
      );
      expect(find.byKey(const Key('home_filter_category_Đèn')), findsOneWidget);
      expect(
        find.byKey(const Key('home_filter_category_Điều hòa & Quạt')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('home_filter_category_An ninh')),
        findsOneWidget,
      );

      // Filter by area 'Phòng khách' -> shows only Đèn trần phòng khách
      final Finder areaFilter = find.byKey(
        const Key('home_filter_area_Phòng khách'),
      );
      await tester.ensureVisible(areaFilter);
      await tester.tap(areaFilter);
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('connected_device_card_b1:light.living_ceiling')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('connected_device_card_b1:fan.bedroom')),
        findsNothing,
      );

      // Tap card body -> invokes onOpenDeviceDetail hook (Ticket 04 contract)
      final Finder ceilingText = find.text('Đèn trần phòng khách');
      await tester.ensureVisible(ceilingText);
      await tester.tap(ceilingText);
      await tester.pumpAndSettle();
      expect(openedDetail?.deviceId, 'b1:light.living_ceiling');

      // Pin Đèn trần phòng khách as Favorite -> persisted and visible in Yêu thích filter
      final Finder favButton = find.byKey(
        const Key('connected_device_favorite_b1:light.living_ceiling'),
      );
      await tester.ensureVisible(favButton);
      await tester.tap(favButton);
      await tester.pumpAndSettle();
      expect(
        await prefs.readFavoriteDeviceIds(),
        contains('b1:light.living_ceiling'),
      );

      final Finder favFilter = find.byKey(const Key('home_filter_favorites'));
      await tester.ensureVisible(favFilter);
      await tester.tap(favFilter);
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('connected_device_card_b1:light.living_ceiling')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('connected_device_card_b1:light.hallway')),
        findsNothing,
      );

      // Filter by auto-category 'An ninh' -> shows HIGH-risk lock; toggling opens Approval Request in Tab 2!
      final Finder securityFilter = find.byKey(
        const Key('home_filter_category_An ninh'),
      );
      await tester.ensureVisible(securityFilter);
      await tester.tap(securityFilter);
      await tester.pumpAndSettle();
      final Finder lockToggle = find.byKey(
        const Key('connected_device_toggle_b1:lock.front_door'),
      );
      await tester.ensureVisible(lockToggle);
      expect(lockToggle, findsOneWidget);
      await tester.tap(lockToggle);
      await tester.pumpAndSettle();

      expect(controller.pendingApprovals, hasLength(1));
      expect(controller.selectedTabIndex, CompanionController.tabAlerts);
      expect(
        find.byKey(Key('approval_card_${controller.pendingApprovals.single.approvalId}')),
        findsOneWidget,
      );
    },
  );

  testWidgets(
    'BottomAppBar is slim (<=56dp content height, icon-only), 48x48 center + FAB, >=48dp touch targets, tooltips, semantics, alert badge, and no double SafeArea stacking with OS bottom inset',
    (WidgetTester tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1.0;
      tester.view.padding = const FakeViewPadding(bottom: 32.0);
      tester.view.viewPadding = const FakeViewPadding(bottom: 32.0);
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.view.resetPadding);
      addTearDown(tester.view.resetViewPadding);

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.deviceAlerts.add(
        const BridgeAlertEvent(
          alertId: 'alrt_slim_1',
          bridgeId: 'home_bridge',
          deviceId: 'home_bridge:door_1',
          severity: 'warning',
          title: 'Cửa mở lâu',
          message: 'Cửa chính mở hơn 5 phút',
          timestamp: '2026-12-16T10:00:00Z',
        ),
      );
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Verify simulated OS bottom inset is active in MediaQuery
      final BuildContext scaffoldContext = tester.element(
        find.byType(Scaffold),
      );
      expect(MediaQuery.paddingOf(scaffoldContext).bottom, 32.0);

      // Slim BottomAppBar: content height <= 56dp (targeting 52dp) and total height with 32dp OS inset <= 88dp (no double SafeArea stacking)
      final Finder barFinder = find.byType(BottomAppBar);
      final BottomAppBar bar = tester.widget<BottomAppBar>(barFinder);
      expect(bar.height, isNotNull);
      expect(bar.height!, lessThanOrEqualTo(56));
      final Size barRenderedSize = tester.getSize(barFinder);
      expect(barRenderedSize.height, lessThanOrEqualTo(56 + 32));
      expect(barRenderedSize.height, greaterThanOrEqualTo(48 + 32));

      // Center + FAB is a compact 48x48 circle
      final Size fabSize = tester.getSize(
        find.byKey(const Key('nav_assistant_fab')),
      );
      expect(fabSize, const Size(48, 48));

      final SemanticsHandle semanticsHandle = tester.ensureSemantics();
      try {
        // Icon-only: no duplicate visible text labels inside BottomAppBar
        const Map<String, String> tabLabels = <String, String>{
          'nav_tab_home': 'Trang chủ',
          'nav_tab_workspace': 'Công việc & Phiên',
          'nav_tab_alerts': 'Thông báo & Phê duyệt',
          'nav_tab_profile': 'Cá nhân & Thiết bị',
        };
        for (final MapEntry<String, String> entry in tabLabels.entries) {
          final Finder tabFinder = find.byKey(Key(entry.key));
          expect(tabFinder, findsOneWidget);

          // >= 48x48 accessible touch target
          final Size itemSize = tester.getSize(tabFinder);
          expect(itemSize.width, greaterThanOrEqualTo(48));
          expect(itemSize.height, greaterThanOrEqualTo(48));

          // No visible Text label inside BottomAppBar for tab name
          expect(
            find.descendant(of: barFinder, matching: find.text(entry.value)),
            findsNothing,
          );

          // Full Tooltip present inside BottomAppBar
          expect(
            find.descendant(of: barFinder, matching: find.byTooltip(entry.value)),
            findsOneWidget,
          );

          // Full Semantics label preserved
          expect(
            tester.getSemantics(tabFinder).label,
            contains(entry.value),
          );
        }
      } finally {
        semanticsHandle.dispose();
      }

      // Alert badge count renders on Alerts icon
      expect(
        find.descendant(
          of: find.byKey(const Key('nav_tab_alerts')),
          matching: find.text('1'),
        ),
        findsOneWidget,
      );
    },
  );

  testWidgets(
    'All 4 scrollable tabs clear the docked BottomAppBar, protruding center + FAB, and 32dp OS bottom inset when scrolled to maxScrollExtent',
    (WidgetTester tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1.0;
      tester.view.padding = const FakeViewPadding(bottom: 32.0);
      tester.view.viewPadding = const FakeViewPadding(bottom: 32.0);
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.view.resetPadding);
      addTearDown(tester.view.resetViewPadding);

      final FakeAssistantTransport transport = FakeAssistantTransport();
      for (int i = 1; i <= 22; i++) {
        transport.connectedDevices.add(
          ConnectedDevice(
            bridgeId: 'b1',
            deviceId: 'b1:dev_$i',
            externalId: 'switch.dev_$i',
            name: 'Thiết bị số $i',
            area: 'Phòng khách',
            controlType: 'toggle',
            state: i.isEven ? 'on' : 'off',
            attributes: <String, Object?>{'value': i.isEven},
            riskTier: 'low',
          ),
        );
      }
      for (int i = 1; i <= 12; i++) {
        transport.tasks.add(
          TaskItem(
            id: i,
            title: 'Công việc số $i',
            status: 'pending',
            dueDate: '2026-12-20',
          ),
        );
        transport.sessions.add(
          SessionDetail(
            summary: SessionSummary(
              sessionId: 'sess_clear_$i',
              title: 'Phiên hội thoại số $i',
              summary: 'Tóm tắt phiên $i',
              turnCount: i,
              createdAt: '2026-12-16T09:00:00Z',
              updatedAt: '2026-12-16T10:00:00Z',
            ),
            messages: const <ChatMessage>[],
          ),
        );
        transport.deviceAlerts.add(
          BridgeAlertEvent(
            alertId: 'alrt_clear_$i',
            bridgeId: 'b1',
            deviceId: 'b1:dev_$i',
            severity: 'warning',
            title: 'Cảnh báo thiết bị #$i',
            message: 'Chi tiết cảnh báo số $i',
            timestamp: '2026-12-16T10:00:00Z',
          ),
        );
      }

      final List<DeviceCapabilityDescriptor> manyCapabilities =
          List<DeviceCapabilityDescriptor>.generate(
            10,
            (int index) => DeviceCapabilityDescriptor(
              id: 'cap_${index + 1}',
              title: 'Năng lực thiết bị #${index + 1}',
              description: 'Mô tả năng lực thử nghiệm số ${index + 1}.',
              supportedOnPlatform: true,
              enabled: index.isEven,
              permissionGranted: true,
              riskTier: 'low',
            ),
          );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(
          initialCapabilities: manyCapabilities,
        ),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      Future<void> scrollActiveVerticalViewToEnd() async {
        final Finder scrollableFinder = find
            .byWidgetPredicate(
              (Widget w) =>
                  w is Scrollable && w.axisDirection == AxisDirection.down,
            )
            .first;
        final ScrollableState scrollable = tester.state<ScrollableState>(
          scrollableFinder,
        );
        scrollable.position.jumpTo(scrollable.position.maxScrollExtent);
        await tester.pumpAndSettle();
      }

      double fabTopDy() =>
          tester.getTopLeft(find.byKey(const Key('nav_assistant_fab'))).dy;

      // 1. Home Bento (22 devices)
      await scrollActiveVerticalViewToEnd();
      final Finder lastDeviceCard = find.byKey(
        const Key('connected_device_card_b1:dev_22'),
      );
      expect(lastDeviceCard, findsOneWidget);
      expect(
        tester.getBottomLeft(lastDeviceCard).dy,
        lessThan(fabTopDy()),
        reason: 'Last Home Bento card must scroll completely above the + FAB',
      );

      // 2. Workspace (12 tasks + 12 sessions)
      await tester.tap(find.byKey(const Key('nav_tab_workspace')));
      await tester.pumpAndSettle();
      await scrollActiveVerticalViewToEnd();
      final Finder lastSessionCard = find
          .ancestor(
            of: find.byKey(const Key('session_delete_sess_clear_12')),
            matching: find.byType(Card),
          )
          .first;
      expect(lastSessionCard, findsOneWidget);
      expect(
        tester.getBottomLeft(lastSessionCard).dy,
        lessThan(fabTopDy()),
        reason: 'Last Workspace session card must scroll completely above the + FAB',
      );

      // 3. Alerts (12 alerts)
      await tester.tap(find.byKey(const Key('nav_tab_alerts')));
      await tester.pumpAndSettle();
      await scrollActiveVerticalViewToEnd();
      final Finder lastAlertCard = find
          .ancestor(
            of: find.text('Cảnh báo thiết bị #12'),
            matching: find.byType(Card),
          )
          .first;
      expect(lastAlertCard, findsOneWidget);
      expect(
        tester.getBottomLeft(lastAlertCard).dy,
        lessThan(fabTopDy()),
        reason: 'Last Alerts card must scroll completely above the + FAB',
      );

      // 4. Profile & Devices (10 capabilities)
      await tester.tap(find.byKey(const Key('nav_tab_profile')));
      await tester.pumpAndSettle();
      await scrollActiveVerticalViewToEnd();
      final Finder lastCapCard = find
          .ancestor(
            of: find.byKey(const Key('capability_switch_cap_10')),
            matching: find.byType(Card),
          )
          .first;
      expect(lastCapCard, findsOneWidget);
      expect(
        tester.getBottomLeft(lastCapCard).dy,
        lessThan(fabTopDy()),
        reason: 'Last Profile capability card must scroll completely above the + FAB',
      );
    },
  );
}
