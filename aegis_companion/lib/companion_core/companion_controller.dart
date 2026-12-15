import 'dart:async';

import 'package:aegis_companion/companion_core/models.dart';
import 'package:aegis_companion/companion_core/ports.dart';

class CompanionController {
  CompanionController({
    required this.vault,
    required this.transport,
    required this.voice,
    required this.biometric,
    required this.capabilities,
    required this.qrScanner,
  });

  final SecureVaultPort vault;
  final AssistantTransportPort transport;
  final VoicePort voice;
  final BiometricPort biometric;
  final DeviceCapabilityPort capabilities;
  final QrScannerPort qrScanner;

  final List<void Function()> _listeners = <void Function()>[];
  StreamSubscription<ChatStreamEvent>? _chatStreamSub;
  StreamSubscription<VoiceTranscriptUpdate>? _voiceSub;
  int _messageSeq = 0;

  bool _initialized = false;
  bool _isBusy = false;
  PairedCredentials? _credentials;
  String? _pairingError;
  int _selectedTabIndex = 0;
  bool _isCoreOnline = true;
  List<DeviceCapabilityDescriptor> _supportedCapabilities =
      const <DeviceCapabilityDescriptor>[];

  String? _activeSessionId;
  String _activeSessionTitle = '';
  List<ChatMessage> _messages = const <ChatMessage>[];
  bool _isStreamingChat = false;
  String? _chatError;

  List<SessionSummary> _sessions = const <SessionSummary>[];
  List<TaskItem> _tasks = const <TaskItem>[];

  String _voiceLocale = VoicePort.localeViVn;
  bool _isVoiceListening = false;
  String _partialTranscript = '';
  String? _voiceNotice;
  QuickAssistRoute? _pendingQuickAssist;

  bool get initialized => _initialized;
  bool get isBusy => _isBusy;
  bool get isPaired => _credentials != null;
  PairedCredentials? get credentials => _credentials;
  String? get pairingError => _pairingError;
  int get selectedTabIndex => _selectedTabIndex;
  bool get isCoreOnline => _isCoreOnline;
  List<DeviceCapabilityDescriptor> get supportedCapabilities =>
      _supportedCapabilities;

  String? get activeSessionId => _activeSessionId;
  String get activeSessionTitle => _activeSessionTitle;
  List<ChatMessage> get messages => _messages;
  bool get isStreamingChat => _isStreamingChat;
  String? get chatError => _chatError;

  List<SessionSummary> get sessions => _sessions;
  List<TaskItem> get tasks => _tasks;

  String get voiceLocale => _voiceLocale;
  bool get isVoiceListening => _isVoiceListening;
  String get partialTranscript => _partialTranscript;
  String? get voiceNotice => _voiceNotice;

  void addListener(void Function() listener) {
    if (!_listeners.contains(listener)) {
      _listeners.add(listener);
    }
  }

  void removeListener(void Function() listener) {
    _listeners.remove(listener);
  }

  void notifyListeners() {
    for (final void Function() listener in List<void Function()>.from(
      _listeners,
    )) {
      listener();
    }
  }

  Future<void> initialize({String? initialLink}) async {
    if (_initialized) {
      if (initialLink != null && initialLink.trim().isNotEmpty) {
        await handleIncomingLink(initialLink);
      }
      return;
    }
    _isBusy = true;
    notifyListeners();
    try {
      _credentials = await vault.readCredentials();
      _supportedCapabilities = await capabilities.getSupportedCapabilities();
      if (_credentials != null) {
        await refreshWorkspace();
      }
    } finally {
      _initialized = true;
      _isBusy = false;
      notifyListeners();
    }
    if (initialLink != null && initialLink.trim().isNotEmpty) {
      await handleIncomingLink(initialLink);
    }
  }

  Future<void> handleIncomingLink(String? rawLink) async {
    if (rawLink == null || rawLink.trim().isEmpty) {
      return;
    }
    final String trimmed = rawLink.trim();
    final QuickAssistRoute? assistRoute = QuickAssistRoute.tryParse(trimmed);
    if (assistRoute != null) {
      final String? requestedLocale = assistRoute.localeId;
      if (requestedLocale != null &&
          VoicePort.supportedLocales.contains(requestedLocale)) {
        _voiceLocale = requestedLocale;
      }
      _selectedTabIndex = 0;
      if (!isPaired) {
        _pendingQuickAssist = assistRoute;
        notifyListeners();
        return;
      }
      notifyListeners();
      if (assistRoute.autoStartVoice) {
        if (_isVoiceListening) {
          await stopVoiceListening();
        }
        await startVoiceListening();
      }
      return;
    }

    if (trimmed.startsWith('aegis://pair') && !isPaired) {
      await pairWithRawPayload(trimmed);
    }
  }

  void toggleVoiceLocale() {
    _voiceLocale = _voiceLocale == VoicePort.localeViVn
        ? VoicePort.localeEnUs
        : VoicePort.localeViVn;
    notifyListeners();
  }

  void setVoiceLocale(String localeId) {
    if (!VoicePort.supportedLocales.contains(localeId)) {
      return;
    }
    _voiceLocale = localeId;
    notifyListeners();
  }

  Future<void> toggleVoiceListening() async {
    if (_isVoiceListening) {
      await stopVoiceListening();
    } else {
      await startVoiceListening();
    }
  }

  Future<void> startVoiceListening() async {
    if (!isPaired) {
      return;
    }
    await voice.stopSpeaking();
    VoicePermissionStatus status = await voice.checkMicrophonePermission();
    if (status != VoicePermissionStatus.granted) {
      status = await voice.requestMicrophonePermission();
    }
    if (status != VoicePermissionStatus.granted) {
      _isVoiceListening = false;
      _voiceNotice =
          'Chưa cấp quyền micro — vui lòng bật quyền micro trên thiết bị hoặc nhập văn bản.';
      notifyListeners();
      return;
    }

    await _voiceSub?.cancel();
    _voiceNotice = null;
    _partialTranscript = '';
    _isVoiceListening = true;
    notifyListeners();

    _voiceSub = voice.startListening(localeId: _voiceLocale).listen(
      (VoiceTranscriptUpdate update) {
        _partialTranscript = update.text;
        notifyListeners();
        if (update.isFinal) {
          final String finalUtterance = update.text.trim();
          unawaited(_finishVoiceTurn(finalUtterance));
        }
      },
      onError: (Object error) {
        _isVoiceListening = false;
        _voiceNotice = 'Không thể nhận diện giọng nói: $error';
        notifyListeners();
      },
    );
  }

  Future<void> _finishVoiceTurn(String finalUtterance) async {
    await stopVoiceListening();
    if (finalUtterance.isNotEmpty) {
      await sendChatMessage(finalUtterance, speakReply: true);
    }
  }

  Future<void> stopVoiceListening() async {
    final StreamSubscription<VoiceTranscriptUpdate>? sub = _voiceSub;
    _voiceSub = null;
    final bool wasListening = _isVoiceListening;
    _isVoiceListening = false;
    _partialTranscript = '';
    unawaited(sub?.cancel());
    if (wasListening) {
      await voice.stopListening();
      notifyListeners();
    }
  }

  Future<void> speakText(String text) async {
    final String clean = text.trim();
    if (clean.isEmpty) {
      return;
    }
    await voice.speak(text: clean, localeId: _voiceLocale);
  }

  void selectTab(int index) {
    if (index < 0 || index > 2 || _selectedTabIndex == index) {
      return;
    }
    _selectedTabIndex = index;
    notifyListeners();
  }

  Future<void> refreshWorkspace() async {
    final PairedCredentials? creds = _credentials;
    if (creds == null) {
      return;
    }
    final bool healthy = await transport.checkHealth(creds.baseUrl);
    if (!healthy) {
      _isCoreOnline = false;
      notifyListeners();
      return;
    }
    try {
      final List<SessionSummary> loadedSessions = await transport.listSessions(
        creds,
      );
      final List<TaskItem> loadedTasks = await transport.listTasks(creds);
      _sessions = loadedSessions;
      _tasks = loadedTasks;
      _isCoreOnline = true;
      _chatError = null;
    } on AssistantOfflineException {
      _isCoreOnline = false;
    } on AssistantApiException catch (e) {
      _chatError = e.message;
    }
    notifyListeners();
  }

  Future<bool> scanAndPair() async {
    _pairingError = null;
    notifyListeners();
    try {
      final String? rawQr = await qrScanner.scanQrCode();
      if (rawQr == null || rawQr.trim().isEmpty) {
        return false;
      }
      return await pairWithRawPayload(rawQr);
    } on Object catch (e) {
      _pairingError = 'Không thể quét Mã QR: $e';
      notifyListeners();
      return false;
    }
  }

  Future<bool> pairWithRawPayload(String rawPayload) async {
    final QrPairingPayload parsed;
    try {
      parsed = QrPairingPayload.parse(rawPayload);
    } on FormatException catch (e) {
      _pairingError = e.message;
      notifyListeners();
      return false;
    }
    return _verifyAndStoreCredentials(parsed.toCredentials());
  }

  Future<bool> pairWithManualFields({
    required String baseUrl,
    required String userId,
    required String token,
  }) async {
    final QrPairingPayload parsed;
    try {
      parsed = QrPairingPayload.fromFields(
        baseUrl: baseUrl,
        userId: userId,
        token: token,
      );
    } on FormatException catch (e) {
      _pairingError = e.message;
      notifyListeners();
      return false;
    }
    return _verifyAndStoreCredentials(parsed.toCredentials());
  }

  Future<bool> _verifyAndStoreCredentials(PairedCredentials candidate) async {
    _isBusy = true;
    _pairingError = null;
    notifyListeners();
    bool pairedOk = false;
    try {
      await transport.verifyPairing(candidate);
      await vault.writeCredentials(candidate);
      _credentials = candidate;
      _isCoreOnline = true;
      _selectedTabIndex = 0;
      _supportedCapabilities = await capabilities.getSupportedCapabilities();
      await refreshWorkspace();
      pairedOk = true;
    } on AssistantAuthException catch (e) {
      _pairingError = e.message;
    } on AssistantOfflineException catch (e) {
      _pairingError = e.message;
    } on AssistantApiException catch (e) {
      _pairingError = e.message;
    } finally {
      _isBusy = false;
      notifyListeners();
    }

    if (pairedOk && _pendingQuickAssist != null) {
      final QuickAssistRoute pending = _pendingQuickAssist!;
      _pendingQuickAssist = null;
      if (pending.autoStartVoice) {
        await startVoiceListening();
      }
    }
    return pairedOk;
  }

  void startNewSession() {
    unawaited(_chatStreamSub?.cancel());
    _chatStreamSub = null;
    _isStreamingChat = false;
    _activeSessionId = null;
    _activeSessionTitle = '';
    _messages = const <ChatMessage>[];
    _chatError = null;
    notifyListeners();
  }

  Future<void> sendChatMessage(
    String rawText, {
    bool speakReply = false,
  }) async {
    final PairedCredentials? creds = _credentials;
    final String text = rawText.trim();
    if (creds == null || text.isEmpty || _isStreamingChat) {
      return;
    }

    final String userMsgId = 'local_u_${++_messageSeq}';
    final String assistantMsgId = 'local_a_${++_messageSeq}';
    final ChatMessage userMsg = ChatMessage(
      id: userMsgId,
      role: 'user',
      text: text,
    );
    final ChatMessage assistantPlaceholder = ChatMessage(
      id: assistantMsgId,
      role: 'assistant',
      text: '',
      isStreaming: true,
    );

    _messages = <ChatMessage>[..._messages, userMsg, assistantPlaceholder];
    _isStreamingChat = true;
    _chatError = null;
    notifyListeners();

    final Completer<void> doneCompleter = Completer<void>();
    final List<ToolCallInfo> liveToolCalls = <ToolCallInfo>[];
    String completedReplyText = '';
    bool replyHadError = false;

    void updateAssistantBubble(
      ChatMessage Function(ChatMessage current) transform,
    ) {
      final int idx = _messages.indexWhere(
        (ChatMessage m) => m.id == assistantMsgId,
      );
      if (idx < 0) {
        return;
      }
      final List<ChatMessage> copy = List<ChatMessage>.from(_messages);
      final ChatMessage updated = transform(copy[idx]);
      copy[idx] = updated;
      completedReplyText = updated.text;
      replyHadError = updated.isError;
      _messages = copy;
      notifyListeners();
    }

    await _chatStreamSub?.cancel();
    _chatStreamSub = transport
        .streamChat(
          credentials: creds,
          message: text,
          sessionId: _activeSessionId,
        )
        .listen(
          (ChatStreamEvent event) {
            _isCoreOnline = true;
            switch (event) {
              case ChatTokenEvent(:final String text):
                updateAssistantBubble(
                  (ChatMessage cur) => cur.copyWith(text: '${cur.text}$text'),
                );
              case ChatToolCallEvent(:final ToolCallInfo toolCall):
                final int existingIdx = liveToolCalls.indexWhere(
                  (ToolCallInfo t) =>
                      t.toolName == toolCall.toolName && t.phase == 'start',
                );
                if (existingIdx >= 0 && toolCall.phase == 'end') {
                  liveToolCalls[existingIdx] = toolCall;
                } else {
                  liveToolCalls.add(toolCall);
                }
                updateAssistantBubble(
                  (ChatMessage cur) => cur.copyWith(
                    toolCalls: List<ToolCallInfo>.unmodifiable(liveToolCalls),
                  ),
                );
              case ChatApprovalRequiredEvent(:final ApprovalRequestInfo approval):
                if (approval.sessionId.isNotEmpty) {
                  _activeSessionId = approval.sessionId;
                }
                updateAssistantBubble(
                  (ChatMessage cur) => cur.copyWith(
                    isStreaming: false,
                    approvalRequest: approval,
                  ),
                );
              case ChatDoneEvent(
                :final String sessionId,
                :final List<ToolCallInfo> toolCalls,
                :final List<CitationInfo> citations,
              ):
                if (sessionId.isNotEmpty) {
                  _activeSessionId = sessionId;
                }
                if (_activeSessionTitle.isEmpty) {
                  _activeSessionTitle = text;
                }
                updateAssistantBubble(
                  (ChatMessage cur) => cur.copyWith(
                    isStreaming: false,
                    toolCalls: toolCalls.isNotEmpty ? toolCalls : cur.toolCalls,
                    citations: citations,
                  ),
                );
              case ChatErrorEvent(:final String message):
                _chatError = message;
                updateAssistantBubble(
                  (ChatMessage cur) => cur.copyWith(
                    isStreaming: false,
                    isError: true,
                    text: cur.text.isEmpty ? message : cur.text,
                  ),
                );
            }
          },
          onError: (Object error) {
            _chatStreamSub = null;
            if (error is AssistantOfflineException) {
              _isCoreOnline = false;
              _chatError = error.message;
            } else {
              _chatError = error.toString();
            }
            updateAssistantBubble(
              (ChatMessage cur) => cur.copyWith(
                isStreaming: false,
                isError: true,
                text: cur.text.isEmpty
                    ? (_chatError ?? 'Không thể nhận phản hồi.')
                    : cur.text,
              ),
            );
            _isStreamingChat = false;
            notifyListeners();
            if (!doneCompleter.isCompleted) {
              doneCompleter.complete();
            }
          },
          onDone: () {
            _chatStreamSub = null;
            updateAssistantBubble(
              (ChatMessage cur) => cur.copyWith(isStreaming: false),
            );
            _isStreamingChat = false;
            if (speakReply &&
                !replyHadError &&
                completedReplyText.trim().isNotEmpty) {
              unawaited(
                voice.speak(text: completedReplyText, localeId: _voiceLocale),
              );
            }
            notifyListeners();
            if (!doneCompleter.isCompleted) {
              doneCompleter.complete();
            }
          },
          cancelOnError: true,
        );

    await doneCompleter.future;
    if (_isCoreOnline) {
      await refreshWorkspace();
    }
  }

  Future<void> openSession(String sessionId) async {
    final PairedCredentials? creds = _credentials;
    if (creds == null) {
      return;
    }
    try {
      final SessionDetail detail = await transport.getSession(creds, sessionId);
      _activeSessionId = detail.summary.sessionId;
      _activeSessionTitle = detail.summary.title;
      _messages = detail.messages;
      _isCoreOnline = true;
      _selectedTabIndex = 0;
      notifyListeners();
    } on AssistantOfflineException {
      _isCoreOnline = false;
      notifyListeners();
    }
  }

  Future<void> deleteSession(String sessionId) async {
    final PairedCredentials? creds = _credentials;
    if (creds == null) {
      return;
    }
    try {
      await transport.deleteSession(creds, sessionId);
      _sessions = _sessions
          .where((SessionSummary s) => s.sessionId != sessionId)
          .toList();
      if (_activeSessionId == sessionId) {
        startNewSession();
      } else {
        notifyListeners();
      }
    } on AssistantOfflineException {
      _isCoreOnline = false;
      notifyListeners();
    }
  }

  Future<void> addTask({
    required String title,
    String dueDate = '',
  }) async {
    final PairedCredentials? creds = _credentials;
    final String cleanTitle = title.trim();
    if (creds == null || cleanTitle.isEmpty) {
      return;
    }
    try {
      final TaskItem created = await transport.createTask(
        creds,
        title: cleanTitle,
        dueDate: dueDate.trim(),
      );
      _tasks = <TaskItem>[created, ..._tasks];
      _isCoreOnline = true;
      notifyListeners();
    } on AssistantOfflineException {
      _isCoreOnline = false;
      notifyListeners();
    }
  }

  Future<void> toggleTaskStatus(TaskItem task) async {
    final PairedCredentials? creds = _credentials;
    if (creds == null) {
      return;
    }
    final String nextStatus = task.isCompleted ? 'pending' : 'done';
    try {
      final TaskItem updated = await transport.updateTaskStatus(
        creds,
        taskId: task.id,
        status: nextStatus,
      );
      _tasks = _tasks
          .map((TaskItem item) => item.id == task.id ? updated : item)
          .toList();
      _isCoreOnline = true;
      notifyListeners();
    } on AssistantOfflineException {
      _isCoreOnline = false;
      notifyListeners();
    }
  }

  Future<void> deleteTask(int taskId) async {
    final PairedCredentials? creds = _credentials;
    if (creds == null) {
      return;
    }
    try {
      await transport.deleteTask(creds, taskId);
      _tasks = _tasks.where((TaskItem item) => item.id != taskId).toList();
      _isCoreOnline = true;
      notifyListeners();
    } on AssistantOfflineException {
      _isCoreOnline = false;
      notifyListeners();
    }
  }

  Future<void> unpair() async {
    await _chatStreamSub?.cancel();
    _chatStreamSub = null;
    await stopVoiceListening();
    await voice.stopSpeaking();
    await vault.clearCredentials();
    _credentials = null;
    _pairingError = null;
    _selectedTabIndex = 0;
    _isCoreOnline = true;
    _activeSessionId = null;
    _activeSessionTitle = '';
    _messages = const <ChatMessage>[];
    _isStreamingChat = false;
    _chatError = null;
    _sessions = const <SessionSummary>[];
    _tasks = const <TaskItem>[];
    _voiceNotice = null;
    _pendingQuickAssist = null;
    notifyListeners();
  }

  void dispose() {
    unawaited(_chatStreamSub?.cancel());
    unawaited(_voiceSub?.cancel());
    _listeners.clear();
  }
}
