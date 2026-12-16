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
    'on-device VoicePort supports vi-VN and en-US STT -> SSE chat -> automatic on-device TTS reply',
    (WidgetTester tester) async {
      final InMemoryVoiceAdapter voice = InMemoryVoiceAdapter();
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: FakeAssistantTransport(),
        voice: voice,
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();

      // Default locale is vi-VN; start listening via mic button
      await tester.tap(find.byKey(const Key('voice_mic_button')));
      await tester.pump();

      expect(voice.isListening, isTrue);
      expect(voice.activeListeningLocale, 'vi-VN');
      expect(find.byKey(const Key('voice_listening_banner')), findsOneWidget);

      // Partial transcript updates live
      voice.emitTranscript('Nhắc tôi ', isFinal: false);
      await tester.pump();
      expect(find.textContaining('Nhắc tôi '), findsWidgets);

      // Final transcript submits to SSE chat and triggers on-device TTS in vi-VN
      voice.emitTranscript('Nhắc tôi uống nước', isFinal: true);
      await tester.pumpAndSettle();

      expect(voice.isListening, isFalse);
      expect(find.text('Nhắc tôi uống nước'), findsWidgets);
      expect(find.text('Chào bạn: Nhắc tôi uống nước'), findsOneWidget);
      expect(voice.spokenUtterances, hasLength(1));
      expect(voice.spokenUtterances.single.localeId, 'vi-VN');
      expect(
        voice.spokenUtterances.single.text,
        'Chào bạn: Nhắc tôi uống nước',
      );

      // Switch locale to en-US and verify STT + TTS use en-US
      await tester.tap(find.byKey(const Key('voice_locale_toggle')));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('voice_mic_button')));
      await tester.pump();
      expect(voice.activeListeningLocale, 'en-US');

      voice.emitTranscript('Summarize today schedule', isFinal: true);
      await tester.pumpAndSettle();

      expect(voice.spokenUtterances, hasLength(2));
      expect(voice.spokenUtterances.last.localeId, 'en-US');
      expect(
        voice.spokenUtterances.last.text,
        'Chào bạn: Summarize today schedule',
      );
    },
  );

  testWidgets(
    'handles denied microphone permission safely without crashing or starting STT',
    (WidgetTester tester) async {
      final InMemoryVoiceAdapter voice = InMemoryVoiceAdapter(
        permissionStatus: VoicePermissionStatus.denied,
        requestResult: VoicePermissionStatus.denied,
      );
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: FakeAssistantTransport(),
        voice: voice,
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('voice_mic_button')));
      await tester.pumpAndSettle();

      expect(voice.isListening, isFalse);
      expect(find.byKey(const Key('voice_permission_banner')), findsOneWidget);
    },
  );

  testWidgets(
    'aegis://assist?mode=voice deep link opens directly into ready-to-listen voice mode on cold start and warm navigation',
    (WidgetTester tester) async {
      final InMemoryVoiceAdapter voice = InMemoryVoiceAdapter();
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: FakeAssistantTransport(),
        voice: voice,
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );

      // Cold start with initialLink = aegis://assist?mode=voice
      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          initialLink: 'aegis://assist?mode=voice',
        ),
      );
      await tester.pumpAndSettle();

      expect(controller.selectedTabIndex, CompanionController.tabAssistant);
      expect(voice.isListening, isTrue);
      expect(voice.activeListeningLocale, 'vi-VN');
      expect(find.byKey(const Key('voice_listening_banner')), findsOneWidget);

      // Stop listening and navigate away to Cá nhân & Thiết bị tab
      await tester.tap(find.byKey(const Key('voice_mic_button')));
      await tester.pumpAndSettle();
      expect(voice.isListening, isFalse);

      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('nav_tab_profile')));
      await tester.pumpAndSettle();
      expect(controller.selectedTabIndex, CompanionController.tabProfile);

      // Warm deep link arrival from Android ACTION_ASSIST / Quick Settings Tile or iOS App Intent / Action Button
      await controller.handleIncomingLink(
        'aegis://assist?mode=voice&locale=en-US',
      );
      await tester.pumpAndSettle();

      expect(controller.selectedTabIndex, CompanionController.tabAssistant);
      expect(voice.isListening, isTrue);
      expect(voice.activeListeningLocale, 'en-US');
      expect(find.byKey(const Key('voice_listening_banner')), findsOneWidget);
    },
  );
}
