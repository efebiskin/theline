import Foundation

/// The two commands the phone may send (phone_bridge.KINDS_IN). Nothing else is ever accepted by the computer.
/// pid (1.5.1): the phone's own id of a line, the same on every try, so the computer posts it once (a retry of a
/// line it already has is acked ok and posts nothing). 16 to 32 lowercase hex; see PendingLine.
public enum Command {
    case say(sid: String, text: String, ask: [String]? = nil, pid: String? = nil)
    case stop(sid: String)

    public func json(now: Double = Date().timeIntervalSince1970) throws -> Data {
        var d: [String: Any]
        switch self {
        case let .say(sid, text, ask, pid):
            d = ["v": 1, "kind": "say", "sid": sid, "text": text, "ts": now]
            if let ask = ask { d["ask"] = ask }
            if let pid = pid { d["pid"] = pid }
        case let .stop(sid):
            d = ["v": 1, "kind": "stop", "sid": sid, "ts": now]
        }
        return try JSONSerialization.data(withJSONObject: d, options: [.sortedKeys])
    }
}

/// What the computer sends into the phone room. Unknown kinds and unknown fields are kept as `other` / ignored, so a
/// newer computer never breaks an older phone. human / via / re and the ack event are optional (protocol fields
/// sent since 1.5.0: human on every line, via and re on a phone's line, an ack for every opened command).
public enum OutEvent: Equatable {
    public struct Line: Equatable {
        public let sid, id, author, ts, text: String
        public let model: String?
        public let human: Bool?    // optional: written by the owner (typed, spoken, or from the phone)
        public let via: String?    // optional: "phone" for a line that came from a phone
        public let re: String?     // optional: the phone's own event id this line answers (a sent line, matched)
    }

    case line(Line)
    case state([String: AnyHashable])
    case removed(ts: Double?)
    case ack(re: String, ok: Bool, why: String?)
    case other(kind: String)

    public static func decode(_ data: Data) -> OutEvent? {
        guard let d = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              (d["v"] as? Int) == 1, let kind = d["kind"] as? String else { return nil }
        func s(_ k: String) -> String? { d[k] as? String }
        switch kind {
        case "line":
            guard let sid = s("sid"), let id = s("id"), let text = s("text") else { return nil }
            return .line(Line(sid: sid, id: id, author: s("author") ?? "", ts: s("ts") ?? "", text: text,
                              model: s("model"), human: d["human"] as? Bool, via: s("via"), re: s("re")))
        case "state":
            var out: [String: AnyHashable] = [:]
            for (k, v) in d { if let h = v as? AnyHashable { out[k] = h } }
            return .state(out)
        case "removed":
            return .removed(ts: (d["ts"] as? NSNumber)?.doubleValue)
        case "ack":
            guard let re = s("re"), let ok = d["ok"] as? Bool else { return nil }
            return .ack(re: re, ok: ok, why: s("why"))
        default:
            return .other(kind: kind)
        }
    }
}

/// The state to show: the one with the newest `ts`, never simply the last to arrive. A relay can hand an old sealed
/// state out again (it still opens with the phone key), and that must not bring back old sessions or an old ask list.
/// A state with no number `ts` is never taken.
public struct NewestState {
    public private(set) var state: [String: AnyHashable]?
    public private(set) var ts: Double = -.infinity

    public init() {}

    /// Offers an event; returns true when it is a state newer than the one kept (and is now kept).
    @discardableResult
    public mutating func offer(_ ev: OutEvent?) -> Bool {
        guard case let .state(s)? = ev, let t = (s["ts"]?.base as? NSNumber)?.doubleValue, t.isFinite, t > ts else { return false }
        (state, ts) = (s, t)
        return true
    }
}
