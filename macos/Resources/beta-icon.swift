import AppKit

let input = URL(fileURLWithPath: CommandLine.arguments[1])
let output = URL(fileURLWithPath: CommandLine.arguments[2])
let original = NSImage(contentsOf: input)!
let canvas = NSSize(width: 1024, height: 1024)
let image = NSImage(size: canvas, flipped: false) { bounds in
    original.draw(in: bounds)
    let badge = NSRect(x: 220, y: 120, width: 584, height: 230)
    let shape = NSBezierPath(roundedRect: badge, xRadius: 64, yRadius: 64)
    NSColor(calibratedRed: 0.13, green: 0.08, blue: 0.05, alpha: 1).setFill()
    shape.fill()
    NSColor(calibratedRed: 1, green: 0.78, blue: 0.37, alpha: 1).setStroke()
    shape.lineWidth = 12
    shape.stroke()
    let title = NSAttributedString(string: "BETA", attributes: [
        .font: NSFont.systemFont(ofSize: 158, weight: .black),
        .foregroundColor: NSColor(calibratedRed: 1, green: 0.86, blue: 0.59, alpha: 1),
    ])
    let size = title.size()
    title.draw(at: NSPoint(x: badge.midX - size.width / 2, y: badge.midY - size.height / 2))
    return true
}
let bitmap = NSBitmapImageRep(data: image.tiffRepresentation!)!
try bitmap.representation(using: .png, properties: [:])!.write(to: output)
