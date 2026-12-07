import AppKit
import SwiftUI

/// Client icons for the menu. The SVG files are the repository's icons/ folder
/// (licences in icons/NOTICE.md), copied into the app's Resources/icons by
/// macos/build.sh. Nothing is fetched from the internet. The server decides
/// which file a client uses (client_names.py) and sends its name in the summary.
@MainActor
enum ClientIcons {
    static let fallback = "unknown"
    private static var cache: [String: NSImage] = [:]

    /// A 16 pt template image (macOS tints it for the menu), or nil when the
    /// file is not in the bundle or cannot be read as an image.
    static func image(_ stem: String?) -> NSImage? {
        let name = (stem?.isEmpty == false) ? stem! : fallback
        if let hit = cache[name] { return hit }
        guard let img = load(name) ?? (name == fallback ? nil : load(fallback)) else { return nil }
        cache[name] = img
        return img
    }

    private static func load(_ name: String) -> NSImage? {
        // Only a plain lowercase name from the server ever reaches the file system.
        guard name.range(of: "^[a-z0-9-]{1,32}$", options: .regularExpression) != nil,
              let url = Bundle.main.url(forResource: name, withExtension: "svg", subdirectory: "icons"),
              let img = NSImage(contentsOf: url), img.size.width > 0, img.size.height > 0 else { return nil }
        img.size = NSSize(width: 16, height: 16)
        img.isTemplate = true
        return img
    }
}

/// "<icon> Name   value" as one menu line. With no icon from the server (an older
/// server) or none that loads, it is plain text.
struct ClientLine: View {
    let text: String
    let icon: String?

    var body: some View {
        if let stem = icon, let img = ClientIcons.image(stem) {
            Label { Text(text) } icon: { Image(nsImage: img) }
        } else {
            Text(text)
        }
    }
}
