import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/assistant_chat_view.dart';
import 'package:aegis_companion/companion_ui/connections_extensions_view.dart';
import 'package:aegis_companion/companion_ui/home_bento_view.dart';
import 'package:aegis_companion/companion_ui/notifications_approvals_view.dart';
import 'package:aegis_companion/companion_ui/personal_workspace_view.dart';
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

  List<ConnectedDevice> buildDevices(int count) {
    return List<ConnectedDevice>.generate(count, (int i) {
      final String id = i.toString().padLeft(2, '0');
      return ConnectedDevice(
        bridgeId: 'b1',
        deviceId: 'b1:device_$id',
        externalId: 'light.device_$id',
        name: 'Đèn số $id',
        area: i.isEven ? 'Phòng khách' : 'Phòng ngủ',
        controlType: 'toggle',
        state: i % 3 == 0 ? 'on' : 'off',
        attributes: <String, Object?>{'value': i % 3 == 0, 'domain': 'light'},
        riskTier: 'low',
      );
    });
  }

  test(
    'AegisTheme.light() and AegisTheme.dark() return cached ThemeData instances',
    () {
      final ThemeData lightFirst = AegisTheme.light();
      final ThemeData lightSecond = AegisTheme.light();
      final ThemeData darkFirst = AegisTheme.dark();
      final ThemeData darkSecond = AegisTheme.dark();

      expect(identical(lightFirst, lightSecond), isTrue);
      expect(identical(darkFirst, darkSecond), isTrue);
      expect(identical(lightFirst, darkFirst), isFalse);
      expect(lightFirst.brightness, Brightness.light);
      expect(darkFirst.brightness, Brightness.dark);
    },
  );

  testWidgets(
    'HomeBentoView lazily builds only viewport-nearby device cards for 60 Connected Devices on a 390x844 phone viewport',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.connectedDevices.addAll(buildDevices(60));

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          clock: () => DateTime(2026, 12, 16, 9, 0),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('home_briefing_card')), findsOneWidget);
      expect(find.byKey(const Key('home_device_filter_bar')), findsOneWidget);
      expect(
        find.byKey(const Key('connected_devices_section')),
        findsOneWidget,
      );

      final Finder anyDeviceCard = find.byWidgetPredicate(
        (Widget widget) =>
            widget.key is ValueKey<String> &&
            (widget.key as ValueKey<String>).value.startsWith(
              'connected_device_card_',
            ),
      );

      final int initialMountedCards = tester.widgetList(anyDeviceCard).length;
      expect(initialMountedCards, greaterThan(0));
      expect(
        initialMountedCards,
        lessThan(20),
        reason:
            'Expected viewport virtualization to mount fewer than 20 cards initially, got $initialMountedCards',
      );
      expect(
        find.byKey(const Key('connected_device_card_b1:device_59')),
        findsNothing,
      );

      // Scrolling down lazily builds far-off cards while recycling earlier ones.
      final Finder lastCard = find.byKey(
        const Key('connected_device_card_b1:device_59'),
      );
      final Finder verticalScrollable = find
          .byWidgetPredicate(
            (Widget widget) =>
                widget is Scrollable && widget.axisDirection == AxisDirection.down,
          )
          .first;
      await tester.scrollUntilVisible(
        lastCard,
        600,
        scrollable: verticalScrollable,
      );
      await tester.pumpAndSettle();

      expect(lastCard, findsOneWidget);
      expect(
        find.byKey(const Key('connected_device_card_b1:device_00')),
        findsNothing,
      );
    },
  );

  testWidgets(
    'controller notifications while Assistant tab is active do not rebuild MaterialApp or hidden tabs, while preserving hidden tab state and refreshing on return',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.connectedDevices.addAll(const <ConnectedDevice>[
        ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:device_00',
          externalId: 'light.living_main',
          name: 'Đèn phòng khách',
          area: 'Phòng khách',
          controlType: 'toggle',
          state: 'off',
          attributes: <String, Object?>{'value': false, 'domain': 'light'},
          riskTier: 'low',
        ),
        ConnectedDevice(
          bridgeId: 'b1',
          deviceId: 'b1:device_01',
          externalId: 'light.bedroom_main',
          name: 'Đèn phòng ngủ',
          area: 'Phòng ngủ',
          controlType: 'toggle',
          state: 'off',
          attributes: <String, Object?>{'value': false, 'domain': 'light'},
          riskTier: 'low',
        ),
      ]);
      transport.sseWireBuilder = (String message, String? sessionId) async* {
        yield 'event: session\ndata: {"session_id":"sess_stream_1","title":"Test"}\n\n';
        for (final String chunk in const <String>[
          'Xin ',
          'chào ',
          'từ ',
          'Aegis!',
        ]) {
          await Future<void>.delayed(const Duration(milliseconds: 5));
          yield 'event: token\ndata: {"text":"$chunk"}\n\n';
        }
        yield 'event: done\ndata: {"session_id":"sess_stream_1","text":"Xin chào từ Aegis!"}\n\n';
      };

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          clock: () => DateTime(2026, 12, 16, 9, 0),
        ),
      );
      await tester.pumpAndSettle();

      // Select 'Phòng khách' filter on Home so we can verify state preservation later.
      await tester.tap(find.byKey(const Key('home_filter_area_Phòng khách')));
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('connected_device_card_b1:device_00')),
        findsOneWidget,
      );
      expect(
        find.byKey(const Key('connected_device_card_b1:device_01')),
        findsNothing,
      );

      // Visit Workspace so both Home and Workspace are mounted, then open Assistant.
      await tester.tap(find.byKey(const Key('nav_tab_workspace')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();

      final MaterialApp materialAppBefore = tester.widget<MaterialApp>(
        find.byType(MaterialApp),
      );

      final Map<Type, int> rebuildCounts = <Type, int>{};
      final RebuildDirtyWidgetCallback? previousHook =
          debugOnRebuildDirtyWidget;
      debugOnRebuildDirtyWidget = (Element element, bool builtOnce) {
        final Type widgetType = element.widget.runtimeType;
        rebuildCounts[widgetType] = (rebuildCounts[widgetType] ?? 0) + 1;
        previousHook?.call(element, builtOnce);
      };
      addTearDown(() {
        debugOnRebuildDirtyWidget = previousHook;
      });

      // Stream a multi-chunk Assistant reply and refresh workspace while Assistant is active.
      await tester.enterText(
        find.byKey(const Key('chat_input_field')),
        'Kiểm tra hệ thống',
      );
      await tester.tap(find.byKey(const Key('chat_send_button')));
      await tester.pumpAndSettle();

      transport.connectedDevices[0] = const ConnectedDevice(
        bridgeId: 'b1',
        deviceId: 'b1:device_00',
        externalId: 'light.living_main',
        name: 'Đèn phòng khách',
        area: 'Phòng khách',
        controlType: 'toggle',
        state: 'on',
        attributes: <String, Object?>{'value': true, 'domain': 'light'},
        riskTier: 'low',
      );
      await controller.refreshWorkspace();
      await tester.pumpAndSettle();

      expect(find.textContaining('Xin chào từ Aegis!'), findsOneWidget);
      expect(rebuildCounts[AssistantChatView] ?? 0, greaterThan(0));
      expect(
        rebuildCounts[MaterialApp] ?? 0,
        0,
        reason: 'MaterialApp must not rebuild on controller notifications',
      );
      expect(
        identical(
          materialAppBefore,
          tester.widget<MaterialApp>(find.byType(MaterialApp)),
        ),
        isTrue,
      );
      expect(
        rebuildCounts[HomeBentoView] ?? 0,
        0,
        reason: 'Hidden HomeBentoView must not rebuild while Assistant is active',
      );
      expect(
        rebuildCounts[PersonalWorkspaceView] ?? 0,
        0,
        reason:
            'Hidden PersonalWorkspaceView must not rebuild while Assistant is active',
      );
      expect(
        rebuildCounts[NotificationsApprovalsView] ?? 0,
        0,
        reason:
            'Hidden NotificationsApprovalsView must not rebuild while Assistant is active',
      );
      expect(
        rebuildCounts[ConnectionsExtensionsView] ?? 0,
        0,
        reason:
            'Hidden ConnectionsExtensionsView must not rebuild while Assistant is active',
      );

      // Returning to Workspace and Home rebuilds the newly active tab with fresh state
      // while retaining Home's selected area filter.
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();
      expect(rebuildCounts[PersonalWorkspaceView] ?? 0, greaterThan(0));
      expect(rebuildCounts[HomeBentoView] ?? 0, 0);

      await tester.tap(find.byKey(const Key('nav_tab_home')));
      await tester.pumpAndSettle();
      expect(rebuildCounts[HomeBentoView] ?? 0, greaterThan(0));
      expect(
        tester
            .widget<Switch>(
              find.byKey(const Key('connected_device_toggle_b1:device_00')),
            )
            .value,
        isTrue,
      );
      expect(
        find.byKey(const Key('connected_device_card_b1:device_01')),
        findsNothing,
      );
    },
  );
}
