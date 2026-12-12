import Foundation
import ImageIO
import Vision

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
let languages = try request.supportedRecognitionLanguages()
request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"].filter { languages.contains($0) }
guard request.recognitionLanguages.contains("zh-Hans") else {
    fputs("Apple Vision does not support Simplified Chinese on this macOS version.\n", stderr)
    exit(1)
}

struct Reading: Encodable {
    let box: [[Double]]
    let text: String
    let confidence: Float
}

let encoder = JSONEncoder()
print("ready")
fflush(stdout)
while let line = readLine() {
    autoreleasepool {
        do {
            guard let data = Data(base64Encoded: line),
                  let image = CGImageSourceCreateWithData(data as CFData, nil),
                  let frame = CGImageSourceCreateImageAtIndex(image, 0, nil) else {
                throw CocoaError(.fileReadCorruptFile)
            }
            try VNImageRequestHandler(cgImage: frame, orientation: .up).perform([request])
            let results = (request.results ?? []).compactMap { observation -> Reading? in
                guard let candidate = observation.topCandidates(1).first else { return nil }
                let box = observation.boundingBox
                let left = box.minX * Double(frame.width)
                let right = box.maxX * Double(frame.width)
                let top = (1 - box.maxY) * Double(frame.height)
                let bottom = (1 - box.minY) * Double(frame.height)
                return Reading(box: [[left, top], [right, top], [right, bottom], [left, bottom]],
                               text: candidate.string, confidence: candidate.confidence)
            }
            print(String(decoding: try encoder.encode(results), as: UTF8.self))
        } catch {
            print("error")
            fputs("Apple Vision: \(error.localizedDescription)\n", stderr)
        }
        fflush(stdout)
    }
}
