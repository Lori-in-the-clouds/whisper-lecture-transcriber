import AppKit
import CoreServices
import AVFoundation
import FluidAudio
import Sparkle
import WebKit

@main
@MainActor
final class Transcribo: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate,
    WKScriptMessageHandlerWithReply, WKDownloadDelegate {

    private let sessionToken = UUID().uuidString + UUID().uuidString
    private let backend = Process()
    private let backendInput = Pipe()
    private let backendOutput = Pipe()
    private let fileManager = FileManager.default
    private var window: NSWindow!
    private var webView: WKWebView!
    private var serverURL: URL?
    private var startupOutput = Data()
    private var startupLabel: NSTextField!
    private var sessionDirectory: URL?
    private var nemotronWorker: Task<Void, Never>?
    private var recorder: RecordingController?
    private var downloads: [ObjectIdentifier: (temporary: URL, destination: URL)] = [:]
    private lazy var updates: AppUpdates = {
        let updates = AppUpdates(version: version, beta: Self.isBeta)
        updates.recording = { [weak self] in self?.recorder?.isActive == true }
        updates.onChange = { [weak self] in self?.publishUpdates() }
        return updates
    }()
    private var quitting = false
    private var interfaceLanguage = "en"
    private lazy var italianStrings: [String: String] = {
        guard let url = Bundle.main.url(forResource: "i18n.it", withExtension: "json"),
              let data = try? Data(contentsOf: url) else { return [:] }
        return (try? JSONDecoder().decode([String: String].self, from: data)) ?? [:]
    }()

    private func tr(_ message: String, _ values: [String: String] = [:]) -> String {
        var result = interfaceLanguage == "it" ? italianStrings[message] ?? message : message
        for (name, value) in values { result = result.replacingOccurrences(of: "{\(name)}", with: value) }
        return result
    }

    private static let isBeta = Bundle.main.object(forInfoDictionaryKey: "TranscriboChannel") as? String == "beta"
    private static var appName: String { isBeta ? "Transcribo Beta" : "Transcribo" }
    private static var canDiarize: Bool {
        ProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 15
    }

    private static func appSupportDirectory(named name: String? = nil) throws -> URL {
        try FileManager.default.url(
            for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true
        ).appendingPathComponent(name ?? appName, isDirectory: true)
    }

    private var version: String {
        Bundle.main.object(forInfoDictionaryKey: "TranscriboVersion") as? String
            ?? Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.0.0"
    }

    static func main() {
        if let command = CommandLine.arguments.dropFirst().first,
           ["--diarize-recording", "--diarize-import"].contains(command) {
            let audioPath = CommandLine.arguments.count == 3 ? CommandLine.arguments[2] : nil
            DiarizationCommand.run(audioPath: audioPath, available: canDiarize, streaming: command == "--diarize-import")
        }
        if CommandLine.arguments.dropFirst().first == "--trash-history-entry" {
            do {
                try trashHistoryEntry()
                exit(EXIT_SUCCESS)
            } catch {
                NSLog("Could not move history entry to Trash: %@", error.localizedDescription)
                exit(EXIT_FAILURE)
            }
        }
        let application = NSApplication.shared
        let delegate = Transcribo()
        application.delegate = delegate
        application.setActivationPolicy(.regular)
        application.run()
    }

    private static func trashHistoryEntry() throws {
        guard CommandLine.arguments.count == 3,
              let id = CommandLine.arguments.last,
              id.range(of: "^[a-f0-9]{32}$", options: .regularExpression) != nil else {
            throw CocoaError(.fileWriteInvalidFileName)
        }
        let library = try appSupportDirectory().appendingPathComponent("lectures", isDirectory: true)
        let entry = library.appendingPathComponent(id, isDirectory: true)
        let properties = try entry.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
        guard properties.isDirectory == true, properties.isSymbolicLink != true,
              entry.resolvingSymlinksInPath().deletingLastPathComponent() == library.resolvingSymlinksInPath(),
              ["capture.json", "document.json"].contains(where: {
                  FileManager.default.fileExists(atPath: entry.appendingPathComponent($0).path)
              }) else {
            throw CocoaError(.fileWriteInvalidFileName)
        }
        try FileManager.default.trashItem(at: entry, resultingItemURL: nil)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        if let support = try? Self.appSupportDirectory(),
           let data = try? Data(contentsOf: support.appendingPathComponent("settings.json")),
           let settings = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           settings["interface_language"] as? String == "it" {
            interfaceLanguage = "it"
        }
        buildMenu()
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "transcribo")
        webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1130, height: 760),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered, defer: false
        )
        window.title = Self.appName
        window.minSize = NSSize(width: 660, height: 530)
        window.isReleasedWhenClosed = false
        startupLabel = NSTextField(wrappingLabelWithString: tr("Starting Transcribo…"))
        startupLabel.alignment = .center
        startupLabel.translatesAutoresizingMaskIntoConstraints = false
        let loadingView = NSView()
        loadingView.addSubview(startupLabel)
        NSLayoutConstraint.activate([
            startupLabel.centerXAnchor.constraint(equalTo: loadingView.centerXAnchor),
            startupLabel.centerYAnchor.constraint(equalTo: loadingView.centerYAnchor),
            startupLabel.widthAnchor.constraint(lessThanOrEqualToConstant: 480),
        ])
        window.contentView = loadingView
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if Bundle.main.bundleURL.pathExtension == "app" {
            updates.controller.startUpdater()
        }
        do {
            try startBackend()
        } catch {
            NSLog("Transcribo startup failed: %@", error.localizedDescription)
            showStartupError(tr("The transcription service could not start."))
        }
    }

    private func startBackend() throws {
        let helpers = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers")
        let support = try Self.appSupportDirectory()
        let previousSupport = Self.isBeta ? try Self.appSupportDirectory(named: "Transcribo") : nil
        try fileManager.createDirectory(at: support, withIntermediateDirectories: true)
        recorder = try RecordingController(support: support, previousSupport: previousSupport, liveSpeakersAvailable: Self.canDiarize, titleForRecording: { [weak self] date in
            let style = Date.FormatStyle(date: .abbreviated, time: .shortened)
                .locale(Locale(identifier: self?.interfaceLanguage ?? "en"))
            let title = self?.tr("Lecture {date}", ["date": date.formatted(style)]) ?? date.formatted(style)
            return title.replacingOccurrences(of: ":", with: ".").replacingOccurrences(of: "/", with: "-")
        }, onSaved: { [weak self] id in
            await self?.organizeRecording(id)
        }) { [weak self] in self?.publishRecordingState() }
        let session = fileManager.temporaryDirectory.appendingPathComponent("Transcribo-" + UUID().uuidString)
        try fileManager.createDirectory(at: session, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        sessionDirectory = session

        let logURL = support.appendingPathComponent("backend.log")
        let log = try FileHandle(forWritingTo: createLog(at: logURL))
        var environment = ProcessInfo.processInfo.environment
        environment["PATH"] = helpers.path + ":/usr/bin:/bin:/usr/sbin:/sbin"
        environment["TRANSCRIBER_DATA_DIR"] = support.path
        environment["TRANSCRIBER_UPLOAD_DIR"] = session.appendingPathComponent("uploads").path
        environment["TRANSCRIBER_DESKTOP_TOKEN"] = sessionToken
        environment["TRANSCRIBER_DESKTOP_EXECUTABLE"] = Bundle.main.executableURL?.path
        environment["TRANSCRIBO_CHANNEL"] = Self.isBeta ? "beta" : "stable"
        environment["TRANSCRIBO_CAN_DIARIZE"] = Self.canDiarize ? "1" : "0"
        environment["TRANSCRIPTION_ENGINE"] = "mlx"
        environment["HF_HUB_DISABLE_TELEMETRY"] = "1"
        environment["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
        backend.environment = environment
        backend.currentDirectoryURL = support
        backend.executableURL = Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS/transcribo-backend")
        backend.standardInput = backendInput
        backend.standardOutput = backendOutput
        backend.standardError = log
        backendOutput.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil }
            DispatchQueue.main.async { self?.receiveBackendOutput(data) }
        }
        backend.terminationHandler = { [weak self] process in
            let status = process.terminationStatus
            DispatchQueue.main.async {
                guard let self, !self.quitting else { return }
                self.showStartupError(self.tr("The transcription service stopped ({status}). See {path}.",
                                               ["status": String(status), "path": logURL.path]))
            }
        }
        try backend.run()
        DispatchQueue.main.asyncAfter(deadline: .now() + 60) { [weak self] in
            guard let self, self.serverURL == nil, self.backend.isRunning else { return }
            self.showStartupError(self.tr("The transcription service did not start. See {path}.", ["path": logURL.path]))
        }
    }

    private func createLog(at url: URL) throws -> URL {
        try Data().write(to: url, options: .atomic)
        return url
    }

    private func receiveBackendOutput(_ data: Data) {
        guard serverURL == nil, !data.isEmpty else { return }
        startupOutput.append(data)
        while let newline = startupOutput.firstIndex(of: 10) {
            let line = String(decoding: startupOutput[..<newline], as: UTF8.self)
            startupOutput.removeSubrange(...newline)
            guard line.hasPrefix("TRANSCRIBO_PORT="),
                  let port = UInt16(line.dropFirst("TRANSCRIBO_PORT=".count)),
                  let url = URL(string: "http://127.0.0.1:\(port)/") else { continue }
            serverURL = url
            nemotronWorker = Task { [weak self] in await self?.runNemotronQueue() }
            var request = URLRequest(url: url)
            request.setValue(sessionToken, forHTTPHeaderField: "X-Transcribo-Token")
            window.contentView = webView
            webView.load(request)
            return
        }
    }

    private func showStartupError(_ message: String) {
        if window.contentView === webView {
            let alert = NSAlert()
            alert.messageText = tr("Transcribo is unavailable")
            alert.informativeText = message
            alert.beginSheetModal(for: window)
        } else {
            startupLabel.stringValue = message
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let recorder, recorder.isActive else { return .terminateNow }
        Task {
            do {
                try await recorder.stop()
                sender.reply(toApplicationShouldTerminate: true)
            } catch {
                NSLog("Could not save recording: %@", error.localizedDescription)
                showAlert("Could not save the recording", detail: "Something went wrong. Try again.")
                sender.reply(toApplicationShouldTerminate: false)
            }
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        nemotronWorker?.cancel()
        try? backendInput.fileHandleForWriting.close()
        if let sessionDirectory { try? fileManager.removeItem(at: sessionDirectory) }
    }

    private func buildMenu() {
        let menu = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        let settings = appMenu.addItem(withTitle: tr("Settings…"), action: #selector(openSettings), keyEquivalent: ",")
        settings.target = self
        let updates = appMenu.addItem(
            withTitle: tr("Check for Updates…"),
            action: #selector(SPUStandardUpdaterController.checkForUpdates(_:)),
            keyEquivalent: ""
        )
        updates.target = self.updates.controller
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: tr("Quit Transcribo"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        menu.addItem(appItem)

        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: tr("Edit"))
        editMenu.addItem(withTitle: tr("Cut"), action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: tr("Copy"), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: tr("Paste"), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: tr("Select All"), action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        menu.addItem(editItem)
        NSApp.mainMenu = menu
    }

    @objc private func openSettings() {
        webView.evaluateJavaScript("if (typeof showDesktopSettings === 'function') showDesktopSettings();", completionHandler: nil)
    }

    private func isBackendURL(_ url: URL?) -> Bool {
        guard let url, let serverURL else { return false }
        return url.scheme == serverURL.scheme && url.host == serverURL.host && url.port == serverURL.port
    }

    private var archiveEvents: FSEventStreamRef?
    private var watchedArchive: String?

    private func watchArchive(_ path: String?) -> Bool {
        guard watchedArchive != path else { return true }
        if let stream = archiveEvents {
            FSEventStreamStop(stream)
            FSEventStreamInvalidate(stream)
            FSEventStreamRelease(stream)
            archiveEvents = nil
            watchedArchive = nil
        }
        guard let path else { return true }
        let callback: FSEventStreamCallback = { _, _, _, _, _, _ in
            Task { @MainActor in
                guard let owner = NSApp.delegate as? Transcribo, owner.isBackendURL(owner.webView.url) else { return }
                owner.webView.evaluateJavaScript("window.dispatchEvent(new Event('transcribo:archive-change')); void 0", completionHandler: nil)
            }
        }
        guard let stream = FSEventStreamCreate(nil, callback, nil, [path] as CFArray,
                FSEventStreamEventId(kFSEventStreamEventIdSinceNow), 1.0,
                FSEventStreamCreateFlags(kFSEventStreamCreateFlagWatchRoot)) else { return false }
        FSEventStreamSetDispatchQueue(stream, .main)
        guard FSEventStreamStart(stream) else {
            FSEventStreamInvalidate(stream)
            FSEventStreamRelease(stream)
            return false
        }
        archiveEvents = stream
        watchedArchive = path
        return true
    }

    private func publishUpdates() {
        guard isBackendURL(webView?.url) else { return }
        webView.callAsyncJavaScript(
            "window.dispatchEvent(new CustomEvent('transcribo:updates', { detail: state }));",
            arguments: ["state": updates.snapshot], in: nil, in: .page, completionHandler: nil
        )
    }

    private func publishRecordingState() {
        guard let recorder, isBackendURL(webView.url) else { return }
        webView.callAsyncJavaScript(
            "window.dispatchEvent(new CustomEvent('transcribo:recording', { detail: state }));",
            arguments: ["state": recorder.snapshot()], in: nil, in: .page, completionHandler: nil
        )
    }

    private struct SavedNemotronTranscript: Encodable {
        let text: String
        let words: [WordTiming]
    }

    private func saveNemotronTranscript(id: String, text: String, words: [WordTiming]) async throws {
        try await postToLibrary("api/library/\(id)/nemotron-transcript",
                                body: JSONEncoder().encode(SavedNemotronTranscript(text: text, words: words)),
                                fallback: "Could not save the transcript.")
    }

    private func organizeRecording(_ id: String) async {
        do {
            try await postToLibrary("api/library/\(id)/finder", fallback: "Could not save this lecture in Finder.")
        } catch {
            NSLog("Could not organize recording in Finder: %@", error.localizedDescription)
        }
    }

    private func postToLibrary(_ path: String, body: Data? = nil, fallback: String) async throws {
        guard let serverURL else { throw TranscriptSaveFailure(message: fallback) }
        var request = URLRequest(url: serverURL.appendingPathComponent(path))
        request.httpMethod = "POST"
        request.setValue(serverURL.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")),
                         forHTTPHeaderField: "Origin")
        request.setValue("transcribo_session=\(sessionToken)", forHTTPHeaderField: "Cookie")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        let (data, response) = try await URLSession.shared.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
            let error = try? JSONDecoder().decode([String: String].self, from: data)
            throw TranscriptSaveFailure(message: error?["error"] ?? fallback)
        }
    }

    private struct TranscriptSaveFailure: LocalizedError {
        let message: String
        var errorDescription: String? { message }
    }

    private struct NemotronJob: Decodable {
        let id: String
        let language: String
        let distinguishSpeakers: Bool?
    }

    private struct NemotronUpdate: Encodable {
        var status = "running"
        var percent = 0
        var text = ""
        var words: [WordTiming]? = nil
    }

    private struct NemotronReply: Decodable {
        let action: String
    }

    private func nemotronRequest(_ endpoint: URL, update: NemotronUpdate? = nil) async throws -> (Data, Int) {
        var request = URLRequest(url: endpoint, timeoutInterval: 27)
        request.setValue(sessionToken, forHTTPHeaderField: "X-Transcribo-Token")
        if let update {
            request.httpMethod = "POST"
            request.setValue(serverURL?.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")),
                             forHTTPHeaderField: "Origin")
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(update)
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        return (data, (response as? HTTPURLResponse)?.statusCode ?? 0)
    }

    private func runNemotronQueue() async {
        guard let serverURL, let sessionDirectory, let recorder else { return }
        let endpoint = serverURL.appendingPathComponent("api/native/nemotron")
        while !Task.isCancelled {
            do {
                let (data, status) = try await nemotronRequest(endpoint)
                if status == 204 { continue }
                if status == 403 || status == 404 { break }
                guard status == 200 else { throw TranscriptSaveFailure(message: "Could not transcribe this audio file with Nemotron.") }
                let job = try JSONDecoder().decode(NemotronJob.self, from: data)
                guard job.id.range(of: "^[a-f0-9]{32}$", options: .regularExpression) != nil else { break }
                let report = endpoint.appendingPathComponent(job.id)
                let input = sessionDirectory.appendingPathComponent("uploads/\(job.id).nemotron.wav")
                do {
                    while true {
                        try await waitForNemotronQueue(report, update: NemotronUpdate())
                        if !recorder.fileModelBusy { break }
                        try await Task.sleep(for: .milliseconds(400))
                    }
                    let result = try await recorder.transcribeImport(
                        input, language: job.language, includeTimings: job.distinguishSpeakers == true
                    ) { percent, partial, words in
                        try await self.waitForNemotronQueue(report, update: NemotronUpdate(percent: percent, text: partial, words: words))
                    }
                    let update = NemotronUpdate(status: "completed", percent: 100, text: result.text, words: result.words)
                    _ = try await nemotronRequest(report, update: update)
                } catch is CancellationError {
                    continue
                } catch {
                    _ = try await nemotronRequest(report, update: NemotronUpdate(status: "failed", text: error.localizedDescription))
                }
            } catch {
                try? await Task.sleep(for: .seconds(1))
            }
        }
    }

    private func waitForNemotronQueue(_ endpoint: URL, update: NemotronUpdate) async throws {
        while true {
            try Task.checkCancellation()
            let (data, status) = try await nemotronRequest(endpoint, update: update)
            guard status == 200 else { throw TranscriptSaveFailure(message: "Could not transcribe this audio file with Nemotron.") }
            switch try JSONDecoder().decode(NemotronReply.self, from: data).action {
            case "pause": try await Task.sleep(for: .milliseconds(300))
            case "continue": return
            default: throw CancellationError()
            }
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard isBackendURL(action.request.url), action.targetFrame?.isMainFrame == true else { return .cancel }
        return action.shouldPerformDownload ? .download : .allow
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse) async -> WKNavigationResponsePolicy {
        guard isBackendURL(response.response.url), response.isForMainFrame,
              let http = response.response as? HTTPURLResponse else { return .cancel }
        return http.value(forHTTPHeaderField: "Content-Disposition")?.lowercased().hasPrefix("attachment") == true
            ? .download : .allow
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.prompt = tr("Open")
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = !parameters.allowsDirectories
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard message.frameInfo.isMainFrame, isBackendURL(message.frameInfo.request.url),
              let payload = message.body as? [String: Any], let action = payload["action"] as? String else {
            replyHandler(nil, "Invalid request.")
            return
        }
        let value = payload["value"] as? String
        let documents = fileManager.urls(for: .documentDirectory, in: .userDomainMask)[0]
        switch action {
        case "watchArchive":
            replyHandler(watchArchive(value), nil)
        case "chooseFolder":
            guard window.attachedSheet == nil else { replyHandler(NSNull(), nil); return }
            let panel = NSOpenPanel()
            panel.canChooseFiles = false
            panel.canChooseDirectories = true
            panel.canCreateDirectories = true
            panel.directoryURL = value.map { URL(fileURLWithPath: $0, isDirectory: true) } ?? documents
            panel.prompt = tr("Choose Folder")
            panel.message = tr("Choose a library with lesson folders or a location for a new {name} folder.", ["name": Self.appName])
            panel.beginSheetModal(for: window) { response in
                if response == .OK, let url = panel.url {
                    replyHandler(url.path, nil)
                } else {
                    replyHandler(NSNull(), nil)
                }
            }
        case "useDocumentsFolder":
            let folder = documents.appendingPathComponent(Self.appName, isDirectory: true)
            do {
                try fileManager.createDirectory(at: folder, withIntermediateDirectories: true)
                replyHandler(folder.path, nil)
            } catch {
                replyHandler(nil, "Transcribo could not create the folder in Documents. Choose another folder.")
            }
        case "showFolder":
            guard let value, fileManager.fileExists(atPath: value),
                  NSWorkspace.shared.open(URL(fileURLWithPath: value, isDirectory: true)) else {
                replyHandler(nil, "The folder is unavailable. Choose a folder again.")
                return
            }
            replyHandler(NSNull(), nil)
        case "appearance":
            if value == "dark" {
                NSApp.appearance = NSAppearance(named: .darkAqua)
            } else if value == "light" {
                NSApp.appearance = NSAppearance(named: .aqua)
            } else {
                NSApp.appearance = nil
            }
            replyHandler(NSNull(), nil)
        case "version":
            replyHandler(version, nil)
        case "storageInfo":
            do {
                let history = try Self.appSupportDirectory().appendingPathComponent("lectures", isDirectory: true)
                replyHandler(["history": history.path, "archiveName": Self.appName], nil)
            } catch {
                replyHandler(nil, "The folder is unavailable. Choose a folder again.")
            }
        case "markRecording":
            guard let (id, seconds) = recorder?.bookmarkPosition() else {
                replyHandler(nil, "Invalid bookmark.")
                return
            }
            Task {
                do {
                    try await postToLibrary("api/library/\(id)/bookmarks",
                                            body: JSONEncoder().encode(["seconds": seconds]),
                                            fallback: "Could not save the bookmark.")
                    replyHandler(NSNull(), nil)
                } catch {
                    replyHandler(nil, error.localizedDescription)
                }
            }
        case "microphonePermission", "requestMicrophone":
            Task {
                switch AVCaptureDevice.authorizationStatus(for: .audio) {
                case .authorized: replyHandler("granted", nil)
                case .notDetermined:
                    if action == "requestMicrophone" {
                        replyHandler(await AVCaptureDevice.requestAccess(for: .audio) ? "granted" : "denied", nil)
                    } else {
                        replyHandler("undetermined", nil)
                    }
                default: replyHandler("denied", nil)
                }
            }
        case "interfaceLanguage":
            guard let value, ["en", "it"].contains(value) else {
                replyHandler(nil, "Unsupported interface language.")
                return
            }
            interfaceLanguage = value
            buildMenu()
            replyHandler(NSNull(), nil)
        case "transcribeSaved":
            Task {
                do {
                    guard let recorder else {
                        replyHandler(nil, "Recording is unavailable.")
                        return
                    }
                    try await recorder.transcribeSaved(value, save: saveNemotronTranscript)
                    replyHandler(NSNull(), nil)
                } catch {
                    replyHandler(nil, error.localizedDescription)
                }
            }
        case "recordingState", "downloadSpeakerModel", "setQuickLive", "setLiveEnabled", "setLiveSpeakers", "setRecordingLanguage", "prepareRecordingModel", "downloadNemotron",
             "startRecording", "pauseRecording", "resumeRecording", "stopRecording":
            guard let recorder else {
                replyHandler(nil, "Recording is unavailable.")
                return
            }
            Task {
                do {
                    switch action {
                    case "recordingState": recorder.refreshModelStatus()
                    case "downloadSpeakerModel": try await recorder.downloadSpeakerModel(value)
                    case "setQuickLive": try await recorder.setQuickLive(value == "on")
                    case "setLiveEnabled": recorder.setLiveEnabled(value == "on")
                    case "setLiveSpeakers": recorder.setLiveSpeakers(value == "on")
                    case "setRecordingLanguage": try recorder.setRecordingLanguage(value)
                    case "prepareRecordingModel": try await recorder.prepareModel()
                    case "downloadNemotron": try await recorder.downloadModel()
                    case "startRecording": try await recorder.start(live: value == "live")
                    case "pauseRecording": try recorder.setPaused(true)
                    case "resumeRecording": try recorder.setPaused(false)
                    case "stopRecording": try await recorder.stop()
                    default: break
                    }
                    replyHandler(recorder.snapshot(), nil)
                } catch {
                    replyHandler(nil, error.localizedDescription)
                }
            }
        case "updateState":
            replyHandler(updates.snapshot, nil)
        case "setAutomaticUpdates", "setReleaseNotes":
            guard value == "on" || value == "off" else {
                replyHandler(nil, "Invalid settings.")
                return
            }
            if action == "setAutomaticUpdates" {
                updates.setAutomatic(value == "on")
            } else {
                updates.setHighlights(value == "on")
            }
            replyHandler(updates.snapshot, nil)
        case "checkForUpdates", "reviewUpdate":
            updates.check(install: action == "reviewUpdate")
            replyHandler(updates.snapshot, nil)
        case "showReleaseNotesOnLaunch":
            replyHandler(updates.shouldShowHighlights(configured: value == "configured"), nil)
        case "openGitHub":
            let url = URL(string: "https://github.com/Lori-in-the-clouds/whisper-lecture-transcriber")!
            if NSWorkspace.shared.open(url) {
                replyHandler(NSNull(), nil)
            } else {
                replyHandler(nil, "Could not open GitHub.")
            }
        default:
            replyHandler(nil, "Unknown request.")
        }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.prompt = tr("Save")
        panel.nameFieldStringValue = suggestedFilename
        panel.canCreateDirectories = true
        panel.beginSheetModal(for: window) { result in
            guard result == .OK, let destination = panel.url, let directory = self.sessionDirectory else {
                completionHandler(nil)
                return
            }
            let temporary = directory.appendingPathComponent(UUID().uuidString)
            self.downloads[ObjectIdentifier(download)] = (temporary, destination)
            completionHandler(temporary)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let file = downloads.removeValue(forKey: ObjectIdentifier(download)) else { return }
        do {
            if fileManager.fileExists(atPath: file.destination.path) {
                _ = try fileManager.replaceItemAt(file.destination, withItemAt: file.temporary)
            } else {
                try fileManager.moveItem(at: file.temporary, to: file.destination)
            }
        } catch {
            try? fileManager.removeItem(at: file.temporary)
            NSLog("Could not save export: %@", error.localizedDescription)
            showAlert("Could not save export", detail: "Something went wrong. Try again.")
        }
    }

    func download(_ download: WKDownload, didFailWithError error: any Error, resumeData: Data?) {
        if let file = downloads.removeValue(forKey: ObjectIdentifier(download)) {
            try? fileManager.removeItem(at: file.temporary)
            NSLog("Could not download export: %@", error.localizedDescription)
            showAlert("Could not download export", detail: "Something went wrong. Try again.")
        }
    }

    private func showAlert(_ title: String, detail: String) {
        let alert = NSAlert()
        alert.messageText = tr(title)
        alert.informativeText = tr(detail)
        alert.beginSheetModal(for: window)
    }
}
