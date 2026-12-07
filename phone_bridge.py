"""phone_bridge: a phone sees chosen sessions through a room of its own on the relay (1.3.0). Off unless local/phone.json
exists; never started when config.json says "phone": "never".

The phone never holds the room key. It gets its own small "phone room" on the same relay, sealed with its own key
(the phone key). This computer is the bridge:

  out  For the sessions ticked for the phone (none by default): their typed and AI lines as text only (message id,
       session id, author, time, text, model stamp when there is one; 1.5.0: whether the owner wrote it, "via phone",
       and the phone's own event id when the line is one it sent), plus a small state event (the ticked sessions'
       names, who can be asked, who is answering). 1.5.0: an ack for every command whose box opened with the phone
       key: ok, or the refusal's short fixed word. Never files, uploads, notes, settings, AI keys, paths, system notes,
       or anything from a session that is not ticked.
  in   Only {"kind": "say", sid, text, ask?} and {"kind": "stop", sid}. Everything else is refused: a box that does
       not open with the phone key (forged, or sealed for the other direction), an event id already seen (kept in
       local/phone_state.json), an old or future time, an unknown kind or key, a session that is not ticked or a sid
       that is not a session id, a text over the typed line's cap, more than RATE commands a minute.
       What is accepted goes to server.py's hooks, which post it through the same path as a typed line.

Boxes: linecrypt AES-256-GCM. Keys come from the phone key with HKDF salt "the-line/phone/v1" (never the room key's
salt), and the AAD names the direction ("out" from this computer, "in" from the phone), so a box this computer sealed
can never come back as a command. Wire: relay/relay.py's, through relay_sync.Wire (pinned TLS).

Never logged, never written under room/, never sent through the relay or git: the phone key, this device's token and
the pairing payload. local/phone.json holds where and who; the key and the token are in keystore.py.
"""
import base64
import json
import math
import os
import re
import secrets
import threading
import time
import urllib.parse

import linecrypt
import relay_sync

SALT = b"the-line/phone/v1"
KINDS_IN = {"say": ({"v", "kind", "sid", "text", "ts"}, {"ask", "pid"}),   # (required keys, optional keys)
            "stop": ({"v", "kind", "sid", "ts"}, set())}
SID_OK = re.compile(r"^(main|[0-9a-f]{8})\Z")   # \Z: "$" would also take a trailing newline
AID_OK = re.compile(r"^[A-Za-z0-9_]{1,32}$")
EVENT_ID = re.compile(r"^[0-9a-f]{32}\Z")
PID_OK = re.compile(r"^[0-9a-f]{16,32}\Z")   # 1.5.1: the phone's own id of one line; the same on every try of it
PIDS_KEEP = 4096       # applied pids kept at most (the newest); each also leaves after MAX_AGE + a day
MAX_AGE = 3600          # s: a command older than this is refused (the computer was off, or a replay)
MAX_AHEAD = 300         # s: a command this far ahead of this clock is refused
RATE = 20               # commands accepted per RATE_WINDOW at most
RATE_WINDOW = 60.0
ACK_RATE = 60           # acks sent per RATE_WINDOW at most (a phone that floods gets silence, not an echo of its flood)
ACK_QUEUE = 200         # acks waiting for the relay at most (the relay is down): more are dropped
ACK_WHY = frozenset(("bad", "unknown", "stale", "sid", "too_big", "stopped", "rate", "session", "not_applied"))
MAX_ASK = 20
MAX_BLOB = 4718592      # the relay's own cap on one sealed event
OUT_TEXT = 256 * 1024   # characters of one line sent to the phone; longer ones are cut
HISTORY = 50            # lines sent when a session is first ticked (and the most per session per round)
SCAN_EVERY = 1.0
STATE_EVERY = 2.0
PULL_WAIT = 25
PAYLOAD_PREFIX = "LINEPHONE1-"
# 1.4.0: the QR code carries the payload behind an app scheme, never as plain text. An iPhone's stock Camera offers
# "Search the web" for plain text, which would hand the phone key to a search engine; a URL with an app scheme goes to
# the app that owns the scheme or nowhere.
QR_PREFIX = "theline://pair/"
PAYLOAD_RUN = re.compile(r"[A-Za-z0-9_-]*")


def derive(phone_key):
    """enc seals every box of the phone room; room_id goes into every box's AAD."""
    return {"enc": linecrypt.hkdf(phone_key, SALT, b"enc"), "room_id": linecrypt.hkdf(phone_key, SALT, b"room-id", 16).hex()}


def aad(room_id, direction, event_id, sender):
    return ("the-line-phone|%s|%s|%s|%s" % (direction, room_id, event_id, sender)).encode("utf-8")


def seal(keys, direction, event_id, sender, obj):
    box = linecrypt.seal(keys["enc"], json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                         aad(keys["room_id"], direction, event_id, sender))
    return base64.b64encode(box).decode("ascii")


def open_box(keys, direction, item):
    """The event's plaintext object; ValueError when the box does not open with this key for this direction."""
    box = base64.b64decode(str(item.get("blob") or ""), validate=True)
    raw = linecrypt.open_box(keys["enc"], box, aad(keys["room_id"], direction, str(item.get("id") or ""),
                                                    str(item.get("from") or "")))
    return json.loads(raw.decode("utf-8"))


# ---------------------------------------------------------------- pairing payload

def pairing_payload(host, port, pin_hex, relay_room, phone_key, invite_hex, expires=None):
    """What the phone needs, once: relay URL, certificate pin, phone room, phone key, one-use invite. The caller shows
    it to the owner and keeps it nowhere: never logged, never under room/, never through the relay or git."""
    pin = bytes.fromhex(pin_hex)
    scheme = "http" if pin == relay_sync.NO_PIN else "https"
    d = {"v": 1, "relay": "%s://%s:%d" % (scheme, host, int(port)), "pin": pin.hex(), "room": str(relay_room),
         "phone_room": derive(phone_key)["room_id"], "key": phone_key.hex(), "invite": str(invite_hex)}
    if expires:
        d["expires"] = expires
    return d


def payload_text(d):
    return PAYLOAD_PREFIX + base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")


def qr_text(text):
    """What the QR code holds: the payload text behind theline://pair/ (QR_PREFIX says why)."""
    return QR_PREFIX + text


def parse_payload(text):
    """The payload's dict from the bare LINEPHONE1-... text or a text with something before it (the QR code's
    theline://pair/... form): from the first LINEPHONE1-, the run of base64url characters. Whitespace is removed
    first (a code broken across lines still reads), so words after the code are not supported."""
    s = "".join(str(text or "").split())
    at = s.find(PAYLOAD_PREFIX)
    if at < 0:
        raise ValueError("not a phone pairing payload")
    s = PAYLOAD_RUN.match(s, at + len(PAYLOAD_PREFIX)).group(0)
    d = json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode("utf-8"))
    u = urllib.parse.urlsplit(d["relay"])
    d["host"], d["port"] = u.hostname, u.port or (443 if u.scheme == "https" else 80)
    return d


# ---------------------------------------------------------------- the bridge

class Bridge:
    """hooks (from server.py; each called from this bridge's threads):
      ticked()              -> [sid]      the sessions ticked for the phone, as local/phone.json has them now
      lines(sid, after)     -> [msg]      typed and AI lines of sid after the file name `after` ("" = all)
      snapshot(sids)        -> dict       the state event's body (names, who can be asked, who is answering)
      say(sid, text, ask, eid) -> None | why  posts the line as the owner (same path as a typed line), eid = the
                                           phone's event id (it comes back as the line's "re"); why = refused
      stop(sid)             -> None | why
      max_text              -> int        a typed line's cap, in UTF-8 bytes
    """

    def __init__(self, local, conf, hooks, log=None):
        self.conf = conf
        self.keys = derive(bytes.fromhex(conf["key"]))
        self.device_id = conf["device_id"]
        self.hooks = hooks
        self.path = os.path.join(local, "phone_state.json")
        self.log = log or (lambda s: None)
        self.lock = threading.Lock()
        self.stop_ev = threading.Event()
        self.recent = []   # times of accepted commands (RATE)
        self.acks, self.acked = [], []   # 1.5.0: acks waiting for the push loop; when acks were queued
        self.state = {"on": True, "last_push": None, "last_pull": None, "error": None, "pushed": 0, "accepted": 0,
                      "refused": 0, "why": {}, "again": 0}
        self.st = self._load()

    # ------------------------------------------------------------ local/phone_state.json: cursors and seen ids

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("room_id") == self.keys["room_id"]:
                for k, t in (("seen", dict), ("cursors", dict), ("pids", dict)):
                    if not isinstance(d.get(k), t):
                        d[k] = t()
                if not isinstance(d.get("since"), int) or isinstance(d.get("since"), bool):
                    d["since"] = -1
                return d
        except Exception:
            pass
        return {"room_id": self.keys["room_id"], "since": -1, "seen": {}, "cursors": {}, "pids": {}, "sig": ""}

    def _save(self):
        """Callers hold self.lock. Nothing is written once the bridge is stopped: Remove deletes this file right after
        stop(), and Pair again starts a new bridge on the same path, so a poll of this one that comes back later
        (up to PULL_WAIT s) must not put the old room's state back."""
        if self.stop_ev.is_set():
            return
        cut = time.time() - MAX_AGE - 86400
        self.st["seen"] = {k: v for k, v in self.st["seen"].items() if isinstance(v, (int, float)) and v > cut}
        pids = [(v, k) for k, v in self.st["pids"].items() if isinstance(v, (int, float)) and v > cut]
        self.st["pids"] = {k: v for v, k in sorted(pids)[-PIDS_KEEP:]}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(self.st, f)
        os.replace(tmp, self.path)

    def wire(self):
        return relay_sync.Wire(self.conf["host"], self.conf["port"], bytes.fromhex(self.conf["pin"]), self.conf["token"])

    def _refuse(self, why):
        self.state["refused"] += 1
        self.state["why"][why] = self.state["why"].get(why, 0) + 1
        self.log("phone: a command was refused (%s)" % why)   # the reason only: never a text, a key or a token
        return "refused: " + why

    # ------------------------------------------------------------ in

    def handle(self, item):
        """One relay event of the phone room. Returns "own", "accepted" or "refused: <why>"."""
        if not isinstance(item, dict):
            return self._refuse("bad")
        if str(item.get("from")) == self.device_id:
            return "own"
        eid = str(item.get("id") or "")
        if not EVENT_ID.match(eid):
            return self._refuse("bad")
        with self.lock:
            if eid in self.st["seen"]:
                return self._refuse("replay")
        if len(str(item.get("blob") or "")) > (MAX_BLOB * 4) // 3 + 8:
            return self._refuse("too_big")   # not even opened
        try:
            ev = open_box(self.keys, "in", item)
        except Exception:
            return self._refuse("forged")
        with self.lock:   # at most once: the id is on disk before anything is done with it
            self.st["seen"][eid] = time.time()
            self._save()
        res = self._apply(eid, ev)
        self._ack(eid, res)
        return res

    def _ack(self, eid, res):
        """1.5.0: the answer to a command whose box opened with the phone key and whose id is recorded as seen, so only
        the paired phone can cause one, and one per id. ok, or the refusal's short fixed word (_refuse's, never text
        from the event). A forged, replayed or unopened box gets nothing."""
        now = time.time()
        ev = {"v": 1, "kind": "ack", "re": eid, "ok": res == "accepted", "ts": now}
        if res != "accepted":
            why = res.split(": ", 1)[-1]
            ev["why"] = why if why in ACK_WHY else "not_applied"   # one of the fixed words, by construction
        with self.lock:
            self.acked = [t for t in self.acked if now - t < RATE_WINDOW]
            if len(self.acked) >= ACK_RATE or len(self.acks) >= ACK_QUEUE:
                return
            self.acked.append(now)
            self.acks.append(ev)

    def _apply(self, eid, ev):
        """The opened command: "accepted" or "refused: <why>"."""
        if not isinstance(ev, dict) or ev.get("v") != 1 or ev.get("kind") not in KINDS_IN:
            return self._refuse("unknown")
        need, may = KINDS_IN[ev["kind"]]
        if not need <= set(ev) or not set(ev) <= need | may:
            return self._refuse("bad")
        pid = ev.get("pid") if ev["kind"] == "say" else None
        if "pid" in ev:
            if not (isinstance(pid, str) and PID_OK.match(pid)):
                return self._refuse("bad")
            # 1.5.1: Retry on the phone is a new event id for the same line. When the first try was only slow (this
            # computer was asleep or off, or the relay's answer to the phone was lost), both arrive: the line is
            # posted once, the further try is answered ok and changes nothing. It is not counted as a command (RATE).
            # This comes before every other check on purpose: the line is in the session, so the phone is told ok
            # whatever else is true of the try by now (the session unticked since, its clock, its text). A refusal
            # here would show a failure for a line the computer has.
            with self.lock:
                done = pid in self.st["pids"]
            if done and not self.stop_ev.is_set():
                self.state["again"] += 1
                self.log("phone: a further try of a line that was already taken (answered ok, not posted again)")
                return "accepted"
        ts = ev.get("ts")
        now = time.time()
        if (not isinstance(ts, (int, float)) or isinstance(ts, bool) or not math.isfinite(ts)
                or not now - MAX_AGE <= ts <= now + MAX_AHEAD):
            return self._refuse("stale")
        sid = ev.get("sid")
        if not isinstance(sid, str) or not SID_OK.match(sid) or sid not in (self.hooks["ticked"]() or []):
            return self._refuse("sid")
        if ev["kind"] == "say":
            text, ask = ev.get("text"), ev.get("ask", [])
            if not isinstance(text, str) or not text.strip():
                return self._refuse("bad")
            if len(text.encode("utf-8")) > int(self.hooks["max_text"]):
                return self._refuse("too_big")
            if not isinstance(ask, list) or len(ask) > MAX_ASK or not all(isinstance(a, str) and AID_OK.match(a) for a in ask):
                return self._refuse("bad")
        if self.stop_ev.is_set():
            return self._refuse("stopped")   # removed or re-paired while this event was on its way
        with self.lock:
            self.recent = [t for t in self.recent if now - t < RATE_WINDOW]
            if len(self.recent) >= RATE:
                return self._refuse("rate")
            self.recent.append(now)
        try:
            why = (self.hooks["say"](sid, ev["text"].strip(), list(dict.fromkeys(ev.get("ask", []))), eid)
                   if ev["kind"] == "say" else self.hooks["stop"](sid))
        except Exception as e:
            why = "could not apply (%s)" % e.__class__.__name__
        if why:
            return self._refuse("session" if "session" in str(why) or "archived" in str(why) else "not_applied")
        if pid:
            # after the hook, not before: a refused try leaves the pid free for the next try, and a crash between
            # the two can at worst post a line twice, never answer ok for a line that was not posted
            with self.lock:
                self.st["pids"][pid] = time.time()
                self._save()
        self.state["accepted"] += 1
        return "accepted"

    def pull_once(self, w, wait=None):
        wait = PULL_WAIT if wait is None else wait
        since = self.st.get("since", -1)
        ans = w.call("GET", "/v1/events?after=%d&wait=%d" % (since, 0 if since < 0 else wait), timeout=wait + 15)
        for item in ans.get("events") if isinstance(ans.get("events"), list) else []:
            if self.stop_ev.is_set():
                return
            self.handle(item)
        nxt = ans.get("next")
        if isinstance(nxt, int) and not isinstance(nxt, bool):
            with self.lock:
                self.st["since"] = nxt
                self._save()
        self.state["last_pull"] = time.time()

    # ------------------------------------------------------------ out

    def push(self, w, obj):
        eid = secrets.token_hex(16)
        w.call("POST", "/v1/events", {"id": eid, "blob": seal(self.keys, "out", eid, self.device_id, obj)})
        self.state["pushed"] += 1
        self.state["last_push"] = time.time()

    def line_event(self, sid, m):
        text = str(m.get("text") or "")
        if len(text) > OUT_TEXT:
            text = text[:OUT_TEXT] + " ... (cut; the whole line is on the computer)"
        ev = {"v": 1, "kind": "line", "sid": sid, "id": str(m.get("id") or "")[:16], "author": str(m.get("author") or "")[:60],
              "ts": str(m.get("ts") or "")[:40], "text": text}
        if m.get("model"):
            ev["model"] = str(m["model"])[:100]
        ev["human"] = m.get("human") is True          # 1.5.0: the owner wrote it (typed, spoken or from the phone)
        if m.get("via") == "phone":
            ev["via"] = "phone"
        if isinstance(m.get("re"), str) and EVENT_ID.match(m["re"]):
            ev["re"] = m["re"]                        # the phone's own event id: its sent line, matched
        return ev

    def push_round(self, w):
        while not self.stop_ev.is_set():   # 1.5.0: acks first; one leaves the queue only once the relay has it
            with self.lock:
                ack = self.acks[0] if self.acks else None
            if ack is None:
                break
            self.push(w, ack)
            with self.lock:
                if self.acks and self.acks[0] is ack:
                    self.acks.pop(0)
        ticked = [s for s in (self.hooks["ticked"]() or []) if isinstance(s, str) and SID_OK.match(s)]
        # 1.5.0: when the ticked set changed, the state goes out before the lines, so the phone knows a session
        # (its name, who can be asked) before that session's first line, and an unticked one at once.
        changed = sorted(ticked) != self.st.get("ticked")
        if changed:
            self._push_state(w, ticked)
        for sid in ticked:
            if self.stop_ev.is_set():
                return
            after = self.st["cursors"].get(sid)
            new = self.hooks["lines"](sid, after or "")[-HISTORY:]
            for m in new:
                self.push(w, self.line_event(sid, m))
                with self.lock:
                    self.st["cursors"][sid] = m["file"]
                    self._save()
            if after is None and not new:
                with self.lock:
                    self.st["cursors"][sid] = ""
                    self._save()
        if not changed and time.time() - self.st.get("state_at", 0) >= STATE_EVERY:
            self._push_state(w, ticked)

    def _push_state(self, w, ticked):
        snap = dict(self.hooks["snapshot"](ticked), v=1, kind="state")
        sig = json.dumps(snap, sort_keys=True)
        new = sig != self.st.get("sig")
        if new:
            self.push(w, dict(snap, ts=time.time()))
        with self.lock:   # 1.5.1: the ticked set goes to disk with the sig it belongs to, in one write
            self.st["state_at"] = time.time()
            if new or self.st.get("ticked") != sorted(ticked):
                self.st["sig"] = sig
                self.st["ticked"] = sorted(ticked)
                self._save()

    # ------------------------------------------------------------ threads

    def _push_loop(self):
        w = self.wire()
        while not self.stop_ev.is_set():
            try:
                self.push_round(w)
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
        self.threads = [threading.Thread(target=t, daemon=True, name="phone-bridge") for t in (self._push_loop, self._pull_loop)]
        for t in self.threads:
            t.start()
        return self

    def stop(self, wait=5.0):
        """Stops both loops. Waits up to `wait` s for the push loop, so nothing is sent after the caller's next step
        (Remove's last "removed" event). The pull loop may sit in a long poll; it applies nothing once stopped."""
        with self.lock:   # a _save in progress ends first; every later one writes nothing
            self.stop_ev.set()
        self.state["on"] = False
        for t in getattr(self, "threads", [])[:1]:
            if t is not threading.current_thread():
                t.join(wait)


def send_removed(conf):
    """The last word to the phone room (a "removed" event), then this device leaves it. Raises when the relay cannot
    be reached; the caller removes the local key and state either way."""
    keys = derive(bytes.fromhex(conf["key"]))
    w = relay_sync.Wire(conf["host"], conf["port"], bytes.fromhex(conf["pin"]), conf["token"])
    try:
        eid = secrets.token_hex(16)
        w.call("POST", "/v1/events", {"id": eid, "blob": seal(keys, "out", eid, conf["device_id"],
                                                              {"v": 1, "kind": "removed", "ts": time.time()})}, timeout=10)
        w.call("DELETE", "/v1/devices/" + urllib.parse.quote(conf["device_id"], safe=""), timeout=10)
    finally:
        w.close()
