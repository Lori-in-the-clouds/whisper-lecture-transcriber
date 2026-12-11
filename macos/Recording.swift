import AVFoundation
import Foundation
import FluidAudio

private let speechRate = 16_000
private let modelChunkMs = 1_120
private let modelChunk = speechRate * modelChunkMs / 1_000
private let quickChunkMs = 560
private let speakerChunk = speechRate * 80 / 1_000

private enum RecordingLanguage: String, CaseIterable {
    case italian = "it", english = "en", french = "fr", german = "de", spanish = "es", portuguese = "pt"

    var locale: String {
        switch self {
        case .italian: "it-IT"
        case .english: "en-US"
        case .french: "fr-FR"
        case .german: "de-DE"
        case .spanish: "es-ES"
        case .portuguese: "pt-PT"
        }
    }

    static let options = allCases.map { language in
        ["code": language.rawValue, "label": Locale(identifier: "en").localizedString(forLanguageCode: language.rawValue) ?? language.rawValue]
    }
}

private struct RecordingFailure: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

private struct Capture: Codable {
    let id: String
    let title: String
    let created_at: Double
    let language: String
    let live_requested: Bool
    var status = "recording"
    var duration = 0.0
    var live_error: String?
    var capture_error: String?

    func save(to directory: URL) throws {
        try JSONEncoder().encode(self).write(to: directory.appendingPathComponent("capture.json"), options: .atomic)
    }
}

// Only the audio tap writes samples. The lock also protects stop and pause
// from an in-flight tap while the native controller changes state.
private final class RecordingAudio: @unchecked Sendable {
    private let lock = NSLock()
    private let file: FileHandle
    private let converter: AVAudioConverter
    private let format: AVAudioFormat
    private var stream: AsyncThrowingStream<[Float], Error>.Continuation?
    private var speakerStream: AsyncThrowingStream<[Float], Error>.Continuation?
    private let onError: @Sendable (String) -> Void
    private var buffer: AVAudioPCMBuffer?
    private let inputChunk: Int
    private var samples: [Float] = []
    private var speakerSamples: [Float] = []
    private var bytes = 0
    private var paused = false
    private var closed = false

    init(url: URL, input: AVAudioFormat, stream: AsyncThrowingStream<[Float], Error>.Continuation?,
         inputChunk: Int = modelChunk, speakerStream: AsyncThrowingStream<[Float], Error>.Continuation? = nil,
         onError: @escaping @Sendable (String) -> Void) throws {
        guard let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: Double(speechRate), channels: 1,
                                         interleaved: true),
              let converter = AVAudioConverter(from: input, to: format) else {
            throw RecordingFailure(message: "This microphone format is unavailable.")
        }
        self.format = format
        self.converter = converter
        converter.sampleRateConverterQuality = AVAudioQuality.medium.rawValue
        self.inputChunk = inputChunk
        self.stream = stream
        self.speakerStream = speakerStream
        self.onError = onError
        try Self.header(bytes: 0).write(to: url)
        file = try FileHandle(forWritingTo: url)
        try file.seekToEnd()
        if stream != nil { samples.reserveCapacity(inputChunk + 1024) }
    }

    var duration: Double { lock.withLock { Double(bytes) / Double(speechRate * 2) } }

    func setPaused(_ value: Bool) { lock.withLock { paused = value } }

    func installTap(on input: AVAudioInputNode, format: AVAudioFormat) {
        input.installTap(onBus: 0, bufferSize: stream == nil ? 4096 : 1024, format: format) { [self] buffer, _ in append(buffer) }
    }

    func stopLive() {
        lock.withLock {
            stream?.finish()
            stream = nil
            samples.removeAll()
        }
    }

    func append(_ input: AVAudioPCMBuffer) {
        lock.withLock {
            guard !closed, !paused else { return }
            do {
                let capacity = AVAudioFrameCount(ceil(Double(input.frameLength) * format.sampleRate / input.format.sampleRate)) + 256
                if buffer == nil || buffer!.frameCapacity < capacity {
                    buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity)
                }
                guard let buffer else { throw RecordingFailure(message: "Could not allocate the microphone buffer.") }
                var delivered = false
                var error: NSError?
                let status = converter.convert(to: buffer, error: &error) { _, inputStatus in
                    inputStatus.pointee = delivered ? .noDataNow : .haveData
                    defer { delivered = true }
                    return delivered ? nil : input
                }
                if status == .error {
                    throw error ?? RecordingFailure(message: "Could not convert microphone audio.")
                }
                try writeConverted(buffer)
            } catch {
                paused = true
                onError(error.localizedDescription)
            }
        }
    }

    private func writeConverted(_ buffer: AVAudioPCMBuffer) throws {
        guard let channel = buffer.int16ChannelData?.pointee, buffer.frameLength > 0 else { return }
        let count = Int(buffer.frameLength)
        guard bytes + count * 2 <= Int(UInt32.max) - 36 else {
            throw RecordingFailure(message: "The recording reached the WAV file size limit.")
        }
        try file.write(contentsOf: Data(bytes: channel, count: count * 2))
        bytes += count * 2
        guard stream != nil || speakerStream != nil else { return }
        let converted = UnsafeBufferPointer(start: channel, count: count).map { Float($0) / 32768 }
        if let stream {
            samples.append(contentsOf: converted)
            if !Self.sendChunks(&samples, size: inputChunk, to: stream,
                                error: "Live transcription fell behind. Your audio is still recording.") {
                self.stream = nil
            }
        }
        if let speakerStream {
            speakerSamples.append(contentsOf: converted)
            if !Self.sendChunks(&speakerSamples, size: speakerChunk, to: speakerStream,
                                error: "Live speaker detection fell behind. Your audio is still recording.") {
                self.speakerStream = nil
            }
        }
    }

    private static func sendChunks(_ samples: inout [Float], size: Int,
                                   to stream: AsyncThrowingStream<[Float], Error>.Continuation, error: String) -> Bool {
        while samples.count >= size {
            let chunk = Array(samples.prefix(size))
            samples.removeFirst(size)
            guard case .enqueued = stream.yield(chunk) else {
                samples.removeAll()
                stream.finish(throwing: RecordingFailure(message: error))
                return false
            }
        }
        return true
    }

    func finish() throws {
        try lock.withLock {
            guard !closed else { return }
            closed = true
            defer {
                if !speakerSamples.isEmpty { _ = speakerStream?.yield(speakerSamples) }
                speakerStream?.finish()
                speakerStream = nil
                if !samples.isEmpty, case .dropped? = stream?.yield(samples) {
                    stream?.finish(throwing: RecordingFailure(message: "The last live samples could not be transcribed. The audio was saved."))
                } else {
                    stream?.finish()
                }
                stream = nil
                try? file.close()
            }
            var flushError: Error?
            if let buffer {
                do {
                    var status: AVAudioConverterOutputStatus
                    repeat {
                        var error: NSError?
                        status = converter.convert(to: buffer, error: &error) { _, inputStatus in
                            inputStatus.pointee = .endOfStream
                            return nil
                        }
                        if let error { throw error }
                        try writeConverted(buffer)
                    } while status == .haveData && buffer.frameLength > 0
                } catch {
                    flushError = error
                }
            }
            try file.seek(toOffset: 0)
            try file.write(contentsOf: Self.header(bytes: bytes))
            try file.synchronize()
            if let flushError { throw flushError }
        }
    }

    static func recover(_ url: URL) throws -> Double {
        let file = try FileHandle(forUpdating: url)
        defer { try? file.close() }
        let end = try file.seekToEnd()
        guard end >= 44, end - 44 <= UInt64(UInt32.max) - 36 else {
            throw RecordingFailure(message: "The interrupted audio could not be recovered.")
        }
        let bytes = Int(end - 44) & ~1
        try file.truncate(atOffset: UInt64(44 + bytes))
        try file.seek(toOffset: 0)
        try file.write(contentsOf: header(bytes: bytes))
        return Double(bytes) / Double(speechRate * 2)
    }

    private static func header(bytes: Int) -> Data {
        var data = Data("RIFF".utf8)
        func append<T: FixedWidthInteger>(_ number: T) {
            withUnsafeBytes(of: number.littleEndian) { data.append(contentsOf: $0) }
        }
        append(UInt32(36 + bytes))
        data.append(contentsOf: "WAVEfmt ".utf8)
        append(UInt32(16))
        append(UInt16(1)) // Integer PCM.
        append(UInt16(1))
        append(UInt32(speechRate))
        append(UInt32(speechRate * 2))
        append(UInt16(2))
        append(UInt16(16))
        data.append(contentsOf: "data".utf8)
        append(UInt32(bytes))
        return data
    }
}

@MainActor
final class RecordingController {
    private let root: URL
    private let modelLocation: URL
    private let previousModelLocation: URL?
    private let modelDirectory: URL
    private let defaults: UserDefaults
    private let onChange: () -> Void
    private let titleForRecording: (Date) -> String
    private let onSaved: (String) async -> Void
    private var recordingLanguage: RecordingLanguage
    private var engine: AVAudioEngine?
    private var capture: Capture?
    private var audio: RecordingAudio?
    private var preparedManager: StreamingNemotronMultilingualAsrManager?
    private var modelLoadTask: Task<StreamingNemotronMultilingualAsrManager, Error>?
    private var liveTask: Task<Void, Never>?
    private var speakerTask: Task<Void, Never>?
    private var speakerModelTask: Task<Nemotron3Models, Error>?
    private var speakerModels: Nemotron3Models?
    private var speakerPreparationFailed = false
    private var speakerTurns: [LiveSpeakerTurn] = []
    private var speakerPreview = LiveSpeakerPreview()
    private var fileSpeakerDownloading = false
    private var lowInstalled = false
    private var fast32Installed = false
    private var quickInstalled = false
    private var quickEnabled = false
    private var switchingVariant = false
    private var managerURL: URL?
    private var liveSpeakersEnabled = false
    private var speakerStatus: String?
    private let liveSpeakersAvailable: Bool
    private var stopTask: Task<String?, Error>?
    private var partial = ""
    private var starting = false
    private var liveEnabled = true
    private var downloadProgress: Int?
    private var savedTranscription: (id: String, percent: Int)?
    private(set) var importing = false
    private var loadingLive = false
    private var stateRevision = 0
    private var configurationObserver: NSObjectProtocol?
    private var recordingActivity: NSObjectProtocol?
    var isActive: Bool { capture != nil || starting }
    var fileModelBusy: Bool { switchingVariant || isActive || savedTranscription != nil || importing || downloadProgress != nil }

    init(support: URL, previousSupport: URL? = nil, defaults: UserDefaults = .standard, liveSpeakersAvailable: Bool = false,
         titleForRecording: @escaping (Date) -> String = { "Lecture " + $0.formatted(date: .abbreviated, time: .shortened) },
         onSaved: @escaping (String) async -> Void = { _ in },
         onChange: @escaping () -> Void) throws {
        root = support.appendingPathComponent("lectures", isDirectory: true)
        modelLocation = support.appendingPathComponent("nemotron-model-path")
        previousModelLocation = previousSupport?.appendingPathComponent("nemotron-model-path")
        modelDirectory = support.appendingPathComponent("Models", isDirectory: true)
        self.defaults = defaults
        self.liveSpeakersAvailable = liveSpeakersAvailable
        liveSpeakersEnabled = liveSpeakersAvailable && defaults.bool(forKey: "liveSpeakersEnabled")
        recordingLanguage = defaults.string(forKey: "recordingLanguage").flatMap(RecordingLanguage.init(rawValue:)) ?? .italian
        self.titleForRecording = titleForRecording
        self.onSaved = onSaved
        self.onChange = onChange
        refreshModelStatus()
        quickEnabled = quickInstalled && defaults.bool(forKey: "quickLive")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        for directory in try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil) {
            let metadata = directory.appendingPathComponent("capture.json")
            guard let data = try? Data(contentsOf: metadata),
                  var interrupted = try? JSONDecoder().decode(Capture.self, from: data),
                  ["recording", "paused", "stopping"].contains(interrupted.status) else { continue }
            interrupted.status = "interrupted"
            interrupted.duration = (try? RecordingAudio.recover(directory.appendingPathComponent("audio.wav"))) ?? 0
            try interrupted.save(to: directory)
        }
    }

    private var quickDirectory: URL {
        let language = StreamingNemotronMultilingualAsrManager.languageDirectory(for: recordingLanguage.locale)
        return modelDirectory.appendingPathComponent(Repo.nemotronMultilingual.folderName)
            .appendingPathComponent(language).appendingPathComponent("\(quickChunkMs)ms")
    }

    private var liveModel: URL? {
        if quickEnabled && quickInstalled { return quickDirectory }
        return cachedModel
    }

    func refreshModelStatus() {
        guard liveSpeakersAvailable else { return }
        lowInstalled = SpeakerProfile.microphone.installed
        fast32Installed = SpeakerProfile.file.installed
        quickInstalled = validQuickModel()
        if !quickInstalled { quickEnabled = false }
    }

    private func validQuickModel() -> Bool {
        guard hasModelFiles(quickDirectory),
              let data = try? Data(contentsOf: quickDirectory.appendingPathComponent("metadata.json")),
              let info = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return false }
        return info["chunk_mel_frames"] as? Int == quickChunkMs / 10
    }

    private var cachedModel: URL? {
        for location in [modelLocation, previousModelLocation].compactMap({ $0 }) {
            guard let path = try? String(contentsOf: location, encoding: .utf8) else { continue }
            let directory = URL(fileURLWithPath: path, isDirectory: true)
            if hasModelFiles(directory) { return directory }
        }
        return nil
    }

    private func hasModelFiles(_ directory: URL) -> Bool {
        func exists(_ name: String) -> Bool {
            FileManager.default.fileExists(atPath: directory.appendingPathComponent(name).path)
        }
        func bundle(_ name: String) -> Bool {
            exists("\(name).mlmodelc") || exists("\(name).mlpackage")
        }
        let decoder = ["decoder_joint", "decoder_joint_argmax", "decoder_joint_noencproj"].contains(where: bundle)
            || (bundle("decoder") && bundle("joint"))
        return exists("metadata.json") && exists("tokenizer.json")
            && (bundle("encoder_v2") || bundle("encoder")) && decoder
    }

    func snapshot() -> [String: Any] {
        stateRevision += 1
        // The recording owns its model until stop. Avoid rechecking every
        // model bundle on disk for each microphone and speaker update.
        let recordingLive = capture?.live_requested == true
        let standard = recordingLive ? nil : cachedModel
        let selected = quickEnabled ? quickDirectory : standard
        var state: [String: Any] = [
            "modelReady": recordingLive || standard != nil,
            "modelLoaded": preparedManager != nil && (recordingLive || managerURL == selected),
            "quickLive": quickEnabled, "quickInstalled": quickInstalled, "switchingVariant": switchingVariant,
            "lowInstalled": lowInstalled, "fast32Installed": fast32Installed, "fast32Preparing": fileSpeakerDownloading,
            "preparing": downloadProgress != nil || modelLoadTask != nil, "revision": stateRevision,
            "recordingLanguage": recordingLanguage.rawValue, "recordingLanguages": RecordingLanguage.options,
            "importing": importing,
            "liveSpeakersAvailable": liveSpeakersAvailable, "liveSpeakersEnabled": liveSpeakersEnabled,
            "liveSpeakersPreparing": speakerModelTask != nil, "liveSpeakersReady": speakerModels != nil,
            "liveSpeakersPreparationFailed": speakerPreparationFailed,
        ]
        if let downloadProgress { state["downloadProgress"] = downloadProgress }
        if let savedTranscription {
            state["savedTranscription"] = ["id": savedTranscription.id, "percent": savedTranscription.percent]
        }
        if let capture {
            var recording: [String: Any] = [
                "id": capture.id, "title": capture.title, "status": capture.status,
                "duration": audio?.duration ?? capture.duration, "text": partial,
                "live": capture.live_requested, "loadingLive": loadingLive, "liveError": capture.live_error ?? "",
                "captureError": capture.capture_error ?? "",
            ]
            if !speakerTurns.isEmpty {
                recording["speakerCues"] = speakerPreview.cues
                recording["speakers"] = speakerPreview.speakers
            }
            if let speakerStatus { recording["speakerStatus"] = speakerStatus }
            state["recording"] = recording
        }
        return state
    }

    func bookmarkPosition() -> (String, TimeInterval)? {
        guard let capture, let audio, ["recording", "paused"].contains(capture.status) else { return nil }
        return (capture.id, audio.duration)
    }

    func prepareModel() async throws {
        guard !fileModelBusy else {
            throw RecordingFailure(message: "Stop recording before preparing the live model.")
        }
        guard let model = liveModel else { throw RecordingFailure(message: "Download this model in Settings first.") }
        _ = try await readyManager(from: model)
    }

    func downloadModel() async throws {
        if cachedModel != nil { return }
        guard !fileModelBusy else {
            throw RecordingFailure(message: "Stop recording before preparing the live model.")
        }
        let directory = try await downloadVariant(chunkMs: modelChunkMs)
        try directory.path.write(to: modelLocation, atomically: true, encoding: .utf8)
    }

    private func downloadVariant(chunkMs: Int) async throws -> URL {
        downloadProgress = 0
        onChange()
        defer { downloadProgress = nil; onChange() }
        let directory = try await StreamingNemotronMultilingualAsrManager.downloadVariant(
            languageCode: recordingLanguage.locale, chunkMs: chunkMs, to: modelDirectory,
            progressHandler: { [weak self] progress in
                let percent = min(99, Int(progress.fractionCompleted * 100))
                Task { @MainActor in
                    guard let self, let current = self.downloadProgress, percent > current else { return }
                    self.downloadProgress = percent
                    self.onChange()
                }
            }
        )
        guard hasModelFiles(directory) else {
            throw RecordingFailure(message: "The model download did not finish. Try again.")
        }
        return directory
    }

    func setQuickLive(_ enabled: Bool) async throws {
        guard liveSpeakersAvailable, !fileModelBusy, modelLoadTask == nil, cachedModel != nil else {
            throw RecordingFailure(message: "Wait for the current Nemotron session to finish.")
        }
        switchingVariant = true
        onChange()
        defer { switchingVariant = false; onChange() }
        if enabled && !validQuickModel() {
            _ = try await downloadVariant(chunkMs: quickChunkMs)
            guard validQuickModel() else {
                throw RecordingFailure(message: "The model download did not finish. Try again.")
            }
        }
        quickInstalled = validQuickModel()
        quickEnabled = enabled
        preparedManager = nil
        if let model = liveModel {
            _ = try await readyManager(from: model)
        }
        defaults.set(enabled, forKey: "quickLive")
    }

    func downloadSpeakerModel(_ name: String?) async throws {
        guard liveSpeakersAvailable, !isActive, !fileSpeakerDownloading,
              let name, let profile = SpeakerProfile(rawValue: name) else {
            throw RecordingFailure(message: "Wait for speaker analysis to finish.")
        }
        if profile == .microphone {
            _ = try await preparedSpeakerModels()
        } else {
            fileSpeakerDownloading = true
            onChange()
            defer { fileSpeakerDownloading = false; refreshModelStatus(); onChange() }
            _ = try await profile.prepare()
        }
    }

    private func preparedModel() async throws -> StreamingNemotronMultilingualAsrManager {
        guard let cachedModel else {
            throw RecordingFailure(message: "Download this model in Settings first.")
        }
        return try await readyManager(from: cachedModel)
    }

    func transcribeSaved(_ id: String?, save: (String, String, [WordTiming]) async throws -> Void) async throws {
        guard !fileModelBusy else {
            throw RecordingFailure(message: "Wait for the current Nemotron session to finish.")
        }
        guard let id, id.range(of: "^[a-f0-9]{32}$", options: .regularExpression) != nil else {
            throw RecordingFailure(message: "Recording not found.")
        }
        let directory = root.appendingPathComponent(id, isDirectory: true)
        let metadata = directory.appendingPathComponent("capture.json")
        guard let data = try? Data(contentsOf: metadata),
              let item = try? JSONDecoder().decode(Capture.self, from: data),
              ["completed", "interrupted"].contains(item.status) else {
            throw RecordingFailure(message: "Recording not found.")
        }
        savedTranscription = (id, 0)
        onChange()
        defer { savedTranscription = nil; onChange() }
        let result = try await decodeFile(directory.appendingPathComponent("audio.wav"), language: item.language) { percent, _, _ in
            if savedTranscription?.percent != percent {
                savedTranscription = (id, percent)
                onChange()
            }
        }
        try await save(id, result.text, result.words)
    }

    func transcribeImport(_ url: URL, language: String, includeTimings: Bool,
                          update: (Int, String, [WordTiming]?) async throws -> Void) async throws -> (text: String, words: [WordTiming]) {
        guard !fileModelBusy else {
            throw RecordingFailure(message: "Wait for the current Nemotron session to finish.")
        }
        importing = true
        onChange()
        defer { importing = false; onChange() }
        return try await decodeFile(url, language: language, includeTimings: includeTimings, update: update)
    }

    private func decodeFile(_ url: URL, language: String, includeTimings: Bool = false,
                            update: (Int, String, [WordTiming]?) async throws -> Void) async throws -> (text: String, words: [WordTiming]) {
        let file = try AVAudioFile(forReading: url)
        guard file.length > 0, file.processingFormat.sampleRate == Double(speechRate),
              file.processingFormat.channelCount == 1,
              let buffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: AVAudioFrameCount(modelChunk)) else {
            throw RecordingFailure(message: "Could not open the saved recording for transcription.")
        }

        let hint = RecordingLanguage(rawValue: language)
        let manager = try await preparedModel()
        await manager.setLanguage(hint?.locale)
        await manager.reset()
        try await update(0, "", nil)
        var lastUpdate = ContinuousClock.now
        var lastPercent = 0
        while file.framePosition < file.length {
            try file.read(into: buffer)
            guard buffer.frameLength > 0, let samples = buffer.floatChannelData?[0] else {
                throw RecordingFailure(message: "Could not open the saved recording for transcription.")
            }
            _ = try await manager.process(samples: Array(UnsafeBufferPointer(start: samples, count: Int(buffer.frameLength))))
            let percent = min(99, Int(Double(file.framePosition) / Double(file.length) * 100))
            if percent != lastPercent || lastUpdate.duration(to: .now) >= .milliseconds(500) {
                let words = includeTimings ? buildWordTimings(from: await manager.getTokenTimings()) : nil
                try await update(percent, manager.getPartialTranscript(), words)
                lastPercent = percent
                lastUpdate = .now
            }
        }
        let (text, timings) = try await manager.finishWithTokenTimings()
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw RecordingFailure(message: "Nemotron could not find speech in this recording.")
        }
        return (text, buildWordTimings(from: timings))
    }

    func setLiveEnabled(_ enabled: Bool) {
        liveEnabled = enabled
        if !enabled {
            preparedManager = nil
            speakerModels = nil
            onChange()
        } else if let model = liveModel, preparedManager == nil, modelLoadTask == nil, !fileModelBusy {
            Task { _ = try? await readyManager(from: model) }
        }
        if enabled, liveSpeakersEnabled, speakerModels == nil, speakerModelTask == nil, !speakerPreparationFailed, !isActive {
            Task { _ = try? await preparedSpeakerModels() }
        }
    }

    func setLiveSpeakers(_ enabled: Bool) {
        guard liveSpeakersAvailable, !isActive else { return }
        liveSpeakersEnabled = enabled
        defaults.set(enabled, forKey: "liveSpeakersEnabled")
        speakerPreparationFailed = false
        if enabled {
            Task { _ = try? await preparedSpeakerModels() }
        } else {
            speakerModels = nil
        }
    }

    private func preparedSpeakerModels() async throws -> Nemotron3Models {
        if let speakerModels { return speakerModels }
        if let speakerModelTask { return try await speakerModelTask.value }
        let task = Task.detached(priority: .utility) { try await SpeakerProfile.microphone.prepare() }
        speakerModelTask = task
        speakerPreparationFailed = false
        onChange()
        defer { speakerModelTask = nil; lowInstalled = SpeakerProfile.microphone.installed; onChange() }
        do {
            let models = try await task.value
            if liveEnabled && liveSpeakersEnabled { speakerModels = models }
            return models
        } catch {
            speakerPreparationFailed = true
            throw error
        }
    }

    func setRecordingLanguage(_ code: String?) throws {
        guard !isActive else {
            throw RecordingFailure(message: "Stop recording before changing the language.")
        }
        guard let code, let language = RecordingLanguage(rawValue: code) else {
            throw RecordingFailure(message: "Select a supported recording language.")
        }
        recordingLanguage = language
        defaults.set(language.rawValue, forKey: "recordingLanguage")
    }

    func start(live: Bool) async throws {
        guard !isActive else { throw RecordingFailure(message: "A recording is already in progress.") }
        guard !live || !fileModelBusy else {
            throw RecordingFailure(message: "Wait for the current Nemotron session to finish.")
        }
        let model = live ? liveModel : nil
        guard !live || model != nil else { throw RecordingFailure(message: "Prepare the live model first.") }
        starting = true
        defer { starting = false }
        guard await AVCaptureDevice.requestAccess(for: .audio) else {
            throw RecordingFailure(message: "Allow Transcribo to use the microphone in System Settings → Privacy & Security.")
        }
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let inputFormat = input.outputFormat(forBus: 0)
        guard inputFormat.sampleRate > 0, inputFormat.channelCount > 0 else {
            throw RecordingFailure(message: "No active microphone is available.")
        }
        let date = Date()
        let id = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        let language = recordingLanguage
        let item = Capture(id: id, title: titleForRecording(date),
                           created_at: date.timeIntervalSince1970, language: language.rawValue, live_requested: live)
        let directory = root.appendingPathComponent(id, isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
        let inputChunk = quickEnabled ? speechRate * quickChunkMs / 1_000 : modelChunk
        let stream = live ? AsyncThrowingStream<[Float], Error>.makeStream(
            bufferingPolicy: .bufferingOldest(24 * modelChunk / inputChunk)) : nil
        let speakerStream = live && liveSpeakersEnabled
            ? AsyncThrowingStream<[Float], Error>.makeStream(bufferingPolicy: .bufferingOldest(1680)) : nil
        do {
            let audio = try RecordingAudio(url: directory.appendingPathComponent("audio.wav"), input: inputFormat,
                                           stream: stream?.continuation, inputChunk: inputChunk, speakerStream: speakerStream?.continuation) { [weak self] message in
                Task { @MainActor in
                    guard self?.capture?.id == id else { return }
                    _ = try? await self?.stop(interruption: message)
                }
            }
            try item.save(to: directory)
            audio.installTap(on: input, format: inputFormat)
            do {
                try engine.start()
            } catch {
                input.removeTap(onBus: 0)
                try? audio.finish()
                throw error
            }
            self.engine = engine
            self.audio = audio
            capture = item
            partial = ""
            loadingLive = live && preparedManager == nil
            recordingActivity = ProcessInfo.processInfo.beginActivity(
                options: .idleSystemSleepDisabled, reason: "Recording a lecture"
            )
            configurationObserver = NotificationCenter.default.addObserver(
                forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main
            ) { [weak self] _ in
                Task { @MainActor in
                    guard self?.capture?.id == id else { return }
                    _ = try? await self?.stop(interruption: "The audio input changed during recording.")
                }
            }
            if let model, let stream {
                liveTask = Task {
                    await runLive(model: model, language: language, stream: stream.stream, directory: directory)
                }
            }
            if let speakerStream {
                speakerStatus = "Preparing speaker model…"
                speakerTask = Task.detached(priority: .utility) { [weak self] in
                    do {
                        guard let models = try await self?.preparedSpeakerModels() else { return }
                        try await LiveDiarization.run(speakerStream.stream, profile: .microphone, models: models, ready: { [weak self] in
                            await self?.receiveSpeakerTurns([], captureID: id)
                        }, update: { [weak self] turns in
                            await self?.receiveSpeakerTurns(turns, captureID: id)
                        })
                    } catch {
                        await self?.speakerFailed(captureID: id)
                    }
                }
            }
            onChange()
        } catch {
            stream?.continuation.finish()
            speakerStream?.continuation.finish()
            try? FileManager.default.removeItem(at: directory)
            throw error
        }
    }

    private func receiveSpeakerTurns(_ turns: [LiveSpeakerTurn], captureID: String) {
        guard capture?.id == captureID else { return }
        let wasPreparing = speakerStatus != nil
        speakerStatus = nil
        speakerTurns = turns
        if speakerPreview.updateTurns(turns, text: partial) || wasPreparing { onChange() }
    }

    private func speakerFailed(captureID: String) {
        guard capture?.id == captureID, capture?.status != "stopping" else { return }
        speakerStatus = "Could not distinguish speakers. Try again."
        onChange()
    }

    func setPaused(_ paused: Bool) throws {
        guard var capture, let engine, let audio, capture.status == (paused ? "recording" : "paused") else {
            throw RecordingFailure(message: "The recording state changed.")
        }
        if paused {
            audio.setPaused(true)
            engine.pause()
        } else {
            try engine.start()
            audio.setPaused(false)
        }
        capture.status = paused ? "paused" : "recording"
        capture.duration = audio.duration
        self.capture = capture
        defer { onChange() }
        try capture.save(to: root.appendingPathComponent(capture.id))
    }

    @discardableResult
    func stop(interruption: String? = nil) async throws -> String? {
        if let stopTask { return try await stopTask.value }
        let task = Task { try await finishCapture(interruption: interruption) }
        stopTask = task
        defer { stopTask = nil }
        return try await task.value
    }

    private func finishCapture(interruption: String?) async throws -> String? {
        guard var capture, let audio, let engine else { return nil }
        capture.status = "stopping"
        capture.capture_error = interruption
        self.capture = capture
        onChange()
        if let configurationObserver {
            NotificationCenter.default.removeObserver(configurationObserver)
            self.configurationObserver = nil
        }
        engine.stop()
        engine.inputNode.removeTap(onBus: 0)
        if let recordingActivity {
            ProcessInfo.processInfo.endActivity(recordingActivity)
            self.recordingActivity = nil
        }
        do { try audio.finish() }
        catch { self.capture?.capture_error = error.localizedDescription }
        if speakerStatus == "Preparing speaker model…" {
            speakerTask?.cancel()
        } else {
            await speakerTask?.value
        }
        await liveTask?.value
        if !speakerTurns.isEmpty {
            let path = root.appendingPathComponent(capture.id).appendingPathComponent("live-speakers.json")
            try? JSONEncoder().encode(SpeakerResult(profile: .microphone, turns: speakerTurns)).write(to: path, options: .atomic)
        }
        let completed = self.capture ?? capture
        capture = completed
        capture.duration = audio.duration
        capture.status = capture.capture_error == nil ? "completed" : "interrupted"
        defer {
            self.capture = nil
            self.audio = nil
            self.engine = nil
            liveTask = nil
            speakerTask = nil
            speakerStatus = nil
            speakerTurns = []
            speakerPreview = LiveSpeakerPreview()
            loadingLive = false
            onChange()
        }
        try capture.save(to: root.appendingPathComponent(capture.id))
        await onSaved(capture.id)
        return capture.id
    }

    private func readyManager(from model: URL) async throws -> StreamingNemotronMultilingualAsrManager {
        if let preparedManager, managerURL == model { return preparedManager }
        if let modelLoadTask, managerURL == model { return try await modelLoadTask.value }
        // File decoding always uses the standard model, even when the microphone uses 560 ms.
        if model != liveModel {
            let manager = StreamingNemotronMultilingualAsrManager()
            try await manager.loadModels(from: model)
            return manager
        }
        preparedManager = nil
        managerURL = model
        let task = Task {
            let manager = StreamingNemotronMultilingualAsrManager()
            try await manager.loadModels(from: model)
            return manager
        }
        modelLoadTask = task
        onChange()
        defer {
            modelLoadTask = nil
            onChange()
        }
        do {
            let manager = try await task.value
            if liveEnabled { preparedManager = manager }
            return manager
        } catch {
            if model == quickDirectory {
                quickEnabled = false
                defaults.set(false, forKey: "quickLive")
            } else if cachedModel == model {
                try? FileManager.default.removeItem(at: modelLocation)
            }
            throw error
        }
    }

    private func runLive(model: URL, language: RecordingLanguage, stream: AsyncThrowingStream<[Float], Error>,
                         directory: URL) async {
        let output = directory.appendingPathComponent("live.txt")
        var sessionManager: StreamingNemotronMultilingualAsrManager?
        do {
            let manager: StreamingNemotronMultilingualAsrManager
            do {
                manager = try await readyManager(from: model)
            } catch {
                guard model == quickDirectory, let fallback = cachedModel else { throw error }
                manager = try await readyManager(from: fallback)
            }
            sessionManager = manager
            await manager.setLanguage(language.locale)
            await manager.reset()
            loadingLive = false
            onChange()
            var tokenCount = 0
            var savedPreview = ""
            var lastSave = ContinuousClock.now.advanced(by: .seconds(-4))
            for try await chunk in stream {
                _ = try await manager.process(samples: chunk)
                let timings = await manager.getTokenTimings()
                // Normal decoding and blank-span rescue both add timed tokens. Poll the
                // accumulator so the live text can appear while rescue is still pending.
                if timings.count != tokenCount {
                    tokenCount = timings.count
                    partial = await manager.getPartialTranscript()
                    if speakerTask != nil {
                        speakerPreview.updateText(partial, timings: timings, turns: speakerTurns)
                    }
                    onChange()
                }
                if partial != savedPreview, lastSave.duration(to: .now) >= .seconds(4) {
                    try partial.write(to: output, atomically: true, encoding: .utf8)
                    savedPreview = partial
                    lastSave = .now
                }
            }
            let (text, timings) = try await manager.finishWithTokenTimings()
            partial = text
            if !partial.isEmpty {
                try partial.write(to: output, atomically: true, encoding: .utf8)
                try? Self.saveLiveTimings(timings, in: directory)
            }
        } catch {
            audio?.stopLive()
            loadingLive = false
            capture?.live_error = error.localizedDescription
            if let sessionManager {
                let recovered = await sessionManager.getPartialTranscript()
                if !recovered.isEmpty {
                    partial = recovered
                    try? recovered.write(to: output, atomically: true, encoding: .utf8)
                    let timings = await sessionManager.getTokenTimings()
                    try? Self.saveLiveTimings(timings, in: directory)
                }
            }
            onChange()
        }
    }

    private static func saveLiveTimings(_ timings: [TokenTiming], in directory: URL) throws {
        let words = buildWordTimings(from: timings)
        try JSONEncoder().encode(words).write(to: directory.appendingPathComponent("live-words.json"), options: .atomic)
    }
}
