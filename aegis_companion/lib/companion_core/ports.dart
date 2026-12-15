import 'dart:async';

import 'package:aegis_companion/companion_core/models.dart';

abstract class SecureVaultPort {
  Future<PairedCredentials?> readCredentials();
  Future<void> writeCredentials(PairedCredentials credentials);
  Future<void> clearCredentials();
}

abstract class BiometricPort {
  Future<bool> isAvailable();
  Future<bool> authenticate({required String reason});
}

abstract class VoicePort {
  static const String localeViVn = 'vi-VN';
  static const String localeEnUs = 'en-US';
  static const List<String> supportedLocales = <String>[
    localeViVn,
    localeEnUs,
  ];

  Future<VoicePermissionStatus> checkMicrophonePermission();
  Future<VoicePermissionStatus> requestMicrophonePermission();
  Stream<VoiceTranscriptUpdate> startListening({required String localeId});
  Future<void> stopListening();
  Future<void> speak({required String text, required String localeId});
  Future<void> stopSpeaking();
}

abstract class DeviceCapabilityPort {
  Future<List<DeviceCapabilityDescriptor>> getSupportedCapabilities();
  Future<DeviceCapabilityDescriptor> setCapabilityEnabled(
    String capabilityId,
    bool enabled,
  );
}

abstract class QrScannerPort {
  Future<String?> scanQrCode();
}

abstract class AssistantTransportPort {
  Future<void> verifyPairing(PairedCredentials credentials);
  Future<bool> checkHealth(String baseUrl);

  Stream<ChatStreamEvent> streamChat({
    required PairedCredentials credentials,
    required String message,
    String? sessionId,
    String mode = 'auto',
  });

  Future<List<SessionSummary>> listSessions(PairedCredentials credentials);
  Future<SessionDetail> getSession(
    PairedCredentials credentials,
    String sessionId,
  );
  Future<void> deleteSession(PairedCredentials credentials, String sessionId);

  Future<List<TaskItem>> listTasks(PairedCredentials credentials);
  Future<TaskItem> createTask(
    PairedCredentials credentials, {
    required String title,
    String dueDate = '',
  });
  Future<TaskItem> updateTaskStatus(
    PairedCredentials credentials, {
    required int taskId,
    required String status,
  });
  Future<void> deleteTask(PairedCredentials credentials, int taskId);
}
