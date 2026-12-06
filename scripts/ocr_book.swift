import Foundation
import AppKit
import PDFKit
import Vision

guard CommandLine.arguments.count == 5,
      let start = Int(CommandLine.arguments[3]),
      let end = Int(CommandLine.arguments[4]),
      let document = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])) else {
    fputs("Usage: swift ocr_book.swift input.pdf output.jsonl start end\n", stderr)
    exit(2)
}

let output = URL(fileURLWithPath: CommandLine.arguments[2])
let staging = output.appendingPathExtension("partial")
FileManager.default.createFile(atPath: staging.path, contents: nil)
let stream = try FileHandle(forWritingTo: staging)
defer { try? stream.close() }
print("PDF pages: \(document.pageCount)", to: &stderrStream)
var failures: [Int] = []

for number in max(1, start)...min(document.pageCount, end) {
    autoreleasepool {
        guard let page = document.page(at: number - 1) else { return }
        var lines: [String] = []
        if let embedded = page.string, embedded.trimmingCharacters(in: .whitespacesAndNewlines).count > 100 {
            lines = embedded.components(separatedBy: .newlines).filter { !$0.isEmpty }
        } else {
            let bounds = page.bounds(for: .cropBox)
            let width = 1700.0
            let size = NSSize(width: width, height: width * bounds.height / bounds.width)
            let thumbnail = page.thumbnail(of: size, for: .cropBox)
            if let image = thumbnail.cgImage(forProposedRect: nil, context: nil, hints: nil) {
                let request = VNRecognizeTextRequest()
                request.recognitionLevel = .accurate
                request.recognitionLanguages = ["zh-Hans"]
                request.usesLanguageCorrection = true
                do {
                    try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
                    let observations = (request.results ?? []).sorted {
                        abs($0.boundingBox.midY - $1.boundingBox.midY) > 0.016
                            ? $0.boundingBox.midY > $1.boundingBox.midY
                            : $0.boundingBox.minX < $1.boundingBox.minX
                    }
                    lines = observations.compactMap { $0.topCandidates(1).first?.string }
                } catch {
                    let ns = error as NSError
                    failures.append(number)
                    fputs("OCR page \(number): \(ns.domain) \(ns.code) \(ns.userInfo) image=\(image.width)x\(image.height)\n", stderr)
                }
            }
        }
        let record: [String: Any] = ["pdf_page": number, "book_page": page.label ?? "", "lines": lines]
        if let data = try? JSONSerialization.data(withJSONObject: record),
           let newline = "\n".data(using: .utf8) {
            stream.write(data)
            stream.write(newline)
        }
        if number % 10 == 0 || number == end { fputs("OCR \(number)/\(end)\n", stderr) }
    }
    if !failures.isEmpty { break }
}
try stream.close()
if !failures.isEmpty {
    try? FileManager.default.removeItem(at: staging)
    fputs("OCR failed on \(failures.count) pages; no index written.\n", stderr)
    exit(1)
}
try FileManager.default.moveItem(at: staging, to: output)

struct ErrorStream: TextOutputStream {
    mutating func write(_ string: String) { fputs(string, stderr) }
}
var stderrStream = ErrorStream()
