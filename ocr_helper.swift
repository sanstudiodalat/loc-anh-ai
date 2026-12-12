import Foundation
import Vision

for arg in CommandLine.arguments.dropFirst() {
    let url = URL(fileURLWithPath: arg)
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    let handler = VNImageRequestHandler(url: url, options: [:])
    do {
        try handler.perform([req])
        let lines = (req.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        let payload: [String: Any] = ["path": arg, "lines": lines]
        if let json = try? JSONSerialization.data(withJSONObject: payload),
           let str = String(data: json, encoding: .utf8) {
            print(str)
        }
    } catch {
        let payload: [String: Any] = ["path": arg, "lines": []]
        if let json = try? JSONSerialization.data(withJSONObject: payload),
           let str = String(data: json, encoding: .utf8) {
            print(str)
        }
    }
}
