import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

void main() {
  PairedCredentials ownerCreds() => const PairedCredentials(
    baseUrl: 'http://192.168.1.10:8001',
    userId: 'owner',
    token: 'ag_owner_token_01',
  );

  PairedCredentials memberCreds() => const PairedCredentials(
    baseUrl: 'http://192.168.1.10:8001',
    userId: 'alice',
    token: 'ag_alice_token_01',
  );

  CompanionController createController({
    required PairedCredentials creds,
    required FakeAssistantTransport transport,
    InMemoryNearbyDeviceScanner? scanner,
  }) {
    return CompanionController(
      vault: InMemorySecureVault(initialCredentials: creds),
      transport: transport,
      voice: InMemoryVoiceAdapter(),
      biometric: InMemoryBiometricAdapter(),
      capabilities: InMemoryDeviceCapabilityAdapter(),
      qrScanner: InMemoryQrScanner(),
      nearbyScanner: scanner ?? InMemoryNearbyDeviceScanner(),
    );
  }

  Future<void> pumpApp(
    WidgetTester tester,
    CompanionController controller,
  ) async {
    tester.view.physicalSize = const Size(430, 932);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(AegisCompanionApp(controller: controller));
    await tester.pumpAndSettle();
  }

  group('Owner-only Add Device entry points', () {
    testWidgets(
      'non-Owner (canOnboardDevices == false) never sees + Thêm thiết bị on Home or Profile',
      (WidgetTester tester) async {
        final FakeAssistantTransport transport = FakeAssistantTransport(
          validTokensByUser: <String, String>{'alice': 'ag_alice_token_01'},
        )..canOnboardDevices = false;

        final CompanionController controller = createController(
          creds: memberCreds(),
          transport: transport,
        );
        addTearDown(controller.dispose);

        await pumpApp(tester, controller);

        expect(find.byKey(const Key('home_add_device_button')), findsNothing);
        expect(find.text('+ Thêm thiết bị'), findsNothing);

        // Also absent when devices exist on Home
        transport.connectedDevices.add(
          const ConnectedDevice(
            bridgeId: 'b1',
            deviceId: 'b1:lamp_1',
            externalId: 'lamp_1',
            name: 'Đèn bàn',
            area: 'Phòng khách',
            controlType: 'toggle',
            state: 'off',
            attributes: <String, Object?>{'value': false},
          ),
        );
        await controller.refreshWorkspace();
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('home_add_device_button')), findsNothing);

        // Also absent on Profile & Devices tab
        await tester.tap(find.byKey(const Key('nav_tab_profile')));
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('profile_add_device_button')), findsNothing);
      },
    );

    testWidgets(
      'Owner (canOnboardDevices == true) sees + Thêm thiết bị on empty Home, populated Home, and Profile',
      (WidgetTester tester) async {
        final FakeAssistantTransport transport = FakeAssistantTransport(
          validTokensByUser: <String, String>{'owner': 'ag_owner_token_01'},
        )..canOnboardDevices = true;

        final CompanionController controller = createController(
          creds: ownerCreds(),
          transport: transport,
        );
        addTearDown(controller.dispose);

        await pumpApp(tester, controller);

        // Empty-devices state on Home
        expect(find.byKey(const Key('home_add_device_button')), findsOneWidget);
        expect(
          tester.getSize(find.byKey(const Key('home_add_device_button'))).height,
          greaterThanOrEqualTo(48),
        );

        // Populated-devices state on Home
        transport.connectedDevices.add(
          const ConnectedDevice(
            bridgeId: 'b1',
            deviceId: 'b1:lamp_1',
            externalId: 'lamp_1',
            name: 'Đèn trần',
            area: 'Phòng ngủ',
            controlType: 'toggle',
            state: 'on',
            attributes: <String, Object?>{'value': true},
          ),
        );
        await controller.refreshWorkspace();
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('home_add_device_button')), findsOneWidget);

        // Profile & Devices tab
        await tester.tap(find.byKey(const Key('nav_tab_profile')));
        await tester.pumpAndSettle();
        expect(
          find.byKey(const Key('profile_add_device_button')),
          findsOneWidget,
        );
        expect(
          tester
              .getSize(find.byKey(const Key('profile_add_device_button')))
              .height,
          greaterThanOrEqualTo(48),
        );
      },
    );
  });

  group('Nearby Wi-Fi & BLE discovery and matching inside onboarding sheet', () {
    testWidgets(
      'auto-starts scan on open, renders matched Wi-Fi & custom BLE candidates with Kết nối, shows transparent guidance for unmatched BLE, supports Quét lại, and stops scan on close',
      (WidgetTester tester) async {
        const DiscoveredNearbyDevice wifiEsp = DiscoveredNearbyDevice(
          id: 'wifi:192.168.1.42:6053',
          transport: NearbyTransport.wifi,
          displayName: 'Living Room Proxy',
          host: '192.168.1.42',
          port: 6053,
          serviceType: '_esphomelib._tcp',
          protocolHint: 'esphome',
        );
        const DiscoveredNearbyDevice customBle = DiscoveredNearbyDevice(
          id: 'ble:11:22:33:44:55:66',
          transport: NearbyTransport.bluetooth,
          displayName: 'AegisLock-Pro',
          rssi: -54,
          serviceUuids: <String>['aeg1'],
          protocolHint: 'generic_ble',
        );
        const DiscoveredNearbyDevice unmatchedBle = DiscoveredNearbyDevice(
          id: 'ble:aa:bb:cc:dd:ee:ff',
          transport: NearbyTransport.bluetooth,
          displayName: 'ShellyBLU Button1',
          rssi: -68,
          serviceUuids: <String>['fcd2'],
          protocolHint: 'bthome',
        );

        final InMemoryNearbyDeviceScanner scanner = InMemoryNearbyDeviceScanner(
          autoComplete: false,
          initialDevices: const <DiscoveredNearbyDevice>[
            wifiEsp,
            customBle,
            unmatchedBle,
          ],
          radioStatus: const NearbyRadioStatus(
            wifiState: NearbyRadioState.scanning,
            bluetoothState: NearbyRadioState.scanning,
          ),
        );

        final FakeAssistantTransport transport = FakeAssistantTransport(
          validTokensByUser: <String, String>{'owner': 'ag_owner_token_01'},
        )
          ..canOnboardDevices = true
          ..onboardingBridges.addAll(const <OnboardingBridgeInfo>[
            OnboardingBridgeInfo(
              bridgeId: 'ha_main',
              bridgeName: 'Cầu nối Trung tâm',
            ),
            OnboardingBridgeInfo(
              bridgeId: 'diy_ble',
              bridgeName: 'Cầu nối BLE Riêng',
            ),
          ])
          ..onboardingCandidateMatcher = (List<Map<String, Object?>> cands) {
            return cands
                .map((Map<String, Object?> c) {
                  final String cid = (c['candidate_id'] as String?) ?? '';
                  if (cid == wifiEsp.id) {
                    return const OnboardingCandidateMatch(
                      candidateId: 'wifi:192.168.1.42:6053',
                      transport: 'wifi',
                      name: 'Living Room Proxy',
                      matched: true,
                      bridgeId: 'ha_main',
                      bridgeName: 'Cầu nối Trung tâm',
                      handler: 'esphome',
                      label: 'ESPHome',
                    );
                  }
                  if (cid == customBle.id) {
                    return const OnboardingCandidateMatch(
                      candidateId: 'ble:11:22:33:44:55:66',
                      transport: 'bluetooth',
                      name: 'AegisLock-Pro',
                      matched: true,
                      bridgeId: 'diy_ble',
                      bridgeName: 'Cầu nối BLE Riêng',
                      handler: 'aegis_ble_lock',
                      label: 'Aegis BLE Lock',
                    );
                  }
                  return OnboardingCandidateMatch(
                    candidateId: cid,
                    transport: (c['transport'] as String?) ?? 'bluetooth',
                    name: (c['name'] as String?) ?? '',
                    matched: false,
                    reason: 'No Bluetooth-capable bridge matched',
                  );
                })
                .toList(growable: false);
          };

        final CompanionController controller = createController(
          creds: ownerCreds(),
          transport: transport,
          scanner: scanner,
        );
        addTearDown(controller.dispose);

        await pumpApp(tester, controller);
        await tester.tap(find.byKey(const Key('home_add_device_button')));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 250));

        // Auto-started scan with 9s default duration
        expect(scanner.startScanCalls, 1);
        expect(scanner.lastRequestedDuration, const Duration(seconds: 9));
        expect(find.byKey(const Key('onboarding_scan_progress')), findsOneWidget);

        // Matched Wi-Fi candidate shows IP and Kết nối
        expect(find.text('Living Room Proxy'), findsOneWidget);
        expect(find.textContaining('192.168.1.42:6053'), findsOneWidget);
        expect(
          find.byKey(Key('onboarding_connect_candidate_${wifiEsp.id}')),
          findsOneWidget,
        );

        // Matched custom BLE candidate also gets Kết nối (bridge-agnostic!)
        expect(find.text('AegisLock-Pro'), findsOneWidget);
        expect(
          find.byKey(Key('onboarding_connect_candidate_${customBle.id}')),
          findsOneWidget,
        );

        // Unmatched BLE candidate shows RSSI, protocol hint, and transparent proxy/Wi-Fi note
        expect(find.text('ShellyBLU Button1'), findsOneWidget);
        expect(find.textContaining('-68 dBm'), findsOneWidget);
        expect(find.textContaining('BTHome'), findsOneWidget);
        expect(
          find.textContaining('Bluetooth Proxy'),
          findsOneWidget,
        );
        expect(find.textContaining('ESPHome Bluetooth Proxy'), findsNothing);
        expect(
          find.byKey(Key('onboarding_connect_candidate_${unmatchedBle.id}')),
          findsNothing,
        );

        // Rescan button triggers a fresh scan
        scanner.completeScan();
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('onboarding_rescan_button')));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 250));
        expect(scanner.startScanCalls, 2);

        // Closing the sheet immediately stops scanning
        final int stopsBeforeClose = scanner.stopScanCalls;
        await tester.tap(find.byKey(const Key('onboarding_close_button')));
        await tester.pumpAndSettle();
        expect(scanner.stopScanCalls, greaterThan(stopsBeforeClose));
        expect(scanner.isScanning, isFalse);
      },
    );
  });

  group('Dynamic multi-step onboarding flow & searchable catalog', () {
    testWidgets(
      'completes form -> validation error -> menu -> external OAuth -> create_entry and refreshes Home Bento immediately',
      (WidgetTester tester) async {
        const DiscoveredNearbyDevice wifiEsp = DiscoveredNearbyDevice(
          id: 'wifi:192.168.1.88:6053',
          transport: NearbyTransport.wifi,
          displayName: 'Cảm biến Phòng khách',
          host: '192.168.1.88',
          port: 6053,
          serviceType: '_esphomelib._tcp',
          protocolHint: 'esphome',
        );

        final InMemoryNearbyDeviceScanner scanner = InMemoryNearbyDeviceScanner(
          initialDevices: const <DiscoveredNearbyDevice>[wifiEsp],
        );

        final FakeAssistantTransport transport = FakeAssistantTransport(
          validTokensByUser: <String, String>{'owner': 'ag_owner_token_01'},
        )
          ..canOnboardDevices = true
          ..onboardingBridges.add(
            const OnboardingBridgeInfo(
              bridgeId: 'ha_main',
              bridgeName: 'Cầu nối Nội bộ',
            ),
          )
          ..onboardingCandidateMatcher = (List<Map<String, Object?>> cands) =>
              const <OnboardingCandidateMatch>[
                OnboardingCandidateMatch(
                  candidateId: 'wifi:192.168.1.88:6053',
                  transport: 'wifi',
                  name: 'Cảm biến Phòng khách',
                  matched: true,
                  bridgeId: 'ha_main',
                  bridgeName: 'Cầu nối Nội bộ',
                  handler: 'esphome',
                  label: 'ESPHome',
                ),
              ];

        int submitCount = 0;
        transport.startOnboardingHandler = ({
          required String bridgeId,
          required String handler,
          String? flowId,
          required Map<String, Object?> discoveryData,
        }) async {
          return OnboardingStep(
            bridgeId: bridgeId,
            flowId: 'flow_multi_1',
            handler: handler,
            stepType: 'form',
            stepId: 'user',
            title: 'Cấu hình ESPHome',
            description: 'Nhập thông tin kết nối cục bộ.',
            fields: <OnboardingField>[
              OnboardingField(
                name: 'host',
                label: 'Địa chỉ IP',
                fieldType: 'text',
                required: true,
                defaultValue: discoveryData['host'],
              ),
              const OnboardingField(
                name: 'password',
                label: 'Mã mã hóa',
                fieldType: 'password',
                required: true,
              ),
              const OnboardingField(
                name: 'port',
                label: 'Cổng',
                fieldType: 'integer',
                required: true,
                defaultValue: 6053,
              ),
              const OnboardingField(
                name: 'use_tls',
                label: 'Bật TLS',
                fieldType: 'boolean',
                required: false,
                defaultValue: false,
              ),
              const OnboardingField(
                name: 'profile',
                label: 'Chế độ',
                fieldType: 'select',
                required: true,
                defaultValue: 'standard',
                options: <OnboardingSelectOption>[
                  OnboardingSelectOption(value: 'standard', label: 'Tiêu chuẩn'),
                  OnboardingSelectOption(value: 'proxy', label: 'Bluetooth Proxy'),
                ],
              ),
            ],
          );
        };

        transport.submitOnboardingHandler = ({
          required String bridgeId,
          required String flowId,
          required Map<String, Object?> userInput,
          String? nextStepId,
        }) async {
          submitCount += 1;
          if (submitCount == 1) {
            // Return form with server validation error
            return OnboardingStep(
              bridgeId: bridgeId,
              flowId: flowId,
              handler: 'esphome',
              stepType: 'form',
              stepId: 'user',
              title: 'Cấu hình ESPHome',
              fields: <OnboardingField>[
                OnboardingField(
                  name: 'host',
                  label: 'Địa chỉ IP',
                  fieldType: 'text',
                  required: true,
                  defaultValue: userInput['host'],
                ),
                const OnboardingField(
                  name: 'password',
                  label: 'Mã mã hóa',
                  fieldType: 'password',
                  required: true,
                ),
                const OnboardingField(
                  name: 'port',
                  label: 'Cổng',
                  fieldType: 'integer',
                  required: true,
                  defaultValue: 6053,
                ),
                const OnboardingField(
                  name: 'use_tls',
                  label: 'Bật TLS',
                  fieldType: 'boolean',
                  required: false,
                  defaultValue: false,
                ),
                const OnboardingField(
                  name: 'profile',
                  label: 'Chế độ',
                  fieldType: 'select',
                  required: true,
                  defaultValue: 'standard',
                  options: <OnboardingSelectOption>[
                    OnboardingSelectOption(value: 'standard', label: 'Tiêu chuẩn'),
                    OnboardingSelectOption(
                      value: 'proxy',
                      label: 'Bluetooth Proxy',
                    ),
                  ],
                ),
              ],
              errors: const <String, String>{
                'password': 'Mã mã hóa không đúng',
                'base': 'Không thể xác thực thiết bị',
              },
            );
          }
          if (submitCount == 2) {
            // Advance to menu choice step
            return OnboardingStep(
              bridgeId: bridgeId,
              flowId: flowId,
              handler: 'esphome',
              stepType: 'menu',
              stepId: 'choose_mode',
              title: 'Chọn phương thức ghép nối',
              menuOptions: const <OnboardingMenuOption>[
                OnboardingMenuOption(
                  id: 'oauth_step',
                  label: 'Xác thực OAuth qua trình duyệt',
                  description: 'Ủy quyền tài khoản đám mây',
                ),
              ],
            );
          }
          if (submitCount == 3) {
            expect(nextStepId, 'oauth_step');
            return OnboardingStep(
              bridgeId: bridgeId,
              flowId: flowId,
              handler: 'esphome',
              stepType: 'external',
              stepId: 'oauth_step',
              title: 'Đăng nhập trình duyệt',
              externalUrl: 'https://auth.example.local/authorize?state=xyz',
            );
          }

          // Final create_entry step adds a brand new device to backend!
          transport.connectedDevices.add(
            const ConnectedDevice(
              bridgeId: 'ha_main',
              deviceId: 'ha_main:sensor.living_proxy',
              externalId: 'sensor.living_proxy',
              name: 'Cảm biến mới thêm',
              area: 'Phòng khách',
              controlType: 'sensor',
              state: '25.5',
              attributes: <String, Object?>{'unit': '°C'},
            ),
          );
          return OnboardingStep(
            bridgeId: bridgeId,
            flowId: flowId,
            handler: 'esphome',
            stepType: 'create_entry',
            title: 'Hoàn tất',
            entryTitle: 'Cảm biến Phòng khách',
            syncedDevicesCount: 1,
            createdDeviceIds: const <String>['ha_main:sensor.living_proxy'],
          );
        };

        final CompanionController controller = createController(
          creds: ownerCreds(),
          transport: transport,
          scanner: scanner,
        );
        addTearDown(controller.dispose);

        await pumpApp(tester, controller);
        await tester.tap(find.byKey(const Key('home_add_device_button')));
        await tester.pumpAndSettle();

        // Tap Kết nối on matched Wi-Fi candidate
        await tester.tap(
          find.byKey(Key('onboarding_connect_candidate_${wifiEsp.id}')),
        );
        await tester.pumpAndSettle();

        // Pre-filled host & dynamic field types
        expect(find.text('192.168.1.88'), findsOneWidget);
        expect(find.byKey(const Key('onboarding_field_password')), findsOneWidget);
        expect(find.byKey(const Key('onboarding_field_port')), findsOneWidget);
        expect(find.byKey(const Key('onboarding_field_use_tls')), findsOneWidget);
        expect(
          find.byKey(const Key('onboarding_field_user_profile')),
          findsOneWidget,
        );

        // Toggle password visibility and enter wrong password
        await tester.tap(
          find.byKey(const Key('onboarding_toggle_obscure_password')),
        );
        await tester.pump();
        await tester.enterText(
          find.byKey(const Key('onboarding_field_password')),
          'wrong_key',
        );
        await tester.tap(find.byKey(const Key('onboarding_submit_button')));
        await tester.pumpAndSettle();

        // Inline field + base error displayed
        expect(find.text('Mã mã hóa không đúng'), findsOneWidget);
        expect(find.byKey(const Key('onboarding_base_error')), findsOneWidget);
        expect(find.text('Không thể xác thực thiết bị'), findsOneWidget);

        // Fix password & toggle boolean, then submit -> menu step
        await tester.enterText(
          find.byKey(const Key('onboarding_field_password')),
          'good_key_123',
        );
        await tester.tap(find.byKey(const Key('onboarding_field_use_tls')));
        await tester.pump();
        await tester.tap(find.byKey(const Key('onboarding_submit_button')));
        await tester.pumpAndSettle();

        // Verify submitted typed payload
        final Map<String, Object?> secondInput =
            transport.recordedOnboardingSubmissions[1]['user_input']!
                as Map<String, Object?>;
        expect(secondInput['host'], '192.168.1.88');
        expect(secondInput['password'], 'good_key_123');
        expect(secondInput['port'], 6053);
        expect(secondInput['use_tls'], isTrue);
        expect(secondInput['profile'], 'standard');

        // Menu step rendered -> tap choice -> external OAuth step
        expect(
          find.byKey(const Key('onboarding_menu_option_oauth_step')),
          findsOneWidget,
        );
        await tester.tap(
          find.byKey(const Key('onboarding_menu_option_oauth_step')),
        );
        await tester.pumpAndSettle();

        // External OAuth step shows selectable URL and guidance
        expect(find.byKey(const Key('onboarding_external_url')), findsOneWidget);
        expect(
          find.text('https://auth.example.local/authorize?state=xyz'),
          findsOneWidget,
        );

        // Continue -> create_entry -> immediate Home Bento refresh!
        await tester.tap(
          find.byKey(const Key('onboarding_external_continue_button')),
        );
        await tester.pumpAndSettle();

        expect(find.byKey(const Key('onboarding_success_card')), findsOneWidget);
        expect(find.text('Cảm biến Phòng khách'), findsOneWidget);

        // Tap Hoàn tất -> sheet closes -> new Connected Device already visible on Home Bento!
        await tester.tap(find.byKey(const Key('onboarding_done_button')));
        await tester.pumpAndSettle();
        expect(find.text('Cảm biến mới thêm'), findsOneWidget);
      },
    );

    testWidgets(
      'displays bridge-discovered options, filters searchable manual catalog, and cancels active flow cleanly',
      (WidgetTester tester) async {
        final FakeAssistantTransport transport = FakeAssistantTransport(
          validTokensByUser: <String, String>{'owner': 'ag_owner_token_01'},
        )
          ..canOnboardDevices = true
          ..onboardingOptions.addAll(const <OnboardingOption>[
            OnboardingOption(
              bridgeId: 'ha_main',
              bridgeName: 'Cầu nối A',
              handler: 'hue',
              label: 'Philips Hue (Bridge 01)',
              description: 'Phát hiện tự động trên LAN.',
              discovered: true,
              flowId: 'disc_hue_99',
              host: '192.168.1.50',
            ),
            OnboardingOption(
              bridgeId: 'ha_main',
              bridgeName: 'Cầu nối A',
              handler: 'shelly',
              label: 'Shelly',
              description: 'Công tắc Wi-Fi Shelly',
              discovered: false,
            ),
            OnboardingOption(
              bridgeId: 'ha_main',
              bridgeName: 'Cầu nối A',
              handler: 'mqtt',
              label: 'MQTT',
              description: 'Thiết bị giao thức MQTT',
              discovered: false,
            ),
          ]);

        final CompanionController controller = createController(
          creds: ownerCreds(),
          transport: transport,
        );
        addTearDown(controller.dispose);

        await pumpApp(tester, controller);
        await tester.tap(find.byKey(const Key('home_add_device_button')));
        await tester.pumpAndSettle();

        // Bridge-discovered option appears with Kết nối
        expect(
          find.byKey(const Key('onboarding_connect_discovered_ha_main_hue')),
          findsOneWidget,
        );

        // Filter manual catalog using search field
        await tester.enterText(
          find.byKey(const Key('onboarding_search_field')),
          'mqtt',
        );
        await tester.pumpAndSettle();
        expect(
          find.byKey(const Key('onboarding_manual_option_ha_main_mqtt')),
          findsOneWidget,
        );
        expect(
          find.byKey(const Key('onboarding_manual_option_ha_main_shelly')),
          findsNothing,
        );

        // Launch manual MQTT flow and then explicitly cancel it
        await tester.tap(
          find.byKey(const Key('onboarding_manual_option_ha_main_mqtt')),
        );
        await tester.pumpAndSettle();
        expect(transport.recordedOnboardingStarts.last['handler'], 'mqtt');
        expect(find.byKey(const Key('onboarding_cancel_button')), findsOneWidget);

        await tester.tap(find.byKey(const Key('onboarding_cancel_button')));
        await tester.pumpAndSettle();

        expect(transport.recordedOnboardingCancellations, hasLength(1));
        expect(
          transport.recordedOnboardingCancellations.single['bridge_id'],
          'ha_main',
        );
        // Back to discovery & catalog view
        expect(find.byKey(const Key('onboarding_search_field')), findsOneWidget);
      },
    );

    testWidgets(
      'opens from Profile, shows permission notice and unmatched Wi-Fi info, and handles abort step cleanly',
      (WidgetTester tester) async {
        const DiscoveredNearbyDevice unmatchedWifi = DiscoveredNearbyDevice(
          id: 'wifi:192.168.1.99:80',
          transport: NearbyTransport.wifi,
          displayName: 'Printer LAN',
          host: '192.168.1.99',
          port: 80,
          serviceType: '_http._tcp',
          protocolHint: 'http',
        );
        final InMemoryNearbyDeviceScanner scanner = InMemoryNearbyDeviceScanner(
          initialDevices: const <DiscoveredNearbyDevice>[unmatchedWifi],
          radioStatus: const NearbyRadioStatus(
            wifiState: NearbyRadioState.ready,
            bluetoothState: NearbyRadioState.permissionDenied,
            bluetoothMessage: 'Chưa cấp quyền quét Bluetooth LE.',
          ),
        );

        final FakeAssistantTransport transport = FakeAssistantTransport(
          validTokensByUser: <String, String>{'owner': 'ag_owner_token_01'},
        )
          ..canOnboardDevices = true
          ..onboardingOptions.add(
            const OnboardingOption(
              bridgeId: 'ha_main',
              bridgeName: 'Cầu nối A',
              handler: 'tuya',
              label: 'Tuya',
              discovered: false,
            ),
          )
          ..startOnboardingHandler = ({
            required String bridgeId,
            required String handler,
            String? flowId,
            required Map<String, Object?> discoveryData,
          }) async {
            return OnboardingStep(
              bridgeId: bridgeId,
              flowId: 'flow_abort_1',
              handler: handler,
              stepType: 'abort',
              title: 'Đã dừng',
              reason: 'Thiết bị đã được cấu hình trước đó.',
            );
          };

        final CompanionController controller = createController(
          creds: ownerCreds(),
          transport: transport,
          scanner: scanner,
        );
        addTearDown(controller.dispose);

        await pumpApp(tester, controller);
        await tester.tap(find.byKey(const Key('nav_tab_profile')));
        await tester.pumpAndSettle();

        await tester.tap(find.byKey(const Key('profile_add_device_button')));
        await tester.pumpAndSettle();

        expect(find.text('Chưa cấp quyền quét Bluetooth LE.'), findsOneWidget);
        expect(find.text('Printer LAN'), findsOneWidget);
        expect(find.textContaining('192.168.1.99:80'), findsOneWidget);

        await tester.tap(
          find.byKey(const Key('onboarding_manual_option_ha_main_tuya')),
        );
        await tester.pumpAndSettle();

        expect(find.byKey(const Key('onboarding_abort_card')), findsOneWidget);
        expect(
          find.text('Thiết bị đã được cấu hình trước đó.'),
          findsOneWidget,
        );

        await tester.tap(
          find.byKey(const Key('onboarding_abort_back_button')),
        );
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('onboarding_search_field')), findsOneWidget);
      },
    );

    testWidgets(
      'rejects NaN/Infinity and out-of-range numeric bounds, and preserves exact spaces in password fields',
      (WidgetTester tester) async {
        final FakeAssistantTransport transport = FakeAssistantTransport(
          validTokensByUser: <String, String>{'owner': 'ag_owner_token_01'},
        )
          ..canOnboardDevices = true
          ..onboardingOptions.add(
            const OnboardingOption(
              bridgeId: 'ha_main',
              bridgeName: 'Cầu nối A',
              handler: 'custom_sensor',
              label: 'Cảm biến Tùy chỉnh',
              discovered: false,
            ),
          )
          ..startOnboardingHandler = ({
            required String bridgeId,
            required String handler,
            String? flowId,
            required Map<String, Object?> discoveryData,
          }) async {
            return OnboardingStep(
              bridgeId: bridgeId,
              flowId: 'flow_val_1',
              handler: handler,
              stepType: 'form',
              stepId: 'config',
              title: 'Cấu hình thông số',
              fields: const <OnboardingField>[
                OnboardingField(
                  name: 'password',
                  label: 'Mật khẩu',
                  fieldType: 'password',
                  required: true,
                ),
                OnboardingField(
                  name: 'port',
                  label: 'Cổng',
                  fieldType: 'integer',
                  required: true,
                  minValue: 1,
                  maxValue: 65535,
                ),
                OnboardingField(
                  name: 'gain',
                  label: 'Độ nhạy',
                  fieldType: 'number',
                  required: true,
                  minValue: 0.5,
                  maxValue: 10.5,
                ),
              ],
            );
          };

        final CompanionController controller = createController(
          creds: ownerCreds(),
          transport: transport,
        );
        addTearDown(controller.dispose);

        await pumpApp(tester, controller);
        await tester.tap(find.byKey(const Key('home_add_device_button')));
        await tester.pumpAndSettle();

        await tester.tap(
          find.byKey(
            const Key('onboarding_manual_option_ha_main_custom_sensor'),
          ),
        );
        await tester.pumpAndSettle();

        // Enter password with leading/trailing spaces, out-of-range integer, and NaN number
        await tester.enterText(
          find.byKey(const Key('onboarding_field_password')),
          '  s3cr3t pass  ',
        );
        await tester.enterText(
          find.byKey(const Key('onboarding_field_port')),
          '70000',
        );
        await tester.enterText(
          find.byKey(const Key('onboarding_field_gain')),
          'NaN',
        );
        await tester.tap(find.byKey(const Key('onboarding_submit_button')));
        await tester.pumpAndSettle();

        expect(transport.recordedOnboardingSubmissions, isEmpty);
        expect(
          find.text('Giá trị phải nhỏ hơn hoặc bằng 65535.'),
          findsOneWidget,
        );
        expect(find.text('Giá trị phải là số hợp lệ.'), findsOneWidget);

        // Also reject Infinity and below-min bounds
        await tester.enterText(
          find.byKey(const Key('onboarding_field_port')),
          '0',
        );
        await tester.enterText(
          find.byKey(const Key('onboarding_field_gain')),
          'Infinity',
        );
        await tester.tap(find.byKey(const Key('onboarding_submit_button')));
        await tester.pumpAndSettle();

        expect(transport.recordedOnboardingSubmissions, isEmpty);
        expect(find.text('Giá trị phải lớn hơn hoặc bằng 1.'), findsOneWidget);
        expect(find.text('Giá trị phải là số hợp lệ.'), findsOneWidget);

        // Reject below-min number bound
        await tester.enterText(
          find.byKey(const Key('onboarding_field_port')),
          '6053',
        );
        await tester.enterText(
          find.byKey(const Key('onboarding_field_gain')),
          '0.1',
        );
        await tester.tap(find.byKey(const Key('onboarding_submit_button')));
        await tester.pumpAndSettle();

        expect(transport.recordedOnboardingSubmissions, isEmpty);
        expect(
          find.text('Giá trị phải lớn hơn hoặc bằng 0.5.'),
          findsOneWidget,
        );

        // Valid bounds succeed and preserve exact password spaces
        await tester.enterText(
          find.byKey(const Key('onboarding_field_gain')),
          '2.5',
        );
        await tester.tap(find.byKey(const Key('onboarding_submit_button')));
        await tester.pumpAndSettle();

        expect(transport.recordedOnboardingSubmissions, hasLength(1));
        final Map<String, Object?> submitted =
            transport.recordedOnboardingSubmissions.single['user_input']!
                as Map<String, Object?>;
        expect(submitted['password'], '  s3cr3t pass  ');
        expect(submitted['port'], 6053);
        expect(submitted['gain'], 2.5);
      },
    );

    testWidgets(
      'cancels an in-flight startDeviceOnboarding cleanly if the sheet is dismissed before it resolves',
      (WidgetTester tester) async {
        final Completer<OnboardingStep> pendingStart =
            Completer<OnboardingStep>();
        final FakeAssistantTransport transport = FakeAssistantTransport(
          validTokensByUser: <String, String>{'owner': 'ag_owner_token_01'},
        )
          ..canOnboardDevices = true
          ..onboardingOptions.add(
            const OnboardingOption(
              bridgeId: 'ha_main',
              bridgeName: 'Cầu nối A',
              handler: 'shelly',
              label: 'Shelly',
              discovered: false,
            ),
          )
          ..startOnboardingHandler = ({
            required String bridgeId,
            required String handler,
            String? flowId,
            required Map<String, Object?> discoveryData,
          }) {
            return pendingStart.future;
          };

        final CompanionController controller = createController(
          creds: ownerCreds(),
          transport: transport,
        );
        addTearDown(controller.dispose);

        await pumpApp(tester, controller);
        await tester.tap(find.byKey(const Key('home_add_device_button')));
        await tester.pumpAndSettle();

        // Tap manual option to start an in-flight startDeviceOnboarding request
        await tester.tap(
          find.byKey(const Key('onboarding_manual_option_ha_main_shelly')),
        );
        await tester.pump();
        expect(controller.isSubmittingOnboarding, isTrue);
        expect(controller.activeOnboardingStep, isNull);

        // Dismiss sheet BEFORE startOnboardingFlow resolves
        await tester.tap(find.byKey(const Key('onboarding_close_button')));
        await tester.pumpAndSettle();

        // Now resolve the delayed backend response
        pendingStart.complete(
          const OnboardingStep(
            bridgeId: 'ha_main',
            flowId: 'flow_late_orphan_99',
            handler: 'shelly',
            stepType: 'form',
            stepId: 'user',
            title: 'Shelly',
          ),
        );
        await tester.pumpAndSettle();

        // Stale step must NOT overwrite state, and backend flow must be cancelled!
        expect(controller.activeOnboardingStep, isNull);
        expect(controller.isSubmittingOnboarding, isFalse);
        expect(transport.recordedOnboardingCancellations, hasLength(1));
        expect(
          transport.recordedOnboardingCancellations.single['bridge_id'],
          'ha_main',
        );
        expect(
          transport.recordedOnboardingCancellations.single['flow_id'],
          'flow_late_orphan_99',
        );
      },
    );
  });
}
