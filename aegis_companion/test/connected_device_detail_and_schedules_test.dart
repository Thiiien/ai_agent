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
    'CompanionController loads, creates, toggles, deletes Device Schedules per device, surfaces API errors, skips sensor/unsupported devices, and clears cache on unpair',
    () async {
      final FakeAssistantTransport transport = FakeAssistantTransport();
      const ConnectedDevice lamp = ConnectedDevice(
        bridgeId: 'ha_bridge',
        deviceId: 'ha_bridge:light.living',
        externalId: 'light.living',
        name: 'Đèn phòng khách',
        area: 'Phòng khách',
        controlType: 'toggle',
        state: 'off',
        attributes: <String, Object?>{'value': false},
        riskTier: 'low',
        supportsSchedules: true,
      );
      const ConnectedDevice sensor = ConnectedDevice(
        bridgeId: 'ha_bridge',
        deviceId: 'ha_bridge:sensor.temp',
        externalId: 'sensor.temp',
        name: 'Cảm biến nhiệt',
        area: 'Phòng khách',
        controlType: 'sensor',
        state: '24.5',
        attributes: <String, Object?>{'value': 24.5, 'unit': '°C'},
        riskTier: 'low',
        supportsSchedules: true,
      );
      const ConnectedDevice unsupported = ConnectedDevice(
        bridgeId: 'custom_bridge',
        deviceId: 'custom_bridge:relay_1',
        externalId: 'relay_1',
        name: 'Rơ-le phụ',
        controlType: 'toggle',
        state: 'off',
        riskTier: 'low',
        supportsSchedules: false,
      );
      transport.connectedDevices.addAll(<ConnectedDevice>[
        lamp,
        sensor,
        unsupported,
      ]);
      transport.schedulesByDeviceId[lamp.deviceId] = <DeviceSchedule>[
        const DeviceSchedule(
          scheduleId: 'aegis_sched_seed',
          deviceId: 'ha_bridge:light.living',
          label: 'Bật chiều',
          enabled: true,
          time: '18:00',
          repeatMode: 'weekly',
          weekdays: <String>['mon', 'fri'],
          action: 'turn_on',
        ),
      ];

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      // Load schedules for supported LOW device
      await controller.loadDeviceSchedules(lamp);
      expect(controller.isLoadingSchedules(lamp.deviceId), isFalse);
      expect(controller.scheduleErrorForDevice(lamp.deviceId), isNull);
      expect(controller.schedulesForDevice(lamp.deviceId), hasLength(1));
      expect(
        controller.schedulesForDevice(lamp.deviceId).single.scheduleId,
        'aegis_sched_seed',
      );

      // Sensor & unsupported devices stay cleanly empty with zero errors
      await controller.loadDeviceSchedules(sensor);
      expect(controller.schedulesForDevice(sensor.deviceId), isEmpty);
      expect(controller.scheduleErrorForDevice(sensor.deviceId), isNull);
      await controller.loadDeviceSchedules(unsupported);
      expect(controller.schedulesForDevice(unsupported.deviceId), isEmpty);
      expect(controller.scheduleErrorForDevice(unsupported.deviceId), isNull);

      // Create second schedule
      final DeviceSchedule? created = await controller.createDeviceSchedule(
        lamp,
        label: 'Tắt khuya',
        time: '23:15',
        repeatMode: 'once',
        action: 'turn_off',
      );
      expect(created, isNotNull);
      expect(controller.schedulesForDevice(lamp.deviceId), hasLength(2));

      // Toggle enabled off
      final bool toggled = await controller.toggleDeviceScheduleEnabled(
        lamp,
        created!,
        false,
      );
      expect(toggled, isTrue);
      expect(controller.isMutatingSchedule(created.scheduleId), isFalse);
      expect(
        controller
            .schedulesForDevice(lamp.deviceId)
            .firstWhere((DeviceSchedule s) => s.scheduleId == created.scheduleId)
            .enabled,
        isFalse,
      );

      // Delete created schedule
      final bool deleted = await controller.deleteDeviceSchedule(
        lamp,
        created.scheduleId,
      );
      expect(deleted, isTrue);
      expect(controller.schedulesForDevice(lamp.deviceId), hasLength(1));

      // Surface server errors cleanly per device
      transport.scheduleErrorOverride = 'Bridge tạm mất kết nối';
      final DeviceSchedule? failed = await controller.createDeviceSchedule(
        lamp,
        time: '07:00',
        repeatMode: 'once',
        action: 'turn_on',
      );
      expect(failed, isNull);
      expect(
        controller.scheduleErrorForDevice(lamp.deviceId),
        contains('Bridge tạm mất kết nối'),
      );
      transport.scheduleErrorOverride = null;

      // Unpair clears all cached schedule state
      await controller.unpair();
      expect(controller.schedulesForDevice(lamp.deviceId), isEmpty);
      expect(controller.scheduleErrorForDevice(lamp.deviceId), isNull);
    },
  );

  testWidgets(
    'tapping Bento card body opens ConnectedDeviceDetailSheet with Favorite toggle, full toggle/slider/button/sensor controls, and HIGH-risk Approval Request routing',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(412, 915));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final InMemoryPreferencesAdapter prefs = InMemoryPreferencesAdapter();
      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.connectedDevices.addAll(const <ConnectedDevice>[
        ConnectedDevice(
          bridgeId: 'ha_bridge',
          deviceId: 'ha_bridge:light.living',
          externalId: 'light.living',
          name: 'Đèn phòng khách',
          area: 'Phòng khách',
          controlType: 'toggle',
          state: 'off',
          attributes: <String, Object?>{'value': false},
          riskTier: 'low',
          supportsSchedules: true,
        ),
        ConnectedDevice(
          bridgeId: 'ha_bridge',
          deviceId: 'ha_bridge:climate.bedroom',
          externalId: 'climate.bedroom',
          name: 'Điều hòa phòng ngủ',
          area: 'Phòng ngủ',
          controlType: 'slider',
          state: '25',
          attributes: <String, Object?>{
            'value': 25,
            'min': 18,
            'max': 30,
            'unit': '°C',
          },
          riskTier: 'medium',
          supportsSchedules: true,
        ),
        ConnectedDevice(
          bridgeId: 'ha_bridge',
          deviceId: 'ha_bridge:button.scene_movie',
          externalId: 'button.scene_movie',
          name: 'Kịch bản xem phim',
          area: 'Phòng khách',
          controlType: 'button',
          state: 'idle',
          attributes: <String, Object?>{'action_label': 'Chạy kịch bản'},
          riskTier: 'low',
          supportsSchedules: true,
        ),
        ConnectedDevice(
          bridgeId: 'ha_bridge',
          deviceId: 'ha_bridge:sensor.living_temp',
          externalId: 'sensor.living_temp',
          name: 'Cảm biến nhiệt phòng khách',
          area: 'Phòng khách',
          controlType: 'sensor',
          state: '24.5',
          attributes: <String, Object?>{'value': 24.5, 'unit': '°C'},
          riskTier: 'low',
          supportsSchedules: true,
        ),
        ConnectedDevice(
          bridgeId: 'ha_bridge',
          deviceId: 'ha_bridge:lock.front_door',
          externalId: 'lock.front_door',
          name: 'Khóa cửa chính',
          area: 'Cửa ra vào',
          controlType: 'toggle',
          state: 'locked',
          attributes: <String, Object?>{'locked': true},
          riskTier: 'high',
          supportsSchedules: true,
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

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // 1. Open toggle device detail sheet from Bento card body
      await tester.ensureVisible(find.text('Đèn phòng khách'));
      await tester.tap(find.text('Đèn phòng khách'));
      await tester.pumpAndSettle();

      expect(
        find.byKey(const Key('connected_device_detail_sheet')),
        findsOneWidget,
      );
      expect(find.byKey(const Key('detail_favorite_button')), findsOneWidget);
      expect(find.byKey(const Key('detail_control_toggle')), findsOneWidget);

      // Toggle Favorite inside sheet -> persisted
      await tester.tap(find.byKey(const Key('detail_favorite_button')));
      await tester.pumpAndSettle();
      expect(controller.isFavoriteDevice('ha_bridge:light.living'), isTrue);
      expect(
        await prefs.readFavoriteDeviceIds(),
        contains('ha_bridge:light.living'),
      );

      // Toggle power inside sheet -> updates state live
      await tester.tap(find.byKey(const Key('detail_control_toggle')));
      await tester.pumpAndSettle();
      expect(
        controller.connectedDevices
            .firstWhere((ConnectedDevice d) => d.deviceId == 'ha_bridge:light.living')
            .isToggleOn,
        isTrue,
      );

      // Dismiss sheet
      Navigator.of(
        tester.element(find.byKey(const Key('connected_device_detail_sheet'))),
      ).pop();
      await tester.pumpAndSettle();

      // 2. Open slider device detail sheet and drag slider
      await tester.ensureVisible(find.text('Điều hòa phòng ngủ'));
      await tester.tap(find.text('Điều hòa phòng ngủ'));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('detail_control_slider')), findsOneWidget);
      expect(
        find.byKey(const Key('detail_control_slider_value')),
        findsOneWidget,
      );
      await tester.drag(
        find.byKey(const Key('detail_control_slider')),
        const Offset(-100, 0),
      );
      await tester.pumpAndSettle();
      expect(
        transport.executedDeviceActions.any(
          (Map<String, Object?> a) =>
              a['device_id'] == 'ha_bridge:climate.bedroom' &&
              a['action'] == 'set_value',
        ),
        isTrue,
      );
      Navigator.of(
        tester.element(find.byKey(const Key('connected_device_detail_sheet'))),
      ).pop();
      await tester.pumpAndSettle();

      // 3. Open button device detail sheet and trigger
      await tester.ensureVisible(find.text('Kịch bản xem phim'));
      await tester.tap(find.text('Kịch bản xem phim'));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('detail_control_button')), findsOneWidget);
      await tester.tap(find.byKey(const Key('detail_control_button')));
      await tester.pumpAndSettle();
      expect(
        controller.connectedDevices
            .firstWhere(
              (ConnectedDevice d) => d.deviceId == 'ha_bridge:button.scene_movie',
            )
            .state,
        'triggered',
      );
      Navigator.of(
        tester.element(find.byKey(const Key('connected_device_detail_sheet'))),
      ).pop();
      await tester.pumpAndSettle();

      // 4. Open sensor device detail sheet -> telemetry card, no interactive controls
      await tester.ensureVisible(find.text('Cảm biến nhiệt phòng khách'));
      await tester.tap(find.text('Cảm biến nhiệt phòng khách'));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('detail_sensor_telemetry')), findsOneWidget);
      expect(find.byKey(const Key('detail_control_toggle')), findsNothing);
      expect(find.byKey(const Key('detail_control_slider')), findsNothing);
      expect(find.byKey(const Key('detail_control_button')), findsNothing);
      Navigator.of(
        tester.element(find.byKey(const Key('connected_device_detail_sheet'))),
      ).pop();
      await tester.pumpAndSettle();

      // 5. Open HIGH-risk lock detail sheet -> toggling routes to Approval Request in Alerts tab!
      await tester.ensureVisible(find.text('Khóa cửa chính'));
      await tester.tap(find.text('Khóa cửa chính'));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('detail_control_toggle')));
      await tester.pumpAndSettle();
      expect(controller.pendingApprovals, hasLength(1));
      expect(controller.selectedTabIndex, CompanionController.tabAlerts);
      expect(
        find.byKey(const Key('connected_device_detail_sheet')),
        findsNothing,
      );
    },
  );

  testWidgets(
    'Device Schedule section supports auto-loading, creating once & weekly schedules (toggle + slider + button), toggling enabled, deleting, and displaying error feedback',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      const ConnectedDevice lamp = ConnectedDevice(
        bridgeId: 'ha_bridge',
        deviceId: 'ha_bridge:light.living',
        externalId: 'light.living',
        name: 'Đèn phòng khách',
        area: 'Phòng khách',
        controlType: 'toggle',
        state: 'off',
        attributes: <String, Object?>{'value': false},
        riskTier: 'low',
        supportsSchedules: true,
      );
      const ConnectedDevice ac = ConnectedDevice(
        bridgeId: 'ha_bridge',
        deviceId: 'ha_bridge:climate.bedroom',
        externalId: 'climate.bedroom',
        name: 'Điều hòa phòng ngủ',
        area: 'Phòng ngủ',
        controlType: 'slider',
        state: '25',
        attributes: <String, Object?>{
          'value': 25,
          'min': 18,
          'max': 30,
          'unit': '°C',
        },
        riskTier: 'medium',
        supportsSchedules: true,
      );
      transport.connectedDevices.addAll(<ConnectedDevice>[lamp, ac]);
      transport.schedulesByDeviceId[lamp.deviceId] = <DeviceSchedule>[
        const DeviceSchedule(
          scheduleId: 'aegis_sched_existing',
          deviceId: 'ha_bridge:light.living',
          label: 'Bật chiều',
          enabled: true,
          time: '18:00',
          repeatMode: 'weekly',
          weekdays: <String>['mon', 'wed', 'fri'],
          action: 'turn_on',
        ),
      ];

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

      // Open lamp detail sheet -> auto-loads existing schedule
      await tester.tap(find.text('Đèn phòng khách'));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('device_schedule_section')), findsOneWidget);
      expect(
        find.byKey(const Key('schedule_item_aegis_sched_existing')),
        findsOneWidget,
      );
      expect(find.text('18:00'), findsOneWidget);
      expect(find.textContaining('T2, T4, T6'), findsOneWidget);

      // 1. Create a weekly schedule: 06:45, T2 + T5, turn_off, label 'Tắt sáng'
      final Finder addBtn = find.byKey(const Key('schedule_add_toggle_button'));
      await tester.ensureVisible(addBtn);
      await tester.tap(addBtn);
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('schedule_create_form')), findsOneWidget);
      expect(
        find.byKey(const Key('schedule_time_picker_button')),
        findsOneWidget,
      );
      await tester.enterText(
        find.byKey(const Key('schedule_time_input')),
        '06:45',
      );
      await tester.ensureVisible(
        find.byKey(const Key('schedule_repeat_weekly')),
      );
      await tester.tap(find.byKey(const Key('schedule_repeat_weekly')));
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.byKey(const Key('schedule_weekday_mon')));
      await tester.tap(find.byKey(const Key('schedule_weekday_mon')));
      await tester.tap(find.byKey(const Key('schedule_weekday_thu')));
      await tester.pumpAndSettle();

      await tester.ensureVisible(
        find.byKey(const Key('schedule_action_turn_off')),
      );
      await tester.tap(find.byKey(const Key('schedule_action_turn_off')));
      await tester.pumpAndSettle();

      await tester.enterText(
        find.byKey(const Key('schedule_label_input')),
        'Tắt sáng',
      );
      await tester.ensureVisible(find.byKey(const Key('schedule_submit_button')));
      await tester.tap(find.byKey(const Key('schedule_submit_button')));
      await tester.pumpAndSettle();

      final List<DeviceSchedule> afterCreate = controller.schedulesForDevice(
        lamp.deviceId,
      );
      expect(afterCreate, hasLength(2));
      final DeviceSchedule createdWeekly = afterCreate.last;
      expect(createdWeekly.time, '06:45');
      expect(createdWeekly.repeatMode, 'weekly');
      expect(createdWeekly.weekdays, equals(<String>['mon', 'thu']));
      expect(createdWeekly.action, 'turn_off');
      expect(createdWeekly.label, 'Tắt sáng');
      expect(find.text('06:45'), findsOneWidget);
      expect(find.textContaining('T2, T5'), findsOneWidget);

      // 2. Toggle newly created schedule OFF
      final Finder schedSwitch = find.byKey(
        Key('schedule_toggle_${createdWeekly.scheduleId}'),
      );
      await tester.ensureVisible(schedSwitch);
      await tester.tap(schedSwitch);
      await tester.pumpAndSettle();
      expect(
        controller
            .schedulesForDevice(lamp.deviceId)
            .firstWhere((DeviceSchedule s) => s.scheduleId == createdWeekly.scheduleId)
            .enabled,
        isFalse,
      );

      // 3. Delete newly created schedule
      final Finder deleteBtn = find.byKey(
        Key('schedule_delete_${createdWeekly.scheduleId}'),
      );
      await tester.ensureVisible(deleteBtn);
      await tester.tap(deleteBtn);
      await tester.pumpAndSettle();
      expect(controller.schedulesForDevice(lamp.deviceId), hasLength(1));
      expect(
        find.byKey(Key('schedule_item_${createdWeekly.scheduleId}')),
        findsNothing,
      );

      // Dismiss lamp sheet and test MEDIUM slider device creating a 'once' set_value schedule
      Navigator.of(
        tester.element(find.byKey(const Key('connected_device_detail_sheet'))),
      ).pop();
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('Điều hòa phòng ngủ'));
      await tester.tap(find.text('Điều hòa phòng ngủ'));
      await tester.pumpAndSettle();

      await tester.ensureVisible(
        find.byKey(const Key('schedule_add_toggle_button')),
      );
      await tester.tap(find.byKey(const Key('schedule_add_toggle_button')));
      await tester.pumpAndSettle();

      await tester.enterText(
        find.byKey(const Key('schedule_time_input')),
        '22:30',
      );
      expect(find.byKey(const Key('schedule_value_slider')), findsOneWidget);
      await tester.ensureVisible(find.byKey(const Key('schedule_submit_button')));
      await tester.tap(find.byKey(const Key('schedule_submit_button')));
      await tester.pumpAndSettle();

      final List<DeviceSchedule> acSchedules = controller.schedulesForDevice(
        ac.deviceId,
      );
      expect(acSchedules, hasLength(1));
      expect(acSchedules.single.repeatMode, 'once');
      expect(acSchedules.single.action, 'set_value');
      expect(acSchedules.single.value, 25);
      expect(find.textContaining('Một lần'), findsOneWidget);
      expect(find.textContaining('25 °C'), findsWidgets);

      // Validation & server error feedback banner in UI
      await tester.ensureVisible(
        find.byKey(const Key('schedule_add_toggle_button')),
      );
      await tester.tap(find.byKey(const Key('schedule_add_toggle_button')));
      await tester.pumpAndSettle();
      await tester.enterText(
        find.byKey(const Key('schedule_time_input')),
        '25:99',
      );
      await tester.ensureVisible(find.byKey(const Key('schedule_submit_button')));
      await tester.tap(find.byKey(const Key('schedule_submit_button')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('schedule_error_banner')), findsOneWidget);

      await tester.enterText(
        find.byKey(const Key('schedule_time_input')),
        '21:00',
      );
      transport.scheduleErrorOverride = 'Bridge tạm thời không phản hồi';
      await tester.ensureVisible(find.byKey(const Key('schedule_submit_button')));
      await tester.tap(find.byKey(const Key('schedule_submit_button')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('schedule_error_banner')), findsOneWidget);
      expect(find.textContaining('Bridge tạm thời không phản hồi'), findsOneWidget);
      transport.scheduleErrorOverride = null;
    },
  );

  testWidgets(
    'HIGH risk device shows security warning blocking schedule creation/enable while allowing legacy delete; sensor and supports_schedules:false hide schedule form cleanly',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      const ConnectedDevice lock = ConnectedDevice(
        bridgeId: 'ha_bridge',
        deviceId: 'ha_bridge:lock.front_door',
        externalId: 'lock.front_door',
        name: 'Khóa cửa chính',
        area: 'Cửa ra vào',
        controlType: 'toggle',
        state: 'locked',
        attributes: <String, Object?>{'locked': true},
        riskTier: 'high',
        supportsSchedules: true,
      );
      const ConnectedDevice sensor = ConnectedDevice(
        bridgeId: 'ha_bridge',
        deviceId: 'ha_bridge:sensor.temp',
        externalId: 'sensor.temp',
        name: 'Cảm biến nhiệt',
        area: 'Phòng khách',
        controlType: 'sensor',
        state: '24.5',
        attributes: <String, Object?>{'value': 24.5, 'unit': '°C'},
        riskTier: 'low',
        supportsSchedules: true,
      );
      const ConnectedDevice unsupported = ConnectedDevice(
        bridgeId: 'custom_bridge',
        deviceId: 'custom_bridge:relay_1',
        externalId: 'relay_1',
        name: 'Rơ-le phụ',
        area: 'Kho',
        controlType: 'toggle',
        state: 'off',
        attributes: <String, Object?>{'value': false},
        riskTier: 'low',
        supportsSchedules: false,
      );
      transport.connectedDevices.addAll(<ConnectedDevice>[
        lock,
        sensor,
        unsupported,
      ]);
      transport.schedulesByDeviceId[lock.deviceId] = <DeviceSchedule>[
        const DeviceSchedule(
          scheduleId: 'aegis_sched_legacy_lock',
          deviceId: 'ha_bridge:lock.front_door',
          label: 'Lịch cũ',
          enabled: false,
          time: '07:00',
          repeatMode: 'once',
          action: 'turn_on',
        ),
      ];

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

      // 1. HIGH risk lock: security warning shown, create & enable hidden, legacy schedule viewable & deletable
      await tester.ensureVisible(find.text('Khóa cửa chính'));
      await tester.tap(find.text('Khóa cửa chính'));
      await tester.pumpAndSettle();

      expect(
        find.byKey(const Key('schedule_high_risk_blocked_notice')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('schedule_add_toggle_button')),
        findsNothing,
      );
      expect(find.byKey(const Key('schedule_create_form')), findsNothing);
      expect(
        find.byKey(const Key('schedule_toggle_aegis_sched_legacy_lock')),
        findsNothing,
      );
      expect(
        find.byKey(const Key('schedule_item_aegis_sched_legacy_lock')),
        findsOneWidget,
      );

      final Finder legacyDelete = find.byKey(
        const Key('schedule_delete_aegis_sched_legacy_lock'),
      );
      await tester.ensureVisible(legacyDelete);
      await tester.tap(legacyDelete);
      await tester.pumpAndSettle();
      expect(controller.schedulesForDevice(lock.deviceId), isEmpty);

      Navigator.of(
        tester.element(find.byKey(const Key('connected_device_detail_sheet'))),
      ).pop();
      await tester.pumpAndSettle();

      // 2. Sensor device: schedule section & form cleanly hidden, zero errors
      await tester.ensureVisible(find.text('Cảm biến nhiệt'));
      await tester.tap(find.text('Cảm biến nhiệt'));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('device_schedule_section')), findsNothing);
      expect(
        find.byKey(const Key('schedule_add_toggle_button')),
        findsNothing,
      );
      expect(
        find.byKey(const Key('schedule_high_risk_blocked_notice')),
        findsNothing,
      );
      expect(find.byKey(const Key('schedule_error_banner')), findsNothing);
      expect(controller.scheduleErrorForDevice(sensor.deviceId), isNull);

      Navigator.of(
        tester.element(find.byKey(const Key('connected_device_detail_sheet'))),
      ).pop();
      await tester.pumpAndSettle();

      // 3. Bridge with supports_schedules: false -> schedule section & form cleanly hidden, zero errors
      await tester.ensureVisible(find.text('Rơ-le phụ'));
      await tester.tap(find.text('Rơ-le phụ'));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('device_schedule_section')), findsNothing);
      expect(
        find.byKey(const Key('schedule_add_toggle_button')),
        findsNothing,
      );
      expect(find.byKey(const Key('schedule_error_banner')), findsNothing);
      expect(controller.scheduleErrorForDevice(unsupported.deviceId), isNull);
    },
  );
}
