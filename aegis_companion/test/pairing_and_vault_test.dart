import 'dart:convert';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

void main() {
  testWidgets(
    'pairs via camera QR aegis.pair.v1 JSON, stores credentials in SecureVaultPort, renders 4-tab + center Assistant FAB shell, and unpairs cleanly',
    (WidgetTester tester) async {
      final InMemorySecureVault vault = InMemorySecureVault();
      final String qrJson = jsonEncode(<String, String>{
        'type': 'aegis.pair.v1',
        'base_url': 'http://192.168.1.10:8001/',
        'user_id': 'alice',
        'token': 'ag_alice_token_01',
      });
      final InMemoryQrScanner qrScanner = InMemoryQrScanner(nextCode: qrJson);
      final FakeAssistantTransport transport = FakeAssistantTransport(
        validTokensByUser: <String, String>{'alice': 'ag_alice_token_01'},
      );
      final CompanionController controller = CompanionController(
        vault: vault,
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: qrScanner,
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Starts on Pairing screen
      expect(find.byKey(const Key('pairing_scan_qr_button')), findsOneWidget);

      await tester.tap(find.byKey(const Key('pairing_scan_qr_button')));
      await tester.pumpAndSettle();

      // Stored normalized credentials in SecureVaultPort
      final PairedCredentials? stored = await vault.readCredentials();
      expect(stored, isNotNull);
      expect(stored!.baseUrl, 'http://192.168.1.10:8001');
      expect(stored.userId, 'alice');
      expect(stored.token, 'ag_alice_token_01');

      // Renders 4-tab + center Assistant FAB shell with zero Smart Home tab
      expect(find.byKey(const Key('nav_tab_home')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_workspace')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_alerts')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_profile')), findsOneWidget);
      expect(find.byKey(const Key('nav_assistant_fab')), findsOneWidget);
      expect(find.text('Nhà thông minh'), findsNothing);
      expect(find.text('Smart Home'), findsNothing);

      // Navigate to Cá nhân & Thiết bị and unpair
      await tester.tap(find.byKey(const Key('nav_tab_profile')));
      await tester.pumpAndSettle();

      expect(find.textContaining('http://192.168.1.10:8001'), findsOneWidget);
      expect(find.textContaining('alice'), findsWidgets);

      await tester.tap(find.byKey(const Key('unpair_button')));
      await tester.pumpAndSettle();

      expect(await vault.readCredentials(), isNull);
      expect(find.byKey(const Key('pairing_scan_qr_button')), findsOneWidget);
    },
  );

  testWidgets(
    'manual fallback rejects invalid token without saving to vault, accepts aegis://pair URI, and restores session from vault on restart',
    (WidgetTester tester) async {
      final InMemorySecureVault vault = InMemorySecureVault();
      final FakeAssistantTransport transport = FakeAssistantTransport(
        validTokensByUser: <String, String>{'bob': 'ag_bob_valid_99'},
      );
      final CompanionController controller1 = CompanionController(
        vault: vault,
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller1));
      await tester.pumpAndSettle();

      // Switch to manual fallback input and submit invalid token
      await tester.enterText(
        find.byKey(const Key('manual_qr_or_uri_field')),
        'aegis://pair?base_url=http%3A%2F%2F10.0.0.5%3A8001&user_id=bob&token=wrong_token',
      );
      await tester.tap(find.byKey(const Key('manual_pair_submit_button')));
      await tester.pumpAndSettle();

      expect(await vault.readCredentials(), isNull);
      expect(find.byKey(const Key('pairing_error_banner')), findsOneWidget);

      // Submit valid aegis://pair URI
      await tester.enterText(
        find.byKey(const Key('manual_qr_or_uri_field')),
        'aegis://pair?base_url=http%3A%2F%2F10.0.0.5%3A8001&user_id=bob&token=ag_bob_valid_99',
      );
      await tester.tap(find.byKey(const Key('manual_pair_submit_button')));
      await tester.pumpAndSettle();

      final PairedCredentials? saved = await vault.readCredentials();
      expect(saved, isNotNull);
      expect(saved!.baseUrl, 'http://10.0.0.5:8001');
      expect(saved.userId, 'bob');

      // Simulate app restart with same SecureVaultPort
      final CompanionController controller2 = CompanionController(
        vault: vault,
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      await tester.pumpWidget(
        AegisCompanionApp(key: UniqueKey(), controller: controller2),
      );
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('pairing_scan_qr_button')), findsNothing);
      expect(find.byKey(const Key('home_briefing_card')), findsOneWidget);
      expect(find.byKey(const Key('nav_tab_workspace')), findsOneWidget);
    },
  );

  testWidgets(
    'aegis://pair deep link pre-fills pendingPairingDraft and requires explicit user confirmation instead of silent auto-pairing',
    (WidgetTester tester) async {
      final InMemorySecureVault vault = InMemorySecureVault();
      final FakeAssistantTransport transport = FakeAssistantTransport(
        validTokensByUser: <String, String>{'alice': 'ag_alice_draft_01'},
      );
      final CompanionController controller = CompanionController(
        vault: vault,
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );

      await tester.pumpWidget(
        AegisCompanionApp(
          controller: controller,
          initialLink:
              'aegis://pair?base_url=http%3A%2F%2F192.168.1.99%3A8001&user_id=alice&token=ag_alice_draft_01',
        ),
      );
      await tester.pumpAndSettle();

      // Must NOT silently bind to untrusted server without user action!
      expect(controller.isPaired, isFalse);
      expect(await vault.readCredentials(), isNull);
      expect(controller.pendingPairingDraft, isNotNull);
      expect(
        controller.pendingPairingDraft!.baseUrl,
        'http://192.168.1.99:8001',
      );
      expect(controller.pendingPairingDraft!.userId, 'alice');
      expect(
        find.byKey(const Key('pending_pairing_draft_banner')),
        findsOneWidget,
      );
      expect(find.textContaining('http://192.168.1.99:8001'), findsWidgets);

      // Explicit user tap on confirmation button completes pairing
      await tester.tap(find.byKey(const Key('confirm_pairing_draft_button')));
      await tester.pumpAndSettle();

      expect(controller.isPaired, isTrue);
      expect(controller.pendingPairingDraft, isNull);
      final PairedCredentials? saved = await vault.readCredentials();
      expect(saved, isNotNull);
      expect(saved!.baseUrl, 'http://192.168.1.99:8001');
      expect(saved.userId, 'alice');
    },
  );

  testWidgets(
    'scanAndPair surfaces friendly Vietnamese QrScannerException message without raw PlatformException and leaves zero error banner on cancel',
    (WidgetTester tester) async {
      const String deniedMsg =
          'Chưa cấp quyền Camera — vui lòng cấp quyền để quét hoặc dán mã QR thủ công.';
      final _ControllableQrScanner qrScanner = _ControllableQrScanner();
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(),
        transport: FakeAssistantTransport(),
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: qrScanner,
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // 1. User cancels camera scanner (returns null) -> zero error banner
      qrScanner.nextResult = null;
      qrScanner.nextError = null;
      await tester.tap(find.byKey(const Key('pairing_scan_qr_button')));
      await tester.pumpAndSettle();

      expect(controller.isPaired, isFalse);
      expect(controller.pairingError, isNull);
      expect(find.byKey(const Key('pairing_error_banner')), findsNothing);

      // 2. Camera permission denied -> clean Vietnamese message, no double prefix, no raw PlatformException
      qrScanner.nextError = const QrScannerException(
        deniedMsg,
        code: 'CAMERA_PERMISSION_DENIED',
      );
      await tester.tap(find.byKey(const Key('pairing_scan_qr_button')));
      await tester.pumpAndSettle();

      expect(controller.isPaired, isFalse);
      expect(controller.pairingError, equals(deniedMsg));
      expect(controller.pairingError, isNot(contains('PlatformException')));
      expect(controller.pairingError, isNot(startsWith('Không thể quét Mã QR:')));
      expect(find.byKey(const Key('pairing_error_banner')), findsOneWidget);
      expect(find.text(deniedMsg), findsOneWidget);

      // 3. Re-opening and canceling clears the previous error banner
      qrScanner.nextError = null;
      qrScanner.nextResult = null;
      await tester.tap(find.byKey(const Key('pairing_scan_qr_button')));
      await tester.pumpAndSettle();

      expect(controller.pairingError, isNull);
      expect(find.byKey(const Key('pairing_error_banner')), findsNothing);
    },
  );
}

class _ControllableQrScanner implements QrScannerPort {
  String? nextResult;
  Object? nextError;

  @override
  Future<String?> scanQrCode() async {
    if (nextError != null) {
      throw nextError!;
    }
    return nextResult;
  }
}
