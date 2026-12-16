import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

class _DirectHttpOverrides extends HttpOverrides {
  @override
  HttpClient createHttpClient(SecurityContext? context) {
    return super.createHttpClient(context)..findProxy = (_) => 'DIRECT';
  }
}

class _ControlledWorkspaceTransport extends FakeAssistantTransport {
  int checkHealthCalls = 0;
  final Set<String> startedCalls = <String>{};

  Completer<List<SessionSummary>>? sessionsGate;
  Completer<List<TaskItem>>? tasksGate;
  Completer<List<ConnectedDevice>>? devicesGate;
  Completer<List<BridgeAlertEvent>>? alertsGate;
  Completer<List<ApprovalRequestInfo>>? approvalsGate;
  Future<ConnectedDeviceActionResult> Function(
    String deviceId,
    String action,
    Object? value,
  )?
  deviceActionInterceptor;

  @override
  Future<bool> checkHealth(String baseUrl) async {
    checkHealthCalls += 1;
    return super.checkHealth(baseUrl);
  }

  @override
  Future<List<SessionSummary>> listSessions(PairedCredentials credentials) {
    startedCalls.add('listSessions');
    if (sessionsGate != null) {
      return sessionsGate!.future;
    }
    return super.listSessions(credentials);
  }

  @override
  Future<List<TaskItem>> listTasks(PairedCredentials credentials) {
    startedCalls.add('listTasks');
    if (tasksGate != null) {
      return tasksGate!.future;
    }
    return super.listTasks(credentials);
  }

  @override
  Future<List<ConnectedDevice>> listConnectedDevices(
    PairedCredentials credentials,
  ) {
    startedCalls.add('listConnectedDevices');
    if (devicesGate != null) {
      return devicesGate!.future;
    }
    return super.listConnectedDevices(credentials);
  }

  @override
  Future<List<BridgeAlertEvent>> listDeviceAlerts(
    PairedCredentials credentials, {
    int limit = 50,
  }) {
    startedCalls.add('listDeviceAlerts');
    if (alertsGate != null) {
      return alertsGate!.future;
    }
    return super.listDeviceAlerts(credentials, limit: limit);
  }

  @override
  Future<List<ApprovalRequestInfo>> listPendingApprovals(
    PairedCredentials credentials,
  ) {
    startedCalls.add('listPendingApprovals');
    if (approvalsGate != null) {
      return approvalsGate!.future;
    }
    return super.listPendingApprovals(credentials);
  }

  @override
  Future<ConnectedDeviceActionResult> executeConnectedDeviceAction(
    PairedCredentials credentials, {
    required String deviceId,
    required String action,
    Object? value,
    String? sessionId,
    String? companionDeviceId,
  }) {
    if (deviceActionInterceptor != null) {
      return deviceActionInterceptor!(deviceId, action, value);
    }
    return super.executeConnectedDeviceAction(
      credentials,
      deviceId: deviceId,
      action: action,
      value: value,
      sessionId: sessionId,
      companionDeviceId: companionDeviceId,
    );
  }
}

ConnectedDevice _deskLamp({
  String name = 'Đèn bàn',
  String area = 'Phòng làm việc',
  String state = 'off',
  Map<String, Object?> attributes = const <String, Object?>{'value': false},
  String riskTier = 'low',
}) {
  return ConnectedDevice(
    bridgeId: 'office_bridge',
    deviceId: 'office_bridge:desk_lamp',
    externalId: 'desk_lamp',
    name: name,
    area: area,
    controlType: 'toggle',
    state: state,
    attributes: attributes,
    riskTier: riskTier,
  );
}

void main() {
  PairedCredentials aliceCreds() => const PairedCredentials(
    baseUrl: 'http://192.168.1.10:8001',
    userId: 'alice',
    token: 'ag_alice_token_01',
  );

  CompanionController buildController(AssistantTransportPort transport) {
    return CompanionController(
      vault: InMemorySecureVault(initialCredentials: aliceCreds()),
      transport: transport,
      voice: InMemoryVoiceAdapter(),
      biometric: InMemoryBiometricAdapter(),
      capabilities: InMemoryDeviceCapabilityAdapter(),
      qrScanner: InMemoryQrScanner(),
    );
  }

  test(
    'refreshWorkspace dispatches all 5 workspace fetches concurrently without calling checkHealth',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);

      // Pair/initialize without gates first so we can isolate refreshWorkspace().
      await controller.initialize();
      transport.checkHealthCalls = 0;
      transport.startedCalls.clear();

      transport.sessionsGate = Completer<List<SessionSummary>>();
      transport.tasksGate = Completer<List<TaskItem>>();
      transport.devicesGate = Completer<List<ConnectedDevice>>();
      transport.alertsGate = Completer<List<BridgeAlertEvent>>();
      transport.approvalsGate = Completer<List<ApprovalRequestInfo>>();

      final Future<void> refreshFuture = controller.refreshWorkspace();
      await Future<void>.delayed(Duration.zero);

      // All 5 endpoints must already be in-flight simultaneously without probing /health.
      expect(transport.checkHealthCalls, 0);
      expect(
        transport.startedCalls,
        containsAll(<String>[
          'listSessions',
          'listTasks',
          'listConnectedDevices',
          'listDeviceAlerts',
          'listPendingApprovals',
        ]),
      );

      transport.sessionsGate!.complete(const <SessionSummary>[
        SessionSummary(
          sessionId: 'sess_par_1',
          title: 'Phiên song song',
          summary: '',
          turnCount: 2,
          createdAt: '2026-12-16T08:00:00Z',
          updatedAt: '2026-12-16T08:05:00Z',
        ),
      ]);
      transport.tasksGate!.complete(const <TaskItem>[
        TaskItem(
          id: 7,
          title: 'Kiểm tra đồng bộ',
          status: 'pending',
          dueDate: '2026-12-20',
          createdAt: '2026-12-16T08:00:00Z',
          updatedAt: '2026-12-16T08:00:00Z',
        ),
      ]);
      transport.devicesGate!.complete(<ConnectedDevice>[_deskLamp()]);
      transport.alertsGate!.complete(const <BridgeAlertEvent>[
        BridgeAlertEvent(
          alertId: 'alrt_par_1',
          bridgeId: 'office_bridge',
          deviceId: 'office_bridge:smoke_sensor',
          severity: 'warning',
          title: 'Cảnh báo nhiệt',
          message: 'Nhiệt độ tăng nhẹ',
          timestamp: '2026-12-16T08:04:00Z',
        ),
      ]);
      transport.approvalsGate!.complete(const <ApprovalRequestInfo>[
        ApprovalRequestInfo(
          approvalId: 'appr_par_1',
          sessionId: 'sess_par_1',
          toolName: 'control_connected_device',
          arguments: <String, Object?>{'device_id': 'office_bridge:front_lock'},
          riskTier: 'high',
          expiresAt: '2026-12-16T09:00:00Z',
        ),
      ]);

      await refreshFuture;

      expect(transport.checkHealthCalls, 0);
      expect(controller.isCoreOnline, isTrue);
      expect(controller.sessions.single.sessionId, 'sess_par_1');
      expect(controller.tasks.single.id, 7);
      expect(
        controller.connectedDevices.single.deviceId,
        'office_bridge:desk_lamp',
      );
      expect(controller.bridgeAlerts.single.alertId, 'alrt_par_1');
      expect(controller.pendingApprovals.single.approvalId, 'appr_par_1');
    },
  );

  test(
    'refreshWorkspace marks Assistant Core offline on AssistantOfflineException without unhandled async errors and recovers when back online',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);

      await controller.initialize();
      transport.checkHealthCalls = 0;

      // Simulate staggered failures across parallel workspace fetches.
      transport.sessionsGate = Completer<List<SessionSummary>>();
      transport.tasksGate = Completer<List<TaskItem>>();
      transport.devicesGate = Completer<List<ConnectedDevice>>();
      transport.alertsGate = Completer<List<BridgeAlertEvent>>();
      transport.approvalsGate = Completer<List<ApprovalRequestInfo>>();

      final Future<void> refreshOffline = controller.refreshWorkspace();
      await Future<void>.delayed(Duration.zero);

      transport.sessionsGate!.completeError(
        const AssistantOfflineException('Mất kết nối tới Assistant Core.'),
      );
      await Future<void>.delayed(Duration.zero);
      transport.tasksGate!.completeError(
        const AssistantOfflineException('Mất kết nối tới Assistant Core.'),
      );
      transport.devicesGate!.completeError(
        const AssistantOfflineException('Mất kết nối tới Assistant Core.'),
      );
      transport.alertsGate!.completeError(
        const AssistantOfflineException('Mất kết nối tới Assistant Core.'),
      );
      transport.approvalsGate!.completeError(
        const AssistantOfflineException('Mất kết nối tới Assistant Core.'),
      );

      await refreshOffline;

      expect(transport.checkHealthCalls, 0);
      expect(controller.isCoreOnline, isFalse);

      // Recovery: clear gates and return live data.
      transport.sessionsGate = null;
      transport.tasksGate = null;
      transport.devicesGate = null;
      transport.alertsGate = null;
      transport.approvalsGate = null;
      transport.connectedDevices.add(
        const ConnectedDevice(
          bridgeId: 'office_bridge',
          deviceId: 'office_bridge:fan',
          externalId: 'fan',
          name: 'Quạt phòng khách',
          controlType: 'toggle',
          state: 'on',
          attributes: <String, Object?>{'value': true},
          riskTier: 'low',
        ),
      );

      await controller.refreshWorkspace();

      expect(transport.checkHealthCalls, 0);
      expect(controller.isCoreOnline, isTrue);
      expect(controller.connectedDevices.single.deviceId, 'office_bridge:fan');
    },
  );

  test(
    'HttpAssistantTransport reuses a single persistent HttpClient across consecutive and concurrent JSON requests and disposes cleanly on close()',
    () => HttpOverrides.runWithHttpOverrides(() async {
      final HttpServer server = await HttpServer.bind(
        InternetAddress.loopbackIPv4,
        0,
      );
      addTearDown(() async {
        await server.close(force: true);
      });

      server.listen((HttpRequest req) async {
        req.response
          ..statusCode = HttpStatus.ok
          ..headers.contentType = ContentType.json;
        if (req.uri.path == '/api/v1/devices/connected') {
          req.response.write(jsonEncode(<String, Object?>{'devices': <Object?>[]}));
        } else if (req.uri.path == '/api/v1/devices/alerts') {
          req.response.write(jsonEncode(<String, Object?>{'alerts': <Object?>[]}));
        } else {
          req.response.write('[]');
        }
        await req.response.close();
      });

      int clientFactoryCalls = 0;
      final HttpAssistantTransport transport = HttpAssistantTransport(
        clientFactory: () {
          clientFactoryCalls += 1;
          return HttpClient();
        },
      );
      addTearDown(transport.close);

      final PairedCredentials creds = PairedCredentials(
        baseUrl: 'http://127.0.0.1:${server.port}',
        userId: 'alice',
        token: 'ag_alice_token_01',
      );

      // Consecutive requests reuse the same shared HttpClient.
      expect(await transport.listSessions(creds), isEmpty);
      expect(await transport.listTasks(creds), isEmpty);
      expect(clientFactoryCalls, 1);

      // Concurrent workspace requests also share the same persistent HttpClient.
      await Future.wait<void>(<Future<void>>[
        transport.listSessions(creds),
        transport.listTasks(creds),
        transport.listConnectedDevices(creds),
        transport.listDeviceAlerts(creds),
        transport.listPendingApprovals(creds),
      ]);
      expect(clientFactoryCalls, 1);

      // Closing disposes the shared client; a later request lazily creates a fresh one.
      transport.close();
      expect(await transport.listSessions(creds), isEmpty);
      expect(clientFactoryCalls, 2);
    }, _DirectHttpOverrides()),
  );

  test(
    'incoming WebSocket pong frame updates lastPongAt silently without notifying controller listeners',
    () async {
      final FakeAssistantTransport transport = FakeAssistantTransport();
      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);

      await controller.initialize();
      expect(controller.isRealtimeConnected, isTrue);
      expect(controller.lastPongAt, isNull);

      int listenerNotifications = 0;
      controller.addListener(() {
        listenerNotifications += 1;
      });

      await controller.sendHeartbeatPing();
      await Future<void>.delayed(Duration.zero);
      final DateTime? firstPong = controller.lastPongAt;
      expect(firstPong, isNotNull);
      expect(listenerNotifications, 0);

      transport.simulateServerFrame(const <String, Object?>{'type': 'pong'});
      await Future<void>.delayed(Duration.zero);
      expect(controller.lastPongAt, isNotNull);
      expect(listenerNotifications, 0);
    },
  );

  test(
    'controlConnectedDevice optimistically flips LOW and MEDIUM toggle devices immediately and adopts authoritative server state on success',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      final ConnectedDevice lowLamp = _deskLamp();
      const ConnectedDevice mediumHeater = ConnectedDevice(
        bridgeId: 'office_bridge',
        deviceId: 'office_bridge:heater',
        externalId: 'heater',
        name: 'Máy sưởi',
        area: 'Phòng ngủ',
        controlType: 'toggle',
        state: 'on',
        attributes: <String, Object?>{'value': true},
        riskTier: 'medium',
      );
      transport.connectedDevices.addAll(<ConnectedDevice>[
        lowLamp,
        mediumHeater,
      ]);

      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);
      await controller.initialize();

      final Completer<ConnectedDeviceActionResult> lampGate =
          Completer<ConnectedDeviceActionResult>();
      final Completer<ConnectedDeviceActionResult> heaterGate =
          Completer<ConnectedDeviceActionResult>();
      transport.deviceActionInterceptor =
          (String deviceId, String action, Object? value) {
            if (deviceId == lowLamp.deviceId) {
              return lampGate.future;
            }
            return heaterGate.future;
          };

      int notifications = 0;
      controller.addListener(() => notifications += 1);

      // 1. LOW risk toggle flips off -> on immediately before transport resolves.
      final Future<ConnectedDeviceActionResult?> lampCall = controller
          .controlConnectedDevice(lowLamp, action: 'turn_on');
      ConnectedDevice currentLamp = controller.connectedDevices.firstWhere(
        (ConnectedDevice d) => d.deviceId == lowLamp.deviceId,
      );
      expect(currentLamp.state, 'on');
      expect(currentLamp.isToggleOn, isTrue);
      expect(notifications, 1);

      final ConnectedDevice serverLamp = lowLamp.copyWith(
        state: 'on',
        attributes: const <String, Object?>{'value': true, 'power_w': 12},
      );
      lampGate.complete(
        ConnectedDeviceActionResult(status: 'ok', device: serverLamp),
      );
      await lampCall;

      currentLamp = controller.connectedDevices.firstWhere(
        (ConnectedDevice d) => d.deviceId == lowLamp.deviceId,
      );
      expect(currentLamp.state, 'on');
      expect(currentLamp.attributes['power_w'], 12);

      // 2. MEDIUM risk toggle flips on -> off immediately before transport resolves.
      final Future<ConnectedDeviceActionResult?> heaterCall = controller
          .controlConnectedDevice(mediumHeater, action: 'turn_off');
      ConnectedDevice currentHeater = controller.connectedDevices.firstWhere(
        (ConnectedDevice d) => d.deviceId == mediumHeater.deviceId,
      );
      expect(currentHeater.state, 'off');
      expect(currentHeater.isToggleOn, isFalse);

      final ConnectedDevice serverHeater = mediumHeater.copyWith(
        state: 'off',
        attributes: const <String, Object?>{'value': false, 'mode': 'standby'},
      );
      heaterGate.complete(
        ConnectedDeviceActionResult(status: 'ok', device: serverHeater),
      );
      await heaterCall;

      currentHeater = controller.connectedDevices.firstWhere(
        (ConnectedDevice d) => d.deviceId == mediumHeater.deviceId,
      );
      expect(currentHeater.state, 'off');
      expect(currentHeater.attributes['mode'], 'standby');
    },
  );

  test(
    'controlConnectedDevice rolls back optimistic toggle on AssistantApiException, AssistantOfflineException, and unexpected pending approval',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      final ConnectedDevice lamp = _deskLamp(area: '');
      transport.connectedDevices.add(lamp);

      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);
      await controller.initialize();

      // 1. AssistantApiException rollback
      Completer<ConnectedDeviceActionResult> gate =
          Completer<ConnectedDeviceActionResult>();
      transport.deviceActionInterceptor = (_, __, ___) => gate.future;

      Future<ConnectedDeviceActionResult?> call = controller
          .controlConnectedDevice(controller.connectedDevices.single, action: 'turn_on');
      expect(controller.connectedDevices.single.isToggleOn, isTrue);

      gate.completeError(const AssistantApiException(502, 'Bridge error'));
      expect(await call, isNull);
      expect(controller.connectedDevices.single.state, 'off');
      expect(controller.connectedDevices.single.isToggleOn, isFalse);
      expect(controller.chatError, 'Bridge error');

      // 2. AssistantOfflineException rollback
      gate = Completer<ConnectedDeviceActionResult>();
      call = controller.controlConnectedDevice(
        controller.connectedDevices.single,
        action: 'turn_on',
      );
      expect(controller.connectedDevices.single.isToggleOn, isTrue);

      gate.completeError(const AssistantOfflineException('Offline'));
      expect(await call, isNull);
      expect(controller.connectedDevices.single.state, 'off');
      expect(controller.connectedDevices.single.isToggleOn, isFalse);
      expect(controller.isCoreOnline, isFalse);

      // 3. Unexpected pending_approval rollback (e.g. Taint Lock escalation on LOW device)
      gate = Completer<ConnectedDeviceActionResult>();
      call = controller.controlConnectedDevice(
        controller.connectedDevices.single,
        action: 'turn_on',
      );
      expect(controller.connectedDevices.single.isToggleOn, isTrue);

      const ApprovalRequestInfo escalatedApproval = ApprovalRequestInfo(
        approvalId: 'appr_taint_lamp',
        sessionId: 'sess_1',
        toolName: 'control_connected_device',
        arguments: <String, Object?>{
          'device_id': 'office_bridge:desk_lamp',
          'action': 'turn_on',
        },
        riskTier: 'high',
        expiresAt: '2026-12-16T10:00:00Z',
        taintSource: 'untrusted_external_content',
      );
      gate.complete(
        const ConnectedDeviceActionResult(
          status: 'pending_approval',
          approvalRequest: escalatedApproval,
          taintWarning: true,
        ),
      );
      final ConnectedDeviceActionResult? pendingRes = await call;
      expect(pendingRes?.isPendingApproval, isTrue);
      expect(controller.connectedDevices.single.state, 'off');
      expect(controller.connectedDevices.single.isToggleOn, isFalse);
      expect(controller.pendingApprovals.single.approvalId, 'appr_taint_lamp');
    },
  );

  test(
    'controlConnectedDevice uses a per-device sequence guard so stale responses or errors never clobber a newer toggle',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      final ConnectedDevice lamp = _deskLamp(area: '');
      transport.connectedDevices.add(lamp);

      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);
      await controller.initialize();

      final List<Completer<ConnectedDeviceActionResult>> gates =
          <Completer<ConnectedDeviceActionResult>>[];
      transport.deviceActionInterceptor = (_, __, ___) {
        final Completer<ConnectedDeviceActionResult> c =
            Completer<ConnectedDeviceActionResult>();
        gates.add(c);
        return c.future;
      };

      // Rapid toggle: turn_on (seq 1) followed immediately by turn_off (seq 2).
      final Future<ConnectedDeviceActionResult?> call1 = controller
          .controlConnectedDevice(
            controller.connectedDevices.single,
            action: 'turn_on',
          );
      expect(controller.connectedDevices.single.isToggleOn, isTrue);

      final Future<ConnectedDeviceActionResult?> call2 = controller
          .controlConnectedDevice(
            controller.connectedDevices.single,
            action: 'turn_off',
          );
      expect(controller.connectedDevices.single.isToggleOn, isFalse);
      expect(gates, hasLength(2));

      // Stale call1 fails AFTER call2 started -> MUST NOT clobber call2's state!
      gates[0].completeError(const AssistantApiException(500, 'Stale failure'));
      await call1;
      expect(controller.connectedDevices.single.state, 'off');
      expect(controller.connectedDevices.single.isToggleOn, isFalse);

      // Newer call2 succeeds with server state 'off'.
      gates[1].complete(
        ConnectedDeviceActionResult(
          status: 'ok',
          device: lamp.copyWith(
            state: 'off',
            attributes: const <String, Object?>{'value': false},
          ),
        ),
      );
      await call2;
      expect(controller.connectedDevices.single.state, 'off');
      expect(controller.connectedDevices.single.isToggleOn, isFalse);

      // Reverse race: seq 3 (turn_on) succeeds on server while seq 4 (turn_off) fails -> rolls back to seq 3's confirmed 'on' state.
      final Future<ConnectedDeviceActionResult?> call3 = controller
          .controlConnectedDevice(
            controller.connectedDevices.single,
            action: 'turn_on',
          );
      final Future<ConnectedDeviceActionResult?> call4 = controller
          .controlConnectedDevice(
            controller.connectedDevices.single,
            action: 'turn_off',
          );
      expect(controller.connectedDevices.single.isToggleOn, isFalse);

      gates[2].complete(
        ConnectedDeviceActionResult(
          status: 'ok',
          device: lamp.copyWith(
            state: 'on',
            attributes: const <String, Object?>{'value': true},
          ),
        ),
      );
      await call3;
      // Stale success from call3 must not flip UI while call4 is still in-flight.
      expect(controller.connectedDevices.single.isToggleOn, isFalse);

      gates[3].completeError(
        const AssistantApiException(502, 'Second call failed'),
      );
      await call4;
      // Call4 failed, so UI rolls back to server-confirmed 'on' from call3.
      expect(controller.connectedDevices.single.state, 'on');
      expect(controller.connectedDevices.single.isToggleOn, isTrue);
    },
  );

  test(
    'controlConnectedDevice NEVER optimistically mutates HIGH-risk toggle devices while awaiting server approval response',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      const ConnectedDevice frontLock = ConnectedDevice(
        bridgeId: 'home_bridge',
        deviceId: 'home_bridge:front_lock',
        externalId: 'front_lock',
        name: 'Khóa cửa chính',
        controlType: 'toggle',
        state: 'locked',
        attributes: <String, Object?>{'locked': true},
        riskTier: 'high',
      );
      transport.connectedDevices.add(frontLock);

      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);
      await controller.initialize();

      final Completer<ConnectedDeviceActionResult> gate =
          Completer<ConnectedDeviceActionResult>();
      transport.deviceActionInterceptor = (_, __, ___) => gate.future;

      int notifications = 0;
      controller.addListener(() => notifications += 1);

      final Future<ConnectedDeviceActionResult?> lockCall = controller
          .controlConnectedDevice(frontLock, action: 'turn_on');

      // HIGH-risk device must stay untouched before server responds.
      expect(controller.connectedDevices.single.state, 'locked');
      expect(controller.connectedDevices.single.isToggleOn, isFalse);
      expect(notifications, 0);

      gate.complete(
        const ConnectedDeviceActionResult(
          status: 'pending_approval',
          approvalRequest: ApprovalRequestInfo(
            approvalId: 'appr_lock_high_1',
            sessionId: 'sess_1',
            toolName: 'control_connected_device',
            arguments: <String, Object?>{
              'device_id': 'home_bridge:front_lock',
              'action': 'turn_on',
            },
            riskTier: 'high',
            expiresAt: '2026-12-16T10:00:00Z',
          ),
        ),
      );
      final ConnectedDeviceActionResult? res = await lockCall;

      expect(res?.isPendingApproval, isTrue);
      expect(controller.connectedDevices.single.state, 'locked');
      expect(controller.pendingApprovals.single.approvalId, 'appr_lock_high_1');
      expect(notifications, 1);
    },
  );

  testWidgets(
    'Home Bento toggle switch reflects optimistic flip immediately while request is in-flight and reverts visually on error',
    (WidgetTester tester) async {
      await tester.binding.setSurfaceSize(const Size(900, 1600));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      transport.connectedDevices.add(_deskLamp(name: 'Đèn bàn làm việc'));
      final Completer<ConnectedDeviceActionResult> gate =
          Completer<ConnectedDeviceActionResult>();
      transport.deviceActionInterceptor = (_, __, ___) => gate.future;

      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      final Finder switchFinder = find.byKey(
        const Key('connected_device_toggle_office_bridge:desk_lamp'),
      );
      expect(tester.widget<Switch>(switchFinder).value, isFalse);

      // Tap switch -> flips immediately on the next frame BEFORE transport completes.
      await tester.tap(switchFinder);
      await tester.pump();
      expect(tester.widget<Switch>(switchFinder).value, isTrue);

      // Server rejects -> switch cleanly snaps back to false.
      gate.completeError(const AssistantApiException(502, 'Bridge error'));
      await tester.pumpAndSettle();
      expect(tester.widget<Switch>(switchFinder).value, isFalse);
    },
  );

  test('CompanionController.dispose() calls transport.close()', () async {
    final FakeAssistantTransport transport = FakeAssistantTransport();
    final CompanionController controller = buildController(transport);

    await controller.initialize();
    expect(transport.closeCalls, 0);

    controller.dispose();
    expect(transport.closeCalls, 1);
  });

  test(
    'mid-flight refreshWorkspace during optimistic toggle preserves optimistic display and updates rollback baseline to fresh server state',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      transport.connectedDevices.add(
        _deskLamp(
          attributes: const <String, Object?>{'value': false, 'brightness': 10},
        ),
      );

      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);
      await controller.initialize();

      final Completer<ConnectedDeviceActionResult> toggleGate =
          Completer<ConnectedDeviceActionResult>();
      transport.deviceActionInterceptor = (_, __, ___) => toggleGate.future;

      final Future<ConnectedDeviceActionResult?> toggleCall = controller
          .controlConnectedDevice(
            controller.connectedDevices.single,
            action: 'turn_on',
          );
      expect(controller.connectedDevices.single.state, 'on');
      expect(controller.connectedDevices.single.isToggleOn, isTrue);

      // Server state updates while toggle is still in-flight.
      transport.connectedDevices[0] = _deskLamp(
        state: 'off',
        attributes: const <String, Object?>{'value': false, 'brightness': 80},
      );
      await controller.refreshWorkspace();

      // Optimistic display must remain 'on' until the in-flight toggle settles.
      expect(controller.connectedDevices.single.state, 'on');
      expect(controller.connectedDevices.single.isToggleOn, isTrue);

      // Toggle fails -> rollback restores the fresh server snapshot (brightness: 80), not stale brightness: 10.
      toggleGate.completeError(const AssistantApiException(502, 'Bridge fail'));
      await toggleCall;
      expect(controller.connectedDevices.single.state, 'off');
      expect(controller.connectedDevices.single.isToggleOn, isFalse);
      expect(controller.connectedDevices.single.attributes['brightness'], 80);
    },
  );

  test(
    'out-of-order rapid toggle completion (seq 2 fails before seq 1 succeeds) applies seq 1 server-confirmed state',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      final ConnectedDevice lamp = _deskLamp();
      transport.connectedDevices.add(lamp);

      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);
      await controller.initialize();

      final List<Completer<ConnectedDeviceActionResult>> gates =
          <Completer<ConnectedDeviceActionResult>>[];
      transport.deviceActionInterceptor = (_, __, ___) {
        final Completer<ConnectedDeviceActionResult> c =
            Completer<ConnectedDeviceActionResult>();
        gates.add(c);
        return c.future;
      };

      final Future<ConnectedDeviceActionResult?> call1 = controller
          .controlConnectedDevice(
            controller.connectedDevices.single,
            action: 'turn_on',
          );
      final Future<ConnectedDeviceActionResult?> call2 = controller
          .controlConnectedDevice(
            controller.connectedDevices.single,
            action: 'turn_off',
          );
      expect(gates, hasLength(2));
      expect(controller.connectedDevices.single.isToggleOn, isFalse);

      // Newer call2 fails FIRST while call1 is still in-flight.
      gates[1].completeError(const AssistantApiException(502, 'Second failed'));
      await call2;
      expect(controller.connectedDevices.single.state, 'off');

      // Earlier call1 succeeds AFTER call2 failed -> must apply server-confirmed 'on' instead of dropping it.
      gates[0].complete(
        ConnectedDeviceActionResult(
          status: 'ok',
          device: lamp.copyWith(
            state: 'on',
            attributes: const <String, Object?>{'value': true, 'power_w': 9},
          ),
        ),
      );
      await call1;
      expect(controller.connectedDevices.single.state, 'on');
      expect(controller.connectedDevices.single.isToggleOn, isTrue);
      expect(controller.connectedDevices.single.attributes['power_w'], 9);
    },
  );

  test(
    'refreshWorkspace resolves mixed parallel errors with deterministic priority (offline beats generic API error)',
    () async {
      final _ControlledWorkspaceTransport transport =
          _ControlledWorkspaceTransport();
      final CompanionController controller = buildController(transport);
      addTearDown(controller.dispose);
      await controller.initialize();
      expect(controller.isCoreOnline, isTrue);

      transport.sessionsGate = Completer<List<SessionSummary>>();
      transport.tasksGate = Completer<List<TaskItem>>();
      transport.devicesGate = Completer<List<ConnectedDevice>>();
      transport.alertsGate = Completer<List<BridgeAlertEvent>>();
      transport.approvalsGate = Completer<List<ApprovalRequestInfo>>();

      final Future<void> refresh = controller.refreshWorkspace();
      await Future<void>.delayed(Duration.zero);

      // API error finishes FIRST, offline error finishes SECOND.
      transport.sessionsGate!.completeError(
        const AssistantApiException(500, 'Internal error'),
      );
      await Future<void>.delayed(Duration.zero);
      transport.tasksGate!.completeError(
        const AssistantOfflineException('Connection dropped'),
      );
      transport.devicesGate!.complete(const <ConnectedDevice>[]);
      transport.alertsGate!.complete(const <BridgeAlertEvent>[]);
      transport.approvalsGate!.complete(const <ApprovalRequestInfo>[]);

      await refresh;
      expect(controller.isCoreOnline, isFalse);
    },
  );
}
