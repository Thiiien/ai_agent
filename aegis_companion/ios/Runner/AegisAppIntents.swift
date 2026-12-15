import Foundation

#if canImport(AppIntents)
import AppIntents

@available(iOS 16.0, *)
struct OpenAegisVoiceAssistIntent: AppIntent {
  static var title: LocalizedStringResource = "Gọi nhanh Aegis bằng giọng nói"
  static var description = IntentDescription(
    "Mở thẳng khung lắng nghe giọng nói của Trợ lý Cá nhân Aegis (aegis://assist?mode=voice)."
  )
  static var openAppWhenRun: Bool = true

  @MainActor
  func perform() async throws -> some IntentResult {
    if let url = URL(string: "aegis://assist?mode=voice") {
      AegisDeepLinkCoordinator.shared.dispatch(url)
    }
    return .result()
  }
}

@available(iOS 16.0, *)
struct AegisAppShortcutsProvider: AppShortcutsProvider {
  static var appShortcuts: [AppShortcut] {
    AppShortcut(
      intent: OpenAegisVoiceAssistIntent(),
      phrases: [
        "Hỏi \(.applicationName)",
        "Mở giọng nói \(.applicationName)",
        "Ask \(.applicationName)"
      ],
      shortTitle: "Aegis Voice",
      systemImageName: "waveform.circle.fill"
    )
  }
}
#endif
