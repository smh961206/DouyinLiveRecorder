import Foundation
import AppKit
import PDFKit

guard CommandLine.arguments.count >= 4,
      let document = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])) else { exit(2) }
let directory = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
for argument in CommandLine.arguments.dropFirst(3) {
    guard let number = Int(argument), let page = document.page(at: number - 1) else { continue }
    let bounds = page.bounds(for: .cropBox)
    let image = page.thumbnail(of: NSSize(width: 1100, height: 1100 * bounds.height / bounds.width), for: .cropBox)
    if let tiff = image.tiffRepresentation,
       let rep = NSBitmapImageRep(data: tiff),
       let png = rep.representation(using: .png, properties: [:]) {
        try png.write(to: directory.appendingPathComponent("page-\(number).png"))
    }
    print("\(number): label=\(page.label ?? "") text=\(page.string?.count ?? 0)")
}
