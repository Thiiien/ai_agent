import 'dart:async';
import 'dart:convert';

import 'package:aegis_companion/companion_core/companion_core.dart';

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
  int _nextTaskId = 1;
  int _nextSessionSeq = 1;

  void _checkOnlineAndAuth(PairedCredentials credentials) {
    if (isOffline) {
      throw const AssistantOfflineException(
        'Assistant Core đang tạm thời ngoại tuyến.',
      );
    }
    final String? expected = _validTokensByUser[credentials.userId];
    if (expected == null || expected != credentials.token) {
      throw const AssistantAuthException();
    }
  }

  @override
  Future<void> verifyPairing(PairedCredentials credentials) async {
    _checkOnlineAndAuth(credentials);
  }

  @override
  Future<bool> checkHealth(String baseUrl) async => !isOffline;

  @override
  Stream<ChatStreamEvent> streamChat({
    required PairedCredentials credentials,
    required String message,
    String? sessionId,
    String mode = 'auto',
  }) async* {
    _checkOnlineAndAuth(credentials);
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
