import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:aegis_companion/companion_core/models.dart';
import 'package:aegis_companion/companion_core/ports.dart';
import 'package:aegis_companion/companion_core/sse_parser.dart';

class HttpAssistantTransport implements AssistantTransportPort {
  HttpAssistantTransport({
    HttpClient Function()? clientFactory,
    this.requestTimeout = const Duration(seconds: 12),
  }) : _clientFactory = clientFactory ?? HttpClient.new;

  final HttpClient Function() _clientFactory;
  final Duration requestTimeout;

  Uri _resolve(String baseUrl, String path) {
    final String cleanBase = QrPairingPayload.normalizeBaseUrl(baseUrl);
    return Uri.parse('$cleanBase$path');
  }

  Future<Object?> _requestJson({
    required String method,
    required Uri uri,
    String? bearerToken,
    Map<String, Object?>? body,
  }) async {
    final HttpClient client = _clientFactory();
    client.connectionTimeout = requestTimeout;
    try {
      final HttpClientRequest request = await client
          .openUrl(method, uri)
          .timeout(requestTimeout);
      request.headers.set(HttpHeaders.acceptHeader, 'application/json');
      if (bearerToken != null && bearerToken.isNotEmpty) {
        request.headers.set(
          HttpHeaders.authorizationHeader,
          'Bearer $bearerToken',
        );
      }
      if (body != null) {
        final List<int> encoded = utf8.encode(jsonEncode(body));
        request.headers.contentType = ContentType.json;
        request.contentLength = encoded.length;
        request.add(encoded);
      }
      final HttpClientResponse response = await request.close().timeout(
        requestTimeout,
      );
      final String responseBody = await response
          .transform(utf8.decoder)
          .join()
          .timeout(requestTimeout);
      final int status = response.statusCode;
      if (status == HttpStatus.unauthorized || status == HttpStatus.forbidden) {
        throw const AssistantAuthException();
      }
      if (status < 200 || status >= 300) {
        throw AssistantApiException(status, responseBody);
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
      throw const AssistantOfflineException(
        'Quá thời gian chờ phản hồi từ Assistant Core.',
      );
    } finally {
      client.close(force: false);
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
  Stream<ChatStreamEvent> streamChat({
    required PairedCredentials credentials,
    required String message,
    String? sessionId,
    String mode = 'auto',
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
        throw const AssistantAuthException();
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
}
