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
  final List<ConnectedDevice> connectedDevices = <ConnectedDevice>[];
  bool canOnboardDevices = false;
  final List<OnboardingBridgeInfo> onboardingBridges = <OnboardingBridgeInfo>[];
  final List<OnboardingOption> onboardingOptions = <OnboardingOption>[];
  List<OnboardingCandidateMatch> Function(List<Map<String, Object?>> candidates)?
  onboardingCandidateMatcher;
  Future<OnboardingStep> Function({
    required String bridgeId,
    required String handler,
    String? flowId,
    required Map<String, Object?> discoveryData,
  })?
  startOnboardingHandler;
  Future<OnboardingStep> Function({
    required String bridgeId,
    required String flowId,
    required Map<String, Object?> userInput,
    String? nextStepId,
  })?
  submitOnboardingHandler;
  final List<Map<String, Object?>> recordedMatchRequests =
      <Map<String, Object?>>[];
  final List<Map<String, Object?>> recordedOnboardingStarts =
      <Map<String, Object?>>[];
  final List<Map<String, Object?>> recordedOnboardingSubmissions =
      <Map<String, Object?>>[];
  final List<Map<String, Object?>> recordedOnboardingCancellations =
      <Map<String, Object?>>[];
  String? onboardingErrorOverride;
  final Map<String, List<DeviceSchedule>> schedulesByDeviceId =
      <String, List<DeviceSchedule>>{};
  final List<BridgeAlertEvent> deviceAlerts = <BridgeAlertEvent>[];
  final List<ApprovalRequestInfo> pendingApprovals = <ApprovalRequestInfo>[];
  final Set<String> taintedSessionIds = <String>{};
  final List<Map<String, Object?>> executedDeviceActions =
      <Map<String, Object?>>[];
  final List<Map<String, Object?>> recordedApprovalDecisions =
      <Map<String, Object?>>[];
  final List<Map<String, Object?>> registeredDevices = <Map<String, Object?>>[];
  final List<Map<String, Object?>> sentRealtimeFrames =
      <Map<String, Object?>>[];
  final Set<String> revokedDeviceIds = <String>{};
  String? lastChatCompanionDeviceId;
  String? lastDeviceActionCompanionDeviceId;
  String? lastApprovalCompanionDeviceId;
  String? lastScheduleCompanionDeviceId;
  String? scheduleErrorOverride;
  WeatherSnapshot? weatherSnapshot;
  Object? weatherError;
  final List<Map<String, Object?>> recordedWeatherRequests =
      <Map<String, Object?>>[];

  _FakeCompanionRealtimeSession? _activeRealtime;
  final Map<String, Completer<Map<String, Object?>>> _pendingActions =
      <String, Completer<Map<String, Object?>>>{};

  bool get hasOpenRealtimeSession =>
      _activeRealtime != null && !_activeRealtime!.isClosed;

  int _nextTaskId = 1;
  int _nextSessionSeq = 1;
  int _nextApprovalSeq = 1;
  int _nextScheduleSeq = 1;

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

  int closeCalls = 0;

  @override
  void close() {
    closeCalls += 1;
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
      } else if (event is ChatApprovalRequiredEvent) {
        final ApprovalRequestInfo normalized = event.approval.sessionId.isEmpty
            ? event.approval.copyWith(sessionId: resolvedSessionId)
            : event.approval;
        pendingApprovals.removeWhere(
          (ApprovalRequestInfo a) => a.approvalId == normalized.approvalId,
        );
        pendingApprovals.insert(0, normalized);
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

  ConnectedDevice _applyDeviceAction(
    ConnectedDevice target, {
    required String action,
    Object? value,
  }) {
    final Map<String, Object?> nextAttrs = Map<String, Object?>.from(
      target.attributes,
    );
    String nextState = target.state;
    switch (action) {
      case 'turn_on':
        if (nextAttrs.containsKey('locked')) {
          nextState = 'unlocked';
          nextAttrs['locked'] = false;
        } else {
          nextState = 'on';
          nextAttrs['value'] = true;
        }
      case 'turn_off':
        if (nextAttrs.containsKey('locked')) {
          nextState = 'locked';
          nextAttrs['locked'] = true;
        } else {
          nextState = 'off';
          nextAttrs['value'] = false;
        }
      case 'set_value':
        nextState = value.toString();
        nextAttrs['value'] = value;
      case 'trigger':
        nextState = 'triggered';
        nextAttrs['last_triggered_at'] = '2026-12-15T12:00:00Z';
    }
    return target.copyWith(state: nextState, attributes: nextAttrs);
  }

  @override
  Future<List<ConnectedDevice>> listConnectedDevices(
    PairedCredentials credentials,
  ) async {
    _checkOnlineAndAuth(credentials);
    return List<ConnectedDevice>.unmodifiable(connectedDevices);
  }

  @override
  Future<ConnectedDevicesCatalogResult> listConnectedDevicesCatalog(
    PairedCredentials credentials,
  ) async {
    final List<ConnectedDevice> devices = await listConnectedDevices(
      credentials,
    );
    return ConnectedDevicesCatalogResult(
      devices: devices,
      canOnboardDevices: canOnboardDevices,
    );
  }

  @override
  Future<OnboardingOptionsResult> listOnboardingOptions(
    PairedCredentials credentials, {
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    if (onboardingErrorOverride != null) {
      throw AssistantApiException(502, onboardingErrorOverride!);
    }
    return OnboardingOptionsResult(
      bridges: List<OnboardingBridgeInfo>.unmodifiable(onboardingBridges),
      options: List<OnboardingOption>.unmodifiable(onboardingOptions),
    );
  }

  @override
  Future<List<OnboardingCandidateMatch>> matchOnboardingCandidates(
    PairedCredentials credentials, {
    required List<Map<String, Object?>> candidates,
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    recordedMatchRequests.add(<String, Object?>{
      'candidates': candidates,
      'companion_device_id': companionDeviceId,
    });
    if (onboardingCandidateMatcher != null) {
      return onboardingCandidateMatcher!(candidates);
    }
    return candidates
        .map(
          (Map<String, Object?> c) => OnboardingCandidateMatch(
            candidateId: (c['candidate_id'] as String?) ?? '',
            transport: (c['transport'] as String?) ?? 'wifi',
            name: (c['name'] as String?) ?? '',
            matched: false,
            reason:
                (c['transport'] == 'bluetooth')
                    ? 'No registered Bluetooth-capable Device Bridge matches this BLE advertisement'
                    : 'No registered onboarding-capable Device Bridge matches this Wi-Fi candidate',
          ),
        )
        .toList(growable: false);
  }

  @override
  Future<OnboardingStep> startOnboardingFlow(
    PairedCredentials credentials, {
    required String bridgeId,
    required String handler,
    String? flowId,
    Map<String, Object?> discoveryData = const <String, Object?>{},
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    if (onboardingErrorOverride != null) {
      throw AssistantApiException(502, onboardingErrorOverride!);
    }
    recordedOnboardingStarts.add(<String, Object?>{
      'bridge_id': bridgeId,
      'handler': handler,
      'flow_id': flowId,
      'discovery_data': discoveryData,
      'companion_device_id': companionDeviceId,
    });
    if (startOnboardingHandler != null) {
      return startOnboardingHandler!(
        bridgeId: bridgeId,
        handler: handler,
        flowId: flowId,
        discoveryData: discoveryData,
      );
    }
    return OnboardingStep(
      bridgeId: bridgeId,
      flowId: flowId ?? 'fake_flow_${recordedOnboardingStarts.length}',
      handler: handler,
      stepType: 'form',
      stepId: 'user',
      title: 'Kết nối $handler',
      fields: <OnboardingField>[
        OnboardingField(
          name: 'host',
          label: 'Địa chỉ thiết bị',
          fieldType: 'text',
          required: true,
          defaultValue: discoveryData['host'],
        ),
      ],
    );
  }

  @override
  Future<OnboardingStep> submitOnboardingStep(
    PairedCredentials credentials, {
    required String bridgeId,
    required String flowId,
    Map<String, Object?> userInput = const <String, Object?>{},
    String? nextStepId,
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    if (onboardingErrorOverride != null) {
      throw AssistantApiException(502, onboardingErrorOverride!);
    }
    recordedOnboardingSubmissions.add(<String, Object?>{
      'bridge_id': bridgeId,
      'flow_id': flowId,
      'user_input': userInput,
      'next_step_id': nextStepId,
      'companion_device_id': companionDeviceId,
    });
    if (submitOnboardingHandler != null) {
      return submitOnboardingHandler!(
        bridgeId: bridgeId,
        flowId: flowId,
        userInput: userInput,
        nextStepId: nextStepId,
      );
    }
    return OnboardingStep(
      bridgeId: bridgeId,
      flowId: flowId,
      handler: 'generic',
      stepType: 'create_entry',
      title: 'Hoàn tất kết nối',
      entryTitle: 'Thiết bị mới',
      syncedDevicesCount: connectedDevices.length,
    );
  }

  @override
  Future<void> cancelOnboardingFlow(
    PairedCredentials credentials, {
    required String bridgeId,
    required String flowId,
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    recordedOnboardingCancellations.add(<String, Object?>{
      'bridge_id': bridgeId,
      'flow_id': flowId,
      'companion_device_id': companionDeviceId,
    });
  }

  @override
  Future<List<BridgeAlertEvent>> listDeviceAlerts(
    PairedCredentials credentials, {
    int limit = 50,
  }) async {
    _checkOnlineAndAuth(credentials);
    return List<BridgeAlertEvent>.unmodifiable(
      deviceAlerts.length > limit
          ? deviceAlerts.sublist(0, limit)
          : deviceAlerts,
    );
  }

  @override
  Future<ConnectedDeviceActionResult> executeConnectedDeviceAction(
    PairedCredentials credentials, {
    required String deviceId,
    required String action,
    Object? value,
    String? sessionId,
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    lastDeviceActionCompanionDeviceId = companionDeviceId;
    final int idx = connectedDevices.indexWhere(
      (ConnectedDevice d) => d.deviceId == deviceId,
    );
    if (idx < 0) {
      throw const AssistantApiException(404, 'Connected Device not found');
    }
    final ConnectedDevice target = connectedDevices[idx];
    if (target.controlType == 'sensor') {
      throw const AssistantApiException(
        400,
        'Read-only sensor Connected Device does not accept control actions',
      );
    }

    final String cleanSession = (sessionId != null && sessionId.isNotEmpty)
        ? sessionId
        : 'device_sess_${_nextApprovalSeq}';
    final bool isTainted =
        sessionId != null && taintedSessionIds.contains(sessionId);
    final String effectiveTier = isTainted ? 'high' : target.riskTier;

    if (effectiveTier == 'high') {
      final Map<String, Object?> args = <String, Object?>{
        'device_id': target.deviceId,
        'action': action,
        if (value != null) 'value': value,
      };
      final ApprovalRequestInfo approval = ApprovalRequestInfo(
        approvalId: 'appr_${_nextApprovalSeq++}',
        sessionId: cleanSession,
        toolName: 'control_connected_device',
        arguments: args,
        riskTier: 'high',
        expiresAt: '2026-12-15T12:30:00Z',
        taintSource: isTainted ? 'untrusted_external_content' : null,
      );
      pendingApprovals.insert(0, approval);
      return ConnectedDeviceActionResult(
        status: 'pending_approval',
        approvalRequest: approval,
        taintWarning: isTainted,
      );
    }

    final ConnectedDevice updated = _applyDeviceAction(
      target,
      action: action,
      value: value,
    );
    connectedDevices[idx] = updated;
    executedDeviceActions.add(<String, Object?>{
      'device_id': target.deviceId,
      'action': action,
      'value': value,
    });
    return ConnectedDeviceActionResult(status: 'ok', device: updated);
  }

  ConnectedDevice _requireDevice(String deviceId) {
    final int idx = connectedDevices.indexWhere(
      (ConnectedDevice d) => d.deviceId == deviceId,
    );
    if (idx < 0) {
      throw const AssistantApiException(404, 'Connected Device not found');
    }
    return connectedDevices[idx];
  }

  @override
  Future<DeviceScheduleListResult> listDeviceSchedules(
    PairedCredentials credentials, {
    required String deviceId,
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    lastScheduleCompanionDeviceId = companionDeviceId;
    if (scheduleErrorOverride != null) {
      throw AssistantApiException(502, scheduleErrorOverride!);
    }
    final ConnectedDevice target = _requireDevice(deviceId);
    if (!target.supportsSchedules) {
      return DeviceScheduleListResult(
        deviceId: target.deviceId,
        supportsSchedules: false,
        schedules: const <DeviceSchedule>[],
      );
    }
    final List<DeviceSchedule> items =
        schedulesByDeviceId[target.deviceId] ?? const <DeviceSchedule>[];
    return DeviceScheduleListResult(
      deviceId: target.deviceId,
      supportsSchedules: true,
      schedules: List<DeviceSchedule>.unmodifiable(items),
    );
  }

  @override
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
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    lastScheduleCompanionDeviceId = companionDeviceId;
    if (scheduleErrorOverride != null) {
      throw AssistantApiException(502, scheduleErrorOverride!);
    }
    final ConnectedDevice target = _requireDevice(deviceId);
    if (target.controlType == 'sensor') {
      throw const AssistantApiException(
        400,
        'Thiết bị cảm biến chỉ đọc không hỗ trợ thiết lập lịch điều khiển.',
      );
    }
    if (target.riskTier == 'high') {
      throw const AssistantApiException(
        403,
        'Thiết bị mức rủi ro CAO (HIGH) không cho phép tạo lịch tự chạy vì lý do an ninh vật lý.',
      );
    }
    if (!target.supportsSchedules) {
      throw AssistantApiException(
        501,
        'Device Bridge ${target.bridgeId} chưa hỗ trợ lịch chạy.',
      );
    }
    final DeviceSchedule created = DeviceSchedule(
      scheduleId: 'aegis_sched_${_nextScheduleSeq++}',
      deviceId: target.deviceId,
      label: label.trim(),
      enabled: enabled,
      time: time.trim(),
      repeatMode: repeatMode.trim().toLowerCase(),
      weekdays: List<String>.unmodifiable(weekdays),
      action: action.trim(),
      value: value,
    );
    final List<DeviceSchedule> list = schedulesByDeviceId.putIfAbsent(
      target.deviceId,
      () => <DeviceSchedule>[],
    );
    list.add(created);
    return created;
  }

  @override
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
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    lastScheduleCompanionDeviceId = companionDeviceId;
    if (scheduleErrorOverride != null) {
      throw AssistantApiException(502, scheduleErrorOverride!);
    }
    final ConnectedDevice target = _requireDevice(deviceId);
    if (target.controlType == 'sensor') {
      throw const AssistantApiException(
        400,
        'Thiết bị cảm biến chỉ đọc không hỗ trợ thiết lập lịch điều khiển.',
      );
    }
    final bool isDisableOnly =
        enabled == false &&
        label == null &&
        time == null &&
        repeatMode == null &&
        weekdays == null &&
        action == null &&
        value == null;
    if (target.riskTier == 'high' && !isDisableOnly) {
      throw const AssistantApiException(
        403,
        'Thiết bị mức rủi ro CAO (HIGH) không cho phép bật hoặc chỉnh sửa lịch tự chạy.',
      );
    }
    if (!target.supportsSchedules) {
      throw AssistantApiException(
        501,
        'Device Bridge ${target.bridgeId} chưa hỗ trợ lịch chạy.',
      );
    }
    final List<DeviceSchedule> list =
        schedulesByDeviceId[target.deviceId] ?? <DeviceSchedule>[];
    final int idx = list.indexWhere(
      (DeviceSchedule s) => s.scheduleId == scheduleId,
    );
    if (idx < 0) {
      throw const AssistantApiException(404, 'Device Schedule not found');
    }
    final DeviceSchedule updated = list[idx].copyWith(
      label: label,
      enabled: enabled,
      time: time,
      repeatMode: repeatMode,
      weekdays: weekdays,
      action: action,
      value: value,
    );
    list[idx] = updated;
    return updated;
  }

  @override
  Future<void> deleteDeviceSchedule(
    PairedCredentials credentials, {
    required String deviceId,
    required String scheduleId,
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    lastScheduleCompanionDeviceId = companionDeviceId;
    if (scheduleErrorOverride != null) {
      throw AssistantApiException(502, scheduleErrorOverride!);
    }
    final ConnectedDevice target = _requireDevice(deviceId);
    if (!target.supportsSchedules) {
      throw AssistantApiException(
        501,
        'Device Bridge ${target.bridgeId} chưa hỗ trợ lịch chạy.',
      );
    }
    final List<DeviceSchedule>? list = schedulesByDeviceId[target.deviceId];
    if (list == null) {
      throw const AssistantApiException(404, 'Device Schedule not found');
    }
    final int before = list.length;
    list.removeWhere((DeviceSchedule s) => s.scheduleId == scheduleId);
    if (list.length == before) {
      throw const AssistantApiException(404, 'Device Schedule not found');
    }
  }

  @override
  Future<List<ApprovalRequestInfo>> listPendingApprovals(
    PairedCredentials credentials,
  ) async {
    _checkOnlineAndAuth(credentials);
    return List<ApprovalRequestInfo>.unmodifiable(pendingApprovals);
  }

  @override
  Future<ApprovalDecisionResult> decideApproval(
    PairedCredentials credentials, {
    required String approvalId,
    required String decision,
    String reason = '',
    String? companionDeviceId,
  }) async {
    _checkOnlineAndAuth(credentials, deviceId: companionDeviceId);
    lastApprovalCompanionDeviceId = companionDeviceId;
    final int idx = pendingApprovals.indexWhere(
      (ApprovalRequestInfo a) => a.approvalId == approvalId,
    );
    if (idx < 0) {
      throw const AssistantApiException(404, 'Approval request not found');
    }
    final ApprovalRequestInfo item = pendingApprovals.removeAt(idx);
    recordedApprovalDecisions.add(<String, Object?>{
      'approval_id': approvalId,
      'decision': decision,
      'reason': reason,
      'tool_name': item.toolName,
      'arguments': item.arguments,
      'companion_device_id': companionDeviceId,
    });

    String toolOutput = '';
    if (decision == 'approve' && item.toolName == 'control_connected_device') {
      final String targetDeviceId =
          (item.arguments['device_id'] as String?) ?? '';
      final String action = (item.arguments['action'] as String?) ?? '';
      final Object? value = item.arguments['value'];
      final int devIdx = connectedDevices.indexWhere(
        (ConnectedDevice d) => d.deviceId == targetDeviceId,
      );
      if (devIdx >= 0) {
        final ConnectedDevice updated = _applyDeviceAction(
          connectedDevices[devIdx],
          action: action,
          value: value,
        );
        connectedDevices[devIdx] = updated;
        executedDeviceActions.add(<String, Object?>{
          'device_id': updated.deviceId,
          'action': action,
          'value': value,
          'via_approval': approvalId,
        });
        toolOutput =
            "Đã thực thi '$action' trên '${updated.name}': state=${updated.state}";
      }
    }

    final bool isApproved = decision == 'approve';
    final String reply = isApproved
        ? "Đã phê duyệt và thực thi '${item.toolName}' hoàn tất. $toolOutput"
              .trim()
        : "Đã từ chối thực hiện '${item.toolName}'.";
    return ApprovalDecisionResult(
      approvalId: approvalId,
      sessionId: item.sessionId,
      status: isApproved ? 'approved' : 'rejected',
      toolOutput: toolOutput,
      reply: reply,
      approvalReceiptSeq: 100 + recordedApprovalDecisions.length,
      executionReceiptSeq: isApproved
          ? 200 + recordedApprovalDecisions.length
          : null,
    );
  }

  @override
  Future<WeatherSnapshot?> getCurrentWeather(
    PairedCredentials credentials, {
    required double latitude,
    required double longitude,
    String? locationName,
  }) async {
    recordedWeatherRequests.add(<String, Object?>{
      'latitude': latitude,
      'longitude': longitude,
      'location_name': locationName,
    });
    if (weatherError != null) {
      throw weatherError!;
    }
    if (isOffline) {
      return null;
    }
    return weatherSnapshot;
  }
}
