import Foundation
import Vision

// One bottom-left nameplate per second from FFmpeg, in playback order.
let width = 640, height = 154
let input = FileHandle.standardInput
let request = VNRecognizeTextRequest()
request.recognitionLanguages = ["ja-JP", "en-US"]
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
request.minimumTextHeight = 0.15
var second = 0
while true {
    let data = input.readData(ofLength: width * height)
    if data.isEmpty { break }
    guard data.count == width * height else { exit(1) }
    try autoreleasepool {
        let image = CGImage(width: width, height: height, bitsPerComponent: 8,
            bitsPerPixel: 8, bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
            bitmapInfo: [], provider: CGDataProvider(data: data as CFData)!,
            decode: nil, shouldInterpolate: false, intent: .defaultIntent)!
        try VNImageRequestHandler(cgImage: image).perform([request])
        let names = (request.results ?? []).filter {
            $0.boundingBox.minX < 0.10 && $0.boundingBox.midY > 0.28 && $0.boundingBox.midY < 0.75
        }
        if names.count == 1, let name = names.first?.topCandidates(1).first {
            print(second, name.string)
        }
    }
    second += 1
}
