"""relay_sync: share room/ live through a relay (1.1.0). Off unless local/relay.json exists.

Every machine connects OUT to the relay; nothing listens here. The relay stores and forwards sealed boxes
(linecrypt.seal) and never holds the room key, so it can neither read nor forge an event. Its TLS certificate is
self-signed and pinned: the pairing code carries the first 16 bytes of its SHA-256.

Wire (relay/relay.py): POST /v1/enroll {invite, device} -> {device_id, token}; POST /v1/invites -> {invite, expires};
POST /v1/events {id, blob} -> {seq}; GET /v1/events?after=N&wait=25 -> {events: [{seq, id, from, from_name, blob}],
next}; after=-1 answers at once with the latest seq. Bearer token per device; the room is implied by the token.

One event = one room file, sealed: {"v":1, "op":"put"|"del", "path", "sha", "ver":[ts, device], "machine",
"b"(put: base64 body)}, or a session folder move {"op":"move", "path", "to", "files": {sub: sha}}; AAD = room id | event id | sending device (linecrypt.event_aad).
An arrival is written into room/ exactly as a git pull would write it, so every rule that reads room files
(owner tag, held_proof, typed_by_human, machine checks) applies to it unchanged: the relay adds no trust.

Rules:
- Only msgs/ files/ control/ sessions/ trash/; plain names, no dot-files, no .tmp, at most 1 MB (bigger: git only).
  status/ stays git-only: both machines rewrite it all the time, and two writers would make git stop on conflicts.
- Append-only files (messages, attachments) are written only when absent; a different body under the same name is
  refused and kept apart in the log, never overwritten (git's rule: never auto-resolve).
- A message file must carry machine == the sending device's enrolled name (from_name, set by the relay from the
  token): one machine's key cannot write lines as the other machine.
- Other files (session.json, control): the newer version [ts, device] wins; filesystem mtime is never used.
- A delete removes the file only when its local bytes are still the ones the deleting machine saw.
- The first start indexes room/ as it is without sending anything, and reads from the relay's newest event on:
  git already shares the history. Git sync keeps running beside it as history and backup.
"""
import base64
import hashlib
import http.client
import json
import math
import os
import re
import secrets
import ssl
import stat
import threading
import time
import urllib.parse

import linecrypt

TOP = ("msgs", "files", "control", "sessions", "trash")
MAX_FILE = 1024 * 1024
MAX_ANSWER = 16 * 1024 * 1024    # the most this client reads of one relay answer
# A path part starts and ends with a letter, digit or "_": Windows drops a trailing "." or " ", so "x.json." would
# land as "x.json" and skip the message check (review finding 2).
PART = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_.\-]{0,126}[A-Za-z0-9_])?$")
WIN_DEVICE = re.compile(r"^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]|CONIN\$|CONOUT\$)$", re.I)   # with or without an extension
NAME = re.compile(r"^[A-Z0-9]{1,32}$")   # a machine's name: what server.py's MACHINE can be
MAX_AHEAD = 300                  # seconds a version may be ahead of this clock (finding 6)
MAX_AGE = 30 * 86400             # older events are refused; ids applied in that window are remembered (finding 4)
FRESH = 0.5                      # a message or attachment younger than this is not sent yet. The app writes both whole
                                 # (temp file + rename); this covers a file some other program is still writing
SCAN_EVERY = 0.5
RETRIES = 20   # N4: pulls an event is retried on when a file here is held open
PULL_WAIT = 25
NO_PIN = b"\0" * 16


KEYWORDS = ("msgs", "files", "sessions", "trash", "control")


def ok_path(rel):
    """True for a room path the relay may carry. rel uses "/" on every system."""
    if not isinstance(rel, str) or not rel or len(rel) > 300 or "\\" in rel:
        return False
    parts = rel.split("/")
    if len(parts) < 2 or len(parts) > 6 or parts[0] not in TOP:
        return False
    if any(not PART.match(p) or WIN_DEVICE.match(p.split(".")[0]) for p in parts):
        return False
    if any(p.lower() in KEYWORDS and p not in KEYWORDS for p in parts):
        return False   # N1: "MSGS" is the same folder as "msgs" on Mac and Windows; only the exact name passes
    return not rel.lower().endswith(".tmp")


def ok_ver(ver, now=None):
    """[ts, device]: a finite time, not more than MAX_AHEAD ahead of this clock and not older than MAX_AGE."""
    if not (isinstance(ver, list) and len(ver) == 2 and isinstance(ver[1], str) and len(ver[1]) <= 64
            and isinstance(ver[0], (int, float)) and not isinstance(ver[0], bool)):
        return False
    now = time.time() if now is None else now
    t = float(ver[0])
    return math.isfinite(t) and now - MAX_AGE <= t <= now + MAX_AHEAD


def append_only(rel):
    """Messages and attachments never change once written: same name, same bytes, or it is a conflict."""
    p = rel.lower().split("/")   # N1: classified on the name the file system sees
    if p[0] in ("msgs", "files"):
        return True
    return len(p) >= 4 and p[0] in ("sessions", "trash") and p[2] in ("msgs", "files")


def is_msg(rel):
    rel = rel.lower()
    p = rel.split("/")
    return rel.endswith(".json") and (p[0] == "msgs" or (len(p) == 4 and p[2] == "msgs"))


def sha(b):
    return hashlib.sha256(b).hexdigest()


def _retry(fn, *a):
    """N4: a file another program holds open for a moment (antivirus, git, the page) makes Windows refuse a rename
    or a delete. Try 8 times, 50 ms apart, like server.py's write_json."""
    for i in range(8):
        try:
            return fn(*a)
        except PermissionError:
            if i == 7:
                raise
            time.sleep(0.05)


def _linkish(path):
    """True for a symbolic link or a Windows junction / other reparse point: never entered, read or written."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)   # 0x400 = reparse point


def _plain_file(st):
    """A regular file with one name. A second hard link could point at a file outside the room (Windows makes one
    without any privilege), so a file with more than one link is never read, sent or written."""
    return stat.S_ISREG(st.st_mode) and st.st_nlink <= 1 and not (getattr(st, "st_file_attributes", 0) & 0x400)


class RelayError(Exception):
    pass


class Wire:
    """One HTTPS (or, on this computer only, plain HTTP) connection to the relay, pinned to the certificate."""

    def __init__(self, host, port, pin, token=None):
        self.host, self.port, self.pin, self.token = host, int(port), bytes(pin), token
        self.conn = None
        if self.pin == NO_PIN and host not in ("127.0.0.1", "localhost", "::1"):
            raise RelayError("A relay away from this computer needs a pinned certificate.")

    def _connect(self, timeout):
        if self.pin == NO_PIN:
            c = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
            c.connect()
            return c
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE   # self-signed: trust comes from the pin below, checked before any byte is sent
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        c = http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=ctx)
        c.connect()
        der = c.sock.getpeercert(binary_form=True) or b""
        if not secrets.compare_digest(hashlib.sha256(der).digest()[:16], self.pin):
            c.close()
            raise RelayError("The relay's certificate does not match the pairing code; nothing was sent.")
        return c

    def call(self, method, path, body=None, timeout=20):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json", "User-Agent": "TheLine-relay/1"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in (0, 1):   # a kept-alive connection the relay closed: reconnect once
            if self.conn is None:
                self.conn = self._connect(timeout)
            self.conn.timeout = timeout
            if self.conn.sock is not None:
                self.conn.sock.settimeout(timeout)
            try:
                self.conn.request(method, path, body=data, headers=headers)
                r = self.conn.getresponse()
                raw = r.read(MAX_ANSWER + 1)
                if len(raw) > MAX_ANSWER:   # finding 9: a hostile relay cannot run this process out of memory
                    self.close()
                    raise RelayError("The relay's answer was larger than %d MB; it was not read." % (MAX_ANSWER >> 20))
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError, http.client.CannotSendRequest):
                self.close()
                if attempt:
                    raise
                continue
            except Exception:
                self.close()
                raise
            try:
                ans = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                ans = {}
            if r.status >= 400:
                why = ans.get("error") or ans.get("problem") if isinstance(ans, dict) else None
                raise RelayError("relay answered %d%s" % (r.status, (": " + str(why)[:200]) if why else ""))
            return ans

    def close(self):
        try:
            if self.conn:
                self.conn.close()
        finally:
            self.conn = None


def enroll(code_parts, device):
    """Trade the invite in a parsed pairing code for this device's token. Returns the local/relay.json dict."""
    w = Wire(code_parts["host"], code_parts["port"], code_parts["pin"])
    try:
        ans = w.call("POST", "/v1/enroll", {"invite": code_parts["invite"].hex(), "device": device})
    finally:
        w.close()
    if not ans.get("token") or not ans.get("device_id"):
        raise RelayError("The relay did not give this device a token.")
    return {"v": 1, "host": code_parts["host"], "port": code_parts["port"], "pin": code_parts["pin"].hex(),
            "room_key": code_parts["room_key"].hex(), "device": device,
            "device_id": str(ans["device_id"]), "token": str(ans["token"])}


def make_code(conf):
    """A fresh pairing code for one more machine: asks the relay for a one-time invite (10 minutes, single use)."""
    w = Wire(conf["host"], conf["port"], bytes.fromhex(conf["pin"]), conf["token"])
    try:
        ans = w.call("POST", "/v1/invites", {})
    finally:
        w.close()
    invite = bytes.fromhex(str(ans.get("invite") or ""))
    if len(invite) != 10:
        raise RelayError("The relay gave an invite of the wrong size.")
    return linecrypt.pairing_code(bytes.fromhex(conf["room_key"]), conf["host"], conf["port"],
                                  bytes.fromhex(conf["pin"]), invite), ans.get("expires")


class Relay:
    def __init__(self, room, local, machine, conf, log=None):
        self.room, self.local, self.machine = room, local, machine
        self.conf = conf
        keys = linecrypt.derive(bytes.fromhex(conf["room_key"]))
        self.enc, self.room_id = keys["enc"], keys["room_id"]
        self.device_id = conf["device_id"]
        self.index_path = os.path.join(local, "relay_index.json")
        self.pending_path = os.path.join(local, "relay_pending.json")
        self.lock = threading.Lock()
        self.stop_ev = threading.Event()
        self.log = log or (lambda s: None)
        self.state = {"on": True, "last_push": None, "last_pull": None, "error": None,
                      "pushed": 0, "pulled": 0, "applied": 0, "refused": 0}
        self.idx = self._load_index()
        self.dirty = False

    def wire(self):
        return Wire(self.conf["host"], self.conf["port"], bytes.fromhex(self.conf["pin"]), self.conf["token"])

    # ------------------------------------------------------------ index
    # files: rel -> [size, mtime_ns, sha, ver_ts, ver_dev]; seen: event id -> when it was applied (replays, finding 4)

    def _load_index(self):
        try:
            with open(self.index_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("room_id") == self.room_id and isinstance(d.get("files"), dict):
                if not isinstance(d.get("seen"), dict):
                    d["seen"] = {}
                if not isinstance(d.get("born"), (int, float)) or isinstance(d.get("born"), bool):
                    d["born"] = time.time()   # N3: an index from before "born": nothing older than now is taken
                if not isinstance(d.get("retry"), dict):
                    d["retry"] = {}
                return d
        except Exception:
            pass
        return None   # first start for this room: scan() seeds it without sending

    def _save_index(self):
        cut = time.time() - MAX_AGE - 86400
        self.idx["seen"] = {k: v for k, v in self.idx.get("seen", {}).items() if isinstance(v, (int, float)) and v > cut}
        tmp = self.index_path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(self.idx, f)
        os.replace(tmp, self.index_path)
        self.dirty = False

    # ------------------------------------------------------------ files: inside room/<top>, regular, no links (2, 7)

    def _inside(self, rel):
        """The full path for rel, or None when it would leave room/<top> (a link, "..", a name the system changes)."""
        if not ok_path(rel):
            return None
        parts = rel.split("/")
        room_real = os.path.realpath(self.room)
        top_real = os.path.realpath(os.path.join(self.room, parts[0]))
        if top_real != os.path.join(room_real, parts[0]) or _linkish(os.path.join(self.room, parts[0])):
            return None   # room/<top> itself is a link or a junction
        full = os.path.join(self.room, *parts)
        real = os.path.realpath(full)
        if not real.startswith(top_real + os.sep):
            return None
        if os.path.basename(real) != parts[-1]:
            return None   # the system would store it under another name (Windows: trailing dot, device names)
        if os.path.relpath(real, room_real).replace(os.sep, "/") != rel:
            return None   # N1: an existing folder under another case (Windows reports the real name)
        try:
            st = os.lstat(full)
            if not _plain_file(st):
                return None   # a link, a junction, a hard link, a folder, a device: never read or written
        except FileNotFoundError:
            pass
        except OSError:
            return None
        return full

    def _walk(self):
        out = {}
        for top in TOP:
            base = os.path.join(self.room, top)
            if _linkish(base):
                continue
            for dirpath, dirnames, filenames in os.walk(base):   # followlinks=False: a linked folder is not entered
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and not _linkish(os.path.join(dirpath, d))]
                for fn in filenames:
                    full = os.path.join(dirpath, fn)
                    rel = os.path.relpath(full, self.room).replace(os.sep, "/")
                    if not ok_path(rel):
                        continue
                    try:
                        st = os.lstat(full)
                    except OSError:
                        continue
                    if _plain_file(st) and st.st_size <= MAX_FILE:
                        out[rel] = (st.st_size, st.st_mtime_ns)
        return out

    def _read(self, rel):
        full = self._inside(rel)
        if not full:
            raise OSError("not a room file: %s" % rel)
        fd = os.open(full, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            if not _plain_file(os.fstat(f.fileno())):
                raise OSError("not a plain regular file")
            data = f.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise OSError("too big")
        return data

    def _write(self, rel, body):
        """Write body at rel through a temp file and a rename. Raises when the target is not a plain room file."""
        full = self._inside(rel)
        if not full:
            raise OSError("not a room file: %s" % rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if self._inside(rel) != full:   # the folders just made must still be plain folders inside the room
            raise OSError("not a room file: %s" % rel)
        tmp = full + ".tmp"
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o644)
        with os.fdopen(fd, "wb") as f:
            f.write(body)
        _retry(os.replace, tmp, full)
        return full

    # ------------------------------------------------------------ scan

    def scan(self, defer=False):
        """The events for what changed in room/ since the last scan (moves, then puts, then deletes). With defer, the
        index is not saved when there are events: the caller saves it after the events are in relay_pending.json, so
        a crash between the two never forgets a change (finding 8)."""
        with self.lock:
            seen = self._walk()
            if self.idx is None:   # first start: take room/ as it is
                files = {}
                for rel, (size, mt) in seen.items():
                    try:
                        files[rel] = [size, mt, sha(self._read(rel)), 0, ""]
                    except OSError:
                        pass
                self.idx = {"room_id": self.room_id, "since": -1, "files": files, "seen": {}, "born": time.time()}
                self._save_index()
                return []
            files = self.idx["files"]
            puts, dels = [], []
            now_ns = time.time_ns()
            for rel, (size, mt) in seen.items():
                old = files.get(rel)
                if old and old[0] == size and old[1] == mt:
                    continue
                if append_only(rel) and now_ns - mt < FRESH * 1e9 and not self._moved_here(rel, files, seen):
                    continue   # finding 10: may still be being written; the next scan takes it
                try:
                    body = self._read(rel)
                except OSError:
                    continue
                h = sha(body)
                if old and old[2] == h:
                    old[0], old[1] = size, mt   # touched, not changed
                    self.dirty = True
                    continue
                ver = [round(time.time(), 6), self.device_id]
                files[rel] = [size, mt, h] + ver
                puts.append({"v": 1, "op": "put", "path": rel, "sha": h, "ver": ver, "machine": self.machine,
                             "b": base64.b64encode(body).decode("ascii")})
            for rel in [r for r in files if r not in seen]:
                dels.append({"v": 1, "op": "del", "path": rel, "sha": files[rel][2],
                             "ver": [round(time.time(), 6), self.device_id], "machine": self.machine})
                del files[rel]
            moves, puts, dels = self._moves(puts, dels)
            evs = moves + puts + dels
            if (evs and not defer) or self.dirty:
                self._save_index()
            elif evs:
                self.dirty = True
            return evs

    @staticmethod
    def _moved_here(rel, files, seen):
        """True when rel is under sessions/<sid> or trash/<sid> and the same file under the other folder was known and
        is gone now: a session move (a rename, never half written), which must pair up with its delete."""
        p = rel.split("/")
        if p[0] not in ("sessions", "trash") or len(p) < 3:
            return False
        twin = "/".join(["trash" if p[0] == "sessions" else "sessions"] + p[1:])
        return twin in files and twin not in seen

    def _moves(self, puts, dels):
        """A session deleted (sessions/<sid> -> trash/<sid>) or restored (back) between two scans shows up as deletes
        under one folder and puts of the same bytes under the other. Those pairs travel as one "move": the other
        machine moves the copies it already has. No new content is sent, so a moved line keeps the machine that wrote
        it and still passes the message check. What does not pair up stays a put or a delete."""
        def by_dir(evs):
            out = {}
            for e in evs:
                p = e["path"].split("/")
                if p[0] in ("sessions", "trash") and len(p) >= 3:
                    out.setdefault((p[0], p[1]), {})["/".join(p[2:])] = e
            return out
        pd, dd = by_dir(puts), by_dir(dels)
        moves, gone = [], set()
        for (top, sid), dm in dd.items():
            other = "trash" if top == "sessions" else "sessions"
            pm = pd.get((other, sid)) or {}
            same = {sub: e["sha"] for sub, e in dm.items() if sub in pm and pm[sub]["sha"] == e["sha"]}
            if not same:
                continue
            moves.append({"v": 1, "op": "move", "path": "%s/%s" % (top, sid), "to": "%s/%s" % (other, sid),
                          "files": same, "ver": [round(time.time(), 6), self.device_id], "machine": self.machine})
            for sub in same:
                gone.add(id(dm[sub]))
                gone.add(id(pm[sub]))
        return moves, [e for e in puts if id(e) not in gone], [e for e in dels if id(e) not in gone]

    # ------------------------------------------------------------ apply

    def _check_sender(self, ev, from_name):
        """None when the event may come from this device; else the refusal. Names compare exactly (finding 1)."""
        if not isinstance(from_name, str) or not NAME.match(from_name):
            return "refused: the sending device's name is not a machine name"
        if ev.get("machine") != from_name:
            return "refused: the event names a machine its device is not"
        if not ok_ver(ev.get("ver")):
            return "refused: version (time not finite, too far ahead or too old)"
        # N3: nothing older than this index. The 300 s allowance for clock skew is accepted by design: right after a
        # rejoin or a lost index, an event up to 5 minutes old can still be replayed once (a same-id replay is
        # always skipped through "seen"). Wider than that would refuse honest events from a clock a little behind.
        born = self.idx.get("born") if self.idx is not None else None
        if self.idx is not None and (not isinstance(born, (int, float)) or ev["ver"][0] < born - MAX_AHEAD):
            return "refused: older than this machine's index (N3: a replay after a leave or a lost index)"
        return None

    def apply(self, ev, from_name):
        """Write one arrived event into room/. Returns "applied", "same", "skipped: ..." or "refused: ...".
        Saves nothing itself: the caller saves the index once per batch."""
        if not isinstance(ev, dict) or ev.get("v") != 1 or ev.get("op") not in ("put", "del", "move"):
            return "refused: not an event"
        why = self._check_sender(ev, from_name)
        if why:
            return why
        if ev["op"] == "move":
            return self._apply_move(ev)
        rel = ev.get("path")
        if not ok_path(rel) or not self._inside(rel):
            return "refused: path"
        ver = ev["ver"]
        with self.lock:
            if self.idx is None:
                return "skipped: not indexed yet"
            files = self.idx["files"]
            try:
                local = self._read(rel)
            except FileNotFoundError:
                local = None
            except OSError:
                return "refused: the target here is not a plain room file"
            mine = files.get(rel)
            mine_ver = (mine[3], mine[4]) if mine and len(mine) >= 5 else (0, "")
            if ev["op"] == "del":
                if append_only(rel):
                    return "refused: a message or attachment is never deleted, in trash too (finding 3, N2)"
                if local is None:
                    if files.pop(rel, None) is not None:
                        self.dirty = True
                    return "same"
                if sha(local) != ev.get("sha"):
                    return "skipped: changed here since"
                _retry(os.remove, self._inside(rel))
                files.pop(rel, None)
                self._prune(os.path.dirname(os.path.join(self.room, *rel.split("/"))))
                self.dirty = True
                return "applied"
            try:
                body = base64.b64decode(ev.get("b") or "", validate=True)
            except Exception:
                return "refused: body"
            if len(body) > MAX_FILE or sha(body) != ev.get("sha"):
                return "refused: body does not match its hash"
            if local is not None and sha(local) == ev["sha"]:   # already here (git brought it, or an earlier event)
                st = os.lstat(os.path.join(self.room, *rel.split("/")))
                files[rel] = [st.st_size, st.st_mtime_ns, ev["sha"]] + list(max(mine_ver, tuple(ver)))
                self.dirty = True
                return "same"
            if is_msg(rel):
                try:
                    m = json.loads(body.decode("utf-8"))
                except Exception:
                    return "refused: a message file that is not JSON"
                if not isinstance(m, dict) or m.get("machine") != from_name:
                    return "refused: a message whose machine is not the sending device's"
            if local is not None:
                if append_only(rel):
                    return "refused: conflict (a different file with this name is here; kept ours)"
                if tuple(ver) <= tuple(mine_ver):
                    return "skipped: ours is newer"
            full = self._write(rel, body)
            st = os.lstat(full)
            files[rel] = [st.st_size, st.st_mtime_ns, ev["sha"]] + list(ver)
            self.dirty = True
            return "applied"

    def _apply_move(self, ev):
        """Move the copies this machine already has, file by file, only where the bytes are the ones the other
        machine moved. Never overwrites a different file at the target."""
        src, dst, files_ = ev.get("path"), ev.get("to"), ev.get("files")
        if not (isinstance(src, str) and isinstance(dst, str) and isinstance(files_, dict)) or len(files_) > 10000:
            return "refused: move"
        sp, dp = src.split("/"), dst.split("/")
        if (len(sp) != 2 or len(dp) != 2 or {sp[0], dp[0]} != {"sessions", "trash"} or sp[1] != dp[1]
                or not ok_path(src + "/x") or not ok_path(dst + "/x")):
            return "refused: move"
        moved = 0
        with self.lock:
            if self.idx is None:
                return "skipped: not indexed yet"
            idx = self.idx["files"]
            for sub, h in files_.items():
                a, b = src + "/" + str(sub), dst + "/" + str(sub)
                if not isinstance(h, str) or not self._inside(a) or not self._inside(b):
                    continue
                try:
                    if sha(self._read(a)) != h:
                        continue
                except OSError:
                    continue
                fa = self._inside(a)
                fb = os.path.join(self.room, *b.split("/"))
                if os.path.lexists(fb):
                    try:
                        if sha(self._read(b)) != h:
                            continue   # a different file is there: leave both
                    except OSError:
                        continue
                    _retry(os.remove, fa)
                else:
                    os.makedirs(os.path.dirname(fb), exist_ok=True)
                    if self._inside(b) != fb:
                        continue
                    _retry(os.replace, fa, fb)
                st = os.lstat(fb)
                old = idx.pop(a, None)
                idx[b] = [st.st_size, st.st_mtime_ns, h] + (old[3:5] if old and len(old) >= 5 else [0, ""])
                self._prune(os.path.dirname(fa))
                moved += 1
            if moved:
                self.dirty = True
        return "applied" if moved else "same"

    def _prune(self, d):
        room = os.path.abspath(self.room)
        d = os.path.abspath(d)
        while d.startswith(room + os.sep) and os.path.dirname(d) != room:
            try:
                os.rmdir(d)   # only an empty folder
            except OSError:
                return
            d = os.path.dirname(d)

    # ------------------------------------------------------------ seal / open

    def seal_event(self, ev, event_id):
        aad = linecrypt.event_aad(self.room_id, event_id, self.device_id)
        box = linecrypt.seal(self.enc, json.dumps(ev, separators=(",", ":")).encode("utf-8"), aad)
        return base64.b64encode(box).decode("ascii")

    def open_event(self, item):
        aad = linecrypt.event_aad(self.room_id, str(item.get("id") or ""), str(item.get("from") or ""))
        box = base64.b64decode(item.get("blob") or "", validate=True)
        return json.loads(linecrypt.open_box(self.enc, box, aad).decode("utf-8"))

    # ------------------------------------------------------------ pending (finding 8): sealed, not yet sent

    def load_pending(self):
        try:
            with open(self.pending_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("room_id") == self.room_id and isinstance(d.get("items"), list):
                return [(str(a), str(b)) for a, b in d["items"]]
        except Exception:
            pass
        return []

    def save_pending(self, items):
        if not items:
            if os.path.exists(self.pending_path):
                os.remove(self.pending_path)
            return
        tmp = self.pending_path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"room_id": self.room_id, "items": items}, f)
        os.replace(tmp, self.pending_path)

    # ------------------------------------------------------------ wire

    def push(self, w, events):
        """Sends each (id, sealed blob); returns the ones not sent (kept for the next round, same id, so a retry is
        idempotent)."""
        for i, (eid, blob) in enumerate(events):
            try:
                w.call("POST", "/v1/events", {"id": eid, "blob": blob})
            except Exception:
                return events[i:]
            self.state["pushed"] += 1
        self.state["last_push"] = time.time()
        return []

    def pull_once(self, w, wait=PULL_WAIT):
        since = self.idx.get("since", -1) if self.idx else -1
        ans = w.call("GET", "/v1/events?after=%d&wait=%d" % (since, 0 if since < 0 else wait), timeout=wait + 15)
        events = ans.get("events") if isinstance(ans.get("events"), list) else []
        retry = self.idx.setdefault("retry", {}) if self.idx is not None else {}
        events = [r[0] for r in retry.values()] + events   # N4: what a held file stopped last time goes first
        for item in events:
            if self.stop_ev.is_set():
                return   # left the relay while this answer was on its way: apply nothing more, save nothing
            if not isinstance(item, dict) or str(item.get("from")) == self.device_id:
                continue   # our own echo
            eid = str(item.get("id") or "")
            if eid in self.idx.get("seen", {}):
                continue   # finding 4: a replay of an event already applied
            try:
                ev = self.open_event(item)
            except Exception:
                self.state["refused"] += 1
                self.log("relay: a box failed its check and was dropped (seq %s)" % item.get("seq"))
                continue
            self.state["pulled"] += 1
            try:   # finding 5: one bad event never stops the rest
                res = self.apply(ev, item.get("from_name"))
            except OSError as e:   # N4: a file held open here; try this event again on the next pulls
                with self.lock:
                    tries = (retry.get(eid) or [item, 0])[1] + 1
                    if tries < RETRIES and len(retry) < 50:
                        retry[eid] = [item, tries]
                        self.dirty = True
                        self.log("relay: could not write %s yet (%s), will retry" % (ev.get("path"), e.__class__.__name__))
                        continue
                    retry.pop(eid, None)
                res = "refused: could not apply after %d tries (%s)" % (tries, str(e)[:120])
            except Exception as e:
                res = "refused: could not apply (%s)" % str(e)[:120]
            with self.lock:
                retry.pop(eid, None)
                self.idx.setdefault("seen", {})[eid] = time.time()
                self.dirty = True
            if res == "applied":
                self.state["applied"] += 1
            elif res.startswith("refused"):
                self.state["refused"] += 1
                self.log("relay: %s: %s from %s" % (res, ev.get("path") if isinstance(ev, dict) else "?", item.get("from_name")))
        nxt = ans.get("next")
        with self.lock:
            if isinstance(nxt, int) and not isinstance(nxt, bool) and self.idx is not None:
                self.idx["since"] = nxt
                self.dirty = True
            if self.dirty and self.idx is not None:
                self._save_index()
        self.state["last_pull"] = time.time()

    # ------------------------------------------------------------ threads

    def _push_loop(self):
        w, pending = self.wire(), self.load_pending()
        while not self.stop_ev.is_set():
            try:
                fresh = []
                for ev in self.scan(defer=True):   # sealed once: a retry sends the very same blob under the same id
                    eid = secrets.token_hex(16)
                    fresh.append((eid, self.seal_event(ev, eid)))
                if fresh:
                    pending += fresh
                    self.save_pending(pending)   # on disk before the first try: a restart or a leave loses nothing
                with self.lock:
                    if self.dirty and self.idx is not None:
                        self._save_index()   # only now: the index never runs ahead of relay_pending.json
                if pending:
                    left = self.push(w, pending)
                    if len(left) != len(pending):
                        pending = left
                        self.save_pending(pending)
                    if pending:
                        raise RelayError("could not send %d change(s); trying again" % len(pending))
                if self.state["error"] and self.state["error"].startswith("push"):
                    self.state["error"] = None
            except Exception as e:
                self.state["error"] = "push: %s" % str(e)[:200]
                w.close()
                self.stop_ev.wait(5)
            self.stop_ev.wait(SCAN_EVERY)
        w.close()

    def _pull_loop(self):
        w, backoff = self.wire(), 2
        while not self.stop_ev.is_set():
            if self.idx is None:
                self.stop_ev.wait(0.5)
                continue
            try:
                self.pull_once(w)
                backoff = 2
                if self.state["error"] and self.state["error"].startswith("pull"):
                    self.state["error"] = None
            except Exception as e:
                self.state["error"] = "pull: %s" % str(e)[:200]
                w.close()
                self.stop_ev.wait(backoff)
                backoff = min(backoff * 2, 60)
        w.close()

    def start(self):
        for t in (self._push_loop, self._pull_loop):
            threading.Thread(target=t, daemon=True).start()
        return self

    def stop(self):
        self.stop_ev.set()
        self.state["on"] = False
