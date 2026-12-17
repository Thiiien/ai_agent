import 'dart:convert';

class AssistantAuthException implements Exception {
  const AssistantAuthException([
    this.message = 'Khóa truy cập không hợp lệ hoặc đã bị thu hồi.',
    this.isDeviceRevoked = false,
  ]);

  final String message;
  final bool isDeviceRevoked;

  @override
  String toString() => message;
}

class AssistantOfflineException implements Exception {
  const AssistantOfflineException([
    this.message = 'Không thể kết nối tới Assistant Core.',
  ]);

  final String message;

  @override
  String toString() => message;
}

class AssistantApiException implements Exception {
  const AssistantApiException(this.statusCode, this.message);

  final int statusCode;
  final String message;

  @override
  String toString() => 'HTTP $statusCode: $message';
}

class QrPairingPayload {
  const QrPairingPayload({
    required this.baseUrl,
    required this.userId,
    required this.token,
    this.type = schemaVersion,
  });

  static const String schemaVersion = 'aegis.pair.v1';

  final String type;
  final String baseUrl;
  final String userId;
  final String token;

  static String normalizeBaseUrl(String rawUrl) {
    String trimmed = rawUrl.trim();
    while (trimmed.endsWith('/')) {
      trimmed = trimmed.substring(0, trimmed.length - 1);
    }
    final Uri? parsed = Uri.tryParse(trimmed);
    if (parsed == null ||
        (parsed.scheme != 'http' && parsed.scheme != 'https') ||
        parsed.host.isEmpty) {
      throw const FormatException(
        'Địa chỉ Assistant Core không hợp lệ (cần bắt đầu bằng http:// hoặc https://).',
      );
    }
    return trimmed;
  }

  factory QrPairingPayload.fromFields({
    required String baseUrl,
    required String userId,
    required String token,
  }) {
    final String cleanUrl = normalizeBaseUrl(baseUrl);
    final String cleanUser = userId.trim();
    final String cleanToken = token.trim();
    if (cleanUser.isEmpty) {
      throw const FormatException('Mã định danh User không được để trống.');
    }
    if (cleanToken.isEmpty) {
      throw const FormatException('Khóa truy cập không được để trống.');
    }
    return QrPairingPayload(
      baseUrl: cleanUrl,
      userId: cleanUser,
      token: cleanToken,
    );
  }

  factory QrPairingPayload.parse(String raw) {
    final String trimmed = raw.trim();
    if (trimmed.isEmpty) {
      throw const FormatException('Dữ liệu Mã QR Ghép nối đang trống.');
    }

    if (trimmed.startsWith('{')) {
      final Object? decoded;
      try {
        decoded = jsonDecode(trimmed);
      } on FormatException {
        throw const FormatException('Mã QR Ghép nối không đúng định dạng JSON.');
      }
      if (decoded is! Map<String, dynamic>) {
        throw const FormatException('Gói dữ liệu Mã QR Ghép nối không hợp lệ.');
      }
      final String? packetType = decoded['type'] as String?;
      if (packetType != schemaVersion) {
        throw const FormatException(
          'Phiên bản Mã QR Ghép nối không được hỗ trợ (yêu cầu aegis.pair.v1).',
        );
      }
      return QrPairingPayload.fromFields(
        baseUrl: (decoded['base_url'] as String?) ?? '',
        userId: (decoded['user_id'] as String?) ?? '',
        token: (decoded['token'] as String?) ?? '',
      );
    }

    final Uri? uri = Uri.tryParse(trimmed);
    if (uri != null && uri.scheme == 'aegis' && uri.host == 'pair') {
      return QrPairingPayload.fromFields(
        baseUrl: uri.queryParameters['base_url'] ?? '',
        userId: uri.queryParameters['user_id'] ?? '',
        token: uri.queryParameters['token'] ?? '',
      );
    }

    throw const FormatException(
      'Định dạng Mã QR Ghép nối không hợp lệ (cần gói JSON aegis.pair.v1 hoặc aegis://pair).',
    );
  }

  PairedCredentials toCredentials() => PairedCredentials(
    baseUrl: baseUrl,
    userId: userId,
    token: token,
  );

  Map<String, String> toJson() => <String, String>{
    'type': type,
    'base_url': baseUrl,
    'user_id': userId,
    'token': token,
  };
}

enum QuickAssistMode { voice, text }

class QuickAssistRoute {
  const QuickAssistRoute({
    required this.mode,
    this.localeId,
  });

  final QuickAssistMode mode;
  final String? localeId;

  bool get autoStartVoice => mode == QuickAssistMode.voice;

  static QuickAssistRoute? tryParse(String? rawLink) {
    if (rawLink == null || rawLink.trim().isEmpty) {
      return null;
    }
    final Uri? uri = Uri.tryParse(rawLink.trim());
    if (uri == null) {
      return null;
    }
    final bool isAegisAssist =
        uri.scheme == 'aegis' &&
        (uri.host == 'assist' || uri.path == '/assist' || uri.path == 'assist');
    final bool isPathAssist =
        uri.scheme.isEmpty && (uri.path == '/assist' || uri.path == 'assist');
    if (!isAegisAssist && !isPathAssist) {
      return null;
    }
    final String rawMode = (uri.queryParameters['mode'] ?? 'voice').toLowerCase();
    final QuickAssistMode resolvedMode = rawMode == 'text'
        ? QuickAssistMode.text
        : QuickAssistMode.voice;
    final String? locale = uri.queryParameters['locale'];
    return QuickAssistRoute(mode: resolvedMode, localeId: locale);
  }
}

class PairedCredentials {
  const PairedCredentials({
    required this.baseUrl,
    required this.userId,
    required this.token,
  });

  final String baseUrl;
  final String userId;
  final String token;

  Map<String, String> toJson() => <String, String>{
    'base_url': baseUrl,
    'user_id': userId,
    'token': token,
  };

  factory PairedCredentials.fromJson(Map<String, dynamic> json) {
    return PairedCredentials(
      baseUrl: QrPairingPayload.normalizeBaseUrl(
        (json['base_url'] as String?) ?? '',
      ),
      userId: ((json['user_id'] as String?) ?? '').trim(),
      token: ((json['token'] as String?) ?? '').trim(),
    );
  }
}

class ToolCallInfo {
  const ToolCallInfo({
    required this.toolName,
    this.riskTier = 'low',
    this.phase = 'end',
    this.outcome = 'ok',
    this.receiptSeq,
  });

  final String toolName;
  final String riskTier;
  final String phase;
  final String outcome;
  final int? receiptSeq;

  factory ToolCallInfo.fromJson(Map<String, dynamic> json) {
    final Object? rawSeq = json['receipt_seq'];
    return ToolCallInfo(
      toolName: (json['tool_name'] as String?) ?? 'unknown_tool',
      riskTier: (json['risk_tier'] as String?) ?? 'low',
      phase: (json['phase'] as String?) ?? 'end',
      outcome: (json['outcome'] as String?) ?? 'ok',
      receiptSeq: rawSeq is int ? rawSeq : null,
    );
  }
}

class CitationInfo {
  const CitationInfo({
    required this.source,
    required this.chunkId,
  });

  final String source;
  final String chunkId;

  factory CitationInfo.fromJson(Map<String, dynamic> json) {
    return CitationInfo(
      source: (json['source'] as String?) ?? '',
      chunkId: (json['chunk_id'] as String?) ?? '',
    );
  }
}

class ApprovalRequestInfo {
  const ApprovalRequestInfo({
    required this.approvalId,
    required this.sessionId,
    required this.toolName,
    required this.arguments,
    required this.riskTier,
    required this.expiresAt,
    this.taintSource,
    this.requiresOwner = false,
    this.status = 'pending',
    this.createdAt = '',
  });

  final String approvalId;
  final String sessionId;
  final String toolName;
  final Map<String, Object?> arguments;
  final String riskTier;
  final String expiresAt;
  final String? taintSource;
  final bool requiresOwner;
  final String status;
  final String createdAt;

  String get effectiveTaintSource {
    final String direct = (taintSource ?? '').trim();
    if (direct.isNotEmpty) {
      return direct;
    }
    final Object? argTaint = arguments['taint_source'];
    if (argTaint is String && argTaint.trim().isNotEmpty) {
      return argTaint.trim();
    }
    return '';
  }

  bool get hasTaintWarning => effectiveTaintSource.isNotEmpty;

  String get targetObject {
    for (final String key in const <String>[
      'device_id',
      'path',
      'filename',
      'url',
      'query',
      'title',
      'destination',
    ]) {
      final Object? val = arguments[key];
      if (val != null) {
        final String text = val.toString().trim();
        if (text.isNotEmpty) {
          return text;
        }
      }
    }
    return '';
  }

  ApprovalRequestInfo copyWith({
    String? sessionId,
    String? taintSource,
    String? status,
  }) {
    return ApprovalRequestInfo(
      approvalId: approvalId,
      sessionId: sessionId ?? this.sessionId,
      toolName: toolName,
      arguments: arguments,
      riskTier: riskTier,
      expiresAt: expiresAt,
      taintSource: taintSource ?? this.taintSource,
      requiresOwner: requiresOwner,
      status: status ?? this.status,
      createdAt: createdAt,
    );
  }

  factory ApprovalRequestInfo.fromJson(Map<String, dynamic> json) {
    final Object? rawArgs = json['arguments'];
    final Map<String, Object?> args = rawArgs is Map<Object?, Object?>
        ? <String, Object?>{
            for (final MapEntry<Object?, Object?> e in rawArgs.entries)
              if (e.key is String) e.key as String: e.value,
          }
        : <String, Object?>{};
    final String? rawTaint = json['taint_source'] as String?;
    return ApprovalRequestInfo(
      approvalId: (json['approval_id'] as String?) ?? '',
      sessionId: (json['session_id'] as String?) ?? '',
      toolName: (json['tool_name'] as String?) ?? '',
      arguments: args,
      riskTier: (json['risk_tier'] as String?) ?? 'high',
      expiresAt: (json['expires_at'] as String?) ?? '',
      taintSource: (rawTaint != null && rawTaint.trim().isNotEmpty)
          ? rawTaint.trim()
          : null,
      requiresOwner: (json['requires_owner'] as bool?) ?? false,
      status: (json['status'] as String?) ?? 'pending',
      createdAt: (json['created_at'] as String?) ?? '',
    );
  }
}

class ApprovalDecisionResult {
  const ApprovalDecisionResult({
    required this.approvalId,
    required this.sessionId,
    required this.status,
    required this.reply,
    this.toolOutput = '',
    this.approvalReceiptSeq = 0,
    this.executionReceiptSeq,
  });

  final String approvalId;
  final String sessionId;
  final String status;
  final String toolOutput;
  final String reply;
  final int approvalReceiptSeq;
  final int? executionReceiptSeq;

  factory ApprovalDecisionResult.fromJson(Map<String, dynamic> json) {
    final Object? execSeq = json['execution_receipt_seq'];
    return ApprovalDecisionResult(
      approvalId: (json['approval_id'] as String?) ?? '',
      sessionId: (json['session_id'] as String?) ?? '',
      status: (json['status'] as String?) ?? 'rejected',
      toolOutput: (json['tool_output'] as String?) ?? '',
      reply: (json['reply'] as String?) ?? '',
      approvalReceiptSeq: (json['approval_receipt_seq'] as int?) ?? 0,
      executionReceiptSeq: execSeq is int ? execSeq : null,
    );
  }
}

class ConnectedDevice {
  const ConnectedDevice({
    required this.bridgeId,
    required this.deviceId,
    required this.externalId,
    required this.name,
    required this.controlType,
    required this.state,
    this.area = '',
    this.attributes = const <String, Object?>{},
    this.riskTier = 'low',
    this.supportsSchedules = false,
  });

  final String bridgeId;
  final String deviceId;
  final String externalId;
  final String name;
  final String area;
  final String controlType;
  final String state;
  final Map<String, Object?> attributes;
  final String riskTier;
  final bool supportsSchedules;

  String get groupLabel => area.trim().isNotEmpty ? area.trim() : bridgeId;

  String get unit => ((attributes['unit'] as String?) ?? '').trim();

  bool get isToggleOn {
    final Object? attrVal = attributes['value'];
    if (attrVal is bool) {
      return attrVal;
    }
    final String normalized = state.trim().toLowerCase();
    return normalized == 'on' ||
        normalized == 'true' ||
        normalized == '1' ||
        normalized == 'open' ||
        normalized == 'unlocked' ||
        normalized == 'active';
  }

  double get sliderMin {
    final Object? raw = attributes['min'];
    return raw is num ? raw.toDouble() : 0.0;
  }

  double get sliderMax {
    final Object? raw = attributes['max'];
    final double parsed = raw is num ? raw.toDouble() : 100.0;
    return parsed > sliderMin ? parsed : sliderMin + 100.0;
  }

  double get sliderValue {
    final Object? raw = attributes['value'];
    final double candidate = raw is num
        ? raw.toDouble()
        : (double.tryParse(state.trim()) ?? sliderMin);
    if (candidate < sliderMin) {
      return sliderMin;
    }
    if (candidate > sliderMax) {
      return sliderMax;
    }
    return candidate;
  }

  bool get sliderUsesIntegerSteps {
    final Object? rawMin = attributes['min'];
    final Object? rawMax = attributes['max'];
    final Object? rawVal = attributes['value'];
    return (rawMin == null || rawMin is int) &&
        (rawMax == null || rawMax is int) &&
        (rawVal == null || rawVal is int);
  }

  String get displayValue {
    final Object? rawVal = attributes['value'];
    final String base = (rawVal != null && rawVal is! bool)
        ? rawVal.toString()
        : state;
    if (unit.isNotEmpty && !base.endsWith(unit)) {
      return '$base $unit';
    }
    return base;
  }

  ConnectedDevice copyWith({
    String? state,
    Map<String, Object?>? attributes,
    String? riskTier,
    bool? supportsSchedules,
  }) {
    return ConnectedDevice(
      bridgeId: bridgeId,
      deviceId: deviceId,
      externalId: externalId,
      name: name,
      area: area,
      controlType: controlType,
      state: state ?? this.state,
      attributes: attributes ?? this.attributes,
      riskTier: riskTier ?? this.riskTier,
      supportsSchedules: supportsSchedules ?? this.supportsSchedules,
    );
  }

  factory ConnectedDevice.fromJson(Map<String, dynamic> json) {
    final Object? rawAttrs = json['attributes'];
    final Map<String, Object?> attrs = rawAttrs is Map<Object?, Object?>
        ? <String, Object?>{
            for (final MapEntry<Object?, Object?> e in rawAttrs.entries)
              if (e.key is String) e.key as String: e.value,
          }
        : <String, Object?>{};
    return ConnectedDevice(
      bridgeId: (json['bridge_id'] as String?) ?? '',
      deviceId: (json['device_id'] as String?) ?? '',
      externalId: (json['external_id'] as String?) ?? '',
      name: (json['name'] as String?) ?? '',
      area: (json['area'] as String?) ?? '',
      controlType: (json['control_type'] as String?) ?? 'sensor',
      state: (json['state'] as String?) ?? 'unknown',
      attributes: attrs,
      riskTier: ((json['risk_tier'] as String?) ?? 'low').toLowerCase(),
      supportsSchedules: (json['supports_schedules'] as bool?) ?? false,
    );
  }
}

class DeviceSchedule {
  const DeviceSchedule({
    required this.scheduleId,
    required this.deviceId,
    this.label = '',
    this.enabled = true,
    required this.time,
    this.repeatMode = 'once',
    this.weekdays = const <String>[],
    required this.action,
    this.value,
    this.nextRunHint,
  });

  final String scheduleId;
  final String deviceId;
  final String label;
  final bool enabled;
  final String time;
  final String repeatMode;
  final List<String> weekdays;
  final String action;
  final Object? value;
  final String? nextRunHint;

  DeviceSchedule copyWith({
    String? label,
    bool? enabled,
    String? time,
    String? repeatMode,
    List<String>? weekdays,
    String? action,
    Object? value,
    String? nextRunHint,
  }) {
    return DeviceSchedule(
      scheduleId: scheduleId,
      deviceId: deviceId,
      label: label ?? this.label,
      enabled: enabled ?? this.enabled,
      time: time ?? this.time,
      repeatMode: repeatMode ?? this.repeatMode,
      weekdays: weekdays ?? this.weekdays,
      action: action ?? this.action,
      value: value ?? this.value,
      nextRunHint: nextRunHint ?? this.nextRunHint,
    );
  }

  factory DeviceSchedule.fromJson(Map<String, dynamic> json) {
    final Object? rawWeekdays = json['weekdays'];
    final List<String> parsedWeekdays = rawWeekdays is List<dynamic>
        ? rawWeekdays
              .whereType<String>()
              .map((String d) => d.trim().toLowerCase())
              .where((String d) => d.isNotEmpty)
              .toList(growable: false)
        : const <String>[];
    final String? rawHint = json['next_run_hint'] as String?;
    return DeviceSchedule(
      scheduleId: (json['schedule_id'] as String?) ?? '',
      deviceId: (json['device_id'] as String?) ?? '',
      label: (json['label'] as String?) ?? '',
      enabled: (json['enabled'] as bool?) ?? true,
      time: (json['time'] as String?) ?? '',
      repeatMode: ((json['repeat_mode'] as String?) ?? 'once').toLowerCase(),
      weekdays: parsedWeekdays,
      action: (json['action'] as String?) ?? '',
      value: json['value'],
      nextRunHint: (rawHint != null && rawHint.trim().isNotEmpty)
          ? rawHint.trim()
          : null,
    );
  }
}

class DeviceScheduleListResult {
  const DeviceScheduleListResult({
    required this.deviceId,
    required this.supportsSchedules,
    required this.schedules,
  });

  final String deviceId;
  final bool supportsSchedules;
  final List<DeviceSchedule> schedules;

  factory DeviceScheduleListResult.fromJson(Map<String, dynamic> json) {
    final Object? rawSchedules = json['schedules'];
    final List<DeviceSchedule> parsed = rawSchedules is List<dynamic>
        ? rawSchedules
              .whereType<Map<String, dynamic>>()
              .map(DeviceSchedule.fromJson)
              .toList(growable: false)
        : const <DeviceSchedule>[];
    return DeviceScheduleListResult(
      deviceId: (json['device_id'] as String?) ?? '',
      supportsSchedules: (json['supports_schedules'] as bool?) ?? false,
      schedules: parsed,
    );
  }
}

class ConnectedDeviceActionResult {
  const ConnectedDeviceActionResult({
    required this.status,
    this.device,
    this.approvalRequest,
    this.taintWarning = false,
  });

  final String status;
  final ConnectedDevice? device;
  final ApprovalRequestInfo? approvalRequest;
  final bool taintWarning;

  bool get isPendingApproval =>
      status == 'pending_approval' || approvalRequest != null;

  factory ConnectedDeviceActionResult.fromJson(
    Map<String, dynamic> json, {
    String fallbackSessionId = '',
  }) {
    final String status = (json['status'] as String?) ?? 'ok';
    final bool taintWarning = (json['taint_warning'] as bool?) ?? false;
    final Object? rawDevice = json['device'];
    final ConnectedDevice? device = rawDevice is Map<String, dynamic>
        ? ConnectedDevice.fromJson(rawDevice)
        : null;
    final Object? rawApproval = json['approval_request'];
    ApprovalRequestInfo? approval = rawApproval is Map<String, dynamic>
        ? ApprovalRequestInfo.fromJson(rawApproval)
        : null;
    if (approval != null) {
      if (approval.sessionId.isEmpty && fallbackSessionId.isNotEmpty) {
        approval = approval.copyWith(sessionId: fallbackSessionId);
      }
      if (taintWarning && !approval.hasTaintWarning) {
        approval = approval.copyWith(
          taintSource: 'untrusted_external_content',
        );
      }
    }
    return ConnectedDeviceActionResult(
      status: status,
      device: device,
      approvalRequest: approval,
      taintWarning: taintWarning || (approval?.hasTaintWarning ?? false),
    );
  }
}

class ChatMessage {
  const ChatMessage({
    required this.id,
    required this.role,
    required this.text,
    this.isStreaming = false,
    this.toolCalls = const <ToolCallInfo>[],
    this.citations = const <CitationInfo>[],
    this.approvalRequest,
    this.isError = false,
  });

  final String id;
  final String role;
  final String text;
  final bool isStreaming;
  final List<ToolCallInfo> toolCalls;
  final List<CitationInfo> citations;
  final ApprovalRequestInfo? approvalRequest;
  final bool isError;

  ChatMessage copyWith({
    String? text,
    bool? isStreaming,
    List<ToolCallInfo>? toolCalls,
    List<CitationInfo>? citations,
    ApprovalRequestInfo? approvalRequest,
    bool? isError,
  }) {
    return ChatMessage(
      id: id,
      role: role,
      text: text ?? this.text,
      isStreaming: isStreaming ?? this.isStreaming,
      toolCalls: toolCalls ?? this.toolCalls,
      citations: citations ?? this.citations,
      approvalRequest: approvalRequest ?? this.approvalRequest,
      isError: isError ?? this.isError,
    );
  }
}

sealed class ChatStreamEvent {
  const ChatStreamEvent();
}

class ChatTokenEvent extends ChatStreamEvent {
  const ChatTokenEvent(this.text);

  final String text;
}

class ChatToolCallEvent extends ChatStreamEvent {
  const ChatToolCallEvent(this.toolCall);

  final ToolCallInfo toolCall;
}

class ChatApprovalRequiredEvent extends ChatStreamEvent {
  const ChatApprovalRequiredEvent(this.approval);

  final ApprovalRequestInfo approval;
}

class ChatDoneEvent extends ChatStreamEvent {
  const ChatDoneEvent({
    required this.sessionId,
    required this.status,
    required this.executionMode,
    required this.toolCalls,
    required this.citations,
  });

  final String sessionId;
  final String status;
  final String executionMode;
  final List<ToolCallInfo> toolCalls;
  final List<CitationInfo> citations;
}

class ChatErrorEvent extends ChatStreamEvent {
  const ChatErrorEvent(this.message);

  final String message;
}

class SessionSummary {
  const SessionSummary({
    required this.sessionId,
    required this.title,
    required this.summary,
    required this.turnCount,
    required this.createdAt,
    required this.updatedAt,
  });

  final String sessionId;
  final String title;
  final String summary;
  final int turnCount;
  final String createdAt;
  final String updatedAt;

  factory SessionSummary.fromJson(Map<String, dynamic> json) {
    return SessionSummary(
      sessionId: (json['session_id'] as String?) ?? '',
      title: (json['title'] as String?) ?? '',
      summary: (json['summary'] as String?) ?? '',
      turnCount: (json['turn_count'] as int?) ?? 0,
      createdAt: (json['created_at'] as String?) ?? '',
      updatedAt: (json['updated_at'] as String?) ?? '',
    );
  }
}

class SessionDetail {
  const SessionDetail({
    required this.summary,
    required this.messages,
  });

  final SessionSummary summary;
  final List<ChatMessage> messages;

  factory SessionDetail.fromJson(Map<String, dynamic> json) {
    final SessionSummary summary = SessionSummary.fromJson(json);
    final Object? rawMessages = json['messages'];
    final List<ChatMessage> parsedMessages = <ChatMessage>[];
    if (rawMessages is List<dynamic>) {
      for (int i = 0; i < rawMessages.length; i++) {
        final Object? item = rawMessages[i];
        if (item is Map<String, dynamic>) {
          parsedMessages.add(
            ChatMessage(
              id: '${summary.sessionId}_msg_$i',
              role: (item['role'] as String?) ?? 'assistant',
              text: (item['text'] as String?) ?? '',
            ),
          );
        }
      }
    }
    return SessionDetail(summary: summary, messages: parsedMessages);
  }
}

class TaskItem {
  const TaskItem({
    required this.id,
    required this.title,
    required this.status,
    this.dueDate = '',
    this.createdAt = '',
    this.updatedAt = '',
  });

  final int id;
  final String title;
  final String status;
  final String dueDate;
  final String createdAt;
  final String updatedAt;

  bool get isCompleted => status == 'done';

  factory TaskItem.fromJson(Map<String, dynamic> json) {
    return TaskItem(
      id: (json['id'] as int?) ?? 0,
      title: (json['title'] as String?) ?? '',
      status: (json['status'] as String?) ?? 'pending',
      dueDate: (json['due_date'] as String?) ?? '',
      createdAt: (json['created_at'] as String?) ?? '',
      updatedAt: (json['updated_at'] as String?) ?? '',
    );
  }
}

class DeviceCapabilityDescriptor {
  const DeviceCapabilityDescriptor({
    required this.id,
    required this.title,
    required this.description,
    required this.supportedOnPlatform,
    this.enabled = false,
    this.permissionGranted = false,
    this.riskTier = 'low',
  });

  final String id;
  final String title;
  final String description;
  final bool supportedOnPlatform;
  final bool enabled;
  final bool permissionGranted;
  final String riskTier;

  DeviceCapabilityDescriptor copyWith({
    bool? enabled,
    bool? permissionGranted,
  }) {
    return DeviceCapabilityDescriptor(
      id: id,
      title: title,
      description: description,
      supportedOnPlatform: supportedOnPlatform,
      enabled: enabled ?? this.enabled,
      permissionGranted: permissionGranted ?? this.permissionGranted,
      riskTier: riskTier,
    );
  }

  bool get isActive => supportedOnPlatform && enabled && permissionGranted;

  Map<String, Object?> toJson() => <String, Object?>{
    'id': id,
    'title': title,
    'description': description,
    'supportedOnPlatform': supportedOnPlatform,
    'enabled': enabled,
    'permissionGranted': permissionGranted,
    'riskTier': riskTier,
  };

  factory DeviceCapabilityDescriptor.fromJson(Map<String, dynamic> json) {
    return DeviceCapabilityDescriptor(
      id: (json['id'] as String?) ?? '',
      title: (json['title'] as String?) ?? '',
      description: (json['description'] as String?) ?? '',
      supportedOnPlatform: (json['supportedOnPlatform'] as bool?) ?? false,
      enabled: (json['enabled'] as bool?) ?? false,
      permissionGranted: (json['permissionGranted'] as bool?) ?? false,
      riskTier: (json['riskTier'] as String?) ?? 'low',
    );
  }
}

class CompanionDeviceProfile {
  const CompanionDeviceProfile({
    required this.deviceId,
    required this.deviceName,
    required this.platform,
    this.supportsBackgroundNotificationCollector = false,
    this.backgroundNotificationCollectorEnabled = false,
  });

  final String deviceId;
  final String deviceName;
  final String platform;
  final bool supportsBackgroundNotificationCollector;
  final bool backgroundNotificationCollectorEnabled;

  CompanionDeviceProfile copyWith({
    String? deviceId,
    String? deviceName,
    String? platform,
    bool? supportsBackgroundNotificationCollector,
    bool? backgroundNotificationCollectorEnabled,
  }) {
    return CompanionDeviceProfile(
      deviceId: deviceId ?? this.deviceId,
      deviceName: deviceName ?? this.deviceName,
      platform: platform ?? this.platform,
      supportsBackgroundNotificationCollector:
          supportsBackgroundNotificationCollector ??
          this.supportsBackgroundNotificationCollector,
      backgroundNotificationCollectorEnabled:
          backgroundNotificationCollectorEnabled ??
          this.backgroundNotificationCollectorEnabled,
    );
  }

  Map<String, Object?> toJson() => <String, Object?>{
    'deviceId': deviceId,
    'deviceName': deviceName,
    'platform': platform,
    'supportsBackgroundNotificationCollector':
        supportsBackgroundNotificationCollector,
    'backgroundNotificationCollectorEnabled':
        backgroundNotificationCollectorEnabled,
  };

  factory CompanionDeviceProfile.fromJson(Map<String, dynamic> json) {
    final String rawPlatform = ((json['platform'] as String?) ?? 'android')
        .trim()
        .toLowerCase();
    final String cleanPlatform = rawPlatform == 'ios' ? 'ios' : 'android';
    final bool supportsBg =
        cleanPlatform == 'android' &&
        ((json['supportsBackgroundNotificationCollector'] as bool?) ?? true);
    return CompanionDeviceProfile(
      deviceId: ((json['deviceId'] as String?) ?? 'aegis-companion-default')
          .trim(),
      deviceName: ((json['deviceName'] as String?) ?? 'Aegis Companion').trim(),
      platform: cleanPlatform,
      supportsBackgroundNotificationCollector: supportsBg,
      backgroundNotificationCollectorEnabled:
          supportsBg &&
          ((json['backgroundNotificationCollectorEnabled'] as bool?) ?? false),
    );
  }
}

class BridgeAlertEvent {
  const BridgeAlertEvent({
    required this.bridgeId,
    required this.deviceId,
    required this.severity,
    required this.title,
    required this.message,
    required this.timestamp,
    this.alertId = '',
  });

  final String bridgeId;
  final String deviceId;
  final String severity;
  final String title;
  final String message;
  final String timestamp;
  final String alertId;

  factory BridgeAlertEvent.fromJson(Map<String, dynamic> json) {
    return BridgeAlertEvent(
      bridgeId: (json['bridge_id'] as String?) ?? '',
      deviceId: (json['device_id'] as String?) ?? '',
      severity: (json['severity'] as String?) ?? 'info',
      title: (json['title'] as String?) ?? '',
      message: (json['message'] as String?) ?? '',
      timestamp: (json['timestamp'] as String?) ?? '',
      alertId: (json['alert_id'] as String?) ?? '',
    );
  }
}

class ConnectedDevicesCatalogResult {
  const ConnectedDevicesCatalogResult({
    required this.devices,
    this.canOnboardDevices = false,
  });

  final List<ConnectedDevice> devices;
  final bool canOnboardDevices;

  factory ConnectedDevicesCatalogResult.fromJson(Object? raw) {
    if (raw is Map<String, dynamic>) {
      final Object? rawDevices = raw['devices'];
      final List<ConnectedDevice> parsed = rawDevices is List<dynamic>
          ? rawDevices
                .whereType<Map<String, dynamic>>()
                .map(ConnectedDevice.fromJson)
                .toList(growable: false)
          : const <ConnectedDevice>[];
      return ConnectedDevicesCatalogResult(
        devices: parsed,
        canOnboardDevices: (raw['can_onboard_devices'] as bool?) ?? false,
      );
    }
    if (raw is List<dynamic>) {
      return ConnectedDevicesCatalogResult(
        devices: raw
            .whereType<Map<String, dynamic>>()
            .map(ConnectedDevice.fromJson)
            .toList(growable: false),
        canOnboardDevices: false,
      );
    }
    return const ConnectedDevicesCatalogResult(
      devices: <ConnectedDevice>[],
      canOnboardDevices: false,
    );
  }
}

class OnboardingBridgeInfo {
  const OnboardingBridgeInfo({
    required this.bridgeId,
    required this.bridgeName,
    this.reachable = true,
    this.error,
  });

  final String bridgeId;
  final String bridgeName;
  final bool reachable;
  final String? error;

  factory OnboardingBridgeInfo.fromJson(Map<String, dynamic> json) {
    final String id = ((json['bridge_id'] as String?) ?? '').trim();
    final String name = ((json['bridge_name'] as String?) ?? '').trim();
    final String? err = (json['error'] as String?)?.trim();
    return OnboardingBridgeInfo(
      bridgeId: id,
      bridgeName: name.isNotEmpty ? name : id,
      reachable: (json['reachable'] as bool?) ?? true,
      error: (err != null && err.isNotEmpty) ? err : null,
    );
  }
}

class OnboardingOption {
  const OnboardingOption({
    required this.bridgeId,
    required this.bridgeName,
    required this.handler,
    required this.label,
    this.description = '',
    this.transports = const <String>[],
    this.discovered = false,
    this.flowId,
    this.host,
    this.context = const <String, Object?>{},
  });

  final String bridgeId;
  final String bridgeName;
  final String handler;
  final String label;
  final String description;
  final List<String> transports;
  final bool discovered;
  final String? flowId;
  final String? host;
  final Map<String, Object?> context;

  String get source => discovered ? 'discovered' : 'manual';

  factory OnboardingOption.fromJson(Map<String, dynamic> json) {
    final String bridgeId = ((json['bridge_id'] as String?) ?? '').trim();
    final String rawBridgeName = ((json['bridge_name'] as String?) ?? '').trim();
    final String handler = ((json['handler'] as String?) ?? '').trim();
    final String rawLabel = ((json['label'] as String?) ?? '').trim();
    final Object? rawTransports = json['transports'];
    final List<String> transports = rawTransports is List<dynamic>
        ? rawTransports
              .whereType<String>()
              .map((String s) => s.trim().toLowerCase())
              .where((String s) => s.isNotEmpty)
              .toList(growable: false)
        : const <String>[];
    final String? rawFlowId = (json['flow_id'] as String?)?.trim();
    final String? rawHost = (json['host'] as String?)?.trim();
    final Object? rawCtx = json['context'];
    final Map<String, Object?> ctx = rawCtx is Map<Object?, Object?>
        ? Map<String, Object?>.unmodifiable(<String, Object?>{
            for (final MapEntry<Object?, Object?> e in rawCtx.entries)
              if (e.key is String) e.key as String: e.value,
          })
        : const <String, Object?>{};
    final bool isDiscovered =
        (json['discovered'] as bool?) ??
        (((json['source'] as String?) ?? '').trim().toLowerCase() ==
            'discovered');
    return OnboardingOption(
      bridgeId: bridgeId,
      bridgeName: rawBridgeName.isNotEmpty ? rawBridgeName : bridgeId,
      handler: handler,
      label: rawLabel.isNotEmpty ? rawLabel : handler,
      description: ((json['description'] as String?) ?? '').trim(),
      transports: transports,
      discovered: isDiscovered,
      flowId: (rawFlowId != null && rawFlowId.isNotEmpty) ? rawFlowId : null,
      host: (rawHost != null && rawHost.isNotEmpty) ? rawHost : null,
      context: ctx,
    );
  }
}

class OnboardingOptionsResult {
  const OnboardingOptionsResult({
    this.bridges = const <OnboardingBridgeInfo>[],
    this.options = const <OnboardingOption>[],
  });

  final List<OnboardingBridgeInfo> bridges;
  final List<OnboardingOption> options;

  factory OnboardingOptionsResult.fromJson(Map<String, dynamic> json) {
    final Object? rawBridges = json['bridges'];
    final List<OnboardingBridgeInfo> bridges = rawBridges is List<dynamic>
        ? rawBridges
              .whereType<Map<String, dynamic>>()
              .map(OnboardingBridgeInfo.fromJson)
              .toList(growable: false)
        : const <OnboardingBridgeInfo>[];
    final Object? rawOptions = json['options'];
    final List<OnboardingOption> options = rawOptions is List<dynamic>
        ? rawOptions
              .whereType<Map<String, dynamic>>()
              .map(OnboardingOption.fromJson)
              .toList(growable: false)
        : const <OnboardingOption>[];
    return OnboardingOptionsResult(bridges: bridges, options: options);
  }
}

class OnboardingSelectOption {
  const OnboardingSelectOption({required this.value, required this.label});

  final String value;
  final String label;

  factory OnboardingSelectOption.fromJson(Object? raw) {
    if (raw is Map<Object?, Object?>) {
      final String val = (raw['value'] ?? '').toString().trim();
      final String lbl = (raw['label'] ?? val).toString().trim();
      return OnboardingSelectOption(
        value: val,
        label: lbl.isNotEmpty ? lbl : val,
      );
    }
    final String text = (raw ?? '').toString().trim();
    return OnboardingSelectOption(value: text, label: text);
  }
}

class OnboardingField {
  const OnboardingField({
    required this.name,
    required this.label,
    this.fieldType = 'text',
    this.required = true,
    this.defaultValue,
    this.description = '',
    this.options = const <OnboardingSelectOption>[],
    this.minValue,
    this.maxValue,
  });

  final String name;
  final String label;
  final String fieldType;
  final bool required;
  final Object? defaultValue;
  final String description;
  final List<OnboardingSelectOption> options;
  final num? minValue;
  final num? maxValue;

  factory OnboardingField.fromJson(Map<String, dynamic> json) {
    final String name = ((json['name'] as String?) ?? '').trim();
    final String rawLabel = ((json['label'] as String?) ?? '').trim();
    final Object? rawOptions = json['options'];
    final List<OnboardingSelectOption> parsedOptions = rawOptions is List<dynamic>
        ? rawOptions
              .map(OnboardingSelectOption.fromJson)
              .where((OnboardingSelectOption opt) => opt.value.isNotEmpty)
              .toList(growable: false)
        : const <OnboardingSelectOption>[];
    final Object? rawMin = json['min_value'];
    final Object? rawMax = json['max_value'];
    return OnboardingField(
      name: name,
      label: rawLabel.isNotEmpty ? rawLabel : name,
      fieldType: ((json['field_type'] as String?) ?? 'text')
          .trim()
          .toLowerCase(),
      required: (json['required'] as bool?) ?? true,
      defaultValue: json['default'],
      description: ((json['description'] as String?) ?? '').trim(),
      options: parsedOptions,
      minValue: rawMin is num ? rawMin : null,
      maxValue: rawMax is num ? rawMax : null,
    );
  }
}

class OnboardingMenuOption {
  const OnboardingMenuOption({
    required this.id,
    required this.label,
    this.description = '',
  });

  final String id;
  final String label;
  final String description;

  factory OnboardingMenuOption.fromJson(Map<String, dynamic> json) {
    final String id = ((json['id'] as String?) ?? '').trim();
    final String rawLabel = ((json['label'] as String?) ?? '').trim();
    return OnboardingMenuOption(
      id: id,
      label: rawLabel.isNotEmpty ? rawLabel : id,
      description: ((json['description'] as String?) ?? '').trim(),
    );
  }
}

class OnboardingStep {
  const OnboardingStep({
    this.bridgeId = '',
    required this.flowId,
    required this.handler,
    required this.stepType,
    this.stepId = '',
    this.title = '',
    this.description = '',
    this.fields = const <OnboardingField>[],
    this.menuOptions = const <OnboardingMenuOption>[],
    this.externalUrl,
    this.errors = const <String, String>{},
    this.reason,
    this.entryTitle,
    this.createdDeviceIds = const <String>[],
    this.syncedDevicesCount,
  });

  final String bridgeId;
  final String flowId;
  final String handler;
  final String stepType;
  final String stepId;
  final String title;
  final String description;
  final List<OnboardingField> fields;
  final List<OnboardingMenuOption> menuOptions;
  final String? externalUrl;
  final Map<String, String> errors;
  final String? reason;
  final String? entryTitle;
  final List<String> createdDeviceIds;
  final int? syncedDevicesCount;

  factory OnboardingStep.fromEnvelopeJson(
    Map<String, dynamic> envelope, {
    String fallbackBridgeId = '',
  }) {
    final Object? rawStep = envelope['step'];
    final Map<String, dynamic> stepMap = rawStep is Map<String, dynamic>
        ? rawStep
        : envelope;
    final String bridgeId =
        ((envelope['bridge_id'] as String?) ?? fallbackBridgeId).trim();
    final Object? rawSynced = envelope['synced_devices_count'];
    return OnboardingStep.fromJson(
      stepMap,
      bridgeId: bridgeId,
      syncedDevicesCount: rawSynced is num ? rawSynced.toInt() : null,
    );
  }

  factory OnboardingStep.fromJson(
    Map<String, dynamic> json, {
    String bridgeId = '',
    int? syncedDevicesCount,
  }) {
    final Object? rawFields = json['fields'];
    final List<OnboardingField> fields = rawFields is List<dynamic>
        ? rawFields
              .whereType<Map<String, dynamic>>()
              .map(OnboardingField.fromJson)
              .toList(growable: false)
        : const <OnboardingField>[];
    final Object? rawMenu = json['menu_options'];
    final List<OnboardingMenuOption> menuOptions = rawMenu is List<dynamic>
        ? rawMenu
              .whereType<Map<String, dynamic>>()
              .map(OnboardingMenuOption.fromJson)
              .toList(growable: false)
        : const <OnboardingMenuOption>[];
    final Object? rawErrors = json['errors'];
    final Map<String, String> errors = rawErrors is Map<Object?, Object?>
        ? Map<String, String>.unmodifiable(<String, String>{
            for (final MapEntry<Object?, Object?> e in rawErrors.entries)
              if (e.key is String && e.value != null)
                (e.key as String).trim(): e.value.toString().trim(),
          })
        : const <String, String>{};
    final Object? rawCreated = json['created_device_ids'];
    final List<String> createdIds = rawCreated is List<dynamic>
        ? rawCreated
              .whereType<String>()
              .map((String s) => s.trim())
              .where((String s) => s.isNotEmpty)
              .toList(growable: false)
        : const <String>[];
    final String? rawUrl = (json['external_url'] as String?)?.trim();
    final String? rawReason = (json['reason'] as String?)?.trim();
    final String? rawEntryTitle = (json['entry_title'] as String?)?.trim();
    return OnboardingStep(
      bridgeId: bridgeId,
      flowId: ((json['flow_id'] as String?) ?? '').trim(),
      handler: ((json['handler'] as String?) ?? '').trim(),
      stepType: ((json['step_type'] as String?) ?? '').trim().toLowerCase(),
      stepId: ((json['step_id'] as String?) ?? '').trim(),
      title: ((json['title'] as String?) ?? '').trim(),
      description: ((json['description'] as String?) ?? '').trim(),
      fields: fields,
      menuOptions: menuOptions,
      externalUrl: (rawUrl != null && rawUrl.isNotEmpty) ? rawUrl : null,
      errors: errors,
      reason: (rawReason != null && rawReason.isNotEmpty) ? rawReason : null,
      entryTitle: (rawEntryTitle != null && rawEntryTitle.isNotEmpty)
          ? rawEntryTitle
          : null,
      createdDeviceIds: createdIds,
      syncedDevicesCount: syncedDevicesCount,
    );
  }
}

class OnboardingCandidateMatch {
  const OnboardingCandidateMatch({
    required this.candidateId,
    required this.transport,
    this.name = '',
    required this.matched,
    this.bridgeId,
    this.bridgeName,
    this.handler,
    this.label,
    this.reason = '',
  });

  final String candidateId;
  final String transport;
  final String name;
  final bool matched;
  final String? bridgeId;
  final String? bridgeName;
  final String? handler;
  final String? label;
  final String reason;

  factory OnboardingCandidateMatch.fromJson(Map<String, dynamic> json) {
    final String? rawBridgeId = (json['bridge_id'] as String?)?.trim();
    final String? rawBridgeName = (json['bridge_name'] as String?)?.trim();
    final String? rawHandler = (json['handler'] as String?)?.trim();
    final String? rawLabel = (json['label'] as String?)?.trim();
    return OnboardingCandidateMatch(
      candidateId: ((json['candidate_id'] as String?) ?? '').trim(),
      transport: ((json['transport'] as String?) ?? 'wifi')
          .trim()
          .toLowerCase(),
      name: ((json['name'] as String?) ?? '').trim(),
      matched: (json['matched'] as bool?) ?? false,
      bridgeId: (rawBridgeId != null && rawBridgeId.isNotEmpty)
          ? rawBridgeId
          : null,
      bridgeName: (rawBridgeName != null && rawBridgeName.isNotEmpty)
          ? rawBridgeName
          : null,
      handler: (rawHandler != null && rawHandler.isNotEmpty)
          ? rawHandler
          : null,
      label: (rawLabel != null && rawLabel.isNotEmpty) ? rawLabel : null,
      reason: ((json['reason'] as String?) ?? '').trim(),
    );
  }
}

enum VoicePermissionStatus { granted, denied }

class VoiceTranscriptUpdate {
  const VoiceTranscriptUpdate({
    required this.text,
    required this.isFinal,
  });

  final String text;
  final bool isFinal;
}

enum DeviceLocationStatus {
  ok('ok'),
  permissionDenied('permission_denied'),
  serviceDisabled('service_disabled'),
  unavailable('unavailable');

  const DeviceLocationStatus(this.wireValue);

  final String wireValue;

  static DeviceLocationStatus parse(String? raw) {
    final String normalized = (raw ?? '').trim().toLowerCase();
    for (final DeviceLocationStatus value in DeviceLocationStatus.values) {
      if (value.wireValue == normalized) {
        return value;
      }
    }
    return DeviceLocationStatus.unavailable;
  }
}

class DeviceLocationResult {
  const DeviceLocationResult({
    required this.status,
    this.latitude,
    this.longitude,
    this.localityName,
  });

  final DeviceLocationStatus status;
  final double? latitude;
  final double? longitude;
  final String? localityName;

  bool get isOk =>
      status == DeviceLocationStatus.ok &&
      latitude != null &&
      longitude != null;

  Map<String, Object?> toJson() => <String, Object?>{
    'status': status.wireValue,
    if (latitude != null) 'latitude': latitude,
    if (longitude != null) 'longitude': longitude,
    if (localityName != null) 'locality_name': localityName,
  };

  factory DeviceLocationResult.fromJson(Map<String, dynamic> json) {
    final DeviceLocationStatus parsedStatus = DeviceLocationStatus.parse(
      json['status'] as String?,
    );
    if (parsedStatus != DeviceLocationStatus.ok) {
      return DeviceLocationResult(status: parsedStatus);
    }

    final Object? rawLat = json['latitude'];
    final Object? rawLon = json['longitude'];
    if (rawLat is! num || rawLon is! num) {
      return const DeviceLocationResult(
        status: DeviceLocationStatus.unavailable,
      );
    }
    final double lat = rawLat.toDouble();
    final double lon = rawLon.toDouble();
    if (!lat.isFinite ||
        !lon.isFinite ||
        lat < -90.0 ||
        lat > 90.0 ||
        lon < -180.0 ||
        lon > 180.0) {
      return const DeviceLocationResult(
        status: DeviceLocationStatus.unavailable,
      );
    }

    final String? rawLocality =
        (json['locality_name'] as String?) ?? (json['localityName'] as String?);
    final String? cleanLocality =
        (rawLocality != null && rawLocality.trim().isNotEmpty)
        ? rawLocality.trim()
        : null;

    return DeviceLocationResult(
      status: DeviceLocationStatus.ok,
      latitude: lat,
      longitude: lon,
      localityName: cleanLocality,
    );
  }

  @override
  bool operator ==(Object other) {
    return other is DeviceLocationResult &&
        other.status == status &&
        other.latitude == latitude &&
        other.longitude == longitude &&
        other.localityName == localityName;
  }

  @override
  int get hashCode => Object.hash(status, latitude, longitude, localityName);
}

class WeatherSnapshot {
  const WeatherSnapshot({
    required this.temperatureC,
    required this.apparentTemperatureC,
    required this.humidityPercent,
    required this.windSpeedKmh,
    required this.pressureHpa,
    required this.weatherCode,
    required this.isDay,
    required this.conditionLabel,
    required this.iconKey,
    required this.locationName,
    required this.latitude,
    required this.longitude,
    required this.updatedAt,
    required this.cached,
  });

  final double temperatureC;
  final double apparentTemperatureC;
  final int humidityPercent;
  final double windSpeedKmh;
  final double pressureHpa;
  final int weatherCode;
  final bool isDay;
  final String conditionLabel;
  final String iconKey;
  final String locationName;
  final double latitude;
  final double longitude;
  final String updatedAt;
  final bool cached;

  static double _requireFiniteDouble(Map<String, dynamic> json, String key) {
    final Object? raw = json[key];
    if (raw is! num) {
      throw FormatException('Invalid numeric weather field: $key');
    }
    final double val = raw.toDouble();
    if (!val.isFinite) {
      throw FormatException('Non-finite numeric weather field: $key');
    }
    return val;
  }

  factory WeatherSnapshot.fromJson(Map<String, dynamic> json) {
    final double temperatureC = _requireFiniteDouble(json, 'temperature_c');
    final double apparentTemperatureC = _requireFiniteDouble(
      json,
      'apparent_temperature_c',
    );
    final double humidityRaw = _requireFiniteDouble(json, 'humidity_percent');
    final double windSpeedKmh = _requireFiniteDouble(json, 'wind_speed_kmh');
    final double pressureHpa = _requireFiniteDouble(json, 'pressure_hpa');
    final double weatherCodeRaw = _requireFiniteDouble(json, 'weather_code');
    final double latitude = _requireFiniteDouble(json, 'latitude');
    final double longitude = _requireFiniteDouble(json, 'longitude');
    final Object? rawIsDay = json['is_day'];
    final bool isDay = rawIsDay is bool
        ? rawIsDay
        : (rawIsDay is num ? rawIsDay != 0 : true);

    return WeatherSnapshot(
      temperatureC: temperatureC,
      apparentTemperatureC: apparentTemperatureC,
      humidityPercent: humidityRaw.round().clamp(0, 100),
      windSpeedKmh: windSpeedKmh,
      pressureHpa: pressureHpa,
      weatherCode: weatherCodeRaw.round(),
      isDay: isDay,
      conditionLabel: ((json['condition_label'] as String?) ?? '').trim(),
      iconKey: ((json['icon_key'] as String?) ?? 'cloudy').trim(),
      locationName: ((json['location_name'] as String?) ?? '').trim(),
      latitude: latitude,
      longitude: longitude,
      updatedAt: ((json['updated_at'] as String?) ?? '').trim(),
      cached: (json['cached'] as bool?) ?? false,
    );
  }

  @override
  bool operator ==(Object other) {
    return other is WeatherSnapshot &&
        other.temperatureC == temperatureC &&
        other.apparentTemperatureC == apparentTemperatureC &&
        other.humidityPercent == humidityPercent &&
        other.windSpeedKmh == windSpeedKmh &&
        other.pressureHpa == pressureHpa &&
        other.weatherCode == weatherCode &&
        other.isDay == isDay &&
        other.conditionLabel == conditionLabel &&
        other.iconKey == iconKey &&
        other.locationName == locationName &&
        other.latitude == latitude &&
        other.longitude == longitude &&
        other.updatedAt == updatedAt &&
        other.cached == cached;
  }

  @override
  int get hashCode => Object.hash(
    temperatureC,
    apparentTemperatureC,
    humidityPercent,
    windSpeedKmh,
    pressureHpa,
    weatherCode,
    isDay,
    conditionLabel,
    iconKey,
    locationName,
    latitude,
    longitude,
    updatedAt,
    cached,
  );
}
