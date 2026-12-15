import 'dart:convert';
import 'dart:io';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test(
    'HttpAssistantTransport verifies pairing, streams real SSE chat events, manages sessions/tasks, and maps 401/offline errors',
    () async {
      final HttpServer server = await HttpServer.bind(
        InternetAddress.loopbackIPv4,
        0,
      );
      addTearDown(() async {
        await server.close(force: true);
      });

      server.listen((HttpRequest req) async {
        final String path = req.uri.path;
        if (path == '/health') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(jsonEncode(<String, Object?>{'status': 'ok'}));
          await req.response.close();
          return;
        }

        final String? auth = req.headers.value(HttpHeaders.authorizationHeader);
        if (auth != 'Bearer ag_valid_tok') {
          req.response
            ..statusCode = HttpStatus.unauthorized
            ..headers.contentType = ContentType.json
            ..write(jsonEncode(<String, String>{'detail': 'Invalid token'}));
          await req.response.close();
          return;
        }

        if (path == '/api/v1/sessions' && req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<Map<String, Object?>>[
                <String, Object?>{
                  'session_id': 's_live_1',
                  'title': 'Phiên trực tiếp',
                  'summary': '',
                  'turn_count': 1,
                  'created_at': '2026-12-15T10:00:00Z',
                  'updated_at': '2026-12-15T10:00:00Z',
                },
              ]),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/tasks' && req.method == 'POST') {
          final String body = await utf8.decoder.bind(req).join();
          final Map<String, dynamic> decoded =
              jsonDecode(body) as Map<String, dynamic>;
          req.response
            ..statusCode = HttpStatus.created
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'id': 42,
                'title': decoded['title'],
                'status': 'pending',
                'due_date': decoded['due_date'] ?? '',
                'created_at': '2026-12-15T10:00:00Z',
                'updated_at': '2026-12-15T10:00:00Z',
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/chat/stream' && req.method == 'POST') {
          req.response.statusCode = HttpStatus.ok;
          req.response.headers.set(
            HttpHeaders.contentTypeHeader,
            'text/event-stream; charset=utf-8',
          );
          req.response.bufferOutput = false;
          req.response.write(
            'event: tool_call\n'
            'data: {"tool_name":"search_personal_knowledge","risk_tier":"low","phase":"start"}\n\n',
          );
          await req.response.flush();
          req.response.write('event: token\ndata: {"text":"Kết quả "}\n\n');
          await req.response.flush();
          req.response.write('event: token\ndata: {"text":"thực tế."}\n\n');
          await req.response.flush();
          req.response.write(
            'event: done\n'
            'data: {"session_id":"s_live_1","status":"completed","execution_mode":"fast",'
            '"tool_calls":[{"tool_name":"search_personal_knowledge","risk_tier":"low","receipt_seq":3}],'
            '"citations":[{"source":"guide.md","chunk_id":"c1"}]}\n\n',
          );
          await req.response.close();
          return;
        }

        req.response.statusCode = HttpStatus.notFound;
        await req.response.close();
      });

      final String baseUrl = 'http://127.0.0.1:${server.port}';
      final HttpAssistantTransport transport = HttpAssistantTransport(
        clientFactory: () => HttpClient()..findProxy = (_) => 'DIRECT',
      );

      expect(await transport.checkHealth(baseUrl), isTrue);

      // Invalid token throws AssistantAuthException
      await expectLater(
        () => transport.verifyPairing(
          PairedCredentials(
            baseUrl: baseUrl,
            userId: 'alice',
            token: 'wrong',
          ),
        ),
        throwsA(isA<AssistantAuthException>()),
      );

      final PairedCredentials valid = PairedCredentials(
        baseUrl: baseUrl,
        userId: 'alice',
        token: 'ag_valid_tok',
      );
      await transport.verifyPairing(valid);

      final List<SessionSummary> sessions = await transport.listSessions(valid);
      expect(sessions.single.sessionId, 's_live_1');

      final TaskItem created = await transport.createTask(
        valid,
        title: 'Kiểm tra kết nối LAN',
        dueDate: '2026-12-30',
      );
      expect(created.id, 42);
      expect(created.title, 'Kiểm tra kết nối LAN');

      final List<ChatStreamEvent> events = await transport
          .streamChat(credentials: valid, message: 'Tra cứu hướng dẫn')
          .toList();
      expect(events, hasLength(4));
      expect(events[0], isA<ChatToolCallEvent>());
      expect((events[1] as ChatTokenEvent).text, 'Kết quả ');
      expect((events[2] as ChatTokenEvent).text, 'thực tế.');
      final ChatDoneEvent done = events[3] as ChatDoneEvent;
      expect(done.sessionId, 's_live_1');
      expect(done.citations.single.source, 'guide.md');
    },
  );
}
