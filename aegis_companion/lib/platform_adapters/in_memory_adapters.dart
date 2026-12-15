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

class InMemoryDeviceCapabilityAdapter implements DeviceCapabilityPort {
  InMemoryDeviceCapabilityAdapter({
    List<DeviceCapabilityDescriptor>? initialCapabilities,
  }) : _capabilities = List<DeviceCapabilityDescriptor>.from(
         initialCapabilities ?? const <DeviceCapabilityDescriptor>[],
       );

  final List<DeviceCapabilityDescriptor> _capabilities;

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
    final DeviceCapabilityDescriptor updated = _capabilities[idx].copyWith(
      enabled: enabled,
      permissionGranted: enabled ? true : _capabilities[idx].permissionGranted,
    );
    _capabilities[idx] = updated;
    return updated;
  }
}

class InMemoryQrScanner implements QrScannerPort {
  InMemoryQrScanner({this.nextCode});

  String? nextCode;

  @override
  Future<String?> scanQrCode() async => nextCode;
}
