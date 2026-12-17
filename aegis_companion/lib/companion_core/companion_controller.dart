import 'dart:async';

import 'package:aegis_companion/companion_core/models.dart';
import 'package:aegis_companion/companion_core/nearby_device_scanner.dart';
import 'package:aegis_companion/companion_core/otp_redactor.dart';
import 'package:aegis_companion/companion_core/ports.dart';

class CompanionController {
  static const int tabHome = 0;
  static const int tabWorkspace = 1;
  static const int tabAlerts = 2;
  static const int tabProfile = 3;
  static const int tabAssistant = 4;

  CompanionController({
    required this.vault,
    required this.transport,
    required this.voice,
    required this.biometric,
    required this.capabilities,
    required this.qrScanner,
    this.nearbyScanner,
    this.preferences,
    this.location,
    this.reconnectBaseDelay = const Duration(seconds: 1),
    this.maxReconnectDelay = const Duration(seconds: 30),
  });

  static const int _maxBridgeAlerts = 50;

  final SecureVaultPort vault;
  final AssistantTransportPort transport;
  final VoicePort voice;
  final BiometricPort biometric;
  final DeviceCapabilityPort capabilities;
  final QrScannerPort qrScanner;
  final NearbyDeviceScannerPort? nearbyScanner;
  final PreferencesPort? preferences;
  final LocationPort? location;
  final Duration reconnectBaseDelay;
  final Duration maxReconnectDelay;

  final List<void Function()> _listeners = <void Function()>[];
  StreamSubscription<ChatStreamEvent>? _chatStreamSub;
  StreamSubscription<VoiceTranscriptUpdate>? _voiceSub;
  StreamSubscription<NearbyScanEvent>? _nearbyScanSub;
  Timer? _matchDebounceTimer;
  int _scanSessionSeq = 0;
  int _matchRequestSeq = 0;
  int _onboardingEpoch = 0;
  String _lastMatchedSignature = '';
  CompanionRealtimeSession? _realtimeSession;
  StreamSubscription<Map<String, Object?>>? _realtimeSub;
  Timer? _reconnectTimer;
  int _reconnectAttempt = 0;
  bool _connectingRealtime = false;
  bool _disposed = false;
  int _messageSeq = 0;

  bool _initialized = false;
  bool _isBusy = false;
  bool _isScanningQr = false;
  bool _isAppInForeground = true;
  PairedCredentials? _credentials;
  QrPairingPayload? _pendingPairingDraft;
  String? _pendingPairingRawPayload;
  String? _pairingError;
  int _selectedTabIndex = tabHome;
  int _lastNonAssistantTabIndex = tabHome;
  final Set<String> _favoriteDeviceIds = <String>{};
  bool _isCoreOnline = true;
  bool _isRealtimeConnected = false;
  String? _registeredDeviceId;
  DateTime? _lastPongAt;
  CompanionDeviceProfile _deviceProfile = const CompanionDeviceProfile(
    deviceId: 'aegis-companion-default',
    deviceName: 'Aegis Companion',
    platform: 'android',
    supportsBackgroundNotificationCollector: false,
    backgroundNotificationCollectorEnabled: false,
  );
  List<DeviceCapabilityDescriptor> _supportedCapabilities =
      const <DeviceCapabilityDescriptor>[];
  List<ConnectedDevice> _connectedDevices = const <ConnectedDevice>[];
  bool _canOnboardDevices = false;
  bool _isScanningNearby = false;
  List<DiscoveredNearbyDevice> _nearbyDevices =
      const <DiscoveredNearbyDevice>[];
  NearbyRadioStatus _nearbyRadioStatus = const NearbyRadioStatus();
  String? _nearbyScanError;
  Map<String, OnboardingCandidateMatch> _candidateMatchesById =
      const <String, OnboardingCandidateMatch>{};
  List<OnboardingOption> _onboardingOptions = const <OnboardingOption>[];
  List<OnboardingBridgeInfo> _onboardingBridges =
      const <OnboardingBridgeInfo>[];
  bool _isLoadingOnboardingOptions = false;
  OnboardingStep? _activeOnboardingStep;
  String? _activeOnboardingBridgeId;
  String? _activeOnboardingBridgeName;
  bool _isSubmittingOnboarding = false;
  String? _onboardingError;
  final Map<String, int> _deviceActionSeq = <String, int>{};
  final Map<String, int> _inFlightDeviceActions = <String, int>{};
  final Set<String> _latestDeviceActionFailed = <String>{};
  final Map<String, ConnectedDevice> _optimisticRollbackByDevice =
      <String, ConnectedDevice>{};
  final Map<String, List<DeviceSchedule>> _schedulesByDevice =
      <String, List<DeviceSchedule>>{};
  final Set<String> _loadingScheduleDeviceIds = <String>{};
  final Map<String, String> _scheduleErrorsByDevice = <String, String>{};
  final Set<String> _mutatingScheduleIds = <String>{};
  List<BridgeAlertEvent> _bridgeAlerts = const <BridgeAlertEvent>[];
  List<ApprovalRequestInfo> _pendingApprovals = const <ApprovalRequestInfo>[];
  final Map<String, String> _decidedApprovalStatuses = <String, String>{};
  final Map<String, String> _approvalNotices = <String, String>{};
  final Set<String> _decidingApprovalIds = <String>{};

  String? _activeSessionId;
  String _activeSessionTitle = '';
  List<ChatMessage> _messages = const <ChatMessage>[];
  bool _isStreamingChat = false;
  String? _chatError;

  List<SessionSummary> _sessions = const <SessionSummary>[];
  List<TaskItem> _tasks = const <TaskItem>[];
  List<Map<String, Object?>> _upcomingCalendarEvents =
      const <Map<String, Object?>>[];
  WeatherSnapshot? _weather;
  DeviceLocationStatus? _weatherLocationStatus;
  bool _isLoadingWeather = false;
  bool _isRequestingWeatherPermission = false;
  int _weatherRequestSeq = 0;

  String _voiceLocale = VoicePort.localeViVn;
  bool _isVoiceListening = false;
  String _partialTranscript = '';
  String? _voiceNotice;
  QuickAssistRoute? _pendingQuickAssist;

  bool get initialized => _initialized;
  bool get isBusy => _isBusy;
  bool get isPaired => _credentials != null;
  bool get isAppInForeground => _isAppInForeground;
  PairedCredentials? get credentials => _credentials;
  QrPairingPayload? get pendingPairingDraft => _pendingPairingDraft;
  String? get pendingPairingRawPayload => _pendingPairingRawPayload;
  String? get pairingError => _pairingError;
  int get selectedTabIndex => _selectedTabIndex;
  int get activeMainTabIndex => _lastNonAssistantTabIndex;
  bool get isAssistantOpen => _selectedTabIndex == tabAssistant;
  Set<String> get favoriteDeviceIds =>
      Set<String>.unmodifiable(_favoriteDeviceIds);
  bool isFavoriteDevice(String deviceId) =>
      _favoriteDeviceIds.contains(deviceId);
  bool get isCoreOnline => _isCoreOnline;
  bool get isRealtimeConnected => _isRealtimeConnected;
  String? get registeredDeviceId => _registeredDeviceId;
  DateTime? get lastPongAt => _lastPongAt;
  CompanionDeviceProfile get deviceProfile => _deviceProfile;
  List<DeviceCapabilityDescriptor> get supportedCapabilities =>
      _supportedCapabilities;
  List<String> get activeCapabilityIds => _supportedCapabilities
      .where((DeviceCapabilityDescriptor c) => c.isActive)
      .map((DeviceCapabilityDescriptor c) => c.id)
      .toList(growable: false);
  List<ConnectedDevice> get connectedDevices => _connectedDevices;
  bool get hasConnectedDevices => _connectedDevices.isNotEmpty;
  bool get canOnboardDevices => _canOnboardDevices;
  bool get isScanningNearby => _isScanningNearby;
  List<DiscoveredNearbyDevice> get nearbyDevices => _nearbyDevices;
  NearbyRadioStatus get nearbyRadioStatus => _nearbyRadioStatus;
  String? get nearbyScanError => _nearbyScanError;
  Map<String, OnboardingCandidateMatch> get candidateMatchesById =>
      _candidateMatchesById;
  OnboardingCandidateMatch? matchForNearbyDevice(String deviceId) =>
      _candidateMatchesById[deviceId];
  List<OnboardingOption> get onboardingOptions => _onboardingOptions;
  List<OnboardingBridgeInfo> get onboardingBridges => _onboardingBridges;
  bool get isLoadingOnboardingOptions => _isLoadingOnboardingOptions;
  OnboardingStep? get activeOnboardingStep => _activeOnboardingStep;
  String? get activeOnboardingBridgeId => _activeOnboardingBridgeId;
  String? get activeOnboardingBridgeName => _activeOnboardingBridgeName;
  bool get isSubmittingOnboarding => _isSubmittingOnboarding;
  String? get onboardingError => _onboardingError;
  List<DeviceSchedule> schedulesForDevice(String deviceId) =>
      _schedulesByDevice[deviceId] ?? const <DeviceSchedule>[];
  bool isLoadingSchedules(String deviceId) =>
      _loadingScheduleDeviceIds.contains(deviceId);
  String? scheduleErrorForDevice(String deviceId) =>
      _scheduleErrorsByDevice[deviceId];
  bool isMutatingSchedule(String scheduleId) =>
      _mutatingScheduleIds.contains(scheduleId);
  List<BridgeAlertEvent> get bridgeAlerts => _bridgeAlerts;
  List<ApprovalRequestInfo> get pendingApprovals => _pendingApprovals;

  String? approvalDecisionStatus(String approvalId) =>
      _decidedApprovalStatuses[approvalId];

  String? approvalNotice(String approvalId) => _approvalNotices[approvalId];

  bool isDecidingApproval(String approvalId) =>
      _decidingApprovalIds.contains(approvalId);

  String resolveApprovalTargetLabel(ApprovalRequestInfo approval) {
    final Object? rawDeviceId = approval.arguments['device_id'];
    if (rawDeviceId is String && rawDeviceId.trim().isNotEmpty) {
      final String cleanId = rawDeviceId.trim();
      for (final ConnectedDevice dev in _connectedDevices) {
        if (dev.deviceId == cleanId) {
          return '${dev.name} (${dev.deviceId})';
        }
      }
      return cleanId;
    }
    return approval.targetObject;
  }

  String? get activeSessionId => _activeSessionId;
  String get activeSessionTitle => _activeSessionTitle;
  List<ChatMessage> get messages => _messages;
  bool get isStreamingChat => _isStreamingChat;
  String? get chatError => _chatError;

  List<SessionSummary> get sessions => _sessions;
  List<TaskItem> get tasks => _tasks;
  List<Map<String, Object?>> get upcomingCalendarEvents =>
      _upcomingCalendarEvents;
  WeatherSnapshot? get weather => _weather;
  DeviceLocationStatus? get weatherLocationStatus => _weatherLocationStatus;
  bool get isLoadingWeather => _isLoadingWeather;

  String get voiceLocale => _voiceLocale;
  bool get isVoiceListening => _isVoiceListening;
  String get partialTranscript => _partialTranscript;
  String? get voiceNotice => _voiceNotice;

  bool get _shouldMaintainRealtimeConnection =>
      !_disposed &&
      isPaired &&
      (_isAppInForeground ||
          _isStreamingChat ||
          (_deviceProfile.supportsBackgroundNotificationCollector &&
              _deviceProfile.backgroundNotificationCollectorEnabled));

  void addListener(void Function() listener) {
    if (!_listeners.contains(listener)) {
      _listeners.add(listener);
    }
  }

  void removeListener(void Function() listener) {
    _listeners.remove(listener);
  }

  void notifyListeners() {
    if (_disposed) {
      return;
    }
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
      if (preferences != null) {
        final Set<String> savedFavorites = await preferences!
            .readFavoriteDeviceIds();
        _favoriteDeviceIds
          ..clear()
          ..addAll(savedFavorites);
      }
      _deviceProfile = await capabilities.getDeviceProfile();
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

  Future<void> setAppForegroundState(bool isForeground) async {
    if (_disposed || _isAppInForeground == isForeground) {
      return;
    }
    _isAppInForeground = isForeground;
    if (!_shouldMaintainRealtimeConnection) {
      await _disconnectRealtime();
      notifyListeners();
      return;
    }
    if (isForeground && isPaired) {
      _deviceProfile = await capabilities.getDeviceProfile();
      _supportedCapabilities = await capabilities.getSupportedCapabilities();
      await _ensureDeviceRegisteredAndRealtimeConnected();
      await _syncRealtimeCapabilities();
      notifyListeners();
    }
  }

  Future<void> toggleCapability(String capabilityId, bool enabled) async {
    DeviceCapabilityDescriptor updated = await capabilities.setCapabilityEnabled(
      capabilityId,
      enabled,
    );
    if (enabled && updated.supportedOnPlatform && !updated.permissionGranted) {
      updated = await capabilities.requestCapabilityPermission(capabilityId);
    }
    _supportedCapabilities = await capabilities.getSupportedCapabilities();
    await _syncRealtimeCapabilities();
    notifyListeners();
  }

  Future<void> requestCapabilityPermission(String capabilityId) async {
    await capabilities.requestCapabilityPermission(capabilityId);
    _supportedCapabilities = await capabilities.getSupportedCapabilities();
    await _syncRealtimeCapabilities();
    notifyListeners();
  }

  Future<void> setBackgroundNotificationCollectorEnabled(bool enabled) async {
    final bool effective = await capabilities
        .setBackgroundNotificationCollectorEnabled(enabled);
    _deviceProfile = _deviceProfile.copyWith(
      backgroundNotificationCollectorEnabled: effective,
    );
    if (!_shouldMaintainRealtimeConnection) {
      await _disconnectRealtime();
    } else if (_isCoreOnline && !_isRealtimeConnected) {
      await _ensureDeviceRegisteredAndRealtimeConnected();
    }
    notifyListeners();
  }

  Future<void> sendHeartbeatPing() async {
    final CompanionRealtimeSession? session = _realtimeSession;
    if (session != null && _isRealtimeConnected) {
      await session.sendFrame(const <String, Object?>{'type': 'ping'});
    }
  }

  Future<void> _syncRealtimeCapabilities() async {
    final PairedCredentials? creds = _credentials;
    final List<String> activeCaps = activeCapabilityIds;
    final CompanionRealtimeSession? session = _realtimeSession;
    if (session != null && _isRealtimeConnected) {
      await session.sendFrame(<String, Object?>{
        'type': 'capabilities.sync',
        'capabilities': activeCaps,
      });
      return;
    }
    if (creds != null && _isCoreOnline) {
      try {
        await transport.registerCompanionDevice(
          creds,
          deviceId: _deviceProfile.deviceId,
          deviceName: _deviceProfile.deviceName,
          platform: _deviceProfile.platform,
          capabilities: activeCaps,
        );
        _registeredDeviceId = _deviceProfile.deviceId;
      } on AssistantAuthException catch (e) {
        if (e.isDeviceRevoked) {
          await _handleDeviceRevoked(e.message);
        }
      } on AssistantOfflineException {
        _isCoreOnline = false;
      }
    }
  }

  Future<void> _ensureDeviceRegisteredAndRealtimeConnected() async {
    final PairedCredentials? creds = _credentials;
    if (creds == null || _disposed) {
      return;
    }
    try {
      await transport.registerCompanionDevice(
        creds,
        deviceId: _deviceProfile.deviceId,
        deviceName: _deviceProfile.deviceName,
        platform: _deviceProfile.platform,
        capabilities: activeCapabilityIds,
      );
      _registeredDeviceId = _deviceProfile.deviceId;
    } on AssistantAuthException catch (e) {
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
      }
      return;
    } on AssistantOfflineException {
      _isCoreOnline = false;
      return;
    } on AssistantApiException {
      return;
    }

    if (_shouldMaintainRealtimeConnection && !_isRealtimeConnected) {
      await _openRealtimeSession();
    }
  }

  Future<void> _openRealtimeSession() async {
    final PairedCredentials? creds = _credentials;
    final String? deviceId = _registeredDeviceId ?? _deviceProfile.deviceId;
    if (creds == null ||
        deviceId == null ||
        deviceId.isEmpty ||
        !_shouldMaintainRealtimeConnection ||
        _connectingRealtime ||
        _isRealtimeConnected) {
      return;
    }
    _connectingRealtime = true;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    try {
      final CompanionRealtimeSession session = await transport
          .connectCompanionRealtime(creds, deviceId: deviceId);
      if (!_shouldMaintainRealtimeConnection || _credentials == null) {
        await session.close();
        return;
      }
      final StreamSubscription<Map<String, Object?>>? prevSub = _realtimeSub;
      final CompanionRealtimeSession? prevSession = _realtimeSession;
      _realtimeSub = null;
      _realtimeSession = null;
      unawaited(prevSub?.cancel());
      await prevSession?.close();
      _realtimeSession = session;
      _isRealtimeConnected = true;
      _isCoreOnline = true;
      _reconnectAttempt = 0;

      _realtimeSub = session.incomingFrames.listen(
        (Map<String, Object?> frame) {
          unawaited(_handleRealtimeFrame(session, frame));
        },
        onError: (Object _) {
          _onUnexpectedRealtimeClosed(session);
        },
        onDone: () {
          _onUnexpectedRealtimeClosed(session);
        },
        cancelOnError: false,
      );

      await session.sendFrame(<String, Object?>{
        'type': 'capabilities.sync',
        'capabilities': activeCapabilityIds,
      });
      notifyListeners();
    } on AssistantAuthException catch (e) {
      _isRealtimeConnected = false;
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
      }
    } on AssistantOfflineException {
      _isRealtimeConnected = false;
      _scheduleRealtimeReconnect();
    } finally {
      _connectingRealtime = false;
    }
  }

  void _onUnexpectedRealtimeClosed(CompanionRealtimeSession closedSession) {
    if (!identical(_realtimeSession, closedSession)) {
      return;
    }
    _realtimeSession = null;
    _realtimeSub = null;
    _isRealtimeConnected = false;
    notifyListeners();
    if (_shouldMaintainRealtimeConnection) {
      _scheduleRealtimeReconnect();
    }
  }

  void _scheduleRealtimeReconnect() {
    if (!_shouldMaintainRealtimeConnection || _reconnectTimer != null) {
      return;
    }
    final int shift = _reconnectAttempt.clamp(0, 5);
    _reconnectAttempt += 1;
    final Duration computed = reconnectBaseDelay * (1 << shift);
    final Duration delay = computed > maxReconnectDelay
        ? maxReconnectDelay
        : computed;
    _reconnectTimer = Timer(delay, () {
      _reconnectTimer = null;
      if (_shouldMaintainRealtimeConnection && !_isRealtimeConnected) {
        unawaited(_openRealtimeSession());
      }
    });
  }

  Future<void> _disconnectRealtime() async {
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    final StreamSubscription<Map<String, Object?>>? sub = _realtimeSub;
    final CompanionRealtimeSession? session = _realtimeSession;
    _realtimeSub = null;
    _realtimeSession = null;
    _isRealtimeConnected = false;
    unawaited(sub?.cancel());
    await session?.close();
  }

  Future<void> _handleRealtimeFrame(
    CompanionRealtimeSession session,
    Map<String, Object?> frame,
  ) async {
    final String type = ((frame['type'] as String?) ?? '').trim();
    switch (type) {
      case 'pong':
        _lastPongAt = DateTime.now().toUtc();
      case 'action.invoke':
        await _handleActionInvoke(session, frame);
      case 'bridge.alert.v1':
        final BridgeAlertEvent alert = BridgeAlertEvent.fromJson(
          Map<String, dynamic>.from(frame),
        );
        _bridgeAlerts = _mergeBridgeAlerts(
          <BridgeAlertEvent>[alert],
          _bridgeAlerts,
        );
        notifyListeners();
      case 'device.revoked':
        await _handleDeviceRevoked(
          'Thiết bị Companion Device đã bị Owner thu hồi quyền truy cập.',
        );
    }
  }

  Future<void> _handleActionInvoke(
    CompanionRealtimeSession session,
    Map<String, Object?> frame,
  ) async {
    final String requestId = ((frame['request_id'] as String?) ?? '').trim();
    if (requestId.isEmpty) {
      return;
    }
    final String action = ((frame['action'] as String?) ?? '').trim();
    final Object? rawArgs = frame['arguments'];
    final Map<String, Object?> arguments = rawArgs is Map<Object?, Object?>
        ? <String, Object?>{
            for (final MapEntry<Object?, Object?> entry in rawArgs.entries)
              if (entry.key is String) entry.key as String: entry.value,
          }
        : <String, Object?>{};

    if (!activeCapabilityIds.contains(action)) {
      await session.sendFrame(<String, Object?>{
        'type': 'action.result',
        'request_id': requestId,
        'ok': false,
        'result': null,
        'error': "Companion Device chưa bật quyền năng lực '$action'.",
      });
      return;
    }

    if (action == 'contacts.search') {
      final String query = ((arguments['query'] as String?) ?? '').trim();
      if (query.isEmpty) {
        await session.sendFrame(<String, Object?>{
          'type': 'action.result',
          'request_id': requestId,
          'ok': false,
          'result': null,
          'error':
              'Từ khóa tìm kiếm danh bạ không được để trống (không tải toàn bộ danh bạ).',
        });
        return;
      }
    }

    try {
      Map<String, Object?> result = await capabilities.executeAction(
        action,
        arguments,
      );
      if (action == 'notifications.read') {
        result = redactNotificationsPayload(result);
      } else if (action == 'contacts.search') {
        final String query = ((arguments['query'] as String?) ?? '').trim();
        final Object? rawLimit = arguments['limit'];
        final int limit = rawLimit is int ? rawLimit : 5;
        result = filterContactsSearchPayload(
          result,
          query: query,
          limit: limit,
        );
      }
      await session.sendFrame(<String, Object?>{
        'type': 'action.result',
        'request_id': requestId,
        'ok': true,
        'result': result,
        'error': '',
      });
    } on Object catch (error) {
      await session.sendFrame(<String, Object?>{
        'type': 'action.result',
        'request_id': requestId,
        'ok': false,
        'result': null,
        'error': error.toString(),
      });
    }
  }

  Future<void> _handleDeviceRevoked(String message) async {
    await unpair();
    _pairingError = message;
    notifyListeners();
  }

  Future<void> handleDeepLink(String? rawLink) => handleIncomingLink(rawLink);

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
      if (_selectedTabIndex != tabAssistant) {
        _lastNonAssistantTabIndex = _selectedTabIndex;
      }
      _selectedTabIndex = tabAssistant;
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
      try {
        _pendingPairingDraft = QrPairingPayload.parse(trimmed);
        _pendingPairingRawPayload = trimmed;
        _pairingError = null;
      } on FormatException catch (e) {
        _pendingPairingDraft = null;
        _pendingPairingRawPayload = null;
        _pairingError = e.message;
      }
      notifyListeners();
    }
  }

  void dismissPendingPairingDraft() {
    if (_pendingPairingDraft == null && _pendingPairingRawPayload == null) {
      return;
    }
    _pendingPairingDraft = null;
    _pendingPairingRawPayload = null;
    notifyListeners();
  }

  Future<bool> confirmPendingPairingDraft() async {
    final QrPairingPayload? draft = _pendingPairingDraft;
    if (draft == null) {
      return false;
    }
    return _verifyAndStoreCredentials(draft.toCredentials());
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
    if (index < tabHome || index > tabAssistant || _selectedTabIndex == index) {
      return;
    }
    if (index != tabAssistant) {
      _lastNonAssistantTabIndex = index;
    }
    _selectedTabIndex = index;
    notifyListeners();
  }

  void openAssistant() {
    if (_selectedTabIndex == tabAssistant) {
      return;
    }
    _lastNonAssistantTabIndex = _selectedTabIndex;
    _selectedTabIndex = tabAssistant;
    notifyListeners();
  }

  void closeAssistant() {
    if (_selectedTabIndex != tabAssistant) {
      return;
    }
    _selectedTabIndex = _lastNonAssistantTabIndex;
    notifyListeners();
  }

  Future<void> triggerQuickAssistVoice() async {
    openAssistant();
    if (_isVoiceListening) {
      await stopVoiceListening();
    }
    await startVoiceListening();
  }

  Future<void> toggleFavoriteDevice(String deviceId) async {
    final String cleanId = deviceId.trim();
    if (cleanId.isEmpty) {
      return;
    }
    if (!_favoriteDeviceIds.remove(cleanId)) {
      _favoriteDeviceIds.add(cleanId);
    }
    notifyListeners();
    if (preferences != null) {
      await preferences!.writeFavoriteDeviceIds(
        Set<String>.unmodifiable(_favoriteDeviceIds),
      );
    }
  }

  List<BridgeAlertEvent> _mergeBridgeAlerts(
    List<BridgeAlertEvent> primary,
    List<BridgeAlertEvent> secondary,
  ) {
    final Set<String> seenKeys = <String>{};
    final List<BridgeAlertEvent> merged = <BridgeAlertEvent>[];
    for (final BridgeAlertEvent item in <BridgeAlertEvent>[
      ...primary,
      ...secondary,
    ]) {
      final String dedupKey = item.alertId.isNotEmpty
          ? 'id:${item.alertId}'
          : '${item.bridgeId}|${item.deviceId}|${item.title}|${item.timestamp}';
      if (seenKeys.add(dedupKey)) {
        merged.add(item);
        if (merged.length >= _maxBridgeAlerts) {
          break;
        }
      }
    }
    return List<BridgeAlertEvent>.unmodifiable(merged);
  }

  void _upsertPendingApproval(ApprovalRequestInfo approval) {
    _decidedApprovalStatuses.remove(approval.approvalId);
    _approvalNotices.remove(approval.approvalId);
    final List<ApprovalRequestInfo> next = <ApprovalRequestInfo>[
      approval,
      ..._pendingApprovals.where(
        (ApprovalRequestInfo a) => a.approvalId != approval.approvalId,
      ),
    ];
    _pendingApprovals = List<ApprovalRequestInfo>.unmodifiable(next);
  }

  void _applyApprovalDecision(
    ApprovalRequestInfo approval,
    ApprovalDecisionResult decision,
  ) {
    _pendingApprovals = List<ApprovalRequestInfo>.unmodifiable(
      _pendingApprovals.where(
        (ApprovalRequestInfo a) => a.approvalId != approval.approvalId,
      ),
    );
    _decidedApprovalStatuses[approval.approvalId] = decision.status;
    _approvalNotices.remove(approval.approvalId);

    final int msgIdx = _messages.indexWhere(
      (ChatMessage m) =>
          m.approvalRequest?.approvalId == approval.approvalId,
    );
    if (msgIdx >= 0) {
      final List<ChatMessage> updatedList = List<ChatMessage>.from(_messages);
      final ChatMessage current = updatedList[msgIdx];
      final String existingText = current.text.trim();
      final String replyText = decision.reply.trim();
      final String combinedText = existingText.isEmpty
          ? replyText
          : (replyText.isEmpty ? existingText : '$existingText\n\n$replyText');
      updatedList[msgIdx] = current.copyWith(
        text: combinedText,
        isStreaming: false,
        approvalRequest: current.approvalRequest?.copyWith(
          status: decision.status,
        ),
      );
      _messages = updatedList;
    }
  }

  Future<bool> approveRequest(
    ApprovalRequestInfo approval, {
    String reason = '',
  }) => _submitApprovalDecision(
    approval,
    decision: 'approve',
    reason: reason,
    requireBiometric: true,
  );

  Future<bool> rejectRequest(
    ApprovalRequestInfo approval, {
    String reason = '',
  }) => _submitApprovalDecision(
    approval,
    decision: 'reject',
    reason: reason,
    requireBiometric: false,
  );

  Future<bool> _submitApprovalDecision(
    ApprovalRequestInfo approval, {
    required String decision,
    required String reason,
    required bool requireBiometric,
  }) async {
    final PairedCredentials? creds = _credentials;
    if (creds == null || _decidingApprovalIds.contains(approval.approvalId)) {
      return false;
    }
    _decidingApprovalIds.add(approval.approvalId);
    _approvalNotices.remove(approval.approvalId);
    notifyListeners();

    bool completed = false;
    try {
      if (requireBiometric) {
        final bool available = await biometric.isAvailable();
        if (!available) {
          _approvalNotices[approval.approvalId] =
              'Thiết bị chưa thiết lập xác thực sinh trắc học / mã khóa chủ máy — không thể phê duyệt lệnh mức HIGH.';
          return false;
        }
        final bool authenticated = await biometric.authenticate(
          reason: 'Xác thực chủ máy để phê duyệt ${approval.toolName}',
        );
        if (!authenticated) {
          _approvalNotices[approval.approvalId] =
              'Xác thực sinh trắc học thất bại hoặc đã bị hủy — lệnh chưa được phê duyệt.';
          return false;
        }
      }

      final ApprovalDecisionResult result = await transport.decideApproval(
        creds,
        approvalId: approval.approvalId,
        decision: decision,
        reason: reason,
        companionDeviceId: _registeredDeviceId,
      );
      _isCoreOnline = true;
      _applyApprovalDecision(approval, result);
      completed = true;
    } on AssistantOfflineException {
      _isCoreOnline = false;
      _approvalNotices[approval.approvalId] =
          'Assistant Core tạm thời ngoại tuyến — vui lòng thử lại.';
    } on AssistantAuthException catch (e) {
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
        return false;
      }
      _approvalNotices[approval.approvalId] = e.message;
    } on AssistantApiException catch (e) {
      _approvalNotices[approval.approvalId] = e.message;
    } finally {
      _decidingApprovalIds.remove(approval.approvalId);
      notifyListeners();
    }

    if (completed && _isCoreOnline) {
      await refreshWorkspace();
    }
    return completed;
  }

  void _replaceConnectedDevice(ConnectedDevice updated) {
    _connectedDevices = List<ConnectedDevice>.unmodifiable(
      _connectedDevices.map(
        (ConnectedDevice item) =>
            item.deviceId == updated.deviceId ? updated : item,
      ),
    );
  }

  Future<ConnectedDeviceActionResult?> controlConnectedDevice(
    ConnectedDevice device, {
    required String action,
    Object? value,
  }) async {
    final PairedCredentials? creds = _credentials;
    if (creds == null) {
      return null;
    }

    final String deviceId = device.deviceId;
    final int existingIdx = _connectedDevices.indexWhere(
      (ConnectedDevice item) => item.deviceId == deviceId,
    );
    final ConnectedDevice current = existingIdx >= 0
        ? _connectedDevices[existingIdx]
        : device;
    if (current.controlType == 'sensor') {
      return null;
    }

    final int requestSeq = (_deviceActionSeq[deviceId] ?? 0) + 1;
    _deviceActionSeq[deviceId] = requestSeq;
    _inFlightDeviceActions[deviceId] =
        (_inFlightDeviceActions[deviceId] ?? 0) + 1;
    _latestDeviceActionFailed.remove(deviceId);

    final String riskTier = current.riskTier.toLowerCase();
    final bool canOptimisticToggle =
        existingIdx >= 0 &&
        current.controlType == 'toggle' &&
        (riskTier == 'low' || riskTier == 'medium') &&
        (action == 'turn_on' || action == 'turn_off');

    if (canOptimisticToggle) {
      _optimisticRollbackByDevice.putIfAbsent(deviceId, () => current);
      final bool nextOn = action == 'turn_on';
      final Map<String, Object?> nextAttrs = Map<String, Object?>.from(
        current.attributes,
      );
      if (nextAttrs['value'] is bool) {
        nextAttrs['value'] = nextOn;
      }
      _replaceConnectedDevice(
        current.copyWith(
          state: nextOn ? 'on' : 'off',
          attributes: Map<String, Object?>.unmodifiable(nextAttrs),
        ),
      );
      notifyListeners();
    }

    int decrementInFlight() {
      final int count = _inFlightDeviceActions[deviceId] ?? 0;
      final int remaining = count > 1 ? count - 1 : 0;
      if (remaining == 0) {
        _inFlightDeviceActions.remove(deviceId);
      } else {
        _inFlightDeviceActions[deviceId] = remaining;
      }
      return remaining;
    }

    void clearTrackingIfIdle(int remaining) {
      if (remaining == 0) {
        _optimisticRollbackByDevice.remove(deviceId);
        _latestDeviceActionFailed.remove(deviceId);
      }
    }

    void rollbackOnFailure(int remaining) {
      final bool isLatest = _deviceActionSeq[deviceId] == requestSeq;
      if (isLatest) {
        _latestDeviceActionFailed.add(deviceId);
      }
      if (isLatest ||
          (remaining == 0 && _latestDeviceActionFailed.contains(deviceId))) {
        final ConnectedDevice? rollback = _optimisticRollbackByDevice[deviceId];
        if (rollback != null) {
          _replaceConnectedDevice(rollback);
        }
      }
      clearTrackingIfIdle(remaining);
    }

    bool decremented = false;
    int finishInFlight() {
      decremented = true;
      return decrementInFlight();
    }

    try {
      final ConnectedDeviceActionResult result = await transport
          .executeConnectedDeviceAction(
            creds,
            deviceId: deviceId,
            action: action,
            value: value,
            sessionId: _activeSessionId,
            companionDeviceId: _registeredDeviceId,
          );
      final int remaining = finishInFlight();
      _isCoreOnline = true;
      final bool isLatest = _deviceActionSeq[deviceId] == requestSeq;
      if (result.isPendingApproval) {
        rollbackOnFailure(remaining);
        if (result.approvalRequest != null) {
          _upsertPendingApproval(result.approvalRequest!);
        }
      } else if (result.device != null) {
        if (_optimisticRollbackByDevice.containsKey(deviceId)) {
          _optimisticRollbackByDevice[deviceId] = result.device!;
        }
        if (isLatest ||
            (remaining == 0 && _latestDeviceActionFailed.contains(deviceId))) {
          _replaceConnectedDevice(result.device!);
          _latestDeviceActionFailed.remove(deviceId);
        }
        clearTrackingIfIdle(remaining);
      } else {
        clearTrackingIfIdle(remaining);
      }
      notifyListeners();
      return result;
    } on AssistantOfflineException {
      final int remaining = finishInFlight();
      _isCoreOnline = false;
      rollbackOnFailure(remaining);
      notifyListeners();
      return null;
    } on AssistantAuthException catch (e) {
      final int remaining = finishInFlight();
      if (e.isDeviceRevoked) {
        clearTrackingIfIdle(remaining);
        await _handleDeviceRevoked(e.message);
        return null;
      }
      _chatError = e.message;
      rollbackOnFailure(remaining);
      notifyListeners();
      return null;
    } on AssistantApiException catch (e) {
      final int remaining = finishInFlight();
      _chatError = e.message;
      rollbackOnFailure(remaining);
      notifyListeners();
      return null;
    } finally {
      if (!decremented) {
        clearTrackingIfIdle(decrementInFlight());
      }
    }
  }

  Future<void> loadDeviceSchedules(ConnectedDevice device) async {
    final PairedCredentials? creds = _credentials;
    final String deviceId = device.deviceId;
    if (creds == null) {
      return;
    }
    if (device.controlType == 'sensor' || !device.supportsSchedules) {
      _schedulesByDevice.remove(deviceId);
      _scheduleErrorsByDevice.remove(deviceId);
      _loadingScheduleDeviceIds.remove(deviceId);
      notifyListeners();
      return;
    }
    _loadingScheduleDeviceIds.add(deviceId);
    _scheduleErrorsByDevice.remove(deviceId);
    notifyListeners();
    try {
      final DeviceScheduleListResult result = await transport
          .listDeviceSchedules(
            creds,
            deviceId: deviceId,
            companionDeviceId: _registeredDeviceId,
          );
      _isCoreOnline = true;
      _schedulesByDevice[deviceId] = List<DeviceSchedule>.unmodifiable(
        result.schedules,
      );
      _scheduleErrorsByDevice.remove(deviceId);
    } on AssistantOfflineException {
      _isCoreOnline = false;
      _scheduleErrorsByDevice[deviceId] =
          'Assistant Core tạm thời ngoại tuyến — không thể tải lịch hẹn.';
    } on AssistantAuthException catch (e) {
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
        return;
      }
      _scheduleErrorsByDevice[deviceId] = e.message;
    } on AssistantApiException catch (e) {
      _scheduleErrorsByDevice[deviceId] = e.message;
    } finally {
      _loadingScheduleDeviceIds.remove(deviceId);
      notifyListeners();
    }
  }

  Future<DeviceSchedule?> createDeviceSchedule(
    ConnectedDevice device, {
    String label = '',
    bool enabled = true,
    required String time,
    required String repeatMode,
    List<String> weekdays = const <String>[],
    required String action,
    Object? value,
  }) async {
    final PairedCredentials? creds = _credentials;
    final String deviceId = device.deviceId;
    if (creds == null) {
      return null;
    }
    _scheduleErrorsByDevice.remove(deviceId);
    notifyListeners();
    try {
      final DeviceSchedule created = await transport.createDeviceSchedule(
        creds,
        deviceId: deviceId,
        label: label,
        enabled: enabled,
        time: time,
        repeatMode: repeatMode,
        weekdays: weekdays,
        action: action,
        value: value,
        companionDeviceId: _registeredDeviceId,
      );
      _isCoreOnline = true;
      final List<DeviceSchedule> existing =
          _schedulesByDevice[deviceId] ?? const <DeviceSchedule>[];
      _schedulesByDevice[deviceId] = List<DeviceSchedule>.unmodifiable(
        <DeviceSchedule>[...existing, created],
      );
      notifyListeners();
      return created;
    } on AssistantOfflineException {
      _isCoreOnline = false;
      _scheduleErrorsByDevice[deviceId] =
          'Assistant Core tạm thời ngoại tuyến — không thể lưu lịch hẹn.';
      notifyListeners();
      return null;
    } on AssistantAuthException catch (e) {
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
        return null;
      }
      _scheduleErrorsByDevice[deviceId] = e.message;
      notifyListeners();
      return null;
    } on AssistantApiException catch (e) {
      _scheduleErrorsByDevice[deviceId] = e.message;
      notifyListeners();
      return null;
    }
  }

  Future<bool> toggleDeviceScheduleEnabled(
    ConnectedDevice device,
    DeviceSchedule schedule,
    bool enabled,
  ) async {
    final PairedCredentials? creds = _credentials;
    final String deviceId = device.deviceId;
    final String scheduleId = schedule.scheduleId;
    if (creds == null || _mutatingScheduleIds.contains(scheduleId)) {
      return false;
    }
    _mutatingScheduleIds.add(scheduleId);
    _scheduleErrorsByDevice.remove(deviceId);
    notifyListeners();
    try {
      final DeviceSchedule updated = await transport.updateDeviceSchedule(
        creds,
        deviceId: deviceId,
        scheduleId: scheduleId,
        enabled: enabled,
        companionDeviceId: _registeredDeviceId,
      );
      _isCoreOnline = true;
      final List<DeviceSchedule> existing =
          _schedulesByDevice[deviceId] ?? const <DeviceSchedule>[];
      _schedulesByDevice[deviceId] = List<DeviceSchedule>.unmodifiable(
        existing.map(
          (DeviceSchedule item) =>
              item.scheduleId == scheduleId ? updated : item,
        ),
      );
      return true;
    } on AssistantOfflineException {
      _isCoreOnline = false;
      _scheduleErrorsByDevice[deviceId] =
          'Assistant Core tạm thời ngoại tuyến — không thể cập nhật lịch hẹn.';
      return false;
    } on AssistantAuthException catch (e) {
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
        return false;
      }
      _scheduleErrorsByDevice[deviceId] = e.message;
      return false;
    } on AssistantApiException catch (e) {
      _scheduleErrorsByDevice[deviceId] = e.message;
      return false;
    } finally {
      _mutatingScheduleIds.remove(scheduleId);
      notifyListeners();
    }
  }

  Future<bool> deleteDeviceSchedule(
    ConnectedDevice device,
    String scheduleId,
  ) async {
    final PairedCredentials? creds = _credentials;
    final String deviceId = device.deviceId;
    if (creds == null || _mutatingScheduleIds.contains(scheduleId)) {
      return false;
    }
    _mutatingScheduleIds.add(scheduleId);
    _scheduleErrorsByDevice.remove(deviceId);
    notifyListeners();
    try {
      await transport.deleteDeviceSchedule(
        creds,
        deviceId: deviceId,
        scheduleId: scheduleId,
        companionDeviceId: _registeredDeviceId,
      );
      _isCoreOnline = true;
      final List<DeviceSchedule> existing =
          _schedulesByDevice[deviceId] ?? const <DeviceSchedule>[];
      _schedulesByDevice[deviceId] = List<DeviceSchedule>.unmodifiable(
        existing.where((DeviceSchedule item) => item.scheduleId != scheduleId),
      );
      return true;
    } on AssistantOfflineException {
      _isCoreOnline = false;
      _scheduleErrorsByDevice[deviceId] =
          'Assistant Core tạm thời ngoại tuyến — không thể xóa lịch hẹn.';
      return false;
    } on AssistantAuthException catch (e) {
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
        return false;
      }
      _scheduleErrorsByDevice[deviceId] = e.message;
      return false;
    } on AssistantApiException catch (e) {
      _scheduleErrorsByDevice[deviceId] = e.message;
      return false;
    } finally {
      _mutatingScheduleIds.remove(scheduleId);
      notifyListeners();
    }
  }

  Future<void> _refreshLocalCalendarEvents() async {
    if (!activeCapabilityIds.contains('calendar.read')) {
      _upcomingCalendarEvents = const <Map<String, Object?>>[];
      return;
    }
    try {
      final Map<String, Object?> payload = await capabilities.executeAction(
        'calendar.read',
        const <String, Object?>{'limit': 3},
      );
      final Object? rawEvents = payload['events'];
      if (rawEvents is List<Object?>) {
        final List<Map<String, Object?>> parsed = <Map<String, Object?>>[];
        for (final Object? item in rawEvents) {
          if (item is Map<Object?, Object?>) {
            parsed.add(
              Map<String, Object?>.unmodifiable(<String, Object?>{
                for (final MapEntry<Object?, Object?> entry in item.entries)
                  if (entry.key is String) entry.key as String: entry.value,
              }),
            );
          }
        }
        _upcomingCalendarEvents = List<Map<String, Object?>>.unmodifiable(
          parsed,
        );
      } else {
        _upcomingCalendarEvents = const <Map<String, Object?>>[];
      }
    } on Object {
      _upcomingCalendarEvents = const <Map<String, Object?>>[];
    }
  }

  String _resolveOnboardingBridgeName(String bridgeId) {
    for (final OnboardingBridgeInfo bridge in _onboardingBridges) {
      if (bridge.bridgeId == bridgeId) {
        return bridge.bridgeName;
      }
    }
    for (final OnboardingOption option in _onboardingOptions) {
      if (option.bridgeId == bridgeId && option.bridgeName.isNotEmpty) {
        return option.bridgeName;
      }
    }
    for (final OnboardingCandidateMatch match in _candidateMatchesById.values) {
      if (match.bridgeId == bridgeId &&
          match.bridgeName != null &&
          match.bridgeName!.isNotEmpty) {
        return match.bridgeName!;
      }
    }
    return bridgeId;
  }

  String _candidateSignature(List<DiscoveredNearbyDevice> devices) {
    return devices
        .map(
          (DiscoveredNearbyDevice d) =>
              '${d.id}|${d.transport.wireValue}|${d.displayName}|${d.host ?? ""}|${d.serviceType ?? ""}|${d.serviceUuids.join(",")}',
        )
        .join(';');
  }

  Future<void> startNearbyDeviceScan({
    Duration duration = NearbyDeviceClassifier.defaultScanDuration,
  }) async {
    if (_disposed) {
      return;
    }
    _scanSessionSeq += 1;
    final int sessionSeq = _scanSessionSeq;
    _matchDebounceTimer?.cancel();
    _matchDebounceTimer = null;
    final StreamSubscription<NearbyScanEvent>? prevSub = _nearbyScanSub;
    _nearbyScanSub = null;
    if (prevSub != null) {
      await prevSub.cancel();
    }

    _lastMatchedSignature = '';
    _nearbyScanError = null;
    _nearbyDevices = const <DiscoveredNearbyDevice>[];
    _candidateMatchesById = const <String, OnboardingCandidateMatch>{};

    final NearbyDeviceScannerPort? scanner = nearbyScanner;
    if (scanner == null) {
      _isScanningNearby = false;
      _nearbyRadioStatus = const NearbyRadioStatus(
        wifiState: NearbyRadioState.unavailable,
        bluetoothState: NearbyRadioState.unavailable,
        wifiMessage: 'Thiết bị chưa cấu hình bộ quét Wi-Fi cục bộ.',
        bluetoothMessage: 'Thiết bị chưa cấu hình bộ quét Bluetooth LE.',
      );
      notifyListeners();
      return;
    }

    _isScanningNearby = true;
    _nearbyRadioStatus = const NearbyRadioStatus(
      wifiState: NearbyRadioState.scanning,
      bluetoothState: NearbyRadioState.scanning,
    );
    notifyListeners();

    _nearbyScanSub = scanner
        .scanNearby(duration: duration)
        .listen(
          (NearbyScanEvent event) {
            if (_disposed || sessionSeq != _scanSessionSeq) {
              return;
            }
            _nearbyDevices = List<DiscoveredNearbyDevice>.unmodifiable(
              event.devices,
            );
            _nearbyRadioStatus = event.radioStatus;
            _nearbyScanError = event.errorMessage;
            _isScanningNearby = event.isScanning && !event.isDone;
            notifyListeners();
            if (_nearbyDevices.isNotEmpty) {
              _scheduleCandidateMatch(
                sessionSeq: sessionSeq,
                immediate: event.isDone,
              );
            }
          },
          onError: (Object error) {
            if (_disposed || sessionSeq != _scanSessionSeq) {
              return;
            }
            _isScanningNearby = false;
            _nearbyScanError = error.toString();
            notifyListeners();
          },
          onDone: () {
            if (_disposed || sessionSeq != _scanSessionSeq) {
              return;
            }
            _nearbyScanSub = null;
            _isScanningNearby = false;
            if (_nearbyDevices.isNotEmpty) {
              _scheduleCandidateMatch(sessionSeq: sessionSeq, immediate: true);
            }
            notifyListeners();
          },
          cancelOnError: false,
        );
  }

  void _scheduleCandidateMatch({
    required int sessionSeq,
    required bool immediate,
  }) {
    _matchDebounceTimer?.cancel();
    _matchDebounceTimer = null;
    if (immediate) {
      unawaited(_matchDiscoveredCandidates(sessionSeq: sessionSeq));
      return;
    }
    _matchDebounceTimer = Timer(const Duration(milliseconds: 150), () {
      _matchDebounceTimer = null;
      unawaited(_matchDiscoveredCandidates(sessionSeq: sessionSeq));
    });
  }

  Future<void> _matchDiscoveredCandidates({required int sessionSeq}) async {
    final PairedCredentials? creds = _credentials;
    final List<DiscoveredNearbyDevice> snapshot = _nearbyDevices;
    if (_disposed ||
        creds == null ||
        snapshot.isEmpty ||
        sessionSeq != _scanSessionSeq) {
      return;
    }
    final String signature = _candidateSignature(snapshot);
    if (signature == _lastMatchedSignature) {
      return;
    }
    _lastMatchedSignature = signature;
    final int reqSeq = ++_matchRequestSeq;
    try {
      final List<OnboardingCandidateMatch> matches = await transport
          .matchOnboardingCandidates(
            creds,
            candidates: snapshot
                .map((DiscoveredNearbyDevice d) => d.toMatchCandidateJson())
                .toList(growable: false),
            companionDeviceId: _registeredDeviceId,
          );
      if (_disposed ||
          sessionSeq != _scanSessionSeq ||
          reqSeq != _matchRequestSeq) {
        return;
      }
      _isCoreOnline = true;
      final Map<String, OnboardingCandidateMatch> byId =
          <String, OnboardingCandidateMatch>{
            for (final OnboardingCandidateMatch item in matches)
              if (item.candidateId.isNotEmpty) item.candidateId: item,
          };
      _candidateMatchesById = Map<String, OnboardingCandidateMatch>.unmodifiable(
        byId,
      );
      notifyListeners();
    } on AssistantAuthException catch (e) {
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
      }
    } on AssistantOfflineException {
      _isCoreOnline = false;
      notifyListeners();
    } on AssistantApiException {
      // Keep scan results visible even if match endpoint temporarily fails.
    }
  }

  Future<void> stopNearbyDeviceScan({bool notify = true}) async {
    _scanSessionSeq += 1;
    _matchDebounceTimer?.cancel();
    _matchDebounceTimer = null;
    final StreamSubscription<NearbyScanEvent>? sub = _nearbyScanSub;
    _nearbyScanSub = null;
    final bool wasScanning = _isScanningNearby;
    _isScanningNearby = false;
    if (sub != null) {
      await sub.cancel();
    }
    if (nearbyScanner != null) {
      await nearbyScanner!.stopScan();
    }
    if (notify && wasScanning && !_disposed) {
      notifyListeners();
    }
  }

  Future<void> loadOnboardingOptions() async {
    final PairedCredentials? creds = _credentials;
    if (creds == null || _disposed) {
      return;
    }
    _isLoadingOnboardingOptions = true;
    _onboardingError = null;
    notifyListeners();
    try {
      final OnboardingOptionsResult result = await transport
          .listOnboardingOptions(
            creds,
            companionDeviceId: _registeredDeviceId,
          );
      if (_disposed) {
        return;
      }
      _isCoreOnline = true;
      _onboardingBridges = List<OnboardingBridgeInfo>.unmodifiable(
        result.bridges,
      );
      _onboardingOptions = List<OnboardingOption>.unmodifiable(result.options);
      _onboardingError = null;
    } on AssistantOfflineException {
      _isCoreOnline = false;
      _onboardingError =
          'Assistant Core tạm thời ngoại tuyến — không thể tải danh sách tích hợp.';
    } on AssistantAuthException catch (e) {
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
        return;
      }
      _onboardingError = e.message;
    } on AssistantApiException catch (e) {
      _onboardingError = e.message;
    } finally {
      _isLoadingOnboardingOptions = false;
      notifyListeners();
    }
  }

  Future<void> _bestEffortCancelOnboardingFlow(
    PairedCredentials creds, {
    required String bridgeId,
    required String flowId,
  }) async {
    try {
      await transport.cancelOnboardingFlow(
        creds,
        bridgeId: bridgeId,
        flowId: flowId,
        companionDeviceId: _registeredDeviceId,
      );
    } on Object {
      // Best-effort cancellation so closing the sheet never blocks the user.
    }
  }

  Future<OnboardingStep?> startDeviceOnboarding({
    required String bridgeId,
    required String handler,
    String? flowId,
    String? bridgeName,
    Map<String, Object?> discoveryData = const <String, Object?>{},
  }) async {
    final PairedCredentials? creds = _credentials;
    if (creds == null || _isSubmittingOnboarding || _disposed) {
      return null;
    }
    if (_isScanningNearby) {
      unawaited(stopNearbyDeviceScan());
    }
    final int epoch = _onboardingEpoch;
    _isSubmittingOnboarding = true;
    _onboardingError = null;
    notifyListeners();
    try {
      final OnboardingStep step = await transport.startOnboardingFlow(
        creds,
        bridgeId: bridgeId,
        handler: handler,
        flowId: flowId,
        discoveryData: discoveryData,
        companionDeviceId: _registeredDeviceId,
      );
      final String resolvedBridgeId = step.bridgeId.isNotEmpty
          ? step.bridgeId
          : bridgeId;
      if (_disposed || epoch != _onboardingEpoch) {
        if (!_disposed &&
            step.flowId.isNotEmpty &&
            step.stepType != 'create_entry' &&
            step.stepType != 'abort') {
          await _bestEffortCancelOnboardingFlow(
            creds,
            bridgeId: resolvedBridgeId,
            flowId: step.flowId,
          );
        }
        return null;
      }
      _isCoreOnline = true;
      _activeOnboardingBridgeId = resolvedBridgeId;
      _activeOnboardingBridgeName =
          (bridgeName != null && bridgeName.trim().isNotEmpty)
          ? bridgeName.trim()
          : _resolveOnboardingBridgeName(resolvedBridgeId);
      _activeOnboardingStep = step;
      _isSubmittingOnboarding = false;
      notifyListeners();
      if (step.stepType == 'create_entry') {
        await refreshWorkspace();
      }
      return step;
    } on AssistantOfflineException {
      if (_disposed || epoch != _onboardingEpoch) {
        return null;
      }
      _isCoreOnline = false;
      _onboardingError =
          'Assistant Core tạm thời ngoại tuyến — không thể khởi tạo kết nối.';
      return null;
    } on AssistantAuthException catch (e) {
      if (_disposed || epoch != _onboardingEpoch) {
        return null;
      }
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
        return null;
      }
      _onboardingError = e.message;
      return null;
    } on AssistantApiException catch (e) {
      if (_disposed || epoch != _onboardingEpoch) {
        return null;
      }
      _onboardingError = e.message;
      return null;
    } finally {
      if (epoch == _onboardingEpoch && _isSubmittingOnboarding) {
        _isSubmittingOnboarding = false;
        notifyListeners();
      }
    }
  }

  Future<OnboardingStep?> submitDeviceOnboardingStep({
    Map<String, Object?> userInput = const <String, Object?>{},
    String? nextStepId,
  }) async {
    final PairedCredentials? creds = _credentials;
    final OnboardingStep? current = _activeOnboardingStep;
    final String? bridgeId = _activeOnboardingBridgeId;
    if (creds == null ||
        current == null ||
        bridgeId == null ||
        bridgeId.isEmpty ||
        current.flowId.isEmpty ||
        _isSubmittingOnboarding ||
        _disposed) {
      return null;
    }
    final int epoch = _onboardingEpoch;
    _isSubmittingOnboarding = true;
    _onboardingError = null;
    notifyListeners();
    try {
      final OnboardingStep nextStep = await transport.submitOnboardingStep(
        creds,
        bridgeId: bridgeId,
        flowId: current.flowId,
        userInput: userInput,
        nextStepId: nextStepId,
        companionDeviceId: _registeredDeviceId,
      );
      if (_disposed || epoch != _onboardingEpoch) {
        if (!_disposed &&
            nextStep.flowId.isNotEmpty &&
            nextStep.stepType != 'create_entry' &&
            nextStep.stepType != 'abort') {
          await _bestEffortCancelOnboardingFlow(
            creds,
            bridgeId: nextStep.bridgeId.isNotEmpty ? nextStep.bridgeId : bridgeId,
            flowId: nextStep.flowId,
          );
        }
        return null;
      }
      _isCoreOnline = true;
      _activeOnboardingStep = nextStep;
      _isSubmittingOnboarding = false;
      notifyListeners();
      if (nextStep.stepType == 'create_entry') {
        await refreshWorkspace();
      }
      return nextStep;
    } on AssistantOfflineException {
      if (_disposed || epoch != _onboardingEpoch) {
        return null;
      }
      _isCoreOnline = false;
      _onboardingError =
          'Assistant Core tạm thời ngoại tuyến — vui lòng thử lại.';
      return null;
    } on AssistantAuthException catch (e) {
      if (_disposed || epoch != _onboardingEpoch) {
        return null;
      }
      if (e.isDeviceRevoked) {
        await _handleDeviceRevoked(e.message);
        return null;
      }
      _onboardingError = e.message;
      return null;
    } on AssistantApiException catch (e) {
      if (_disposed || epoch != _onboardingEpoch) {
        return null;
      }
      _onboardingError = e.message;
      return null;
    } finally {
      if (epoch == _onboardingEpoch && _isSubmittingOnboarding) {
        _isSubmittingOnboarding = false;
        notifyListeners();
      }
    }
  }

  Future<void> cancelDeviceOnboarding({bool notify = true}) async {
    _onboardingEpoch += 1;
    final PairedCredentials? creds = _credentials;
    final OnboardingStep? step = _activeOnboardingStep;
    final String? bridgeId = _activeOnboardingBridgeId;
    _activeOnboardingStep = null;
    _activeOnboardingBridgeId = null;
    _activeOnboardingBridgeName = null;
    _onboardingError = null;
    _isSubmittingOnboarding = false;
    if (notify) {
      notifyListeners();
    }

    if (creds != null &&
        bridgeId != null &&
        bridgeId.isNotEmpty &&
        step != null &&
        step.flowId.isNotEmpty &&
        step.stepType != 'create_entry' &&
        step.stepType != 'abort') {
      await _bestEffortCancelOnboardingFlow(
        creds,
        bridgeId: bridgeId,
        flowId: step.flowId,
      );
    }
  }

  void clearActiveOnboardingFlow() {
    if (_activeOnboardingStep == null &&
        _activeOnboardingBridgeId == null &&
        _onboardingError == null) {
      return;
    }
    _activeOnboardingStep = null;
    _activeOnboardingBridgeId = null;
    _activeOnboardingBridgeName = null;
    _onboardingError = null;
    _isSubmittingOnboarding = false;
    notifyListeners();
  }

  Future<void> refreshWorkspace() async {
    final PairedCredentials? creds = _credentials;
    if (creds == null) {
      return;
    }
    final List<Object> errors = <Object>[];
    Future<T?> capture<T>(Future<T> future) async {
      try {
        return await future;
      } on AssistantAuthException catch (e) {
        errors.add(e);
      } on AssistantOfflineException catch (e) {
        errors.add(e);
      } on AssistantApiException catch (e) {
        errors.add(e);
      }
      return null;
    }

    final Future<List<SessionSummary>?> sessionsFuture = capture(
      transport.listSessions(creds),
    );
    final Future<List<TaskItem>?> tasksFuture = capture(
      transport.listTasks(creds),
    );
    final Future<ConnectedDevicesCatalogResult?> devicesFuture = capture(
      transport.listConnectedDevicesCatalog(creds),
    );
    final Future<List<BridgeAlertEvent>?> alertsFuture = capture(
      transport.listDeviceAlerts(creds),
    );
    final Future<List<ApprovalRequestInfo>?> approvalsFuture = capture(
      transport.listPendingApprovals(creds),
    );
    await Future.wait<void>(<Future<void>>[
      sessionsFuture,
      tasksFuture,
      devicesFuture,
      alertsFuture,
      approvalsFuture,
    ]);
    if (_disposed || _credentials == null) {
      return;
    }

    if (errors.isNotEmpty) {
      AssistantAuthException? revokedError;
      bool offline = false;
      String? messageError;
      for (final Object error in errors) {
        if (error is AssistantAuthException && error.isDeviceRevoked) {
          revokedError ??= error;
        } else if (error is AssistantOfflineException ||
            (error is AssistantApiException &&
                (error.statusCode == 502 ||
                    error.statusCode == 503 ||
                    error.statusCode == 504))) {
          offline = true;
        } else if (error is AssistantAuthException) {
          messageError ??= error.message;
        } else if (error is AssistantApiException) {
          messageError ??= error.message;
        }
      }
      if (revokedError != null) {
        await _handleDeviceRevoked(revokedError.message);
        return;
      }
      if (offline) {
        _isCoreOnline = false;
      } else if (messageError != null) {
        _chatError = messageError;
      }
      notifyListeners();
      return;
    }

    _sessions = (await sessionsFuture)!;
    _tasks = (await tasksFuture)!;
    final ConnectedDevicesCatalogResult deviceCatalog = (await devicesFuture)!;
    _canOnboardDevices = deviceCatalog.canOnboardDevices;
    final List<ConnectedDevice> freshDevices = deviceCatalog.devices;
    if (_optimisticRollbackByDevice.isEmpty) {
      _connectedDevices = List<ConnectedDevice>.unmodifiable(freshDevices);
    } else {
      final Map<String, ConnectedDevice> currentById =
          <String, ConnectedDevice>{
            for (final ConnectedDevice item in _connectedDevices)
              item.deviceId: item,
          };
      _connectedDevices = List<ConnectedDevice>.unmodifiable(
        freshDevices.map((ConnectedDevice fresh) {
          if (_optimisticRollbackByDevice.containsKey(fresh.deviceId)) {
            // Update rollback baseline to fresh server snapshot while preserving optimistic UI.
            _optimisticRollbackByDevice[fresh.deviceId] = fresh;
            return currentById[fresh.deviceId] ?? fresh;
          }
          return fresh;
        }),
      );
    }
    _bridgeAlerts = _mergeBridgeAlerts(_bridgeAlerts, (await alertsFuture)!);
    _pendingApprovals = List<ApprovalRequestInfo>.unmodifiable(
      (await approvalsFuture)!,
    );
    _isCoreOnline = true;
    _chatError = null;
    await _ensureDeviceRegisteredAndRealtimeConnected();
    await _refreshLocalCalendarEvents();
    notifyListeners();
    unawaited(refreshWeather(requestPermission: false));
  }

  Future<void> refreshWeather({bool requestPermission = false}) async {
    final LocationPort? locationPort = location;
    final PairedCredentials? creds = _credentials;
    if (_disposed || locationPort == null || creds == null) {
      return;
    }
    if (!requestPermission && _isRequestingWeatherPermission) {
      return;
    }
    final int reqSeq = ++_weatherRequestSeq;
    _isLoadingWeather = true;
    if (requestPermission) {
      _isRequestingWeatherPermission = true;
    }
    notifyListeners();
    try {
      final DeviceLocationResult loc = await locationPort.getCurrentLocation(
        requestPermission: requestPermission,
      );
      if (_disposed || _credentials == null || reqSeq != _weatherRequestSeq) {
        return;
      }
      if (requestPermission) {
        _isRequestingWeatherPermission = false;
      }
      _weatherLocationStatus = loc.status;
      if (loc.status == DeviceLocationStatus.permissionDenied ||
          loc.status == DeviceLocationStatus.serviceDisabled) {
        _weather = null;
      } else if (loc.isOk) {
        final WeatherSnapshot? snapshot = await transport.getCurrentWeather(
          creds,
          latitude: loc.latitude!,
          longitude: loc.longitude!,
          locationName: loc.localityName,
        );
        if (_disposed || _credentials == null || reqSeq != _weatherRequestSeq) {
          return;
        }
        if (snapshot != null) {
          _weather = snapshot;
        }
      }
    } on Object {
      // Weather is read-only context; never disrupt Assistant Core online state.
    } finally {
      if (requestPermission && reqSeq == _weatherRequestSeq) {
        _isRequestingWeatherPermission = false;
      }
      if (!_disposed && reqSeq == _weatherRequestSeq) {
        _isLoadingWeather = false;
        notifyListeners();
      }
    }
  }

  Future<bool> scanAndPair() async {
    if (_isScanningQr || _isBusy) {
      return false;
    }
    _isScanningQr = true;
    _pairingError = null;
    notifyListeners();
    try {
      final String? rawQr = await qrScanner.scanQrCode();
      if (rawQr == null || rawQr.trim().isEmpty) {
        return false;
      }
      return await pairWithRawPayload(rawQr);
    } on QrScannerException catch (e) {
      _pairingError = e.message;
      notifyListeners();
      return false;
    } on Object catch (e) {
      _pairingError = 'Không thể quét Mã QR: $e';
      notifyListeners();
      return false;
    } finally {
      _isScanningQr = false;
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
      _pendingPairingDraft = null;
      _pendingPairingRawPayload = null;
      _isCoreOnline = true;
      _selectedTabIndex = tabHome;
      _lastNonAssistantTabIndex = tabHome;
      _deviceProfile = await capabilities.getDeviceProfile();
      _supportedCapabilities = await capabilities.getSupportedCapabilities();
      await refreshWorkspace();
      pairedOk = _credentials != null;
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
      if (_selectedTabIndex != tabAssistant) {
        _lastNonAssistantTabIndex = _selectedTabIndex;
      }
      _selectedTabIndex = tabAssistant;
      notifyListeners();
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

    // Ensure Companion Device WebSocket is open before Assistant Core starts the turn.
    if (_shouldMaintainRealtimeConnection && !_isRealtimeConnected) {
      await _ensureDeviceRegisteredAndRealtimeConnected();
    }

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
          companionDeviceId: _registeredDeviceId,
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
                _upsertPendingApproval(approval);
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
    if (!_shouldMaintainRealtimeConnection && _isRealtimeConnected) {
      await _disconnectRealtime();
      notifyListeners();
    }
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
      if (_selectedTabIndex != tabAssistant) {
        _lastNonAssistantTabIndex = _selectedTabIndex;
      }
      _selectedTabIndex = tabAssistant;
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
    _credentials = null;
    _pendingPairingDraft = null;
    _pendingPairingRawPayload = null;
    _registeredDeviceId = null;
    _pairingError = null;
    _selectedTabIndex = tabHome;
    _lastNonAssistantTabIndex = tabHome;
    _favoriteDeviceIds.clear();
    if (preferences != null) {
      await preferences!.writeFavoriteDeviceIds(const <String>{});
    }
    _isCoreOnline = true;
    _activeSessionId = null;
    _activeSessionTitle = '';
    _messages = const <ChatMessage>[];
    _isStreamingChat = false;
    _chatError = null;
    _sessions = const <SessionSummary>[];
    _tasks = const <TaskItem>[];
    _upcomingCalendarEvents = const <Map<String, Object?>>[];
    _weatherRequestSeq += 1;
    _weather = null;
    _weatherLocationStatus = null;
    _isLoadingWeather = false;
    _isRequestingWeatherPermission = false;
    _connectedDevices = const <ConnectedDevice>[];
    _canOnboardDevices = false;
    _isScanningNearby = false;
    _nearbyDevices = const <DiscoveredNearbyDevice>[];
    _nearbyRadioStatus = const NearbyRadioStatus();
    _nearbyScanError = null;
    _candidateMatchesById = const <String, OnboardingCandidateMatch>{};
    _lastMatchedSignature = '';
    _onboardingEpoch += 1;
    _onboardingOptions = const <OnboardingOption>[];
    _onboardingBridges = const <OnboardingBridgeInfo>[];
    _isLoadingOnboardingOptions = false;
    _activeOnboardingStep = null;
    _activeOnboardingBridgeId = null;
    _activeOnboardingBridgeName = null;
    _isSubmittingOnboarding = false;
    _onboardingError = null;
    _matchDebounceTimer?.cancel();
    _matchDebounceTimer = null;
    final StreamSubscription<NearbyScanEvent>? scanSub = _nearbyScanSub;
    _nearbyScanSub = null;
    unawaited(scanSub?.cancel());
    if (nearbyScanner != null) {
      unawaited(nearbyScanner!.stopScan());
    }
    _deviceActionSeq.clear();
    _inFlightDeviceActions.clear();
    _latestDeviceActionFailed.clear();
    _optimisticRollbackByDevice.clear();
    _schedulesByDevice.clear();
    _loadingScheduleDeviceIds.clear();
    _scheduleErrorsByDevice.clear();
    _mutatingScheduleIds.clear();
    _bridgeAlerts = const <BridgeAlertEvent>[];
    _pendingApprovals = const <ApprovalRequestInfo>[];
    _decidedApprovalStatuses.clear();
    _approvalNotices.clear();
    _decidingApprovalIds.clear();
    _voiceNotice = null;
    _pendingQuickAssist = null;
    final StreamSubscription<ChatStreamEvent>? chatSub = _chatStreamSub;
    _chatStreamSub = null;
    unawaited(chatSub?.cancel());
    await _disconnectRealtime();
    await stopVoiceListening();
    await voice.stopSpeaking();
    await vault.clearCredentials();
    notifyListeners();
  }

  void dispose() {
    _disposed = true;
    _onboardingEpoch += 1;
    _weatherRequestSeq += 1;
    _isRequestingWeatherPermission = false;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    unawaited(_realtimeSub?.cancel());
    unawaited(_realtimeSession?.close());
    _realtimeSub = null;
    _realtimeSession = null;
    _isRealtimeConnected = false;
    unawaited(_chatStreamSub?.cancel());
    unawaited(_voiceSub?.cancel());
    _matchDebounceTimer?.cancel();
    _matchDebounceTimer = null;
    unawaited(_nearbyScanSub?.cancel());
    _nearbyScanSub = null;
    if (nearbyScanner != null) {
      unawaited(nearbyScanner!.stopScan());
    }
    transport.close();
    _listeners.clear();
  }
}
