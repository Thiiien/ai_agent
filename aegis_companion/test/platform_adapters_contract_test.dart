import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/platform_adapters/in_memory_adapters.dart';
import 'package:aegis_companion/platform_adapters/ios_device_capability_adapter.dart';
import 'package:aegis_companion/platform_adapters/method_channel_adapters.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'test_helpers/fake_assistant_transport.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test(
    'MethodChannelSecureVault, MethodChannelQrScanner, MethodChannelBiometricAdapter, and MethodChannelDeviceCapabilityAdapter honor channel contracts',
    () async {
      final TestDefaultBinaryMessenger messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

      Map<String, Object?>? nativeVaultStore;
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.vault,
        (MethodCall call) async {
          switch (call.method) {
            case 'readCredentials':
              return nativeVaultStore;
            case 'writeCredentials':
              nativeVaultStore = Map<String, Object?>.from(
                call.arguments as Map<Object?, Object?>,
              );
              return null;
            case 'clearCredentials':
              nativeVaultStore = null;
              return null;
            default:
              return null;
          }
        },
      );

      messenger.setMockMethodCallHandler(
        PlatformChannelNames.qr,
        (MethodCall call) async =>
            '{"type":"aegis.pair.v1","base_url":"http://192.168.1.50:8001","user_id":"alice","token":"ag_1"}',
      );

      messenger.setMockMethodCallHandler(
        PlatformChannelNames.biometric,
        (MethodCall call) async => call.method == 'isAvailable' || call.method == 'authenticate',
      );

      bool allowBackgroundCollector = true;
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.capabilities,
        (MethodCall call) async {
          if (call.method == 'getSupportedCapabilities') {
            return <Map<String, Object?>>[
              <String, Object?>{
                'id': 'calendar.read',
                'title': 'Lịch biểu',
                'description': 'Đọc lịch cá nhân',
                'supportedOnPlatform': true,
                'enabled': true,
                'permissionGranted': true,
                'riskTier': 'low',
              },
              <String, Object?>{
                'id': 'notifications.read',
                'title': 'Thông báo',
                'description': 'Đọc thông báo đến',
                'supportedOnPlatform': false,
                'enabled': false,
                'permissionGranted': false,
                'riskTier': 'low',
              },
            ];
          }
          if (call.method == 'setBackgroundNotificationCollectorEnabled') {
            final Map<Object?, Object?> args =
                call.arguments as Map<Object?, Object?>;
            final bool requested = (args['enabled'] as bool?) ?? false;
            return requested && allowBackgroundCollector;
          }
          return null;
        },
      );

      final MethodChannelSecureVault vault = MethodChannelSecureVault();
      expect(await vault.readCredentials(), isNull);

      await vault.writeCredentials(
        const PairedCredentials(
          baseUrl: 'http://192.168.1.50:8001',
          userId: 'alice',
          token: 'ag_1',
        ),
      );
      final PairedCredentials? loaded = await vault.readCredentials();
      expect(loaded, isNotNull);
      expect(loaded!.baseUrl, 'http://192.168.1.50:8001');
      expect(loaded.userId, 'alice');
      expect(loaded.token, 'ag_1');

      await vault.clearCredentials();
      expect(await vault.readCredentials(), isNull);

      List<String> nativeFavorites = <String>[];
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.preferences,
        (MethodCall call) async {
          switch (call.method) {
            case 'readFavoriteDeviceIds':
              return nativeFavorites;
            case 'writeFavoriteDeviceIds':
              nativeFavorites = (call.arguments as List<Object?>)
                  .whereType<String>()
                  .toList();
              return null;
            default:
              return null;
          }
        },
      );
      addTearDown(() {
        messenger.setMockMethodCallHandler(
          PlatformChannelNames.preferences,
          null,
        );
      });
      final MethodChannelPreferencesAdapter prefs =
          MethodChannelPreferencesAdapter();
      expect(await prefs.readFavoriteDeviceIds(), isEmpty);
      await prefs.writeFavoriteDeviceIds(<String>{'b1:lamp_1', 'b1:fan_2'});
      expect(
        await prefs.readFavoriteDeviceIds(),
        equals(<String>{'b1:lamp_1', 'b1:fan_2'}),
      );

      final MethodChannelQrScanner qr = MethodChannelQrScanner();
      final String? scanned = await qr.scanQrCode();
      expect(QrPairingPayload.parse(scanned!).userId, 'alice');

      // Canceling the camera scanner returns null cleanly without throwing
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.qr,
        (MethodCall call) async => null,
      );
      expect(await qr.scanQrCode(), isNull);

      // Camera permission denial maps PlatformException to QrScannerException with clean Vietnamese text (no raw PlatformException)
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.qr,
        (MethodCall call) async {
          throw PlatformException(
            code: 'CAMERA_PERMISSION_DENIED',
            message:
                'Chưa cấp quyền Camera — vui lòng cấp quyền để quét hoặc dán mã QR thủ công.',
          );
        },
      );
      await expectLater(
        () => qr.scanQrCode(),
        throwsA(
          isA<QrScannerException>()
              .having(
                (QrScannerException e) => e.code,
                'code',
                'CAMERA_PERMISSION_DENIED',
              )
              .having(
                (QrScannerException e) => e.message,
                'message',
                'Chưa cấp quyền Camera — vui lòng cấp quyền để quét hoặc dán mã QR thủ công.',
              )
              .having(
                (QrScannerException e) => e.toString(),
                'toString',
                allOf(
                  equals(
                    'Chưa cấp quyền Camera — vui lòng cấp quyền để quét hoặc dán mã QR thủ công.',
                  ),
                  isNot(contains('PlatformException')),
                ),
              ),
        ),
      );

      // MissingPluginException maps to a friendly QrScannerException
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.qr,
        null,
      );
      await expectLater(
        () => qr.scanQrCode(),
        throwsA(
          isA<QrScannerException>().having(
            (QrScannerException e) => e.toString(),
            'toString',
            allOf(
              isNotEmpty,
              isNot(contains('MissingPluginException')),
              isNot(contains('PlatformException')),
            ),
          ),
        ),
      );

      final MethodChannelBiometricAdapter bio = MethodChannelBiometricAdapter();
      expect(await bio.isAvailable(), isTrue);
      expect(await bio.authenticate(reason: 'Duyệt lệnh nhạy cảm'), isTrue);

      // Fail-closed on native PlatformException (e.g. lockout / cancelled / hardware error)
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.biometric,
        (MethodCall call) async {
          throw PlatformException(
            code: 'BIOMETRIC_LOCKOUT',
            message: 'Quá số lần thử sinh trắc học.',
          );
        },
      );
      expect(await bio.isAvailable(), isFalse);
      expect(await bio.authenticate(reason: 'Duyệt lệnh nhạy cảm'), isFalse);

      final MethodChannelDeviceCapabilityAdapter caps =
          MethodChannelDeviceCapabilityAdapter();
      final List<DeviceCapabilityDescriptor> list =
          await caps.getSupportedCapabilities();
      expect(list, hasLength(2));
      expect(list.first.supportedOnPlatform, isTrue);
      expect(list.last.supportedOnPlatform, isFalse);
      expect(await caps.setBackgroundNotificationCollectorEnabled(true), isTrue);
      allowBackgroundCollector = false;
      expect(
        await caps.setBackgroundNotificationCollectorEnabled(true),
        isFalse,
      );
      expect(
        await caps.setBackgroundNotificationCollectorEnabled(false),
        isFalse,
      );
    },
  );

  test(
    'MethodChannelVoiceAdapter and MethodChannelDeepLinkBridge bridge native STT/TTS and aegis://assist?mode=voice',
    () async {
      final TestDefaultBinaryMessenger messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

      String? startedLocale;
      Map<String, Object?>? spokenPayload;
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.voice,
        (MethodCall call) async {
          switch (call.method) {
            case 'checkMicrophonePermission':
            case 'requestMicrophonePermission':
              return 'granted';
            case 'startListening':
              final Map<Object?, Object?> args =
                  call.arguments as Map<Object?, Object?>;
              startedLocale = args['localeId'] as String?;
              return null;
            case 'stopListening':
              return null;
            case 'speak':
              spokenPayload = Map<String, Object?>.from(
                call.arguments as Map<Object?, Object?>,
              );
              return null;
            case 'stopSpeaking':
              return null;
            default:
              return null;
          }
        },
      );

      messenger.setMockMethodCallHandler(
        PlatformChannelNames.deepLink,
        (MethodCall call) async =>
            call.method == 'getInitialLink' ? 'aegis://assist?mode=voice' : null,
      );

      final MethodChannelVoiceAdapter voice = MethodChannelVoiceAdapter();
      expect(
        await voice.checkMicrophonePermission(),
        VoicePermissionStatus.granted,
      );

      final List<VoiceTranscriptUpdate> updates = <VoiceTranscriptUpdate>[];
      final StreamSubscription<VoiceTranscriptUpdate> sub = voice
          .startListening(localeId: 'vi-VN')
          .listen(updates.add);
      await Future<void>.delayed(Duration.zero);
      expect(startedLocale, 'vi-VN');

      // Simulate native Android/iOS SpeechRecognizer pushing partial + final transcript
      await messenger.handlePlatformMessage(
        PlatformChannelNames.voice.name,
        const StandardMethodCodec().encodeMethodCall(
          const MethodCall('onTranscript', <String, Object?>{
            'text': 'Mở lịch hôm nay',
            'isFinal': true,
          }),
        ),
        (_) {},
      );
      await Future<void>.delayed(Duration.zero);
      expect(updates, hasLength(1));
      expect(updates.single.text, 'Mở lịch hôm nay');
      expect(updates.single.isFinal, isTrue);

      await sub.cancel();
      await voice.stopListening();
      await voice.speak(text: 'Bạn có 2 cuộc họp.', localeId: 'vi-VN');
      expect(spokenPayload?['text'], 'Bạn có 2 cuộc họp.');
      expect(spokenPayload?['localeId'], 'vi-VN');

      // DeepLink bridge routes initialLink + runtime onDeepLink to CompanionController
      final InMemoryVoiceAdapter fakeVoice = InMemoryVoiceAdapter();
      final CompanionController controller = CompanionController(
        vault: InMemorySecureVault(
          initialCredentials: const PairedCredentials(
            baseUrl: 'http://192.168.1.10:8001',
            userId: 'alice',
            token: 'ag_alice_token_01',
          ),
        ),
        transport: FakeAssistantTransport(),
        voice: fakeVoice,
        biometric: InMemoryBiometricAdapter(),
        capabilities: InMemoryDeviceCapabilityAdapter(),
        qrScanner: InMemoryQrScanner(),
      );
      await controller.initialize();

      final MethodChannelDeepLinkBridge bridge = MethodChannelDeepLinkBridge(
        onLink: controller.handleIncomingLink,
      );
      final String? initial = await bridge.consumeInitialLink();
      expect(initial, 'aegis://assist?mode=voice');
      await controller.handleIncomingLink(initial);
      expect(fakeVoice.isListening, isTrue);
    },
  );

  test(
    'parseSseByteStream decodes approval_required and error SSE frames accurately',
    () async {
      final Stream<List<int>> raw = Stream<List<int>>.fromIterable(<List<int>>[
        utf8.encode(
          ': keepalive\n'
          'event: approval_required\n'
          'data: {"approval_id":"appr_12","session_id":"s_9","tool_name":"delete_sandbox_file","arguments":{"path":"secret.md"},"risk_tier":"high","expires_at":"2026-12-15T12:00:00Z"}\n\n'
          'event: error\n'
          'data: {"detail":"Luồng bị ngắt"}\n\n',
        ),
      ]);
      final List<ChatStreamEvent> events = await parseSseByteStream(raw).toList();
      expect(events, hasLength(2));
      expect(events[0], isA<ChatApprovalRequiredEvent>());
      final ChatApprovalRequiredEvent appr =
          events[0] as ChatApprovalRequiredEvent;
      expect(appr.approval.approvalId, 'appr_12');
      expect(appr.approval.toolName, 'delete_sandbox_file');
      expect(events[1], isA<ChatErrorEvent>());
      expect((events[1] as ChatErrorEvent).message, 'Luồng bị ngắt');
    },
  );

  test(
    'Android Native Kotlin & iOS Swift/AppIntents host adapters declare system assist entrypoints, OTP masking, and all 5 Device Action contracts with zero deferred Call/SMS permissions',
    () {
      // 1. Offline SDK-only rule: pubspec.yaml has zero external pub.dev runtime dependencies
      final String pubspec = File('pubspec.yaml').readAsStringSync();
      expect(pubspec.contains('web_socket_channel'), isFalse);
      expect(pubspec.contains('http:'), isFalse);
      expect(pubspec.contains('shared_preferences'), isFalse);

      // 2. AndroidManifest.xml registers ACTION_ASSIST, Quick Settings Tile, Home Screen AppWidget, NotificationListenerService, CollectorService, scoped BROWSABLE aegis://assist, and 5 action permissions (zero Call/SMS)
      final String manifest = File(
        'android/app/src/main/AndroidManifest.xml',
      ).readAsStringSync();
      expect(manifest, contains('android.intent.action.ASSIST'));
      expect(manifest, contains('android.service.quicksettings.action.QS_TILE'));
      expect(manifest, contains('android.appwidget.action.APPWIDGET_UPDATE'));
      expect(manifest, contains('.AegisQuickAssistWidgetProvider'));
      expect(manifest, contains('@xml/aegis_quick_assist_widget_info'));
      expect(manifest, contains('android:host="assist"'));
      expect(manifest, isNot(contains('android:host="pair"')));
      expect(manifest, isNot(contains('com.google.zxing.client.android.SCAN')));
      expect(manifest, contains('.AegisQrCaptureActivity'));
      expect(manifest, contains('android.permission.CAMERA'));
      expect(
        manifest,
        contains('android.service.notification.NotificationListenerService'),
      );
      expect(manifest, contains('.AegisQuickAssistTileService'));
      expect(manifest, contains('.AegisNotificationListenerService'));
      expect(manifest, contains('.AegisNotificationCollectorService'));
      expect(manifest, contains('android.permission.READ_CALENDAR'));
      expect(manifest, contains('android.permission.WRITE_CALENDAR'));
      expect(manifest, contains('android.permission.READ_CONTACTS'));
      expect(manifest, contains('com.android.alarm.permission.SET_ALARM'));
      expect(manifest, contains('android.permission.USE_BIOMETRIC'));
      expect(manifest, isNot(contains('CALL_PHONE')));
      expect(manifest, isNot(contains('SEND_SMS')));
      expect(manifest, isNot(contains('READ_SMS')));

      // Home Screen Quick-Assist Widget provider, layout, and metadata XML exist and target aegis://assist?mode=voice
      final String widgetKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AegisQuickAssistWidgetProvider.kt',
      ).readAsStringSync();
      expect(widgetKt, contains('AppWidgetProvider'));
      expect(widgetKt, contains('aegis://assist?mode=voice'));
      expect(
        File(
          'android/app/src/main/res/layout/aegis_quick_assist_widget.xml',
        ).existsSync(),
        isTrue,
      );
      expect(
        File(
          'android/app/src/main/res/xml/aegis_quick_assist_widget_info.xml',
        ).existsSync(),
        isTrue,
      );

      final String mainActivityKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/MainActivity.kt',
      ).readAsStringSync();
      expect(mainActivityKt, contains('vn.aegis.companion/biometric'));
      expect(mainActivityKt, contains('BiometricPrompt'));
      expect(mainActivityKt, contains('KeyguardManager'));
      expect(
        mainActivityKt,
        isNot(contains('com.google.zxing.client.android.SCAN')),
      );
      expect(mainActivityKt, contains('AegisQrCaptureActivity'));
      expect(mainActivityKt, contains('REQ_CAMERA_QR'));
      expect(mainActivityKt, contains('isForegroundActive'));

      // Background notification buffering is gated by foreground state OR explicit collector toggle
      // and isolates malformed third-party notifications so they never crash the listener process.
      final String notifListenerKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AegisNotificationListenerService.kt',
      ).readAsStringSync();
      expect(notifListenerKt, contains('MainActivity.isForegroundActive'));
      expect(
        notifListenerKt,
        contains('AegisNotificationCollectorService.isCollectorEnabled'),
      );
      expect(notifListenerKt, contains('Log.w('));
      expect(
        RegExp(r'onNotificationPosted[\s\S]*?try\s*\{[\s\S]*?catch\s*\(').hasMatch(notifListenerKt),
        isTrue,
      );
      expect(
        RegExp(r'extractRedactedEntry[\s\S]*?try\s*\{[\s\S]*?catch\s*\(').hasMatch(notifListenerKt),
        isTrue,
      );

      // 3. Android Kotlin capability handler & OTP redactor implement all 5 Device Action groups and aegis://assist?mode=voice
      final String otpKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/OtpRedactor.kt',
      ).readAsStringSync();
      expect(otpKt, contains('[REDACTED-OTP]'));
      // Android ICU regex rejects inline (?U); must use Android-safe Pattern flags instead.
      expect(otpKt, isNot(contains('(?U')));
      expect(otpKt, contains('Pattern.CASE_INSENSITIVE'));

      final String tileKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AegisQuickAssistTileService.kt',
      ).readAsStringSync();
      expect(tileKt, contains('aegis://assist?mode=voice'));

      final String collectorKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AegisNotificationCollectorService.kt',
      ).readAsStringSync();
      expect(
        collectorKt,
        contains('fun setCollectorRunning(context: Context, enabled: Boolean): Boolean'),
      );
      expect(
        RegExp(r'setCollectorRunning[\s\S]*?try\s*\{[\s\S]*?catch\s*\(').hasMatch(collectorKt),
        isTrue,
      );
      expect(
        RegExp(r'onStartCommand[\s\S]*?try\s*\{[\s\S]*?startForeground[\s\S]*?catch\s*\([\s\S]*?stopSelf\(').hasMatch(collectorKt),
        isTrue,
      );
      expect(collectorKt, contains('START_NOT_STICKY'));

      final String capKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AndroidCapabilityHandler.kt',
      ).readAsStringSync();
      expect(capKt, contains('Manifest.permission.POST_NOTIFICATIONS'));
      expect(capKt, contains('Build.VERSION_CODES.TIRAMISU'));
      expect(capKt, contains('REQ_POST_NOTIFICATIONS'));
      for (final String actionId in const <String>[
        'notifications.read',
        'calendar.read',
        'calendar.write',
        'contacts.search',
        'alarms.set',
        'apps.launch',
      ]) {
        expect(capKt, contains(actionId));
      }

      // 4. iOS Info.plist, AppDelegate.swift, and AegisAppIntents.swift wire EventKit, Contacts, UNUserNotificationCenter, and OpenAegisVoiceAssistIntent -> aegis://assist?mode=voice
      final String plist = File('ios/Runner/Info.plist').readAsStringSync();
      expect(plist, contains('NSCameraUsageDescription'));
      expect(plist, contains('NSCalendarsUsageDescription'));
      expect(plist, contains('NSContactsUsageDescription'));
      expect(plist, contains('NSRemindersUsageDescription'));
      expect(plist, contains('NSFaceIDUsageDescription'));

      final String appDelegateSwift = File(
        'ios/Runner/AppDelegate.swift',
      ).readAsStringSync();
      expect(appDelegateSwift, contains('vn.aegis.companion/capabilities'));
      expect(appDelegateSwift, contains('vn.aegis.companion/biometric'));
      expect(appDelegateSwift, contains('LocalAuthentication'));
      expect(appDelegateSwift, contains('LAContext'));
      expect(appDelegateSwift, contains('deviceOwnerAuthentication'));
      expect(appDelegateSwift, contains('AVCaptureSession'));
      expect(appDelegateSwift, contains('AVCaptureMetadataOutput'));
      expect(appDelegateSwift, contains('ALARM_NOTIFICATION_FAILED'));
      expect(appDelegateSwift, contains('EventKit'));
      expect(appDelegateSwift, contains('Contacts'));
      expect(appDelegateSwift, contains('UserNotifications'));

      final String sceneDelegateSwift = File(
        'ios/Runner/SceneDelegate.swift',
      ).readAsStringSync();
      expect(
        sceneDelegateSwift,
        contains('AppDelegate.sharedDeepLinkHandler?.dispatch(url: url)'),
      );

      final String intentsSwift = File(
        'ios/Runner/AegisAppIntents.swift',
      ).readAsStringSync();
      expect(
        intentsSwift,
        contains(IosDeviceCapabilityAdapter.voiceAssistIntentIdentifier),
      );
      expect(
        intentsSwift,
        contains(IosDeviceCapabilityAdapter.quickAssistDeepLink),
      );

      final String pbxproj = File(
        'ios/Runner.xcodeproj/project.pbxproj',
      ).readAsStringSync();
      expect(pbxproj, contains('AegisAppIntents.swift'));
    },
  );

  test(
    'Android contacts.search uses CONTENT_FILTER_URI with Uri.encode for Vietnamese case-insensitive and phone-segment matching',
    () {
      final String capKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AndroidCapabilityHandler.kt',
      ).readAsStringSync();
      expect(capKt, contains('ContactsContract.Contacts.CONTENT_FILTER_URI'));
      expect(capKt, contains('Uri.encode(query)'));
      expect(capKt, isNot(contains('DISPLAY_NAME_PRIMARY} LIKE ?')));
    },
  );

  test(
    'Android runtime permission handlers complete prior pending results on rapid re-request and clean up in onDestroy',
    () {
      final String capKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AndroidCapabilityHandler.kt',
      ).readAsStringSync();
      final String mainActivityKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/MainActivity.kt',
      ).readAsStringSync();

      // AndroidCapabilityHandler decouples capability vs collector permission flows and cleans up both on teardown
      expect(capKt, contains('fun disposePendingPermissions()'));
      expect(capKt, contains('private fun completePendingCapabilityPermission()'));
      expect(
        capKt,
        contains('private fun completePendingCollectorPermission(enabled: Boolean)'),
      );
      final RegExp disposeBody = RegExp(
        r'fun disposePendingPermissions\(\) \{[\s\S]*?\n    \}',
      );
      final String? disposeMatch = disposeBody.stringMatch(capKt);
      expect(disposeMatch, isNotNull);
      expect(disposeMatch, contains('completePendingCapabilityPermission()'));
      expect(
        disposeMatch,
        contains('completePendingCollectorPermission(false)'),
      );

      final RegExp onReqPermBody = RegExp(
        r'fun onRequestPermissionsResult\([\s\S]*?\n    \}',
      );
      final String? onReqPermMatch = onReqPermBody.stringMatch(capKt);
      expect(onReqPermMatch, isNotNull);
      expect(onReqPermMatch, contains('pendingCollectorResult != null'));
      expect(onReqPermMatch, contains('completePendingCapabilityPermission()'));
      expect(onReqPermMatch, isNot(contains('disposePendingPermissions()')));

      final RegExp reqRuntimeBody = RegExp(
        r'private fun requestRuntimePermissions\([\s\S]*?\n    \}',
      );
      final String? reqRuntimeMatch = reqRuntimeBody.stringMatch(capKt);
      expect(reqRuntimeMatch, isNotNull);
      expect(
        reqRuntimeMatch!.indexOf('completePendingCapabilityPermission()'),
        lessThan(reqRuntimeMatch.indexOf('pendingPermissionResult = result')),
      );
      expect(
        reqRuntimeMatch.indexOf('completePendingCapabilityPermission()'),
        isNonNegative,
      );
      expect(reqRuntimeMatch, isNot(contains('disposePendingPermissions()')));

      // notifications.read Settings intent launch is guarded against ActivityNotFoundException
      final RegExp notifSettingsBranch = RegExp(
        r'"notifications\.read" -> \{[\s\S]*?ACTION_NOTIFICATION_LISTENER_SETTINGS[\s\S]*?result\.success\(',
      );
      final String? notifSettingsMatch = notifSettingsBranch.stringMatch(capKt);
      expect(notifSettingsMatch, isNotNull);
      expect(notifSettingsMatch, contains('catch (_: ActivityNotFoundException)'));

      // MainActivity completes prior pendingMicPermissionResult before overwriting and guards all teardown completions in onDestroy()
      final RegExp micBranch = RegExp(
        r'"requestMicrophonePermission" -> \{[\s\S]*?REQ_RECORD_AUDIO[\s\S]*?\}',
      );
      final String? micBranchMatch = micBranch.stringMatch(mainActivityKt);
      expect(micBranchMatch, isNotNull);
      expect(
        micBranchMatch,
        contains('completePendingMicPermission("denied")'),
      );

      final RegExp onDestroyBody = RegExp(
        r'override fun onDestroy\(\) \{[\s\S]*?super\.onDestroy\(\)[\s\S]*?\}',
      );
      final String? onDestroyMatch = onDestroyBody.stringMatch(mainActivityKt);
      expect(onDestroyMatch, isNotNull);
      expect(
        RegExp(
          r'pendingBiometricResult = null[\s\S]*?try \{[\s\S]*?pendingBio\.success\(false\)[\s\S]*?catch \(_: Exception\)',
        ).hasMatch(onDestroyMatch!),
        isTrue,
      );
      expect(
        RegExp(
          r'private fun completePendingQrSuccess[\s\S]*?pendingQrScanResult = null[\s\S]*?try \{[\s\S]*?pending\.success\(value\)[\s\S]*?catch \(_: Exception\)',
        ).hasMatch(mainActivityKt),
        isTrue,
      );
      expect(
        onDestroyMatch,
        contains('completePendingQrSuccess(null)'),
      );
      expect(
        onDestroyMatch,
        contains('completePendingMicPermission("denied")'),
      );
      expect(
        onDestroyMatch,
        contains('capabilityHandler.disposePendingPermissions()'),
      );
    },
  );

  test(
    'Android alarms.set and apps.launch catch ActivityNotFoundException and return clear Vietnamese errors',
    () async {
      final String capKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AndroidCapabilityHandler.kt',
      ).readAsStringSync();

      expect(capKt, contains('import android.content.ActivityNotFoundException'));
      expect(capKt, contains('catch (_: ActivityNotFoundException)'));

      final RegExp setAlarmBody = RegExp(
        r'private fun setAlarmOrTimer\([\s\S]*?\n    \}',
      );
      final String? setAlarmMatch = setAlarmBody.stringMatch(capKt);
      expect(setAlarmMatch, isNotNull);
      expect(setAlarmMatch, isNot(contains('activity.startActivity(')));
      expect(setAlarmMatch, contains('startActivityOrThrow('));
      expect(setAlarmMatch, contains('đồng hồ'));

      final RegExp launchAppBody = RegExp(
        r'private fun launchAppOrMap\([\s\S]*?\n    \}',
      );
      final String? launchAppMatch = launchAppBody.stringMatch(capKt);
      expect(launchAppMatch, isNotNull);
      expect(launchAppMatch, contains('catch (_: ActivityNotFoundException)'));
      expect(launchAppMatch, contains('startActivityOrThrow('));
      expect(launchAppMatch, contains('bản đồ hoặc trình duyệt'));

      // Verify MethodChannelDeviceCapabilityAdapter propagates native Vietnamese error message cleanly
      final TestDefaultBinaryMessenger messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(
        PlatformChannelNames.capabilities,
        (MethodCall call) async {
          if (call.method == 'executeAction') {
            throw PlatformException(
              code: 'ACTION_FAILED',
              message: 'Thiết bị không có ứng dụng đồng hồ hỗ trợ đặt báo thức.',
            );
          }
          return null;
        },
      );
      addTearDown(() {
        messenger.setMockMethodCallHandler(
          PlatformChannelNames.capabilities,
          null,
        );
      });

      final MethodChannelDeviceCapabilityAdapter caps =
          MethodChannelDeviceCapabilityAdapter();
      await expectLater(
        () => caps.executeAction('alarms.set', const <String, Object?>{
          'kind': 'alarm',
          'hour': 7,
          'minute': 0,
        }),
        throwsA(
          isA<DeviceActionException>()
              .having(
                (DeviceActionException e) => e.message,
                'message',
                'Thiết bị không có ứng dụng đồng hồ hỗ trợ đặt báo thức.',
              )
              .having(
                (DeviceActionException e) => e.toString(),
                'toString',
                'Thiết bị không có ứng dụng đồng hồ hỗ trợ đặt báo thức.',
              )
              .having(
                (DeviceActionException e) => e.code,
                'code',
                'ACTION_FAILED',
              ),
        ),
      );
    },
  );

  test(
    'Android built-in offline QR scanner embeds zxing-android-embedded with portrait AegisQrCaptureActivity, on-demand CAMERA permission, and zero external ZXing intent shortcut',
    () {
      final String gradleKts = File(
        'android/app/build.gradle.kts',
      ).readAsStringSync();
      expect(
        gradleKts,
        contains('com.journeyapps:zxing-android-embedded:4.3.0'),
      );

      final File captureActivityFile = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/AegisQrCaptureActivity.kt',
      );
      expect(captureActivityFile.existsSync(), isTrue);
      final String captureKt = captureActivityFile.readAsStringSync();
      expect(
        captureKt,
        contains('import com.journeyapps.barcodescanner.CaptureActivity'),
      );
      expect(captureKt, contains('class AegisQrCaptureActivity : CaptureActivity()'));

      final String manifest = File(
        'android/app/src/main/AndroidManifest.xml',
      ).readAsStringSync();
      expect(manifest, contains('android.permission.CAMERA'));
      expect(manifest, isNot(contains('com.google.zxing.client.android.SCAN')));
      final RegExp captureActivityTag = RegExp(
        r'<activity[^>]*android:name="\.AegisQrCaptureActivity"[^>]*/>',
      );
      final String? activityDecl = captureActivityTag.stringMatch(manifest);
      expect(activityDecl, isNotNull);
      expect(activityDecl, contains('android:screenOrientation="portrait"'));
      expect(activityDecl, contains('android:exported="false"'));
      expect(activityDecl, contains('android:stateNotNeeded="true"'));
      expect(activityDecl, contains('android:theme="@style/zxing_CaptureTheme"'));
      expect(
        activityDecl,
        contains('android:windowSoftInputMode="stateAlwaysHidden"'),
      );

      final String mainActivityKt = File(
        'android/app/src/main/kotlin/vn/aegis/aegis_companion/MainActivity.kt',
      ).readAsStringSync();
      expect(
        mainActivityKt,
        isNot(contains('com.google.zxing.client.android.SCAN')),
      );
      expect(mainActivityKt, contains('private const val REQ_CAMERA_QR = 4104'));

      // Never requests CAMERA permission at app boot in onCreate
      final RegExp onCreateBody = RegExp(
        r'override fun onCreate\([\s\S]*?\n    \}',
      );
      final String? onCreateMatch = onCreateBody.stringMatch(mainActivityKt);
      expect(onCreateMatch, isNotNull);
      expect(onCreateMatch, isNot(contains('CAMERA')));

      // launchQrCodeScanner checks CAMERA permission on demand and completes prior pending result before overwriting
      final RegExp launchQrBody = RegExp(
        r'private fun launchQrCodeScanner\([\s\S]*?\n    \}',
      );
      final String? launchQrMatch = launchQrBody.stringMatch(mainActivityKt);
      expect(launchQrMatch, isNotNull);
      expect(launchQrMatch, contains('Manifest.permission.CAMERA'));
      expect(launchQrMatch, contains('REQ_CAMERA_QR'));
      expect(launchQrMatch, contains('startEmbeddedQrCapture()'));

      // onRequestPermissionsResult handles REQ_CAMERA_QR grant vs CAMERA_PERMISSION_DENIED
      final RegExp onReqPermBody = RegExp(
        r'override fun onRequestPermissionsResult\([\s\S]*?\n    \}',
      );
      final String? onReqPermMatch = onReqPermBody.stringMatch(mainActivityKt);
      expect(onReqPermMatch, isNotNull);
      expect(onReqPermMatch, contains('REQ_CAMERA_QR'));
      expect(onReqPermMatch, contains('startEmbeddedQrCapture()'));
      expect(onReqPermMatch, contains('CAMERA_PERMISSION_DENIED'));
    },
  );
}
