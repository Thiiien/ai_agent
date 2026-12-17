import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:aegis_companion/companion_core/models.dart';
import 'package:aegis_companion/companion_core/ports.dart';
import 'package:aegis_companion/companion_core/sse_parser.dart';

class _DartIoCompanionRealtimeSession implements CompanionRealtimeSession {
  _DartIoCompanionRealtimeSession({
    required WebSocket socket,
    required HttpClient httpClient,
    Duration? heartbeatInterval,
  }) : _socket = socket,
       _httpClient = httpClient {
    _sub = _socket.listen(
      (Object? raw) {
        if (raw is! String || _incomingController.isClosed) {
          return;
        }
        try {
          final Object? decoded = jsonDecode(raw);
          if (decoded is Map<String, dynamic>) {
            _incomingController.add(Map<String, Object?>.from(decoded));
          }
        } on FormatException {
          // Ignore malformed non-JSON text frame.
        }
      },
      onError: (Object error, StackTrace stackTrace) {
        _heartbeatTimer?.cancel();
        if (!_incomingController.isClosed) {
          _incomingController.addError(error, stackTrace);
          unawaited(_incomingController.close());
        }
      },
      onDone: () {
        _heartbeatTimer?.cancel();
        if (!_incomingController.isClosed) {
          unawaited(_incomingController.close());
        }
      },
      cancelOnError: false,
    );

    if (heartbeatInterval != null && heartbeatInterval > Duration.zero) {
      _heartbeatTimer = Timer.periodic(heartbeatInterval, (_) {
        if (!_closed && _socket.readyState == WebSocket.open) {
          unawaited(sendFrame(const <String, Object?>{'type': 'ping'}));
        }
      });
    }
  }

  final WebSocket _socket;
  final HttpClient _httpClient;
  final StreamController<Map<String, Object?>> _incomingController =
      StreamController<Map<String, Object?>>.broadcast();
  StreamSubscription<Object?>? _sub;
  Timer? _heartbeatTimer;
  bool _closed = false;

  @override
  Stream<Map<String, Object?>> get incomingFrames => _incomingController.stream;

  @override
  Future<void> sendFrame(Map<String, Object?> frame) async {
    if (_closed || _socket.readyState != WebSocket.open) {
      return;
    }
    _socket.add(jsonEncode(frame));
  }

  @override
  Future<void> close() async {
    if (_closed) {
      return;
    }
    _closed = true;
    _heartbeatTimer?.cancel();
    _heartbeatTimer = null;
    await _sub?.cancel();
    _sub = null;
    try {
      await _socket.close(WebSocketStatus.normalClosure);
    } on Object {
      // Ignore close error on already-dropped socket.
    }
    _httpClient.close(force: false);
    if (!_incomingController.isClosed) {
      await _incomingController.close();
    }
  }
}

class HttpAssistantTransport implements AssistantTransportPort {
  HttpAssistantTransport({
    HttpClient Function()? clientFactory,
    this.requestTimeout = const Duration(seconds: 12),
    this.wsHeartbeatInterval = const Duration(seconds: 25),
  }) : _clientFactory = clientFactory ?? HttpClient.new;

  final HttpClient Function() _clientFactory;
  final Duration requestTimeout;
  final Duration? wsHeartbeatInterval;
  HttpClient? _sharedClient;

  HttpClient _acquireSharedClient() {
    final HttpClient? existing = _sharedClient;
    if (existing != null) {
      return existing;
    }
    final HttpClient client = _clientFactory()
      ..connectionTimeout = requestTimeout;
    _sharedClient = client;
    return client;
  }

  @override
  void close() {
    final HttpClient? client = _sharedClient;
    _sharedClient = null;
    client?.close(force: false);
  }

  Uri _resolve(String baseUrl, String path) {
    final String cleanBase = QrPairingPayload.normalizeBaseUrl(baseUrl);
    return Uri.parse('$cleanBase$path');
  }

  Uri _resolveWebSocketUri(
    String baseUrl, {
    required String deviceId,
    required String token,
  }) {
    final Uri httpUri = _resolve(baseUrl, '/api/v1/companion/ws');
    final String wsScheme = httpUri.scheme == 'https' ? 'wss' : 'ws';
    return httpUri.replace(
      scheme: wsScheme,
      queryParameters: <String, String>{
        'device_id': deviceId,
        'token': token,
      },
    );
  }

  String _extractErrorDetail(String responseBody, String fallback) {
    final String trimmed = responseBody.trim();
    if (trimmed.isEmpty) {
      return fallback;
    }
    try {
      final Object? decoded = jsonDecode(trimmed);
      if (decoded is Map<String, dynamic>) {
        final Object? detail =
            decoded['detail'] ?? decoded['error'] ?? decoded['message'];
        if (detail is String && detail.trim().isNotEmpty) {
          return detail.trim();
        }
      }
    } on FormatException {
      // Plain-text response body.
    }
    return trimmed;
  }

  AssistantAuthException _mapAuthException(String responseBody) {
    final String lower = responseBody.toLowerCase();
    if (lower.contains('revoked') || lower.contains('thu hồi')) {
      return const AssistantAuthException(
        'Thiết bị Companion Device đã bị Owner thu hồi quyền truy cập.',
        true,
      );
    }
    return const AssistantAuthException();
  }

  Future<Object?> _requestJson({
    required String method,
    required Uri uri,
    String? bearerToken,
    String? companionDeviceId,
    Map<String, Object?>? body,
  }) async {
    final HttpClient client = _acquireSharedClient();
    HttpClientRequest? request;
    try {
      final HttpClientRequest req = await client
          .openUrl(method, uri)
          .timeout(requestTimeout);
      request = req;
      req.headers.set(HttpHeaders.acceptHeader, 'application/json');
      if (bearerToken != null && bearerToken.isNotEmpty) {
        req.headers.set(
          HttpHeaders.authorizationHeader,
          'Bearer $bearerToken',
        );
      }
      if (companionDeviceId != null && companionDeviceId.trim().isNotEmpty) {
        req.headers.set(
          'X-Companion-Device-Id',
          companionDeviceId.trim(),
        );
      }
      if (body != null) {
        final List<int> encoded = utf8.encode(jsonEncode(body));
        req.headers.contentType = ContentType.json;
        req.contentLength = encoded.length;
        req.add(encoded);
      }
      final HttpClientResponse response = await req.close().timeout(
        requestTimeout,
      );
      final String responseBody = await response
          .transform(utf8.decoder)
          .join()
          .timeout(requestTimeout);
      final int status = response.statusCode;
      if (status == HttpStatus.unauthorized) {
        throw _mapAuthException(responseBody);
      }
      if (status == HttpStatus.forbidden) {
        final String lower = responseBody.toLowerCase();
        if (lower.contains('revoked') || lower.contains('thu hồi')) {
          throw _mapAuthException(responseBody);
        }
        throw AssistantApiException(
          status,
          _extractErrorDetail(
            responseBody,
            'Bạn không có quyền thực hiện thao tác này.',
          ),
        );
      }
      if (status < 200 || status >= 300) {
        throw AssistantApiException(
          status,
          _extractErrorDetail(
            responseBody,
            'Yêu cầu tới Assistant Core thất bại (HTTP $status).',
          ),
        );
      }
      if (responseBody.trim().isEmpty) {
        return null;
      }
      return jsonDecode(responseBody);
    } on SocketException catch (e) {
      throw AssistantOfflineException(e.message);
    } on HttpException catch (e) {
      throw AssistantOfflineException(e.message);
    } on HandshakeException catch (e) {
      throw AssistantOfflineException(e.message);
    } on TimeoutException {
      request?.abort();
      throw const AssistantOfflineException(
        'Quá thời gian chờ phản hồi từ Assistant Core.',
      );
    }
  }

  @override
  Future<void> verifyPairing(PairedCredentials credentials) async {
    await _requestJson(
      method: 'GET',
      uri: _resolve(credentials.baseUrl, '/api/v1/sessions'),
      bearerToken: credentials.token,
    );
  }

  @override
  Future<bool> checkHealth(String baseUrl) async {
    try {
      await _requestJson(
        method: 'GET',
        uri: _resolve(baseUrl, '/health'),
      );
      return true;
    } on AssistantOfflineException {
      return false;
    } on AssistantApiException {
      return false;
    }
  }

  @override
  Future<void> registerCompanionDevice(
    PairedCredentials credentials, {
    required String deviceId,
    required String deviceName,
    required String platform,
    required List<String> capabilities,
  }) async {
    await _requestJson(
      method: 'POST',
      uri: _resolve(credentials.baseUrl, '/api/v1/companion/devices/register'),
      bearerToken: credentials.token,
      body: <String, Object?>{
        'device_id': deviceId,
        'device_name': deviceName,
        'platform': platform,
        'capabilities': capabilities,
      },
    );
  }

  @override
  Future<CompanionRealtimeSession> connectCompanionRealtime(
    PairedCredentials credentials, {
    required String deviceId,
  }) async {
    final HttpClient client = _clientFactory();
    client.connectionTimeout = requestTimeout;
    final Uri wsUri = _resolveWebSocketUri(
      credentials.baseUrl,
      deviceId: deviceId,
      token: credentials.token,
    );
    try {
      // Ownership of `socket` transfers to `_DartIoCompanionRealtimeSession.close()`.
      // ignore: close_sinks
      final WebSocket socket = await WebSocket.connect(
        wsUri.toString(),
        headers: <String, Object>{
          HttpHeaders.authorizationHeader: 'Bearer ${credentials.token}',
        },
        customClient: client,
      ).timeout(requestTimeout);
      return _DartIoCompanionRealtimeSession(
        socket: socket,
        httpClient: client,
        heartbeatInterval: wsHeartbeatInterval,
      );
    } on WebSocketException catch (e) {
      client.close(force: true);
      final String msg = e.message.toLowerCase();
      if (msg.contains('401') || msg.contains('403')) {
        throw _mapAuthException(e.message);
      }
      throw AssistantOfflineException(e.message);
    } on SocketException catch (e) {
      client.close(force: true);
      throw AssistantOfflineException(e.message);
    } on HttpException catch (e) {
      client.close(force: true);
      throw AssistantOfflineException(e.message);
    } on HandshakeException catch (e) {
      client.close(force: true);
      throw AssistantOfflineException(e.message);
    } on TimeoutException {
      client.close(force: true);
      throw const AssistantOfflineException(
        'Quá thời gian kết nối kênh thời gian thực tới Assistant Core.',
      );
    }
  }

  @override
  Stream<ChatStreamEvent> streamChat({
    required PairedCredentials credentials,
    required String message,
    String? sessionId,
    String mode = 'auto',
    String? companionDeviceId,
  }) async* {
    final HttpClient client = _clientFactory();
    client.connectionTimeout = requestTimeout;
    try {
      final HttpClientRequest request = await client
          .postUrl(_resolve(credentials.baseUrl, '/api/v1/chat/stream'))
          .timeout(requestTimeout);
      request.headers.set(HttpHeaders.acceptHeader, 'text/event-stream');
      request.headers.set(
        HttpHeaders.authorizationHeader,
        'Bearer ${credentials.token}',
      );
      if (companionDeviceId != null && companionDeviceId.trim().isNotEmpty) {
        request.headers.set(
          'X-Companion-Device-Id',
          companionDeviceId.trim(),
        );
      }
      request.headers.contentType = ContentType.json;
      final Map<String, Object?> payload = <String, Object?>{
        'message': message,
        'mode': mode,
      };
      if (sessionId != null && sessionId.isNotEmpty) {
        payload['session_id'] = sessionId;
      }
      final List<int> encoded = utf8.encode(jsonEncode(payload));
      request.contentLength = encoded.length;
      request.add(encoded);

      final HttpClientResponse response = await request.close().timeout(
        const Duration(seconds: 60),
      );
      if (response.statusCode == HttpStatus.unauthorized ||
          response.statusCode == HttpStatus.forbidden) {
        final String errText = await response.transform(utf8.decoder).join();
        throw _mapAuthException(errText);
      }
      if (response.statusCode < 200 || response.statusCode >= 300) {
        final String errText = await response.transform(utf8.decoder).join();
        throw AssistantApiException(response.statusCode, errText);
      }

      await for (final ChatStreamEvent event in parseSseByteStream(response)) {
        yield event;
      }
    } on SocketException catch (e) {
      throw AssistantOfflineException(e.message);
    } on HttpException catch (e) {
      throw AssistantOfflineException(e.message);
    } on HandshakeException catch (e) {
      throw AssistantOfflineException(e.message);
    } on TimeoutException {
      throw const AssistantOfflineException(
        'Mất kết nối luồng SSE tới Assistant Core.',
      );
    } finally {
      client.close(force: false);
    }
  }

  @override
  Future<List<SessionSummary>> listSessions(
    PairedCredentials credentials,
  ) async {
    final Object? decoded = await _requestJson(
      method: 'GET',
      uri: _resolve(credentials.baseUrl, '/api/v1/sessions'),
      bearerToken: credentials.token,
    );
    if (decoded is! List<dynamic>) {
      return const <SessionSummary>[];
    }
    return decoded
        .whereType<Map<String, dynamic>>()
        .map(SessionSummary.fromJson)
        .toList();
  }

  @override
  Future<SessionDetail> getSession(
    PairedCredentials credentials,
    String sessionId,
  ) async {
    final Object? decoded = await _requestJson(
      method: 'GET',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/sessions/${Uri.encodeComponent(sessionId)}',
      ),
      bearerToken: credentials.token,
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(500, 'Phản hồi Session không hợp lệ.');
    }
    return SessionDetail.fromJson(decoded);
  }

  @override
  Future<void> deleteSession(
    PairedCredentials credentials,
    String sessionId,
  ) async {
    await _requestJson(
      method: 'DELETE',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/sessions/${Uri.encodeComponent(sessionId)}',
      ),
      bearerToken: credentials.token,
    );
  }

  @override
  Future<List<TaskItem>> listTasks(PairedCredentials credentials) async {
    try {
      final Object? decoded = await _requestJson(
        method: 'GET',
        uri: _resolve(credentials.baseUrl, '/api/v1/tasks'),
        bearerToken: credentials.token,
      );
      if (decoded is! List<dynamic>) {
        return const <TaskItem>[];
      }
      return decoded
          .whereType<Map<String, dynamic>>()
          .map(TaskItem.fromJson)
          .toList();
    } on AssistantApiException catch (e) {
      if (e.statusCode == HttpStatus.notFound) {
        return const <TaskItem>[];
      }
      rethrow;
    }
  }

  @override
  Future<TaskItem> createTask(
    PairedCredentials credentials, {
    required String title,
    String dueDate = '',
  }) async {
    final Object? decoded = await _requestJson(
      method: 'POST',
      uri: _resolve(credentials.baseUrl, '/api/v1/tasks'),
      bearerToken: credentials.token,
      body: <String, Object?>{'title': title, 'due_date': dueDate},
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(500, 'Phản hồi tạo Task không hợp lệ.');
    }
    return TaskItem.fromJson(decoded);
  }

  @override
  Future<TaskItem> updateTaskStatus(
    PairedCredentials credentials, {
    required int taskId,
    required String status,
  }) async {
    final Object? decoded = await _requestJson(
      method: 'PATCH',
      uri: _resolve(credentials.baseUrl, '/api/v1/tasks/$taskId'),
      bearerToken: credentials.token,
      body: <String, Object?>{'status': status},
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi cập nhật Task không hợp lệ.',
      );
    }
    return TaskItem.fromJson(decoded);
  }

  @override
  Future<void> deleteTask(PairedCredentials credentials, int taskId) async {
    await _requestJson(
      method: 'DELETE',
      uri: _resolve(credentials.baseUrl, '/api/v1/tasks/$taskId'),
      bearerToken: credentials.token,
    );
  }

  @override
  Future<ConnectedDevicesCatalogResult> listConnectedDevicesCatalog(
    PairedCredentials credentials,
  ) async {
    try {
      final Object? decoded = await _requestJson(
        method: 'GET',
        uri: _resolve(credentials.baseUrl, '/api/v1/devices/connected'),
        bearerToken: credentials.token,
      );
      return ConnectedDevicesCatalogResult.fromJson(decoded);
    } on AssistantApiException catch (e) {
      if (e.statusCode == HttpStatus.notFound) {
        return const ConnectedDevicesCatalogResult(
          devices: <ConnectedDevice>[],
          canOnboardDevices: false,
        );
      }
      rethrow;
    }
  }

  @override
  Future<List<ConnectedDevice>> listConnectedDevices(
    PairedCredentials credentials,
  ) async {
    final ConnectedDevicesCatalogResult catalog =
        await listConnectedDevicesCatalog(credentials);
    return catalog.devices;
  }

  @override
  Future<OnboardingOptionsResult> listOnboardingOptions(
    PairedCredentials credentials, {
    String? companionDeviceId,
  }) async {
    final Object? decoded = await _requestJson(
      method: 'GET',
      uri: _resolve(credentials.baseUrl, '/api/v1/devices/onboarding/options'),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
    );
    if (decoded is! Map<String, dynamic>) {
      return const OnboardingOptionsResult();
    }
    return OnboardingOptionsResult.fromJson(decoded);
  }

  @override
  Future<List<OnboardingCandidateMatch>> matchOnboardingCandidates(
    PairedCredentials credentials, {
    required List<Map<String, Object?>> candidates,
    String? companionDeviceId,
  }) async {
    final Object? decoded = await _requestJson(
      method: 'POST',
      uri: _resolve(credentials.baseUrl, '/api/v1/devices/onboarding/match'),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
      body: <String, Object?>{'candidates': candidates},
    );
    if (decoded is! Map<String, dynamic>) {
      return const <OnboardingCandidateMatch>[];
    }
    final Object? rawResults = decoded['results'];
    if (rawResults is! List<dynamic>) {
      return const <OnboardingCandidateMatch>[];
    }
    return rawResults
        .whereType<Map<String, dynamic>>()
        .map(OnboardingCandidateMatch.fromJson)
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
    final String encodedBridge = Uri.encodeComponent(bridgeId.trim());
    final Map<String, Object?> payload = <String, Object?>{
      'handler': handler.trim(),
      'discovery_data': discoveryData,
      if (flowId != null && flowId.trim().isNotEmpty) 'flow_id': flowId.trim(),
    };
    final Object? decoded = await _requestJson(
      method: 'POST',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/devices/onboarding/bridges/$encodedBridge/flows',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
      body: payload,
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi khởi tạo quy trình thêm thiết bị không hợp lệ.',
      );
    }
    return OnboardingStep.fromEnvelopeJson(
      decoded,
      fallbackBridgeId: bridgeId.trim(),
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
    final String encodedBridge = Uri.encodeComponent(bridgeId.trim());
    final String encodedFlow = Uri.encodeComponent(flowId.trim());
    final Map<String, Object?> payload = <String, Object?>{
      'user_input': userInput,
      if (nextStepId != null && nextStepId.trim().isNotEmpty)
        'next_step_id': nextStepId.trim(),
    };
    final Object? decoded = await _requestJson(
      method: 'POST',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/devices/onboarding/bridges/$encodedBridge/flows/$encodedFlow',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
      body: payload,
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi bước thêm thiết bị không hợp lệ.',
      );
    }
    return OnboardingStep.fromEnvelopeJson(
      decoded,
      fallbackBridgeId: bridgeId.trim(),
    );
  }

  @override
  Future<void> cancelOnboardingFlow(
    PairedCredentials credentials, {
    required String bridgeId,
    required String flowId,
    String? companionDeviceId,
  }) async {
    final String encodedBridge = Uri.encodeComponent(bridgeId.trim());
    final String encodedFlow = Uri.encodeComponent(flowId.trim());
    await _requestJson(
      method: 'DELETE',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/devices/onboarding/bridges/$encodedBridge/flows/$encodedFlow',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
    );
  }

  @override
  Future<List<BridgeAlertEvent>> listDeviceAlerts(
    PairedCredentials credentials, {
    int limit = 50,
  }) async {
    try {
      final Object? decoded = await _requestJson(
        method: 'GET',
        uri: _resolve(
          credentials.baseUrl,
          '/api/v1/devices/alerts?limit=$limit',
        ),
        bearerToken: credentials.token,
      );
      final Object? rawList = decoded is Map<String, dynamic>
          ? decoded['alerts']
          : decoded;
      if (rawList is! List<dynamic>) {
        return const <BridgeAlertEvent>[];
      }
      return rawList
          .whereType<Map<String, dynamic>>()
          .map(BridgeAlertEvent.fromJson)
          .toList();
    } on AssistantApiException catch (e) {
      if (e.statusCode == HttpStatus.notFound) {
        return const <BridgeAlertEvent>[];
      }
      rethrow;
    }
  }

  String _encodeDeviceId(String deviceId) =>
      Uri.encodeComponent(deviceId.trim()).replaceAll('%3A', ':');

  @override
  Future<ConnectedDeviceActionResult> executeConnectedDeviceAction(
    PairedCredentials credentials, {
    required String deviceId,
    required String action,
    Object? value,
    String? sessionId,
    String? companionDeviceId,
  }) async {
    final String encodedId = _encodeDeviceId(deviceId);
    final Map<String, Object?> payload = <String, Object?>{'action': action};
    if (value != null) {
      payload['value'] = value;
    }
    if (sessionId != null && sessionId.trim().isNotEmpty) {
      payload['session_id'] = sessionId.trim();
    }
    final Object? decoded = await _requestJson(
      method: 'POST',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/devices/connected/$encodedId/action',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
      body: payload,
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi điều khiển Connected Device không hợp lệ.',
      );
    }
    return ConnectedDeviceActionResult.fromJson(
      decoded,
      fallbackSessionId: sessionId?.trim() ?? '',
    );
  }

  @override
  Future<DeviceScheduleListResult> listDeviceSchedules(
    PairedCredentials credentials, {
    required String deviceId,
    String? companionDeviceId,
  }) async {
    final String encodedId = _encodeDeviceId(deviceId);
    final Object? decoded = await _requestJson(
      method: 'GET',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/devices/connected/$encodedId/schedules',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi danh sách Device Schedule không hợp lệ.',
      );
    }
    return DeviceScheduleListResult.fromJson(decoded);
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
    final String encodedId = _encodeDeviceId(deviceId);
    final Map<String, Object?> payload = <String, Object?>{
      'label': label.trim(),
      'enabled': enabled,
      'time': time.trim(),
      'repeat_mode': repeatMode.trim().toLowerCase(),
      'weekdays': weekdays,
      'action': action.trim(),
      if (value != null) 'value': value,
    };
    final Object? decoded = await _requestJson(
      method: 'POST',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/devices/connected/$encodedId/schedules',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
      body: payload,
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi tạo Device Schedule không hợp lệ.',
      );
    }
    final Object? rawSchedule = decoded['schedule'] ?? decoded;
    if (rawSchedule is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi tạo Device Schedule không hợp lệ.',
      );
    }
    return DeviceSchedule.fromJson(rawSchedule);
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
    final String encodedId = _encodeDeviceId(deviceId);
    final String encodedSchedId = Uri.encodeComponent(scheduleId.trim());
    final Map<String, Object?> payload = <String, Object?>{
      if (label != null) 'label': label.trim(),
      if (enabled != null) 'enabled': enabled,
      if (time != null) 'time': time.trim(),
      if (repeatMode != null) 'repeat_mode': repeatMode.trim().toLowerCase(),
      if (weekdays != null) 'weekdays': weekdays,
      if (action != null) 'action': action.trim(),
      if (value != null) 'value': value,
    };
    final Object? decoded = await _requestJson(
      method: 'PATCH',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/devices/connected/$encodedId/schedules/$encodedSchedId',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
      body: payload,
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi cập nhật Device Schedule không hợp lệ.',
      );
    }
    final Object? rawSchedule = decoded['schedule'] ?? decoded;
    if (rawSchedule is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi cập nhật Device Schedule không hợp lệ.',
      );
    }
    return DeviceSchedule.fromJson(rawSchedule);
  }

  @override
  Future<void> deleteDeviceSchedule(
    PairedCredentials credentials, {
    required String deviceId,
    required String scheduleId,
    String? companionDeviceId,
  }) async {
    final String encodedId = _encodeDeviceId(deviceId);
    final String encodedSchedId = Uri.encodeComponent(scheduleId.trim());
    await _requestJson(
      method: 'DELETE',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/devices/connected/$encodedId/schedules/$encodedSchedId',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
    );
  }

  @override
  Future<List<ApprovalRequestInfo>> listPendingApprovals(
    PairedCredentials credentials,
  ) async {
    try {
      final Object? decoded = await _requestJson(
        method: 'GET',
        uri: _resolve(credentials.baseUrl, '/api/v1/approvals/pending'),
        bearerToken: credentials.token,
      );
      if (decoded is! List<dynamic>) {
        return const <ApprovalRequestInfo>[];
      }
      return decoded
          .whereType<Map<String, dynamic>>()
          .map(ApprovalRequestInfo.fromJson)
          .toList();
    } on AssistantApiException catch (e) {
      if (e.statusCode == HttpStatus.notFound) {
        return const <ApprovalRequestInfo>[];
      }
      rethrow;
    }
  }

  @override
  Future<ApprovalDecisionResult> decideApproval(
    PairedCredentials credentials, {
    required String approvalId,
    required String decision,
    String reason = '',
    String? companionDeviceId,
  }) async {
    final Object? decoded = await _requestJson(
      method: 'POST',
      uri: _resolve(
        credentials.baseUrl,
        '/api/v1/approvals/${Uri.encodeComponent(approvalId.trim())}/decide',
      ),
      bearerToken: credentials.token,
      companionDeviceId: companionDeviceId,
      body: <String, Object?>{'decision': decision, 'reason': reason},
    );
    if (decoded is! Map<String, dynamic>) {
      throw const AssistantApiException(
        500,
        'Phản hồi quyết định Approval Request không hợp lệ.',
      );
    }
    return ApprovalDecisionResult.fromJson(decoded);
  }

  @override
  Future<WeatherSnapshot?> getCurrentWeather(
    PairedCredentials credentials, {
    required double latitude,
    required double longitude,
    String? locationName,
  }) async {
    final String cleanLocation = (locationName ?? '').trim();
    final Uri uri = _resolve(credentials.baseUrl, '/api/v1/weather').replace(
      queryParameters: <String, String>{
        'lat': latitude.toString(),
        'lon': longitude.toString(),
        if (cleanLocation.isNotEmpty) 'location': cleanLocation,
      },
    );
    try {
      final Object? decoded = await _requestJson(
        method: 'GET',
        uri: uri,
        bearerToken: credentials.token,
      );
      if (decoded is! Map<String, dynamic>) {
        return null;
      }
      return WeatherSnapshot.fromJson(decoded);
    } on AssistantOfflineException {
      return null;
    } on AssistantApiException {
      return null;
    } on AssistantAuthException {
      return null;
    } on FormatException {
      return null;
    }
  }
}
