import Foundation
import Vision

let paths = Array(CommandLine.arguments.dropFirst())
if paths.isEmpty {
    exit(0)
}

var results = Array(repeating: [String](), count: paths.count)
let lock = NSLock()
let queue = OperationQueue()
queue.maxConcurrentOperationCount = min(6, max(2, ProcessInfo.processInfo.activeProcessorCount))

for (idx, path) in paths.enumerated() {
    queue.addOperation {
        let url = URL(fileURLWithPath: path)
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.usesLanguageCorrection = false
        let handler = VNImageRequestHandler(url: url, options: [:])
        var lines: [String] = []
        do {
            try handler.perform([req])
            lines = (req.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        } catch {
            lines = []
        }
        lock.lock()
        results[idx] = lines
        lock.unlock()
    }
}

queue.waitUntilAllOperationsAreFinished()

for (idx, path) in paths.enumerated() {
    let payload: [String: Any] = ["path": path, "lines": results[idx]]
    if let json = try? JSONSerialization.data(withJSONObject: payload),
       let str = String(data: json, encoding: .utf8) {
        print(str)
    }
}
