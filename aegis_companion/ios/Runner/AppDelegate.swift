import AVFoundation
import Flutter
import Security
import Speech
import UIKit

final class AegisDeepLinkCoordinator {
  static let shared = AegisDeepLinkCoordinator()
  var initialLink: String?
  var channel: FlutterMethodChannel?

  func dispatch(_ url: URL) {
    let raw = url.absoluteString
    if let activeChannel = channel {
      activeChannel.invokeMethod("onDeepLink", arguments: raw)
    } else {
      initialLink = raw
    }
  }
}

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  private let vaultService = "vn.aegis.companion.vault"
  private let vaultAccount = "paired_credentials"
  private let synthesizer = AVSpeechSynthesizer()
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

    // 4. Camera QR, Biometric & Capabilities channels (extended in Tickets 05 & 06)
    let qrChannel = FlutterMethodChannel(name: "vn.aegis.companion/qr", binaryMessenger: messenger)
    qrChannel.setMethodCallHandler { call, result in
      if call.method == "scanQrCode" {
        result(FlutterError(
          code: "CAMERA_SCANNER_UNAVAILABLE",
          message: "Vui lòng dán gói Mã QR hoặc nhập tay dự phòng.",
          details: nil
        ))
      } else {
        result(FlutterMethodNotImplemented)
      }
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
