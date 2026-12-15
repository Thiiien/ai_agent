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
}
