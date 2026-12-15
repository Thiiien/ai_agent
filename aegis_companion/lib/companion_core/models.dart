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
  });

  final String approvalId;
  final String sessionId;
  final String toolName;
  final Map<String, Object?> arguments;
  final String riskTier;
  final String expiresAt;
  final String? taintSource;

  factory ApprovalRequestInfo.fromJson(Map<String, dynamic> json) {
    final Object? rawArgs = json['arguments'];
    final Map<String, Object?> args = rawArgs is Map<String, dynamic>
        ? Map<String, Object?>.from(rawArgs)
        : <String, Object?>{};
    return ApprovalRequestInfo(
      approvalId: (json['approval_id'] as String?) ?? '',
      sessionId: (json['session_id'] as String?) ?? '',
      toolName: (json['tool_name'] as String?) ?? '',
      arguments: args,
      riskTier: (json['risk_tier'] as String?) ?? 'high',
      expiresAt: (json['expires_at'] as String?) ?? '',
      taintSource: json['taint_source'] as String?,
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

enum VoicePermissionStatus { granted, denied }

class VoiceTranscriptUpdate {
  const VoiceTranscriptUpdate({
    required this.text,
    required this.isFinal,
  });

  final String text;
  final bool isFinal;
}
