import 'dart:async';
import 'dart:convert';

import 'package:aegis_companion/companion_core/companion_core.dart';

class _FakeCompanionRealtimeSession implements CompanionRealtimeSession {
  _FakeCompanionRealtimeSession({
    required this.deviceId,
    required this.onClientFrame,
    required this.onClosed,
  });

  final String deviceId;
  final void Function(Map<String, Object?> frame) onClientFrame;
  final void Function(_FakeCompanionRealtimeSession session) onClosed;
  final StreamController<Map<String, Object?>> _serverToClient =
      StreamController<Map<String, Object?>>.broadcast();
  bool isClosed = false;

  @override
  Stream<Map<String, Object?>> get incomingFrames => _serverToClient.stream;

  @override
  Future<void> sendFrame(Map<String, Object?> frame) async {
    if (isClosed) {
      return;
    }
    onClientFrame(frame);
    if (frame['type'] == 'ping' && !_serverToClient.isClosed) {
      _serverToClient.add(const <String, Object?>{'type': 'pong'});
    }
  }

  void pushServerFrame(Map<String, Object?> frame) {
    if (!isClosed && !_serverToClient.isClosed) {
      _serverToClient.add(frame);
    }
  }

  @override
  Future<void> close() async {
    if (isClosed) {
      return;
    }
    isClosed = true;
    onClosed(this);
    if (!_serverToClient.isClosed) {
      unawaited(_serverToClient.close());
    }
  }
}

class FakeAssistantTransport implements AssistantTransportPort {
  FakeAssistantTransport({
    Map<String, String>? validTokensByUser,
    this.isOffline = false,
  }) : _validTokensByUser = Map<String, String>.from(
         validTokensByUser ?? <String, String>{'alice': 'ag_alice_token_01'},
       );

  final Map<String, String> _validTokensByUser;
  bool isOffline;

  /// Optional custom SSE wire script builder returning raw SSE frames
  /// (`event: ...\ndata: ...\n\n`) so tests exercise the real `parseSseByteStream`!
  Stream<String> Function(String message, String? sessionId)? sseWireBuilder;

  final List<SessionDetail> sessions = <SessionDetail>[];
  final List<TaskItem> tasks = <TaskItem>[];
  final List<Map<String, Object?>> registeredDevices = <Map<String, Object?>>[];
  final List<Map<String, Object?>> sentRealtimeFrames =
      <Map<String, Object?>>[];
  final Set<String> revokedDeviceIds = <String>{};
  String? lastChatCompanionDeviceId;

  _FakeCompanionRealtimeSession? _activeRealtime;
  final Map<String, Completer<Map<String, Object?>>> _pendingActions =
      <String, Completer<Map<String, Object?>>>{};

  bool get hasOpenRealtimeSession =>
      _activeRealtime != null && !_activeRealtime!.isClosed;

  int _nextTaskId = 1;
  int _nextSessionSeq = 1;

  void _checkOnlineAndAuth(
    PairedCredentials credentials, {
    String? deviceId,
  }) {
    if (isOffline) {
      throw const AssistantOfflineException(
        'Assistant Core đang tạm thời ngoại tuyến.',
      );
    }
    final String? expected = _validTokensByUser[credentials.userId];
    if (expected == null || expected != credentials.token) {
      throw const AssistantAuthException();
    }
    if (deviceId != null && revokedDeviceIds.contains(deviceId)) {
      throw const AssistantAuthException(
        'Companion Device has been revoked by Owner',
        true,
      );
    }
  }

  @override
  Future<void> verifyPairing(PairedCredentials credentials) async {
    _checkOnlineAndAuth(credentials);
  }

  @override
  Future<bool> checkHealth(String baseUrl) async => !isOffline;

  @override
  Future<void> registerCompanionDevice(
    PairedCredentials credentials, {
    required String deviceId,
    required String deviceName,
    required String platform,
    required List<String> capabilities,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: deviceId);
    final Map<String, Object?> record = <String, Object?>{
      'user_id': credentials.userId,
      'device_id': deviceId,
      'device_name': deviceName,
      'platform': platform,
      'capabilities': List<String>.from(capabilities),
    };
    final int idx = registeredDevices.indexWhere(
      (Map<String, Object?> d) => d['device_id'] == deviceId,
    );
    if (idx >= 0) {
      registeredDevices[idx] = record;
    } else {
      registeredDevices.add(record);
    }
  }

  @override
  Future<CompanionRealtimeSession> connectCompanionRealtime(
    PairedCredentials credentials, {
    required String deviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: deviceId);
    await _activeRealtime?.close();
    late final _FakeCompanionRealtimeSession session;
    session = _FakeCompanionRealtimeSession(
      deviceId: deviceId,
      onClientFrame: (Map<String, Object?> frame) {
        sentRealtimeFrames.add(Map<String, Object?>.from(frame));
        if (frame['type'] == 'capabilities.sync') {
          final Object? rawCaps = frame['capabilities'];
          if (rawCaps is List<Object?>) {
            final int idx = registeredDevices.indexWhere(
              (Map<String, Object?> d) => d['device_id'] == deviceId,
            );
            if (idx >= 0) {
              registeredDevices[idx]['capabilities'] = rawCaps
                  .whereType<String>()
                  .toList();
            }
          }
        } else if (frame['type'] == 'action.result') {
          final String reqId = (frame['request_id'] as String?) ?? '';
          final Completer<Map<String, Object?>>? pending = _pendingActions
              .remove(reqId);
          if (pending != null && !pending.isCompleted) {
            pending.complete(Map<String, Object?>.from(frame));
          }
        }
      },
      onClosed: (_FakeCompanionRealtimeSession closed) {
        if (identical(_activeRealtime, closed)) {
          _activeRealtime = null;
        }
      },
    );
    _activeRealtime = session;
    return session;
  }

  Future<Map<String, Object?>> simulateServerActionInvoke({
    required String requestId,
    required String action,
    required Map<String, Object?> arguments,
  }) async {
    final _FakeCompanionRealtimeSession? session = _activeRealtime;
    if (session == null || session.isClosed) {
      throw StateError('No active Companion Device realtime session.');
    }
    final Completer<Map<String, Object?>> completer =
        Completer<Map<String, Object?>>();
    _pendingActions[requestId] = completer;
    session.pushServerFrame(<String, Object?>{
      'type': 'action.invoke',
      'request_id': requestId,
      'action': action,
      'arguments': arguments,
    });
    return completer.future.timeout(const Duration(seconds: 5));
  }

  void simulateServerFrame(Map<String, Object?> frame) {
    _activeRealtime?.pushServerFrame(frame);
  }

  Future<void> simulateServerRevoke(String deviceId) async {
    revokedDeviceIds.add(deviceId);
    _activeRealtime?.pushServerFrame(
      const <String, Object?>{'type': 'device.revoked'},
    );
    await Future<void>.delayed(Duration.zero);
    await _activeRealtime?.close();
  }

  Future<void> simulateServerDisconnect() async {
    await _activeRealtime?.close();
  }

  @override
  Stream<ChatStreamEvent> streamChat({
    required PairedCredentials credentials,
    required String message,
    String? sessionId,
    String mode = 'auto',
    String? companionDeviceId,
  }) async* {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    lastChatCompanionDeviceId = companionDeviceId;
    final String resolvedSessionId =
        (sessionId != null && sessionId.isNotEmpty)
        ? sessionId
        : 'sess_${_nextSessionSeq++}';

    final Stream<String> wireFrames;
    if (sseWireBuilder != null) {
      wireFrames = sseWireBuilder!(message, resolvedSessionId);
    } else {
      wireFrames = Stream<String>.fromIterable(<String>[
        'event: token\ndata: ${jsonEncode(<String, String>{'text': 'Chào bạn: '})}\n\n',
        'event: token\ndata: ${jsonEncode(<String, String>{'text': message})}\n\n',
        'event: done\ndata: ${jsonEncode(<String, Object?>{
          'session_id': resolvedSessionId,
          'status': 'completed',
          'execution_mode': 'fast',
          'tool_calls': const <Object?>[],
          'citations': const <Object?>[],
        })}\n\n',
      ]);
    }

    final Stream<List<int>> byteStream = wireFrames.map(
      (String chunk) => utf8.encode(chunk),
    );
    final StringBuffer replyBuf = StringBuffer();
    await for (final ChatStreamEvent event in parseSseByteStream(byteStream)) {
      if (isOffline) {
        throw const AssistantOfflineException(
          'Mất kết nối tới Assistant Core.',
        );
      }
      if (event is ChatTokenEvent) {
        replyBuf.write(event.text);
      }
      yield event;
    }

    // Persist turn into fake session store
    final int existingIdx = sessions.indexWhere(
      (SessionDetail s) => s.summary.sessionId == resolvedSessionId,
    );
    final List<ChatMessage> updatedMessages = existingIdx >= 0
        ? List<ChatMessage>.from(sessions[existingIdx].messages)
        : <ChatMessage>[];
    updatedMessages.add(
      ChatMessage(
        id: '${resolvedSessionId}_u_${updatedMessages.length}',
        role: 'user',
        text: message,
      ),
    );
    updatedMessages.add(
      ChatMessage(
        id: '${resolvedSessionId}_a_${updatedMessages.length}',
        role: 'assistant',
        text: replyBuf.toString(),
      ),
    );
    final SessionDetail updated = SessionDetail(
      summary: SessionSummary(
        sessionId: resolvedSessionId,
        title: existingIdx >= 0 && sessions[existingIdx].summary.title.isNotEmpty
            ? sessions[existingIdx].summary.title
            : message,
        summary: '',
        turnCount: updatedMessages.length ~/ 2,
        createdAt: '2026-12-15T10:00:00Z',
        updatedAt: '2026-12-15T10:00:00Z',
      ),
      messages: updatedMessages,
    );
    if (existingIdx >= 0) {
      sessions[existingIdx] = updated;
    } else {
      sessions.insert(0, updated);
    }
  }

  @override
  Future<List<SessionSummary>> listSessions(
    PairedCredentials credentials,
  ) async {
    _checkOnlineAndAuth(credentials);
    return sessions.map((SessionDetail s) => s.summary).toList();
  }

  @override
  Future<SessionDetail> getSession(
    PairedCredentials credentials,
    String sessionId,
  ) async {
    _checkOnlineAndAuth(credentials);
    return sessions.firstWhere(
      (SessionDetail s) => s.summary.sessionId == sessionId,
      orElse: () => throw const AssistantApiException(404, 'Session not found'),
    );
  }

  @override
  Future<void> deleteSession(
    PairedCredentials credentials,
    String sessionId,
  ) async {
    _checkOnlineAndAuth(credentials);
    sessions.removeWhere((SessionDetail s) => s.summary.sessionId == sessionId);
  }

  @override
  Future<List<TaskItem>> listTasks(PairedCredentials credentials) async {
    _checkOnlineAndAuth(credentials);
    return List<TaskItem>.unmodifiable(tasks);
  }

  @override
  Future<TaskItem> createTask(
    PairedCredentials credentials, {
    required String title,
    String dueDate = '',
  }) async {
    _checkOnlineAndAuth(credentials);
    final TaskItem item = TaskItem(
      id: _nextTaskId++,
      title: title,
      status: 'pending',
      dueDate: dueDate,
      createdAt: '2026-12-15T10:00:00Z',
      updatedAt: '2026-12-15T10:00:00Z',
    );
    tasks.insert(0, item);
    return item;
  }

  @override
  Future<TaskItem> updateTaskStatus(
    PairedCredentials credentials, {
    required int taskId,
    required String status,
  }) async {
    _checkOnlineAndAuth(credentials);
    final int idx = tasks.indexWhere((TaskItem t) => t.id == taskId);
    if (idx < 0) {
      throw const AssistantApiException(404, 'Task not found');
    }
    final TaskItem old = tasks[idx];
    final TaskItem updated = TaskItem(
      id: old.id,
      title: old.title,
      status: status,
      dueDate: old.dueDate,
      createdAt: old.createdAt,
      updatedAt: '2026-12-15T10:01:00Z',
    );
    tasks[idx] = updated;
    return updated;
  }

  @override
  Future<void> deleteTask(PairedCredentials credentials, int taskId) async {
    _checkOnlineAndAuth(credentials);
    tasks.removeWhere((TaskItem t) => t.id == taskId);
  }
}
