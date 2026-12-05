#!/usr/bin/env python3
"""Self-test of relay/relay.py (1.1.0).

Runs real relays inside this process on 127.0.0.1 only (plain HTTP, and TLS with a fresh self-signed certificate
when openssl is found) and checks every rule over real HTTP: invites, tokens, events, long polls, live events,
rooms kept apart, quotas, retention, revoking, limits on slow and oversized requests, the certificate pin and what
the log may show. Everything lives in a temp folder that is removed at the end; nothing leaves this machine.

Run from the app folder:  python3 tools/relay_selftest.py   (Windows: py -3 tools\\relay_selftest.py)
Exit code 0 = every check passed.
"""
import base64
import hashlib
import http.client
import importlib.util
import io
import json
import os
import secrets
import shutil
import socket
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("line_relay", os.path.join(HERE, "relay", "relay.py"))
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)

QUIET = True
_real_log = R.Handler.log_message
R.Handler.log_message = lambda self, fmt, *a: None if QUIET else _real_log(self, fmt, *a)

results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print("%-4s | %-66s | %s" % ("PASS" if ok else "FAIL", label[:66], str(detail)[:120]), flush=True)


class PinMismatch(Exception):
    pass


class Client:
    """The way a device talks to the relay: over TLS it checks the certificate's SHA-256 on the connection it is
    about to use, BEFORE it sends a token. Plain HTTP only for the loopback tests."""

    def __init__(self, port, token=None, pin=None, timeout=30):
        self.port, self.token, self.pin, self.timeout = port, token, pin, timeout

    def conn(self):
        if self.pin is None:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
            c.connect()
            return c
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE   # trust comes from the pin below, not from a certificate authority
        c = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=self.timeout, context=ctx)
        c.connect()
        der = c.sock.getpeercert(binary_form=True)
        if hashlib.sha256(der).hexdigest() != self.pin:
            c.close()
            raise PinMismatch("certificate pin does not match; nothing was sent")
        return c

    def req(self, method, path, body=None, headers=None, token=True):
        c = self.conn()
        h = dict(headers or {})
        if token and self.token:
            h["Authorization"] = "Bearer " + self.token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        try:
            c.request(method, path, body=data, headers=h)
            r = c.getresponse()
            raw = r.read()
            try:
                obj = json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                obj = None
            return r.status, obj, dict(r.getheaders())
        finally:
            c.close()


def hexid():
    return secrets.token_hex(16)


def b64(n):
    raw = os.urandom(n)
    return raw, base64.b64encode(raw).decode("ascii")


def start(data, tls=None, **limits):
    relay = R.Relay(data, **limits)
    srv = R.RelayServer("127.0.0.1", 0, relay, tls)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    return srv, relay, srv.server_address[1]


def raw_conn(port, timeout=5):
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    return s


def closed_within(sock, seconds):
    """True when the server closes this connection within seconds (whatever it still sends first is read away)."""
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return False
        sock.settimeout(left)
        try:
            if sock.recv(65536) == b"":
                return True
        except (socket.timeout, TimeoutError):
            return False
        except OSError:
            return True


def fresh(relay):
    """Every test comes from 127.0.0.1, so failed tokens of earlier checks would count against the next one."""
    with relay.hits_lock:
        relay.hits.clear()


def in_thread(fn):
    box = {}

    def run():
        t0 = time.monotonic()
        box["result"] = fn()
        box["took"] = time.monotonic() - t0
    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th, box


TEST_LIMITS = dict(max_blob=2048, max_live=256, room_quota=6000, wait_max=3.0, header_timeout=1.0, body_timeout=2.0,
                   max_conns=8, waiters_per_device=2, bad_auth_per_ip=5, enroll_per_ip=100, device_rate=1000.0,
                   device_burst=1000)

tmp = tempfile.mkdtemp(prefix="line_relay_test_")
servers = []
try:
    # ================================================================== plain HTTP on loopback
    data = os.path.join(tmp, "plain")
    srv, relay, port = start(data, **TEST_LIMITS)
    servers.append(srv)
    anon = Client(port)

    st, obj, hdr = anon.req("GET", "/v1/health")
    check("health answers without a token", st == 200 and obj == {"ok": True, "relay": R.VERSION}, obj)
    check("Server header names no Python version", hdr.get("Server", "").strip() == "line-relay", hdr.get("Server"))
    st, obj, _ = anon.req("GET", "/v1/nothing")
    check("unknown route: 404", st == 404, st)

    room1 = relay.new_room()
    inv, _ = relay.make_invite(room1)
    check("an invite is 10 random bytes as 20 hex", len(inv) == 20 and len(bytes.fromhex(inv)) == 10, len(inv))
    st, obj, _ = anon.req("POST", "/v1/enroll", {"invite": inv, "device": "DESK"})
    ok = st == 200 and obj["room"] == room1 and obj["token"].startswith("ld_")
    check("enroll with a fresh invite gives a token", ok, st)
    A = Client(port, obj["token"]) if ok else Client(port, "ld_x")
    a_id = obj["device_id"] if ok else ""
    st, obj, _ = anon.req("POST", "/v1/enroll", {"invite": inv, "device": "OTHER"})
    check("the same invite a second time: 401", st == 401, st)

    inv_old, _ = relay.make_invite(room1)
    relay.db.execute("UPDATE invites SET expires=? WHERE hash=?", (time.time() - 1, R.sha(inv_old)))
    st, _, _ = anon.req("POST", "/v1/enroll", {"invite": inv_old, "device": "LATE"})
    check("an expired invite: 401", st == 401, st)
    st, _, _ = anon.req("POST", "/v1/enroll", {"invite": "0" * 20, "device": "GUESS"})
    check("a made-up invite: 401", st == 401, st)

    st, obj, _ = A.req("POST", "/v1/invites")
    inv_b = obj["invite"] if st == 200 else ""
    check("a device makes an invite for its room", st == 200 and len(inv_b) == 20 and obj["expires"] > time.time(), st)
    st, obj, _ = anon.req("POST", "/v1/enroll", {"invite": inv_b, "device": "DESK"})
    check("a name taken in the room: 409", st == 409, st)
    st, obj, _ = anon.req("POST", "/v1/enroll", {"invite": inv_b, "device": "desk"})
    check("the same name in other letter case: 409", st == 409, st)
    st, obj, _ = anon.req("POST", "/v1/enroll", {"invite": inv_b, "device": "../etc"})
    check("a device name with a slash: 400", st == 400, st)
    st, obj, _ = anon.req("POST", "/v1/enroll", {"invite": inv_b, "device": "LAPTOP"})
    ok = st == 200 and obj["room"] == room1
    check("...the invite was not used up by those: enroll LAPTOP", ok, st)
    B = Client(port, obj["token"]) if ok else Client(port, "ld_x")
    b_id = obj["device_id"] if ok else ""

    blobs = b""
    for name in ("relay.db", "relay.db-wal"):
        path = os.path.join(data, name)
        if os.path.exists(path):
            with open(path, "rb") as f:
                blobs += f.read()
    check("tokens are not stored, only their SHA-256",
          A.token.encode() not in blobs and B.token.encode() not in blobs and R.sha(A.token).encode() in blobs,
          "db + wal searched")
    check("invites are not stored, only their SHA-256", inv.encode() not in blobs and inv_b.encode() not in blobs, "")

    fresh(relay)
    st, _, _ = anon.req("GET", "/v1/events?after=0")
    check("events without a token: 401", st == 401, st)
    st, _, _ = Client(port, "ld_" + "x" * 43).req("GET", "/v1/events?after=0")
    check("events with a made-up token: 401", st == 401, st)
    st, _, _ = anon.req("GET", "/v1/events?after=0", headers={"Authorization": "Basic " + A.token})
    check("a token in the wrong scheme: 401", st == 401, st)

    e1, raw1 = hexid(), None
    raw1, enc1 = b64(100)
    st, obj, _ = A.req("POST", "/v1/events", {"id": e1, "blob": enc1, "from": "d_ffffffffffffffff", "from_name": "LAPTOP"})
    check("post an event: seq 1", st == 200 and obj == {"seq": 1, "dup": False}, obj)
    st, obj, _ = A.req("POST", "/v1/events", {"id": e1, "blob": enc1})
    check("the same id and body again: 200, same seq, dup", st == 200 and obj == {"seq": 1, "dup": True}, obj)
    st, obj, _ = A.req("POST", "/v1/events", {"id": e1, "blob": b64(100)[1]})
    check("the same id with another body: 409", st == 409, st)
    for label, body in (("an id that is not 32 hex: 400", {"id": "XYZ", "blob": enc1}),
                        ("an id in capitals: 400", {"id": e1.upper(), "blob": enc1}),
                        ("a blob that is not base64: 400", {"id": hexid(), "blob": "!!!!"}),
                        ("an empty blob: 400", {"id": hexid(), "blob": ""}),
                        ("a body that is a list: 400", ["x"])):
        st, _, _ = A.req("POST", "/v1/events", body)
        check(label, st == 400, st)
    st, obj, _ = A.req("POST", "/v1/events", {"id": hexid(), "blob": b64(2049)[1]})
    check("a sealed event over max_blob: 413", st == 413, st)

    # A body bigger than the cap is refused from its headers alone; the relay never reads it.
    s = raw_conn(port)
    s.sendall(("POST /v1/events HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nContent-Type: application/json\r\n"
               "Content-Length: 99999999\r\n\r\n" % A.token).encode())
    s.settimeout(3)
    first = s.recv(200).decode("latin-1")
    check("a 99 MB Content-Length: 413 before any body is read", first.startswith("HTTP/1.1 413"), first[:20])
    check("...and the connection is closed", closed_within(s, 2), "")
    s.close()
    s = raw_conn(port)
    s.sendall(("POST /v1/events HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nTransfer-Encoding: chunked\r\n\r\n"
               % A.token).encode())
    s.settimeout(3)
    first = s.recv(200).decode("latin-1")
    check("chunked bodies are refused: 411", first.startswith("HTTP/1.1 411"), first[:20])
    s.close()
    s = raw_conn(port)
    s.sendall(("POST /v1/events HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\n\r\n" % A.token).encode())
    s.settimeout(3)
    first = s.recv(200).decode("latin-1")
    check("a POST without Content-Length: 411", first.startswith("HTTP/1.1 411"), first[:20])
    s.close()

    st, obj, _ = B.req("GET", "/v1/events?after=0")
    ev = (obj or {}).get("events") or [{}]
    check("the other device receives it", st == 200 and len(ev) == 1 and ev[0].get("id") == e1, st)
    check("...from = the sender's device id (not what the body claimed)", ev[0].get("from") == a_id, ev[0].get("from"))
    check("...from_name = the sender's enroll name (not what the body claimed)", ev[0].get("from_name") == "DESK",
          ev[0].get("from_name"))
    check("...the sealed bytes come back unchanged", base64.b64decode(ev[0].get("blob", "")) == raw1, "")
    check("...next and head = 1", obj.get("next") == 1 and obj.get("head") == 1, (obj.get("next"), obj.get("head")))

    t0 = time.monotonic()
    st, obj, _ = B.req("GET", "/v1/events?after=-1&wait=3")
    check("after=-1: no events, next = head, at once", st == 200 and obj["events"] == [] and obj["next"] == 1
          and time.monotonic() - t0 < 1.0, (obj, round(time.monotonic() - t0, 2)))
    st, _, _ = B.req("GET", "/v1/events?after=-2")
    check("after=-2: 400", st == 400, st)
    st, _, _ = B.req("GET", "/v1/events?after=x")
    check("after not a number: 400", st == 400, st)

    th, box = in_thread(lambda: B.req("GET", "/v1/events?after=1&wait=3"))
    time.sleep(0.4)
    e2 = hexid()
    A.req("POST", "/v1/events", {"id": e2, "blob": b64(50)[1]})
    th.join(5)
    st, obj, _ = box.get("result", (0, {}, {}))
    check("a waiting poll returns as soon as an event arrives",
          st == 200 and [e["id"] for e in obj["events"]] == [e2] and box["took"] < 1.5, round(box.get("took", 9), 2))
    t0 = time.monotonic()
    st, obj, _ = B.req("GET", "/v1/events?after=2&wait=1")
    took = time.monotonic() - t0
    check("a poll with nothing new waits its time, then answers empty", st == 200 and obj["events"] == []
          and obj["next"] == 2 and 0.9 <= took < 2.0, round(took, 2))
    t0 = time.monotonic()
    st, obj, _ = B.req("GET", "/v1/events?after=2&wait=99")
    took = time.monotonic() - t0
    check("wait is capped at wait_max", st == 200 and took < 4.0, round(took, 2))

    th, box = in_thread(lambda: B.req("GET", "/v1/events?after=2&wait=3"))
    time.sleep(0.4)
    _, live_enc = b64(40)
    st, obj, _ = A.req("POST", "/v1/live", {"blob": live_enc})
    th.join(5)
    lst, lobj, _ = box.get("result", (0, {}, {}))
    check("a live event reaches a waiting poll", st == 200 and obj == {"delivered": 1} and lst == 200
          and lobj["live"] == [{"from": a_id, "from_name": "DESK", "blob": live_enc}] and lobj["events"] == [], lobj)
    st, obj, _ = B.req("GET", "/v1/events?after=0")
    check("...and is never stored", st == 200 and len(obj["events"]) == 2 and obj["head"] == 2, obj.get("head"))
    st, obj, _ = A.req("POST", "/v1/live", {"blob": live_enc})
    check("a live event with nobody waiting: delivered 0", st == 200 and obj == {"delivered": 0}, obj)
    st, _, _ = A.req("POST", "/v1/live", {"blob": b64(257)[1]})
    check("a live event over max_live: 413", st == 413, st)

    ths = [in_thread(lambda: B.req("GET", "/v1/events?after=2&wait=2")) for _ in range(2)]
    time.sleep(0.4)
    st, _, _ = B.req("GET", "/v1/events?after=2&wait=2")
    check("a third open poll from one device: 429", st == 429, st)
    for th, _ in ths:
        th.join(5)

    room2 = relay.new_room()
    st, obj, _ = anon.req("POST", "/v1/enroll", {"invite": relay.make_invite(room2)[0], "device": "DESK"})
    C = Client(port, obj["token"])
    check("the same name in another room is fine", st == 200 and obj["room"] == room2, st)
    st, obj, _ = C.req("GET", "/v1/events?after=0")
    check("rooms are apart: room 2 sees none of room 1's events", st == 200 and obj["events"] == [] and obj["head"] == 0, obj)
    st, obj, _ = C.req("POST", "/v1/events", {"id": e1, "blob": b64(10)[1]})
    check("event ids are per room", st == 200 and obj["seq"] == 1, obj)
    st, _, _ = C.req("DELETE", "/v1/devices/" + a_id)
    check("a device cannot revoke a device of another room: 404", st == 404, st)
    st, obj, _ = A.req("GET", "/v1/devices")
    devs = (obj or {}).get("devices") or []
    check("the device list: names and ids, no token or hash", st == 200 and sorted(d["name"] for d in devs) == ["DESK", "LAPTOP"]
          and all(set(d) == {"id", "name", "created", "last_seen", "revoked"} for d in devs), [d.get("name") for d in devs])

    # ---- quota: nothing a device has not received is ever dropped
    room3 = relay.new_room()
    P = Client(port, anon.req("POST", "/v1/enroll", {"invite": relay.make_invite(room3)[0], "device": "P"})[1]["token"])
    Q = Client(port, anon.req("POST", "/v1/enroll", {"invite": relay.make_invite(room3)[0], "device": "Q"})[1]["token"])
    seqs = [P.req("POST", "/v1/events", {"id": hexid(), "blob": b64(1500)[1]})[1].get("seq") for _ in range(4)]
    st, obj, _ = P.req("POST", "/v1/events", {"id": hexid(), "blob": b64(1500)[1]})
    check("a full room refuses a new event: 507", seqs == [1, 2, 3, 4] and st == 507, (seqs, st))
    st, obj, _ = Q.req("GET", "/v1/events?after=0")
    check("...and still holds every event nobody has received", len(obj["events"]) == 4, len(obj["events"]))
    Q.req("GET", "/v1/events?after=4")
    st, obj, _ = P.req("POST", "/v1/events", {"id": hexid(), "blob": b64(1500)[1]})
    check("one device has received all: still full (the other has not)", st == 507, st)
    P.req("GET", "/v1/events?after=4")
    st, obj, _ = P.req("POST", "/v1/events", {"id": hexid(), "blob": b64(1500)[1]})
    check("every device has received 1-4: they are removed, seq goes on at 5", st == 200 and obj["seq"] == 5, obj)
    st, obj, _ = Q.req("GET", "/v1/events?after=0")
    check("...a poll from 0 now sees only seq 5", [e["seq"] for e in obj["events"]] == [5] and obj["head"] == 5, obj["head"])

    # ---- retention
    relay.prune_old(time.time() + 31 * 86400)
    st, obj, _ = B.req("GET", "/v1/events?after=0")
    check("events older than 30 days are removed", st == 200 and obj["events"] == [] and obj["head"] == 2, obj)
    st, obj, _ = A.req("POST", "/v1/events", {"id": hexid(), "blob": b64(10)[1]})
    check("...and seq never restarts (3, not 1)", st == 200 and obj["seq"] == 3, obj)

    # ---- revoke
    st, obj, _ = A.req("DELETE", "/v1/devices/" + b_id)
    check("revoke a device of the room", st == 200 and obj == {"revoked": b_id}, obj)
    fresh(relay)
    st, _, _ = B.req("GET", "/v1/events?after=0")
    check("...its token stops working at once: 401", st == 401, st)
    st, _, _ = A.req("DELETE", "/v1/devices/" + b_id)
    check("...revoking it again: 404", st == 404, st)
    st, _, _ = A.req("DELETE", "/v1/devices/xyz")
    check("revoke with a malformed id: 400", st == 400, st)
    st, obj, _ = anon.req("POST", "/v1/enroll", {"invite": A.req("POST", "/v1/invites")[1]["invite"], "device": "LAPTOP"})
    check("a revoked device's name is free again", st == 200, st)

    # ---- slow and idle connections
    s = raw_conn(port)
    s.sendall(b"GET /v1/health HTTP/1.1\r\n")
    check("headers not finished within header_timeout: connection closed", closed_within(s, 2.5), "")
    s.close()
    idle = [raw_conn(port) for _ in range(8)]
    time.sleep(0.3)
    extra = raw_conn(port)
    extra.sendall(b"GET /v1/health HTTP/1.1\r\nHost: x\r\n\r\n")
    check("past max_conns a new connection is closed at once", closed_within(extra, 1.0), "")
    extra.close()
    for s in idle:
        s.close()
    time.sleep(1.5)
    st, _, _ = anon.req("GET", "/v1/health")
    check("...and the relay serves again once they are gone", st == 200, st)

    # ---- failed tokens per address (valid tokens are never refused for their address)
    fresh(relay)
    bad = Client(port, "ld_" + "y" * 43)
    codes = [bad.req("GET", "/v1/events?after=0")[0] for _ in range(6)]
    check("failed tokens from one address: 401 x5, then 429", codes == [401] * 5 + [429], codes)
    st, _, _ = A.req("GET", "/v1/events?after=0")
    check("...a valid token from the same address still works", st == 200, st)

    # ---- what the log may show
    global_quiet = QUIET
    QUIET = False
    buf = io.StringIO()
    with redirect_stdout(buf):
        A.req("GET", "/v1/events?after=1&wait=0")
        logged_invite = "abcdef" + "0" * 14
        anon.req("POST", "/v1/enroll", {"invite": logged_invite, "device": "X"})
        time.sleep(0.2)
    QUIET = global_quiet
    log = buf.getvalue()
    check("the log has one line per request", log.count("/v1/") >= 2, log.strip().replace("\n", " | ")[:110])
    check("...and no token, invite, query or Bearer in it",
          "ld_" not in log and logged_invite not in log and "after=" not in log and "Bearer" not in log, "")

    # ---- the command line
    check("plain HTTP is allowed only on loopback", R.plain_allowed("127.0.0.1") and R.plain_allowed("::1")
          and not R.plain_allowed("0.0.0.0") and not R.plain_allowed("198.51.100.7"), "")
    err = io.StringIO()
    old = sys.stderr
    sys.stderr = err
    try:
        code = R.main(["serve", "--data", os.path.join(tmp, "cli"), "--plain", "--host", "0.0.0.0", "--port", "1"])
    finally:
        sys.stderr = old
    check("serve --plain on 0.0.0.0 refuses to start", code == 2 and "loopback" in err.getvalue(), code)
    out = io.StringIO()
    with redirect_stdout(out):
        R.main(["new-room", "--data", os.path.join(tmp, "cli"), "--json"])
    nr = json.loads(out.getvalue())
    out = io.StringIO()
    with redirect_stdout(out):
        code = R.main(["invite", "--data", os.path.join(tmp, "cli"), "--room", nr["room"], "--json"])
    check("new-room and invite work from the command line", code == 0 and len(json.loads(out.getvalue())["invite"]) == 20, "")
    err = io.StringIO()
    old = sys.stderr
    sys.stderr = err
    try:
        code = R.main(["invite", "--data", os.path.join(tmp, "cli"), "--room", "r_0000000000000000"])
    finally:
        sys.stderr = old
    check("invite for an unknown room: exit 1", code == 1, code)

    # ================================================================== TLS with a pinned self-signed certificate
    openssl = shutil.which("openssl")
    if not openssl:
        print("SKIP | TLS checks: no openssl on PATH here (the server has it)")
    else:
        tdata = os.path.join(tmp, "tls")
        pin = R.make_cert(tdata, "127.0.0.1", openssl=openssl)
        check("make-cert gives a 64-hex pin", len(pin) == 64 and all(c in "0123456789abcdef" for c in pin), pin[:16])
        with open(os.path.join(tdata, "cert.pem")) as f:
            der = ssl.PEM_cert_to_DER_cert(f.read())
        check("make-cert defaults to RSA 2048 (Python 3.9 + LibreSSL)", b"\x2a\x86\x48\x86\xf7\x0d\x01\x01\x01" in der, "")
        epin = R.make_cert(os.path.join(tmp, "tls_ec"), "127.0.0.1", openssl=openssl, key="ec")
        check("make-cert --key ec still works", len(epin) == 64 and epin != pin, "")
        try:
            R.make_cert(tdata, "127.0.0.1", openssl=openssl)
            again = False
        except FileExistsError:
            again = True
        check("make-cert will not replace a certificate without --force", again, "")
        tsrv, trelay, tport = start(tdata, tls=R.tls_context(tdata), **TEST_LIMITS)
        servers.append(tsrv)
        T = Client(tport, pin=pin)
        st, obj, _ = T.req("GET", "/v1/health")
        check("TLS: health with the right pin", st == 200 and obj["ok"], st)
        troom = trelay.new_room()
        st, obj, _ = T.req("POST", "/v1/enroll", {"invite": trelay.make_invite(troom)[0], "device": "DESK"})
        TA = Client(tport, obj["token"], pin=pin)
        st, obj, _ = TA.req("POST", "/v1/events", {"id": hexid(), "blob": b64(64)[1]})
        st2, obj2, _ = TA.req("GET", "/v1/events?after=0")
        check("TLS: enroll, post and read", st == 200 and st2 == 200 and len(obj2["events"]) == 1, (st, st2))
        wrong = Client(tport, TA.token, pin="0" * 64)
        try:
            wrong.req("GET", "/v1/events?after=0")
            refused = False
        except PinMismatch:
            refused = True
        check("TLS: a wrong pin is refused before the token is sent", refused, "")
        s = raw_conn(tport)
        s.sendall(b"GET /v1/health HTTP/1.1\r\nHost: x\r\n\r\n")
        s.settimeout(3)
        try:
            got = s.recv(200)
        except OSError:
            got = b""
        check("TLS: plain HTTP to the TLS port gets no answer", not got.startswith(b"HTTP/1.1 200"), got[:20])
        s.close()
        stall = raw_conn(tport)   # TCP open, no TLS handshake: must not hold up anyone else
        t0 = time.monotonic()
        st, _, _ = T.req("GET", "/v1/health")
        check("TLS: a stalled handshake does not block other clients", st == 200 and time.monotonic() - t0 < 0.8,
              round(time.monotonic() - t0, 2))
        check("TLS: ...and the stalled one is closed after header_timeout", closed_within(stall, 2.5), "")
        stall.close()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        import warnings
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            ctx.maximum_version = ssl.TLSVersion.TLSv1_1
            ctx.minimum_version = ssl.TLSVersion.TLSv1
            s = ctx.wrap_socket(raw_conn(tport), server_hostname="127.0.0.1")
            s.close()
            old_ok = True
        except (ssl.SSLError, ValueError, OSError):
            old_ok = False
        check("TLS: 1.0 and 1.1 are refused", not old_ok, "")
finally:
    for s in servers:
        try:
            s.shutdown()
            s.server_close()
            s.relay.db.close()
        except Exception:
            pass
    shutil.rmtree(tmp, ignore_errors=True)

passed = sum(results)
print("%d of %d passed" % (passed, len(results)))
sys.exit(0 if passed == len(results) else 1)
