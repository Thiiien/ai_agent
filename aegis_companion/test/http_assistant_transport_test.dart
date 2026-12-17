import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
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

  test(
    'HttpAssistantTransport connects real dart:io WebSocket (/api/v1/companion/ws), exchanges heartbeat/capabilities/action frames, attaches X-Companion-Device-Id, and reconnects after socket drop',
    () async {
      final HttpServer server = await HttpServer.bind(
        InternetAddress.loopbackIPv4,
        0,
      );
      addTearDown(() async {
        await server.close(force: true);
      });

      Map<String, dynamic>? registeredBody;
      String? observedChatDeviceId;
      int wsConnectionCount = 0;
      WebSocket? activeServerWs;
      final StreamController<Map<String, dynamic>> serverReceivedFrames =
          StreamController<Map<String, dynamic>>.broadcast();
      Completer<WebSocket> nextWsConnected = Completer<WebSocket>();
      addTearDown(serverReceivedFrames.close);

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
        if (path == '/api/v1/sessions' && req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write('[]');
          await req.response.close();
          return;
        }
        if (path == '/api/v1/tasks' && req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write('[]');
          await req.response.close();
          return;
        }
        if (path == '/api/v1/companion/devices/register' &&
            req.method == 'POST') {
          final String raw = await utf8.decoder.bind(req).join();
          registeredBody = jsonDecode(raw) as Map<String, dynamic>;
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(jsonEncode(registeredBody));
          await req.response.close();
          return;
        }
        if (path == '/api/v1/chat/stream' && req.method == 'POST') {
          observedChatDeviceId = req.headers.value('x-companion-device-id');
          req.response.statusCode = HttpStatus.ok;
          req.response.headers.set(
            HttpHeaders.contentTypeHeader,
            'text/event-stream; charset=utf-8',
          );
          req.response.write(
            'event: token\ndata: {"text":"Đã nhận từ thiết bị."}\n\n'
            'event: done\ndata: {"session_id":"s_ws_1","status":"completed","execution_mode":"fast","tool_calls":[],"citations":[]}\n\n',
          );
          await req.response.close();
          return;
        }
        if (path == '/api/v1/companion/ws' &&
            WebSocketTransformer.isUpgradeRequest(req)) {
          expect(req.uri.queryParameters['device_id'], 'android-live-ws-01');
          expect(req.uri.queryParameters['token'], 'ag_ws_tok');
          final WebSocket ws = await WebSocketTransformer.upgrade(req);
          wsConnectionCount += 1;
          activeServerWs = ws;
          if (!nextWsConnected.isCompleted) {
            nextWsConnected.complete(ws);
          }
          ws.listen((Object? data) {
            if (data is String) {
              final Map<String, dynamic> frame =
                  jsonDecode(data) as Map<String, dynamic>;
              if (!serverReceivedFrames.isClosed) {
                serverReceivedFrames.add(frame);
              }
              if (frame['type'] == 'ping' &&
                  ws.readyState == WebSocket.open) {
                try {
                  ws.add(jsonEncode(<String, String>{'type': 'pong'}));
                } on StateError {
                  // Ignore late ping arriving while server socket is closing.
                }
              }
            }
          });
          return;
        }
        req.response.statusCode = HttpStatus.notFound;
        await req.response.close();
      });

      final String baseUrl = 'http://127.0.0.1:${server.port}';
      final HttpAssistantTransport transport = HttpAssistantTransport(
        clientFactory: () => HttpClient()..findProxy = (_) => 'DIRECT',
        wsHeartbeatInterval: const Duration(milliseconds: 80),
      );

      final InMemoryDeviceCapabilityAdapter capabilities =
          InMemoryDeviceCapabilityAdapter(
            deviceProfile: const CompanionDeviceProfile(
              deviceId: 'android-live-ws-01',
              deviceName: 'Pixel Live WS',
              platform: 'android',
              supportsBackgroundNotificationCollector: true,
              backgroundNotificationCollectorEnabled: false,
            ),
            initialCapabilities: const <DeviceCapabilityDescriptor>[
              DeviceCapabilityDescriptor(
                id: 'notifications.read',
                title: 'Thông báo',
                description: 'Đọc thông báo',
                supportedOnPlatform: true,
                enabled: true,
                permissionGranted: true,
              ),
            ],
            actionHandler:
                (String action, Map<String, Object?> arguments) async =>
                    <String, Object?>{
                      'notifications': <Map<String, Object?>>[
                        <String, Object?>{
                          'title': 'OTP Bank',
                          'text': 'Your verification code: 654321',
                        },
                      ],
                    },
          );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(
          initialCredentials: PairedCredentials(
            baseUrl: baseUrl,
            userId: 'alice',
            token: 'ag_ws_tok',
          ),
        ),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: capabilities,
        qrScanner: InMemoryQrScanner(),
        reconnectBaseDelay: const Duration(milliseconds: 60),
      );
      addTearDown(controller.dispose);

      await controller.initialize();
      // ignore: close_sinks
      final WebSocket firstWs = await nextWsConnected.future.timeout(
        const Duration(seconds: 3),
      );
      expect(registeredBody?['device_id'], 'android-live-ws-01');
      expect(wsConnectionCount, 1);

      // Wait for at least one automatic heartbeat ping -> pong
      await serverReceivedFrames.stream
          .firstWhere((Map<String, dynamic> f) => f['type'] == 'ping')
          .timeout(const Duration(seconds: 2));
      await Future<void>.delayed(const Duration(milliseconds: 30));
      expect(controller.lastPongAt, isNotNull);

      // Dispatch action.invoke over real WebSocket and verify OTP-redacted action.result
      final Future<Map<String, dynamic>> actionResultFuture =
          serverReceivedFrames.stream
              .firstWhere(
                (Map<String, dynamic> f) =>
                    f['type'] == 'action.result' &&
                    f['request_id'] == 'ws_req_1',
              )
              .timeout(const Duration(seconds: 3));
      firstWs.add(
        jsonEncode(<String, Object?>{
          'type': 'action.invoke',
          'request_id': 'ws_req_1',
          'action': 'notifications.read',
          'arguments': <String, Object?>{'limit': 3},
        }),
      );
      final Map<String, dynamic> actionResult = await actionResultFuture;
      expect(actionResult['ok'], isTrue);
      final String serializedResult = jsonEncode(actionResult['result']);
      expect(serializedResult, isNot(contains('654321')));
      expect(serializedResult, contains('[REDACTED-OTP]'));

      // Verify X-Companion-Device-Id header on /api/v1/chat/stream
      await controller.sendChatMessage('Tóm tắt thông báo');
      expect(observedChatDeviceId, 'android-live-ws-01');

      // Drop server WebSocket unexpectedly and verify exponential backoff reconnects automatically
      nextWsConnected = Completer<WebSocket>();
      await activeServerWs?.close(WebSocketStatus.goingAway, 'Restarting');
      final WebSocket reconnectedWs = await nextWsConnected.future.timeout(
        const Duration(seconds: 3),
      );
      expect(reconnectedWs, isNotNull);
      expect(wsConnectionCount, greaterThanOrEqualTo(2));
    },
  );

  test(
    'HttpAssistantTransport loads Connected Devices & alerts, executes LOW (200) vs HIGH/Taint-Lock (202 pending_approval) device actions, and submits approval decisions with X-Companion-Device-Id',
    () async {
      final HttpServer server = await HttpServer.bind(
        InternetAddress.loopbackIPv4,
        0,
      );
      addTearDown(() async {
        await server.close(force: true);
      });

      final List<String?> actionDeviceHeaders = <String?>[];
      final List<Map<String, dynamic>> actionBodies = <Map<String, dynamic>>[];
      String? decideDeviceHeader;
      Map<String, dynamic>? decideBody;

      server.listen((HttpRequest req) async {
        final String path = req.uri.path;
        final String? auth = req.headers.value(HttpHeaders.authorizationHeader);
        if (auth != 'Bearer ag_bridge_tok') {
          req.response
            ..statusCode = HttpStatus.unauthorized
            ..headers.contentType = ContentType.json
            ..write(jsonEncode(<String, String>{'detail': 'Invalid token'}));
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/connected' && req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'devices': <Map<String, Object?>>[
                  <String, Object?>{
                    'bridge_id': 'office_bridge',
                    'device_id': 'office_bridge:desk_lamp',
                    'external_id': 'desk_lamp',
                    'name': 'Đèn bàn làm việc',
                    'area': 'Phòng làm việc',
                    'control_type': 'toggle',
                    'state': 'off',
                    'attributes': <String, Object?>{'value': false},
                    'risk_tier': 'low',
                  },
                  <String, Object?>{
                    'bridge_id': 'office_bridge',
                    'device_id': 'office_bridge:ac_setpoint',
                    'external_id': 'ac_setpoint',
                    'name': 'Điều hòa',
                    'area': 'Phòng làm việc',
                    'control_type': 'slider',
                    'state': '26',
                    'attributes': <String, Object?>{
                      'value': 26,
                      'min': 18,
                      'max': 30,
                      'unit': '°C',
                    },
                    'risk_tier': 'medium',
                  },
                  <String, Object?>{
                    'bridge_id': 'office_bridge',
                    'device_id': 'office_bridge:temp_sensor',
                    'external_id': 'temp_sensor',
                    'name': 'Cảm biến nhiệt',
                    'area': 'Phòng làm việc',
                    'control_type': 'sensor',
                    'state': '24.5',
                    'attributes': <String, Object?>{
                      'value': 24.5,
                      'unit': '°C',
                    },
                    'risk_tier': 'low',
                  },
                  <String, Object?>{
                    'bridge_id': 'office_bridge',
                    'device_id': 'office_bridge:front_lock',
                    'external_id': 'front_lock',
                    'name': 'Khóa cửa chính',
                    'area': 'Cửa ra vào',
                    'control_type': 'toggle',
                    'state': 'locked',
                    'attributes': <String, Object?>{'locked': true},
                    'risk_tier': 'high',
                  },
                ],
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/alerts' && req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'alerts': <Map<String, Object?>>[
                  <String, Object?>{
                    'type': 'bridge.alert.v1',
                    'alert_id': 'alrt_01',
                    'bridge_id': 'office_bridge',
                    'device_id': 'office_bridge:smoke_sensor',
                    'severity': 'critical',
                    'title': 'Cảnh báo khói',
                    'message': 'Phát hiện khói tại khu vực bếp',
                    'timestamp': '2026-12-15T11:00:00Z',
                  },
                ],
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/connected/office_bridge:desk_lamp/action' &&
            req.method == 'POST') {
          actionDeviceHeaders.add(req.headers.value('x-companion-device-id'));
          final Map<String, dynamic> body =
              jsonDecode(await utf8.decoder.bind(req).join())
                  as Map<String, dynamic>;
          actionBodies.add(body);
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'status': 'ok',
                'device': <String, Object?>{
                  'bridge_id': 'office_bridge',
                  'device_id': 'office_bridge:desk_lamp',
                  'external_id': 'desk_lamp',
                  'name': 'Đèn bàn làm việc',
                  'area': 'Phòng làm việc',
                  'control_type': 'toggle',
                  'state': 'on',
                  'attributes': <String, Object?>{'value': true},
                  'risk_tier': 'low',
                },
              }),
            );
          await req.response.close();
          return;
        }

        if (path ==
                '/api/v1/devices/connected/office_bridge:front_lock/action' &&
            req.method == 'POST') {
          actionDeviceHeaders.add(req.headers.value('x-companion-device-id'));
          final Map<String, dynamic> body =
              jsonDecode(await utf8.decoder.bind(req).join())
                  as Map<String, dynamic>;
          actionBodies.add(body);
          req.response
            ..statusCode = HttpStatus.accepted
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'status': 'pending_approval',
                'taint_warning': true,
                'approval_request': <String, Object?>{
                  'approval_id': 'appr_lock_99',
                  'tool_name': 'control_connected_device',
                  'arguments': <String, Object?>{
                    'device_id': 'office_bridge:front_lock',
                    'action': 'turn_on',
                  },
                  'risk_tier': 'high',
                  'expires_at': '2026-12-15T12:15:00Z',
                  'taint_source': 'untrusted_external_content',
                },
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/approvals/pending' && req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<Map<String, Object?>>[
                <String, Object?>{
                  'approval_id': 'appr_lock_99',
                  'session_id': 'sess_taint_1',
                  'user_id': 'alice',
                  'tool_name': 'control_connected_device',
                  'arguments': <String, Object?>{
                    'device_id': 'office_bridge:front_lock',
                    'action': 'turn_on',
                  },
                  'risk_tier': 'high',
                  'requires_owner': false,
                  'status': 'pending',
                  'created_at': '2026-12-15T12:00:00Z',
                  'expires_at': '2026-12-15T12:15:00Z',
                  'taint_source': 'untrusted_external_content',
                },
              ]),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/approvals/appr_lock_99/decide' &&
            req.method == 'POST') {
          decideDeviceHeader = req.headers.value('x-companion-device-id');
          decideBody =
              jsonDecode(await utf8.decoder.bind(req).join())
                  as Map<String, dynamic>;
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'approval_id': 'appr_lock_99',
                'session_id': 'sess_taint_1',
                'status': 'approved',
                'tool_output': 'Đã mở khóa cửa chính.',
                'reply': 'Đã xác thực và mở khóa cửa chính hoàn tất.',
                'approval_receipt_seq': 14,
                'execution_receipt_seq': 15,
              }),
            );
          await req.response.close();
          return;
        }

        req.response.statusCode = HttpStatus.notFound;
        await req.response.close();
      });

      final PairedCredentials creds = PairedCredentials(
        baseUrl: 'http://127.0.0.1:${server.port}',
        userId: 'alice',
        token: 'ag_bridge_tok',
      );
      final HttpAssistantTransport transport = HttpAssistantTransport(
        clientFactory: () => HttpClient()..findProxy = (_) => 'DIRECT',
      );

      final List<ConnectedDevice> devices = await transport
          .listConnectedDevices(creds);
      expect(devices, hasLength(4));
      expect(devices[0].controlType, 'toggle');
      expect(devices[0].isToggleOn, isFalse);
      expect(devices[1].controlType, 'slider');
      expect(devices[1].sliderMin, 18.0);
      expect(devices[1].sliderMax, 30.0);
      expect(devices[1].sliderValue, 26.0);
      expect(devices[1].unit, '°C');
      expect(devices[2].controlType, 'sensor');
      expect(devices[2].displayValue, '24.5 °C');
      expect(devices[3].riskTier, 'high');

      final List<BridgeAlertEvent> alerts = await transport.listDeviceAlerts(
        creds,
      );
      expect(alerts, hasLength(1));
      expect(alerts.single.alertId, 'alrt_01');
      expect(alerts.single.severity, 'critical');

      // 1. LOW-risk toggle returns HTTP 200 status=ok with updated device state
      final ConnectedDeviceActionResult lowRes = await transport
          .executeConnectedDeviceAction(
            creds,
            deviceId: 'office_bridge:desk_lamp',
            action: 'turn_on',
            sessionId: 'sess_taint_1',
            companionDeviceId: 'android-pixel8-alice',
          );
      expect(lowRes.isPendingApproval, isFalse);
      expect(lowRes.device, isNotNull);
      expect(lowRes.device!.state, 'on');
      expect(lowRes.device!.isToggleOn, isTrue);

      // 2. HIGH-risk / Taint-Lock device returns HTTP 202 status=pending_approval
      final ConnectedDeviceActionResult highRes = await transport
          .executeConnectedDeviceAction(
            creds,
            deviceId: 'office_bridge:front_lock',
            action: 'turn_on',
            sessionId: 'sess_taint_1',
            companionDeviceId: 'android-pixel8-alice',
          );
      expect(highRes.isPendingApproval, isTrue);
      expect(highRes.taintWarning, isTrue);
      expect(highRes.approvalRequest, isNotNull);
      expect(highRes.approvalRequest!.approvalId, 'appr_lock_99');
      expect(highRes.approvalRequest!.hasTaintWarning, isTrue);
      expect(
        highRes.approvalRequest!.effectiveTaintSource,
        'untrusted_external_content',
      );
      expect(
        actionDeviceHeaders,
        equals(<String?>['android-pixel8-alice', 'android-pixel8-alice']),
      );
      expect(actionBodies[0]['action'], 'turn_on');
      expect(actionBodies[1]['session_id'], 'sess_taint_1');

      // 3. Pending approvals & biometric-approved decision round-trip
      final List<ApprovalRequestInfo> pending = await transport
          .listPendingApprovals(creds);
      expect(pending, hasLength(1));
      expect(pending.single.approvalId, 'appr_lock_99');
      expect(pending.single.hasTaintWarning, isTrue);

      final ApprovalDecisionResult decided = await transport.decideApproval(
        creds,
        approvalId: 'appr_lock_99',
        decision: 'approve',
        reason: 'Đã xác thực sinh trắc học trên Companion Device',
        companionDeviceId: 'android-pixel8-alice',
      );
      expect(decideDeviceHeader, 'android-pixel8-alice');
      expect(decideBody?['decision'], 'approve');
      expect(decided.status, 'approved');
      expect(decided.reply, contains('mở khóa cửa chính'));
      expect(decided.approvalReceiptSeq, 14);
      expect(decided.executionReceiptSeq, 15);
    },
  );

  test(
    'HttpAssistantTransport parses supports_schedules and round-trips GET/POST/PATCH/DELETE Device Schedule endpoints with Bearer, X-Companion-Device-Id, and 401/403/400/501 detail mapping',
    () async {
      final HttpServer server = await HttpServer.bind(
        InternetAddress.loopbackIPv4,
        0,
      );
      addTearDown(() async {
        await server.close(force: true);
      });

      final List<String> observedPaths = <String>[];
      final List<String?> observedDeviceHeaders = <String?>[];
      Map<String, dynamic>? createdBody;
      Map<String, dynamic>? patchedBody;

      server.listen((HttpRequest req) async {
        final String path = req.uri.path;
        final String? auth = req.headers.value(HttpHeaders.authorizationHeader);
        if (auth != 'Bearer ag_sched_tok') {
          req.response
            ..statusCode = HttpStatus.unauthorized
            ..headers.contentType = ContentType.json
            ..write(jsonEncode(<String, String>{'detail': 'Invalid token'}));
          await req.response.close();
          return;
        }

        observedPaths.add('${req.method} $path');
        observedDeviceHeaders.add(req.headers.value('x-companion-device-id'));

        if (path == '/api/v1/devices/connected' && req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'devices': <Map<String, Object?>>[
                  <String, Object?>{
                    'bridge_id': 'ha_bridge',
                    'device_id': 'ha_bridge:light.living',
                    'external_id': 'light.living',
                    'name': 'Đèn phòng khách',
                    'area': 'Phòng khách',
                    'control_type': 'toggle',
                    'state': 'off',
                    'attributes': <String, Object?>{'value': false},
                    'risk_tier': 'low',
                    'supports_schedules': true,
                  },
                  <String, Object?>{
                    'bridge_id': 'custom_bridge',
                    'device_id': 'custom_bridge:relay_1',
                    'external_id': 'relay_1',
                    'name': 'Rơ-le phụ',
                    'area': '',
                    'control_type': 'toggle',
                    'state': 'off',
                    'risk_tier': 'low',
                  },
                ],
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/connected/ha_bridge:light.living/schedules' &&
            req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'device_id': 'ha_bridge:light.living',
                'supports_schedules': true,
                'schedules': <Map<String, Object?>>[
                  <String, Object?>{
                    'schedule_id': 'aegis_sched_1',
                    'device_id': 'ha_bridge:light.living',
                    'label': 'Bật buổi tối',
                    'enabled': true,
                    'time': '18:30',
                    'repeat_mode': 'weekly',
                    'weekdays': <String>['mon', 'wed', 'fri'],
                    'action': 'turn_on',
                    'value': null,
                    'next_run_hint': '18:30 T2, T4, T6',
                  },
                ],
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/connected/ha_bridge:light.living/schedules' &&
            req.method == 'POST') {
          createdBody =
              jsonDecode(await utf8.decoder.bind(req).join())
                  as Map<String, dynamic>;
          req.response
            ..statusCode = HttpStatus.created
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'status': 'ok',
                'schedule': <String, Object?>{
                  'schedule_id': 'aegis_sched_2',
                  'device_id': 'ha_bridge:light.living',
                  'label': createdBody!['label'] ?? '',
                  'enabled': createdBody!['enabled'] ?? true,
                  'time': createdBody!['time'],
                  'repeat_mode': createdBody!['repeat_mode'],
                  'weekdays': createdBody!['weekdays'] ?? <String>[],
                  'action': createdBody!['action'],
                  'value': createdBody!['value'],
                  'next_run_hint': null,
                },
              }),
            );
          await req.response.close();
          return;
        }

        if (path ==
                '/api/v1/devices/connected/ha_bridge:light.living/schedules/aegis_sched_2' &&
            req.method == 'PATCH') {
          patchedBody =
              jsonDecode(await utf8.decoder.bind(req).join())
                  as Map<String, dynamic>;
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'status': 'ok',
                'schedule': <String, Object?>{
                  'schedule_id': 'aegis_sched_2',
                  'device_id': 'ha_bridge:light.living',
                  'label': 'Tắt khuya',
                  'enabled': patchedBody!['enabled'] ?? false,
                  'time': '23:00',
                  'repeat_mode': 'once',
                  'weekdays': <String>[],
                  'action': 'turn_off',
                  'value': null,
                  'next_run_hint': null,
                },
              }),
            );
          await req.response.close();
          return;
        }

        if (path ==
                '/api/v1/devices/connected/ha_bridge:light.living/schedules/aegis_sched_2' &&
            req.method == 'DELETE') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'status': 'ok',
                'deleted': true,
                'device_id': 'ha_bridge:light.living',
                'schedule_id': 'aegis_sched_2',
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/connected/ha_bridge:lock.front/schedules' &&
            req.method == 'POST') {
          req.response
            ..statusCode = HttpStatus.forbidden
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, String>{
                'detail':
                    'Thiết bị mức rủi ro CAO không cho phép tạo lịch tự chạy.',
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/connected/ha_bridge:sensor.temp/schedules' &&
            req.method == 'POST') {
          req.response
            ..statusCode = HttpStatus.badRequest
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, String>{
                'detail':
                    'Thiết bị cảm biến chỉ đọc không hỗ trợ thiết lập lịch điều khiển.',
              }),
            );
          await req.response.close();
          return;
        }

        if (path ==
                '/api/v1/devices/connected/custom_bridge:relay_1/schedules' &&
            req.method == 'POST') {
          req.response
            ..statusCode = HttpStatus.notImplemented
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, String>{
                'detail': 'Device Bridge custom_bridge chưa hỗ trợ lịch chạy.',
              }),
            );
          await req.response.close();
          return;
        }

        req.response.statusCode = HttpStatus.notFound;
        await req.response.close();
      });

      final PairedCredentials creds = PairedCredentials(
        baseUrl: 'http://127.0.0.1:${server.port}',
        userId: 'alice',
        token: 'ag_sched_tok',
      );
      final HttpAssistantTransport transport = HttpAssistantTransport(
        clientFactory: () => HttpClient()..findProxy = (_) => 'DIRECT',
      );

      final List<ConnectedDevice> devices = await transport
          .listConnectedDevices(creds);
      expect(devices[0].supportsSchedules, isTrue);
      expect(devices[1].supportsSchedules, isFalse);

      // 1. GET schedules
      final DeviceScheduleListResult listed = await transport
          .listDeviceSchedules(
            creds,
            deviceId: 'ha_bridge:light.living',
            companionDeviceId: 'android-pixel-01',
          );
      expect(listed.deviceId, 'ha_bridge:light.living');
      expect(listed.supportsSchedules, isTrue);
      expect(listed.schedules, hasLength(1));
      expect(listed.schedules.single.scheduleId, 'aegis_sched_1');
      expect(listed.schedules.single.weekdays, <String>['mon', 'wed', 'fri']);
      expect(listed.schedules.single.nextRunHint, '18:30 T2, T4, T6');

      // 2. POST create schedule
      final DeviceSchedule created = await transport.createDeviceSchedule(
        creds,
        deviceId: 'ha_bridge:light.living',
        label: 'Tắt khuya',
        enabled: true,
        time: '23:00',
        repeatMode: 'once',
        weekdays: const <String>[],
        action: 'turn_off',
        companionDeviceId: 'android-pixel-01',
      );
      expect(created.scheduleId, 'aegis_sched_2');
      expect(created.time, '23:00');
      expect(created.action, 'turn_off');
      expect(createdBody?['label'], 'Tắt khuya');
      expect(createdBody?['repeat_mode'], 'once');

      // 3. PATCH update schedule (disable only)
      final DeviceSchedule patched = await transport.updateDeviceSchedule(
        creds,
        deviceId: 'ha_bridge:light.living',
        scheduleId: 'aegis_sched_2',
        enabled: false,
        companionDeviceId: 'android-pixel-01',
      );
      expect(patched.enabled, isFalse);
      expect(patchedBody, equals(<String, Object?>{'enabled': false}));

      // 4. DELETE schedule
      await transport.deleteDeviceSchedule(
        creds,
        deviceId: 'ha_bridge:light.living',
        scheduleId: 'aegis_sched_2',
        companionDeviceId: 'android-pixel-01',
      );

      expect(
        observedDeviceHeaders.where((String? h) => h == 'android-pixel-01'),
        hasLength(4),
      );

      // 5. Error mapping: 401 -> AssistantAuthException; 403/400/501 -> AssistantApiException with clean `detail`
      await expectLater(
        () => transport.listDeviceSchedules(
          PairedCredentials(
            baseUrl: creds.baseUrl,
            userId: 'alice',
            token: 'wrong_tok',
          ),
          deviceId: 'ha_bridge:light.living',
        ),
        throwsA(isA<AssistantAuthException>()),
      );

      await expectLater(
        () => transport.createDeviceSchedule(
          creds,
          deviceId: 'ha_bridge:lock.front',
          time: '07:00',
          repeatMode: 'once',
          action: 'turn_on',
        ),
        throwsA(
          isA<AssistantApiException>()
              .having((AssistantApiException e) => e.statusCode, 'status', 403)
              .having(
                (AssistantApiException e) => e.message,
                'message',
                'Thiết bị mức rủi ro CAO không cho phép tạo lịch tự chạy.',
              ),
        ),
      );

      await expectLater(
        () => transport.createDeviceSchedule(
          creds,
          deviceId: 'ha_bridge:sensor.temp',
          time: '07:00',
          repeatMode: 'once',
          action: 'turn_on',
        ),
        throwsA(
          isA<AssistantApiException>()
              .having((AssistantApiException e) => e.statusCode, 'status', 400)
              .having(
                (AssistantApiException e) => e.message,
                'message',
                contains('cảm biến chỉ đọc'),
              ),
        ),
      );

      await expectLater(
        () => transport.createDeviceSchedule(
          creds,
          deviceId: 'custom_bridge:relay_1',
          time: '07:00',
          repeatMode: 'once',
          action: 'turn_on',
        ),
        throwsA(
          isA<AssistantApiException>()
              .having((AssistantApiException e) => e.statusCode, 'status', 501)
              .having(
                (AssistantApiException e) => e.message,
                'message',
                contains('chưa hỗ trợ lịch chạy'),
              ),
        ),
      );
    },
  );

  test(
    'HttpAssistantTransport parses can_onboard_devices and exercises onboarding options, match, start, submit, and cancel endpoints',
    () async {
      final HttpServer server = await HttpServer.bind(
        InternetAddress.loopbackIPv4,
        0,
      );
      addTearDown(() async {
        await server.close(force: true);
      });

      final List<String?> observedDeviceHeaders = <String?>[];
      Map<String, dynamic>? matchPayload;
      Map<String, dynamic>? startPayload;
      Map<String, dynamic>? submitPayload;
      bool cancelledFlow = false;

      server.listen((HttpRequest req) async {
        final String path = req.uri.path;
        final String? auth = req.headers.value(HttpHeaders.authorizationHeader);
        if (auth != 'Bearer ag_owner_tok') {
          req.response
            ..statusCode = HttpStatus.forbidden
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'detail': 'Owner privilege required for Device Onboarding',
              }),
            );
          await req.response.close();
          return;
        }
        observedDeviceHeaders.add(req.headers.value('x-companion-device-id'));

        if (path == '/api/v1/devices/connected' && req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'can_onboard_devices': true,
                'devices': <Map<String, Object?>>[
                  <String, Object?>{
                    'bridge_id': 'bridge_a',
                    'device_id': 'bridge_a:lamp_1',
                    'external_id': 'lamp_1',
                    'name': 'Đèn phòng khách',
                    'area': 'Phòng khách',
                    'control_type': 'toggle',
                    'state': 'off',
                    'attributes': <String, Object?>{'value': false},
                    'risk_tier': 'low',
                    'supports_schedules': true,
                  },
                ],
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/onboarding/options' &&
            req.method == 'GET') {
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'bridges': <Map<String, Object?>>[
                  <String, Object?>{
                    'bridge_id': 'bridge_a',
                    'bridge_name': 'Cầu nối Phòng khách',
                    'reachable': true,
                    'discovery_hints': const <Object?>[],
                    'options': const <Object?>[],
                  },
                ],
                'options': <Map<String, Object?>>[
                  <String, Object?>{
                    'bridge_id': 'bridge_a',
                    'bridge_name': 'Cầu nối Phòng khách',
                    'handler': 'esphome',
                    'label': 'ESPHome (Proxy 01)',
                    'description': 'Phát hiện tự động trên mạng nội bộ.',
                    'transports': <String>['wifi'],
                    'discovered': true,
                    'flow_id': 'disc_flow_01',
                    'host': '192.168.1.42',
                    'context': <String, Object?>{'source': 'zeroconf'},
                  },
                  <String, Object?>{
                    'bridge_id': 'bridge_a',
                    'bridge_name': 'Cầu nối Phòng khách',
                    'handler': 'shelly',
                    'label': 'Shelly',
                    'description': 'Thêm công tắc Shelly qua địa chỉ IP.',
                    'transports': <String>['wifi'],
                    'discovered': false,
                    'flow_id': null,
                    'host': null,
                    'context': const <String, Object?>{},
                  },
                ],
                'discovery_hints': const <Object?>[],
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/onboarding/match' &&
            req.method == 'POST') {
          final String body = await utf8.decoder.bind(req).join();
          matchPayload = jsonDecode(body) as Map<String, dynamic>;
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'total_count': 2,
                'matched_count': 1,
                'results': <Map<String, Object?>>[
                  <String, Object?>{
                    'candidate_id': 'wifi:192.168.1.42:6053',
                    'transport': 'wifi',
                    'name': 'Living Room Proxy',
                    'matched': true,
                    'bridge_id': 'bridge_a',
                    'bridge_name': 'Cầu nối Phòng khách',
                    'handler': 'esphome',
                    'label': 'ESPHome',
                    'reason': "Matched mDNS service '_esphomelib._tcp'",
                  },
                  <String, Object?>{
                    'candidate_id': 'ble:aa:bb:cc:dd:ee:ff',
                    'transport': 'bluetooth',
                    'name': 'ShellyBLU Button1',
                    'matched': false,
                    'bridge_id': null,
                    'bridge_name': null,
                    'handler': null,
                    'label': null,
                    'reason':
                        'No registered Bluetooth-capable Device Bridge matches this BLE advertisement',
                  },
                ],
              }),
            );
          await req.response.close();
          return;
        }

        if (path == '/api/v1/devices/onboarding/bridges/bridge_a/flows' &&
            req.method == 'POST') {
          final String body = await utf8.decoder.bind(req).join();
          startPayload = jsonDecode(body) as Map<String, dynamic>;
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'status': 'ok',
                'bridge_id': 'bridge_a',
                'step': <String, Object?>{
                  'flow_id': 'flow_abc_1',
                  'handler': 'esphome',
                  'step_type': 'form',
                  'step_id': 'user',
                  'title': 'Kết nối ESPHome',
                  'description': 'Nhập địa chỉ thiết bị.',
                  'fields': <Map<String, Object?>>[
                    <String, Object?>{
                      'name': 'host',
                      'label': 'Địa chỉ IP',
                      'field_type': 'text',
                      'required': true,
                      'default': '192.168.1.42',
                    },
                    <String, Object?>{
                      'name': 'port',
                      'label': 'Cổng',
                      'field_type': 'integer',
                      'required': true,
                      'default': 6053,
                    },
                    <String, Object?>{
                      'name': 'mode',
                      'label': 'Chế độ',
                      'field_type': 'select',
                      'required': false,
                      'default': 'auto',
                      'options': <Map<String, String>>[
                        <String, String>{'value': 'auto', 'label': 'Tự động'},
                        <String, String>{'value': 'manual', 'label': 'Thủ công'},
                      ],
                    },
                  ],
                  'errors': const <String, String>{},
                },
              }),
            );
          await req.response.close();
          return;
        }

        if (path ==
                '/api/v1/devices/onboarding/bridges/bridge_a/flows/flow_abc_1' &&
            req.method == 'POST') {
          final String body = await utf8.decoder.bind(req).join();
          submitPayload = jsonDecode(body) as Map<String, dynamic>;
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'status': 'ok',
                'bridge_id': 'bridge_a',
                'synced_devices_count': 2,
                'step': <String, Object?>{
                  'flow_id': 'flow_abc_1',
                  'handler': 'esphome',
                  'step_type': 'create_entry',
                  'title': 'Đã kết nối ESPHome',
                  'entry_title': 'Living Room Proxy',
                  'created_device_ids': <String>['bridge_a:proxy_1'],
                },
              }),
            );
          await req.response.close();
          return;
        }

        if (path ==
                '/api/v1/devices/onboarding/bridges/bridge_a/flows/flow_abc_1' &&
            req.method == 'DELETE') {
          cancelledFlow = true;
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'status': 'ok',
                'bridge_id': 'bridge_a',
                'flow_id': 'flow_abc_1',
                'cancelled': true,
              }),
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
      addTearDown(transport.close);

      final PairedCredentials ownerCreds = PairedCredentials(
        baseUrl: baseUrl,
        userId: 'owner',
        token: 'ag_owner_tok',
      );

      final ConnectedDevicesCatalogResult catalog = await transport
          .listConnectedDevicesCatalog(ownerCreds);
      expect(catalog.canOnboardDevices, isTrue);
      expect(catalog.devices, hasLength(1));
      expect(catalog.devices.single.deviceId, 'bridge_a:lamp_1');

      final OnboardingOptionsResult optionsRes = await transport
          .listOnboardingOptions(
            ownerCreds,
            companionDeviceId: 'android-pixel-01',
          );
      expect(optionsRes.bridges.single.bridgeId, 'bridge_a');
      expect(optionsRes.bridges.single.reachable, isTrue);
      expect(optionsRes.options, hasLength(2));
      expect(optionsRes.options.first.discovered, isTrue);
      expect(optionsRes.options.first.source, 'discovered');
      expect(optionsRes.options.first.flowId, 'disc_flow_01');
      expect(optionsRes.options.last.discovered, isFalse);
      expect(optionsRes.options.last.source, 'manual');

      final List<OnboardingCandidateMatch> matches = await transport
          .matchOnboardingCandidates(
            ownerCreds,
            candidates: <Map<String, Object?>>[
              <String, Object?>{
                'candidate_id': 'wifi:192.168.1.42:6053',
                'transport': 'wifi',
                'name': 'Living Room Proxy',
                'mdns_service': '_esphomelib._tcp',
              },
            ],
            companionDeviceId: 'android-pixel-01',
          );
      expect(matchPayload?['candidates'], hasLength(1));
      expect(matches, hasLength(2));
      expect(matches.first.matched, isTrue);
      expect(matches.first.bridgeId, 'bridge_a');
      expect(matches.first.handler, 'esphome');
      expect(matches.last.matched, isFalse);

      final OnboardingStep firstStep = await transport.startOnboardingFlow(
        ownerCreds,
        bridgeId: 'bridge_a',
        handler: 'esphome',
        flowId: 'disc_flow_01',
        discoveryData: const <String, Object?>{'host': '192.168.1.42'},
        companionDeviceId: 'android-pixel-01',
      );
      expect(startPayload?['handler'], 'esphome');
      expect(startPayload?['flow_id'], 'disc_flow_01');
      expect(
        (startPayload?['discovery_data'] as Map<String, dynamic>?)?['host'],
        '192.168.1.42',
      );
      expect(firstStep.flowId, 'flow_abc_1');
      expect(firstStep.stepType, 'form');
      expect(firstStep.fields, hasLength(3));
      expect(firstStep.fields[0].defaultValue, '192.168.1.42');
      expect(firstStep.fields[1].fieldType, 'integer');
      expect(firstStep.fields[2].options, hasLength(2));

      final OnboardingStep finalStep = await transport.submitOnboardingStep(
        ownerCreds,
        bridgeId: 'bridge_a',
        flowId: 'flow_abc_1',
        userInput: const <String, Object?>{'host': '192.168.1.42', 'port': 6053},
        companionDeviceId: 'android-pixel-01',
      );
      expect(
        (submitPayload?['user_input'] as Map<String, dynamic>?)?['port'],
        6053,
      );
      expect(finalStep.stepType, 'create_entry');
      expect(finalStep.entryTitle, 'Living Room Proxy');
      expect(finalStep.syncedDevicesCount, 2);
      expect(finalStep.createdDeviceIds, <String>['bridge_a:proxy_1']);

      await transport.cancelOnboardingFlow(
        ownerCreds,
        bridgeId: 'bridge_a',
        flowId: 'flow_abc_1',
        companionDeviceId: 'android-pixel-01',
      );
      expect(cancelledFlow, isTrue);
      expect(
        observedDeviceHeaders.where((String? h) => h == 'android-pixel-01'),
        hasLength(5),
      );

      // Non-Owner receives 403 AssistantApiException
      await expectLater(
        () => transport.listOnboardingOptions(
          PairedCredentials(
            baseUrl: baseUrl,
            userId: 'bob',
            token: 'ag_bob_tok',
          ),
        ),
        throwsA(
          isA<AssistantApiException>().having(
            (AssistantApiException e) => e.statusCode,
            'status',
            403,
          ),
        ),
      );
    },
  );

  test(
    'HttpAssistantTransport fetches local weather snapshot from GET /api/v1/weather and returns null gracefully on 503 or offline',
    () async {
      final HttpServer server = await HttpServer.bind(
        InternetAddress.loopbackIPv4,
        0,
      );
      addTearDown(() async {
        await server.close(force: true);
      });

      bool returnServiceUnavailable = false;
      Uri? observedUri;
      String? observedAuth;

      server.listen((HttpRequest req) async {
        if (req.uri.path == '/api/v1/weather' && req.method == 'GET') {
          observedUri = req.uri;
          observedAuth = req.headers.value(HttpHeaders.authorizationHeader);
          if (returnServiceUnavailable) {
            req.response
              ..statusCode = HttpStatus.serviceUnavailable
              ..headers.contentType = ContentType.json
              ..write(
                jsonEncode(<String, String>{
                  'detail': 'Dịch vụ thời tiết tạm thời không khả dụng.',
                }),
              );
            await req.response.close();
            return;
          }
          req.response
            ..statusCode = HttpStatus.ok
            ..headers.contentType = ContentType.json
            ..write(
              jsonEncode(<String, Object?>{
                'temperature_c': 27.4,
                'apparent_temperature_c': 29.8,
                'humidity_percent': 72,
                'wind_speed_kmh': 11.6,
                'pressure_hpa': 1011.2,
                'weather_code': 2,
                'is_day': true,
                'condition_label': 'Có mây',
                'icon_key': 'partly_cloudy',
                'location_name': 'Hà Nội',
                'latitude': 21.03,
                'longitude': 105.85,
                'updated_at': '2026-12-17T02:30:00Z',
                'cached': false,
              }),
            );
          await req.response.close();
          return;
        }
        req.response.statusCode = HttpStatus.notFound;
        await req.response.close();
      });

      final String baseUrl = 'http://127.0.0.1:${server.port}';
      final PairedCredentials creds = PairedCredentials(
        baseUrl: baseUrl,
        userId: 'alice',
        token: 'ag_weather_tok',
      );
      final HttpAssistantTransport transport = HttpAssistantTransport(
        clientFactory: () => HttpClient()..findProxy = (_) => 'DIRECT',
        requestTimeout: const Duration(seconds: 2),
      );
      addTearDown(transport.close);

      final WeatherSnapshot? snapshot = await transport.getCurrentWeather(
        creds,
        latitude: 21.0285,
        longitude: 105.8542,
        locationName: 'Hà Nội',
      );
      expect(observedAuth, 'Bearer ag_weather_tok');
      expect(observedUri?.path, '/api/v1/weather');
      expect(observedUri?.queryParameters['lat'], '21.0285');
      expect(observedUri?.queryParameters['lon'], '105.8542');
      expect(observedUri?.queryParameters['location'], 'Hà Nội');
      expect(snapshot, isNotNull);
      expect(snapshot!.temperatureC, 27.4);
      expect(snapshot.apparentTemperatureC, 29.8);
      expect(snapshot.humidityPercent, 72);
      expect(snapshot.windSpeedKmh, 11.6);
      expect(snapshot.pressureHpa, 1011.2);
      expect(snapshot.weatherCode, 2);
      expect(snapshot.isDay, isTrue);
      expect(snapshot.conditionLabel, 'Có mây');
      expect(snapshot.iconKey, 'partly_cloudy');
      expect(snapshot.locationName, 'Hà Nội');
      expect(snapshot.latitude, 21.03);
      expect(snapshot.longitude, 105.85);
      expect(snapshot.updatedAt, '2026-12-17T02:30:00Z');
      expect(snapshot.cached, isFalse);

      // 503 Service Unavailable returns null gracefully without throwing
      returnServiceUnavailable = true;
      final WeatherSnapshot? unavailable = await transport.getCurrentWeather(
        creds,
        latitude: 21.0285,
        longitude: 105.8542,
      );
      expect(unavailable, isNull);
      expect(observedUri?.queryParameters.containsKey('location'), isFalse);

      // Offline server returns null gracefully without throwing
      await server.close(force: true);
      final WeatherSnapshot? offline = await transport.getCurrentWeather(
        creds,
        latitude: 21.0285,
        longitude: 105.8542,
      );
      expect(offline, isNull);
    },
  );
}
