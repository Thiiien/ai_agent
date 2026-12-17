import 'dart:async';

import 'package:aegis_companion/companion_core/models.dart';
import 'package:aegis_companion/companion_core/nearby_device_scanner.dart';

abstract class SecureVaultPort {
  Future<PairedCredentials?> readCredentials();
  Future<void> writeCredentials(PairedCredentials credentials);
  Future<void> clearCredentials();
}

abstract class PreferencesPort {
  Future<Set<String>> readFavoriteDeviceIds();
  Future<void> writeFavoriteDeviceIds(Set<String> deviceIds);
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
  Future<CompanionDeviceProfile> getDeviceProfile();
  Future<List<DeviceCapabilityDescriptor>> getSupportedCapabilities();
  Future<DeviceCapabilityDescriptor> setCapabilityEnabled(
    String capabilityId,
    bool enabled,
  );
  Future<DeviceCapabilityDescriptor> requestCapabilityPermission(
    String capabilityId,
  );
  Future<bool> setBackgroundNotificationCollectorEnabled(bool enabled);
  Future<Map<String, Object?>> executeAction(
    String action,
    Map<String, Object?> arguments,
  );
}

class QrScannerException implements Exception {
  const QrScannerException(this.message, {this.code});

  final String message;
  final String? code;

  @override
  String toString() => message;
}

abstract class QrScannerPort {
  Future<String?> scanQrCode();
}

abstract class NearbyDeviceScannerPort {
  Stream<NearbyScanEvent> scanNearby({
    Duration duration = NearbyDeviceClassifier.defaultScanDuration,
  });

  Future<void> stopScan();
}

abstract class LocationPort {
  Future<DeviceLocationResult> getCurrentLocation({
    bool requestPermission = false,
  });
}

abstract class CompanionRealtimeSession {
  Stream<Map<String, Object?>> get incomingFrames;
  Future<void> sendFrame(Map<String, Object?> frame);
  Future<void> close();
}

abstract class AssistantTransportPort {
  Future<void> verifyPairing(PairedCredentials credentials);
  Future<bool> checkHealth(String baseUrl);

  Future<void> registerCompanionDevice(
    PairedCredentials credentials, {
    required String deviceId,
    required String deviceName,
    required String platform,
    required List<String> capabilities,
  });

  Future<CompanionRealtimeSession> connectCompanionRealtime(
    PairedCredentials credentials, {
    required String deviceId,
  });

  Stream<ChatStreamEvent> streamChat({
    required PairedCredentials credentials,
    required String message,
    String? sessionId,
    String mode = 'auto',
    String? companionDeviceId,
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

  Future<List<ConnectedDevice>> listConnectedDevices(
    PairedCredentials credentials,
  );
  Future<ConnectedDevicesCatalogResult> listConnectedDevicesCatalog(
    PairedCredentials credentials,
  );
  Future<OnboardingOptionsResult> listOnboardingOptions(
    PairedCredentials credentials, {
    String? companionDeviceId,
  });
  Future<List<OnboardingCandidateMatch>> matchOnboardingCandidates(
    PairedCredentials credentials, {
    required List<Map<String, Object?>> candidates,
    String? companionDeviceId,
  });
  Future<OnboardingStep> startOnboardingFlow(
    PairedCredentials credentials, {
    required String bridgeId,
    required String handler,
    String? flowId,
    Map<String, Object?> discoveryData = const <String, Object?>{},
    String? companionDeviceId,
  });
  Future<OnboardingStep> submitOnboardingStep(
    PairedCredentials credentials, {
    required String bridgeId,
    required String flowId,
    Map<String, Object?> userInput = const <String, Object?>{},
    String? nextStepId,
    String? companionDeviceId,
  });
  Future<void> cancelOnboardingFlow(
    PairedCredentials credentials, {
    required String bridgeId,
    required String flowId,
    String? companionDeviceId,
  });
  Future<List<BridgeAlertEvent>> listDeviceAlerts(
    PairedCredentials credentials, {
    int limit = 50,
  });
  Future<ConnectedDeviceActionResult> executeConnectedDeviceAction(
    PairedCredentials credentials, {
    required String deviceId,
    required String action,
    Object? value,
    String? sessionId,
    String? companionDeviceId,
  });

  Future<DeviceScheduleListResult> listDeviceSchedules(
    PairedCredentials credentials, {
    required String deviceId,
    String? companionDeviceId,
  });

  Future<DeviceSchedule> createDeviceSchedule(
    PairedCredentials credentials, {
    required String deviceId,
    String label = '',
    bool enabled = true,
    required String time,
    required String repeatMode,
    List<String> weekdays = const <String>[],
    required String action,
    Object? value,
    String? companionDeviceId,
  });

  Future<DeviceSchedule> updateDeviceSchedule(
    PairedCredentials credentials, {
    required String deviceId,
    required String scheduleId,
    String? label,
    bool? enabled,
    String? time,
    String? repeatMode,
    List<String>? weekdays,
    String? action,
    Object? value,
    String? companionDeviceId,
  });

  Future<void> deleteDeviceSchedule(
    PairedCredentials credentials, {
    required String deviceId,
    required String scheduleId,
    String? companionDeviceId,
  });

  Future<List<ApprovalRequestInfo>> listPendingApprovals(
    PairedCredentials credentials,
  );
  Future<ApprovalDecisionResult> decideApproval(
    PairedCredentials credentials, {
    required String approvalId,
    required String decision,
    String reason = '',
    String? companionDeviceId,
  });

  Future<WeatherSnapshot?> getCurrentWeather(
    PairedCredentials credentials, {
    required double latitude,
    required double longitude,
    String? locationName,
  });

  void close();
}
