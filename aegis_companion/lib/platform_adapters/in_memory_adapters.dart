import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';

class InMemorySecureVault implements SecureVaultPort {
  InMemorySecureVault({PairedCredentials? initialCredentials})
    : _stored = initialCredentials;

  PairedCredentials? _stored;

  @override
  Future<PairedCredentials?> readCredentials() async => _stored;

  @override
  Future<void> writeCredentials(PairedCredentials credentials) async {
    _stored = credentials;
  }

  @override
  Future<void> clearCredentials() async {
    _stored = null;
  }
}

class InMemoryBiometricAdapter implements BiometricPort {
  InMemoryBiometricAdapter({
    this.available = true,
    this.nextResult = true,
  });

  bool available;
  bool nextResult;
  int authenticateCalls = 0;

  @override
  Future<bool> isAvailable() async => available;

  @override
  Future<bool> authenticate({required String reason}) async {
    authenticateCalls += 1;
    return available && nextResult;
  }
}

class InMemoryVoiceAdapter implements VoicePort {
  InMemoryVoiceAdapter({
    this.permissionStatus = VoicePermissionStatus.granted,
    this.requestResult = VoicePermissionStatus.granted,
  });

  VoicePermissionStatus permissionStatus;
  VoicePermissionStatus requestResult;

  bool isListening = false;
  String? activeListeningLocale;
  final List<({String text, String localeId})> spokenUtterances =
      <({String text, String localeId})>[];

  StreamController<VoiceTranscriptUpdate>? _transcriptController;

  void emitTranscript(String text, {required bool isFinal}) {
    _transcriptController?.add(
      VoiceTranscriptUpdate(text: text, isFinal: isFinal),
    );
  }

  @override
  Future<VoicePermissionStatus> checkMicrophonePermission() async =>
      permissionStatus;

  @override
  Future<VoicePermissionStatus> requestMicrophonePermission() async {
    permissionStatus = requestResult;
    return permissionStatus;
  }

  @override
  Stream<VoiceTranscriptUpdate> startListening({required String localeId}) {
    unawaited(_transcriptController?.close());
    _transcriptController = StreamController<VoiceTranscriptUpdate>.broadcast();
    isListening = true;
    activeListeningLocale = localeId;
    return _transcriptController!.stream;
  }

  @override
  Future<void> stopListening() async {
    isListening = false;
    final StreamController<VoiceTranscriptUpdate>? ctrl = _transcriptController;
    _transcriptController = null;
    await ctrl?.close();
  }

  @override
  Future<void> speak({required String text, required String localeId}) async {
    spokenUtterances.add((text: text, localeId: localeId));
  }

  @override
  Future<void> stopSpeaking() async {}
}

typedef InMemoryActionHandler =
    Future<Map<String, Object?>> Function(
      String action,
      Map<String, Object?> arguments,
    );

class InMemoryDeviceCapabilityAdapter implements DeviceCapabilityPort {
  InMemoryDeviceCapabilityAdapter({
    CompanionDeviceProfile? deviceProfile,
    List<DeviceCapabilityDescriptor>? initialCapabilities,
    this.permissionRequestGrantResult = true,
    this.actionHandler,
  }) : _deviceProfile =
           deviceProfile ??
           const CompanionDeviceProfile(
             deviceId: 'in-memory-companion-01',
             deviceName: 'In-Memory Companion',
             platform: 'android',
             supportsBackgroundNotificationCollector: true,
             backgroundNotificationCollectorEnabled: false,
           ),
       _capabilities = List<DeviceCapabilityDescriptor>.from(
         initialCapabilities ?? const <DeviceCapabilityDescriptor>[],
       );

  CompanionDeviceProfile _deviceProfile;
  final List<DeviceCapabilityDescriptor> _capabilities;
  bool permissionRequestGrantResult;
  InMemoryActionHandler? actionHandler;
  final List<({String action, Map<String, Object?> arguments})>
  executedActions = <({String action, Map<String, Object?> arguments})>[];

  @override
  Future<CompanionDeviceProfile> getDeviceProfile() async => _deviceProfile;

  @override
  Future<List<DeviceCapabilityDescriptor>> getSupportedCapabilities() async =>
      List<DeviceCapabilityDescriptor>.unmodifiable(_capabilities);

  @override
  Future<DeviceCapabilityDescriptor> setCapabilityEnabled(
    String capabilityId,
    bool enabled,
  ) async {
    final int idx = _capabilities.indexWhere(
      (DeviceCapabilityDescriptor c) => c.id == capabilityId,
    );
    if (idx < 0) {
      throw StateError('Unknown capability: $capabilityId');
    }
    if (!_capabilities[idx].supportedOnPlatform) {
      return _capabilities[idx].copyWith(
        enabled: false,
        permissionGranted: false,
      );
    }
    final DeviceCapabilityDescriptor updated = _capabilities[idx].copyWith(
      enabled: enabled,
    );
    _capabilities[idx] = updated;
    return updated;
  }

  @override
  Future<DeviceCapabilityDescriptor> requestCapabilityPermission(
    String capabilityId,
  ) async {
    final int idx = _capabilities.indexWhere(
      (DeviceCapabilityDescriptor c) => c.id == capabilityId,
    );
    if (idx < 0) {
      throw StateError('Unknown capability: $capabilityId');
    }
    if (!_capabilities[idx].supportedOnPlatform) {
      return _capabilities[idx];
    }
    final DeviceCapabilityDescriptor updated = _capabilities[idx].copyWith(
      permissionGranted: permissionRequestGrantResult,
    );
    _capabilities[idx] = updated;
    return updated;
  }

  @override
  Future<bool> setBackgroundNotificationCollectorEnabled(bool enabled) async {
    final bool effective =
        _deviceProfile.supportsBackgroundNotificationCollector && enabled;
    _deviceProfile = _deviceProfile.copyWith(
      backgroundNotificationCollectorEnabled: effective,
    );
    return effective;
  }

  @override
  Future<Map<String, Object?>> executeAction(
    String action,
    Map<String, Object?> arguments,
  ) async {
    executedActions.add((
      action: action,
      arguments: Map<String, Object?>.from(arguments),
    ));
    if (action == 'contacts.search') {
      final String query = ((arguments['query'] as String?) ?? '').trim();
      if (query.isEmpty) {
        throw ArgumentError(
          'Từ khóa tìm kiếm danh bạ không được để trống (không cho phép xuất toàn bộ danh bạ).',
        );
      }
    }
    if (actionHandler != null) {
      return actionHandler!(action, arguments);
    }
    return <String, Object?>{'ok': true, 'action': action};
  }
}

class InMemoryQrScanner implements QrScannerPort {
  InMemoryQrScanner({this.nextCode});

  String? nextCode;

  @override
  Future<String?> scanQrCode() async => nextCode;
}

class InMemoryPreferencesAdapter implements PreferencesPort {
  InMemoryPreferencesAdapter({Set<String>? initialFavoriteDeviceIds})
    : _favoriteDeviceIds = Set<String>.from(
        initialFavoriteDeviceIds ?? const <String>{},
      );

  Set<String> _favoriteDeviceIds;

  @override
  Future<Set<String>> readFavoriteDeviceIds() async =>
      Set<String>.unmodifiable(_favoriteDeviceIds);

  @override
  Future<void> writeFavoriteDeviceIds(Set<String> deviceIds) async {
    _favoriteDeviceIds = Set<String>.from(deviceIds);
  }
}
