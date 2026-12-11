import Foundation
import Sparkle

/// One updater for the app menu, scheduled checks and the Settings pane.
@MainActor
final class AppUpdates: NSObject, SPUUpdaterDelegate {
    private let defaults = UserDefaults.standard
    private let version: String
    private let beta: Bool
    var recording: () -> Bool = { false }
    var onChange: () -> Void = {}
    lazy var controller = SPUStandardUpdaterController(
        startingUpdater: false, updaterDelegate: self, userDriverDelegate: nil
    )
    private var updater: SPUUpdater { controller.updater }
    private var status = "idle"
    private var availableVersion = ""
    private var emptyFeed = false

    init(version: String, beta: Bool) {
        self.version = version
        self.beta = beta
        super.init()
        defaults.register(defaults: ["showReleaseNotes": true])
    }

    func shouldShowHighlights(configured: Bool) -> Bool {
        let previous = defaults.string(forKey: "lastOpenedVersion")
        defaults.set(version, forKey: "lastOpenedVersion")
        return configured && previous != version && defaults.bool(forKey: "showReleaseNotes")
    }

    var snapshot: [String: Any] {
        var result: [String: Any] = [
            "version": version, "channel": beta ? "beta" : "stable",
            "automatic": updater.automaticallyChecksForUpdates,
            "highlights": defaults.bool(forKey: "showReleaseNotes"),
            "status": status, "availableVersion": availableVersion, "recording": recording(),
            "busy": updater.sessionInProgress
        ]
        if let date = updater.lastUpdateCheckDate {
            result["lastCheck"] = date.timeIntervalSince1970 * 1000
        }
        return result
    }

    func setAutomatic(_ enabled: Bool) {
        updater.automaticallyChecksForUpdates = enabled
    }

    func setHighlights(_ enabled: Bool) {
        defaults.set(enabled, forKey: "showReleaseNotes")
    }

    func check(install: Bool) {
        guard !recording(), !updater.sessionInProgress else { return }
        if install && status == "available" {
            // Let Sparkle show its signed update and ask before installing.
            controller.checkForUpdates(nil)
        } else {
            updater.checkForUpdateInformation()
        }
    }

    private func allowCheck() throws {
        if recording() {
            throw NSError(domain: NSCocoaErrorDomain, code: NSUserCancelledError)
        }
    }

    func updater(_ updater: SPUUpdater, mayPerform updateCheck: SPUUpdateCheck) throws {
        try allowCheck()
        emptyFeed = false
        status = "checking"
        availableVersion = ""
        onChange()
    }

    func updater(_ updater: SPUUpdater, didFinishLoading appcast: SUAppcast) {
        emptyFeed = appcast.items.isEmpty
    }

    func updater(_ updater: SPUUpdater, didFindValidUpdate item: SUAppcastItem) {
        status = "available"
        availableVersion = beta ? item.versionString.replacingOccurrences(
            of: #"b([0-9]+)$"#, with: "-beta.$1", options: .regularExpression
        ) : item.displayVersionString
        onChange()
    }

    func updater(_ updater: SPUUpdater, shouldProceedWithUpdate item: SUAppcastItem,
                 updateCheck: SPUUpdateCheck) throws {
        try allowCheck()
    }

    func updaterDidNotFindUpdate(_ updater: SPUUpdater, error: Error) {
        let reason = (error as NSError).userInfo[SPUNoUpdateFoundReasonKey] as? NSNumber
        switch reason.flatMap({ SPUNoUpdateFoundReason(rawValue: $0.int32Value) }) {
        case .onLatestVersion, .onNewerThanLatestVersion:
            status = emptyFeed ? "empty" : "current"
        case .systemIsTooOld, .systemIsTooNew, .hardwareDoesNotSupportARM64:
            status = "incompatible"
        default:
            status = "unavailable"
        }
    }

    func updater(_ updater: SPUUpdater, didFinishUpdateCycleFor updateCheck: SPUUpdateCheck, error: Error?) {
        if status == "checking" { status = "unavailable" }
        onChange()
    }
}
