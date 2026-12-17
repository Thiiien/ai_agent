import AVFoundation
import Contacts
import EventKit
import Flutter
import LocalAuthentication
import Security
import Speech
import UIKit
import UserNotifications

final class AegisDeepLinkCoordinator {
  static let shared = AegisDeepLinkCoordinator()
  var initialLink: String?
  var channel: FlutterMethodChannel?

  func dispatch(url: URL) {
    dispatch(url)
  }

  func dispatch(_ url: URL) {
    let raw = url.absoluteString
    if let activeChannel = channel {
      activeChannel.invokeMethod("onDeepLink", arguments: raw)
    } else {
      initialLink = raw
    }
  }
}

final class AegisQrScannerViewController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
  private let captureSession = AVCaptureSession()
  private var previewLayer: AVCaptureVideoPreviewLayer?
  private var completed = false
  private let onFinish: (String?, FlutterError?) -> Void

  init(onFinish: @escaping (String?, FlutterError?) -> Void) {
    self.onFinish = onFinish
    super.init(nibName: nil, bundle: nil)
    modalPresentationStyle = .fullScreen
  }

  @available(*, unavailable)
  required init?(coder: NSCoder) {
    fatalError("init(coder:) has not been implemented")
  }

  override func viewDidLoad() {
    super.viewDidLoad()
    view.backgroundColor = .black

    guard let videoDevice = AVCaptureDevice.default(for: .video),
          let videoInput = try? AVCaptureDeviceInput(device: videoDevice),
          captureSession.canAddInput(videoInput) else {
      // shortcut: iOS Simulator lacks physical AVCaptureDevice video input, test live QR frames on physical iPhone hardware or attach a virtual AVCaptureDevice in UI tests
      completeAndDismiss(
        code: nil,
        error: FlutterError(
          code: "CAMERA_SCANNER_UNAVAILABLE",
          message: "Không tìm thấy phần cứng camera trên thiết bị — vui lòng dán gói Mã QR hoặc nhập tay dự phòng.",
          details: nil
        )
      )
      return
    }
    captureSession.addInput(videoInput)

    let metadataOutput = AVCaptureMetadataOutput()
    guard captureSession.canAddOutput(metadataOutput) else {
      completeAndDismiss(
        code: nil,
        error: FlutterError(
          code: "CAMERA_SCANNER_UNAVAILABLE",
          message: "Không thể khởi tạo bộ đọc Mã QR trên camera.",
          details: nil
        )
      )
      return
    }
    captureSession.addOutput(metadataOutput)
    metadataOutput.setMetadataObjectsDelegate(self, queue: .main)
    guard metadataOutput.availableMetadataObjectTypes.contains(.qr) else {
      completeAndDismiss(
        code: nil,
        error: FlutterError(
          code: "CAMERA_SCANNER_UNAVAILABLE",
          message: "Camera hiện tại không hỗ trợ nhận diện Mã QR.",
          details: nil
        )
      )
      return
    }
    metadataOutput.metadataObjectTypes = [.qr]

    let layer = AVCaptureVideoPreviewLayer(session: captureSession)
    layer.videoGravity = .resizeAspectFill
    layer.frame = view.layer.bounds
    view.layer.addSublayer(layer)
    previewLayer = layer

    let cancelButton = UIButton(type: .system)
    cancelButton.setTitle("Hủy", for: .normal)
    cancelButton.setTitleColor(.white, for: .normal)
    cancelButton.backgroundColor = UIColor.black.withAlphaComponent(0.65)
    cancelButton.layer.cornerRadius = 8
    cancelButton.contentEdgeInsets = UIEdgeInsets(top: 10, left: 18, bottom: 10, right: 18)
    cancelButton.translatesAutoresizingMaskIntoConstraints = false
    cancelButton.addTarget(self, action: #selector(handleCancelTapped), for: .touchUpInside)
    view.addSubview(cancelButton)

    NSLayoutConstraint.activate([
      cancelButton.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 16),
      cancelButton.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor, constant: -16),
    ])

    DispatchQueue.global(qos: .userInitiated).async { [weak self] in
      self?.captureSession.startRunning()
    }
  }

  override func viewDidLayoutSubviews() {
    super.viewDidLayoutSubviews()
    previewLayer?.frame = view.layer.bounds
  }

  override func viewWillDisappear(_ animated: Bool) {
    super.viewWillDisappear(animated)
    if captureSession.isRunning {
      captureSession.stopRunning()
    }
  }

  @objc private func handleCancelTapped() {
    completeAndDismiss(code: nil, error: nil)
  }

  func metadataOutput(
    _ output: AVCaptureMetadataOutput,
    didOutput metadataObjects: [AVMetadataObject],
    from connection: AVCaptureConnection
  ) {
    guard !completed,
          let readable = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
          readable.type == .qr,
          let value = readable.stringValue,
          !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
      return
    }
    completeAndDismiss(code: value, error: nil)
  }

  private func completeAndDismiss(code: String?, error: FlutterError?) {
    guard !completed else { return }
    completed = true
    if captureSession.isRunning {
      captureSession.stopRunning()
    }
    let finish = onFinish
    if presentingViewController != nil {
      dismiss(animated: true) {
        finish(code, error)
      }
    } else {
      finish(code, error)
    }
  }
}

final class AegisIosCapabilityHandler {
  private let eventStore = EKEventStore()
  private let contactStore = CNContactStore()
  private let defaults = UserDefaults.standard
  private let deviceIdKey = "vn.aegis.companion.device_id"

  private struct CapSpec {
    let id: String
    let title: String
    let description: String
    let supported: Bool
    let riskTier: String
    let defaultEnabled: Bool
  }

  private let specs: [CapSpec] = [
    CapSpec(
      id: "notifications.read",
      title: "Đọc thông báo đến",
      description: "iOS không cấp quyền đọc thông báo của ứng dụng bên thứ ba.",
      supported: false,
      riskTier: "low",
      defaultEnabled: false
    ),
    CapSpec(
      id: "calendar.read",
      title: "Đọc lịch biểu (EventKit)",
      description: "Xem lịch trình trong ngày trên lịch iOS.",
      supported: true,
      riskTier: "low",
      defaultEnabled: false
    ),
    CapSpec(
      id: "calendar.write",
      title: "Tạo sự kiện lịch (EventKit)",
      description: "Thêm sự kiện mới vào lịch hệ thống iOS.",
      supported: true,
      riskTier: "medium",
      defaultEnabled: false
    ),
    CapSpec(
      id: "contacts.search",
      title: "Tìm kiếm danh bạ (Contacts)",
      description: "Tra cứu liên hệ cục bộ theo từ khóa tên.",
      supported: true,
      riskTier: "low",
      defaultEnabled: false
    ),
    CapSpec(
      id: "alarms.set",
      title: "Nhắc nhở chuông báo & Hẹn giờ",
      description: "Đặt nhắc nhở có chuông (EventKit) và bộ đếm giờ (UNUserNotificationCenter).",
      supported: true,
      riskTier: "low",
      defaultEnabled: true
    ),
    CapSpec(
      id: "apps.launch",
      title: "Mở ứng dụng & Bản đồ",
      description: "Mở ứng dụng qua Universal Links / URL Schemes và chỉ đường Apple/Google Maps.",
      supported: true,
      riskTier: "low",
      defaultEnabled: true
    ),
  ]

  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    switch call.method {
    case "getDeviceProfile":
      result(buildDeviceProfile())
    case "getSupportedCapabilities":
      buildSupportedCapabilities { list in
        result(list)
      }
    case "setCapabilityEnabled":
      guard let args = call.arguments as? [String: Any],
            let capId = args["id"] as? String,
            let enabled = args["enabled"] as? Bool,
            let spec = specs.first(where: { $0.id == capId }) else {
        result(FlutterError(code: "INVALID_ARGS", message: "Tham số năng lực không hợp lệ.", details: nil))
        return
      }
      if spec.supported {
        defaults.set(enabled, forKey: "cap_enabled_\(capId)")
      }
      descriptorMap(for: spec) { desc in
        result(desc)
      }
    case "requestCapabilityPermission":
      guard let args = call.arguments as? [String: Any],
            let capId = args["id"] as? String,
            let spec = specs.first(where: { $0.id == capId }) else {
        result(FlutterError(code: "INVALID_ARGS", message: "Không tìm thấy năng lực yêu cầu.", details: nil))
        return
      }
      requestPermission(for: spec, result: result)
    case "setBackgroundNotificationCollectorEnabled":
      result(false)
    case "executeAction":
      guard let args = call.arguments as? [String: Any],
            let action = args["action"] as? String else {
        result(FlutterError(code: "INVALID_ARGS", message: "Thiếu tên Device Action.", details: nil))
        return
      }
      let actionArgs = (args["arguments"] as? [String: Any]) ?? [:]
      executeAction(action: action, arguments: actionArgs, result: result)
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  private func getOrCreateDeviceId() -> String {
    if let existing = defaults.string(forKey: deviceIdKey), !existing.isEmpty {
      return existing
    }
    let rawUuid = UIDevice.current.identifierForVendor?.uuidString ?? UUID().uuidString
    let clean = "ios-" + rawUuid.replacingOccurrences(of: "-", with: "").prefix(16)
    let idStr = String(clean)
    defaults.set(idStr, forKey: deviceIdKey)
    return idStr
  }

  private func buildDeviceProfile() -> [String: Any] {
    return [
      "deviceId": getOrCreateDeviceId(),
      "deviceName": UIDevice.current.name,
      "platform": "ios",
      "supportsBackgroundNotificationCollector": false,
      "backgroundNotificationCollectorEnabled": false,
    ]
  }

  private func checkPermissionGranted(for capId: String, completion: @escaping (Bool) -> Void) {
    switch capId {
    case "notifications.read":
      completion(false)
    case "calendar.read", "calendar.write":
      let status = EKEventStore.authorizationStatus(for: .event)
      if #available(iOS 17.0, *) {
        if capId == "calendar.write" {
          completion(status == .fullAccess || status == .writeOnly)
        } else {
          completion(status == .fullAccess)
        }
      } else {
        completion(status == .authorized)
      }
    case "contacts.search":
      let status = CNContactStore.authorizationStatus(for: .contacts)
      completion(status == .authorized)
    case "alarms.set":
      UNUserNotificationCenter.current().getNotificationSettings { settings in
        let ok = settings.authorizationStatus == .authorized || settings.authorizationStatus == .provisional
        DispatchQueue.main.async {
          completion(ok)
        }
      }
    case "apps.launch":
      completion(true)
    default:
      completion(false)
    }
  }

  private func descriptorMap(for spec: CapSpec, completion: @escaping ([String: Any]) -> Void) {
    if !spec.supported {
      completion([
        "id": spec.id,
        "title": spec.title,
        "description": spec.description,
        "supportedOnPlatform": false,
        "enabled": false,
        "permissionGranted": false,
        "riskTier": spec.riskTier,
      ])
      return
    }
    let stored = defaults.object(forKey: "cap_enabled_\(spec.id)") as? Bool
    let enabled = stored ?? spec.defaultEnabled
    checkPermissionGranted(for: spec.id) { granted in
      completion([
        "id": spec.id,
        "title": spec.title,
        "description": spec.description,
        "supportedOnPlatform": true,
        "enabled": enabled,
        "permissionGranted": granted,
        "riskTier": spec.riskTier,
      ])
    }
  }

  private func buildSupportedCapabilities(completion: @escaping ([[String: Any]]) -> Void) {
    let group = DispatchGroup()
    var ordered = Array(repeating: [String: Any](), count: specs.count)
    for (idx, spec) in specs.enumerated() {
      group.enter()
      descriptorMap(for: spec) { map in
        ordered[idx] = map
        group.leave()
      }
    }
    group.notify(queue: .main) {
      completion(ordered)
    }
  }

  private func requestPermission(for spec: CapSpec, result: @escaping FlutterResult) {
    if !spec.supported {
      descriptorMap(for: spec) { result($0) }
      return
    }
    switch spec.id {
    case "calendar.read", "calendar.write":
      if #available(iOS 17.0, *) {
        eventStore.requestFullAccessToEvents { [weak self] _, _ in
          DispatchQueue.main.async {
            self?.descriptorMap(for: spec) { result($0) }
          }
        }
      } else {
        eventStore.requestAccess(to: .event) { [weak self] _, _ in
          DispatchQueue.main.async {
            self?.descriptorMap(for: spec) { result($0) }
          }
        }
      }
    case "contacts.search":
      contactStore.requestAccess(for: .contacts) { [weak self] _, _ in
        DispatchQueue.main.async {
          self?.descriptorMap(for: spec) { result($0) }
        }
      }
    case "alarms.set":
      UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { [weak self] _, _ in
        if #available(iOS 17.0, *) {
          self?.eventStore.requestFullAccessToReminders { _, _ in
            DispatchQueue.main.async {
              self?.descriptorMap(for: spec) { result($0) }
            }
          }
        } else {
          self?.eventStore.requestAccess(to: .reminder) { _, _ in
            DispatchQueue.main.async {
              self?.descriptorMap(for: spec) { result($0) }
            }
          }
        }
      }
    default:
      descriptorMap(for: spec) { result($0) }
    }
  }

  private func parseIsoDate(_ raw: String?, fallback: Date) -> Date {
    guard let clean = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !clean.isEmpty else {
      return fallback
    }
    let iso = ISO8601DateFormatter()
    if let parsed = iso.date(from: clean) {
      return parsed
    }
    let ymd = DateFormatter()
    ymd.locale = Locale(identifier: "en_US_POSIX")
    ymd.dateFormat = "yyyy-MM-dd"
    return ymd.date(from: clean) ?? fallback
  }

  private func ensureReminderAuthorization(completion: @escaping (Bool) -> Void) {
    let status = EKEventStore.authorizationStatus(for: .reminder)
    if #available(iOS 17.0, *) {
      if status == .fullAccess {
        completion(true)
        return
      }
      if status == .notDetermined {
        eventStore.requestFullAccessToReminders { granted, _ in
          DispatchQueue.main.async {
            completion(granted)
          }
        }
        return
      }
      completion(false)
    } else {
      if status == .authorized {
        completion(true)
        return
      }
      if status == .notDetermined {
        eventStore.requestAccess(to: .reminder) { granted, _ in
          DispatchQueue.main.async {
            completion(granted)
          }
        }
        return
      }
      completion(false)
    }
  }

  private func executeAction(
    action: String,
    arguments: [String: Any],
    result: @escaping FlutterResult
  ) {
    let iso = ISO8601DateFormatter()
    switch action {
    case "calendar.read":
      let now = Date()
      let start = parseIsoDate(arguments["date_from"] as? String, fallback: now)
      let end = parseIsoDate(arguments["date_to"] as? String, fallback: start.addingTimeInterval(7 * 86400))
      let limit = min(max((arguments["limit"] as? Int) ?? 10, 1), 50)
      let predicate = eventStore.predicateForEvents(withStart: start, end: max(end, start.addingTimeInterval(60)), calendars: nil)
      let matched = eventStore.events(matching: predicate).prefix(limit).map { evt -> [String: Any] in
        [
          "event_id": evt.eventIdentifier ?? "",
          "title": evt.title ?? "",
          "start_time": iso.string(from: evt.startDate),
          "end_time": iso.string(from: evt.endDate),
          "location": evt.location ?? "",
          "notes": evt.notes ?? "",
        ]
      }
      result(["events": matched, "count": matched.count])

    case "calendar.write":
      let title = ((arguments["title"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
      guard !title.isEmpty else {
        result(FlutterError(code: "INVALID_ARGS", message: "Tiêu đề sự kiện lịch không được để trống.", details: nil))
        return
      }
      guard let calendar = eventStore.defaultCalendarForNewEvents else {
        result(FlutterError(code: "NO_CALENDAR", message: "Không tìm thấy lịch mặc định trên iOS.", details: nil))
        return
      }
      let start = parseIsoDate(arguments["start_time"] as? String, fallback: Date().addingTimeInterval(3600))
      let end = parseIsoDate(arguments["end_time"] as? String, fallback: start.addingTimeInterval(3600))
      let event = EKEvent(eventStore: eventStore)
      event.calendar = calendar
      event.title = title
      event.startDate = start
      event.endDate = max(end, start.addingTimeInterval(60))
      event.location = (arguments["location"] as? String) ?? ""
      event.notes = (arguments["notes"] as? String) ?? ""
      do {
        try eventStore.save(event, span: .thisEvent)
        result([
          "created": true,
          "event_id": event.eventIdentifier ?? "",
          "title": title,
          "start_time": iso.string(from: event.startDate),
          "end_time": iso.string(from: event.endDate),
          "location": event.location ?? "",
        ])
      } catch {
        result(FlutterError(code: "CALENDAR_WRITE_FAILED", message: error.localizedDescription, details: nil))
      }

    case "contacts.search":
      let query = ((arguments["query"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
      guard !query.isEmpty else {
        result(FlutterError(code: "INVALID_ARGS", message: "Từ khóa tìm kiếm danh bạ không được để trống.", details: nil))
        return
      }
      let limit = min(max((arguments["limit"] as? Int) ?? 5, 1), 20)
      let keys: [CNKeyDescriptor] = [
        CNContactFormatter.descriptorForRequiredKeys(for: .fullName),
        CNContactPhoneNumbersKey as CNKeyDescriptor,
        CNContactEmailAddressesKey as CNKeyDescriptor,
      ]
      do {
        let predicate = CNContact.predicateForContacts(matchingName: query)
        let found = try contactStore.unifiedContacts(matching: predicate, keysToFetch: keys)
        let mapped = found.prefix(limit).map { c -> [String: Any] in
          let fullName = CNContactFormatter.string(from: c, style: .fullName) ?? query
          let phones = c.phoneNumbers.map { $0.value.stringValue }
          let emails = c.emailAddresses.map { String($0.value) }
          return [
            "display_name": fullName,
            "phones": phones,
            "emails": emails,
          ]
        }
        result(["contacts": mapped, "count": mapped.count])
      } catch {
        result(FlutterError(code: "CONTACTS_FAILED", message: error.localizedDescription, details: nil))
      }

    case "alarms.set":
      let kind = ((arguments["kind"] as? String) ?? "alarm").lowercased()
      let label = ((arguments["label"] as? String) ?? "Aegis").trimmingCharacters(in: .whitespacesAndNewlines)
      if kind == "timer" {
        let duration = TimeInterval(min(max((arguments["duration_seconds"] as? Int) ?? 60, 1), 86400))
        let content = UNMutableNotificationContent()
        content.title = "Hẹn giờ Aegis"
        content.body = label.isEmpty ? "Đã hết thời gian hẹn giờ." : label
        content.sound = .default
        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: duration, repeats: false)
        let req = UNNotificationRequest(identifier: "aegis_timer_\(UUID().uuidString.prefix(8))", content: content, trigger: trigger)
        UNUserNotificationCenter.current().add(req) { err in
          DispatchQueue.main.async {
            if let err = err {
              result(FlutterError(code: "TIMER_FAILED", message: err.localizedDescription, details: nil))
            } else {
              result([
                "scheduled": true,
                "kind": "timer",
                "duration_seconds": Int(duration),
                "label": label,
              ])
            }
          }
        }
        return
      }

      guard let hour = arguments["hour"] as? Int else {
        result(FlutterError(code: "INVALID_ARGS", message: "Cần cung cấp giờ (0-23) cho nhắc nhở chuông báo.", details: nil))
        return
      }
      let minute = (arguments["minute"] as? Int) ?? 0
      var comps = Calendar.current.dateComponents([.year, .month, .day], from: Date())
      comps.hour = min(max(hour, 0), 23)
      comps.minute = min(max(minute, 0), 59)
      comps.second = 0
      var targetDate = Calendar.current.date(from: comps) ?? Date().addingTimeInterval(60)
      if targetDate <= Date() {
        targetDate = Calendar.current.date(byAdding: .day, value: 1, to: targetDate) ?? targetDate
      }

      ensureReminderAuthorization { [weak self] reminderGranted in
        guard let self = self else { return }
        if !reminderGranted {
          result(FlutterError(
            code: "REMINDER_PERMISSION_DENIED",
            message: "Chưa cấp quyền Nhắc nhở (EventKit) cho Aegis trên iOS.",
            details: nil
          ))
          return
        }
        guard let reminderCalendar = self.eventStore.defaultCalendarForNewReminders() else {
          result(FlutterError(
            code: "NO_REMINDER_LIST",
            message: "Không tìm thấy danh sách Nhắc nhở mặc định trên iOS.",
            details: nil
          ))
          return
        }
        let reminder = EKReminder(eventStore: self.eventStore)
        reminder.calendar = reminderCalendar
        reminder.title = label.isEmpty ? "Báo thức Aegis" : label
        reminder.dueDateComponents = Calendar.current.dateComponents(
          [.year, .month, .day, .hour, .minute],
          from: targetDate
        )
        reminder.addAlarm(EKAlarm(absoluteDate: targetDate))
        do {
          try self.eventStore.save(reminder, commit: true)
        } catch {
          result(FlutterError(
            code: "ALARM_SAVE_FAILED",
            message: error.localizedDescription,
            details: nil
          ))
          return
        }

        var triggerComps = DateComponents()
        triggerComps.hour = comps.hour
        triggerComps.minute = comps.minute
        let content = UNMutableNotificationContent()
        content.title = "Báo thức Aegis"
        content.body = label.isEmpty ? "Đến giờ đã đặt." : label
        content.sound = .default
        let trigger = UNCalendarNotificationTrigger(dateMatching: triggerComps, repeats: false)
        let req = UNNotificationRequest(
          identifier: "aegis_alarm_\(UUID().uuidString.prefix(8))",
          content: content,
          trigger: trigger
        )
        UNUserNotificationCenter.current().add(req) { err in
          DispatchQueue.main.async {
            if let err = err {
              result(FlutterError(
                code: "ALARM_NOTIFICATION_FAILED",
                message: err.localizedDescription,
                details: nil
              ))
            } else {
              result([
                "scheduled": true,
                "kind": "alarm",
                "hour": comps.hour ?? hour,
                "minute": comps.minute ?? minute,
                "label": label,
              ])
            }
          }
        }
      }

    case "apps.launch":
      let targetType = ((arguments["target_type"] as? String) ?? "app").lowercased()
      let destination = ((arguments["destination"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
      var candidateUrl: URL?
      if targetType == "map", !destination.isEmpty,
         let encoded = destination.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed),
         let gmaps = URL(string: "comgooglemaps://?daddr=\(encoded)"),
         UIApplication.shared.canOpenURL(gmaps) {
        candidateUrl = gmaps
      } else if let resolved = arguments["resolved_ios_url"] as? String,
                let url = URL(string: resolved) {
        candidateUrl = url
      }
      guard let openUrl = candidateUrl else {
        result(FlutterError(code: "INVALID_URL", message: "Không thể phân giải liên kết mở ứng dụng trên iOS.", details: nil))
        return
      }
      UIApplication.shared.open(openUrl, options: [:]) { ok in
        if ok {
          result([
            "launched": true,
            "target_type": targetType,
            "resolved_target": openUrl.absoluteString,
          ])
        } else {
          result(FlutterError(code: "LAUNCH_FAILED", message: "iOS từ chối mở liên kết \(openUrl.absoluteString).", details: nil))
        }
      }

    default:
      result(FlutterError(code: "UNSUPPORTED_ACTION", message: "iOS không hỗ trợ Device Action '\(action)'.", details: nil))
    }
  }
}

final class AegisIosNearbyScannerStub: NSObject, FlutterStreamHandler {
  private var eventSink: FlutterEventSink?

  func onListen(withArguments arguments: Any?, eventSink events: @escaping FlutterEventSink) -> FlutterError? {
    self.eventSink = events
    return nil
  }

  func onCancel(withArguments arguments: Any?) -> FlutterError? {
    self.eventSink = nil
    return nil
  }

  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    switch call.method {
    case "startScan":
      let args = call.arguments as? [String: Any]
      let durationMs = (args?["durationMs"] as? Int) ?? 9000
      let message = "Quét Wi-Fi/Bluetooth lân cận hiện chỉ hỗ trợ trên Android."
      eventSink?([
        "is_scanning": false,
        "is_done": true,
        "elapsed_ms": 0,
        "duration_ms": durationMs,
        "radio_status": [
          "wifi_state": "unavailable",
          "bluetooth_state": "unavailable",
          "wifi_message": message,
          "bluetooth_message": message,
        ],
        "devices": [],
        "error_message": message,
      ])
      result(nil)
    case "stopScan":
      result(nil)
    default:
      result(FlutterMethodNotImplemented)
    }
  }
}

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  static var sharedDeepLinkHandler: AegisDeepLinkCoordinator? = AegisDeepLinkCoordinator.shared
  private let vaultService = "vn.aegis.companion.vault"
  private let vaultAccount = "paired_credentials"
  private let synthesizer = AVSpeechSynthesizer()
  private let capabilityHandler = AegisIosCapabilityHandler()
  private let nearbyScannerStub = AegisIosNearbyScannerStub()
  private var audioEngine: AVAudioEngine?
  private var recognitionRequest: SFSpeechAudioBufferRecognitionRequest?
  private var recognitionTask: SFSpeechRecognitionTask?
  private var voiceChannel: FlutterMethodChannel?

  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    if let url = launchOptions?[.url] as? URL {
      AegisDeepLinkCoordinator.shared.initialLink = url.absoluteString
    }
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    let messenger = engineBridge.applicationRegistrar.messenger()
    registerPlatformChannels(messenger: messenger)
  }

  private func registerPlatformChannels(messenger: FlutterBinaryMessenger) {
    // 1. iOS Keychain Vault (vn.aegis.companion/vault)
    let vaultChannel = FlutterMethodChannel(
      name: "vn.aegis.companion/vault",
      binaryMessenger: messenger
    )
    vaultChannel.setMethodCallHandler { [weak self] call, result in
      guard let self = self else { return }
      switch call.method {
      case "readCredentials":
        result(self.readKeychainCredentials())
      case "writeCredentials":
        guard let dict = call.arguments as? [String: String],
              let jsonData = try? JSONSerialization.data(withJSONObject: dict) else {
          result(FlutterError(code: "INVALID_ARGS", message: "Expected credentials map", details: nil))
          return
        }
        self.writeKeychainCredentials(jsonData)
        result(nil)
      case "clearCredentials":
        self.clearKeychainCredentials()
        result(nil)
      default:
        result(FlutterMethodNotImplemented)
      }
    }

    let preferencesChannel = FlutterMethodChannel(
      name: "vn.aegis.companion/preferences",
      binaryMessenger: messenger
    )
    preferencesChannel.setMethodCallHandler { call, result in
      let key = "vn.aegis.companion.favorite_device_ids"
      switch call.method {
      case "readFavoriteDeviceIds":
        result(UserDefaults.standard.stringArray(forKey: key) ?? [])
      case "writeFavoriteDeviceIds":
        let ids = (call.arguments as? [String]) ?? []
        UserDefaults.standard.set(ids, forKey: key)
        result(nil)
      default:
        result(FlutterMethodNotImplemented)
      }
    }

    // 2. Native iOS Speech & AVSpeechSynthesizer (vn.aegis.companion/voice)
    let vChannel = FlutterMethodChannel(
      name: "vn.aegis.companion/voice",
      binaryMessenger: messenger
    )
    self.voiceChannel = vChannel
    vChannel.setMethodCallHandler { [weak self] call, result in
      guard let self = self else { return }
      switch call.method {
      case "checkMicrophonePermission":
        let micGranted = AVAudioSession.sharedInstance().recordPermission == .granted
        let speechGranted = SFSpeechRecognizer.authorizationStatus() == .authorized
        result((micGranted && speechGranted) ? "granted" : "denied")
      case "requestMicrophonePermission":
        AVAudioSession.sharedInstance().requestRecordPermission { micOk in
          SFSpeechRecognizer.requestAuthorization { status in
            DispatchQueue.main.async {
              result((micOk && status == .authorized) ? "granted" : "denied")
            }
          }
        }
      case "startListening":
        let args = call.arguments as? [String: Any]
        let localeId = (args?["localeId"] as? String) ?? "vi-VN"
        self.startSpeechRecognition(localeId: localeId)
        result(nil)
      case "stopListening":
        self.stopSpeechRecognition()
        result(nil)
      case "speak":
        let args = call.arguments as? [String: Any]
        let text = (args?["text"] as? String) ?? ""
        let localeId = (args?["localeId"] as? String) ?? "vi-VN"
        if !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
          let utterance = AVSpeechUtterance(string: text)
          utterance.voice = AVSpeechSynthesisVoice(language: localeId)
          self.synthesizer.speak(utterance)
        }
        result(nil)
      case "stopSpeaking":
        self.synthesizer.stopSpeaking(at: .immediate)
        result(nil)
      default:
        result(FlutterMethodNotImplemented)
      }
    }

    // 3. Unified Deep-Link Channel (vn.aegis.companion/deeplink) for App Intents / Action Button / URL scheme
    let deepLinkChannel = FlutterMethodChannel(
      name: "vn.aegis.companion/deeplink",
      binaryMessenger: messenger
    )
    AegisDeepLinkCoordinator.shared.channel = deepLinkChannel
    deepLinkChannel.setMethodCallHandler { call, result in
      if call.method == "getInitialLink" {
        let link = AegisDeepLinkCoordinator.shared.initialLink
        AegisDeepLinkCoordinator.shared.initialLink = nil
        result(link)
      } else {
        result(FlutterMethodNotImplemented)
      }
    }

    // 4. Camera QR & Biometric channels (vn.aegis.companion/qr & vn.aegis.companion/biometric)
    let qrChannel = FlutterMethodChannel(name: "vn.aegis.companion/qr", binaryMessenger: messenger)
    qrChannel.setMethodCallHandler { [weak self] call, result in
      if call.method == "scanQrCode" {
        self?.presentNativeQrScanner(result: result)
      } else {
        result(FlutterMethodNotImplemented)
      }
    }

    let biometricChannel = FlutterMethodChannel(
      name: "vn.aegis.companion/biometric",
      binaryMessenger: messenger
    )
    biometricChannel.setMethodCallHandler { call, result in
      switch call.method {
      case "isAvailable":
        let context = LAContext()
        var authError: NSError?
        let available = context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &authError)
        result(available)
      case "authenticate":
        let args = call.arguments as? [String: Any]
        let rawReason = (args?["reason"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let reason = (rawReason?.isEmpty == false ? rawReason : nil)
          ?? "Xác thực chủ máy để phê duyệt hành động mức rủi ro cao trên Aegis."
        let context = LAContext()
        var authError: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &authError) else {
          result(false)
          return
        }
        context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { success, _ in
          DispatchQueue.main.async {
            result(success)
          }
        }
      default:
        result(FlutterMethodNotImplemented)
      }
    }

    // 5. Symmetric iOS Device Capabilities Channel (vn.aegis.companion/capabilities)
    let capabilitiesChannel = FlutterMethodChannel(
      name: "vn.aegis.companion/capabilities",
      binaryMessenger: messenger
    )
    capabilitiesChannel.setMethodCallHandler { [weak self] call, result in
      self?.capabilityHandler.handle(call, result: result)
    }

    // 6. Nearby Scanner Stub (vn.aegis.companion/nearby_scanner)
    // shortcut: iOS stub returns unavailable radio status until CoreBluetooth/NWBrowser implementation is added for iOS
    let nearbyChannel = FlutterMethodChannel(
      name: "vn.aegis.companion/nearby_scanner",
      binaryMessenger: messenger
    )
    nearbyChannel.setMethodCallHandler { [weak self] call, result in
      self?.nearbyScannerStub.handle(call, result: result)
    }
    let nearbyEventsChannel = FlutterEventChannel(
      name: "vn.aegis.companion/nearby_scanner_events",
      binaryMessenger: messenger
    )
    nearbyEventsChannel.setStreamHandler(nearbyScannerStub)

    // 7. On-Demand Coarse Location Stub (vn.aegis.companion/location)
    // shortcut: iOS stub returns unavailable until CoreLocation implementation is added for iOS
    let locationChannel = FlutterMethodChannel(
      name: "vn.aegis.companion/location",
      binaryMessenger: messenger
    )
    locationChannel.setMethodCallHandler { call, result in
      if call.method == "getCurrentLocation" {
        result(["status": "unavailable"])
      } else {
        result(FlutterMethodNotImplemented)
      }
    }
  }

  private func activePresenterViewController() -> UIViewController? {
    let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
    let activeWindow = scenes
      .flatMap { $0.windows }
      .first { $0.isKeyWindow } ?? scenes.flatMap { $0.windows }.first
    var top = activeWindow?.rootViewController
    while let presented = top?.presentedViewController {
      top = presented
    }
    return top
  }

  private func presentNativeQrScanner(result: @escaping FlutterResult) {
    let presentBlock = { [weak self] in
      guard let presenter = self?.activePresenterViewController() else {
        result(FlutterError(
          code: "CAMERA_SCANNER_UNAVAILABLE",
          message: "Không thể mở giao diện quét Mã QR — vui lòng dán gói Mã QR hoặc nhập tay dự phòng.",
          details: nil
        ))
        return
      }
      let scannerVC = AegisQrScannerViewController { scanned, err in
        if let err = err {
          result(err)
        } else {
          result(scanned)
        }
      }
      presenter.present(scannerVC, animated: true)
    }

    switch AVCaptureDevice.authorizationStatus(for: .video) {
    case .authorized:
      DispatchQueue.main.async(execute: presentBlock)
    case .notDetermined:
      AVCaptureDevice.requestAccess(for: .video) { granted in
        DispatchQueue.main.async {
          if granted {
            presentBlock()
          } else {
            // shortcut: no inline Settings redirect when camera access is declined, add UIApplication.openSettingsURLString deep-link prompt if users frequently deny camera access
            result(FlutterError(
              code: "CAMERA_SCANNER_UNAVAILABLE",
              message: "Chưa cấp quyền camera — vui lòng dán gói Mã QR hoặc nhập tay dự phòng.",
              details: nil
            ))
          }
        }
      }
    default:
      // shortcut: no inline Settings redirect when camera permission is denied or MDM-restricted, add UIApplication.openSettingsURLString prompt if needed
      result(FlutterError(
        code: "CAMERA_SCANNER_UNAVAILABLE",
        message: "Quyền camera đang tắt — vui lòng bật quyền camera hoặc nhập tay dự phòng.",
        details: nil
      ))
    }
  }

  private func writeKeychainCredentials(_ data: Data) {
    clearKeychainCredentials()
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: vaultService,
      kSecAttrAccount as String: vaultAccount,
      kSecValueData as String: data,
      kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
    ]
    SecItemAdd(query as CFDictionary, nil)
  }

  private func readKeychainCredentials() -> String? {
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: vaultService,
      kSecAttrAccount as String: vaultAccount,
      kSecReturnData as String: true,
      kSecMatchLimit as String: kSecMatchLimitOne,
    ]
    var item: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &item)
    guard status == errSecSuccess, let data = item as? Data else {
      return nil
    }
    return String(data: data, encoding: .utf8)
  }

  private func clearKeychainCredentials() {
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: vaultService,
      kSecAttrAccount as String: vaultAccount,
    ]
    SecItemDelete(query as CFDictionary)
  }

  private func startSpeechRecognition(localeId: String) {
    stopSpeechRecognition()
    guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: localeId)),
          recognizer.isAvailable else {
      voiceChannel?.invokeMethod("onError", arguments: "Nhận diện giọng nói không khả dụng.")
      return
    }
    let engine = AVAudioEngine()
    let request = SFSpeechAudioBufferRecognitionRequest()
    request.shouldReportPartialResults = true
    audioEngine = engine
    recognitionRequest = request

    let inputNode = engine.inputNode
    let recordingFormat = inputNode.outputFormat(forBus: 0)
    inputNode.installTap(onBus: 0, bufferSize: 1024, format: recordingFormat) { buffer, _ in
      request.append(buffer)
    }
    engine.prepare()
    try? engine.start()

    recognitionTask = recognizer.recognitionTask(with: request) { [weak self] res, err in
      if let res = res {
        self?.voiceChannel?.invokeMethod("onTranscript", arguments: [
          "text": res.bestTranscription.formattedString,
          "isFinal": res.isFinal,
        ])
      } else if let err = err {
        self?.voiceChannel?.invokeMethod("onError", arguments: err.localizedDescription)
      }
    }
  }

  private func stopSpeechRecognition() {
    audioEngine?.stop()
    audioEngine?.inputNode.removeTap(onBus: 0)
    recognitionRequest?.endAudio()
    recognitionTask?.cancel()
    audioEngine = nil
    recognitionRequest = nil
    recognitionTask = nil
  }
}
