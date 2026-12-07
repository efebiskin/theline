import Foundation

/// What the computer shows once, as text or a QR code: relay URL, certificate pin, phone room, phone key and a
/// one-use invite. Two forms are accepted: the bare `LINEPHONE1-...` text and `theline://pair/LINEPHONE1-...`
/// (the QR form, so the iPhone Camera hands it to this app and never to a web search).
/// The phone key is never logged or printed by this package; `description` leaves it out.
public struct PairingPayload: Equatable, CustomStringConvertible {
    public static let prefix = "LINEPHONE1-"
    public static let urlPrefix = "theline://pair/"

    public let relay: URL
    public let host: String
    public let port: Int
    public let pin: Data          // 16 bytes: the first half of SHA-256(certificate DER); all zero = plain http, loopback only
    public let room: String       // the phone room's relay room (relay.py ROOM_ID: r_ + 16 hex)
    public let phoneRoom: String  // derive(key).roomID, checked here
    public let key: Data          // 32 bytes: the phone key (never the machines' room key)
    public let invite: String     // 20 hex, one use
    public let expires: Double?

    public var isPlain: Bool { pin == Data(count: 16) }

    public var description: String {
        "PairingPayload(relay: \(relay.absoluteString), room: \(room), phoneRoom: \(phoneRoom), key: <hidden>, invite: <hidden>)"
    }

    public enum Problem: Error, Equatable {
        case notAPayload, badEncoding, badField(String), plainAwayFromThisComputer, roomMismatch
    }

    public static func parse(_ text: String) throws -> PairingPayload {
        var s = String(text.unicodeScalars.filter { !CharacterSet.whitespacesAndNewlines.contains($0) })
        if s.lowercased().hasPrefix(urlPrefix) { s = String(s.dropFirst(urlPrefix.count)) }
        guard s.hasPrefix(prefix) else { throw Problem.notAPayload }
        s = String(s.dropFirst(prefix.count))
        guard let raw = Hex.base64URL(s),
              let any = try? JSONSerialization.jsonObject(with: raw),
              let d = any as? [String: Any] else { throw Problem.badEncoding }
        guard (d["v"] as? Int) == 1 else { throw Problem.badField("v") }
        guard let rs = d["relay"] as? String, let u = URL(string: rs), let scheme = u.scheme,
              scheme == "https" || scheme == "http", let host = u.host, !host.isEmpty else { throw Problem.badField("relay") }
        guard let pinHex = d["pin"] as? String, let pin = Hex.decode(pinHex), pin.count == 16 else { throw Problem.badField("pin") }
        guard let keyHex = d["key"] as? String, let key = Hex.decode(keyHex), key.count == 32 else { throw Problem.badField("key") }
        // relay.py's ROOM_ID: "r_" and 16 hex
        guard let room = d["room"] as? String, room.count == 18, room.hasPrefix("r_"), Hex.isHex(String(room.dropFirst(2))) else {
            throw Problem.badField("room")
        }
        guard let pr = d["phone_room"] as? String else { throw Problem.badField("phone_room") }
        guard let inv = d["invite"] as? String, Hex.isHex(inv), inv.count == 20 else { throw Problem.badField("invite") }
        let plain = pin == Data(count: 16)
        // The same rule as relay_sync.Wire: no pin (plain http) only for a relay on this very device.
        if plain != (scheme == "http") { throw Problem.badField("relay") }
        if plain && !Hex.isLoopback(host) { throw Problem.plainAwayFromThisComputer }
        let keys = PhoneKeys(phoneKey: key)
        guard keys.roomID == pr else { throw Problem.roomMismatch }
        let port = u.port ?? (scheme == "https" ? 443 : 80)
        return PairingPayload(relay: u, host: host, port: port, pin: pin, room: room, phoneRoom: pr, key: key,
                              invite: inv, expires: (d["expires"] as? NSNumber)?.doubleValue)
    }
}

enum Hex {
    static func decode(_ s: String) -> Data? {
        guard s.count % 2 == 0, isHex(s) else { return nil }
        var out = Data(capacity: s.count / 2)
        var i = s.startIndex
        while i < s.endIndex {
            let j = s.index(i, offsetBy: 2)
            guard let b = UInt8(s[i..<j], radix: 16) else { return nil }
            out.append(b)
            i = j
        }
        return out
    }

    static func encode(_ d: Data) -> String { d.map { String(format: "%02x", $0) }.joined() }

    static func isHex(_ s: String) -> Bool {
        !s.isEmpty && s.unicodeScalars.allSatisfy { ("0"..."9").contains($0) || ("a"..."f").contains($0) }
    }

    static func base64URL(_ s: String) -> Data? {
        var b = s.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        b += String(repeating: "=", count: (4 - b.count % 4) % 4)
        return Data(base64Encoded: b)
    }

    static func isLoopback(_ host: String) -> Bool { ["127.0.0.1", "localhost", "::1", "[::1]"].contains(host) }
}
