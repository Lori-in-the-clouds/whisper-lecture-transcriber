@preconcurrency import AVFoundation
import Darwin
import FluidAudio
import Foundation

enum DiarizationCommand {
    static func run(audioPath: String?, available: Bool, streaming: Bool) -> Never {
        guard available else {
            fail("Speaker detection requires macOS 15 or later.")
        }
        guard let audioPath, audioPath.hasPrefix("/") else {
            fail("Speaker detection needs an absolute path to the audio file.")
        }
        let audio = URL(fileURLWithPath: audioPath)
        guard (try? audio.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true else {
            fail("Could not open the audio for speaker detection.")
        }

        // Keep the worker's stdout reserved for one JSON reply even if the ML
        // runtime writes diagnostic messages to its normal standard output.
        let replyDescriptor = dup(STDOUT_FILENO)
        guard replyDescriptor >= 0, dup2(STDERR_FILENO, STDOUT_FILENO) >= 0 else {
            fail("Could not open the speaker detection output.")
        }
        Task.detached(priority: .utility) {
            do {
                let offline = ProcessInfo.processInfo.environment["HF_HUB_OFFLINE"]?.lowercased()
                ModelHub.offlineMode = ["1", "on", "yes", "true"].contains(offline ?? "")
                let turns = try await analyzeFile(audio, streaming: streaming)
                let data = try JSONEncoder().encode(SpeakerResult(profile: .file, turns: turns))
                let reply = FileHandle(fileDescriptor: replyDescriptor, closeOnDealloc: true)
                try reply.write(contentsOf: data)
                try reply.close()
                exit(EXIT_SUCCESS)
            } catch {
                fail("Speaker detection failed: \(error.localizedDescription)")
            }
        }
        dispatchMain()
    }

    private static func analyzeFile(_ audio: URL, streaming: Bool) async throws -> [LiveSpeakerTurn] {
        let file = try AVAudioFile(forReading: audio)
        guard file.length > 0, file.processingFormat.sampleRate == 16_000,
              file.processingFormat.channelCount == 1,
              let buffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: 64_000)
        else { throw CocoaError(.fileReadCorruptFile) }
        let models = try await SpeakerProfile.file.prepare()
        let reporter = ImportReporter()
        reportProgress(5)
        let chunks = AsyncThrowingStream<[Float], Error>(unfolding: {
            guard file.framePosition < file.length else { return nil }
            await reporter.progress(5 + Int(93 * file.framePosition / file.length))
            try file.read(into: buffer)
            guard buffer.frameLength > 0, let samples = buffer.floatChannelData?[0] else {
                throw CocoaError(.fileReadCorruptFile)
            }
            return Array(UnsafeBufferPointer(start: samples, count: Int(buffer.frameLength)))
        })
        let result = try await LiveDiarization.run(chunks, profile: .file, models: models, ready: {}, update: { turns in
            if streaming { await reporter.send(turns) }
        })
        reportProgress(100)
        return result
    }

    private actor ImportReporter {
        var lastSent: ContinuousClock.Instant?

        var percent = 5

        func progress(_ value: Int) {
            guard value > percent else { return }
            percent = value
            reportProgress(value)
        }

        func send(_ turns: [LiveSpeakerTurn]) {
            if let lastSent, lastSent.duration(to: .now) < .milliseconds(350) { return }
            lastSent = .now
            guard let json = try? JSONEncoder().encode(turns) else { return }
            var message = Data("TRANSCRIBO_DIARIZATION_TURNS=".utf8)
            message.append(json)
            message.append(10)
            try? FileHandle.standardError.write(contentsOf: message)
        }
    }

    private static func reportProgress(_ value: Int) {
        try? FileHandle.standardError.write(contentsOf: Data("TRANSCRIBO_DIARIZATION_PROGRESS=\(value)\n".utf8))
    }

    private static func fail(_ message: String) -> Never {
        try? FileHandle.standardError.write(contentsOf: Data((message + "\n").utf8))
        exit(EXIT_FAILURE)
    }
}
