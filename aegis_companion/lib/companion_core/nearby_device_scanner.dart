enum NearbyTransport {
  wifi('wifi'),
  bluetooth('bluetooth');

  const NearbyTransport(this.wireValue);

  final String wireValue;

  static NearbyTransport parse(String? raw) {
    final String normalized = (raw ?? '').trim().toLowerCase();
    if (normalized == 'bluetooth' || normalized == 'ble') {
      return NearbyTransport.bluetooth;
    }
    return NearbyTransport.wifi;
  }
}

enum NearbyRadioState {
  idle('idle'),
  scanning('scanning'),
  ready('ready'),
  permissionDenied('permission_denied'),
  disabled('disabled'),
  unavailable('unavailable'),
  error('error');

  const NearbyRadioState(this.wireValue);

  final String wireValue;

  static NearbyRadioState parse(String? raw) {
    final String normalized = (raw ?? '').trim().toLowerCase();
    for (final NearbyRadioState state in NearbyRadioState.values) {
      if (state.wireValue == normalized) {
        return state;
      }
    }
    return NearbyRadioState.unavailable;
  }
}

class NearbyRadioStatus {
  const NearbyRadioStatus({
    this.wifiState = NearbyRadioState.idle,
    this.bluetoothState = NearbyRadioState.idle,
    this.wifiMessage = '',
    this.bluetoothMessage = '',
  });

  final NearbyRadioState wifiState;
  final NearbyRadioState bluetoothState;
  final String wifiMessage;
  final String bluetoothMessage;

  bool get wifiAvailable =>
      wifiState == NearbyRadioState.scanning ||
      wifiState == NearbyRadioState.ready;

  bool get bluetoothAvailable =>
      bluetoothState == NearbyRadioState.scanning ||
      bluetoothState == NearbyRadioState.ready;

  bool get anyAvailable => wifiAvailable || bluetoothAvailable;

  bool get anyPermissionDenied =>
      wifiState == NearbyRadioState.permissionDenied ||
      bluetoothState == NearbyRadioState.permissionDenied;

  NearbyRadioStatus copyWith({
    NearbyRadioState? wifiState,
    NearbyRadioState? bluetoothState,
    String? wifiMessage,
    String? bluetoothMessage,
  }) {
    return NearbyRadioStatus(
      wifiState: wifiState ?? this.wifiState,
      bluetoothState: bluetoothState ?? this.bluetoothState,
      wifiMessage: wifiMessage ?? this.wifiMessage,
      bluetoothMessage: bluetoothMessage ?? this.bluetoothMessage,
    );
  }

  Map<String, Object?> toJson() => <String, Object?>{
    'wifi_state': wifiState.wireValue,
    'bluetooth_state': bluetoothState.wireValue,
    'wifi_message': wifiMessage,
    'bluetooth_message': bluetoothMessage,
  };

  factory NearbyRadioStatus.fromJson(Map<String, dynamic> json) {
    return NearbyRadioStatus(
      wifiState: NearbyRadioState.parse(
        (json['wifi_state'] as String?) ?? (json['wifiState'] as String?),
      ),
      bluetoothState: NearbyRadioState.parse(
        (json['bluetooth_state'] as String?) ??
            (json['bluetoothState'] as String?),
      ),
      wifiMessage:
          ((json['wifi_message'] as String?) ??
                  (json['wifiMessage'] as String?) ??
                  '')
              .trim(),
      bluetoothMessage:
          ((json['bluetooth_message'] as String?) ??
                  (json['bluetoothMessage'] as String?) ??
                  '')
              .trim(),
    );
  }

  @override
  bool operator ==(Object other) {
    return other is NearbyRadioStatus &&
        other.wifiState == wifiState &&
        other.bluetoothState == bluetoothState &&
        other.wifiMessage == wifiMessage &&
        other.bluetoothMessage == bluetoothMessage;
  }

  @override
  int get hashCode =>
      Object.hash(wifiState, bluetoothState, wifiMessage, bluetoothMessage);
}

class DiscoveredNearbyDevice {
  const DiscoveredNearbyDevice({
    required this.id,
    required this.transport,
    required this.displayName,
    this.host,
    this.port,
    this.serviceType,
    this.rssi,
    this.serviceUuids = const <String>[],
    this.manufacturerIds = const <int>[],
    this.protocolHint = '',
    this.txtRecords = const <String, String>{},
  });

  final String id;
  final NearbyTransport transport;
  final String displayName;
  final String? host;
  final int? port;
  final String? serviceType;
  final int? rssi;
  final List<String> serviceUuids;
  final List<int> manufacturerIds;
  final String protocolHint;
  final Map<String, String> txtRecords;

  DiscoveredNearbyDevice copyWith({
    String? id,
    NearbyTransport? transport,
    String? displayName,
    String? host,
    int? port,
    String? serviceType,
    int? rssi,
    List<String>? serviceUuids,
    List<int>? manufacturerIds,
    String? protocolHint,
    Map<String, String>? txtRecords,
  }) {
    return DiscoveredNearbyDevice(
      id: id ?? this.id,
      transport: transport ?? this.transport,
      displayName: displayName ?? this.displayName,
      host: host ?? this.host,
      port: port ?? this.port,
      serviceType: serviceType ?? this.serviceType,
      rssi: rssi ?? this.rssi,
      serviceUuids: serviceUuids ?? this.serviceUuids,
      manufacturerIds: manufacturerIds ?? this.manufacturerIds,
      protocolHint: protocolHint ?? this.protocolHint,
      txtRecords: txtRecords ?? this.txtRecords,
    );
  }

  Map<String, Object?> toJson() => <String, Object?>{
    'id': id,
    'transport': transport.wireValue,
    'display_name': displayName,
    'host': host,
    'port': port,
    'service_type': serviceType,
    'rssi': rssi,
    'service_uuids': serviceUuids,
    'manufacturer_ids': manufacturerIds,
    'protocol_hint': protocolHint,
    'txt_records': txtRecords,
  };

  Map<String, Object?> toMatchCandidateJson() {
    final String cleanService = (serviceType ?? '').trim();
    final bool isSsdp = cleanService.toLowerCase().startsWith('ssdp:');
    final String? mdnsService =
        (transport == NearbyTransport.wifi && cleanService.isNotEmpty && !isSsdp)
        ? cleanService
        : null;
    final String? ssdpSt = isSsdp
        ? cleanService.substring(5).trim()
        : null;
    final String? ssdpServer = txtRecords['server']?.trim();
    final String? ssdpUsn = txtRecords['usn']?.trim();
    final String? bleAddress = transport == NearbyTransport.bluetooth
        ? (id.toLowerCase().startsWith('ble:') ? id.substring(4) : id)
        : null;

    return <String, Object?>{
      'candidate_id': id,
      'transport': transport.wireValue,
      'name': displayName,
      if (host != null && host!.trim().isNotEmpty) 'host': host!.trim(),
      if (port != null) 'port': port,
      if (mdnsService != null && mdnsService.isNotEmpty)
        'mdns_service': mdnsService,
      if (ssdpServer != null && ssdpServer.isNotEmpty)
        'ssdp_server': ssdpServer,
      if (ssdpSt != null && ssdpSt.isNotEmpty) 'ssdp_st': ssdpSt,
      if (ssdpUsn != null && ssdpUsn.isNotEmpty) 'ssdp_usn': ssdpUsn,
      if (bleAddress != null && bleAddress.isNotEmpty)
        'ble_address': bleAddress,
      if (serviceUuids.isNotEmpty) 'ble_service_uuids': serviceUuids,
      if (rssi != null) 'rssi': rssi,
      if (protocolHint.trim().isNotEmpty) 'protocol_hint': protocolHint.trim(),
    };
  }

  factory DiscoveredNearbyDevice.fromJson(Map<String, dynamic> json) {
    final Object? rawUuids = json['service_uuids'] ?? json['serviceUuids'];
    final List<String> uuids = rawUuids is List<dynamic>
        ? rawUuids
              .whereType<String>()
              .map((String s) => s.trim())
              .where((String s) => s.isNotEmpty)
              .toList(growable: false)
        : const <String>[];

    final Object? rawManuf =
        json['manufacturer_ids'] ?? json['manufacturerIds'];
    final List<int> manufIds = rawManuf is List<dynamic>
        ? rawManuf
              .whereType<num>()
              .map((num n) => n.toInt())
              .toList(growable: false)
        : const <int>[];

    final Object? rawTxt = json['txt_records'] ?? json['txtRecords'];
    final Map<String, String> txt = <String, String>{};
    if (rawTxt is Map<Object?, Object?>) {
      for (final MapEntry<Object?, Object?> entry in rawTxt.entries) {
        if (entry.key is String && entry.value != null) {
          final String k = (entry.key as String).trim();
          final String v = entry.value.toString().trim();
          if (k.isNotEmpty) {
            txt[k] = v;
          }
        }
      }
    }

    final String? rawHost = (json['host'] as String?)?.trim();
    final String? rawService =
        ((json['service_type'] as String?) ?? (json['serviceType'] as String?))
            ?.trim();
    final Object? rawPort = json['port'];
    final Object? rawRssi = json['rssi'];

    return DiscoveredNearbyDevice(
      id: ((json['id'] as String?) ?? '').trim(),
      transport: NearbyTransport.parse(json['transport'] as String?),
      displayName:
          ((json['display_name'] as String?) ??
                  (json['displayName'] as String?) ??
                  '')
              .trim(),
      host: (rawHost != null && rawHost.isNotEmpty) ? rawHost : null,
      port: rawPort is num ? rawPort.toInt() : null,
      serviceType: (rawService != null && rawService.isNotEmpty)
          ? rawService
          : null,
      rssi: rawRssi is num ? rawRssi.toInt() : null,
      serviceUuids: uuids,
      manufacturerIds: manufIds,
      protocolHint:
          ((json['protocol_hint'] as String?) ??
                  (json['protocolHint'] as String?) ??
                  '')
              .trim(),
      txtRecords: Map<String, String>.unmodifiable(txt),
    );
  }

  @override
  bool operator ==(Object other) {
    if (other is! DiscoveredNearbyDevice) {
      return false;
    }
    return other.id == id &&
        other.transport == transport &&
        other.displayName == displayName &&
        other.host == host &&
        other.port == port &&
        other.serviceType == serviceType &&
        other.rssi == rssi &&
        other.protocolHint == protocolHint &&
        _listEquals(other.serviceUuids, serviceUuids) &&
        _listEquals(other.manufacturerIds, manufacturerIds) &&
        _mapEquals(other.txtRecords, txtRecords);
  }

  @override
  int get hashCode => Object.hash(
    id,
    transport,
    displayName,
    host,
    port,
    serviceType,
    rssi,
    protocolHint,
    Object.hashAll(serviceUuids),
    Object.hashAll(manufacturerIds),
    Object.hashAll(
      txtRecords.entries.map((MapEntry<String, String> e) => Object.hash(e.key, e.value)),
    ),
  );
}

class NearbyScanEvent {
  const NearbyScanEvent({
    required this.isScanning,
    required this.isDone,
    required this.radioStatus,
    this.devices = const <DiscoveredNearbyDevice>[],
    this.elapsedMs = 0,
    this.durationMs = 9000,
    this.errorMessage,
  });

  final bool isScanning;
  final bool isDone;
  final NearbyRadioStatus radioStatus;
  final List<DiscoveredNearbyDevice> devices;
  final int elapsedMs;
  final int durationMs;
  final String? errorMessage;

  Map<String, Object?> toJson() => <String, Object?>{
    'is_scanning': isScanning,
    'is_done': isDone,
    'radio_status': radioStatus.toJson(),
    'devices': devices.map((DiscoveredNearbyDevice d) => d.toJson()).toList(),
    'elapsed_ms': elapsedMs,
    'duration_ms': durationMs,
    if (errorMessage != null) 'error_message': errorMessage,
  };

  factory NearbyScanEvent.fromJson(Map<String, dynamic> json) {
    final Object? rawRadio = json['radio_status'] ?? json['radioStatus'];
    final NearbyRadioStatus radio = rawRadio is Map<Object?, Object?>
        ? NearbyRadioStatus.fromJson(
            <String, dynamic>{
              for (final MapEntry<Object?, Object?> e in rawRadio.entries)
                if (e.key is String) e.key as String: e.value,
            },
          )
        : const NearbyRadioStatus();

    final Object? rawDevices = json['devices'];
    final List<DiscoveredNearbyDevice> devices = <DiscoveredNearbyDevice>[];
    if (rawDevices is List<dynamic>) {
      for (final Object? item in rawDevices) {
        if (item is Map<Object?, Object?>) {
          devices.add(
            DiscoveredNearbyDevice.fromJson(
              <String, dynamic>{
                for (final MapEntry<Object?, Object?> e in item.entries)
                  if (e.key is String) e.key as String: e.value,
              },
            ),
          );
        }
      }
    }

    final Object? rawElapsed = json['elapsed_ms'] ?? json['elapsedMs'];
    final Object? rawDuration = json['duration_ms'] ?? json['durationMs'];
    final String? rawErr =
        ((json['error_message'] as String?) ??
                (json['errorMessage'] as String?))
            ?.trim();

    return NearbyScanEvent(
      isScanning:
          (json['is_scanning'] as bool?) ??
          (json['isScanning'] as bool?) ??
          false,
      isDone:
          (json['is_done'] as bool?) ?? (json['isDone'] as bool?) ?? false,
      radioStatus: radio,
      devices: List<DiscoveredNearbyDevice>.unmodifiable(devices),
      elapsedMs: rawElapsed is num ? rawElapsed.toInt() : 0,
      durationMs: rawDuration is num ? rawDuration.toInt() : 9000,
      errorMessage: (rawErr != null && rawErr.isNotEmpty) ? rawErr : null,
    );
  }
}

bool _listEquals<T>(List<T> a, List<T> b) {
  if (a.length != b.length) {
    return false;
  }
  for (int i = 0; i < a.length; i++) {
    if (a[i] != b[i]) {
      return false;
    }
  }
  return true;
}

bool _mapEquals<K, V>(Map<K, V> a, Map<K, V> b) {
  if (a.length != b.length) {
    return false;
  }
  for (final MapEntry<K, V> entry in a.entries) {
    if (!b.containsKey(entry.key) || b[entry.key] != entry.value) {
      return false;
    }
  }
  return true;
}

class NearbyDeviceClassifier {
  NearbyDeviceClassifier._();

  static const Duration minScanDuration = Duration(seconds: 3);
  static const Duration defaultScanDuration = Duration(seconds: 9);
  static const Duration maxScanDuration = Duration(seconds: 15);

  static final RegExp _bleBaseUuidPattern = RegExp(
    r'^0000([0-9a-f]{4})-0000-1000-8000-00805f9b34fb$',
  );
  static final RegExp _macLikePattern = RegExp(
    r'^([0-9a-f]{2}[:\-]){5}[0-9a-f]{2}$',
    caseSensitive: false,
  );

  static Duration clampScanDuration(Duration duration) {
    final int clampedMs = duration.inMilliseconds.clamp(
      minScanDuration.inMilliseconds,
      maxScanDuration.inMilliseconds,
    );
    return Duration(milliseconds: clampedMs);
  }

  static String normalizeBleUuid(String rawUuid) {
    final String clean = rawUuid.trim().toLowerCase();
    if (clean.isEmpty) {
      return '';
    }
    final Match? baseMatch = _bleBaseUuidPattern.firstMatch(clean);
    if (baseMatch != null) {
      return baseMatch.group(1)!;
    }
    if (clean.startsWith('0x') && clean.length == 6) {
      return clean.substring(2);
    }
    return clean;
  }

  static String normalizeServiceType(String raw, {bool isSsdp = false}) {
    String clean = raw.trim().toLowerCase();
    if (clean.isEmpty) {
      return '';
    }
    if (isSsdp || clean.startsWith('ssdp:')) {
      final String body = clean.startsWith('ssdp:')
          ? clean.substring(5).trim()
          : clean;
      return body.isEmpty ? '' : 'ssdp:$body';
    }
    if (clean.endsWith('.local.')) {
      clean = clean.substring(0, clean.length - '.local.'.length);
    } else if (clean.endsWith('.local')) {
      clean = clean.substring(0, clean.length - '.local'.length);
    }
    while (clean.endsWith('.')) {
      clean = clean.substring(0, clean.length - 1);
    }
    return clean;
  }

  static String classifyBleProtocol({
    String displayName = '',
    Iterable<String> serviceUuids = const <String>[],
    Iterable<int> manufacturerIds = const <int>[],
  }) {
    final Set<String> uuids = serviceUuids
        .map(normalizeBleUuid)
        .where((String u) => u.isNotEmpty)
        .toSet();
    final Set<int> manufs = manufacturerIds.toSet();
    final String lowerName = displayName.trim().toLowerCase();

    if (uuids.contains('fcd2') ||
        lowerName.startsWith('bthome') ||
        lowerName.startsWith('shellyblu') ||
        lowerName.startsWith('atc_') ||
        lowerName.startsWith('pvvx_')) {
      return 'bthome';
    }

    if (uuids.contains('fff6')) {
      return 'matter_ble';
    }

    if (uuids.contains('fd3d') ||
        uuids.contains('cba20d00-224d-11e6-9fb8-0002a5d5c51b') ||
        manufs.contains(0x0969) ||
        lowerName.startsWith('switchbot') ||
        lowerName.startsWith('wohand') ||
        lowerName.startsWith('wocurtain') ||
        lowerName.startsWith('wosensor') ||
        lowerName.startsWith('wometer') ||
        lowerName.startsWith('wocontact') ||
        lowerName.startsWith('womotion')) {
      return 'switchbot';
    }

    if (uuids.contains('ec88') ||
        uuids.contains('00010203-0405-0607-0809-0a0b0c0d1910') ||
        manufs.contains(0xEC88) ||
        manufs.contains(0x8801) ||
        manufs.contains(0x8802) ||
        lowerName.startsWith('govee') ||
        lowerName.startsWith('ihoment_') ||
        lowerName.startsWith('gvh5') ||
        lowerName.startsWith('gv_h')) {
      return 'govee';
    }

    if (uuids.contains('fe95') ||
        manufs.contains(0x038F) ||
        lowerName.startsWith('lywsd') ||
        lowerName.startsWith('mj_ht') ||
        lowerName.startsWith('mijia') ||
        lowerName.startsWith('cleargrass') ||
        lowerName.startsWith('cgdk') ||
        lowerName.startsWith('xiaomi')) {
      return 'xiaomi_mibeacon';
    }

    return 'generic_ble';
  }

  static String classifyWifiProtocol(String? rawServiceType) {
    final String normalized = normalizeServiceType(rawServiceType ?? '');
    if (normalized.isEmpty) {
      return 'generic_wifi';
    }
    if (normalized.startsWith('ssdp:')) {
      return 'upnp';
    }
    switch (normalized) {
      case '_esphomelib._tcp':
        return 'esphome';
      case '_googlecast._tcp':
        return 'googlecast';
      case '_hue._tcp':
        return 'hue';
      case '_wled._tcp':
        return 'wled';
      case '_hap._tcp':
        return 'homekit';
      case '_matter._tcp':
      case '_matterc._tcp':
        return 'matter';
      case '_shelly._tcp':
        return 'shelly';
      case '_http._tcp':
        return 'http';
      default:
        return 'generic_wifi';
    }
  }

  static DiscoveredNearbyDevice normalizeDevice(DiscoveredNearbyDevice raw) {
    final String normalizedId = raw.transport == NearbyTransport.bluetooth
        ? raw.id.trim().toLowerCase()
        : raw.id.trim();
    final List<String> uuids =
        raw.serviceUuids
            .map(normalizeBleUuid)
            .where((String u) => u.isNotEmpty)
            .toSet()
            .toList()
          ..sort();
    final List<int> manufs = raw.manufacturerIds.toSet().toList()..sort();
    final String? normalizedService =
        (raw.serviceType != null && raw.serviceType!.trim().isNotEmpty)
        ? normalizeServiceType(raw.serviceType!)
        : null;
    final String? cleanHost =
        (raw.host != null && raw.host!.trim().isNotEmpty)
        ? raw.host!.trim()
        : null;

    final String inferredHint = raw.transport == NearbyTransport.bluetooth
        ? classifyBleProtocol(
            displayName: raw.displayName,
            serviceUuids: uuids,
            manufacturerIds: manufs,
          )
        : classifyWifiProtocol(normalizedService);
    final String rawHint = raw.protocolHint.trim().toLowerCase();
    final String resolvedHint =
        (rawHint.isNotEmpty &&
            rawHint != 'generic_ble' &&
            rawHint != 'generic_wifi')
        ? rawHint
        : inferredHint;

    return DiscoveredNearbyDevice(
      id: normalizedId.isNotEmpty
          ? normalizedId
          : _fallbackId(raw.transport, cleanHost, raw.port, normalizedService, raw.displayName),
      transport: raw.transport,
      displayName: raw.displayName.trim(),
      host: cleanHost,
      port: raw.port,
      serviceType: normalizedService,
      rssi: raw.rssi,
      serviceUuids: List<String>.unmodifiable(uuids),
      manufacturerIds: List<int>.unmodifiable(manufs),
      protocolHint: resolvedHint,
      txtRecords: Map<String, String>.unmodifiable(raw.txtRecords),
    );
  }

  static List<DiscoveredNearbyDevice> deduplicateAndMerge(
    Iterable<DiscoveredNearbyDevice> devices,
  ) {
    final Map<String, DiscoveredNearbyDevice> byKey =
        <String, DiscoveredNearbyDevice>{};
    final Map<String, String> wifiHostPortToKey = <String, String>{};

    for (final DiscoveredNearbyDevice raw in devices) {
      final DiscoveredNearbyDevice normalized = normalizeDevice(raw);
      String key = _dedupKey(normalized);
      final String? hostPortKey = _wifiHostPortKey(normalized);
      if (!byKey.containsKey(key) &&
          hostPortKey != null &&
          wifiHostPortToKey.containsKey(hostPortKey)) {
        key = wifiHostPortToKey[hostPortKey]!;
      }

      final DiscoveredNearbyDevice? existing = byKey[key];
      final DiscoveredNearbyDevice merged = existing == null
          ? normalized
          : _mergePair(existing, normalized);
      byKey[key] = merged;

      final String? mergedHostPortKey = _wifiHostPortKey(merged);
      if (mergedHostPortKey != null) {
        wifiHostPortToKey[mergedHostPortKey] = key;
      }
    }

    final List<DiscoveredNearbyDevice> result = byKey.values.toList();
    result.sort(_compareDevices);
    return List<DiscoveredNearbyDevice>.unmodifiable(result);
  }

  static String? _wifiHostPortKey(DiscoveredNearbyDevice device) {
    if (device.transport != NearbyTransport.wifi) {
      return null;
    }
    final String? host = device.host;
    final int? port = device.port;
    if (host == null || host.isEmpty || port == null) {
      return null;
    }
    return 'wifi_hp:${host.toLowerCase()}:$port';
  }

  static String _fallbackId(
    NearbyTransport transport,
    String? host,
    int? port,
    String? serviceType,
    String displayName,
  ) {
    if (transport == NearbyTransport.wifi) {
      if (host != null && host.isNotEmpty) {
        return port != null ? 'wifi:$host:$port' : 'wifi:$host';
      }
      return 'wifi:${serviceType ?? 'unknown'}:${displayName.trim().toLowerCase()}';
    }
    return 'ble:${displayName.trim().toLowerCase()}';
  }

  static String _dedupKey(DiscoveredNearbyDevice device) {
    if (device.transport == NearbyTransport.bluetooth) {
      return 'ble:${device.id.toLowerCase()}';
    }
    return 'wifi:${device.id.toLowerCase()}';
  }

  static DiscoveredNearbyDevice _mergePair(
    DiscoveredNearbyDevice existing,
    DiscoveredNearbyDevice incoming,
  ) {
    final String mergedName = _pickBetterDisplayName(
      existing.displayName,
      incoming.displayName,
      existing.host ?? incoming.host,
    );
    final String? mergedHost =
        (incoming.host != null && incoming.host!.isNotEmpty)
        ? incoming.host
        : existing.host;
    final int? mergedPort =
        (incoming.host != null &&
            incoming.host!.isNotEmpty &&
            incoming.port != null)
        ? incoming.port
        : (existing.port ?? incoming.port);
    final String? mergedService = _pickBetterServiceType(
      existing.serviceType,
      incoming.serviceType,
    );
    final int? mergedRssi;
    if (existing.rssi == null) {
      mergedRssi = incoming.rssi;
    } else if (incoming.rssi == null) {
      mergedRssi = existing.rssi;
    } else {
      mergedRssi = incoming.rssi! > existing.rssi!
          ? incoming.rssi
          : existing.rssi;
    }

    final List<String> mergedUuids = <String>{
      ...existing.serviceUuids,
      ...incoming.serviceUuids,
    }.toList()..sort();
    final List<int> mergedManufs = <int>{
      ...existing.manufacturerIds,
      ...incoming.manufacturerIds,
    }.toList()..sort();
    final Map<String, String> mergedTxt = <String, String>{
      ...existing.txtRecords,
      ...incoming.txtRecords,
    };

    final String inferredHint = existing.transport == NearbyTransport.bluetooth
        ? classifyBleProtocol(
            displayName: mergedName,
            serviceUuids: mergedUuids,
            manufacturerIds: mergedManufs,
          )
        : classifyWifiProtocol(mergedService);
    final String mergedHint = _pickBetterHint(
      existing.protocolHint,
      incoming.protocolHint,
      inferredHint,
    );

    return DiscoveredNearbyDevice(
      id: existing.id,
      transport: existing.transport,
      displayName: mergedName,
      host: mergedHost,
      port: mergedPort,
      serviceType: mergedService,
      rssi: mergedRssi,
      serviceUuids: List<String>.unmodifiable(mergedUuids),
      manufacturerIds: List<int>.unmodifiable(mergedManufs),
      protocolHint: mergedHint,
      txtRecords: Map<String, String>.unmodifiable(mergedTxt),
    );
  }

  static String _pickBetterDisplayName(
    String current,
    String candidate,
    String? host,
  ) {
    final String a = current.trim();
    final String b = candidate.trim();
    if (a.isEmpty) {
      return b;
    }
    if (b.isEmpty) {
      return a;
    }
    final bool aLowQuality = _isLowQualityName(a, host);
    final bool bLowQuality = _isLowQualityName(b, host);
    if (aLowQuality && !bLowQuality) {
      return b;
    }
    if (!aLowQuality && bLowQuality) {
      return a;
    }
    return b.length > a.length ? b : a;
  }

  static bool _isLowQualityName(String name, String? host) {
    if (_macLikePattern.hasMatch(name)) {
      return true;
    }
    if (host != null && host.isNotEmpty && name == host) {
      return true;
    }
    return false;
  }

  static String? _pickBetterServiceType(String? a, String? b) {
    if (a == null || a.isEmpty) {
      return b;
    }
    if (b == null || b.isEmpty) {
      return a;
    }
    int score(String s) {
      if (s.startsWith('ssdp:')) {
        return 1;
      }
      if (s == '_http._tcp') {
        return 2;
      }
      return 3;
    }

    return score(b) > score(a) ? b : a;
  }

  static String _pickBetterHint(String a, String b, String inferred) {
    bool isGeneric(String h) =>
        h.isEmpty || h == 'generic_ble' || h == 'generic_wifi';
    if (!isGeneric(inferred)) {
      return inferred;
    }
    if (!isGeneric(b)) {
      return b;
    }
    if (!isGeneric(a)) {
      return a;
    }
    return inferred;
  }

  static int _compareDevices(
    DiscoveredNearbyDevice a,
    DiscoveredNearbyDevice b,
  ) {
    if (a.transport != b.transport) {
      return a.transport == NearbyTransport.wifi ? -1 : 1;
    }
    if (a.transport == NearbyTransport.bluetooth) {
      final int rssiA = a.rssi ?? -999;
      final int rssiB = b.rssi ?? -999;
      if (rssiA != rssiB) {
        return rssiB.compareTo(rssiA);
      }
    }
    final int nameCmp = a.displayName.toLowerCase().compareTo(
      b.displayName.toLowerCase(),
    );
    if (nameCmp != 0) {
      return nameCmp;
    }
    final int hostCmp = (a.host ?? '').compareTo(b.host ?? '');
    if (hostCmp != 0) {
      return hostCmp;
    }
    return a.id.compareTo(b.id);
  }
}
