import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/platform_adapters/method_channel_adapters.dart';
import 'package:flutter/services.dart';

class IosDeviceCapabilityAdapter implements DeviceCapabilityPort {
  IosDeviceCapabilityAdapter({MethodChannel? channel})
    : _channel = channel ?? PlatformChannelNames.capabilities;

  static const String quickAssistDeepLink = 'aegis://assist?mode=voice';
  static const String voiceAssistIntentIdentifier =
      'OpenAegisVoiceAssistIntent';
  static const List<String> supportedAppIntentTriggers = <String>[
    'Action Button',
    'Back Tap',
    'Siri',
    'Control Center & Lock Screen Widget',
  ];

  static const Map<String, String> _knownIosAppSchemes = <String, String>{
    'calendar': 'calshow://',
    'lịch': 'calshow://',
    'reminders': 'x-apple-reminderkit://',
    'nhắc nhở': 'x-apple-reminderkit://',
    'notes': 'mobilenotes://',
    'ghi chú': 'mobilenotes://',
    'music': 'music://',
    'apple music': 'music://',
    'spotify': 'spotify://',
    'youtube': 'youtube://',
    'maps': 'maps://',
    'apple maps': 'maps://',
    'google maps': 'comgooglemaps://',
    'settings': 'app-settings:',
    'cài đặt': 'app-settings:',
  };

  static const List<DeviceCapabilityDescriptor> _defaultIosCatalog =
      <DeviceCapabilityDescriptor>[
        DeviceCapabilityDescriptor(
          id: 'notifications.read',
          title: 'Đọc thông báo đến',
          description:
              'iOS không cấp quyền đọc thông báo của ứng dụng bên thứ ba.',
          supportedOnPlatform: false,
          enabled: false,
          permissionGranted: false,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'calendar.read',
          title: 'Đọc lịch biểu (EventKit)',
          description: 'Xem lịch trình trong ngày trên lịch iOS.',
          supportedOnPlatform: true,
          enabled: false,
          permissionGranted: false,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'calendar.write',
          title: 'Tạo sự kiện lịch (EventKit)',
          description: 'Thêm sự kiện mới vào lịch hệ thống iOS.',
          supportedOnPlatform: true,
          enabled: false,
          permissionGranted: false,
          riskTier: 'medium',
        ),
        DeviceCapabilityDescriptor(
          id: 'contacts.search',
          title: 'Tìm kiếm danh bạ (Contacts)',
          description: 'Tra cứu liên hệ cục bộ theo từ khóa tên.',
          supportedOnPlatform: true,
          enabled: false,
          permissionGranted: false,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'alarms.set',
          title: 'Nhắc nhở chuông báo & Hẹn giờ',
          description:
              'Đặt nhắc nhở có chuông (EventKit) và bộ đếm giờ (UNUserNotificationCenter).',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
        DeviceCapabilityDescriptor(
          id: 'apps.launch',
          title: 'Mở ứng dụng & Bản đồ',
          description:
              'Mở ứng dụng qua Universal Links / URL Schemes và chỉ đường Apple/Google Maps.',
          supportedOnPlatform: true,
          enabled: true,
          permissionGranted: true,
          riskTier: 'low',
        ),
      ];

  final MethodChannel _channel;

  static Map<String, Object?> _normalizeMap(Map<Object?, Object?> raw) {
    final Map<String, Object?> out = <String, Object?>{};
    for (final MapEntry<Object?, Object?> e in raw.entries) {
      if (e.key is String) {
        out[e.key as String] = _normalizeVal(e.value);
      }
    }
    return out;
  }

  static Object? _normalizeVal(Object? val) {
    if (val is Map<Object?, Object?>) {
      return _normalizeMap(val);
    }
    if (val is List<Object?>) {
      return val.map(_normalizeVal).toList();
    }
    return val;
  }

  static DeviceCapabilityDescriptor _enforceIosCapabilityInvariants(
    DeviceCapabilityDescriptor item,
  ) {
    if (item.id == 'notifications.read') {
      return const DeviceCapabilityDescriptor(
        id: 'notifications.read',
        title: 'Đọc thông báo đến',
        description:
            'iOS không cấp quyền đọc thông báo của ứng dụng bên thứ ba.',
        supportedOnPlatform: false,
        enabled: false,
        permissionGranted: false,
        riskTier: 'low',
      );
    }
    return item;
  }

  static String resolveIosLaunchUrl({
    required String targetType,
    String appNameOrId = '',
    String destination = '',
    String explicitUrl = '',
  }) {
    final String cleanUrl = explicitUrl.trim();
    if (cleanUrl.isNotEmpty) {
      final Uri? parsed = Uri.tryParse(cleanUrl);
      if (parsed == null ||
          parsed.scheme.isEmpty ||
          parsed.scheme.toLowerCase() == 'javascript' ||
          parsed.scheme.toLowerCase() == 'file') {
        throw ArgumentError('Liên kết mở ứng dụng trên iOS không hợp lệ.');
      }
      return cleanUrl;
    }

    if (targetType == 'map') {
      final String cleanDest = destination.trim();
      if (cleanDest.isEmpty) {
        return 'http://maps.apple.com/';
      }
      final String encoded = Uri.encodeQueryComponent(cleanDest);
      return 'http://maps.apple.com/?daddr=$encoded';
    }

    final String cleanApp = appNameOrId.trim().toLowerCase();
    if (cleanApp.isEmpty) {
      throw ArgumentError('Tên hoặc mã ứng dụng cần mở không được để trống.');
    }
    if (cleanApp.contains('://')) {
      return appNameOrId.trim();
    }
    return _knownIosAppSchemes[cleanApp] ?? '$cleanApp://';
  }

  @override
  Future<CompanionDeviceProfile> getDeviceProfile() async {
    try {
      final Map<Object?, Object?>? raw = await _channel
          .invokeMethod<Map<Object?, Object?>>('getDeviceProfile');
      if (raw != null) {
        final Map<String, dynamic> map = Map<String, dynamic>.from(
          _normalizeMap(raw),
        );
        return CompanionDeviceProfile(
          deviceId: ((map['deviceId'] as String?) ?? 'ios-companion-default')
              .trim(),
          deviceName: ((map['deviceName'] as String?) ?? 'Aegis iPhone').trim(),
          platform: 'ios',
          supportsBackgroundNotificationCollector: false,
          backgroundNotificationCollectorEnabled: false,
        );
      }
    } on MissingPluginException {
      // Fallback iOS profile when running without native iOS host channel.
    }
    return const CompanionDeviceProfile(
      deviceId: 'ios-companion-default',
      deviceName: 'Aegis iPhone',
      platform: 'ios',
      supportsBackgroundNotificationCollector: false,
      backgroundNotificationCollectorEnabled: false,
    );
  }

  @override
  Future<List<DeviceCapabilityDescriptor>> getSupportedCapabilities() async {
    try {
      final List<Object?>? rawList = await _channel.invokeMethod<List<Object?>>(
        'getSupportedCapabilities',
      );
      if (rawList != null && rawList.isNotEmpty) {
        final Map<String, DeviceCapabilityDescriptor> byId =
            <String, DeviceCapabilityDescriptor>{
              for (final DeviceCapabilityDescriptor d in _defaultIosCatalog)
                d.id: d,
            };
        for (final Object? item in rawList) {
          if (item is Map<Object?, Object?>) {
            final DeviceCapabilityDescriptor parsed =
                _enforceIosCapabilityInvariants(
                  DeviceCapabilityDescriptor.fromJson(
                    Map<String, dynamic>.from(_normalizeMap(item)),
                  ),
                );
            if (byId.containsKey(parsed.id)) {
              byId[parsed.id] = parsed;
            }
          }
        }
        return List<DeviceCapabilityDescriptor>.unmodifiable(byId.values);
      }
    } on MissingPluginException {
      // Fallback to canonical iOS catalog.
    }
    return _defaultIosCatalog;
  }

  @override
  Future<DeviceCapabilityDescriptor> setCapabilityEnabled(
    String capabilityId,
    bool enabled,
  ) async {
    if (capabilityId == 'notifications.read') {
      return _defaultIosCatalog.first;
    }
    final Map<Object?, Object?>? raw = await _channel
        .invokeMethod<Map<Object?, Object?>>(
          'setCapabilityEnabled',
          <String, Object?>{'id': capabilityId, 'enabled': enabled},
        );
    if (raw == null) {
      throw StateError('Không nhận được trạng thái năng lực từ iOS.');
    }
    return _enforceIosCapabilityInvariants(
      DeviceCapabilityDescriptor.fromJson(
        Map<String, dynamic>.from(_normalizeMap(raw)),
      ),
    );
  }

  @override
  Future<DeviceCapabilityDescriptor> requestCapabilityPermission(
    String capabilityId,
  ) async {
    if (capabilityId == 'notifications.read') {
      return _defaultIosCatalog.first;
    }
    final Map<Object?, Object?>? raw = await _channel
        .invokeMethod<Map<Object?, Object?>>(
          'requestCapabilityPermission',
          <String, Object?>{'id': capabilityId},
        );
    if (raw == null) {
      throw StateError('Không thể yêu cầu quyền hệ thống iOS cho $capabilityId.');
    }
    return _enforceIosCapabilityInvariants(
      DeviceCapabilityDescriptor.fromJson(
        Map<String, dynamic>.from(_normalizeMap(raw)),
      ),
    );
  }

  @override
  Future<bool> setBackgroundNotificationCollectorEnabled(bool enabled) async =>
      false;

  @override
  Future<Map<String, Object?>> executeAction(
    String action,
    Map<String, Object?> arguments,
  ) async {
    if (action == 'notifications.read') {
      throw UnsupportedError(
        'iOS không hỗ trợ đọc thông báo của ứng dụng bên thứ ba.',
      );
    }
    if (action == 'contacts.search') {
      final String query = ((arguments['query'] as String?) ?? '').trim();
      if (query.isEmpty) {
        throw ArgumentError(
          'Từ khóa tìm kiếm danh bạ trên iOS không được để trống.',
        );
      }
    }

    final Map<String, Object?> normalizedArgs = Map<String, Object?>.from(
      arguments,
    );
    if (action == 'apps.launch') {
      final String targetType =
          ((normalizedArgs['target_type'] as String?) ?? 'app').trim();
      normalizedArgs['resolved_ios_url'] = resolveIosLaunchUrl(
        targetType: targetType,
        appNameOrId: (normalizedArgs['app_name_or_id'] as String?) ?? '',
        destination: (normalizedArgs['destination'] as String?) ?? '',
        explicitUrl: (normalizedArgs['url'] as String?) ?? '',
      );
    }

    final Map<Object?, Object?>? raw = await _channel
        .invokeMethod<Map<Object?, Object?>>(
          'executeAction',
          <String, Object?>{'action': action, 'arguments': normalizedArgs},
        );
    if (raw == null) {
      return const <String, Object?>{};
    }
    return _normalizeMap(raw);
  }
}
