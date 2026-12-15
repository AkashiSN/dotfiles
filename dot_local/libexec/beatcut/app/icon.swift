// beatcut.app のアイコンの元画像（1024×1024 の PNG）を描く。
// 角丸の暗い背景の上に、SF Symbols の波形（waveform）を開始画面のアクセント色で描く。
// 使い方: swiftc icon.swift -o icon && ./icon <出力.png>
import AppKit

let size: CGFloat = 1024
// macOS のアイコンの格子: 1024 の中に 824 の角丸四角を置き、周りは影の余白にする
let inset: CGFloat = 100
let radius: CGFloat = 185
// 開始画面の暗い配色（--bg #161616 / --card #1f1f1f / --acc #fb923c）
let top = NSColor(srgbRed: 0x2a / 255, green: 0x2a / 255, blue: 0x2a / 255, alpha: 1)
let bottom = NSColor(srgbRed: 0x16 / 255, green: 0x16 / 255, blue: 0x16 / 255, alpha: 1)
let accent = NSColor(srgbRed: 0xfb / 255, green: 0x92 / 255, blue: 0x3c / 255, alpha: 1)

guard CommandLine.arguments.count == 2 else {
	FileHandle.standardError.write("使い方: icon <出力.png>\n".data(using: .utf8)!)
	exit(2)
}
let out = URL(fileURLWithPath: CommandLine.arguments[1])

guard let rep = NSBitmapImageRep(
	bitmapDataPlanes: nil, pixelsWide: Int(size), pixelsHigh: Int(size), bitsPerSample: 8,
	samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
	bytesPerRow: 0, bitsPerPixel: 0)
else { exit(1) }
rep.size = NSSize(width: size, height: size)

NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)

let rect = NSRect(x: inset, y: inset, width: size - inset * 2, height: size - inset * 2)
let shape = NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)

// 下に落ちる薄い影
NSGraphicsContext.saveGraphicsState()
let shadow = NSShadow()
shadow.shadowColor = NSColor.black.withAlphaComponent(0.35)
shadow.shadowBlurRadius = 28
shadow.shadowOffset = NSSize(width: 0, height: -12)
shadow.set()
bottom.setFill()
shape.fill()
NSGraphicsContext.restoreGraphicsState()

NSGradient(starting: top, ending: bottom)?.draw(in: shape, angle: -90)

// 波形の記号を背景の幅の 6 割ほどで中央に置く
let config = NSImage.SymbolConfiguration(pointSize: 420, weight: .semibold)
	.applying(NSImage.SymbolConfiguration(paletteColors: [accent]))
guard let symbol = NSImage(systemSymbolName: "waveform", accessibilityDescription: nil)?
	.withSymbolConfiguration(config)
else {
	FileHandle.standardError.write("SF Symbols の waveform を読めませんでした\n".data(using: .utf8)!)
	exit(1)
}
let s = symbol.size
let scale = (rect.width * 0.62) / s.width
let w = s.width * scale, h = s.height * scale
symbol.draw(in: NSRect(x: (size - w) / 2, y: (size - h) / 2, width: w, height: h))

NSGraphicsContext.restoreGraphicsState()

guard let png = rep.representation(using: .png, properties: [:]) else { exit(1) }
try png.write(to: out)
