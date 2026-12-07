// phonecore-check: drives PhoneCore for tools/phone_core_test.py. Test use only: it reads one JSON object on stdin
// and prints one JSON object, and the keys and tokens it handles are a test relay's on 127.0.0.1.
//   phonecore-check derive|seal|open|parse|cmd|decode|pair|pull|send|enroll
import Foundation
import PhoneCore

func readIn() -> [String: Any] {
    let d = FileHandle.standardInput.readDataToEndOfFile()
    return ((try? JSONSerialization.jsonObject(with: d)) as? [String: Any]) ?? [:]
}

func out(_ o: [String: Any]) -> Never {
    let d = (try? JSONSerialization.data(withJSONObject: o, options: [.sortedKeys])) ?? Data("{}".utf8)
    FileHandle.standardOutput.write(d)
    FileHandle.standardOutput.write(Data("\n".utf8))
    exit(0)
}

func hex(_ s: Any?) -> Data {
    let str = (s as? String) ?? ""
    var out = Data()
    var i = str.startIndex
    while i < str.endIndex, let j = str.index(i, offsetBy: 2, limitedBy: str.endIndex) {
        out.append(UInt8(str[i..<j], radix: 16) ?? 0)
        i = j
    }
    return out
}

func hexOut(_ d: Data) -> String { d.map { String(format: "%02x", $0) }.joined() }

func state(_ d: [String: Any]) -> PhoneState {
    PhoneState(host: d["host"] as? String ?? "", port: (d["port"] as? NSNumber)?.intValue ?? 0, pin: hex(d["pin"]),
               key: hex(d["key"]), token: d["token"] as? String ?? "", deviceID: d["device_id"] as? String ?? "")
}

func describe(_ e: OutEvent?) -> [String: Any] {
    guard let e = e else { return ["kind": NSNull()] }
    switch e {
    case let .line(l):
        var d: [String: Any] = ["kind": "line", "sid": l.sid, "id": l.id, "author": l.author, "ts": l.ts, "text": l.text]
        if let m = l.model { d["model"] = m }
        if let h = l.human { d["human"] = h }
        if let v = l.via { d["via"] = v }
        if let r = l.re { d["re"] = r }
        return d
    case let .state(s): return ["kind": "state", "keys": s.keys.sorted()]
    case let .removed(ts): return ["kind": "removed", "ts": ts ?? NSNull()]
    case let .ack(re, ok, why): return ["kind": "ack", "re": re, "ok": ok, "why": why ?? NSNull()]
    case let .other(kind): return ["kind": "other", "other": kind]
    }
}

func problem(_ e: Error) -> String {
    if let p = e as? RelayProblem { return "relay: \(p)" }
    if let p = e as? PairingPayload.Problem { return "payload: \(p)" }
    return "error: \(e.localizedDescription)"
}

let args = CommandLine.arguments
let cmd = args.count > 1 ? args[1] : ""
let a = readIn()

switch cmd {
case "derive":
    out(["room_id": PhoneKeys(phoneKey: hex(a["key"])).roomID])
case "seal":
    let k = PhoneKeys(phoneKey: hex(a["key"]))
    let blob = try! Box.seal(k, Direction(rawValue: a["dir"] as! String)!, eventID: a["id"] as! String,
                             sender: a["sender"] as! String, json: Data((a["obj"] as! String).utf8))
    out(["blob": blob])
case "open":
    let k = PhoneKeys(phoneKey: hex(a["key"]))
    let p = Box.open(k, Direction(rawValue: a["dir"] as! String)!, eventID: a["id"] as! String,
                     sender: a["sender"] as! String, blob: a["blob"] as! String)
    out(p.map { ["ok": true, "plain": String(decoding: $0, as: UTF8.self)] } ?? ["ok": false])
case "parse":
    do {
        let p = try PairingPayload.parse(a["text"] as? String ?? "")
        out(["ok": true, "host": p.host, "port": p.port, "room": p.room, "phone_room": p.phoneRoom, "invite": p.invite,
             "pin": hexOut(p.pin), "key": hexOut(p.key), "plain": p.isPlain, "relay": p.relay.absoluteString,
             "description": p.description])
    } catch { out(["ok": false, "problem": problem(error)]) }
case "cmd":
    let c: Command = (a["kind"] as? String) == "stop" ? .stop(sid: a["sid"] as! String)
        : .say(sid: a["sid"] as! String, text: a["text"] as! String, ask: a["ask"] as? [String], pid: a["pid"] as? String)
    out(["json": String(decoding: try! c.json(), as: UTF8.self)])
case "newest":   // states in arrival order -> the ts of the one kept
    var n = NewestState()
    for j in (a["states"] as? [String]) ?? [] { n.offer(OutEvent.decode(Data(j.utf8))) }
    out(["ts": n.state == nil ? NSNull() : n.ts as Any])
case "decode":
    out(describe(OutEvent.decode(Data((a["json"] as? String ?? "").utf8))))
case "pair":
    do {
        let s = try await Phone.pair(payload: a["payload"] as? String ?? "", device: a["device"] as? String ?? "PHONE")
        out(["ok": true, "host": s.host, "port": s.port, "pin": hexOut(s.pin), "key": hexOut(s.key), "token": s.token,
             "device_id": s.deviceID])
    } catch { out(["ok": false, "problem": problem(error)]) }
case "enroll":   // straight to a relay with a given pin: the TLS pin checks
    do {
        let r = try RelayClient(host: a["host"] as! String, port: (a["port"] as! NSNumber).intValue, pin: hex(a["pin"]))
        let (_, id) = try await r.enroll(invite: a["invite"] as! String, device: a["device"] as? String ?? "PHONE")
        out(["ok": true, "device_id": id])
    } catch { out(["ok": false, "problem": problem(error)]) }
case "pull":
    do {
        let ph = try Phone(state: state(a))
        let (items, next) = try await ph.pull(after: (a["after"] as? NSNumber)?.intValue ?? 0,
                                              wait: (a["wait"] as? NSNumber)?.intValue ?? 0)
        out(["ok": true, "next": next ?? NSNull(),
             "items": items.map { ["seq": $0.seq, "id": $0.id, "event": describe($0.event)] as [String: Any] }])
    } catch { out(["ok": false, "problem": problem(error)]) }
case "sendline":   // a PendingLine sent `tries` times (same pid): {state..., sid, text, pid?, tries}
    do {
        let ph = try Phone(state: state(a))
        var line = PendingLine(sid: a["sid"] as! String, text: a["text"] as! String, ask: a["ask"] as? [String])
        if let p = a["pid"] as? String { line = PendingLine(sid: line.sid, text: line.text, ask: line.ask, pid: p) }
        for _ in 0..<((a["tries"] as? NSNumber)?.intValue ?? 1) { try await ph.send(&line) }
        out(["ok": true, "pid": line.pid, "ids": line.eventIDs])
    } catch { out(["ok": false, "problem": problem(error)]) }
case "send":
    do {
        let ph = try Phone(state: state(a))
        let c: Command = (a["kind"] as? String) == "stop" ? .stop(sid: a["sid"] as! String)
            : .say(sid: a["sid"] as! String, text: a["text"] as! String, ask: a["ask"] as? [String])
        out(["ok": true, "id": try await ph.send(c)])
    } catch { out(["ok": false, "problem": problem(error)]) }
default:
    FileHandle.standardError.write(Data("usage: phonecore-check derive|seal|open|parse|cmd|decode|pair|pull|send|enroll < json\n".utf8))
    exit(2)
}
