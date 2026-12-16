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

  testWidgets(
    'stays 100% sleek Personal Assistant with 0 Connected Devices, then dynamically renders schema-driven toggle/slider/sensor/button cards and real-time bridge.alert.v1 events once granted',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(900, 1600));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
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

      // 1. Sleek Personal-Assistant-centric navigation: 4 tabs + center + Assistant FAB, zero hardcoded Smart Home tab
      expect(find.byKey(const Key('nav_tab_home')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_workspace')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_alerts')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_profile')), findsOneWidget);
      expect(find.byKey(const Key('nav_assistant_fab')), findsOneWidget);
      expect(find.text('Nhà thông minh'), findsNothing);
      expect(find.text('Smart Home'), findsNothing);

      // Zero Connected Devices -> NO empty smart-home grid or connected_devices_section on Home
      expect(
        find.byKey(const Key('connected_devices_section')),
        findsNothing,
      );
      await tester.tap(find.byKey(const Key('nav_tab_alerts')));
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('bridge_alerts_section')),
        findsNothing,
      );
      await tester.tap(find.byKey(const Key('nav_tab_home')));
      await tester.pumpAndSettle();

      // 2. Owner grants Alice 4 Connected Devices covering toggle, slider, sensor, and button
      transport.connectedDevices.addAll(const <ConnectedDevice>[
        ConnectedDevice(
          bridgeId: 'office_bridge',
          deviceId: 'office_bridge:desk_lamp',
          externalId: 'desk_lamp',
          name: 'Đèn bàn làm việc',
          area: 'Phòng làm việc',
          controlType: 'toggle',
          state: 'off',
          attributes: <String, Object?>{'value': false},
          riskTier: 'low',
        ),
        ConnectedDevice(
          bridgeId: 'office_bridge',
          deviceId: 'office_bridge:ac_setpoint',
          externalId: 'ac_setpoint',
          name: 'Điều hòa trung tâm',
          area: 'Phòng làm việc',
          controlType: 'slider',
          state: '26',
          attributes: <String, Object?>{
            'value': 26,
            'min': 18,
            'max': 30,
            'unit': '°C',
          },
          riskTier: 'medium',
        ),
        ConnectedDevice(
          bridgeId: 'office_bridge',
          deviceId: 'office_bridge:temp_sensor',
          externalId: 'temp_sensor',
          name: 'Cảm biến nhiệt độ',
          area: 'Phòng làm việc',
          controlType: 'sensor',
          state: '24.5',
          attributes: <String, Object?>{
            'value': 24.5,
            'unit': '°C',
          },
          riskTier: 'low',
        ),
        ConnectedDevice(
          bridgeId: 'gate_bridge',
          deviceId: 'gate_bridge:doorbell_chime',
          externalId: 'doorbell_chime',
          name: 'Chuông báo cổng',
          area: 'Cổng chính',
          controlType: 'button',
          state: 'idle',
          attributes: <String, Object?>{'action_label': 'Rung chuông'},
          riskTier: 'low',
        ),
      ]);

      await controller.refreshWorkspace();
      await tester.pumpAndSettle();

      expect(
        find.byKey(const Key('connected_devices_section')),
        findsOneWidget,
      );
      expect(find.text('Phòng làm việc'), findsWidgets);
      expect(find.text('Cổng chính'), findsWidgets);

      // Verify all 4 schema-driven widget types rendered accurately
      final Finder lampSwitchFinder = find.byKey(
        const Key('connected_device_toggle_office_bridge:desk_lamp'),
      );
      final Finder acSliderFinder = find.byKey(
        const Key('connected_device_slider_office_bridge:ac_setpoint'),
      );
      final Finder tempSensorFinder = find.byKey(
        const Key('connected_device_sensor_office_bridge:temp_sensor'),
      );
      final Finder chimeButtonFinder = find.byKey(
        const Key('connected_device_button_gate_bridge:doorbell_chime'),
      );

      expect(lampSwitchFinder, findsOneWidget);
      expect(tester.widget<Switch>(lampSwitchFinder).value, isFalse);

      expect(acSliderFinder, findsOneWidget);
      final Slider acSlider = tester.widget<Slider>(acSliderFinder);
      expect(acSlider.min, 18.0);
      expect(acSlider.max, 30.0);
      expect(acSlider.value, 26.0);
      expect(find.textContaining('26 °C'), findsOneWidget);

      // Sensor is strictly read-only (no toggle, slider, or button rendered for sensor)
      expect(tempSensorFinder, findsOneWidget);
      expect(find.textContaining('24.5 °C'), findsWidgets);
      expect(
        find.byKey(
          const Key('connected_device_toggle_office_bridge:temp_sensor'),
        ),
        findsNothing,
      );
      expect(
        find.byKey(
          const Key('connected_device_button_office_bridge:temp_sensor'),
        ),
        findsNothing,
      );

      expect(chimeButtonFinder, findsOneWidget);
      expect(find.text('Rung chuông'), findsOneWidget);

      // 3. Direct LOW / MEDIUM control updates state immediately without approval prompt
      await tester.tap(lampSwitchFinder);
      await tester.pumpAndSettle();

      expect(tester.widget<Switch>(lampSwitchFinder).value, isTrue);
      expect(
        controller.connectedDevices
            .firstWhere((ConnectedDevice d) => d.externalId == 'desk_lamp')
            .state,
        'on',
      );
      expect(controller.pendingApprovals, isEmpty);

      await tester.drag(acSliderFinder, const Offset(-120, 0));
      await tester.pumpAndSettle();
      final double updatedAcVal = tester.widget<Slider>(acSliderFinder).value;
      expect(updatedAcVal, lessThan(26.0));
      expect(
        transport.executedDeviceActions.any(
          (Map<String, Object?> a) =>
              a['device_id'] == 'office_bridge:ac_setpoint' &&
              a['action'] == 'set_value',
        ),
        isTrue,
      );

      await tester.tap(chimeButtonFinder);
      await tester.pumpAndSettle();
      expect(
        controller.connectedDevices
            .firstWhere((ConnectedDevice d) => d.externalId == 'doorbell_chime')
            .state,
        'triggered',
      );

      // 4. Real-time push alert over WebSocket (bridge.alert.v1) renders immediately in Thông báo & Phê duyệt
      transport.simulateServerFrame(const <String, Object?>{
        'type': 'bridge.alert.v1',
        'alert_id': 'alrt_live_01',
        'bridge_id': 'office_bridge',
        'device_id': 'office_bridge:smoke_sensor',
        'severity': 'critical',
        'title': 'Phát hiện khói phòng máy',
        'message': 'Cảm biến khói vượt ngưỡng an toàn tại tầng 2',
        'timestamp': '2026-12-15T11:45:00Z',
      });
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('nav_tab_alerts')));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('bridge_alerts_section')), findsOneWidget);
      expect(find.text('Phát hiện khói phòng máy'), findsOneWidget);
      expect(
        find.text('Cảm biến khói vượt ngưỡng an toàn tại tầng 2'),
        findsOneWidget,
      );
    },
  );

  testWidgets(
    'tapping a HIGH-risk Connected Device opens Approval Request card instead of direct execution, blocks approval on failed BiometricPort, and executes only after biometric success',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(900, 1600));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.connectedDevices.add(
        const ConnectedDevice(
          bridgeId: 'home_bridge',
          deviceId: 'home_bridge:front_lock',
          externalId: 'front_lock',
          name: 'Khóa cửa chính',
          area: 'Cửa ra vào',
          controlType: 'toggle',
          state: 'locked',
          attributes: <String, Object?>{'locked': true},
          riskTier: 'high',
        ),
      );

      final InMemoryBiometricAdapter biometric = InMemoryBiometricAdapter(
        available: true,
        nextResult: false,
      );
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: biometric,
        capabilities: InMemoryDeviceCapabilityAdapter(
          deviceProfile: const CompanionDeviceProfile(
            deviceId: 'android-pixel9-alice',
            deviceName: 'Pixel 9 Pro',
            platform: 'android',
            supportsBackgroundNotificationCollector: true,
          ),
        ),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Tap HIGH-risk front_lock switch on Home Bento -> does NOT unlock directly; routes to Approval Request card in Tab 2
      final Finder lockSwitchFinder = find.byKey(
        const Key('connected_device_toggle_home_bridge:front_lock'),
      );
      expect(tester.widget<Switch>(lockSwitchFinder).value, isFalse);

      await tester.tap(lockSwitchFinder);
      await tester.pumpAndSettle();

      expect(controller.selectedTabIndex, CompanionController.tabAlerts);

      expect(transport.executedDeviceActions, isEmpty);
      expect(controller.connectedDevices.single.state, 'locked');
      expect(controller.pendingApprovals, hasLength(1));

      final String approvalId = controller.pendingApprovals.single.approvalId;
      expect(find.byKey(Key('approval_card_$approvalId')), findsOneWidget);
      expect(find.textContaining('control_connected_device'), findsOneWidget);
      expect(find.textContaining('Khóa cửa chính'), findsWidgets);
      expect(find.textContaining('turn_on'), findsOneWidget);
      expect(find.textContaining('2026-12-15T12:30:00Z'), findsOneWidget);

      // 1. Failed/cancelled biometric MUST NOT send approve decision to Assistant Core
      await tester.tap(find.byKey(Key('approval_approve_$approvalId')));
      await tester.pumpAndSettle();

      expect(biometric.authenticateCalls, 1);
      expect(transport.recordedApprovalDecisions, isEmpty);
      expect(controller.connectedDevices.single.state, 'locked');
      expect(
        find.byKey(Key('approval_biometric_notice_$approvalId')),
        findsOneWidget,
      );

      // 2. Biometric succeeds -> sends POST /api/v1/approvals/{id}/decide (approve) with X-Companion-Device-Id & unlocks device!
      biometric.nextResult = true;
      await tester.tap(find.byKey(Key('approval_approve_$approvalId')));
      await tester.pumpAndSettle();

      expect(biometric.authenticateCalls, 2);
      expect(transport.recordedApprovalDecisions, hasLength(1));
      expect(
        transport.recordedApprovalDecisions.single['decision'],
        'approve',
      );
      expect(
        transport.lastApprovalCompanionDeviceId,
        'android-pixel9-alice',
      );
      expect(controller.pendingApprovals, isEmpty);
      expect(controller.connectedDevices.single.state, 'unlocked');
      await tester.tap(find.byKey(const Key('nav_tab_home')));
      await tester.pumpAndSettle();
      expect(tester.widget<Switch>(lockSwitchFinder).value, isTrue);
    },
  );

  testWidgets(
    'renders Taint Lock untrusted-source warning on conversational Approval Request across Trợ lý & Không gian Cá nhân (iOS profile) and handles biometric approve vs safe reject',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(900, 1600));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      int turn = 0;
      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.sseWireBuilder = (String message, String? sessionId) {
        turn += 1;
        final String apprId = 'appr_taint_$turn';
        return Stream<String>.fromIterable(<String>[
          'event: tool_call\n'
              'data: {"tool_name":"control_connected_device","risk_tier":"high","phase":"end","outcome":"pending_approval"}\n\n',
          'event: approval_required\n'
              'data: {"approval_id":"$apprId","session_id":"$sessionId","tool_name":"control_connected_device",'
              '"arguments":{"device_id":"home_bridge:desk_lamp","action":"turn_on"},'
              '"risk_tier":"high","expires_at":"2026-12-15T13:00:00Z",'
              '"taint_source":"untrusted_external_content"}\n\n',
        ]);
      };

      final InMemoryBiometricAdapter biometric = InMemoryBiometricAdapter(
        available: true,
        nextResult: true,
      );
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: biometric,
        capabilities: InMemoryDeviceCapabilityAdapter(
          deviceProfile: const CompanionDeviceProfile(
            deviceId: 'ios-iphone16-alice',
            deviceName: 'iPhone 16 Pro',
            platform: 'ios',
            supportsBackgroundNotificationCollector: false,
          ),
        ),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Open Assistant via center + FAB
      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();

      // Turn 1: Prompt-injected external content triggers Taint Lock escalation in Trợ lý chat
      await tester.enterText(
        find.byKey(const Key('chat_input_field')),
        'Tóm tắt trang web vừa mở',
      );
      await tester.tap(find.byKey(const Key('chat_send_button')));
      await tester.pumpAndSettle();

      // Inline Approval Request card renders in Trợ lý with Taint Lock untrusted-source warning banner!
      expect(
        find.byKey(const Key('approval_card_appr_taint_1')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('approval_taint_warning_appr_taint_1')),
        findsOneWidget,
      );
      expect(
        find.textContaining('untrusted_external_content'),
        findsOneWidget,
      );
      expect(find.textContaining('home_bridge:desk_lamp'), findsWidgets);
      expect(find.textContaining('2026-12-15T13:00:00Z'), findsOneWidget);

      // Also visible in Thông báo & Phê duyệt tab (close full-frame Assistant first)
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('nav_tab_alerts')));
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('approval_card_appr_taint_1')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('approval_taint_warning_appr_taint_1')),
        findsOneWidget,
      );

      // User taps Reject (Từ chối) -> cancels safely without calling biometric or executing action!
      await tester.tap(find.byKey(const Key('approval_reject_appr_taint_1')));
      await tester.pumpAndSettle();

      expect(biometric.authenticateCalls, 0);
      expect(transport.recordedApprovalDecisions, hasLength(1));
      expect(
        transport.recordedApprovalDecisions.single['decision'],
        'reject',
      );
      expect(controller.pendingApprovals, isEmpty);

      // Return to Trợ lý via center + FAB: inline card shows rejected status and Assistant rejection confirmation
      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();
      expect(find.textContaining('Đã từ chối'), findsWidgets);

      // Turn 2: Second approval request -> User approves via Face ID (BiometricPort) right from Trợ lý chat
      await tester.enterText(
        find.byKey(const Key('chat_input_field')),
        'Bật đèn bàn phòng làm việc',
      );
      await tester.tap(find.byKey(const Key('chat_send_button')));
      await tester.pumpAndSettle();

      expect(
        find.byKey(const Key('approval_card_appr_taint_2')),
        findsOneWidget,
      );
      await tester.tap(find.byKey(const Key('approval_approve_appr_taint_2')));
      await tester.pumpAndSettle();

      expect(biometric.authenticateCalls, 1);
      expect(transport.recordedApprovalDecisions, hasLength(2));
      expect(transport.recordedApprovalDecisions.last['decision'], 'approve');
      expect(transport.lastApprovalCompanionDeviceId, 'ios-iphone16-alice');
      expect(find.textContaining('Đã phê duyệt và thực thi'), findsOneWidget);
    },
  );

  testWidgets(
    'escalates even a LOW-risk Connected Device to biometric Approval Request with Taint Lock warning when active Session read untrusted external content',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(900, 1600));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.connectedDevices.add(
        const ConnectedDevice(
          bridgeId: 'office_bridge',
          deviceId: 'office_bridge:desk_lamp',
          externalId: 'desk_lamp',
          name: 'Đèn bàn',
          area: 'Phòng làm việc',
          controlType: 'toggle',
          state: 'off',
          attributes: <String, Object?>{'value': false},
          riskTier: 'low',
        ),
      );

      final InMemoryBiometricAdapter biometric = InMemoryBiometricAdapter(
        available: true,
        nextResult: true,
      );
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: biometric,
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Create an active session and mark it tainted by untrusted external notification/web content
      await controller.sendChatMessage('Đọc thông báo bên ngoài');
      await tester.pumpAndSettle();
      transport.taintedSessionIds.add(controller.activeSessionId!);

      // On Home Bento, tap LOW-risk desk_lamp -> escalated by Taint Lock to Tab 2!
      await tester.tap(
        find.byKey(const Key('connected_device_toggle_office_bridge:desk_lamp')),
      );
      await tester.pumpAndSettle();

      expect(controller.connectedDevices.single.state, 'off');
      expect(controller.pendingApprovals, hasLength(1));
      final String apprId = controller.pendingApprovals.single.approvalId;
      expect(find.byKey(Key('approval_taint_warning_$apprId')), findsOneWidget);

      await tester.tap(find.byKey(Key('approval_approve_$apprId')));
      await tester.pumpAndSettle();

      expect(biometric.authenticateCalls, 1);
      expect(controller.connectedDevices.single.state, 'on');
    },
  );
}
