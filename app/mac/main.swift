// The Line: a native Mac window around the local page (http://127.0.0.1:<port>/), and a small panel in the notch.
// It shows the page that server.py serves and nothing else. If the server is not running it starts it
// the same way "Start The Line.command" does, and leaves it running when the window closes (voice,
// timers and the room sync belong to the server, not to this window).
// Built by build.sh with the Swift compiler that is on the Mac. No package, no install.
import Cocoa
import WebKit
import CryptoKit
import Security

let info = Bundle.main.infoDictionary ?? [:]
let fm = FileManager.default
// Two modes. Clone mode (build.sh): Info.plist names the clone (LineRoot); program and data are both that clone.
// Bundled mode (build.sh --bundle): the program files travel inside the app (Contents/Resources/program) and the
// data (config.json, local/, room/) lives in ~/Library/Application Support/The Line. Never Desktop, Documents or
// Downloads: macOS asks for folder access there and the app's first file read hangs until someone answers.
let bundled = (info["LineBundled"] as? Bool) ?? false
let program: String = bundled ? ((Bundle.main.resourcePath ?? "") + "/program") : ((info["LineRoot"] as? String) ?? "")
let data: String = {
    guard bundled else { return program }
    #if TESTHOOK
    if let t = ProcessInfo.processInfo.environment["LINE_TEST_DATA"], !t.isEmpty { return t }   // tests only
    #endif
    let base = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?.path ?? (NSHomeDirectory() + "/Library/Application Support")
    return base + "/The Line"
}()
let dataReady: Void = { if bundled { try? fm.createDirectory(atPath: data + "/local", withIntermediateDirectories: true) } }()

func port() -> Int {
    _ = dataReady
    if let d = fm.contents(atPath: data + "/config.json"),
       let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
       let p = j["port"] as? Int { return p }
    return 5120
}
let PORT = port()
let HOME = URL(string: "http://127.0.0.1:\(PORT)/")!
// The page opens one session on "#<SESSION_HASH><id>" (server 0.16 and later). The one place to change it.
let SESSION_HASH = "s="

func note(_ s: String) {                                   // local/macapp.log: what this window did
    let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss"
    let line = f.string(from: Date()) + "  " + s + "\n"
    _ = dataReady
    let path = data + "/local/macapp.log"
    if let h = FileHandle(forWritingAtPath: path) { h.seekToEndOfFile(); h.write(line.data(using: .utf8)!); h.closeFile() }
    else { try? line.write(toFile: path, atomically: true, encoding: .utf8) }
}

func serverUp(_ done: @escaping (Bool) -> Void) {
    var r = URLRequest(url: HOME); r.timeoutInterval = 2; r.cachePolicy = .reloadIgnoringLocalCacheData
    URLSession.shared.dataTask(with: r) { _, resp, _ in
        let ok = (resp as? HTTPURLResponse)?.statusCode == 200
        DispatchQueue.main.async { done(ok) }
    }.resume()
}

// True when a python3 can be found: /usr/bin/python3 exists, or `which python3` in the login shell names one.
func pythonFound() -> Bool {
    if fm.fileExists(atPath: "/usr/bin/python3") { return true }
    let p = Process(); let out = Pipe()
    p.executableURL = URL(fileURLWithPath: "/bin/zsh"); p.arguments = ["-lc", "which python3"]
    p.standardInput = FileHandle.nullDevice; p.standardOutput = out; p.standardError = FileHandle.nullDevice
    guard (try? p.run()) != nil else { return false }
    p.waitUntilExit()
    let found = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    return p.terminationStatus == 0 && found.hasPrefix("/")
}

// ---------------------------------------------------------------- which python3 (bundled mode)
// Bundled mode starts server.py with an interpreter picked here, never with a bare `python3` from the shell: on a
// Mac without the command line tools /usr/bin/python3 is only a stub that pops Apple's "install the tools" dialog.
// Order: the Python inside the app (build.sh --bundle --python <dir>), then the usual places on the Mac. A candidate
// counts only if the file exists, is executable and reports version 3.9 or newer. /usr/bin/python3 is asked only
// when `xcode-select -p` says the developer tools are there (then it is a real python, not the stub).
let bundledPython = (Bundle.main.resourcePath ?? "") + "/python/bin/python3"

func run(_ exe: String, _ args: [String], timeout: TimeInterval) -> (status: Int32, out: String)? {
    let p = Process(); let out = Pipe()
    p.executableURL = URL(fileURLWithPath: exe); p.arguments = args
    p.standardInput = FileHandle.nullDevice; p.standardOutput = out; p.standardError = FileHandle.nullDevice
    let done = DispatchSemaphore(value: 0)
    p.terminationHandler = { _ in done.signal() }
    guard (try? p.run()) != nil else { return nil }
    if done.wait(timeout: .now() + timeout) == .timedOut { p.terminate(); return nil }   // a hung candidate does not count
    let text = out.fileHandleForReading.readDataToEndOfFile()     // a few bytes: never more than the pipe holds
    return (p.terminationStatus, String(data: text, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "")
}

func pythonVersion(_ path: String) -> String? {             // "3.9.6" when it runs and is 3.9 or newer, else nil
    guard fm.isExecutableFile(atPath: path) else { return nil }
    guard let r = run(path, ["-I", "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"], timeout: 15), r.status == 0 else { return nil }
    let n = r.out.split(separator: ".").compactMap { Int($0) }
    guard n.count == 3, n[0] > 3 || (n[0] == 3 && n[1] >= 9) else { return nil }
    return r.out
}

func pythonCandidates() -> [String] {
    var c = [bundledPython]
    #if TESTHOOK
    if ProcessInfo.processInfo.environment["LINE_TEST_NO_SYSTEM_PYTHON"] == "1" { return c }   // tests only: "no python"
    #endif
    c.append("/Library/Developer/CommandLineTools/usr/bin/python3")
    if let r = run("/usr/bin/xcode-select", ["-p"], timeout: 5), r.status == 0, r.out.hasPrefix("/") {
        c.append(r.out + "/usr/bin/python3")
        c.append("/usr/bin/python3")
    }
    c += ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/Library/Frameworks/Python.framework/Versions/Current/bin/python3"]
    var seen = Set<String>()
    return c.filter { seen.insert($0).inserted }
}

func findPython() -> (path: String, version: String)? {
    for p in pythonCandidates() { if let v = pythonVersion(p) { return (p, v) } }
    return nil
}

var chosenPython: String?                                    // bundled mode: set at launch by findPython()

func needsPythonPage() -> String {                          // house theme; nothing was started
    return """
    <!doctype html><meta charset="utf-8"><body style="margin:0;background:#0A0A0A;color:#F5F1E8;font:15px -apple-system,Inter,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh">
    <div style="max-width:520px;padding:32px"><div style="font:700 13px 'JetBrains Mono',Menlo,monospace;letter-spacing:.12em;color:#C8FF00">THE LINE</div>
    <p style="line-height:1.5">The Line needs Python 3.9 or newer on this Mac.</p>
    <p style="color:#9a968c;line-height:1.5">Get it with Apple's command line tools (run <code style="color:#F5F1E8">xcode-select --install</code> in Terminal) or the installer from python.org, then open The Line again.</p>
    <a href="line://quit" style="display:inline-block;margin-top:8px;padding:10px 18px;background:#C8FF00;color:#0A0A0A;font-weight:700;text-decoration:none;border-radius:6px">Quit</a></div></body>
    """
}

func startServer() -> String? {                            // nil, or the reason it could not be started
    guard fm.fileExists(atPath: program + "/server.py") else {
        return bundled ? "server.py is missing from the app (\(program)). Build the app again with build.sh --bundle."
                       : "server.py is not in \(program). Build the app again from the clone."
    }
    try? fm.createDirectory(atPath: data + "/local", withIntermediateDirectories: true)
    if bundled && chosenPython == nil { return "The Line needs Python 3.9 or newer on this Mac." }
    guard bundled || pythonFound() else {
        return "python3 was not found on this Mac: /usr/bin/python3 does not exist and `which python3` in a login shell finds nothing. Install Python 3 (python.org, or the Xcode command line tools), then press Try again."
    }
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/zsh")     // a login shell, so python3 is the one the owner's terminal uses
    var env = ProcessInfo.processInfo.environment
    if bundled {
        // Paths go in through the environment, never pasted into the shell line. -B and PYTHONDONTWRITEBYTECODE:
        // no __pycache__ inside the app (it would break the app's signature and is not ours to write).
        // The interpreter is the one findPython() chose at launch (also passed in through the environment).
        p.arguments = ["-lc", "cd \"$LINE_PROGRAM\" && THE_LINE_DATA=\"$LINE_DATA\" PYTHONDONTWRITEBYTECODE=1 exec nohup \"$LINE_PYTHON\" -B -u server.py >> \"$LINE_DATA/local/server.log\" 2>&1"]
        env["LINE_PROGRAM"] = program; env["LINE_DATA"] = data; env["LINE_PYTHON"] = chosenPython!
    } else {
        p.arguments = ["-lc", "cd \"$LINE_ROOT\" && exec nohup python3 -u server.py >> local/server.log 2>&1"]
        env["LINE_ROOT"] = program
    }
    p.environment = env
    p.standardInput = FileHandle.nullDevice; p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return "The server could not be started: \(error.localizedDescription)" }
    note("started server.py (pid \(p.processIdentifier))")
    return nil
}

// ---------------------------------------------------------------- is the server on the port this app's own?
// Bundled mode only. Before the app shows a server it did not start, that server must prove it holds the same page
// key as this app's data folder: GET /api/peek?nonce=<32 hex> carries only the nonce (never the key), and the answer's
// "proof" must equal hex HMAC-SHA256(key = local/page_token, message = "the-line-own:" + nonce).
enum Owner {
    case own                       // it proved it holds this app's key
    case foreign(String)           // something answers and did not prove it; the reason, for the log
    case nothing                   // nothing listens on the port
    case silent                    // something may be there but gave no answer in time
}

func pageKey() -> String? {                                 // this app's page key, or nil when it cannot be read
    guard let s = try? String(contentsOfFile: data + "/local/page_token", encoding: .utf8) else { return nil }
    let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
    return t.isEmpty ? nil : t
}

func newNonce() -> String? {                                // 16 random bytes as 32 lowercase hex digits
    var b = [UInt8](repeating: 0, count: 16)
    guard SecRandomCopyBytes(kSecRandomDefault, b.count, &b) == errSecSuccess else { return nil }
    return b.map { String(format: "%02x", $0) }.joined()
}

func ownProof(key: String, nonce: String) -> String {
    let mac = HMAC<SHA256>.authenticationCode(for: Data(("the-line-own:" + nonce).utf8), using: SymmetricKey(data: Data(key.utf8)))
    return mac.map { String(format: "%02x", $0) }.joined()
}

func sameInConstantTime(_ a: String, _ b: String) -> Bool { // the time taken does not depend on where they differ
    let x = Array(a.utf8), y = Array(b.utf8)
    guard x.count == y.count else { return false }        // the length is no secret: a proof is always 64 hex digits
    var d: UInt8 = 0
    for i in 0..<x.count { d |= x[i] ^ y[i] }
    return d == 0
}

let proofSession: URLSession = {                            // no cookies, no cache, nothing kept between asks
    let c = URLSessionConfiguration.ephemeral
    c.httpCookieAcceptPolicy = .never; c.httpShouldSetCookies = false; c.requestCachePolicy = .reloadIgnoringLocalCacheData
    return URLSession(configuration: c)
}()

func checkOwner(_ done: @escaping (Owner) -> Void) {
    guard let nonce = newNonce(), let url = URL(string: "http://127.0.0.1:\(PORT)/api/peek?nonce=\(nonce)") else {
        done(.foreign("no random nonce could be made")); return
    }
    var r = URLRequest(url: url); r.timeoutInterval = 2   // only the nonce goes out: no X-Line-Token header, no body
    proofSession.dataTask(with: r) { d, resp, err in
        let result: Owner
        if let e = err as NSError?, resp == nil {
            result = e.code == NSURLErrorCannotConnectToHost ? .nothing : .silent
        } else if let h = resp as? HTTPURLResponse, h.statusCode == 200,
                  (h.value(forHTTPHeaderField: "Server") ?? "").hasPrefix("TheLine/"),
                  let j = d.flatMap({ try? JSONSerialization.jsonObject(with: $0) }) as? [String: Any], j["version"] is String {
            if let proof = j["proof"] as? String {
                if let key = pageKey() {
                    result = sameInConstantTime(proof, ownProof(key: key, nonce: nonce)) ? .own : .foreign("its proof does not match this app's page key")
                } else { result = .foreign("this app's local/page_token cannot be read") }
            } else { result = .foreign("it gave no proof (an older The Line, or not this one)") }
        } else {
            result = .foreign("the answer is not from The Line (HTTP \((resp as? HTTPURLResponse)?.statusCode ?? 0))")
        }
        DispatchQueue.main.async { done(result) }
    }.resume()
}

func otherPage() -> String {                               // house theme; shown instead of a server that is not ours
    return """
    <!doctype html><meta charset="utf-8"><body style="margin:0;background:#0A0A0A;color:#F5F1E8;font:15px -apple-system,Inter,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh">
    <div style="max-width:520px;padding:32px"><div style="font:700 13px 'JetBrains Mono',Menlo,monospace;letter-spacing:.12em;color:#C8FF00">THE LINE</div>
    <p style="line-height:1.5">Another The Line is already running on this computer, from another folder.</p>
    <a href="line://other" style="display:inline-block;margin-top:8px;padding:10px 18px;background:#C8FF00;color:#0A0A0A;font-weight:700;text-decoration:none;border-radius:6px">Open that one</a>
    <a href="line://quit" style="display:inline-block;margin:8px 0 0 10px;padding:9px 17px;border:1px solid #F5F1E8;color:#F5F1E8;font-weight:700;text-decoration:none;border-radius:6px">Quit</a></div></body>
    """
}

func esc(_ s: String) -> String { s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;") }

func problemPage(_ why: String) -> String {                // house theme; says the real reason, one real button
    return """
    <!doctype html><meta charset="utf-8"><body style="margin:0;background:#0A0A0A;color:#F5F1E8;font:15px -apple-system,Inter,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh">
    <div style="max-width:520px;padding:32px"><div style="font:700 13px 'JetBrains Mono',Menlo,monospace;letter-spacing:.12em;color:#FF4F36">THE LINE IS NOT ANSWERING</div>
    <p style="line-height:1.5">\(esc(why))</p>
    <p style="color:#9a968c;line-height:1.5">Log: \(esc(data))/local/server.log</p>
    <a href="line://retry" style="display:inline-block;margin-top:8px;padding:10px 18px;background:#C8FF00;color:#0A0A0A;font-weight:700;text-decoration:none;border-radius:6px">Try again</a></div></body>
    """
}


// ---------------------------------------------------------------- the notch
// A small black panel that hangs from the MacBook's notch (or sits at the top centre of a screen without one).
// Closed it is as tall as the notch: a dot on the left (lime = ready, amber = an AI is answering, red = The Line
// does not answer) and, on the right, the count of AI messages that came since the window was last in front.
// Under the pointer it opens and shows who is answering and the newest AI line. A click drops a small menu under
// it (the dial, the newest AI line, three quick switches, Open The Line and Settings); Esc, a click outside or a
// second click on the notch closes it. It reads GET /api/peek every 3 s. It sends only what a switch in the menu
// asks for (POST /api/settings, POST /api/voice), with the page key, and in bundled mode only to a server that
// proved it is this app's own (checkOwner).
let LIME = NSColor(red: 200/255, green: 1, blue: 0, alpha: 1)
let CREAM = NSColor(red: 245/255, green: 241/255, blue: 232/255, alpha: 1)
let AMBER = NSColor(red: 1, green: 176/255, blue: 0, alpha: 1)
let RED = NSColor(red: 1, green: 79/255, blue: 54/255, alpha: 1)
let DIM = NSColor(red: 154/255, green: 150/255, blue: 140/255, alpha: 1)

struct NotchState {
    var up = false                 // the server answered the last read
    var setup = false              // the server says nobody has typed a name yet (setup_needed)
    var working: [String] = []     // names of the AIs that are answering now
    var ready = 0                  // AIs that are ready
    var voiceOn = false
    var lastName = ""              // newest AI message: who
    var lastText = ""              //                    what
    var unread = 0
    var version = ""               // the server's version and machine, for the menu's head row
    var machine = ""
    var notify = false             // settings.notify / settings.motion from the last read
    var motion = true
    var relayOn = false            // peek's relay (1.1.2): the live relay is on
    var relayProblem = false       // and it reports an error (cannot reach it, a refused certificate)
    var voiceWhy = ""              // voice.status when it is not plainly on or off ("no local model on this machine")
    var sessions: [LineSession]?   // server 0.16 and later: one per open session; nil from an older server
    var newestSession: String?     // the session the newest AI line is in (peek's newest_session)
    // No AI member is ready or answering (all are off / unavailable / problem / unknown): the dial goes amber.
    var unavailable: Bool { up && working.isEmpty && ready == 0 }
    var multi: Bool { (sessions?.count ?? 0) > 1 }  // sessions are named and listed only when there is more than one
    // The session a click on the newest AI line opens: its id when there are 2+ sessions and it is one of them, else
    // nil (the window as it is).
    var latestTarget: String? {
        guard multi, let id = newestSession, sessions?.contains(where: { $0.id == id }) ?? false else { return nil }
        return id
    }
    // Who wrote the newest AI line, and, with 2+ sessions, where: "Local model · Thesis". A long session name is cut.
    var lastWho: String {
        guard let id = latestTarget, let n = sessions?.first(where: { $0.id == id })?.name, !n.isEmpty else { return lastName }
        return lastName + "\u{00A0}·\u{00A0}" + (n.count > 24 ? String(n.prefix(23)).trimmingCharacters(in: .whitespaces) + "…" : n)
    }
    // The menu's SESSIONS rows: most new first, then by name.
    var sessionRows: [LineSession] {
        (sessions ?? []).sorted { $0.newAI != $1.newAI ? $0.newAI > $1.newAI : $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }
}

struct LineSession: Equatable {    // one entry of peek's sessions: [{id, name, new_ai}]
    var id: String
    var name: String
    var newAI: Int                 // new AI messages in it for this viewer
}

// The dial: a 270 degree gauge that starts at 135 degrees, gap at the bottom, round caps,
// a faint cream track, the fill running from cream to lime. Nothing here is a percentage: an AI answer has no known
// length, so while one runs a lime piece 22% of the arc long travels along the track (1.6 s a lap) and the middle
// shows the seconds; with AI messages waiting the arc is full and the middle shows the count; quiet = the track alone;
// no AI member ready = full and amber, no number; no answer from The Line = full and red with "!". pulse (0..1): one
// lime ring going out from the dial and fading, when the count of new messages rises. Draws into a flipped view.
func drawDial(_ state: NotchState, phase: CGFloat, since: Date?, pulse: CGFloat?, at c: NSPoint, box: CGFloat, big: Bool) {
    let lw: CGFloat = big ? max(3, box * 10 / 320 * 1.6) : 2.2
    let r = box / 2 - lw / 2 - (big ? 2 : 0)
    func pt(_ f: CGFloat) -> NSPoint {                      // f = 0..1 along the arc; the view is flipped like SVG
        let a = (135 + 270 * f) * .pi / 180
        return NSPoint(x: c.x + r * cos(a), y: c.y + r * sin(a))
    }
    func arc(_ f0: CGFloat, _ f1: CGFloat, _ color: (CGFloat) -> NSColor) {
        let a = max(0, f0), z = min(1, f1)
        guard z > a else { return }
        let n = max(2, Int((z - a) * 60))
        for i in 0..<n {
            let u0 = a + (z - a) * CGFloat(i) / CGFloat(n), u1 = a + (z - a) * CGFloat(i + 1) / CGFloat(n)
            let p = NSBezierPath(); p.lineWidth = lw; p.lineCapStyle = .round
            p.move(to: pt(u0)); p.line(to: pt(u1))
            color((u0 + u1) / 2).setStroke(); p.stroke()
        }
    }
    func mid(_ s: String, _ col: NSColor) {
        guard big else { return }
        let a = NSAttributedString(string: s, attributes: [.font: NSFont.monospacedSystemFont(ofSize: box * 0.3, weight: .bold), .foregroundColor: col, .kern: -0.5])
        let z = a.size(); a.draw(at: NSPoint(x: c.x - z.width / 2, y: c.y - z.height / 2))
    }
    if let p = pulse, p > 0, p < 1 {                        // the ring that goes out once
        let e = 1 - pow(1 - p, 2)
        let ring = NSBezierPath(ovalIn: NSRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r).insetBy(dx: -(big ? 16 : 8) * e, dy: -(big ? 16 : 8) * e))
        ring.lineWidth = max(0.6, lw * (1 - 0.6 * p))
        LIME.withAlphaComponent(0.85 * (1 - p)).setStroke(); ring.stroke()
    }
    let grad: (CGFloat) -> NSColor = { f in CREAM.withAlphaComponent(0.55).blended(withFraction: f, of: LIME) ?? LIME }
    arc(0, 1) { _ in CREAM.withAlphaComponent(big ? 0.10 : 0.16) }
    if !state.up { arc(0, 1) { _ in RED }; mid("!", RED); return }
    if !state.working.isEmpty {
        let start = phase * 1.22 - 0.22                     // enters at the start, leaves at the end
        NSGraphicsContext.saveGraphicsState()
        let g = NSShadow(); g.shadowColor = LIME.withAlphaComponent(0.7); g.shadowBlurRadius = big ? 5 : 3; g.set()
        arc(start, start + 0.22) { _ in LIME }
        NSGraphicsContext.restoreGraphicsState()
        mid("\(since.map { Int(Date().timeIntervalSince($0)) } ?? 0)", CREAM); return
    }
    if state.unavailable { arc(0, 1) { _ in AMBER }; return }
    if state.unread > 0 {
        arc(0, 1, grad)
        if big { mid(state.unread > 99 ? "99+" : "\(state.unread)", LIME) }
        else {
            let a = NSAttributedString(string: state.unread > 9 ? "9+" : "\(state.unread)", attributes: [.font: NSFont.monospacedSystemFont(ofSize: 7.5, weight: .bold), .foregroundColor: LIME])
            let z = a.size(); a.draw(at: NSPoint(x: c.x - z.width / 2, y: c.y - z.height / 2))
        }
    }
}

final class NotchView: NSView {
    var state = NotchState() { didSet { needsDisplay = true } }
    // The panel never changes its size: it is always as big as the open shape, and this view draws the shape at
    // "t" between closed (0) and open (1). Resizing the window under the pointer made it open and close in a loop.
    var t: CGFloat = 0 { didSet { needsDisplay = true } }
    var open: Bool { t > 0.5 }
    var notchW: CGFloat = 0        // 0: this screen has no notch
    var notchH: CGFloat = 24
    var closedW: CGFloat = 150
    var phase: CGFloat = 0.5       // 0..1, one lap of the travelling piece; 0.5 = it stands at the middle (reduced motion)
    var since: Date?               // when the answering that runs now was first seen
    var pulse: CGFloat? { didSet { needsDisplay = true } }   // 0..1 while the new-message ring goes out
    var onClick: (() -> Void)?

    override var isFlipped: Bool { true }
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
    override func mouseDown(with e: NSEvent) { onClick?() }
    var shape: NSRect {                                         // the black shape right now, in this view
        let b = bounds, full = b.width - 16                      // 8 pt on each side for the outward curve
        let w = closedW + (full - closedW) * t, h = notchH + (b.height - notchH) * t
        return NSRect(x: (b.width - w) / 2, y: 0, width: w, height: h)
    }
    override func hitTest(_ p: NSPoint) -> NSView? {            // outside the shape the panel is empty: clicks go through
        guard let sv = superview else { return nil }
        return shape.contains(convert(p, from: sv)) ? self : nil
    }

    var dotColor: NSColor { !state.up ? RED : (state.working.isEmpty && !state.unavailable ? LIME : AMBER) }
    var headline: String {
        if !state.up { return "The Line is not answering" }
        if state.setup { return "Not set up yet" }
        if state.unavailable { return "No AI is available" }
        if state.working.count == 1 { return state.working[0] + " is answering" }
        if state.working.count > 1 { return "\(state.working.count) AIs are answering" }
        return state.ready == 1 ? "1 AI ready" : "\(state.ready) AIs ready"
    }

    func dial(_ c: NSPoint, box: CGFloat, big: Bool) {           // see drawDial
        drawDial(state, phase: phase, since: since, pulse: pulse, at: c, box: box, big: big)
    }

    var chip: (String, NSColor) {
        if !state.up { return ("OFFLINE", RED) }
        if state.setup { return ("SETUP", AMBER) }
        if !state.working.isEmpty {
            let s = since.map { Int(Date().timeIntervalSince($0)) } ?? 0
            return ("ANSWERING \(s)s", AMBER)
        }
        if state.unread > 0 { return ("\(state.unread) NEW", LIME) }
        if state.unavailable { return ("UNAVAILABLE", AMBER) }
        return (state.voiceOn ? "MIC ON" : "READY", state.voiceOn ? AMBER : LIME)
    }

    override func draw(_ r: NSRect) {
        let s = shape, rad: CGFloat = 14 + 8 * t, sh: CGFloat = 7     // sh: the small outward curve where it meets the screen edge
        let p = NSBezierPath()                                  // the notch's own outline: flared at the top, round below
        p.move(to: NSPoint(x: s.minX - sh, y: 0))
        p.curve(to: NSPoint(x: s.minX, y: sh), controlPoint1: NSPoint(x: s.minX - sh / 3, y: 0), controlPoint2: NSPoint(x: s.minX, y: sh / 3))
        p.line(to: NSPoint(x: s.minX, y: s.height - rad))
        p.appendArc(withCenter: NSPoint(x: s.minX + rad, y: s.height - rad), radius: rad, startAngle: 180, endAngle: 90, clockwise: true)
        p.line(to: NSPoint(x: s.maxX - rad, y: s.height))
        p.appendArc(withCenter: NSPoint(x: s.maxX - rad, y: s.height - rad), radius: rad, startAngle: 90, endAngle: 0, clockwise: true)
        p.line(to: NSPoint(x: s.maxX, y: sh))
        p.curve(to: NSPoint(x: s.maxX + sh, y: 0), controlPoint1: NSPoint(x: s.maxX, y: sh / 3), controlPoint2: NSPoint(x: s.maxX + sh / 3, y: 0))
        p.close()
        NSColor.black.setFill(); p.fill()

        // the two ears, always both: the dot on the left, the ring on the right, the same distance from the edges
        let midY = notchH / 2, ear: CGFloat = 18
        let beat = state.working.isEmpty ? 1 : 0.6 + 0.4 * (0.5 + 0.5 * sin(phase * 2 * .pi))
        NSGraphicsContext.saveGraphicsState()
        let glow = NSShadow(); glow.shadowColor = dotColor.withAlphaComponent(0.8); glow.shadowBlurRadius = 5; glow.set()
        dotColor.withAlphaComponent(beat).setFill()
        NSBezierPath(ovalIn: NSRect(x: s.minX + ear - 3.5, y: midY - 3.5, width: 7, height: 7)).fill()
        NSGraphicsContext.restoreGraphicsState()
        dial(NSPoint(x: s.maxX - ear, y: midY + 0.5), box: 16, big: false)

        guard t > 0.55 else { return }                          // the text comes in over the last part of the opening
        NSGraphicsContext.current?.cgContext.setAlpha((t - 0.55) / 0.45)
        p.addClip()
        let mono = NSFont.monospacedSystemFont(ofSize: 10, weight: .semibold)
        let x = s.minX + 22, full = s.width - 44, w = full - 70    // the dial stands on the right, the words beside it
        dial(NSPoint(x: x + full - 27, y: notchH + 60), box: 54, big: true)
        var y = notchH + 4
        NSAttributedString(string: "THE LINE", attributes: [.font: mono, .foregroundColor: DIM, .kern: 1.6]).draw(at: NSPoint(x: x, y: y))
        let (ct, cc) = chip
        let cs = NSAttributedString(string: ct, attributes: [.font: mono, .foregroundColor: cc, .kern: 1.2])
        cs.draw(at: NSPoint(x: x + full - cs.size().width, y: y))
        y += 20
        NSAttributedString(string: headline, attributes: [.font: NSFont.systemFont(ofSize: 15, weight: .semibold), .foregroundColor: state.up ? CREAM : RED])
            .draw(with: NSRect(x: x, y: y, width: w, height: 20), options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
        y += 25
        let para = NSMutableParagraphStyle(); para.lineBreakMode = .byWordWrapping; para.lineSpacing = 2
        let small = NSFont.systemFont(ofSize: 12)
        let body = NSMutableAttributedString()
        if state.up && state.setup {
            body.append(NSAttributedString(string: "Click to open the window and type your name.", attributes: [.font: small, .foregroundColor: DIM, .paragraphStyle: para]))
        } else if state.lastText.isEmpty {
            body.append(NSAttributedString(string: state.up ? "No AI message yet." : "Click to open the window; it starts The Line.", attributes: [.font: small, .foregroundColor: DIM, .paragraphStyle: para]))
        } else {
            body.append(NSAttributedString(string: state.lastWho + "  ", attributes: [.font: NSFont.systemFont(ofSize: 12, weight: .semibold), .foregroundColor: LIME, .paragraphStyle: para]))
            body.append(NSAttributedString(string: state.lastText, attributes: [.font: small, .foregroundColor: CREAM.withAlphaComponent(0.86), .paragraphStyle: para]))
        }
        body.draw(with: NSRect(x: x, y: y, width: w, height: s.height - y - 14), options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
    }
}

// ---------------------------------------------------------------- the notch menu
// A click on the notch drops this under it: the big dial with a state line, the newest AI line (a click opens the
// window, at its session when there are several), with 2+ sessions a SESSIONS block (up to 4 rows, most new first, and
// "All sessions…" when there are more), three quick switches (Notify, Motion, Voice) and two buttons (Open The Line,
// Settings). Drawn by hand like the notch, in the house look: black, a 1 px hairline, round bottom corners, mono caps.
enum MenuPick: Int, CaseIterable { case latest, session0, session1, session2, session3, allSessions, notify, motion, voice, open, settings }
enum Knob: String, CaseIterable { case notify, motion, voice }
struct Switch {
    var on = false
    var pending = false            // a request is out; the switch shows the asked-for side, dimmed
    var why = ""                   // the reason the last change was not made, shown in one line under the switch
}

final class MenuView: NSView {
    static let width: CGFloat = 300
    let pad: CGFloat = 16
    var state = NotchState() { didSet { needsDisplay = true } }
    var sw: [Knob: Switch] = [.notify: Switch(), .motion: Switch(on: true), .voice: Switch()] { didSet { needsDisplay = true } }
    var phase: CGFloat = 0.5
    var since: Date?
    var pulse: CGFloat? { didSet { needsDisplay = true } }
    var focus: MenuPick? { didSet { needsDisplay = true } }     // keyboard focus (Tab, arrows)
    var hot: MenuPick? { didSet { if hot != oldValue { needsDisplay = true } } }   // under the pointer
    var onPick: ((MenuPick) -> Void)?
    var onClose: (() -> Void)?

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }

    static func knob(_ p: MenuPick) -> Knob? { p == .notify ? .notify : p == .motion ? .motion : p == .voice ? .voice : nil }
    static func pick(_ k: Knob) -> MenuPick { k == .notify ? .notify : k == .motion ? .motion : .voice }
    static let sessionPicks: [MenuPick] = [.session0, .session1, .session2, .session3]
    static let sessionRowH: CGFloat = 24
    // The session a SESSIONS row stands for (nil for anything else).
    func sessionAt(_ p: MenuPick) -> LineSession? {
        guard state.multi, let i = MenuView.sessionPicks.firstIndex(of: p) else { return nil }
        let rows = state.sessionRows
        return i < rows.count ? rows[i] : nil
    }

    // Where everything is: the height, one rect per thing that can be clicked, where the SESSIONS label and the QUICK
    // SETTINGS label stand. draw, hit tests and the panel's size all come from here. Without 2+ sessions every number
    // is as before (QUICK SETTINGS at 164, the first switch at 182).
    func layout() -> (height: CGFloat, rects: [MenuPick: NSRect], sessionsY: CGFloat?, quickY: CGFloat) {
        let w = MenuView.width, inner = w - 2 * pad
        var r: [MenuPick: NSRect] = [:]
        r[.latest] = NSRect(x: pad - 8, y: 94, width: inner + 16, height: 54)
        var y: CGFloat = 156                                    // the divider under LATEST
        var sessionsY: CGFloat?
        if state.multi {
            sessionsY = y + 8
            y += 26
            let rows = state.sessionRows
            for (i, p) in MenuView.sessionPicks.enumerated() where i < rows.count {
                r[p] = NSRect(x: pad - 8, y: y, width: inner + 16, height: MenuView.sessionRowH); y += MenuView.sessionRowH
            }
            if rows.count > MenuView.sessionPicks.count {
                r[.allSessions] = NSRect(x: pad - 8, y: y, width: inner + 16, height: MenuView.sessionRowH); y += MenuView.sessionRowH
            }
            y += 8                                              // the divider under SESSIONS
        }
        let quickY = y + 8
        y += 26
        for k in Knob.allCases {
            r[MenuView.pick(k)] = NSRect(x: pad - 8, y: y, width: inner + 16, height: 30)
            y += 30 + ((sw[k]?.why ?? "").isEmpty ? 0 : 14)
        }
        y += 10
        let bw = (inner - 8) / 2
        r[.open] = NSRect(x: pad, y: y, width: bw, height: 32)
        r[.settings] = NSRect(x: pad + bw + 8, y: y, width: bw, height: 32)
        y += 32 + 14 + 11 + 14                                  // the buttons, a gap, the footer line, the bottom margin
        return (y, r, sessionsY, quickY)
    }
    func pickAt(_ p: NSPoint) -> MenuPick? { layout().rects.first { $0.value.contains(p) }?.key }

    var stateLine: (String, NSColor) {
        let s = state
        if !s.up { return ("No answer", RED) }
        if s.setup { return ("Not set up yet", AMBER) }
        if !s.working.isEmpty {
            let secs = since.map { Int(Date().timeIntervalSince($0)) } ?? 0
            let who = s.working.count == 1 ? s.working[0] : "\(s.working.count) AIs"
            return ("\(who) answering\u{00A0}·\u{00A0}\(secs)\u{00A0}s", CREAM)   // a wrap goes before "answering", not in "12 s"
        }
        if s.unavailable { return ("Unavailable", AMBER) }
        if s.unread > 0 { return (s.lastName.isEmpty ? "\(s.unread) new" : "\(s.unread) new from \(s.lastName)", LIME) }
        return ("Idle", CREAM)
    }

    func mono(_ size: CGFloat, _ weight: NSFont.Weight = .semibold) -> NSFont { NSFont.monospacedSystemFont(ofSize: size, weight: weight) }
    func caps(_ s: String, _ size: CGFloat, _ col: NSColor, kern: CGFloat = 1.6, weight: NSFont.Weight = .semibold) -> NSAttributedString {
        NSAttributedString(string: s, attributes: [.font: mono(size, weight), .foregroundColor: col, .kern: kern])
    }

    override func draw(_ dirty: NSRect) {
        let (_, rects, sessionsY, quickY) = layout()
        let w = bounds.width, h = bounds.height, inner = w - 2 * pad
        // the body: square top (it hangs from the notch), round bottom corners, a 1 px hairline
        let b = bounds.insetBy(dx: 0.5, dy: 0.5), rad: CGFloat = 16, k: CGFloat = 0.45
        let body = NSBezierPath()
        body.move(to: NSPoint(x: b.minX, y: b.minY))
        body.line(to: NSPoint(x: b.maxX, y: b.minY))
        body.line(to: NSPoint(x: b.maxX, y: b.maxY - rad))
        body.curve(to: NSPoint(x: b.maxX - rad, y: b.maxY), controlPoint1: NSPoint(x: b.maxX, y: b.maxY - rad * k), controlPoint2: NSPoint(x: b.maxX - rad * k, y: b.maxY))
        body.line(to: NSPoint(x: b.minX + rad, y: b.maxY))
        body.curve(to: NSPoint(x: b.minX, y: b.maxY - rad), controlPoint1: NSPoint(x: b.minX + rad * k, y: b.maxY), controlPoint2: NSPoint(x: b.minX, y: b.maxY - rad * k))
        body.close()
        NSColor(red: 10/255, green: 10/255, blue: 10/255, alpha: 0.97).setFill(); body.fill()
        NSGraphicsContext.saveGraphicsState()
        body.addClip()
        NSGradient(starting: LIME.withAlphaComponent(0.07), ending: LIME.withAlphaComponent(0))?.draw(in: NSRect(x: 0, y: 0, width: w, height: 90), angle: 90)
        NSGraphicsContext.restoreGraphicsState()
        CREAM.withAlphaComponent(0.14).setStroke(); body.lineWidth = 1; body.stroke()
        // the top edge: a lime line that fades out to both sides, a short bright tick in the middle under the notch
        NSGradient(colors: [LIME.withAlphaComponent(0), LIME.withAlphaComponent(0.55), LIME.withAlphaComponent(0)])?.draw(in: NSRect(x: pad, y: 0, width: inner, height: 1), angle: 0)
        LIME.setFill(); NSBezierPath(roundedRect: NSRect(x: w / 2 - 14, y: 0, width: 28, height: 2), xRadius: 1, yRadius: 1).fill()
        for x in [CGFloat(8), w - 8] {                          // two small corner marks
            let m = NSBezierPath(); m.lineWidth = 1
            let d: CGFloat = x < w / 2 ? 6 : -6
            m.move(to: NSPoint(x: x, y: 14)); m.line(to: NSPoint(x: x, y: 8)); m.line(to: NSPoint(x: x + d, y: 8))
            LIME.withAlphaComponent(0.45).setStroke(); m.stroke()
        }

        // head row: the big dial, the state line, the version and machine
        drawDial(state, phase: phase, since: since, pulse: pulse, at: NSPoint(x: pad + 27, y: 20 + 27), box: 54, big: true)
        let tx = pad + 54 + 14, tw = w - tx - pad
        caps("THE LINE", 9, DIM, kern: 1.8, weight: .bold).draw(at: NSPoint(x: tx, y: 22))
        let (line, col) = stateLine
        // the state line: one line at 15 pt; a long one ("Claude (LAPTOP) answering · 12 s") goes to 13 pt and may wrap once
        var sl = NSAttributedString(string: line, attributes: [.font: NSFont.systemFont(ofSize: 15, weight: .semibold), .foregroundColor: col])
        if sl.size().width > tw {
            let para = NSMutableParagraphStyle(); para.lineBreakMode = .byWordWrapping
            sl = NSAttributedString(string: line, attributes: [.font: NSFont.systemFont(ofSize: 13, weight: .semibold), .foregroundColor: col, .paragraphStyle: para])
        }
        let sh = min(34, ceil(sl.boundingRect(with: NSSize(width: tw, height: 34), options: [.usesLineFragmentOrigin]).height))
        sl.draw(with: NSRect(x: tx, y: 36, width: tw, height: sh), options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
        let ver = state.version.isEmpty ? "—" : "v\(state.version)" + (state.machine.isEmpty ? "" : "  ·  \(state.machine)")
        let verText = caps(ver, 9, DIM, kern: 1.2, weight: .regular)
        let verAt = NSPoint(x: tx, y: max(60, 36 + sh + 4))
        verText.draw(at: verAt)
        if state.relayOn {   // the live relay: SYNC LIVE in lime, SYNC ERROR in red (Settings > 05 Sync says why)
            caps("  ·  " + (state.relayProblem ? "SYNC ERROR" : "SYNC LIVE"), 9, state.relayProblem ? RED : LIME, kern: 1.2,
                 weight: .regular).draw(at: NSPoint(x: verAt.x + verText.size().width, y: verAt.y))
        }

        func divider(_ y: CGFloat) { CREAM.withAlphaComponent(0.08).setFill(); NSRect(x: pad, y: y, width: inner, height: 1).fill() }
        func highlight(_ p: MenuPick, _ r: NSRect) {
            if hot == p { CREAM.withAlphaComponent(0.05).setFill(); NSBezierPath(roundedRect: r, xRadius: 8, yRadius: 8).fill() }
            if focus == p {
                let f = NSBezierPath(roundedRect: r.insetBy(dx: 0.75, dy: 0.75), xRadius: 8, yRadius: 8); f.lineWidth = 1.5
                LIME.withAlphaComponent(0.9).setStroke(); f.stroke()
            }
        }
        divider(86)

        // the newest AI line; a click opens the window
        if let r = rects[.latest] {
            highlight(.latest, r)
            caps("LATEST", 9, DIM).draw(at: NSPoint(x: pad, y: r.minY + 5))
            let go = caps("OPEN  →", 9, LIME.withAlphaComponent(hot == .latest || focus == .latest ? 1 : 0.55))
            go.draw(at: NSPoint(x: w - pad - go.size().width, y: r.minY + 5))
            let para = NSMutableParagraphStyle(); para.lineBreakMode = .byWordWrapping; para.lineSpacing = 1
            let t = NSMutableAttributedString()
            if !state.up || state.lastText.isEmpty {
                t.append(NSAttributedString(string: state.up ? "No AI message yet." : "The Line is not answering.", attributes: [.font: NSFont.systemFont(ofSize: 12), .foregroundColor: DIM, .paragraphStyle: para]))
            } else {
                let text = state.lastText.count > 90 ? String(state.lastText.prefix(90)).trimmingCharacters(in: .whitespaces) + "…" : state.lastText
                t.append(NSAttributedString(string: state.lastWho + "  ", attributes: [.font: NSFont.systemFont(ofSize: 12, weight: .semibold), .foregroundColor: LIME, .paragraphStyle: para]))
                t.append(NSAttributedString(string: text, attributes: [.font: NSFont.systemFont(ofSize: 12), .foregroundColor: CREAM.withAlphaComponent(0.86), .paragraphStyle: para]))
            }
            t.draw(with: NSRect(x: pad, y: r.minY + 20, width: inner, height: 31), options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
        }
        divider(156)

        // sessions (2+ only): "name   N NEW", a click opens the window at that session; 0 new = dim
        if let sy = sessionsY {
            caps("SESSIONS", 9, DIM).draw(at: NSPoint(x: pad, y: sy))
            let tail = NSMutableParagraphStyle(); tail.lineBreakMode = .byTruncatingTail
            for p in MenuView.sessionPicks {
                guard let r = rects[p], let sn = sessionAt(p) else { continue }
                highlight(p, r)
                let lit = sn.newAI > 0
                let count = caps(sn.newAI > 99 ? "99+ NEW" : "\(sn.newAI) NEW", 9, lit ? LIME : DIM.withAlphaComponent(0.7), kern: 1.2, weight: .bold)
                let cw = count.size().width
                count.draw(at: NSPoint(x: w - pad - cw, y: r.minY + (r.height - count.size().height) / 2))
                let name = sn.name.isEmpty ? sn.id : sn.name
                NSAttributedString(string: name, attributes: [.font: NSFont.systemFont(ofSize: 12, weight: lit ? .semibold : .regular),
                                                              .foregroundColor: lit ? CREAM : DIM, .paragraphStyle: tail])
                    .draw(with: NSRect(x: pad, y: r.minY + 4, width: inner - cw - 12, height: 16), options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
            }
            if let r = rects[.allSessions] {
                highlight(.allSessions, r)
                NSAttributedString(string: "All sessions…", attributes: [.font: NSFont.systemFont(ofSize: 12), .foregroundColor: CREAM.withAlphaComponent(0.7)])
                    .draw(at: NSPoint(x: pad, y: r.minY + 4))
                let go = caps("OPEN  →", 9, LIME.withAlphaComponent(hot == .allSessions || focus == .allSessions ? 1 : 0.55))
                go.draw(at: NSPoint(x: w - pad - go.size().width, y: r.minY + (r.height - go.size().height) / 2))
            }
            divider(quickY - 8)
        }

        // quick settings
        caps("QUICK SETTINGS", 9, DIM).draw(at: NSPoint(x: pad, y: quickY))
        let names: [Knob: (String, String)] = [.notify: ("NOTIFY", "alerts for new lines"), .motion: ("MOTION", "animations"), .voice: ("VOICE", "microphone, spoken replies")]
        for k in Knob.allCases {
            let p = MenuView.pick(k)
            guard let r = rects[p], let s = sw[k], let nm = names[k] else { continue }
            let label = nm.0, hint = k == .voice && !state.voiceWhy.isEmpty ? state.voiceWhy : nm.1
            highlight(p, r)
            let l = caps(label, 10.5, CREAM, kern: 1.4)
            l.draw(at: NSPoint(x: pad, y: r.minY + 8))
            NSAttributedString(string: hint, attributes: [.font: NSFont.systemFont(ofSize: 10.5), .foregroundColor: DIM])
                .draw(with: NSRect(x: pad + 62, y: r.minY + 8.5, width: inner - 62 - 46, height: 14), options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
            // the switch: lime when on (amber for Voice: the microphone is open), knob black; off = a faint track
            let tr = NSRect(x: w - pad - 34, y: r.minY + 6, width: 34, height: 18)
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current?.cgContext.setAlpha(s.pending ? 0.5 : 1)
            let track = NSBezierPath(roundedRect: tr, xRadius: 9, yRadius: 9)
            let onCol = k == .voice ? AMBER : LIME
            if s.on {
                let g = NSShadow(); g.shadowColor = onCol.withAlphaComponent(0.6); g.shadowBlurRadius = 6; g.set()
                onCol.setFill(); track.fill()
            } else {
                CREAM.withAlphaComponent(0.10).setFill(); track.fill()
                CREAM.withAlphaComponent(0.22).setStroke(); track.lineWidth = 1; track.stroke()
            }
            NSGraphicsContext.restoreGraphicsState()
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current?.cgContext.setAlpha(s.pending ? 0.5 : 1)
            let kx = s.on ? tr.maxX - 16 : tr.minX + 2
            (s.on ? NSColor(red: 10/255, green: 10/255, blue: 10/255, alpha: 1) : CREAM).setFill()
            NSBezierPath(ovalIn: NSRect(x: kx, y: tr.minY + 2, width: 14, height: 14)).fill()
            NSGraphicsContext.restoreGraphicsState()
            if !s.why.isEmpty {
                NSAttributedString(string: s.why, attributes: [.font: NSFont.systemFont(ofSize: 10), .foregroundColor: RED])
                    .draw(with: NSRect(x: pad, y: r.maxY - 1, width: inner, height: 14), options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
            }
        }

        // the two buttons
        func button(_ p: MenuPick, _ title: String, filled: Bool) {
            guard let r = rects[p] else { return }
            let path = NSBezierPath(roundedRect: r.insetBy(dx: 0.5, dy: 0.5), xRadius: 7, yRadius: 7)
            if filled {
                (hot == p ? (LIME.blended(withFraction: 0.25, of: .white) ?? LIME) : LIME).setFill(); path.fill()
            } else {
                CREAM.withAlphaComponent(hot == p ? 0.08 : 0.02).setFill(); path.fill()
                CREAM.withAlphaComponent(hot == p ? 0.6 : 0.3).setStroke(); path.lineWidth = 1; path.stroke()
            }
            if focus == p {
                let f = NSBezierPath(roundedRect: r.insetBy(dx: -2.5, dy: -2.5), xRadius: 9, yRadius: 9); f.lineWidth = 1.5
                LIME.setStroke(); f.stroke()
            }
            let a = caps(title, 10.5, filled ? NSColor(red: 10/255, green: 10/255, blue: 10/255, alpha: 1) : CREAM, kern: 1.4, weight: .bold)
            let z = a.size(); a.draw(at: NSPoint(x: r.midX - z.width / 2, y: r.midY - z.height / 2))
        }
        button(.open, "OPEN THE LINE", filled: true)
        button(.settings, "SETTINGS", filled: false)
        let foot = caps("ESC CLOSES   ·   TAB MOVES", 8.5, DIM.withAlphaComponent(0.7), kern: 1.4, weight: .regular)
        foot.draw(at: NSPoint(x: (w - foot.size().width) / 2, y: h - 14 - 11))
    }

    // pointer and keys
    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach { removeTrackingArea($0) }
        addTrackingArea(NSTrackingArea(rect: .zero, options: [.mouseMoved, .mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self, userInfo: nil))
    }
    override func mouseMoved(with e: NSEvent) { hot = pickAt(convert(e.locationInWindow, from: nil)) }
    override func mouseExited(with e: NSEvent) { hot = nil }
    override func mouseDown(with e: NSEvent) {
        if let p = pickAt(convert(e.locationInWindow, from: nil)) { onPick?(p) }
    }
    override func keyDown(with e: NSEvent) {
        let here = layout().rects
        let all = MenuPick.allCases.filter { here[$0] != nil }   // only what is in the menu now (session rows come and go)
        func move(_ d: Int) {
            guard let f = focus, let i = all.firstIndex(of: f) else { focus = d > 0 ? all.first : all.last; return }
            focus = all[(i + d + all.count) % all.count]
        }
        switch e.keyCode {
        case 53: onClose?()                                     // Esc
        case 48: move(e.modifierFlags.contains(.shift) ? -1 : 1) // Tab, shift-Tab
        case 125, 124: move(1)                                  // down, right
        case 126, 123: move(-1)                                 // up, left
        case 36, 76, 49: if let f = focus { onPick?(f) }        // Return, Enter, Space
        default: super.keyDown(with: e)
        }
    }
    override func cancelOperation(_ s: Any?) { onClose?() }
}

final class MenuPanel: NSPanel {                            // takes key focus (for Esc) without making the app active
    override func constrainFrameRect(_ r: NSRect, to s: NSScreen?) -> NSRect { r }
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

final class NotchPanel: NSPanel {                           // macOS moves a window out of the menu bar's strip unless told otherwise
    override func constrainFrameRect(_ r: NSRect, to s: NSScreen?) -> NSRect { r }
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

final class Notch {
    let panel: NSPanel
    let view = NotchView()
    var timer: Timer?, blink: Timer?, hover: Timer?, anim: Timer?
    var want = false               // open is wanted (the pointer is over it)
    var lin: CGFloat = 0           // the opening, 0..1, before easing
    var leftAt: Date?              // when the pointer left the open shape
    var seenFile = ""              // newest message file when the window was last in front
    var newest = ""                // newest message file (any kind) in the last read
    var readOnce = false           // a first answer came; it marks everything up to then as seen
    var openWindow: (() -> Void)?
    var openSession: ((String?) -> Void)?   // the window at one session ("#s=<id>"); nil = the window as it is
    var openSettings: (() -> Void)?
    var windowInFront: (() -> Bool)?
    // the menu under the notch
    let menuPanel: MenuPanel
    let menuView = MenuView()
    var menuOpen = false
    var monitors: [Any] = []        // click-outside watchers while the menu is open
    var keyBefore: NSWindow?        // the window that had key focus before the menu took it
    var pulseAnim: Timer?           // the new-message ring, 0.6 s
    let menuGap: CGFloat = 6        // between the open notch shape and the menu
    var motionOff = false          // the shared setting says motion off (settings.motion == false in the last read)
    // Motion is off when macOS Reduce Motion is on, or when The Line's own Motion setting is off.
    var reduce: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion || motionOff }
    // Reads may go out only once the server is known to be this app's own (bundled mode checks that first); a
    // server that did not prove it gets no read, so it never sees this app's page key.
    var allowed = !bundled

    init() {
        panel = NotchPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isOpaque = false; panel.backgroundColor = .clear; panel.hasShadow = false
        panel.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.mainMenuWindow)) + 2)   // above the menu bar, where the notch is
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        panel.hidesOnDeactivate = false; panel.isMovable = false
        panel.contentView = view
        menuPanel = MenuPanel(contentRect: NSRect(x: 0, y: 0, width: MenuView.width, height: 360), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        view.onClick = { [weak self] in self?.toggleMenu() }
        menuPanel.isOpaque = false; menuPanel.backgroundColor = .clear; menuPanel.hasShadow = true
        menuPanel.level = panel.level
        menuPanel.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        menuPanel.hidesOnDeactivate = false; menuPanel.isMovable = false; menuPanel.isReleasedWhenClosed = false
        menuPanel.contentView = menuView
        menuView.onPick = { [weak self] p in self?.pick(p) }
        menuView.onClose = { [weak self] in self?.closeMenu() }
        NotificationCenter.default.addObserver(forName: NSWindow.didResignKeyNotification, object: menuPanel, queue: .main) { [weak self] _ in
            self?.closeMenu()                                    // another window took the keys: the menu goes
        }
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in self?.place() }
    }

    func screen() -> NSScreen? { NSScreen.screens.first { $0.safeAreaInsets.top > 0 } ?? NSScreen.main ?? NSScreen.screens.first }

    func frame() -> NSRect {                                    // always the open size; see NotchView.t
        guard let s = screen() else { return .zero }
        let top = s.safeAreaInsets.top
        var nw: CGFloat = 0
        if top > 0, let l = s.auxiliaryTopLeftArea, let r = s.auxiliaryTopRightArea { nw = s.frame.width - l.width - r.width }
        view.notchW = nw
        // Measured on a photo of an M5 Max MacBook Pro (2026-12-03): the camera cutout is 59 pt wide, but macOS draws
        // its own pill around it (about 116 pt wide, from 6 pt below the top edge down to the safe-area line, a little
        // further right when it shows the microphone sign). So the closed shape is as tall as the whole menu bar, which
        // leaves the same margin under that pill as above it, and its two signs sit outside the pill, not under it.
        let bar = s.frame.maxY - s.visibleFrame.maxY
        view.notchH = top > 0 ? max(top, bar) : max(24, bar)
        view.closedW = nw > 0 ? nw + 2 * 35 + 2 * 36 : 150       // cutout + macOS's pill beyond it (35 a side) + one 36 pt ear a side
        let w: CGFloat = max(436, nw + 196), h: CGFloat = view.notchH + 104
        return NSRect(x: (s.frame.midX - w / 2).rounded(), y: s.frame.maxY - h, width: w, height: h)
    }
    func place() { panel.setFrame(frame(), display: true); if menuOpen { placeMenu() } }

    // The menu hangs under the open notch shape, centred on the screen; its height follows its rows.
    func menuFrame() -> NSRect {
        let f = panel.frame, h = menuView.layout().height
        return NSRect(x: (f.midX - MenuView.width / 2).rounded(), y: f.minY - menuGap - h, width: MenuView.width, height: h)
    }
    func placeMenu() { menuPanel.setFrame(menuFrame(), display: true) }

    func toggleMenu() { menuOpen ? closeMenu() : openMenu() }
    func openMenu() {
        guard allowed, !menuOpen else { return }                // bundled: only after the server proved it is ours
        menuOpen = true
        want = true; leftAt = nil; animate()                     // the hover shape stays open under it
        menuView.state = view.state; menuView.since = view.since; menuView.phase = view.phase
        menuView.focus = nil; menuView.hot = nil
        placeMenu()
        keyBefore = NSApp.keyWindow
        menuPanel.makeKeyAndOrderFront(nil)                      // key, for Esc; the panel does not activate the app
        menuPanel.makeFirstResponder(menuView)
        let outside: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        if let g = NSEvent.addGlobalMonitorForEvents(matching: outside, handler: { [weak self] _ in self?.closeMenu() }) { monitors.append(g) }
        if let l = NSEvent.addLocalMonitorForEvents(matching: outside, handler: { [weak self] e in
            guard let self = self else { return e }
            if e.window !== self.menuPanel && e.window !== self.panel { self.closeMenu() }   // the notch's own click toggles
            return e
        }) { monitors.append(l) }
    }
    func closeMenu() {
        guard menuOpen else { return }
        menuOpen = false
        monitors.forEach { NSEvent.removeMonitor($0) }; monitors = []
        menuPanel.orderOut(nil)
        for k in Knob.allCases { menuView.sw[k]?.why = "" }
        if let w = keyBefore, w.isVisible, NSApp.isActive { w.makeKey() }
        keyBefore = nil
    }
    func pick(_ p: MenuPick) {
        if let k = MenuView.knob(p) { flip(k, to: !(menuView.sw[k]?.on ?? false)); return }
        let session: String? = p == .latest ? menuView.state.latestTarget : menuView.sessionAt(p)?.id
        closeMenu(); close()
        if p == .settings { openSettings?() }
        else if let id = session { openSession?(id) }
        else { openWindow?() }                                  // Open The Line, All sessions…, LATEST with one session
    }

    // A switch in the menu. It shows the asked-for side at once (dimmed), sends the change, and on any answer but a
    // plain yes goes back and says why in one line. Notify and Motion: POST /api/settings with a partial object;
    // Voice: POST /api/voice {"on": bool}. report (tests) gets the route, the body and the HTTP status.
    func flip(_ k: Knob, to on: Bool, report: ((String, String, Int) -> Void)? = nil) {
        guard let cur = menuView.sw[k], !cur.pending else { return }
        let was = cur.on
        menuView.sw[k] = Switch(on: on, pending: true, why: "")
        let path = k == .voice ? "/api/voice" : "/api/settings"
        let body: [String: Any] = k == .voice ? ["on": on] : [k.rawValue: on]
        post(path, body) { [weak self] code, j, err in
            guard let self = self else { return }
            let text = String(data: (try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])) ?? Data(), encoding: .utf8) ?? ""
            report?(path, text, code)
            var why = ""
            if code == 200 {
                if k == .voice {
                    let now = j?["on"] as? Bool
                    if now != on {
                        let st = (j?["status"] as? String) ?? "", d = (j?["detail"] as? String) ?? ""
                        why = [st, d].filter { !$0.isEmpty }.joined(separator: ": ")
                        if why.isEmpty { why = "Voice did not switch \(on ? "on" : "off")" }
                    }
                } else if let v = (j?["settings"] as? [String: Any])?[k.rawValue] as? Bool, v != on {
                    why = "The Line kept it \(v ? "on" : "off")"
                }
            } else {
                why = (j?["error"] as? String) ?? (j?["problem"] as? String) ?? err ?? "HTTP \(code)"
            }
            let ok = why.isEmpty
            self.menuView.sw[k] = Switch(on: ok ? on : was, pending: false, why: ok ? "" : "Not changed: " + why)
            if self.menuOpen { self.placeMenu() }               // a reason line makes the menu taller
            note("menu: \(k.rawValue) \(on ? "on" : "off"): \(ok ? "done" : "not changed (\(why))")")
            if ok {
                var st = self.view.state
                switch k {
                case .notify: st.notify = on
                case .motion: st.motion = on; self.motionOff = !on
                case .voice: st.voiceOn = on
                }
                self.apply(st)
            }
        }
    }
    // POST with the page key, only to a server that is allowed (bundled: it proved it holds this app's key).
    // done(status, answer, problem): status -1 when nothing was sent, 0 when nothing came back.
    func post(_ path: String, _ body: [String: Any], _ done: @escaping (Int, [String: Any]?, String?) -> Void) {
        guard allowed else {
            note("menu: \(path) not sent: the server on \(PORT) has not proved it is this app's own")
            done(-1, nil, "not sent: the server on this port is not this app's own"); return
        }
        guard let key = pageKey() else { done(-1, nil, "the page key in local/page_token cannot be read"); return }
        guard let url = URL(string: "http://127.0.0.1:\(PORT)" + path), let b = try? JSONSerialization.data(withJSONObject: body) else { done(-1, nil, "bad request"); return }
        var r = URLRequest(url: url); r.httpMethod = "POST"; r.timeoutInterval = 15; r.cachePolicy = .reloadIgnoringLocalCacheData
        r.setValue(key, forHTTPHeaderField: "X-Line-Token"); r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        r.httpBody = b
        proofSession.dataTask(with: r) { d, resp, err in
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let j = d.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            DispatchQueue.main.async { done(code, j, code == 0 ? (err?.localizedDescription ?? "no answer") : nil) }
        }.resume()
    }

    // Where the pointer is decides open or closed, read 20 times a second from the pointer's place on the screen.
    // No enter/leave events, so nothing can flicker: it opens over the closed shape, stays open over the open
    // shape, and closes 0.25 s after the pointer has left.
    func watch() {
        if menuOpen { leftAt = nil; if !want { want = true; animate() }; return }   // the menu holds it open
        let f = panel.frame, m = NSEvent.mouseLocation
        let cw = view.closedW
        let closed = NSRect(x: f.midX - cw / 2, y: f.maxY - view.notchH, width: cw, height: view.notchH + 1)
        let inside = (want ? f : closed).contains(m)
        if inside { leftAt = nil; if !want { want = true; animate() } }
        else if want {
            if leftAt == nil { leftAt = Date() }
            if Date().timeIntervalSince(leftAt!) > 0.25 { want = false; leftAt = nil; animate() }
        }
    }
    func animate() {
        if reduce { lin = want ? 1 : 0; view.t = lin; return }
        guard anim == nil else { return }
        anim = Timer.scheduledTimer(withTimeInterval: 1.0 / 60, repeats: true) { [weak self] tm in
            guard let self = self else { tm.invalidate(); return }
            let goal: CGFloat = self.want ? 1 : 0
            if self.reduce { self.lin = goal; self.view.t = goal; tm.invalidate(); self.anim = nil; return }   // switched off mid-way
            let step: CGFloat = (1.0 / 60) / 0.2                 // 0.2 s end to end
            var v = self.lin + (goal > self.lin ? step : -step)
            if abs(goal - v) < step { v = goal }
            self.lin = max(0, min(1, v))
            self.view.t = 1 - pow(1 - self.lin, 3)                // fast at first, soft at the end
            if self.lin == goal { tm.invalidate(); self.anim = nil }
        }
        RunLoop.main.add(anim!, forMode: .common)
    }
    func close() { want = false; leftAt = nil; animate() }

    func show() {
        if timer != nil { read(); return }                       // already shown: one fresh read, no second set of timers
        place(); panel.orderFrontRegardless()
        read()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.read() }
        hover = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in self?.watch() }
        hover?.tolerance = 0.02
        RunLoop.main.add(hover!, forMode: .common)
        note("notch shown (notch \(Int(view.notchW)) x \(Int(view.notchH)) pt, panel at \(panel.frame))")
    }
    func hide() {
        closeMenu()
        for x in [timer, blink, hover, anim, pulseAnim] { x?.invalidate() }
        timer = nil; blink = nil; hover = nil; anim = nil; pulseAnim = nil; want = false; lin = 0; view.t = 0
        panel.orderOut(nil)
    }

    func get(_ path: String, _ done: @escaping (Any?) -> Void) {
        guard let url = URL(string: "http://127.0.0.1:\(PORT)" + path) else { done(nil); return }
        var r = URLRequest(url: url); r.timeoutInterval = 2.5; r.cachePolicy = .reloadIgnoringLocalCacheData
        let token = (try? String(contentsOfFile: data + "/local/page_token", encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        r.setValue(token, forHTTPHeaderField: "X-Line-Token")
        URLSession.shared.dataTask(with: r) { d, resp, _ in
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200
            let j = ok ? d.flatMap { try? JSONSerialization.jsonObject(with: $0) } : nil
            DispatchQueue.main.async { done(j) }
        }.resume()
    }

    // One read: GET /api/peek?after=<seenFile>. It does not count as "the page is open" on the server.
    func read() {
        guard allowed else { return }
        // Message files start with a timestamp ("2026..."), so "0" is older than any of them: after an empty room
        // was marked seen, every AI message counts. An empty after would make the server count nothing (null).
        let since = readOnce && seenFile.isEmpty ? "0" : seenFile
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))
        let after = since.addingPercentEncoding(withAllowedCharacters: allowed) ?? ""
        peek("/api/peek?after=" + after) { [weak self] j in
            guard let self = self, self.allowed else { return }
            var st = self.view.state
            guard let s = j as? [String: Any] else { st.up = false; st.working = []; self.apply(st); return }
            st.up = true
            // server 0.15.0 and later: settings {notify, motion, presence, presence_pos}; without it, as before
            self.motionOff = ((s["settings"] as? [String: Any])?["motion"] as? Bool) == false
            st.setup = (s["setup_needed"] as? Bool) ?? false
            st.working = []; st.ready = 0
            for m in (s["members"] as? [[String: Any]]) ?? [] {
                let id = m["id"] as? String ?? "", name = m["name"] as? String ?? id
                switch m["state"] as? String ?? "" {
                case "working": st.working.append(name)
                case "idle": st.ready += 1
                default: break                                  // off / unavailable / problem / unknown
                }
            }
            let v = s["voice"] as? [String: Any]
            st.voiceOn = (v?["on"] as? Bool) ?? false
            let vs = v?["status"] as? String ?? ""
            st.voiceWhy = !st.voiceOn && !["off", ""].contains(vs) ? vs : ""   // "no local model on this machine", "problem"
            let set = s["settings"] as? [String: Any]
            st.notify = (set?["notify"] as? Bool) ?? false
            st.motion = (set?["motion"] as? Bool) ?? true
            let rl = s["relay"] as? [String: Any]
            st.relayOn = (rl?["on"] as? Bool) ?? false
            st.relayProblem = (rl?["problem"] as? Bool) ?? false
            st.version = s["version"] as? String ?? ""
            st.machine = s["machine"] as? String ?? ""
            // the switches follow the server, except one whose change is still out
            for (k, val) in [(Knob.notify, st.notify), (.motion, st.motion), (.voice, st.voiceOn)] where !(self.menuView.sw[k]?.pending ?? false) {
                self.menuView.sw[k]?.on = val
            }
            if let a = s["newest_ai"] as? [String: Any] {
                let from = a["from"] as? String ?? ""
                st.lastName = (a["name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? from
                let text = (a["text"] as? String ?? "").replacingOccurrences(of: "\n", with: " ")
                st.lastText = String(text.prefix(220))
            } else { st.lastName = ""; st.lastText = "" }
            // server 0.16 and later: sessions [{id, name, new_ai}] and newest_session; without them, as before
            if let list = s["sessions"] as? [[String: Any]] {
                st.sessions = list.compactMap { e in
                    guard let id = e["id"] as? String, !id.isEmpty else { return nil }
                    return LineSession(id: id, name: (e["name"] as? String) ?? id, newAI: max(0, (e["new_ai"] as? Int) ?? 0))
                }
                st.newestSession = s["newest_session"] as? String
            } else { st.sessions = nil; st.newestSession = nil }
            self.newest = s["newest"] as? String ?? ""
            let first = !self.readOnce
            self.readOnce = true
            var front = self.windowInFront?() ?? false
            #if TESTHOOK
            if ProcessInfo.processInfo.environment["LINE_TEST_SUM"] != nil { front = false }   // the test window is in front
            #endif
            if let ss = st.sessions {
                // The server counts per session for this viewer, so the count stands from the first read on; the
                // window in front still reads as "seen", as before.
                if first || front { self.seenFile = self.newest }
                st.unread = front ? 0 : ss.reduce(0) { $0 + $1.newAI }
            } else if first || front { self.seenFile = self.newest; st.unread = 0 }
            else { st.unread = s["new_ai_after"] as? Int ?? 0 }
            self.apply(st, ring: !first)                       // no ring for what was already there at launch
            #if TESTHOOK
            if first { self.testMenu("own") }
            self.testSum(first: first)
            #endif
        }
    }
    // Where read() gets its answer: GET, or in a test build the file LINE_TEST_PEEK names (a fake peek).
    func peek(_ path: String, _ done: @escaping (Any?) -> Void) {
        #if TESTHOOK
        if let f = ProcessInfo.processInfo.environment["LINE_TEST_PEEK"] {
            let j = fm.contents(atPath: f).flatMap { try? JSONSerialization.jsonObject(with: $0) }
            DispatchQueue.main.async { done(j) }; return
        }
        #endif
        get(path, done)
    }
    func seen() { seenFile = newest; var st = view.state; st.unread = 0; view.state = st; menuView.state = st }

    func apply(_ st: NotchState, ring ringOK: Bool = true) {
        let rose = ringOK && st.unread > view.state.unread
        let tall = menuView.layout().height
        view.state = st; menuView.state = st
        if menuOpen && menuView.layout().height != tall { placeMenu() }   // session rows came or went
        if st.working.isEmpty { view.since = nil } else if view.since == nil { view.since = Date() }
        menuView.since = view.since
        if rose && !reduce { ring() }
        let busy = !st.working.isEmpty && !reduce                // the ring turns only while an AI is answering
        if busy && blink == nil {
            blink = Timer.scheduledTimer(withTimeInterval: 1.0 / 30, repeats: true) { [weak self] _ in
                guard let v = self?.view, let m = self?.menuView else { return }
                v.phase = (v.phase + (1.0 / 30) / 1.6).truncatingRemainder(dividingBy: 1); v.needsDisplay = true
                m.phase = v.phase; if self?.menuOpen ?? false { m.needsDisplay = true }
            }
            RunLoop.main.add(blink!, forMode: .common)
        } else if !busy, let b = blink { b.invalidate(); blink = nil; view.phase = 0.5; menuView.phase = 0.5 }
        if !busy { menuView.needsDisplay = true }
    }
    // One lime ring goes out from both dials (the ear and the menu's) over 0.6 s. Never with motion off.
    func ring() {
        pulseAnim?.invalidate()
        let start = Date()
        pulseAnim = Timer.scheduledTimer(withTimeInterval: 1.0 / 60, repeats: true) { [weak self] tm in
            guard let self = self else { tm.invalidate(); return }
            let p = CGFloat(Date().timeIntervalSince(start) / 0.6)
            if p >= 1 || self.reduce { self.view.pulse = nil; self.menuView.pulse = nil; tm.invalidate(); self.pulseAnim = nil; return }
            self.view.pulse = p; self.menuView.pulse = p
        }
        RunLoop.main.add(pulseAnim!, forMode: .common)
    }

    #if TESTHOOK
    func picture(_ path: String) {                              // the panel's own drawing as PNGs
        place()
        let real = view.state
        var busy = real; busy.working = ["Claude (LAPTOP)"]        // made-up states, for the pictures only
        var news = real; news.unread = 3
        var quiet = real; quiet.up = true; quiet.working = []; quiet.unread = 0; quiet.ready = max(1, real.ready)
        var off = quiet; off.ready = 0
        // sessions (server 0.16): three, 0 / 2 / 5 new, one with a long name; the newest AI line is in "Thesis"
        var sess = quiet; sess.unread = 7; sess.lastName = "Local model"
        sess.lastText = "Here is the short version: the sync ran twice because the clock on the other machine is ahead by about four minutes."
        sess.sessions = [LineSession(id: "main", name: "Main room", newAI: 0), LineSession(id: "thesis", name: "Thesis", newAI: 2),
                         LineSession(id: "trip", name: "Trip: flights, hotels, day plans, a packing list and the long booking thread", newAI: 5)]
        sess.newestSession = "thesis"
        var many = sess                                         // six: four rows and "All sessions…"
        many.sessions! += [LineSession(id: "garden", name: "Garden", newAI: 1), LineSession(id: "taxes", name: "Taxes 2026", newAI: 0),
                           LineSession(id: "desk", name: "DESK hardware", newAI: 0)]
        for (name, o, st, since) in [("closed", CGFloat(0), real, nil as Date?), ("open", 1, real, nil), ("half", 0.5, real, nil),
                                     ("closed-answering", 0, busy, Date(timeIntervalSinceNow: -12)), ("open-answering", 1, busy, Date(timeIntervalSinceNow: -12)),
                                     ("closed-new", 0, news, nil), ("open-new", 1, news, nil), ("closed-unavailable", 0, off, nil),
                                     ("closed-pulse", 0, news, nil), ("open-sessions", 1, sess, nil)] {
            view.state = st; view.since = since; view.phase = 0.5; view.t = o
            view.pulse = name == "closed-pulse" ? 0.35 : nil       // the new-message ring, a third of the way out
            guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { continue }
            view.cacheDisplay(in: view.bounds, to: rep)
            try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path + "-" + name + ".png"))
            note("notch picture: \(name) panel \(Int(view.bounds.width)) x \(Int(view.bounds.height)) pt, shape \(view.shape), state \(view.headline), unread \(st.unread)")
        }
        // the menu, as it hangs under the open shape: one picture of both, on a grey stand-in for the desktop
        var talk = busy; talk.lastName = "Local model"
        talk.lastText = "Here is the short version: the sync ran twice because the clock on the other machine is ahead by about four minutes, so the second round saw new files."
        let saved = menuView.sw
        view.pulse = nil; menuView.pulse = nil
        var why = saved; why[.voice]?.why = "Not changed: no local model on this machine"
        for (name, st, since, sw) in [("menu", quiet, nil as Date?, saved), ("menu-answering", talk, Date(timeIntervalSinceNow: -12), saved),
                                      ("menu-unavailable", off, nil, why), ("menu-sessions", sess, nil, saved), ("menu-sessions-many", many, nil, saved)] {
            view.state = st; view.since = since; view.phase = 0.5; view.t = 1
            menuView.state = st; menuView.since = since; menuView.phase = 0.5; menuView.sw = sw; menuView.focus = name == "menu" ? .notify : nil
            menuView.setFrameSize(menuFrame().size)
            guard let a = view.bitmapImageRepForCachingDisplay(in: view.bounds), let m = menuView.bitmapImageRepForCachingDisplay(in: menuView.bounds) else { continue }
            view.cacheDisplay(in: view.bounds, to: a); menuView.cacheDisplay(in: menuView.bounds, to: m)
            let nb = view.bounds.size, mb = menuView.bounds.size, sc: CGFloat = 2
            let W = nb.width, H = nb.height + menuGap + mb.height + 24
            guard let out = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(W * sc), pixelsHigh: Int(H * sc), bitsPerSample: 8, samplesPerPixel: 4,
                                             hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { continue }
            out.size = NSSize(width: W, height: H)
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: out)
            NSColor(white: 0.32, alpha: 1).setFill(); NSRect(x: 0, y: 0, width: W, height: H).fill()
            a.draw(in: NSRect(x: 0, y: H - nb.height, width: nb.width, height: nb.height), from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: false, hints: nil)
            m.draw(in: NSRect(x: ((W - mb.width) / 2).rounded(), y: H - nb.height - menuGap - mb.height, width: mb.width, height: mb.height),
                   from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: false, hints: nil)
            NSGraphicsContext.restoreGraphicsState()
            try? out.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path + "-" + name + ".png"))
            note("notch picture: \(name) menu \(Int(mb.width)) x \(Int(mb.height)) pt at x \(((W - mb.width) / 2).rounded()) of \(Int(W)), \(Int(menuGap)) pt under the open shape, state \(menuView.stateLine.0)")
        }
        menuView.sw = saved; menuView.focus = nil; menuView.state = real; menuView.since = nil
        view.state = real; view.since = nil; view.t = 0; view.pulse = nil
    }

    // LINE_TEST_SUM=<file>: after the second read (the first one that counts on an older server), two lines: the count
    // the dial shows and the session a click on LATEST opens ("window" = the window as it is); then quit. The window
    // counts as not in front for this test. With LINE_TEST_PEEK the reads are that file.
    var sumTested = false
    func testSum(first: Bool) {
        guard let path = ProcessInfo.processInfo.environment["LINE_TEST_SUM"], !sumTested else { return }
        if first { read(); return }
        sumTested = true
        let st = view.state
        try? ("\(st.unread)\n\(st.latestTarget ?? "window")\n").write(toFile: path, atomically: true, encoding: .utf8)
        note("test sum: \(st.unread) \(st.latestTarget ?? "window") (sessions: \(st.sessions.map { "\($0.count)" } ?? "none"))")
        NSApp.terminate(nil)
    }

    // LINE_TEST_MENU=<file>: after the first read (or the ownership decision, when the server is not this app's own),
    // Notify on then off and Motion off then on, through flip() like a click on a switch; one line per request with the
    // route, the body and the HTTP status (-1 = not sent), then quit. LINE_TEST_MENU_VOICE=1 adds Voice on, but only
    // when the server says it is not set up yet: it then refuses with 409 before anything is switched.
    var menuTested = false
    func testMenu(_ owner: String) {
        guard let path = ProcessInfo.processInfo.environment["LINE_TEST_MENU"], !menuTested else { return }
        menuTested = true
        var lines = ["owner \(owner)"]
        var steps: [(Knob, Bool)] = [(.notify, true), (.notify, false), (.motion, false), (.motion, true)]
        if ProcessInfo.processInfo.environment["LINE_TEST_MENU_VOICE"] == "1" {
            if view.state.setup { steps.append((.voice, true)) } else { lines.append("voice skipped: the server is set up, so a switch-on would really start Voice") }
        }
        func next(_ i: Int) {
            guard i < steps.count else {
                lines.append("switches now: " + Knob.allCases.map { "\($0.rawValue)=\(self.menuView.sw[$0]!.on)" + (self.menuView.sw[$0]!.why.isEmpty ? "" : " (\(self.menuView.sw[$0]!.why))") }.joined(separator: " "))
                try? (lines.joined(separator: "\n") + "\n").write(toFile: path, atomically: true, encoding: .utf8)
                note("test menu: \(lines.count) lines")
                NSApp.terminate(nil); return
            }
            let (k, on) = steps[i]
            flip(k, to: on) { route, body, code in lines.append("POST \(route) \(body) \(code)") }
            // flip answers on the main queue; wait for it before the next step
            func wait() { if self.menuView.sw[k]?.pending ?? false { DispatchQueue.main.asyncAfter(deadline: .now() + 0.05, execute: wait) } else { next(i + 1) } }
            wait()
        }
        next(0)
    }
    #endif
}

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, NSMenuItemValidation {
    let notch = Notch()
    var notchItem: NSMenuItem?
    var window: NSWindow!
    var web: WKWebView!
    var tries = 0
    var startedHere = false
    var launchedServer = false     // this launch started a server.py (never reset)
    var foreign = false            // bundled mode: the server on the port did not prove it is this app's own
    var saving: URL?
    var wantHash: String?          // the notch menu's Settings or a session: set the page's hash once the page is in
    #if TESTHOOK
    var ownReported = false
    var pageReported = false
    #endif

    func applicationDidFinishLaunching(_ n: Notification) {
        if bundled {                                           // which python3 server.py will run with (see findPython)
            if let (p, v) = findPython() {
                chosenPython = p
                note("python: \(p) (\(v))\(p == bundledPython ? ", the one inside the app" : ", from this Mac")")
            } else {
                note("python: none found (no Python 3.9 or newer inside the app or on this Mac); nothing is started")
            }
            #if TESTHOOK
            // LINE_TEST_PYTHON=<file>: the chosen interpreter's path (or "none"), then quit; no window, no server.
            if let path = ProcessInfo.processInfo.environment["LINE_TEST_PYTHON"] {
                try? ((chosenPython ?? "none") + "\n").write(toFile: path, atomically: true, encoding: .utf8)
                exit(0)
            }
            #endif
        }
        let cfg = WKWebViewConfiguration()
        // The normal (kept) store: the page remembers its own switches (Notify me) between starts. The server
        // sends every answer with "no-store", so an old page is never shown from a cache.
        web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self; web.uiDelegate = self
        web.setValue(false, forKey: "drawsBackground")
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "The Line"
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(red: 10/255, green: 10/255, blue: 10/255, alpha: 1)
        window.titlebarAppearsTransparent = true
        window.minSize = NSSize(width: 520, height: 420)
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("TheLineMain")
        window.isReleasedWhenClosed = false                    // closing the window leaves the app in the notch
        window.delegate = self
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        note("window opened (\(bundled ? "bundled, program \(program), data \(data)" : "root \(program)"), port \(PORT))")
        connect()
        notch.openWindow = { [weak self] in self?.showWindow() }
        notch.openSettings = { [weak self] in self?.showSettings() }
        notch.openSession = { [weak self] id in self?.showSession(id) }
        notch.windowInFront = { [weak self] in (self?.window.isKeyWindow ?? false) && NSApp.isActive }
        UserDefaults.standard.register(defaults: ["notch": true])
        if UserDefaults.standard.bool(forKey: "notch") && notch.allowed { notch.show() }   // bundled: after the proof (connectBundled)
        #if TESTHOOK
        if let p = ProcessInfo.processInfo.environment["LINE_TEST_NOTCH"] {
            DispatchQueue.main.asyncAfter(deadline: .now() + 4) { self.notch.picture(p) }
        }
        #endif
    }

    func showWindow() {
        window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true)
        if web.url == nil { tries = 0; startedHere = false; connect() }
        notch.seen()
    }
    // The page opens its settings panel on "#settings" (its hashchange); "" first, so it opens again even when the
    // address already ends in #settings from an earlier time.
    func showSettings() { showWindow(); setHash("settings") }
    // A session from the notch menu: the window, at "#s=<id>". nil = the window as it is.
    func showSession(_ id: String?) {
        showWindow()
        guard let id = id else { return }
        let safe = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))
        guard let enc = id.addingPercentEncoding(withAllowedCharacters: safe), !enc.isEmpty else { return }
        setHash(SESSION_HASH + enc)
    }
    // hash: only letters, digits, "-._~%=" (settings, or SESSION_HASH + a percent-encoded id), so it is safe in the quotes.
    func setHash(_ hash: String) {
        if let u = web.url, u.host == "127.0.0.1", (u.port ?? 80) == PORT, !foreign {
            web.evaluateJavaScript("location.hash = ''; location.hash = '\(hash)';") { _, e in if let e = e { note("hash \(hash): \(e.localizedDescription)") } }
        } else { wantHash = hash }
    }
    func windowDidBecomeKey(_ n: Notification) { notch.seen() }
    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows: Bool) -> Bool { showWindow(); return true }
    @objc func toggleNotch(_ s: Any?) {
        guard !foreign else { return }
        let on = !UserDefaults.standard.bool(forKey: "notch")
        UserDefaults.standard.set(on, forKey: "notch")
        if on { notch.show() } else { notch.hide() }
        notchItem?.state = on ? .on : .off
        note("notch \(on ? "on" : "off")")
    }

    func connect() {
        if bundled && chosenPython == nil {                    // no Python 3.9+: say so, start nothing, ask nothing
            web.loadHTMLString(needsPythonPage(), baseURL: nil); return
        }
        if bundled { connectBundled(); return }
        serverUp { up in
            if up { self.web.load(URLRequest(url: HOME)); return }
            if !self.startedHere {
                self.startedHere = true
                if let why = startServer() { self.show(why); return }
            }
            self.tries += 1
            if self.tries > 20 {                               // about 15 seconds
                self.show("server.py was started but nothing answers on 127.0.0.1:\(PORT) after 15 seconds. The last lines of the log say why.")
                return
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.75) { self.connect() }
        }
    }

    // Bundled mode: whatever answers on the port must prove it is this app's own before its page is shown, the notch
    // reads it or the Stop item acts on it (see checkOwner). A server this launch started is checked the same way.
    func connectBundled() {
        checkOwner { r in
            switch r {
            case .own:
                self.foreign = false
                note("attached: the server on \(PORT) proved it holds this app's page key\(self.launchedServer ? " (started by this launch)" : "")")
                self.web.load(URLRequest(url: HOME))
                self.notch.allowed = true
                if UserDefaults.standard.bool(forKey: "notch") { self.notch.show() }
                #if TESTHOOK
                self.testOwn(self.launchedServer ? "started" : "own")
                #endif
            case .foreign(let why):
                self.foreign = true
                self.notch.allowed = false; self.notch.hide()
                note("not attached: another server answers on \(PORT): \(why). Its page is not loaded and nothing is sent to it.")
                self.web.loadHTMLString(otherPage(), baseURL: nil)
                #if TESTHOOK
                self.notch.testMenu("foreign")
                self.testOwn("foreign")
                #endif
            case .nothing, .silent:
                if case .nothing = r, !self.startedHere {      // only when nothing listens: never a second server
                    self.startedHere = true
                    if let why = startServer() { self.show(why); return }
                    self.launchedServer = true
                }
                self.tries += 1
                if self.tries > 20 {
                    self.show(self.startedHere ? "server.py was started but nothing answers on 127.0.0.1:\(PORT) after 15 seconds. The last lines of the log say why."
                                               : "Something holds 127.0.0.1:\(PORT) but does not answer. Nothing was started; look at what runs on that port.")
                    return
                }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.75) { self.connect() }
            }
        }
    }

    // "Open that one": the other server's page, loaded as a plain attach. Only the page address is asked for; this
    // app's page key is never sent (the notch stays off and Stop does not act while it shows).
    func openOther() {
        note("opening the other The Line on \(PORT), as asked")
        web.load(URLRequest(url: HOME))
    }

    #if TESTHOOK
    // LINE_TEST_OWN=<file>: one word after the ownership decision (own, foreign or started), then quit; a server this
    // launch started is stopped first through the normal stop path.
    func testOwn(_ word: String) {
        guard let path = ProcessInfo.processInfo.environment["LINE_TEST_OWN"], !ownReported else { return }
        ownReported = true
        try? (word + "\n").write(toFile: path, atomically: true, encoding: .utf8)
        note("test own: \(word)")
        if word == "started" { stopNow() } else { NSApp.terminate(nil) }
    }
    #endif

    func show(_ why: String) { note("problem: " + why); web.loadHTMLString(problemPage(why), baseURL: nil) }

    // With the notch on, closing the window leaves the app there; with it off, closing the window quits as before.
    // Showing another folder's The Line the notch is off, so closing the window quits.
    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { foreign || !UserDefaults.standard.bool(forKey: "notch") }

    func validateMenuItem(_ m: NSMenuItem) -> Bool {
        if m.action == #selector(stopLine(_:)) || m.action == #selector(toggleNotch(_:)) { return !foreign }
        return true
    }

    // Only the local page loads in this window. Any other link opens in the normal browser.
    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = a.request.url else { decisionHandler(.cancel); return }
        if a.shouldPerformDownload { decisionHandler(.download); return }   // the page's own "save as a file" (Export chat)
        if u.scheme == "line" {
            decisionHandler(.cancel)
            switch u.host {
            case "quit": DispatchQueue.main.async { NSApp.terminate(nil) }
            case "other": if foreign { openOther() }
            default: tries = 0; startedHere = false; connect()
            }
            return
        }
        if u.scheme == "about" || (u.host == "127.0.0.1" && (u.port ?? 80) == PORT && u.scheme == "http") { decisionHandler(.allow); return }
        if u.scheme == "http" || u.scheme == "https" { NSWorkspace.shared.open(u) }
        decisionHandler(.cancel)
    }
    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let u = a.request.url, u.scheme == "http" || u.scheme == "https" {
            if u.host == "127.0.0.1" && (u.port ?? 80) == PORT { w.load(a.request) } else { NSWorkspace.shared.open(u) }
        }
        return nil
    }
    // A file the page hands over (Export chat) is saved where the owner says, through the normal Mac save panel.
    func webView(_ w: WKWebView, decidePolicyFor r: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let disp = ((r.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? "").lowercased()
        decisionHandler(disp.hasPrefix("attachment") || !r.canShowMIMEType ? .download : .allow)
    }
    func webView(_ w: WKWebView, navigationAction: WKNavigationAction, didBecome d: WKDownload) { d.delegate = self }
    func webView(_ w: WKWebView, navigationResponse: WKNavigationResponse, didBecome d: WKDownload) { d.delegate = self }
    func download(_ d: WKDownload, decideDestinationUsing r: URLResponse, suggestedFilename name: String, completionHandler: @escaping (URL?) -> Void) {
        #if TESTHOOK
        if let dir = ProcessInfo.processInfo.environment["LINE_TEST_SAVE"] {
            let to = URL(fileURLWithPath: dir).appendingPathComponent(name)
            try? fm.removeItem(at: to); saving = to; completionHandler(to); return
        }
        #endif
        let panel = NSSavePanel()
        panel.nameFieldStringValue = name
        panel.canCreateDirectories = true
        panel.beginSheetModal(for: window) { r in
            guard r == .OK, let to = panel.url else { note("save cancelled: \(name)"); completionHandler(nil); return }
            try? fm.removeItem(at: to)                     // the owner said "Replace" in the panel; WebKit will not overwrite
            self.saving = to; completionHandler(to)
        }
    }
    func downloadDidFinish(_ d: WKDownload) { note("saved: \(saving?.path ?? "?")") }
    func download(_ d: WKDownload, didFailWithError e: Error, resumeData: Data?) {
        note("save failed: \(e.localizedDescription)")
        let a = NSAlert(); a.messageText = "The file was not saved."; a.informativeText = e.localizedDescription
        a.beginSheetModal(for: window) { _ in }
    }

    func webView(_ w: WKWebView, didFinish nav: WKNavigation!) {
        #if TESTHOOK
        // LINE_TEST_PAGE=<file>: the first page this window shows (also the app's own pages: needs Python, problem,
        // another The Line) as its text in <file> and a picture in <file>.png, then quit. It does not stop a server this
        // launch started; meant for runs that start none (e.g. LINE_TEST_NO_SYSTEM_PYTHON=1).
        if let path = ProcessInfo.processInfo.environment["LINE_TEST_PAGE"], !pageReported {
            pageReported = true
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                w.evaluateJavaScript("document.body.innerText") { r, _ in
                    try? ((r as? String ?? "") + "\n").write(toFile: path, atomically: true, encoding: .utf8)
                    w.takeSnapshot(with: nil) { img, _ in
                        if let t = img?.tiffRepresentation, let b = NSBitmapImageRep(data: t), let png = b.representation(using: .png, properties: [:]) {
                            try? png.write(to: URL(fileURLWithPath: path + ".png"))
                        }
                        note("test page: \(path)")
                        NSApp.terminate(nil)
                    }
                }
            }
            return
        }
        #endif
        guard w.url?.host == "127.0.0.1" else { return }
        note("page loaded: \(w.title ?? "") \(w.url?.absoluteString ?? "")")
        if let h = wantHash, !foreign && (w.url?.port ?? 80) == PORT {
            wantHash = nil
            w.evaluateJavaScript("location.hash = ''; location.hash = '\(h)';", completionHandler: nil)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) {   // proof for the log that the page is alive, not blank
            w.evaluateJavaScript("document.body.innerText.length + ' characters on the page'") { r, _ in
                note("page alive: \(r as? String ?? "no answer from the page")")
                #if TESTHOOK
                if ProcessInfo.processInfo.environment["LINE_TEST_STOP"] != nil { self.stopNow() }   // the Stop item without its question
                if let js = ProcessInfo.processInfo.environment["LINE_TEST_JS"] {   // test builds only (build.sh --test)
                    w.evaluateJavaScript(js) { r, e in note("test js: \(r.map { "\($0)" } ?? "") \(e?.localizedDescription ?? "")") }
                }
                #endif
            }
        }
    }
    func webView(_ w: WKWebView, didFail nav: WKNavigation!, withError e: Error) { show("The page did not load: \(e.localizedDescription)") }
    func webView(_ w: WKWebView, didFailProvisionalNavigation nav: WKNavigation!, withError e: Error) {
        if (e as NSError).code == NSURLErrorCancelled { return }
        show("The page did not load: \(e.localizedDescription)")
    }
    func webViewWebContentProcessDidTerminate(_ w: WKWebView) { note("web content process ended; reloading"); connect() }

    // The paperclip: the page's own file field opens the normal Mac file panel.
    func webView(_ w: WKWebView, runOpenPanelWith p: WKOpenPanelParameters, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = p.allowsMultipleSelection
        panel.canChooseDirectories = false
        panel.beginSheetModal(for: window) { r in completionHandler(r == .OK ? panel.urls : nil) }
    }
    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = m; a.beginSheetModal(for: window) { _ in completionHandler() }
    }
    func webView(_ w: WKWebView, runJavaScriptConfirmPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert(); a.messageText = m; a.addButton(withTitle: "OK"); a.addButton(withTitle: "Cancel")
        a.beginSheetModal(for: window) { r in completionHandler(r == .alertFirstButtonReturn) }
    }

    @objc func reload(_ s: Any?) { tries = 0; startedHere = false; connect() }
    // "Stop The Line": the server's own clean stop (POST /api/shutdown with the page key from local/page_token).
    // It finishes a running room sync, stops running answers, switches Voice off and exits. Then this app quits.
    @objc func stopLine(_ s: Any?) {
        guard !foreign else { return }                     // not ours: this app does not stop it
        let a = NSAlert()
        a.messageText = "Stop The Line on this Mac?"
        a.informativeText = "Running timers are lost, Voice goes off and this Mac goes quiet in the room until The Line is started again. Quit alone leaves it running."
        a.addButton(withTitle: "Stop The Line"); a.addButton(withTitle: "Cancel")
        a.beginSheetModal(for: window) { r in if r == .alertFirstButtonReturn { self.stopNow() } }
    }
    func stopNow() {
        guard !foreign else { note("stop refused: the server on \(PORT) is not this app's own"); return }
        guard let token = (try? String(contentsOfFile: data + "/local/page_token", encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines), !token.isEmpty else {
            show("The page key in local/page_token could not be read, so The Line was not stopped."); return
        }
        var r = URLRequest(url: HOME.appendingPathComponent("api/shutdown")); r.httpMethod = "POST"; r.timeoutInterval = 10
        r.setValue(token, forHTTPHeaderField: "X-Line-Token"); r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        r.httpBody = "{}".data(using: .utf8)
        note("stop asked")
        URLSession.shared.dataTask(with: r) { _, resp, err in
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            DispatchQueue.main.async {
                if code != 200 {
                    self.show("The Line did not accept the stop (\(code == 0 ? (err?.localizedDescription ?? "no answer") : "HTTP \(code)")). It is still running. An older version has no stop: update it, or end server.py in Activity Monitor.")
                    return
                }
                self.waitGone(0)
            }
        }.resume()
    }
    func waitGone(_ n: Int) {                                  // up to about 25 s (a room sync may be finishing)
        serverUp { up in
            if !up { note("stopped: nothing answers on 127.0.0.1:\(PORT) any more"); NSApp.terminate(nil); return }
            if n > 50 { self.show("The stop was accepted but The Line still answers after 25 seconds. It was not forced; look at the log."); return }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.waitGone(n + 1) }
        }
    }
    @objc func openLog(_ s: Any?) { NSWorkspace.shared.open(URL(fileURLWithPath: data + "/local/server.log")) }
}

func menus(_ d: App) {
    let main = NSMenu()
    func add(_ title: String, _ items: [NSMenuItem]) { let i = NSMenuItem(); let m = NSMenu(title: title); items.forEach { m.addItem($0) }; i.submenu = m; main.addItem(i) }
    func item(_ t: String, _ a: Selector?, _ k: String, target: AnyObject? = nil) -> NSMenuItem { let i = NSMenuItem(title: t, action: a, keyEquivalent: k); i.target = target; return i }
    add("The Line", [item("About The Line", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""), .separator(),
                     item("Hide The Line", #selector(NSApplication.hide(_:)), "h"), .separator(),
                     item("Quit (The Line keeps running)", #selector(NSApplication.terminate(_:)), "q"),
                     item("Stop The Line…", #selector(App.stopLine(_:)), "", target: d)])
    add("Edit", [item("Undo", Selector(("undo:")), "z"), item("Redo", Selector(("redo:")), "Z"), .separator(),
                 item("Cut", #selector(NSText.cut(_:)), "x"), item("Copy", #selector(NSText.copy(_:)), "c"),
                 item("Paste", #selector(NSText.paste(_:)), "v"), item("Select All", #selector(NSText.selectAll(_:)), "a")])
    let ni = item("Show in the Notch", #selector(App.toggleNotch(_:)), "", target: d)
    UserDefaults.standard.register(defaults: ["notch": true])
    ni.state = UserDefaults.standard.bool(forKey: "notch") ? .on : .off
    d.notchItem = ni
    add("View", [item("Reload", #selector(App.reload(_:)), "r", target: d), item("Show Server Log", #selector(App.openLog(_:)), "l", target: d), .separator(), ni])
    add("Window", [item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"), item("Close", #selector(NSWindow.performClose(_:)), "w")])
    NSApp.mainMenu = main
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
menus(delegate)
app.run()
