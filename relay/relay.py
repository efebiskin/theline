#!/usr/bin/env python3
"""The Line relay (1.1.0): a mailbox on a server that every device of a room connects OUT to.

Nothing listens on the devices. Each device seals every event itself (linecrypt.py, AES-256-GCM with the room key)
before it leaves, and the room key never reaches this server. The relay stores opaque sealed blobs under opaque ids,
numbers them per room, and hands them to the room's devices by long poll. It knows rooms, devices, the SHA-256 of
each device's token and the sizes and times of what it holds. It never sees a path, a name, a message or a key.

Standard library only, Python 3.9 or newer. One file: copy it to the server and run it there.

  python3 relay.py make-cert --data DIR --ip 203.0.113.7   self-signed TLS certificate for that address; prints its pin
  python3 relay.py pin       --data DIR                    the pin again (SHA-256 of the certificate, 64 hex)
  python3 relay.py new-room  --data DIR [--json]           a room and its first invite
  python3 relay.py invite    --data DIR --room ROOM        another invite for that room
  python3 relay.py devices   --data DIR [--room ROOM]      the devices (no tokens: only their hashes are stored)
  python3 relay.py revoke    --data DIR --device DEVICE    that device's token stops working at once
  python3 relay.py serve     --data DIR [--host 0.0.0.0] [--port 443]

Run every command as the user the service runs as (sudo -u linerelay ...), so the files stay that user's.

Trust: TLS with a self-signed certificate. A device pins the certificate's SHA-256 (it comes in the pairing code)
and checks it on every connection before it sends its token, so no certificate authority, domain name or port 80 is
needed. `serve` refuses to run without TLS except on a loopback address (--plain, for tests).

HTTP (JSON in and out; "auth" = header "Authorization: Bearer <device token>"):
  GET    /v1/health                          -> {ok, relay}
  POST   /v1/enroll   {invite, device}       -> {room, device_id, token}     invite = 20 hex (10 random bytes); it
                                                works once, for 10 minutes;
                                                the device name must be unique among the room's live devices,
                                                without regard to case (409)
  POST   /v1/invites  (auth)                 -> {invite, expires}
  GET    /v1/devices  (auth)                 -> {devices: [{id, name, created, last_seen, revoked}]}
  DELETE /v1/devices/<id> (auth)             -> {revoked}                    a device of the same room
  POST   /v1/events   (auth) {id, blob}      -> {seq, dup}   id = 32 hex chosen by the sender; blob = base64 of the
                                                sealed bytes. The same id with the same blob again: 200 and the first
                                                seq (dup true). The same id with another blob: 409, nothing changes.
  GET    /v1/events?after=N&wait=S&limit=L (auth)
                                             -> {events: [{seq, id, from, from_name, ts, blob}], next, head,
                                                 live: [{from, from_name, blob}]}
                                                events with seq > N, oldest first. With wait (at most 25 s) the call
                                                waits for the next event when there is none yet. "from" and
                                                "from_name" are the sending device's id and its enroll name, taken
                                                from its token, never from what it wrote. after=-1 answers at once
                                                with no events and next = the head ("start from now"). The
                                                after value is also the device's receipt: what every device of the
                                                room has received may be removed when the room is over its quota.
  POST   /v1/live     (auth) {blob}          -> {delivered}  handed only to polls waiting right now; never stored
                                                ("a Claude is working" and the like). At most 3 KB.

Limits (see LIMITS): an event's sealed bytes at most 4.5 MiB; a room at most 256 MiB; events older than 30 days are
removed; a room over its quota first loses what every device has received, then refuses new events (507) instead
of dropping one a device has not received. A request must send its headers within 10 s and its body within 60 s.
"""
import argparse
import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

VERSION = "1.1.0"

LIMITS = {
    "max_blob": 4718592,         # 4.5 MiB: one event's sealed bytes
    "max_live": 3072,            # one live event's sealed bytes
    "room_quota": 268435456,     # 256 MiB of sealed bytes per room
    "retention_s": 30 * 86400,   # events older than this are removed
    "invite_s": 600,             # an invite works once, for this long
    "wait_max": 25.0,            # longest long poll
    "page_bytes": 8388608,       # sealed bytes per GET /v1/events answer (at least one event is always sent)
    "page_events": 500,          # events per answer at most
    "header_timeout": 10.0,      # seconds for each read of the request line, headers and body
    "body_timeout": 60.0,        # seconds for a whole request body
    "max_conns": 64,             # connections served at once; more are closed at once
    "waiters_per_device": 4,     # long polls one device may hold open
    "bad_auth_per_ip": 30,       # failed tokens or invites per address in 10 minutes, then 429 (valid tokens pass)
    "enroll_per_ip": 10,         # enroll calls per address in 10 minutes
    "device_rate": 4.0,          # requests per second per device, refilled ...
    "device_burst": 120,         # ... into a bucket this big
}

EVENT_ID = re.compile(r"^[0-9a-f]{32}$")
DEVICE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}$")
DEVICE_ID = re.compile(r"^d_[0-9a-f]{16}$")
INVITE = re.compile(r"^[0-9a-f]{20}$")   # 80 bits, one use, 10 minutes, failures limited per address
ROOM_ID = re.compile(r"^r_[0-9a-f]{16}$")
WINDOW = 600.0   # seconds of the per-address counters


def sha(text):
    if isinstance(text, str):
        text = text.encode("utf-8")
    return hashlib.sha256(text).hexdigest()


def cert_pin(cert_path):
    """SHA-256 of the certificate (DER), 64 lowercase hex: what a device compares on every connection."""
    with open(cert_path, encoding="ascii") as f:
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()


def plain_allowed(host):
    """Plain HTTP only on a loopback address (tests). Everything else must be TLS."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class RoomState:
    """What the long polls of one room wait on. version changes on every stored event."""

    def __init__(self):
        self.cond = threading.Condition()
        self.version = 0
        self.waiters = []


class Waiter:
    def __init__(self, device_id):
        self.device = device_id
        self.live = []


class Relay:
    """The store (one SQLite file) and the rules. Thread-safe: one lock around the database."""

    def __init__(self, data, **limits):
        self.data = data
        self.limits = dict(LIMITS)
        for k, v in limits.items():
            if k not in LIMITS:
                raise ValueError("unknown limit %s" % k)
            self.limits[k] = v
        os.makedirs(data, mode=0o700, exist_ok=True)
        path = os.path.join(data, "relay.db")
        new = not os.path.exists(path)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        if new and os.name == "posix":
            os.chmod(path, 0o600)
        self.lock = threading.RLock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA busy_timeout=10000")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS rooms (
                    id TEXT PRIMARY KEY, created REAL NOT NULL, next_seq INTEGER NOT NULL DEFAULT 1,
                    quota INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS devices (
                    id TEXT PRIMARY KEY, room TEXT NOT NULL, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
                    created REAL NOT NULL, last_seen REAL, acked INTEGER NOT NULL DEFAULT 0,
                    revoked INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS invites (
                    hash TEXT PRIMARY KEY, room TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0, made_by TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    room TEXT NOT NULL, seq INTEGER NOT NULL, id TEXT NOT NULL, sender TEXT NOT NULL,
                    hash TEXT NOT NULL, size INTEGER NOT NULL, ts REAL NOT NULL, blob BLOB NOT NULL,
                    PRIMARY KEY (room, seq), UNIQUE (room, id));
                CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
            """)
        self.states = {}
        self.states_lock = threading.Lock()
        self.hits = {}            # (kind, address) -> [window start, count]
        self.buckets = {}         # device id -> [tokens, last refill]
        self.hits_lock = threading.Lock()
        self.seen = {}            # device id -> last time last_seen was written
        self.last_prune = 0.0

    # ------------------------------------------------------------------ small helpers

    def _one(self, sql, args=()):
        return self.db.execute(sql, args).fetchone()

    def state(self, room):
        with self.states_lock:
            st = self.states.get(room)
            if st is None:
                st = self.states[room] = RoomState()
            return st

    def _bump(self, room):
        st = self.state(room)
        with st.cond:
            st.version += 1
            st.cond.notify_all()

    # ------------------------------------------------------------------ rooms, invites, devices

    def new_room(self):
        room = "r_" + secrets.token_hex(8)
        with self.lock:
            self.db.execute("INSERT INTO rooms (id, created, quota) VALUES (?, ?, ?)",
                            (room, time.time(), int(self.limits["room_quota"])))
        return room

    def room_exists(self, room):
        with self.lock:
            return self._one("SELECT 1 FROM rooms WHERE id=?", (room,)) is not None

    def make_invite(self, room, made_by="admin"):
        invite = secrets.token_hex(10)   # 10 random bytes as 20 hex: a pairing code carries them raw (linecrypt.py)
        now = time.time()
        expires = now + float(self.limits["invite_s"])
        with self.lock:
            if self._one("SELECT 1 FROM rooms WHERE id=?", (room,)) is None:
                raise KeyError("no such room")
            self.db.execute("INSERT INTO invites (hash, room, created, expires, made_by) VALUES (?, ?, ?, ?, ?)",
                            (sha(invite), room, now, expires, made_by))
        return invite, expires

    def enroll(self, invite, name):
        """(room, device id, token) for a fresh, unused invite; None for an unknown, used or expired one; "taken" when a
        live device of that room already has this name (the invite stays unused). The name is bound to the token and
        sent with every event as from_name, so it must be unique in the room. The token is shown once: only its SHA-256
        is stored."""
        if not isinstance(invite, str) or not INVITE.match(invite):
            return None
        h = sha(invite)
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self._one("SELECT room, expires, used FROM invites WHERE hash=?", (h,))
                if not row or row[2] or row[1] < time.time():
                    self.db.execute("ROLLBACK")
                    return None
                # Unique without regard to case: "desk" must not sit beside "DESK" (clients compare a line's
                # machine with from_name, and machine names are upper case on the devices).
                if self._one("SELECT 1 FROM devices WHERE room=? AND lower(name)=lower(?) AND revoked=0", (row[0], name)):
                    self.db.execute("ROLLBACK")
                    return "taken"
                device = "d_" + secrets.token_hex(8)
                token = "ld_" + secrets.token_urlsafe(32)
                self.db.execute("UPDATE invites SET used=1 WHERE hash=?", (h,))
                # Its receipt starts at 0: nothing is removed on its account until it has polled once (a first poll
                # with after=-1 moves the receipt to the head: "start from now").
                self.db.execute("INSERT INTO devices (id, room, name, token_hash, created) VALUES (?, ?, ?, ?, ?)",
                                (device, row[0], name, sha(token), time.time()))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return row[0], device, token

    def device_for(self, token):
        """{id, room, name} for a live token; None for anything else (unknown, revoked, malformed)."""
        if not isinstance(token, str) or not token.startswith("ld_") or len(token) > 100:
            return None
        with self.lock:
            row = self._one("SELECT id, room, name FROM devices WHERE token_hash=? AND revoked=0", (sha(token),))
            if not row:
                return None
            now = time.time()
            if now - self.seen.get(row[0], 0) > 60:
                self.seen[row[0]] = now
                self.db.execute("UPDATE devices SET last_seen=? WHERE id=?", (now, row[0]))
        return {"id": row[0], "room": row[1], "name": row[2]}

    def devices(self, room=None):
        with self.lock:
            if room:
                rows = self.db.execute("SELECT id, room, name, created, last_seen, revoked, acked FROM devices "
                                       "WHERE room=? ORDER BY created", (room,)).fetchall()
            else:
                rows = self.db.execute("SELECT id, room, name, created, last_seen, revoked, acked FROM devices "
                                       "ORDER BY room, created").fetchall()
        return [{"id": r[0], "room": r[1], "name": r[2], "created": r[3], "last_seen": r[4], "revoked": bool(r[5]),
                 "received": r[6]} for r in rows]

    def revoke(self, device, room=None):
        """True when that device (of that room, when given) was live and is now revoked."""
        with self.lock:
            if room is None:
                cur = self.db.execute("UPDATE devices SET revoked=1 WHERE id=? AND revoked=0", (device,))
            else:
                cur = self.db.execute("UPDATE devices SET revoked=1 WHERE id=? AND room=? AND revoked=0", (device, room))
            return cur.rowcount == 1

    # ------------------------------------------------------------------ events

    def _room_bytes(self, room):
        return self._one("SELECT COALESCE(SUM(size), 0) FROM events WHERE room=?", (room,))[0]

    def _prune_received(self, room):
        """Remove what every live device of the room has received (their lowest receipt)."""
        low = self._one("SELECT MIN(acked) FROM devices WHERE room=? AND revoked=0", (room,))[0]
        if low:
            self.db.execute("DELETE FROM events WHERE room=? AND seq<=?", (room, low))

    def prune_old(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self.last_prune = now
            self.db.execute("DELETE FROM events WHERE ts<?", (now - float(self.limits["retention_s"]),))
            self.db.execute("DELETE FROM invites WHERE expires<?", (now - 86400,))

    def put_event(self, device, eid, blob):
        """(status, answer) for POST /v1/events. blob is the sealed bytes (already base64-decoded)."""
        h = hashlib.sha256(blob).hexdigest()
        room = device["room"]
        now = time.time()
        if now - self.last_prune > 600:
            self.prune_old(now)
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self._one("SELECT seq, hash FROM events WHERE room=? AND id=?", (room, eid))
                if row:
                    self.db.execute("ROLLBACK")
                    if row[1] == h:
                        return 200, {"seq": row[0], "dup": True}
                    return 409, {"error": "an event with this id and another body exists; nothing was changed"}
                rrow = self._one("SELECT next_seq, quota FROM rooms WHERE id=?", (room,))
                if not rrow:
                    self.db.execute("ROLLBACK")
                    return 404, {"error": "no such room"}
                seq, quota = rrow
                if self._room_bytes(room) + len(blob) > quota:
                    self._prune_received(room)
                    if self._room_bytes(room) + len(blob) > quota:
                        self.db.execute("ROLLBACK")
                        return 507, {"error": "the room is full until its devices have received what it holds"}
                self.db.execute("INSERT INTO events (room, seq, id, sender, hash, size, ts, blob) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (room, seq, eid, device["id"], h, len(blob), now, blob))
                self.db.execute("UPDATE rooms SET next_seq=? WHERE id=?", (seq + 1, room))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        self._bump(room)
        return 200, {"seq": seq, "dup": False}

    def head(self, room):
        with self.lock:
            row = self._one("SELECT next_seq - 1 FROM rooms WHERE id=?", (room,))
        return row[0] if row else 0

    def read(self, room, after, limit):
        """Events with seq > after, oldest first, at most limit events and about page_bytes sealed bytes (always at
        least one)."""
        out, total = [], 0
        with self.lock:
            rows = self.db.execute("SELECT e.seq, e.id, e.sender, d.name, e.ts, e.blob FROM events e "
                                   "LEFT JOIN devices d ON d.id = e.sender WHERE e.room=? AND e.seq>? "
                                   "ORDER BY e.seq LIMIT ?", (room, after, limit)).fetchall()
        for seq, eid, sender, name, ts, blob in rows:
            if out and total + len(blob) > self.limits["page_bytes"]:
                break
            total += len(blob)
            out.append({"seq": seq, "id": eid, "from": sender, "from_name": name or "", "ts": ts,
                        "blob": base64.b64encode(blob).decode("ascii")})
        return out

    def receipt(self, device, after):
        """GET ...?after=N says the device holds everything up to N (capped at the room's head)."""
        with self.lock:
            head = self._one("SELECT next_seq - 1 FROM rooms WHERE id=?", (device["room"],))[0]
            self.db.execute("UPDATE devices SET acked=MAX(acked, ?) WHERE id=?", (min(after, head), device["id"]))

    def live(self, device, blob_b64):
        st = self.state(device["room"])
        n = 0
        with st.cond:
            for w in st.waiters:
                if w.device != device["id"]:
                    w.live.append({"from": device["id"], "from_name": device["name"], "blob": blob_b64})
                    n += 1
            if n:
                st.cond.notify_all()
        return n

    # ------------------------------------------------------------------ rate limits

    def allow_hit(self, kind, address, cap):
        """Count one hit of this kind from this address; False when it is over cap in the current window."""
        now = time.time()
        with self.hits_lock:
            if len(self.hits) > 20000:
                self.hits = {k: v for k, v in self.hits.items() if now - v[0] < WINDOW}
            rec = self.hits.get((kind, address))
            if rec is None or now - rec[0] >= WINDOW:
                rec = self.hits[(kind, address)] = [now, 0]
            rec[1] += 1
            return rec[1] <= cap

    def take(self, device_id):
        """Token bucket per device: False when it sends faster than device_rate for longer than device_burst."""
        now = time.monotonic()
        rate, burst = float(self.limits["device_rate"]), float(self.limits["device_burst"])
        with self.hits_lock:
            b = self.buckets.get(device_id)
            if b is None:
                b = self.buckets[device_id] = [burst, now]
            b[0] = min(burst, b[0] + (now - b[1]) * rate)
            b[1] = now
            if b[0] < 1:
                return False
            b[0] -= 1
            return True


# ---------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "line-relay"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def setup(self):
        relay = self.server.relay
        self.request.settimeout(float(relay.limits["header_timeout"]))
        if isinstance(self.request, ssl.SSLSocket):
            self.request.do_handshake()   # in this connection's own thread, so a slow handshake blocks nobody else
        super().setup()

    def log_message(self, fmt, *args):
        # One short line per request: time, address, method, path without its query, status. Never a header
        # (tokens), never a body.
        try:
            line = fmt % args
        except Exception:
            line = fmt
        line = re.sub(r"\?\S*", "", line)
        sys.stdout.write("%s %s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), self.client_address[0], line[:200]))
        sys.stdout.flush()

    # ---- answers

    def reply(self, code, obj, close=False):
        body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def fail(self, code, text, close=False):
        self.reply(code, {"error": text}, close=close)

    def read_json(self, cap):
        """The request body as a dict, or None after an answer was already sent."""
        if self.headers.get("Transfer-Encoding"):
            self.fail(411, "send Content-Length, not Transfer-Encoding", close=True)
            return None
        raw = self.headers.get("Content-Length")
        if raw is None or not raw.strip().isdigit():
            self.fail(411, "Content-Length is required", close=True)
            return None
        n = int(raw)
        if n > cap:
            self.fail(413, "too large: at most %d bytes" % cap, close=True)   # the body is never read
            return None
        deadline = time.monotonic() + float(self.server.relay.limits["body_timeout"])
        chunks, got = [], 0
        while got < n:
            if time.monotonic() > deadline:
                self.fail(408, "the body took too long", close=True)
                return None
            chunk = self.rfile.read(min(65536, n - got))
            if not chunk:
                self.fail(400, "the body ended early", close=True)
                return None
            chunks.append(chunk)
            got += len(chunk)
        try:
            obj = json.loads(b"".join(chunks).decode("utf-8"))
        except Exception:
            self.fail(400, "the body is not JSON")
            return None
        if not isinstance(obj, dict):
            self.fail(400, "the body must be a JSON object")
            return None
        return obj

    def auth(self):
        relay = self.server.relay
        h = self.headers.get("Authorization") or ""
        token = h[7:].strip() if h[:7].lower() == "bearer " else ""
        dev = relay.device_for(token)
        if dev is None:
            # Only failures are counted per address; a valid token is never refused because of its address (a shared
            # network must not lock a real device out). Tokens and invites are far too long to guess; this only keeps
            # scanners from costing work.
            if not relay.allow_hit("bad", self.client_address[0], relay.limits["bad_auth_per_ip"]):
                self.fail(429, "too many failed tokens from this address; wait", close=True)
            else:
                self.fail(401, "no valid device token", close=True)
            return None
        if not relay.take(dev["id"]):
            self.fail(429, "too many requests from this device; slow down")
            return None
        return dev

    # ---- routes

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_DELETE(self):
        self.route("DELETE")

    def route(self, method):
        try:
            path = urlsplit(self.path).path
            if method == "GET" and path == "/v1/health":
                return self.reply(200, {"ok": True, "relay": VERSION})
            if method == "POST" and path == "/v1/enroll":
                return self.enroll()
            known = {("POST", "/v1/invites"), ("GET", "/v1/devices"), ("POST", "/v1/events"), ("GET", "/v1/events"),
                     ("POST", "/v1/live")}
            if (method, path) not in known and not (method == "DELETE" and path.startswith("/v1/devices/")):
                return self.fail(404, "no such route")
            dev = self.auth()
            if dev is None:
                return None
            if path == "/v1/events":
                return self.post_event(dev) if method == "POST" else self.get_events(dev)
            if path == "/v1/live":
                return self.post_live(dev)
            if path == "/v1/invites":
                return self.invite(dev)
            if path == "/v1/devices":
                return self.reply(200, {"devices": [{k: d[k] for k in ("id", "name", "created", "last_seen", "revoked")}
                                                    for d in self.server.relay.devices(dev["room"])]})
            return self.revoke(dev, path[len("/v1/devices/"):])
        except (ConnectionError, socket.timeout, ssl.SSLError):
            self.close_connection = True
        except Exception as e:   # never a traceback to the client
            sys.stdout.write("error %s: %s\n" % (type(e).__name__, str(e)[:200]))
            try:
                self.fail(500, "relay error", close=True)
            except Exception:
                self.close_connection = True

    def enroll(self):
        relay = self.server.relay
        addr = self.client_address[0]
        if not relay.allow_hit("enroll", addr, relay.limits["enroll_per_ip"]):
            return self.fail(429, "too many enroll calls from this address; wait", close=True)
        body = self.read_json(4096)
        if body is None:
            return None
        name = body.get("device")
        if not isinstance(name, str) or not DEVICE_NAME.match(name):
            return self.fail(400, "device: 1 to 40 letters, digits, spaces, dots, dashes or underscores")
        got = relay.enroll(body.get("invite"), name)
        if got == "taken":
            return self.fail(409, "a device of this room already has that name; the invite is still unused")
        if got is None:
            if not relay.allow_hit("bad", addr, relay.limits["bad_auth_per_ip"]):
                return self.fail(429, "too many failed invites from this address; wait", close=True)
            return self.fail(401, "the invite is unknown, used or expired")
        room, device, token = got
        return self.reply(200, {"room": room, "device_id": device, "token": token})

    def invite(self, dev):
        self.drain(4096)
        invite, expires = self.server.relay.make_invite(dev["room"], made_by=dev["id"])
        return self.reply(200, {"invite": invite, "expires": expires})

    def revoke(self, dev, target):
        self.drain(4096)
        if not DEVICE_ID.match(target):
            return self.fail(400, "not a device id")
        if not self.server.relay.revoke(target, room=dev["room"]):
            return self.fail(404, "no such live device in this room")
        return self.reply(200, {"revoked": target})

    def drain(self, cap):
        """Read and drop a small body some clients send with POST/DELETE, so the connection stays in step."""
        raw = self.headers.get("Content-Length")
        if raw and raw.strip().isdigit() and 0 < int(raw) <= cap:
            self.rfile.read(int(raw))
        elif raw and raw.strip().isdigit() and int(raw) > cap:
            self.close_connection = True

    def post_event(self, dev):
        relay = self.server.relay
        cap = (int(relay.limits["max_blob"]) * 4) // 3 + 1024
        body = self.read_json(cap)
        if body is None:
            return None
        eid, b64 = body.get("id"), body.get("blob")
        if not isinstance(eid, str) or not EVENT_ID.match(eid):
            return self.fail(400, "id: 32 lowercase hex")
        if not isinstance(b64, str) or not b64:
            return self.fail(400, "blob: base64 of the sealed bytes")
        try:
            blob = base64.b64decode(b64.encode("ascii"), validate=True)
        except Exception:
            return self.fail(400, "blob is not base64")
        if not blob:
            return self.fail(400, "blob is empty")
        if len(blob) > relay.limits["max_blob"]:
            return self.fail(413, "the sealed event is over %d bytes" % relay.limits["max_blob"])
        code, answer = relay.put_event(dev, eid, blob)
        return self.reply(code, answer)

    def get_events(self, dev):
        relay = self.server.relay
        q = parse_qs(urlsplit(self.path).query)
        try:
            after = int((q.get("after") or ["0"])[0])
            wait = float((q.get("wait") or ["0"])[0])
            limit = int((q.get("limit") or [str(relay.limits["page_events"])])[0])
        except ValueError:
            return self.fail(400, "after, wait and limit are numbers")
        if after < -1 or not (0 <= wait < 1e6) or limit < 1:
            return self.fail(400, "after >= -1, wait >= 0, limit >= 1")
        if after == -1:   # "start from now": no events, no wait; the receipt moves to the head
            head = relay.head(dev["room"])
            relay.receipt(dev, head)
            return self.reply(200, {"events": [], "next": head, "head": head, "live": []})
        wait = min(wait, float(relay.limits["wait_max"]))
        limit = min(limit, int(relay.limits["page_events"]))
        room = dev["room"]
        st = relay.state(room)
        with st.cond:
            version = st.version
        relay.receipt(dev, after)
        events = relay.read(room, after, limit)
        live = []
        if not events and wait > 0:
            w = Waiter(dev["id"])
            with st.cond:
                if sum(1 for x in st.waiters if x.device == dev["id"]) >= relay.limits["waiters_per_device"]:
                    return self.fail(429, "too many open polls for this device")
                st.waiters.append(w)
                try:
                    end = time.monotonic() + wait
                    while st.version == version and not w.live:
                        left = end - time.monotonic()
                        if left <= 0:
                            break
                        st.cond.wait(left)
                    changed = st.version != version
                finally:
                    st.waiters.remove(w)
            live = w.live
            if changed:
                events = relay.read(room, after, limit)
        head = relay.head(room)
        return self.reply(200, {"events": events, "next": events[-1]["seq"] if events else min(after, head),
                                "head": head, "live": live})

    def post_live(self, dev):
        relay = self.server.relay
        cap = (int(relay.limits["max_live"]) * 4) // 3 + 256
        body = self.read_json(cap)
        if body is None:
            return None
        b64 = body.get("blob")
        if not isinstance(b64, str) or not b64:
            return self.fail(400, "blob: base64 of the sealed bytes")
        try:
            blob = base64.b64decode(b64.encode("ascii"), validate=True)
        except Exception:
            return self.fail(400, "blob is not base64")
        if len(blob) > relay.limits["max_live"]:
            return self.fail(413, "a live event is at most %d bytes" % relay.limits["max_live"])
        return self.reply(200, {"delivered": relay.live(dev, b64)})


class RelayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, host, port, relay, tls=None):
        self.relay = relay
        self.slots = threading.BoundedSemaphore(int(relay.limits["max_conns"]))
        self.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        super().__init__((host, port), Handler)
        if tls is not None:
            self.socket = tls.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):   # full: close at once instead of queueing threads without end
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if not isinstance(e, (ConnectionError, socket.timeout, ssl.SSLError, OSError)):
            sys.stdout.write("connection error %s\n" % type(e).__name__)


def tls_context(data):
    cert, key = os.path.join(data, "cert.pem"), os.path.join(data, "key.pem")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


def make_cert(data, ip, days=3650, openssl="openssl", force=False, key="rsa"):
    """A self-signed certificate for that address (IP SAN), valid `days`. Returns its pin. key "rsa" (RSA 2048, the
    default: the Mac's Python 3.9 with LibreSSL failed the handshake with a P-256 certificate) or "ec" (P-256)."""
    if key not in ("rsa", "ec"):
        raise ValueError("key: rsa or ec")
    newkey = ["-newkey", "rsa:2048"] if key == "rsa" else ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"]
    ip = str(ipaddress.ip_address(ip))
    os.makedirs(data, mode=0o700, exist_ok=True)
    cert, keyfile = os.path.join(data, "cert.pem"), os.path.join(data, "key.pem")
    if not force and (os.path.exists(cert) or os.path.exists(keyfile)):
        raise FileExistsError("%s already has a certificate; a new one means every device pairs again (--force)" % data)
    old = os.umask(0o077) if os.name == "posix" else None
    try:
        subprocess.run([openssl, "req", "-x509"] + newkey + ["-nodes", "-days", str(int(days)), "-subj", "/CN=the-line-relay", "-addext", "subjectAltName=IP:%s" % ip,
                        "-keyout", keyfile, "-out", cert], check=True, capture_output=True, timeout=60)
    finally:
        if old is not None:
            os.umask(old)
    if os.name == "posix":
        os.chmod(keyfile, 0o600)
    return cert_pin(cert)


def main(argv=None):
    p = argparse.ArgumentParser(prog="relay.py", description="The Line relay %s" % VERSION)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("make-cert", "pin", "new-room", "invite", "devices", "revoke", "serve"):
        s = sub.add_parser(name)
        s.add_argument("--data", required=True, help="the relay's folder (database, certificate)")
        if name == "make-cert":
            s.add_argument("--ip", required=True)
            s.add_argument("--days", type=int, default=3650)
            s.add_argument("--openssl", default="openssl")
            s.add_argument("--force", action="store_true")
            s.add_argument("--key", choices=("rsa", "ec"), default="rsa")
        if name in ("new-room", "invite"):
            s.add_argument("--json", action="store_true")
        if name in ("invite", "devices"):
            s.add_argument("--room", required=(name == "invite"))
        if name == "revoke":
            s.add_argument("--device", required=True)
        if name == "serve":
            s.add_argument("--host", default="0.0.0.0")
            s.add_argument("--port", type=int, default=443)
            s.add_argument("--plain", action="store_true", help="no TLS: only on a loopback address (tests)")
    a = p.parse_args(argv)

    if a.cmd == "make-cert":
        print(make_cert(a.data, a.ip, a.days, a.openssl, a.force, a.key))
        return 0
    if a.cmd == "pin":
        print(cert_pin(os.path.join(a.data, "cert.pem")))
        return 0
    relay = Relay(a.data)
    if a.cmd == "new-room":
        room = relay.new_room()
        invite, expires = relay.make_invite(room)
        out = {"room": room, "invite": invite, "expires": expires}
        print(json.dumps(out) if a.json else "room %s\ninvite %s (one use, until %s)" % (
            room, invite, time.strftime("%H:%M:%S", time.localtime(expires))))
        return 0
    if a.cmd == "invite":
        if not ROOM_ID.match(a.room) or not relay.room_exists(a.room):
            print("no such room", file=sys.stderr)
            return 1
        invite, expires = relay.make_invite(a.room)
        print(json.dumps({"invite": invite, "expires": expires}) if a.json else "invite %s (one use, until %s)" % (
            invite, time.strftime("%H:%M:%S", time.localtime(expires))))
        return 0
    if a.cmd == "devices":
        for d in relay.devices(a.room):
            print("%s  %s  %-20s  %s  received %d%s" % (d["room"], d["id"], d["name"],
                  time.strftime("%Y-%m-%d %H:%M", time.localtime(d["last_seen"] or d["created"])), d["received"],
                  "  REVOKED" if d["revoked"] else ""))
        return 0
    if a.cmd == "revoke":
        ok = relay.revoke(a.device)
        print("revoked" if ok else "no such live device")
        return 0 if ok else 1
    # serve
    tls = None
    if a.plain:
        if not plain_allowed(a.host):
            print("--plain only on a loopback address; everything else needs TLS (make-cert)", file=sys.stderr)
            return 2
    else:
        tls = tls_context(a.data)
    srv = RelayServer(a.host, a.port, relay, tls)
    pin = "" if a.plain else " pin %s" % cert_pin(os.path.join(a.data, "cert.pem"))
    print("The Line relay %s on %s://%s:%d%s" % (VERSION, "http" if a.plain else "https", a.host, a.port, pin), flush=True)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
