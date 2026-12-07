import Foundation

/// What a paired phone keeps (in the Keychain, in the app): where the relay is, the pin, the phone key, its own
/// token and device id. Never the room key: the payload never carries it.
public struct PhoneState: Equatable {
    public let host: String
    public let port: Int
    public let pin: Data
    public let key: Data
    public let token: String
    public let deviceID: String

    public init(host: String, port: Int, pin: Data, key: Data, token: String, deviceID: String) {
        (self.host, self.port, self.pin, self.key, self.token, self.deviceID) = (host, port, pin, key, token, deviceID)
    }
}

/// A line the phone is sending: one pid for the line, and every try's event id (the line that comes back carries
/// re = the id of the try the computer posted; an ack names one try). Keep it until its line or an ok ack arrives.
public struct PendingLine: Equatable {
    public let pid: String
    public let sid: String
    public let text: String
    public let ask: [String]?
    public internal(set) var eventIDs: [String] = []

    public init(sid: String, text: String, ask: [String]? = nil, pid: String = Box.newEventID()) {
        (self.sid, self.text, self.ask, self.pid) = (sid, text, ask, pid)
    }

    /// This line's try: by a returning line's re or an ack's re.
    public func owns(_ eventID: String) -> Bool { eventIDs.contains(eventID) }
}

/// The phone's side of the phone room: pair once, then pull what the computer sends and send say / stop.
public final class Phone {
    public let state: PhoneState
    let keys: PhoneKeys
    let relay: RelayClient

    public init(state: PhoneState) throws {
        self.state = state
        keys = PhoneKeys(phoneKey: state.key)
        relay = try RelayClient(host: state.host, port: state.port, pin: state.pin, token: state.token)
    }

    deinit { relay.close() }

    /// Read the payload (bare or theline://pair/), enroll with its one-use invite, and return what the phone keeps.
    public static func pair(payload text: String, device: String = "PHONE") async throws -> PhoneState {
        let p = try PairingPayload.parse(text)
        let r = try RelayClient(payload: p)
        defer { r.close() }
        let (token, id) = try await r.enroll(invite: p.invite, device: device)
        return PhoneState(host: p.host, port: p.port, pin: p.pin, key: p.key, token: token, deviceID: id)
    }

    /// One pulled item: its relay seq and the event, or nil when the box does not open as an event from the
    /// computer (forged, sealed for the other direction, another key). The phone's own items are left out.
    public struct Pulled { public let seq: Int; public let id: String; public let event: OutEvent? }

    public func pull(after: Int, wait: Int = 0) async throws -> (items: [Pulled], next: Int?) {
        let (items, next) = try await relay.events(after: after, wait: wait)
        var out: [Pulled] = []
        for it in items where it.from != state.deviceID {
            let ev = Box.open(keys, .out, eventID: it.id, sender: it.from, blob: it.blob).flatMap(OutEvent.decode)
            out.append(Pulled(seq: it.seq, id: it.id, event: ev))
        }
        return (out, next)
    }

    /// Send (or send again) a line: the same pid every time, a new event id each try, kept in line.eventIDs.
    @discardableResult
    public func send(_ line: inout PendingLine) async throws -> String {
        let eid = Box.newEventID()
        line.eventIDs.append(eid)   // kept even if the post fails: the relay may have stored it
        try await post(eid, .say(sid: line.sid, text: line.text, ask: line.ask, pid: line.pid))
        return eid
    }

    /// Seal a command for the computer and post it. Returns its event id (an ack or a line's `re` names it).
    @discardableResult
    public func send(_ cmd: Command) async throws -> String {
        let eid = Box.newEventID()
        try await post(eid, cmd)
        return eid
    }

    func post(_ eid: String, _ cmd: Command) async throws {
        let blob = try Box.seal(keys, .in, eventID: eid, sender: state.deviceID, json: try cmd.json())
        try await relay.post(id: eid, blob: blob)
    }
}
