import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/platform_adapters/method_channel_adapters.dart';
import 'package:flutter/material.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  final CompanionController controller = CompanionController(
    vault: MethodChannelSecureVault(),
    transport: HttpAssistantTransport(),
    voice: MethodChannelVoiceAdapter(),
    biometric: MethodChannelBiometricAdapter(),
    capabilities: MethodChannelDeviceCapabilityAdapter(),
    qrScanner: MethodChannelQrScanner(),
  );

  final MethodChannelDeepLinkBridge deepLinkBridge =
      MethodChannelDeepLinkBridge(onLink: controller.handleIncomingLink);
  final String? nativeInitialLink = await deepLinkBridge.consumeInitialLink();
  final String defaultRoute =
      WidgetsBinding.instance.platformDispatcher.defaultRouteName;
  final String? initialLink =
      (nativeInitialLink != null && nativeInitialLink.trim().isNotEmpty)
      ? nativeInitialLink
      : (defaultRoute != '/' ? defaultRoute : null);

  runApp(
    AegisCompanionApp(
      controller: controller,
      initialLink: initialLink,
    ),
  );
}
