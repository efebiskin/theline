import CryptoKit
import Foundation
import Security

/// A relay item as the relay hands it out: sealed, with the sender's device id.
public struct RelayItem: Equatable {
    public let seq: Int
    public let id: String
    public let from: String
    public let blob: String
}

public enum RelayProblem: Error, Equatable {
    case pinMismatch          // the certificate is not the pinned one: nothing was sent
    case answer(Int, String?) // the relay answered with an error status
    case tooLarge             // an answer over maxAnswer bytes: not read
    case badAnswer
    case notPaired
}

/// The relay's wire (relay/relay.py), the same as relay_sync.Wire: HTTPS to a self-signed certificate whose
/// SHA-256 (first 16 bytes) is pinned. The pin is checked inside the TLS handshake, before the request (and its
/// token) is sent; a mismatch cancels the connection. Plain http only with an all-zero pin to a loopback address
/// (tests), which PairingPayload.parse already enforces and init checks again.
public final class RelayClient {
    public static let maxAnswer = 16 * 1024 * 1024   // relay_sync.MAX_ANSWER: a hostile relay cannot fill memory

    let base: URL
    let host: String
    let pin: Data
    public var token: String?
    private var session: URLSession!
    private let pinCheck: PinDelegate

    public init(host: String, port: Int, pin: Data, token: String? = nil) throws {
        let plain = pin == Data(count: 16)
        if plain && !Hex.isLoopback(host) { throw PairingPayload.Problem.plainAwayFromThisComputer }
        guard pin.count == 16 else { throw PairingPayload.Problem.badField("pin") }
        var c = URLComponents()
        c.scheme = plain ? "http" : "https"
        c.host = host
        c.port = port
        guard let u = c.url else { throw PairingPayload.Problem.badField("relay") }
        self.base = u
        self.host = host
        self.pin = pin
        self.token = token
        self.pinCheck = PinDelegate(host: host, pin: pin)
        let cfg = URLSessionConfiguration.ephemeral   // no cookies, no cache, no credential store on disk
        cfg.httpCookieStorage = nil
        cfg.urlCache = nil
        cfg.urlCredentialStorage = nil
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.tlsMinimumSupportedProtocolVersion = .TLSv12
        cfg.httpAdditionalHeaders = ["User-Agent": "TheLine-phone/1"]
        session = URLSession(configuration: cfg, delegate: pinCheck, delegateQueue: nil)
    }

    public convenience init(payload p: PairingPayload, token: String? = nil) throws {
        try self.init(host: p.host, port: p.port, pin: p.pin, token: token)
    }

    public func close() { session.invalidateAndCancel() }

    static func leafMatches(_ trust: SecTrust, pin: Data) -> Bool {
        guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first else { return false }
        let der = SecCertificateCopyData(leaf) as Data
        let got = Data(SHA256.hash(data: der)).prefix(16)
        guard got.count == pin.count else { return false }
        var diff: UInt8 = 0
        for (a, b) in zip(got, pin) { diff |= a ^ b }   // constant time
        return diff == 0
    }

    // MARK: calls

    func call(_ method: String, _ path: String, body: [String: Any]? = nil, timeout: Double = 20) async throws -> [String: Any] {
        guard let url = URL(string: path, relativeTo: base) else { throw RelayProblem.badAnswer }
        var r = URLRequest(url: url, timeoutInterval: timeout)
        r.httpMethod = method
        r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let t = token { r.setValue("Bearer " + t, forHTTPHeaderField: "Authorization") }
        if let b = body { r.httpBody = try JSONSerialization.data(withJSONObject: b) }
        if pinCheck.failed { throw RelayProblem.pinMismatch }
        let bytes: URLSession.AsyncBytes, resp: URLResponse
        do {
            (bytes, resp) = try await session.bytes(for: r)
        } catch {
            if pinCheck.failed { throw RelayProblem.pinMismatch }
            throw error
        }
        if resp.expectedContentLength > Int64(RelayClient.maxAnswer) { bytes.task.cancel(); throw RelayProblem.tooLarge }
        var raw = Data()
        for try await b in bytes {
            raw.append(b)
            if raw.count > RelayClient.maxAnswer { bytes.task.cancel(); throw RelayProblem.tooLarge }
        }
        let ans = (raw.isEmpty ? [:] : (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any]) ?? [:]
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        if status >= 400 || status == 0 {
            throw RelayProblem.answer(status, (ans["error"] ?? ans["problem"]).map { String(describing: $0).prefix(200).description })
        }
        return ans
    }

    /// Trade the one-use invite for this device's token. Returns (token, device id); sets self.token.
    public func enroll(invite: String, device: String) async throws -> (token: String, deviceID: String) {
        let ans = try await call("POST", "/v1/enroll", body: ["invite": invite, "device": device])
        guard let t = ans["token"] as? String, !t.isEmpty, let id = ans["device_id"] as? String, !id.isEmpty else {
            throw RelayProblem.badAnswer
        }
        token = t
        return (t, id)
    }

    /// The room's events after seq `after`, waiting up to `wait` s for one (long poll). (items, next cursor)
    public func events(after: Int, wait: Int = 0) async throws -> ([RelayItem], Int?) {
        let ans = try await call("GET", "/v1/events?after=\(after)&wait=\(max(0, wait))", timeout: Double(wait) + 15)
        var out: [RelayItem] = []
        for case let e as [String: Any] in (ans["events"] as? [Any]) ?? [] {
            guard let seq = (e["seq"] as? NSNumber)?.intValue, let id = e["id"] as? String,
                  let blob = e["blob"] as? String else { continue }
            out.append(RelayItem(seq: seq, id: id, from: String(describing: e["from"] ?? ""), blob: blob))
        }
        return (out, (ans["next"] as? NSNumber)?.intValue)
    }

    public func post(id: String, blob: String) async throws {
        _ = try await call("POST", "/v1/events", body: ["id": id, "blob": blob])
    }
}

/// The pin check, as URLSession's delegate. A class of its own with the SDK's exact @Sendable signatures: a method
/// that only nearly matches is never seen by Objective-C, and URLSession then silently does its default handling.
final class PinDelegate: NSObject, URLSessionDelegate, URLSessionTaskDelegate, @unchecked Sendable {
    let host: String
    let pin: Data
    private let lock = NSLock()
    private var _failed = false
    var failed: Bool { lock.withLock { _failed } }

    init(host: String, pin: Data) { (self.host, self.pin) = (host, pin) }

    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping @Sendable (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else {
            completionHandler(.cancelAuthenticationChallenge, nil)   // no client certificates, no passwords
            return
        }
        if RelayClient.leafMatches(trust, pin: pin) && challenge.protectionSpace.host == host {
            completionHandler(.useCredential, URLCredential(trust: trust))   // trust comes from the pin, not a CA
        } else {
            lock.withLock { _failed = true }   // sticky: a client that met a wrong certificate stays refused
            completionHandler(.cancelAuthenticationChallenge, nil)
        }
    }

    // URLSession.bytes(for:) hands the challenge to the task-level method; data(for:) to the session-level one.
    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping @Sendable (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        urlSession(session, didReceive: challenge, completionHandler: completionHandler)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)   // never follow a redirect: the token goes to the pinned relay or nowhere
    }
}
