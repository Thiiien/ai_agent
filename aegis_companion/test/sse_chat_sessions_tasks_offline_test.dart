import 'dart:async';
import 'dart:convert';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_companion_app.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

void main() {
  PairedCredentials aliceCreds() => const PairedCredentials(
    baseUrl: 'http://192.168.1.10:8001',
    userId: 'alice',
    token: 'ag_alice_token_01',
  );

  testWidgets(
    'streams SSE tokens incrementally in real time and displays invoked tools and citations',
    (WidgetTester tester) async {
      final StreamController<String> sseController = StreamController<String>();
      final FakeAssistantTransport transport = FakeAssistantTransport()
        ..sseWireBuilder = (String message, String? sessionId) =>
            sseController.stream;

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('nav_assistant_fab')));
      await tester.pumpAndSettle();

      await tester.enterText(
        find.byKey(const Key('chat_input_field')),
        'Chính sách nghỉ phép năm nay thế nào?',
      );
      await tester.tap(find.byKey(const Key('chat_send_button')));
      await tester.pump();

      // User message appears immediately
      expect(find.text('Chính sách nghỉ phép năm nay thế nào?'), findsOneWidget);

      // Emit tool_call + first token chunk over SSE wire
      sseController.add(
        'event: tool_call\ndata: ${jsonEncode(<String, Object?>{
          'tool_name': 'search_personal_knowledge',
          'risk_tier': 'low',
          'phase': 'start',
        })}\n\n',
      );
      sseController.add(
        'event: token\ndata: ${jsonEncode(<String, String>{
          'text': 'Theo quy định nội bộ, ',
        })}\n\n',
      );
      await tester.pump();

      // Partial SSE text & live tool badge render BEFORE stream completes
      expect(find.textContaining('Theo quy định nội bộ, '), findsOneWidget);
      expect(
        find.textContaining('search_personal_knowledge'),
        findsOneWidget,
      );

      // Emit second token chunk + done with citations
      sseController.add(
        'event: token\ndata: ${jsonEncode(<String, String>{
          'text': 'bạn có 15 ngày phép/năm.',
        })}\n\n',
      );
      sseController.add(
        'event: done\ndata: ${jsonEncode(<String, Object?>{
          'session_id': 'sess_hr_01',
          'status': 'completed',
          'execution_mode': 'fast',
          'tool_calls': <Map<String, Object?>>[
            <String, Object?>{
              'tool_name': 'search_personal_knowledge',
              'risk_tier': 'low',
              'receipt_seq': 7,
            },
          ],
          'citations': <Map<String, String>>[
            <String, String>{
              'source': 'so_tay_nhan_su.md',
              'chunk_id': 'doc_hr#chunk_2',
            },
          ],
        })}\n\n',
      );
      await sseController.close();
      await tester.pumpAndSettle();

      expect(
        find.text('Theo quy định nội bộ, bạn có 15 ngày phép/năm.'),
        findsOneWidget,
      );
      expect(find.textContaining('so_tay_nhan_su.md'), findsOneWidget);
    },
  );

  testWidgets(
    'manages Sessions (start new, resume history, delete) and Tasks (create, complete, delete) in Không gian Cá nhân',
    (WidgetTester tester) async {
      final FakeAssistantTransport transport = FakeAssistantTransport();
      transport.sessions.add(
        const SessionDetail(
          summary: SessionSummary(
            sessionId: 'sess_saved_1',
            title: 'Kế hoạch quý 4',
            summary: 'Thảo luận mục tiêu Q4',
            turnCount: 1,
            createdAt: '2026-12-15T08:00:00Z',
            updatedAt: '2026-12-15T08:05:00Z',
          ),
          messages: <ChatMessage>[
            ChatMessage(
              id: 'm1',
              role: 'user',
              text: 'Tóm tắt mục tiêu quý 4',
            ),
            ChatMessage(
              id: 'm2',
              role: 'assistant',
              text: 'Hoàn thành ra mắt ứng dụng Aegis trên di động.',
            ),
          ],
        ),
      );

      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Open Công việc & Phiên tab
      await tester.tap(find.byKey(const Key('nav_tab_workspace')));
      await tester.pumpAndSettle();

      expect(find.text('Kế hoạch quý 4'), findsOneWidget);

      // Add a new Task
      await tester.enterText(
        find.byKey(const Key('new_task_title_field')),
        'Gửi biên bản họp cho nhóm',
      );
      await tester.enterText(
        find.byKey(const Key('new_task_due_field')),
        '2026-12-25',
      );
      await tester.tap(find.byKey(const Key('add_task_button')));
      await tester.pumpAndSettle();

      expect(find.text('Gửi biên bản họp cho nhóm'), findsOneWidget);
      expect(find.textContaining('2026-12-25'), findsOneWidget);

      // Toggle Task done
      await tester.tap(find.byKey(const Key('task_toggle_1')));
      await tester.pumpAndSettle();
      expect(transport.tasks.single.isCompleted, isTrue);

      // Delete Task
      await tester.tap(find.byKey(const Key('task_delete_1')));
      await tester.pumpAndSettle();
      expect(find.text('Gửi biên bản họp cho nhóm'), findsNothing);

      // Tap saved Session to load history in Trợ lý tab
      await tester.tap(find.text('Kế hoạch quý 4'));
      await tester.pumpAndSettle();

      expect(
        find.text('Hoàn thành ra mắt ứng dụng Aegis trên di động.'),
        findsOneWidget,
      );

      // Start a brand-new Session from Trợ lý header
      await tester.tap(find.byKey(const Key('new_session_button')));
      await tester.pumpAndSettle();
      expect(
        find.text('Hoàn thành ra mắt ứng dụng Aegis trên di động.'),
        findsNothing,
      );

      // Return to Công việc & Phiên via back button and delete saved Session
      await tester.tap(find.byKey(const Key('assistant_back_button')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('session_delete_sess_saved_1')));
      await tester.pumpAndSettle();
      expect(find.text('Kế hoạch quý 4'), findsNothing);
    },
  );

  testWidgets(
    'displays transparent offline status banner when Assistant Core is unreachable and clears upon reconnect',
    (WidgetTester tester) async {
      final FakeAssistantTransport transport = FakeAssistantTransport(
        isOffline: true,
      );
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(initialCredentials: aliceCreds()),
        transport: transport,
        voice: InMemoryVoiceAdapter(),
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );

      await tester.pumpWidget(AegisCompanionApp(controller: controller));
      await tester.pumpAndSettle();

      // Still paired (credentials preserved) and transparent offline banner visible
      expect(controller.isPaired, isTrue);
      expect(find.byKey(const Key('offline_status_banner')), findsOneWidget);

      // Bring Assistant Core back online and tap Retry
      transport.isOffline = false;
      await tester.tap(find.byKey(const Key('offline_retry_button')));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('offline_status_banner')), findsNothing);
      expect(controller.isCoreOnline, isTrue);
    },
  );
}
