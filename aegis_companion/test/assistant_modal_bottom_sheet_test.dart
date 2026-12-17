import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/companion_ui/home_bento_view.dart';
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

  CompanionController createController({
    FakeAssistantTransport? transport,
    InMemoryVoiceAdapter? voice,
  }) {
    return CompanionController(
      vault: InMemorySecureVault(initialCredentials: aliceCreds()),
      transport: transport ?? FakeAssistantTransport(),
      voice: voice ?? InMemoryVoiceAdapter(),
      biometric: InMemoryBiometricAdapter(),
      capabilities: InMemoryDeviceCapabilityAdapter(),
      qrScanner: InMemoryQrScanner(),
    );
  }

  test(
    'CompanionController.activeMainTabIndex retains the underlying main tab while Assistant is open across all entry flows',
    () async {
      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.sessions.add(
        const SessionDetail(
          summary: SessionSummary(
            sessionId: 'sess_modal_1',
            title: 'Kế hoạch hôm nay',
            summary: 'Tóm tắt kế hoạch hôm nay',
            createdAt: '2026-12-16T08:00:00Z',
            updatedAt: '2026-12-16T09:00:00Z',
            turnCount: 1,
          ),
          messages: <ChatMessage>[
            ChatMessage(
              id: 'm1',
              role: 'assistant',
              text: 'Chào bạn, tôi sẵn sàng hỗ trợ.',
            ),
          ],
        ),
      );
      final CompanionController controller = createController(
        transport: transport,
      );
      addTearDown(controller.dispose);
      await controller.initialize();

      expect(controller.activeMainTabIndex, CompanionController.tabHome);
      expect(controller.isAssistantOpen, isFalse);

      // Switch to Alerts and open Assistant
      controller.selectTab(CompanionController.tabAlerts);
      controller.openAssistant();
      expect(controller.isAssistantOpen, isTrue);
      expect(controller.selectedTabIndex, CompanionController.tabAssistant);
      expect(controller.activeMainTabIndex, CompanionController.tabAlerts);

      controller.closeAssistant();
      expect(controller.isAssistantOpen, isFalse);
      expect(controller.selectedTabIndex, CompanionController.tabAlerts);
      expect(controller.activeMainTabIndex, CompanionController.tabAlerts);

      // Switch to Workspace and open a Session -> activeMainTabIndex stays Workspace
      controller.selectTab(CompanionController.tabWorkspace);
      await controller.openSession('sess_modal_1');
      expect(controller.isAssistantOpen, isTrue);
      expect(controller.activeMainTabIndex, CompanionController.tabWorkspace);

      controller.closeAssistant();
      expect(controller.selectedTabIndex, CompanionController.tabWorkspace);

      // Switch to Profile and receive Quick Assist deep link -> activeMainTabIndex stays Profile
      controller.selectTab(CompanionController.tabProfile);
      await controller.handleIncomingLink('aegis://assist?mode=voice');
      expect(controller.isAssistantOpen, isTrue);
      expect(controller.activeMainTabIndex, CompanionController.tabProfile);

      await controller.stopVoiceListening();
      controller.closeAssistant();
      expect(controller.selectedTabIndex, CompanionController.tabProfile);
    },
  );

  testWidgets(
    'opens Assistant as a rounded 85-90% modal Bottom Sheet over dimmed scrim, preserves underlying tab & scroll state, hides bubble and restores exact dropped coordinates on close',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      for (int i = 0; i < 12; i++) {
        transport.connectedDevices.add(
          ConnectedDevice(
            bridgeId: 'b1',
            deviceId: 'b1:dev_$i',
            externalId: 'light.dev_$i',
            name: 'Thiết bị $i',
            area: i.isEven ? 'Phòng khách' : 'Phòng ngủ',
            controlType: 'toggle',
            state: 'off',
            attributes: const <String, Object?>{'value': false, 'domain': 'light'},
            riskTier: 'low',
          ),
        );
      }

      final CompanionController controller = createController(
        transport: transport,
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          clock: () => DateTime(2026, 12, 16, 9, 0),
        ),
      );
      await tester.pumpAndSettle();

      // Drag floating bubble to a custom dropped position
      final Finder bubbleFinder = find.byKey(const Key('nav_assistant_fab'));
      await tester.drag(bubbleFinder, const Offset(-120, -240));
      await tester.pumpAndSettle();
      final Offset droppedTopLeft = tester.getTopLeft(bubbleFinder);

      // Scroll Home tab down so we can verify scroll offset survives modal open/close
      final Finder homeScrollable = find
          .descendant(
            of: find.byType(HomeBentoView),
            matching: find.byType(Scrollable),
          )
          .first;
      final ScrollableState homeScrollState = tester.state<ScrollableState>(
        homeScrollable,
      );
      homeScrollState.position.jumpTo(180);
      await tester.pumpAndSettle();
      final double savedScrollOffset = homeScrollState.position.pixels;
      expect(savedScrollOffset, greaterThan(100));

      // Tap floating bubble -> modal Bottom Sheet opens over dimmed scrim
      await tester.tap(bubbleFinder);
      await tester.pumpAndSettle();

      expect(controller.isAssistantOpen, isTrue);
      expect(bubbleFinder, findsNothing);

      final Finder sheetFinder = find.byKey(const Key('assistant_modal_sheet'));
      final Finder scrimFinder = find.byKey(const Key('assistant_sheet_scrim'));
      expect(sheetFinder, findsOneWidget);
      expect(scrimFinder, findsOneWidget);
      expect(find.byKey(const Key('assistant_sheet_header')), findsOneWidget);
      expect(find.byKey(const Key('assistant_sheet_drag_handle')), findsOneWidget);
      expect(find.byKey(const Key('assistant_back_button')), findsOneWidget);
      expect(find.byKey(const Key('chat_input_field')), findsOneWidget);

      // Verify sheet geometry: 85-90% of viewport height, bottom-anchored, rounded top corners
      final Rect sheetRect = tester.getRect(sheetFinder);
      final double heightFraction = sheetRect.height / 844.0;
      expect(heightFraction, greaterThanOrEqualTo(0.85));
      expect(heightFraction, lessThanOrEqualTo(0.90));
      expect(sheetRect.bottom, closeTo(844.0, 0.5));

      final Material sheetMaterial = tester.widget<Material>(
        find
            .descendant(of: sheetFinder, matching: find.byType(Material))
            .first,
      );
      final RoundedRectangleBorder shape =
          sheetMaterial.shape! as RoundedRectangleBorder;
      final BorderRadius resolvedRadius = shape.borderRadius.resolve(
        TextDirection.ltr,
      );
      expect(resolvedRadius.topLeft.x, greaterThanOrEqualTo(18));
      expect(resolvedRadius.topRight.x, greaterThanOrEqualTo(18));

      // Underlying Home tab and BottomAppBar remain mounted behind the dimmed scrim
      expect(find.byType(HomeBentoView), findsOneWidget);
      expect(find.byType(BottomAppBar), findsOneWidget);

      // Dismiss via header close button -> sheet closes, bubble & Home scroll restored
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();

      expect(controller.isAssistantOpen, isFalse);
      expect(sheetFinder, findsNothing);
      expect(scrimFinder, findsNothing);
      expect(bubbleFinder, findsOneWidget);
      expect(tester.getTopLeft(bubbleFinder), droppedTopLeft);
      expect(homeScrollState.position.pixels, closeTo(savedScrollOffset, 0.5));
    },
  );

  testWidgets(
    'dismisses Assistant modal Bottom Sheet via close button, outside scrim tap, downward header drag (snapping back when below threshold), and system Back button',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final CompanionController controller = createController();
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Switch to Workspace tab and move bubble to a distinct position
      await tester.tap(find.byKey(const Key('nav_tab_workspace')));
      await tester.pumpAndSettle();
      expect(controller.selectedTabIndex, CompanionController.tabWorkspace);

      final Finder bubbleFinder = find.byKey(const Key('nav_assistant_fab'));
      await tester.drag(bubbleFinder, const Offset(-90, -180));
      await tester.pumpAndSettle();
      final Offset droppedTopLeft = tester.getTopLeft(bubbleFinder);

      // 1. Dismiss via header close button
      await tester.tap(bubbleFinder);
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);
      expect(controller.selectedTabIndex, CompanionController.tabWorkspace);
      expect(tester.getTopLeft(bubbleFinder), droppedTopLeft);

      // 2. Dismiss via tapping outside on the dimmed scrim
      await tester.tap(bubbleFinder);
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      await tester.tap(find.byKey(const Key('assistant_sheet_scrim')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);
      expect(controller.selectedTabIndex, CompanionController.tabWorkspace);
      expect(find.byKey(const Key('assistant_modal_sheet')), findsNothing);
      expect(tester.getTopLeft(bubbleFinder), droppedTopLeft);

      // 3a. Small downward drag below threshold snaps back open
      await tester.tap(bubbleFinder);
      await tester.pumpAndSettle();
      final Rect openRect = tester.getRect(
        find.byKey(const Key('assistant_modal_sheet')),
      );
      await tester.drag(
        find.byKey(const Key('assistant_sheet_header')),
        const Offset(0, 40),
      );
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(
        tester.getRect(find.byKey(const Key('assistant_modal_sheet'))).top,
        closeTo(openRect.top, 1.0),
      );

      // 3b. Downward drag past threshold dismisses the modal sheet
      await tester.drag(
        find.byKey(const Key('assistant_sheet_header')),
        const Offset(0, 240),
      );
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);
      expect(controller.selectedTabIndex, CompanionController.tabWorkspace);
      expect(find.byKey(const Key('assistant_modal_sheet')), findsNothing);
      expect(tester.getTopLeft(bubbleFinder), droppedTopLeft);

      // 4. Dismiss via Android system Back button (PopScope)
      await tester.tap(bubbleFinder);
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);
      expect(controller.selectedTabIndex, CompanionController.tabWorkspace);
      expect(find.byKey(const Key('assistant_modal_sheet')), findsNothing);
      expect(tester.getTopLeft(bubbleFinder), droppedTopLeft);
    },
  );

  testWidgets(
    'opens modal Bottom Sheet cleanly from Home Briefing shortcut, stationary long-press Quick Assist, saved Session in Workspace, and Quick Assist deep link',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.sessions.add(
        const SessionDetail(
          summary: SessionSummary(
            sessionId: 'sess_entry_1',
            title: 'Lịch trình cuối tuần',
            summary: 'Trao đổi kế hoạch cuối tuần',
            createdAt: '2026-12-16T08:00:00Z',
            updatedAt: '2026-12-16T09:00:00Z',
            turnCount: 1,
          ),
          messages: <ChatMessage>[
            ChatMessage(
              id: 'm_entry_1',
              role: 'assistant',
              text: 'Lịch cuối tuần của bạn đang trống vào sáng thứ Bảy.',
            ),
          ],
        ),
      );
      final InMemoryVoiceAdapter voice = InMemoryVoiceAdapter();
      final CompanionController controller = createController(
        transport: transport,
        voice: voice,
      );
      addTearDown(controller.dispose);

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          clock: () => DateTime(2026, 12, 16, 9, 0),
        ),
      );
      await tester.pumpAndSettle();

      // 1. Home Briefing shortcut ('Hỏi Trợ lý') opens modal Bottom Sheet over Home
      await tester.tap(find.text('Hỏi Trợ lý'));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(find.byKey(const Key('assistant_modal_sheet')), findsOneWidget);
      expect(find.byType(HomeBentoView), findsOneWidget);
      await tester.tap(find.byKey(const Key('assistant_sheet_scrim')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);

      // 2. Stationary long-press on floating bubble -> Quick Assist voice inside modal sheet
      await tester.longPress(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(voice.isListening, isTrue);
      expect(find.byKey(const Key('assistant_modal_sheet')), findsOneWidget);
      expect(find.byKey(const Key('voice_listening_banner')), findsOneWidget);
      await controller.stopVoiceListening();
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);

      // 3. Open saved Session from Workspace -> modal Bottom Sheet over Workspace with history
      await tester.tap(find.byKey(const Key('nav_tab_workspace')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Lịch trình cuối tuần'));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(find.byKey(const Key('assistant_modal_sheet')), findsOneWidget);
      expect(
        find.text('Lịch cuối tuần của bạn đang trống vào sáng thứ Bảy.'),
        findsOneWidget,
      );
      await tester.tap(find.byKey(const Key('assistant_sheet_scrim')));
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);
      expect(controller.selectedTabIndex, CompanionController.tabWorkspace);

      // 4. Quick Assist deep link -> opens modal Bottom Sheet in voice mode over Profile tab
      await tester.tap(find.byKey(const Key('nav_tab_profile')));
      await tester.pumpAndSettle();
      await controller.handleIncomingLink(
        'aegis://assist?mode=voice&locale=en-US',
      );
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(voice.isListening, isTrue);
      expect(voice.activeListeningLocale, 'en-US');
      expect(find.byKey(const Key('assistant_modal_sheet')), findsOneWidget);
      await controller.stopVoiceListening();
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);
      expect(controller.selectedTabIndex, CompanionController.tabProfile);
    },
  );

  testWidgets(
    'adjusts composer above soft keyboard viewInsets without overflow and honors reduced motion',
    (WidgetTester tester) async {
      tester.view.devicePixelRatio = 1.0;
      tester.view.physicalSize = const Size(390, 844);
      tester.view.padding = const FakeViewPadding(top: 24, bottom: 20);
      tester.view.viewPadding = const FakeViewPadding(top: 24, bottom: 20);
      tester.view.viewInsets = FakeViewPadding.zero;
      addTearDown(() {
        tester.view.resetPhysicalSize();
        tester.view.resetDevicePixelRatio();
        tester.view.resetPadding();
        tester.view.resetViewPadding();
        tester.view.resetViewInsets();
        tester.platformDispatcher.clearAccessibilityFeaturesTestValue();
      });

      final CompanionController controller = createController();
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('assistant_modal_sheet')), findsOneWidget);

      // Simulate 320px on-screen keyboard opening
      tester.view.viewInsets = const FakeViewPadding(bottom: 320);
      tester.view.padding = const FakeViewPadding(top: 24, bottom: 0);
      await tester.pumpAndSettle();

      expect(tester.takeException(), isNull);
      final Rect inputRect = tester.getRect(
        find.byKey(const Key('chat_input_field')),
      );
      final Rect sendRect = tester.getRect(
        find.byKey(const Key('chat_send_button')),
      );
      // Both input field and send button must sit cleanly above the 320px keyboard (y <= 524)
      expect(inputRect.bottom, lessThanOrEqualTo(844.0 - 320.0));
      expect(sendRect.bottom, lessThanOrEqualTo(844.0 - 320.0));

      // Verify composer remains interactive while keyboard is open
      await tester.enterText(
        find.byKey(const Key('chat_input_field')),
        'Xin chào từ bàn phím ảo',
      );
      await tester.tap(find.byKey(const Key('chat_send_button')));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(find.text('Chào bạn: Xin chào từ bàn phím ảo'), findsOneWidget);

      // Also verify compact viewport (390x600) with 300px keyboard has zero overflow
      tester.view.physicalSize = const Size(390, 600);
      tester.view.viewInsets = const FakeViewPadding(bottom: 300);
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(
        tester.getRect(find.byKey(const Key('chat_send_button'))).bottom,
        lessThanOrEqualTo(600.0 - 300.0),
      );

      // Verify reduced motion opens and closes immediately on a single pump
      tester.view.physicalSize = const Size(390, 844);
      tester.view.viewInsets = FakeViewPadding.zero;
      tester.platformDispatcher.accessibilityFeaturesTestValue =
          const FakeAccessibilityFeatures(disableAnimations: true);
      await tester.pump();

      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pump();
      expect(controller.isAssistantOpen, isFalse);
      expect(find.byKey(const Key('assistant_modal_sheet')), findsNothing);

      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pump();
      expect(controller.isAssistantOpen, isTrue);
      expect(find.byKey(const Key('assistant_modal_sheet')), findsOneWidget);
    },
  );

  testWidgets(
    'dragging sheet header mid-close animation does not deadlock modal sheet and keeps reopen interactive',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final CompanionController controller = createController();
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      final Finder bubbleFinder = find.byKey(const Key('nav_assistant_fab'));
      final Finder sheetFinder = find.byKey(const Key('assistant_modal_sheet'));
      final Finder headerFinder = find.byKey(
        const Key('assistant_sheet_header'),
      );

      await tester.tap(bubbleFinder);
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(sheetFinder, findsOneWidget);

      // Start closing and drag the header halfway through the 220ms close animation
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pump(const Duration(milliseconds: 80));
      expect(controller.isAssistantOpen, isFalse);
      expect(sheetFinder, findsOneWidget);

      final TestGesture midCloseDrag = await tester.startGesture(
        tester.getCenter(headerFinder),
      );
      await midCloseDrag.moveBy(const Offset(0, -60));
      await tester.pump(const Duration(milliseconds: 20));
      await midCloseDrag.up();

      // Close animation must complete cleanly without deadlocking the overlay
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isFalse);
      expect(sheetFinder, findsNothing);
      expect(bubbleFinder, findsOneWidget);

      // Reopening must remain fully interactive
      await tester.tap(bubbleFinder);
      await tester.pumpAndSettle();
      expect(controller.isAssistantOpen, isTrue);
      expect(sheetFinder, findsOneWidget);
      await tester.enterText(
        find.byKey(const Key('chat_input_field')),
        'Kiểm tra mở lại',
      );
      await tester.tap(find.byKey(const Key('chat_send_button')));
      await tester.pumpAndSettle();
      expect(find.text('Chào bạn: Kiểm tra mở lại'), findsOneWidget);
    },
  );

  testWidgets(
    'keeps floating bubble hidden during the 220ms close animation and restores exact dropped coordinates after close completes',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final CompanionController controller = createController();
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      final Finder bubbleFinder = find.byKey(const Key('nav_assistant_fab'));
      final Finder sheetFinder = find.byKey(const Key('assistant_modal_sheet'));

      await tester.drag(bubbleFinder, const Offset(-110, -210));
      await tester.pumpAndSettle();
      final Offset droppedTopLeft = tester.getTopLeft(bubbleFinder);

      await tester.tap(bubbleFinder);
      await tester.pumpAndSettle();
      expect(sheetFinder, findsOneWidget);
      expect(bubbleFinder, findsNothing);

      // Dismiss and check mid-animation (~100ms into 220ms close)
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pump(const Duration(milliseconds: 100));
      expect(controller.isAssistantOpen, isFalse);
      expect(sheetFinder, findsOneWidget);
      expect(bubbleFinder, findsNothing);

      // Once close animation finishes, bubble reappears at exact dropped coordinates
      await tester.pumpAndSettle();
      expect(sheetFinder, findsNothing);
      expect(bubbleFinder, findsOneWidget);
      expect(tester.getTopLeft(bubbleFinder), droppedTopLeft);
    },
  );

  testWidgets(
    'handles landscape short viewport with soft keyboard without RenderFlex overflow while keeping composer usable',
    (WidgetTester tester) async {
      tester.view.devicePixelRatio = 1.0;
      tester.view.physicalSize = const Size(844, 390);
      tester.view.padding = const FakeViewPadding(top: 24, bottom: 0);
      tester.view.viewPadding = const FakeViewPadding(top: 24, bottom: 0);
      tester.view.viewInsets = FakeViewPadding.zero;
      addTearDown(() {
        tester.view.resetPhysicalSize();
        tester.view.resetDevicePixelRatio();
        tester.view.resetPadding();
        tester.view.resetViewPadding();
        tester.view.resetViewInsets();
      });

      final CompanionController controller = createController();
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('assistant_modal_sheet')), findsOneWidget);

      // Open 240px keyboard on 390px-tall landscape viewport
      tester.view.viewInsets = const FakeViewPadding(bottom: 240);
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);

      final Rect inputRect = tester.getRect(
        find.byKey(const Key('chat_input_field')),
      );
      final Rect sendRect = tester.getRect(
        find.byKey(const Key('chat_send_button')),
      );
      expect(inputRect.bottom, lessThanOrEqualTo(390.0 - 240.0));
      expect(sendRect.bottom, lessThanOrEqualTo(390.0 - 240.0));

      await tester.enterText(
        find.byKey(const Key('chat_input_field')),
        'Tin nhắn ngang',
      );
      await tester.tap(find.byKey(const Key('chat_send_button')));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(
        controller.messages.any((ChatMessage m) => m.text == 'Tin nhắn ngang'),
        isTrue,
      );
    },
  );
}
