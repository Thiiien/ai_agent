import 'dart:async';
import 'dart:convert';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:flutter/services.dart';

class PlatformChannelNames {
  static const MethodChannel vault = MethodChannel('vn.aegis.companion/vault');
  static const MethodChannel biometric = MethodChannel(
    'vn.aegis.companion/biometric',
  );
  static const MethodChannel voice = MethodChannel('vn.aegis.companion/voice');
  static const MethodChannel qr = MethodChannel('vn.aegis.companion/qr');
  static const MethodChannel capabilities = MethodChannel(
    'vn.aegis.companion/capabilities',
  );
  static const MethodChannel deepLink = MethodChannel(
    'vn.aegis.companion/deeplink',
  );
  static const MethodChannel preferences = MethodChannel(
    'vn.aegis.companion/preferences',
  );
}

Map<String, Object?> normalizePlatformMap(Map<Object?, Object?> raw) {
  final Map<String, Object?> result = <String, Object?>{};
  for (final MapEntry<Object?, Object?> entry in raw.entries) {
    if (entry.key is String) {
      result[entry.key as String] = _normalizePlatformValue(entry.value);
    }
  }
  return result;
}

Object? _normalizePlatformValue(Object? value) {
  if (value is Map<Object?, Object?>) {
    return normalizePlatformMap(value);
  }
  if (value is List<Object?>) {
    return value.map(_normalizePlatformValue).toList();
  }
  return value;
}

class MethodChannelSecureVault implements SecureVaultPort {
  MethodChannelSecureVault({MethodChannel? channel})
    : _channel = channel ?? PlatformChannelNames.vault;

  final MethodChannel _channel;

  @override
  Future<PairedCredentials?> readCredentials() async {
    try {
      final Object? raw = await _channel.invokeMethod<Object?>(
        'readCredentials',
      );
      if (raw == null) {
        return null;
      }
      if (raw is String && raw.trim().isNotEmpty) {
        final Object? decoded = jsonDecode(raw);
        if (decoded is Map<String, dynamic>) {
          return PairedCredentials.fromJson(decoded);
        }
      }
      if (raw is Map<Object?, Object?>) {
        return PairedCredentials.fromJson(
          Map<String, dynamic>.from(normalizePlatformMap(raw)),
        );
      }
      return null;
    } on MissingPluginException {
      return null;
    } on FormatException {
      return null;
    }
  }

  @override
  Future<void> writeCredentials(PairedCredentials credentials) async {
    await _channel.invokeMethod<void>(
      'writeCredentials',
      credentials.toJson(),
    );
  }

  @override
  Future<void> clearCredentials() async {
    try {
      await _channel.invokeMethod<void>('clearCredentials');
    } on MissingPluginException {
      // No-op when running without native host channel.
    }
  }
}

class MethodChannelBiometricAdapter implements BiometricPort {
  MethodChannelBiometricAdapter({MethodChannel? channel})
    : _channel = channel ?? PlatformChannelNames.biometric;

  final MethodChannel _channel;

  @override
  Future<bool> isAvailable() async {
    try {
      final bool? available = await _channel.invokeMethod<bool>('isAvailable');
      return available ?? false;
    } on MissingPluginException {
      return false;
    } on PlatformException {
      return false;
    }
  }

  @override
  Future<bool> authenticate({required String reason}) async {
    try {
      final bool? ok = await _channel.invokeMethod<bool>(
        'authenticate',
        <String, Object?>{'reason': reason},
      );
      return ok ?? false;
    } on MissingPluginException {
      return false;
    } on PlatformException {
      return false;
    }
  }
}

class MethodChannelVoiceAdapter implements VoicePort {
  MethodChannelVoiceAdapter({MethodChannel? channel})
    : _channel = channel ?? PlatformChannelNames.voice {
    _channel.setMethodCallHandler(_handleNativeCallback);
  }

  final MethodChannel _channel;
  final StreamController<VoiceTranscriptUpdate> _transcriptController =
      StreamController<VoiceTranscriptUpdate>.broadcast();

  Future<Object?> _handleNativeCallback(MethodCall call) async {
    switch (call.method) {
      case 'onTranscript':
        final Object? args = call.arguments;
        if (args is Map<Object?, Object?> && !_transcriptController.isClosed) {
          final String text = (args['text'] as String?) ?? '';
          final bool isFinal = (args['isFinal'] as bool?) ?? false;
          _transcriptController.add(
            VoiceTranscriptUpdate(text: text, isFinal: isFinal),
          );
        }
      case 'onError':
        if (!_transcriptController.isClosed) {
          final String message = (call.arguments as String?) ?? 'Lỗi giọng nói.';
          _transcriptController.addError(StateError(message));
        }
    }
    return null;
  }

  @override
  Future<VoicePermissionStatus> checkMicrophonePermission() async {
    try {
      final String? status = await _channel.invokeMethod<String>(
        'checkMicrophonePermission',
      );
      return status == 'granted'
          ? VoicePermissionStatus.granted
          : VoicePermissionStatus.denied;
    } on MissingPluginException {
      return VoicePermissionStatus.denied;
    }
  }

  @override
  Future<VoicePermissionStatus> requestMicrophonePermission() async {
    try {
      final String? status = await _channel.invokeMethod<String>(
        'requestMicrophonePermission',
      );
      return status == 'granted'
          ? VoicePermissionStatus.granted
          : VoicePermissionStatus.denied;
    } on MissingPluginException {
      return VoicePermissionStatus.denied;
    }
  }

  @override
  Stream<VoiceTranscriptUpdate> startListening({required String localeId}) {
    unawaited(
      _channel
          .invokeMethod<void>('startListening', <String, Object?>{
            'localeId': localeId,
          })
          .catchError((Object error) {
            if (!_transcriptController.isClosed) {
              _transcriptController.addError(error);
            }
          }),
    );
    return _transcriptController.stream;
  }

  Future<void> dispose() async {
    await _transcriptController.close();
  }

  @override
  Future<void> stopListening() async {
    try {
      await _channel.invokeMethod<void>('stopListening');
    } on MissingPluginException {
      // Ignore if native recognizer channel is not attached.
    }
  }

  @override
  Future<void> speak({required String text, required String localeId}) async {
    try {
      await _channel.invokeMethod<void>('speak', <String, Object?>{
        'text': text,
        'localeId': localeId,
      });
    } on MissingPluginException {
      // Ignore if native TTS channel is not attached.
    }
  }

  @override
  Future<void> stopSpeaking() async {
    try {
      await _channel.invokeMethod<void>('stopSpeaking');
    } on MissingPluginException {
      // Ignore if native TTS channel is not attached.
    }
  }
}

class MethodChannelQrScanner implements QrScannerPort {
  MethodChannelQrScanner({MethodChannel? channel})
    : _channel = channel ?? PlatformChannelNames.qr;

  final MethodChannel _channel;

  @override
  Future<String?> scanQrCode() async {
    final String? scanned = await _channel.invokeMethod<String>('scanQrCode');
    return scanned;
  }
}

class DeviceActionException implements Exception {
  const DeviceActionException(this.message, {this.code});

  final String message;
  final String? code;

  @override
  String toString() => message;
}

class MethodChannelDeviceCapabilityAdapter implements DeviceCapabilityPort {
  MethodChannelDeviceCapabilityAdapter({MethodChannel? channel})
    : _channel = channel ?? PlatformChannelNames.capabilities;

  final MethodChannel _channel;

  @override
  Future<CompanionDeviceProfile> getDeviceProfile() async {
    try {
      final Map<Object?, Object?>? raw = await _channel
          .invokeMethod<Map<Object?, Object?>>('getDeviceProfile');
      if (raw != null) {
        return CompanionDeviceProfile.fromJson(
          Map<String, dynamic>.from(normalizePlatformMap(raw)),
        );
      }
    } on MissingPluginException {
      // Fallback profile when native host channel is not attached.
    }
    return const CompanionDeviceProfile(
      deviceId: 'android-companion-default',
      deviceName: 'Aegis Android',
      platform: 'android',
      supportsBackgroundNotificationCollector: true,
      backgroundNotificationCollectorEnabled: false,
    );
  }

  @override
  Future<List<DeviceCapabilityDescriptor>> getSupportedCapabilities() async {
    try {
      final List<Object?>? rawList = await _channel.invokeMethod<List<Object?>>(
        'getSupportedCapabilities',
      );
      if (rawList == null) {
        return const <DeviceCapabilityDescriptor>[];
      }
      final List<DeviceCapabilityDescriptor> parsed =
          <DeviceCapabilityDescriptor>[];
      for (final Object? item in rawList) {
        if (item is Map<Object?, Object?>) {
          parsed.add(
            DeviceCapabilityDescriptor.fromJson(
              Map<String, dynamic>.from(normalizePlatformMap(item)),
            ),
          );
        }
      }
      return parsed;
    } on MissingPluginException {
      return const <DeviceCapabilityDescriptor>[];
    }
  }

  @override
  Future<DeviceCapabilityDescriptor> setCapabilityEnabled(
    String capabilityId,
    bool enabled,
  ) async {
    final Map<Object?, Object?>? raw = await _channel
        .invokeMethod<Map<Object?, Object?>>(
          'setCapabilityEnabled',
          <String, Object?>{'id': capabilityId, 'enabled': enabled},
        );
    if (raw == null) {
      throw StateError('Không nhận được trạng thái năng lực từ hệ điều hành.');
    }
    return DeviceCapabilityDescriptor.fromJson(
      Map<String, dynamic>.from(normalizePlatformMap(raw)),
    );
  }

  @override
  Future<DeviceCapabilityDescriptor> requestCapabilityPermission(
    String capabilityId,
  ) async {
    final Map<Object?, Object?>? raw = await _channel
        .invokeMethod<Map<Object?, Object?>>(
          'requestCapabilityPermission',
          <String, Object?>{'id': capabilityId},
        );
    if (raw == null) {
      throw StateError('Không thể yêu cầu quyền hệ thống cho $capabilityId.');
    }
    return DeviceCapabilityDescriptor.fromJson(
      Map<String, dynamic>.from(normalizePlatformMap(raw)),
    );
  }

  @override
  Future<bool> setBackgroundNotificationCollectorEnabled(bool enabled) async {
    try {
      final bool? updated = await _channel.invokeMethod<bool>(
        'setBackgroundNotificationCollectorEnabled',
        <String, Object?>{'enabled': enabled},
      );
      return updated ?? false;
    } on MissingPluginException {
      return false;
    }
  }

  @override
  Future<Map<String, Object?>> executeAction(
    String action,
    Map<String, Object?> arguments,
  ) async {
    if (action == 'contacts.search') {
      final String query = ((arguments['query'] as String?) ?? '').trim();
      if (query.isEmpty) {
        throw ArgumentError(
          'Từ khóa tìm kiếm danh bạ không được để trống.',
        );
      }
    }
    try {
      final Map<Object?, Object?>? raw = await _channel
          .invokeMethod<Map<Object?, Object?>>(
            'executeAction',
            <String, Object?>{'action': action, 'arguments': arguments},
          );
      if (raw == null) {
        return const <String, Object?>{};
      }
      return normalizePlatformMap(raw);
    } on PlatformException catch (error) {
      final String message = (error.message ?? '').trim();
      throw DeviceActionException(
        message.isNotEmpty
            ? message
            : 'Không thể thực thi thao tác thiết bị ($action).',
        code: error.code,
      );
    }
  }
}

class MethodChannelDeepLinkBridge {
  MethodChannelDeepLinkBridge({
    required this.onLink,
    MethodChannel? channel,
  }) : _channel = channel ?? PlatformChannelNames.deepLink {
    _channel.setMethodCallHandler((MethodCall call) async {
      if (call.method == 'onDeepLink') {
        final String? link = call.arguments as String?;
        if (link != null && link.trim().isNotEmpty) {
          await onLink(link);
        }
      }
      return null;
    });
  }

  final MethodChannel _channel;
  final Future<void> Function(String link) onLink;

  Future<String?> consumeInitialLink() async {
    try {
      return await _channel.invokeMethod<String>('getInitialLink');
    } on MissingPluginException {
      return null;
    }
  }
}

class MethodChannelPreferencesAdapter implements PreferencesPort {
  MethodChannelPreferencesAdapter({MethodChannel? channel})
    : _channel = channel ?? PlatformChannelNames.preferences;

  final MethodChannel _channel;
  Set<String> _fallbackFavorites = <String>{};

  @override
  Future<Set<String>> readFavoriteDeviceIds() async {
    try {
      final List<Object?>? raw = await _channel.invokeMethod<List<Object?>>(
        'readFavoriteDeviceIds',
      );
      if (raw == null) {
        return Set<String>.unmodifiable(_fallbackFavorites);
      }
      _fallbackFavorites = raw.whereType<String>().toSet();
      return Set<String>.unmodifiable(_fallbackFavorites);
    } on MissingPluginException {
      return Set<String>.unmodifiable(_fallbackFavorites);
    } on PlatformException {
      return Set<String>.unmodifiable(_fallbackFavorites);
    }
  }

  @override
  Future<void> writeFavoriteDeviceIds(Set<String> deviceIds) async {
    _fallbackFavorites = Set<String>.from(deviceIds);
    try {
      await _channel.invokeMethod<void>(
        'writeFavoriteDeviceIds',
        deviceIds.toList(growable: false),
      );
    } on MissingPluginException {
      // Fall back to in-memory cache when native channel is unavailable.
    } on PlatformException {
      // Keep local cache updated without blocking UI.
    }
  }
}
