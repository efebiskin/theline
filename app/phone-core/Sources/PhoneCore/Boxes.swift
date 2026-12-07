import CryptoKit
import Foundation

/// The phone room's keys, from the phone key: the same HKDF-SHA256 as phone_bridge.derive (salt "the-line/phone/v1",
/// never the room key's salt).
public struct PhoneKeys {
    public static let salt = Data("the-line/phone/v1".utf8)
    let enc: SymmetricKey
    public let roomID: String   // 16 bytes, hex: goes into every box's AAD

    public init(phoneKey: Data) {
        let ikm = SymmetricKey(data: phoneKey)
        enc = HKDF<SHA256>.deriveKey(inputKeyMaterial: ikm, salt: PhoneKeys.salt, info: Data("enc".utf8), outputByteCount: 32)
        let rid = HKDF<SHA256>.deriveKey(inputKeyMaterial: ikm, salt: PhoneKeys.salt, info: Data("room-id".utf8), outputByteCount: 16)
        roomID = rid.withUnsafeBytes { Hex.encode(Data($0)) }
    }
}

/// Which way a box goes. A box the computer sealed ("out") never opens as a command ("in"), and the other way round.
public enum Direction: String { case out, `in` }

public enum Box {
    /// phone_bridge.aad: "the-line-phone|<direction>|<room_id>|<event_id>|<sender>"
    public static func aad(_ keys: PhoneKeys, _ dir: Direction, eventID: String, sender: String) -> Data {
        Data("the-line-phone|\(dir.rawValue)|\(keys.roomID)|\(eventID)|\(sender)".utf8)
    }

    /// nonce(12) || ciphertext || tag(16), base64 (standard, padded): linecrypt.seal + phone_bridge.seal.
    public static func seal(_ keys: PhoneKeys, _ dir: Direction, eventID: String, sender: String, json: Data) throws -> String {
        let sb = try AES.GCM.seal(json, using: keys.enc, authenticating: aad(keys, dir, eventID: eventID, sender: sender))
        guard let combined = sb.combined else { throw CryptoKitError.incorrectParameterSize }
        return combined.base64EncodedString()
    }

    /// The plaintext, or nil when the box does not open with this key for this direction, id and sender.
    public static func open(_ keys: PhoneKeys, _ dir: Direction, eventID: String, sender: String, blob: String) -> Data? {
        guard let box = Data(base64Encoded: blob), box.count >= 28,
              let sb = try? AES.GCM.SealedBox(combined: box) else { return nil }
        return try? AES.GCM.open(sb, using: keys.enc, authenticating: aad(keys, dir, eventID: eventID, sender: sender))
    }

    /// A fresh event id: 16 random bytes, 32 hex (phone_bridge.EVENT_ID).
    public static func newEventID() -> String {
        var g = SystemRandomNumberGenerator()
        return Hex.encode(Data((0..<16).map { _ in UInt8.random(in: 0...255, using: &g) }))
    }
}
