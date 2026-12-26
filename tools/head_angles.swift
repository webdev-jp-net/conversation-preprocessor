import Foundation
import Vision
let width = 960, height = 540
let request = VNDetectFaceRectanglesRequest()
var frame = 0
while true {
    let data = FileHandle.standardInput.readData(ofLength: width * height)
    if data.isEmpty { break }
    guard data.count == width * height else { exit(2) }
    try autoreleasepool {
        let image = CGImage(width:width,height:height,bitsPerComponent:8,bitsPerPixel:8,bytesPerRow:width,space:CGColorSpaceCreateDeviceGray(),bitmapInfo:[],provider:CGDataProvider(data:data as CFData)!,decode:nil,shouldInterpolate:false,intent:.defaultIntent)!
        try VNImageRequestHandler(cgImage:image).perform([request])
        for face in request.results ?? [] {
            if let pitch = face.pitch { print(frame,face.boundingBox.midX,face.boundingBox.midY,pitch.doubleValue * 180 / .pi) }
        }
    }
    frame += 1
}
fputs("frames=\(frame)\n",stderr)
