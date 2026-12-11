import Foundation
import FluidAudio

struct LiveSpeakerTurn: Codable, Sendable {
    let start: Double
    var end: Double
    let speaker: String
}

struct SpeakerResult: Encodable {
    let profile: SpeakerProfile
    let turns: [LiveSpeakerTurn]
}

enum SpeakerProfile: String, Encodable, Sendable {
    case microphone = "Low"
    case file = "Fast32"

    var config: Nemotron3Config { self == .microphone ? .low : .fast32 }

    var installed: Bool {
        let fm = FileManager.default
        let folder = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("FluidAudio/Models").appendingPathComponent(Repo.nemotron3Diarization.folderName)
        let marker = folder.appendingPathComponent(ModelNames.Nemotron3.weightsVersionFile)
        let version = try? String(contentsOf: marker, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
        let bundle = folder.appendingPathComponent(config.hubSubdirectory).appendingPathComponent(config.modelFileName)
        return version == ModelNames.Nemotron3.weightsVersion
            && fm.fileExists(atPath: bundle.appendingPathComponent("coremldata.bin").path)
            && fm.fileExists(atPath: folder.appendingPathComponent(ModelNames.Nemotron3.silenceEmbeddingFile).path)
    }

    func prepare() async throws -> Nemotron3Models {
        try await Nemotron3Models.loadFromHuggingFace(config: config)
    }
}

enum LiveDiarization {

    @discardableResult
    static func run(
        _ audio: AsyncThrowingStream<[Float], Error>,
        profile: SpeakerProfile, models: Nemotron3Models,
        ready: @Sendable () async -> Void,
        update: @Sendable ([LiveSpeakerTurn]) async -> Void
    ) async throws -> [LiveSpeakerTurn] {
        try Task.checkCancellation()
        let diarizer = Nemotron3Diarizer(config: profile.config, models: models)
        var frame = 0
        var turns: [LiveSpeakerTurn] = []
        var numbers: [Int: String] = [:]
        var lastTurn: [Int: Int] = [:]

        @discardableResult
        func append(_ chunks: [Nemotron3ChunkResult]) -> Bool {
            var changed = false
            for chunk in chunks {
                let segments = Nemotron3Diarizer.segments(
                    probabilities: chunk.probabilities, frameCount: chunk.frameCount,
                    numSpeakers: chunk.numSpeakers, minDurationSeconds: 0.06
                )
                for segment in segments {
                    changed = true
                    let slot = segment.speakerIndex
                    let start = Double(frame) / 100 + Double(segment.startSeconds)
                    let end = Double(frame) / 100 + Double(segment.endSeconds)
                    if let latest = lastTurn[slot], start - turns[latest].end < 0.04 {
                        turns[latest].end = end
                    } else {
                        let number = numbers[slot] ?? String(numbers.count + 1)
                        numbers[slot] = number
                        lastTurn[slot] = turns.count
                        turns.append(.init(start: start, end: end, speaker: number))
                    }
                }
                frame += chunk.frameCount
            }
            return changed
        }

        await ready()
        for try await chunk in audio {
            try Task.checkCancellation()
            diarizer.appendAudio(chunk)
            if append(try diarizer.processBufferedAudio()) {
                await update(turns)
            }
        }
        if append(try diarizer.finishStream()) { await update(turns) }
        return turns
    }

    static func presentation(text: String, words: [WordTiming], turns: [LiveSpeakerTurn], offset: Int = 0)
        -> (cues: [[String: Any]], speakers: [String: String])
    {
        guard !text.isEmpty, !words.isEmpty, !turns.isEmpty else { return ([], [:]) }
        var tokens: [(text: String, from: Int, to: Int)] = []
        var offset = offset
        for word in text.unicodeScalars.split(omittingEmptySubsequences: false,
                                               whereSeparator: { CharacterSet.whitespacesAndNewlines.contains($0) }) {
            if !word.isEmpty {
                tokens.append((key(String(word)), offset, offset + word.count))
            }
            offset += word.count + 1
        }
        var cues: [[String: Any]] = []
        var speakers: [String: String] = [:]
        var tokenIndex = 0
        var turnIndex = 0
        var previousEnd = 0.0
        var shortGap: (from: Int, to: Int, end: Double)?
        for word in words {
            let wordKey = key(word.word)
            guard !wordKey.isEmpty,
                  let match = (tokenIndex..<min(tokens.count, tokenIndex + 5)).first(where: { tokens[$0].text == wordKey })
            else { continue }
            let token = tokens[match]
            tokenIndex = match + 1
            while turnIndex < turns.count && turns[turnIndex].end <= word.startTime { turnIndex += 1 }
            var overlaps: [String: Double] = [:]
            for turn in turns[turnIndex...].prefix(while: { $0.start < word.endTime }) {
                let length = min(turn.end, word.endTime) - max(turn.start, word.startTime)
                if length > 0 { overlaps[turn.speaker, default: 0] += length }
            }
            let ranked = overlaps.sorted { $0.value == $1.value ? $0.key < $1.key : $0.value > $1.value }
            guard let best = ranked.first, best.value >= (word.endTime - word.startTime) * 0.5 else {
                // Only bridge one short unvoiced word between two confident
                // labels. Never guess across a pause, overlap or change of voice.
                if ranked.isEmpty, word.endTime - word.startTime <= 0.30,
                   word.startTime - previousEnd <= 0.20, shortGap == nil {
                    shortGap = (token.from, token.to, word.endTime)
                } else {
                    shortGap = nil
                }
                continue
            }
            let competing = ranked.dropFirst().first?.value ?? 0
            let start = max(previousEnd, word.startTime)
            let end = max(start + 0.001, word.endTime)
            var cue: [String: Any] = ["from": token.from, "to": token.to, "start": start, "end": end]
            if competing < 0.75 * best.value, let number = Int(best.key) {
                cue["speaker"] = number
                speakers[best.key] = "Speaker \(number)"
            }
            if competing >= 0.25 * best.value { cue["uncertain"] = true }
            if let gap = shortGap, let last = cues.last, let to = last["to"] as? Int,
               gap.from - to <= 1, token.from - gap.to <= 1, start - gap.end <= 0.20,
               let speaker = last["speaker"] as? Int, cue["speaker"] as? Int == speaker,
               last["uncertain"] == nil, cue["uncertain"] == nil {
                cues[cues.count - 1]["to"] = gap.to
                cues[cues.count - 1]["end"] = gap.end
            }
            shortGap = nil
            if let last = cues.last, let to = last["to"] as? Int, token.from - to <= 1,
               last["speaker"] as? Int == cue["speaker"] as? Int,
               last["uncertain"] as? Bool == cue["uncertain"] as? Bool,
               start - previousEnd < 0.75, let firstTime = last["start"] as? Double, end - firstTime < 4 {
                cues[cues.count - 1]["to"] = token.to
                cues[cues.count - 1]["end"] = end
            } else {
                cues.append(cue)
            }
            previousEnd = end
        }
        return (cues, speakers)
    }

    private static func key(_ word: String) -> String {
        String(word.lowercased().precomposedStringWithCompatibilityMapping.unicodeScalars.filter {
            CharacterSet.alphanumerics.contains($0)
        })
    }
}

/// Keep older labels fixed while ASR and speaker detection catch up independently.
/// The full, original timings are still used when the recording is saved.
struct LiveSpeakerPreview {
    private var prefix = ""
    private var offset = 0
    private var tokenStart = 0
    private var turnStart = 0
    private var words: [WordTiming] = []
    private var stable: [[String: Any]] = []
    private var recent: [[String: Any]] = []
    private(set) var speakers: [String: String] = [:]
    var cues: [[String: Any]] { stable + recent }

    mutating func updateText(_ text: String, timings: [TokenTiming], turns: [LiveSpeakerTurn]) {
        if timings.count <= tokenStart || !text.utf8.starts(with: prefix.utf8) {
            self = LiveSpeakerPreview()
        }
        // Move only to a whole word confirmed by both streams. Leave room for
        // delayed tokens from Nemotron's blank-span recovery and for overlaps.
        let cutoff = min(timings.last?.endTime ?? 0, turns.last?.end ?? 0) - 20
        if let index = recent.lastIndex(where: { ($0["start"] as? Double ?? .infinity) < cutoff }),
           index > 0, let start = recent[index]["start"] as? Double,
           let boundary = recent[index]["from"] as? Int,
           let next = timings[tokenStart...].firstIndex(where: {
               $0.startTime == start && ($0.token.hasPrefix("▁") || $0.token.hasPrefix(" "))
           }) {
            prefix = String(text.unicodeScalars.prefix(boundary))
            offset = boundary
            tokenStart = next
            while turnStart < turns.count && turns[turnStart].end <= start { turnStart += 1 }
            for cue in recent.prefix(index) {
                // In the live view only speaker changes require separate spans.
                if let last = stable.last, let to = last["to"] as? Int,
                   let from = cue["from"] as? Int, from - to <= 1,
                   last["speaker"] as? Int == cue["speaker"] as? Int,
                   last["uncertain"] as? Bool == cue["uncertain"] as? Bool {
                    stable[stable.count - 1]["to"] = cue["to"]
                    stable[stable.count - 1]["end"] = cue["end"]
                } else {
                    stable.append(cue)
                }
            }
        }
        words = buildWordTimings(from: Array(timings[tokenStart...]))
        updateTurns(turns, text: text)
    }

    @discardableResult
    mutating func updateTurns(_ turns: [LiveSpeakerTurn], text: String) -> Bool {
        guard !words.isEmpty, !turns.isEmpty else { return false }
        let tail = String(decoding: text.utf8.dropFirst(prefix.utf8.count), as: UTF8.self)
        let result = LiveDiarization.presentation(text: tail, words: words, turns: Array(turns[turnStart...]), offset: offset)
        guard !NSArray(array: recent).isEqual(to: result.cues) else { return false }
        recent = result.cues
        speakers.merge(result.speakers) { _, latest in latest }
        return true
    }
}
