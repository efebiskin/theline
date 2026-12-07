"""The phone bridge (1.3.0) end to end: the real relay/relay.py (plain http on 127.0.0.1), a real server.py with a
throwaway data folder, and tools/fake_phone.py holding only the phone key. Ports 5991 to 5994 only. No AI is called:
the room's Claude is switched off and the local model's endpoint is a closed port on 127.0.0.1. Every process is
started hidden. Run: python3 tools/phone_bridge_test.py"""
import base64
import http.client
import json
import os
import re
import secrets as pysecrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tools"))
import phone_bridge as P   # noqa: E402
import relay_sync          # noqa: E402
from fake_phone import FakePhone  # noqa: E402
from qr_test import decode as qr_decode, DecodeError  # noqa: E402  (the decoder that shares nothing with qr.py)

RELAY_PORT, A_PORT, N_PORT = 5991, 5992, 5993
DEAD = 5994                       # nothing listens here: the local model's endpoint
HOP = 5995                        # a fake local model that always answers with an @name of the Claude (local hop)
HIDDEN = 0x08000000 if os.name == "nt" else 0
KEY_SERVICE = "The Line phone test " + pysecrets.token_hex(4)   # never the live app's Keychain service


def fake_local_model():
    """An Ollama-shaped server on 127.0.0.1:HOP whose every answer asks the Claude by @name."""
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def _send(self, obj):
            b = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            self._send({"models": [{"name": "fake", "model": "fake"}]})

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self._send({"model": "fake", "done": True,
                        "message": {"role": "assistant", "content": "HOP-REPLY @claude_t please do it"}})

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", HOP), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def keychain_accounts():
    """The accounts of every generic-password item of KEY_SERVICE in the login Keychain (macOS only; no secrets read)."""
    out = subprocess.run(["security", "dump-keychain"], capture_output=True, text=True).stdout
    accts = []
    for block in out.split("keychain: ")[1:]:
        if ('"svce"<blob>="%s"' % KEY_SERVICE) in block:
            m = re.search(r'"acct"<blob>="([^"]*)"', block)
            if m:
                accts.append(m.group(1))
    return accts
ENV = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")}
NO_PIN = "00" * 16

passed, failed = [], []


def check(name, ok, detail=""):
    (passed if ok else failed).append(name)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)[:400]), flush=True)


def wait_for(fn, t=12.0):
    end = time.time() + t
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


class Relay:
    def __init__(self, root):
        self.data = os.path.join(root, "relaydata")
        self.rp = os.path.join(HERE, "relay", "relay.py")
        self.log = open(os.path.join(root, "relay.log"), "w")
        self.proc = subprocess.Popen([sys.executable, self.rp, "serve", "--data", self.data, "--host", "127.0.0.1",
                                      "--port", str(RELAY_PORT), "--plain"], stdout=self.log, stderr=subprocess.STDOUT,
                                     env=ENV, creationflags=HIDDEN)
        time.sleep(1.0)

    def cli(self, *args):
        return json.loads(subprocess.run([sys.executable, self.rp] + list(args) + ["--data", self.data, "--json"],
                                         capture_output=True, text=True, check=True, env=ENV, creationflags=HIDDEN).stdout)

    def new_room(self):
        d = self.cli("new-room")
        return d["room"], d["invite"]

    def invite(self, room):
        return self.cli("invite", "--room", room)["invite"]

    def devices(self):
        db = sqlite3.connect(os.path.join(self.data, "relay.db"), timeout=10)
        try:
            return [dict(zip(("id", "room", "name", "last_seen", "revoked"), r))
                    for r in db.execute("SELECT id, room, name, last_seen, revoked FROM devices")]
        finally:
            db.close()

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except Exception:
            self.proc.kill()
        self.log.close()


class Server:
    def __init__(self, root, machine, port, extra=None):
        self.root, self.machine, self.port = root, machine, port
        self.data = os.path.join(root, machine)
        os.makedirs(os.path.join(self.data, "local"), exist_ok=True)
        cfg = {"machine": machine, "port": port, "human": {"id": "owner", "name": "Tester"}, "line_log_dir": "",
               "room_claude_enabled": False,
               "agents": [{"id": "claude_t", "name": "Claude (T)", "machine": machine, "provider": "claude_cli"},
                          {"id": "local_t", "name": "Local (T)", "machine": machine, "provider": "ollama",
                           "endpoint": "http://127.0.0.1:%d" % DEAD, "model": "fake"},
                          {"id": "local_hop", "name": "Local hop (T)", "machine": machine, "provider": "ollama",
                           "endpoint": "http://127.0.0.1:%d" % HOP, "model": "fake"}]}
        cfg.update(extra or {})
        with open(os.path.join(self.data, "config.json"), "w") as f:
            json.dump(cfg, f)
        self.start()

    def start(self):
        env = dict(ENV, THE_LINE_DATA=self.data, THE_LINE_KEYCHAIN_SERVICE=KEY_SERVICE)
        self.log = open(os.path.join(self.root, self.machine + ".log"), "a")
        self.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")], env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT, creationflags=HIDDEN)
        wait_for(lambda: self.req("GET", "/api/state")[0] == 200)

    def token(self):
        with open(os.path.join(self.data, "local", "page_token")) as f:
            return f.read().strip()

    def req(self, method, path, body=None, token=True, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Content-Type": "application/json"}
        if token:
            h["X-Line-Token"] = self.token() if token is True else token
        if host:
            h["Host"] = host
        try:
            c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
            r = c.getresponse()
            raw = r.read().decode("utf-8", "replace")
        except OSError:
            return 0, None
        finally:
            c.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def get(self, path):
        return self.req("GET", path)[1]

    def post(self, path, body):
        return self.req("POST", path, body)[1]

    def msgs(self, sid):
        return self.get("/api/messages?session=" + sid) or []

    def phone(self):
        return self.get("/api/phone") or {}

    def stop(self):
        try:
            self.req("POST", "/api/shutdown", {})
        except Exception:
            pass
        try:
            self.proc.wait(15)
        except Exception:
            self.proc.kill()
        self.log.close()


def all_bytes(folder):
    out = []
    for dp, _, fs in os.walk(folder):
        for f in fs:
            try:
                with open(os.path.join(dp, f), "rb") as fh:
                    out.append((os.path.join(dp, f), fh.read()))
            except OSError:
                pass
    return out


root = tempfile.mkdtemp(prefix="phone_bridge_test_")
relay, A, N = None, None, None
ACK_KEYS = {"v", "kind", "re", "ok", "why", "ts"}


def unit_acks():
    """1.5.0, the Bridge alone (no relay, no server): which commands get an ack, what it holds, the order it leaves in."""
    ukey = pysecrets.token_bytes(32)
    ukeys = P.derive(ukey)
    conf = {"key": ukey.hex(), "device_id": "d_" + "c" * 16}
    PH, S, OTHER = "d_" + "f" * 16, "0a0a0a0a", "0b0b0b0b"
    got = []

    def say(sid, text, ask, eid=None):
        if text == "RAISE":
            raise RuntimeError("SECRET-IN-EXCEPTION")
        if text == "GONE":
            return "no such session SECRET-IN-WHY"
        if text == "ODD":
            return "SECRET-IN-WHY disk full"
        got.append((sid, text, ask, eid))
    line1 = {"file": "f1", "id": "m1", "author": "Owner", "ts": "t", "text": "a phone line", "human": True, "via": "phone",
             "re": "ab" * 16}
    hooks = {"ticked": lambda: [S], "lines": lambda sid, after: [] if after else [line1],
             "snapshot": lambda sids: {"sessions": [], "ask_claude": False}, "say": say, "stop": lambda sid: None,
             "max_text": 1000}

    def item(obj, keys=None, direction="in"):
        eid = pysecrets.token_hex(16)
        return {"id": eid, "from": PH, "blob": P.seal(keys or ukeys, direction, eid, PH, obj)}

    def cmd(text, sid=S, **kw):
        return dict({"v": 1, "kind": "say", "sid": sid, "text": text, "ts": time.time()}, **kw)

    def bare(a):
        return {k: v for k, v in a.items() if k != "ts"}
    d1 = os.path.join(root, "unit1")
    os.makedirs(d1)
    br = P.Bridge(d1, conf, hooks)
    it = item(cmd("hello"))
    check("unit: an accepted say -> one ack: ok true, re = the event id, no why; the say hook gets that id",
          br.handle(it) == "accepted" and len(br.acks) == 1 and bare(br.acks[0]) == {"v": 1, "kind": "ack", "re": it["id"], "ok": True}
          and got == [(S, "hello", [], it["id"])], (br.acks, got))
    check("unit: the same event again (replay) -> refused, no second ack", br.handle(it) == "refused: replay" and len(br.acks) == 1, br.acks)
    st = item({"v": 1, "kind": "stop", "sid": S, "ts": time.time()})
    check("unit: an accepted stop is acked too", br.handle(st) == "accepted" and bare(br.acks[-1]) == {"v": 1, "kind": "ack", "re": st["id"], "ok": True},
          br.acks[-1])
    n = len(br.acks)
    res = [br.handle(item(cmd("x"), keys=P.derive(pysecrets.token_bytes(32)))), br.handle(item(cmd("x"), direction="out")),
           br.handle({"id": "nothex", "from": PH, "blob": "AAAA"}), br.handle(dict(item(cmd("x")), blob="A" * (P.MAX_BLOB * 2)))]
    check("unit: a forged box, a box for the other direction, a bad id and a box too big to open -> refused, no ack",
          res == ["refused: forged", "refused: forged", "refused: bad", "refused: too_big"] and len(br.acks) == n, (res, br.acks[n:]))
    cases = [(cmd("x", sid=OTHER), "sid"), (dict(cmd("x"), kind="LEAK-KIND"), "unknown"), (dict(cmd("x"), files=["LEAK-FILE"]), "bad"),
             (cmd("x", ts=time.time() - 7200), "stale"), (cmd("y" * 1001), "too_big"), (cmd("RAISE"), "not_applied"),
             (cmd("GONE"), "session"), (cmd("ODD"), "not_applied")]
    out = []
    for obj, why in cases:
        it = item(obj)
        r = br.handle(it)
        out.append((why, r, bare(br.acks[-1]) == {"v": 1, "kind": "ack", "re": it["id"], "ok": False, "why": why}))
    check("unit: every refusal of an opened command is acked: ok false and the short fixed word",
          all(r == "refused: " + why and ok for why, r, ok in out) and len(br.acks) == n + len(cases), out)
    dump = json.dumps(br.acks)
    check("unit: no ack holds text from a command, a hook's answer or an exception",
          not any(x in dump for x in ("LEAK", "SECRET", "hello", "disk")) and all(set(a) <= ACK_KEYS and a.get("why") in (None,) + tuple(P.ACK_WHY)
                                                                                 for a in br.acks), dump)
    for i in range(P.ACK_RATE + 15):
        br.handle(item(cmd("x", sid=OTHER)))
    check("unit: at most %d acks a minute; a flood gets silence for the rest (still counted as refused)" % P.ACK_RATE,
          len(br.acks) == P.ACK_RATE and br.state["why"].get("sid") == 1 + P.ACK_RATE + 15, (len(br.acks), br.state["why"]))

    class FakeWire:
        def __init__(self):
            self.posted, self.fail = [], 0

        def call(self, method, path, body=None, timeout=None):
            if self.fail:
                self.fail -= 1
                raise OSError("relay down")
            self.posted.append(body)
            return {"ok": True}
    d2 = os.path.join(root, "unit2")
    os.makedirs(d2)
    br2 = P.Bridge(d2, conf, hooks)
    a1, a2 = item(cmd("one")), item(cmd("x", sid=OTHER))
    br2.handle(a1)
    br2.handle(a2)
    fw = FakeWire()
    fw.fail = 1
    try:
        br2.push_round(fw)
        raised = False
    except OSError:
        raised = True
    check("unit: an ack the relay did not take stays queued", raised and len(br2.acks) == 2 and fw.posted == [], (raised, br2.acks, fw.posted))
    br2.push_round(fw)
    opened = [P.open_box(ukeys, "out", {"id": b["id"], "from": conf["device_id"], "blob": b["blob"]}) for b in fw.posted]
    check("unit: the next round sends the acks first and in order, then the state (the ticked set is new), then the "
          "lines; the queue is empty",
          [o["kind"] for o in opened] == ["ack", "ack", "state", "line"] and [o["re"] for o in opened[:2]] == [a1["id"], a2["id"]]
          and [o["ok"] for o in opened[:2]] == [True, False] and br2.acks == [], opened)
    ln = opened[3] if len(opened) > 3 else {}
    n0 = len(fw.posted)
    br2.st["state_at"] = 0
    br2.push_round(fw)
    check("unit: a round with the same ticked set and the same state sends nothing", len(fw.posted) == n0, fw.posted[n0:])
    seen_ticked = [S]
    br2.hooks = dict(hooks, ticked=lambda: list(seen_ticked), lines=lambda sid, after: [] if after else [dict(line1, id="m9", file="f9")],
                     snapshot=lambda sids: {"sessions": [{"sid": s} for s in sids], "ask_claude": False})
    br2.st["state_at"] = 0
    br2.push_round(fw)   # the snapshot's own content changed: a state, after the (no) lines
    seen_ticked.append(OTHER)
    n1 = len(fw.posted)
    br2.st["state_at"] = time.time()   # not due by the clock: only the changed ticked set sends it
    br2.push_round(fw)
    later = [P.open_box(ukeys, "out", {"id": b["id"], "from": conf["device_id"], "blob": b["blob"]}) for b in fw.posted[n1:]]
    check("unit: a newly ticked session: the state naming it goes out before its first line, without waiting for the clock",
          [o["kind"] for o in later] == ["state", "line"] and [s["sid"] for s in later[0]["sessions"]] == [S, OTHER]
          and later[1]["sid"] == OTHER, later)
    seen_ticked[:] = []
    n2 = len(fw.posted)
    br2.st["state_at"] = time.time()
    br2.push_round(fw)
    gone = [P.open_box(ukeys, "out", {"id": b["id"], "from": conf["device_id"], "blob": b["blob"]}) for b in fw.posted[n2:]]
    check("unit: everything unticked: one state with no sessions, at once", [o["kind"] for o in gone] == ["state"]
          and gone[0]["sessions"] == [], gone)
    check("unit: a phone line's event says human true, via phone, and re = the phone's event id",
          ln.get("human") is True and ln.get("via") == "phone" and ln.get("re") == "ab" * 16, ln)
    base = {"id": "m2", "author": "A", "ts": "t", "text": "x"}
    e1, e2, e3 = (br2.line_event(S, dict(base, human=True)), br2.line_event(S, base),
                  br2.line_event(S, dict(base, human="yes", via="web", re="../etc", model="m 1")))
    check("unit: line_event: human only for True; via only for the phone; re only for a 32-hex id",
          e1["human"] is True and "via" not in e1 and "re" not in e1 and e2["human"] is False
          and e3["human"] is False and "via" not in e3 and "re" not in e3 and e3.get("model") == "m 1", (e1, e2, e3))
    br.stop_ev.set()
    br2.stop_ev.set()


def unit_pids():
    """1.5.1, the Bridge alone: a line (one pid) is posted once, however many tries of it arrive; the state file."""
    ukey = pysecrets.token_bytes(32)
    ukeys = P.derive(ukey)
    conf = {"key": ukey.hex(), "device_id": "d_" + "c" * 16}
    PH, S, OTHER = "d_" + "f" * 16, "0a0a0a0a", "0b0b0b0b"
    got, refuse = [], {"n": 0, "raise": 0}

    def say(sid, text, ask, eid=None):
        if refuse["raise"]:
            refuse["raise"] -= 1
            raise RuntimeError("boom")
        if refuse["n"]:
            refuse["n"] -= 1
            return "busy"
        got.append((text, eid))
    ticked = [S]
    hooks = {"ticked": lambda: list(ticked), "lines": lambda sid, after: [],
             "snapshot": lambda sids: {"sessions": [{"sid": s} for s in sids], "ask_claude": False}, "say": say,
             "stop": lambda sid: None, "max_text": 1000}

    def item(obj):
        eid = pysecrets.token_hex(16)
        return {"id": eid, "from": PH, "blob": P.seal(ukeys, "in", eid, PH, obj)}

    def cmd(text, **kw):
        return dict({"v": 1, "kind": "say", "sid": S, "text": text, "ts": time.time()}, **kw)

    def bare(a):
        return {k: v for k, v in a.items() if k != "ts"}
    d = os.path.join(root, "unit_pid")
    os.makedirs(d)
    br = P.Bridge(d, conf, hooks)
    pid = "ab12" * 4
    a, b = item(cmd("once", pid=pid)), item(cmd("once", pid=pid))
    r = [br.handle(a), br.handle(b)]
    check("unit: one line tried twice (one pid, two event ids): posted once, with the first try's id",
          r == ["accepted", "accepted"] and got == [("once", a["id"])], (r, got))
    check("unit: ... both tries are acked ok true, each with its own event id, no why",
          [bare(x) for x in br.acks] == [{"v": 1, "kind": "ack", "re": a["id"], "ok": True}, {"v": 1, "kind": "ack", "re": b["id"], "ok": True}],
          br.acks)
    check("unit: ... the second try is not counted as a command (the rate window, accepted) and is counted as 'again'",
          len(br.recent) == 1 and br.state["accepted"] == 1 and br.state["again"] == 1 and br.state["refused"] == 0,
          (len(br.recent), br.state))
    br.handle(item(cmd("other words now", pid=pid)))
    check("unit: a pid is one line: a try with the same pid and other words is not posted either", got == [("once", a["id"])], got)
    br.handle(item(cmd("plain")))
    br.handle(item(cmd("plain")))
    check("unit: a say without pid is as before: the same words twice are two lines", [t for t, _ in got].count("plain") == 2, got)
    n, out = len(got), []
    for bad in ("", "xyz", "AB12" * 4, "ab" * 7, "ab" * 17, "ab12" * 4 + "\n", 5, None, ["ab12" * 4], True):
        it = item(cmd("BADPID", pid=bad))
        out.append((bad, br.handle(it), bare(br.acks[-1]) == {"v": 1, "kind": "ack", "re": it["id"], "ok": False, "why": "bad"}))
    check("unit: a pid that is not 16 to 32 hex characters: refused (bad), acked so, nothing posted",
          all(res == "refused: bad" and ok for _, res, ok in out) and len(got) == n, out)
    it = item({"v": 1, "kind": "stop", "sid": S, "ts": time.time(), "pid": "cd34" * 4})
    check("unit: stop takes no pid (its keys are exact)", br.handle(it) == "refused: bad", br.acks[-1])
    pid2 = "ef56" * 4
    refuse["n"] = 1
    r1 = br.handle(item(cmd("second", pid=pid2)))
    c = item(cmd("second", pid=pid2))
    r2 = br.handle(c)
    check("unit: a try the session refused leaves the pid free: the next try of that line is posted",
          r1 == "refused: not_applied" and r2 == "accepted" and got[-1] == ("second", c["id"]), (r1, r2, got[-2:]))
    pid3 = "0123456789abcdef"
    refuse["raise"] = 1
    r1 = br.handle(item(cmd("third", pid=pid3)))
    r2 = br.handle(item(cmd("third", pid=pid3)))
    r3 = br.handle(item(cmd("third", pid=pid3)))
    check("unit: a try that failed with an exception leaves the pid free too; then once only",
          (r1, r2, r3) == ("refused: not_applied", "accepted", "accepted") and [t for t, _ in got].count("third") == 1, (r1, r2, r3))
    disk = json.load(open(os.path.join(d, "phone_state.json")))
    check("unit: the applied pids are in local/phone_state.json (pid and time only, no text)",
          set(disk.get("pids") or {}) == {pid, pid2, pid3} and all(isinstance(v, float) for v in disk["pids"].values())
          and not any(x in json.dumps(disk) for x in ("once", "second", "third", "plain")), disk.get("pids"))
    br_b = P.Bridge(d, conf, hooks)
    n = len(got)
    r = br_b.handle(item(cmd("once", pid=pid)))
    check("unit: after a restart (a new Bridge on the same folder) a further try of an applied pid is still not posted",
          r == "accepted" and len(got) == n and br_b.state["again"] == 1 and bare(br_b.acks[-1])["ok"] is True, (r, got[n:]))
    ticked[:] = [OTHER]
    n = len(got)
    late = item(cmd("once", pid=pid))
    r = [br_b.handle(late), br_b.handle(item(cmd("once", pid=pid, ts=time.time() - 7200))),
         br_b.handle(item(cmd("", pid=pid))), br_b.handle(item(cmd("never posted", pid="9a" * 8)))]
    check("unit: the session was unticked since: a further try of the posted line is still answered ok (the line is "
          "there), also with an old clock or no text; a line that was never posted is refused (sid) like any command",
          r == ["accepted", "accepted", "accepted", "refused: sid"] and len(got) == n
          and bare(next(a for a in br_b.acks if a["re"] == late["id"])) == {"v": 1, "kind": "ack", "re": late["id"], "ok": True}
          and bare(br_b.acks[-1])["why"] == "sid", (r, br_b.acks[-4:]))
    ticked[:] = [S]
    br_s = P.Bridge(d, conf, hooks)
    br_s.stop_ev.set()
    check("unit: a bridge that was stopped (removed or paired again) answers a further try like any command: stopped",
          br_s.handle(item(cmd("once", pid=pid))) == "refused: stopped" and br_s.state["again"] == 0, br_s.state)
    now = time.time()
    with br_b.lock:
        br_b.st["pids"] = {"%016x" % i: now - i for i in range(P.PIDS_KEEP + 50)}
        br_b._save()
    kept = json.load(open(os.path.join(d, "phone_state.json")))["pids"]
    check("unit: at most %d pids are kept, the newest" % P.PIDS_KEEP,
          len(kept) == P.PIDS_KEEP and "%016x" % 0 in kept and "%016x" % (P.PIDS_KEEP + 49) not in kept, len(kept))
    with br_b.lock:
        br_b.st["pids"] = {"dead" * 4: now - P.MAX_AGE - 86400 - 5, "feed" * 4: now - P.MAX_AGE - 86400 + 60}
        br_b._save()
    kept = json.load(open(os.path.join(d, "phone_state.json")))["pids"]
    check("unit: a pid older than a day and an hour is dropped, a younger one stays", list(kept) == ["feed" * 4], kept)
    with open(os.path.join(d, "phone_state.json"), "w") as f:
        json.dump(dict(kept=1, room_id=br_b.keys["room_id"], since=3, seen={}, cursors={}, pids=["not", "a", "dict"]), f)
    br_c = P.Bridge(d, conf, hooks)
    check("unit: a state file with a broken pids value loads with none (and a file from before 1.5.1, with no pids, too)",
          br_c.st["pids"] == {} and br_c.st["since"] == 3 and br_c.handle(item(cmd("fresh", pid="aa" * 8))) == "accepted", br_c.st.get("pids"))

    class FakeWire:
        def __init__(self):
            self.posted = []

        def call(self, method, path, body=None, timeout=None):
            self.posted.append(body)
            return {"ok": True}
    d2 = os.path.join(root, "unit_pid2")
    os.makedirs(d2)
    br2 = P.Bridge(d2, conf, hooks)
    fw = FakeWire()
    ticked[:] = [S, OTHER]
    br2.push_round(fw)
    ticked[:] = []
    br2.push_round(fw)
    disk = json.load(open(os.path.join(d2, "phone_state.json")))
    snap = json.dumps(dict({"sessions": [], "ask_claude": False}, v=1, kind="state"), sort_keys=True)
    check("unit: the ticked set is written with the state it belongs to (everything unticked: [] on disk, with that state's sig)",
          disk.get("ticked") == [] and disk.get("sig") == snap, (disk.get("ticked"), disk.get("sig")))
    for x in (br, br_b, br_c, br2):
        x.stop_ev.set()


try:
    unit_acks()
    unit_pids()
    relay = Relay(root)
    room1, inv1 = relay.new_room()
    A = Server(root, "MACA", A_PORT)
    check("server up", A.req("GET", "/api/state")[0] == 200)
    r = A.post("/api/relay", {"action": "new", "host": "127.0.0.1", "port": RELAY_PORT, "pin": NO_PIN, "invite": inv1})
    check("A is on the machines' relay room", r.get("ok"), r)

    p0 = A.phone()
    check("bridge off by default: allowed, not paired, not running", p0.get("allowed") is True and p0.get("paired") is False
          and p0.get("on") is False, p0)
    check("no phone files in local/ before pairing", not any(n.startswith("phone") for n in os.listdir(os.path.join(A.data, "local"))))
    st, ans = A.req("POST", "/api/phone/sessions", {"sessions": ["main"]})
    check("ticks before pairing are refused (409)", st == 409, (st, ans))
    codes = [A.req("GET", "/api/phone", token=False)[0], A.req("POST", "/api/phone/pair", {}, token=False)[0],
             A.req("GET", "/api/phone", token="x" * 32)[0], A.req("POST", "/api/phone/remove", {}, token="x" * 32)[0],
             A.req("GET", "/api/phone", host="evil.example")[0], A.req("POST", "/api/phone/pair", {}, host="evil.example")[0]]
    check("routes: 403 without the page key, with a wrong key and with a foreign Host", codes == [403] * 6, codes)

    # ---- pairing
    st, ans = A.req("POST", "/api/phone/pair", {"invite": relay.invite(room1)})
    live_in_room1 = [d for d in relay.devices() if d["room"] == room1 and not d["revoked"]]
    check("an invite to the machines' own room is refused (the relay: this machine's name is taken there); nothing is paired",
          st in (400, 409) and not A.phone().get("paired") and not os.path.exists(os.path.join(A.data, "local", "phone.json"))
          and len(live_in_room1) == 1, (st, ans, live_in_room1))
    roomx, invx = relay.new_room()   # a room another device (not this machine's name) is already in
    w = relay_sync.Wire("127.0.0.1", RELAY_PORT, bytes(16))
    w.call("POST", "/v1/enroll", {"invite": invx, "device": "OTHERPC"})
    w.close()
    st, ans = A.req("POST", "/api/phone/pair", {"invite": relay.invite(roomx)})
    in_x = [d for d in relay.devices() if d["room"] == roomx]
    check("an invite to a room that already has a device is refused (409), and the device it made there is revoked",
          st == 409 and not A.phone().get("paired") and not os.path.exists(os.path.join(A.data, "local", "phone.json"))
          and [d["name"] for d in in_x if not d["revoked"]] == ["OTHERPC"] and len(in_x) == 2, (st, ans, in_x))
    room2, inv2 = relay.new_room()
    st, ans = A.req("POST", "/api/phone/pair", {"invite": inv2})
    payload = (ans or {}).get("payload") or ""
    check("pair with an empty room gives a payload", st == 200 and payload.startswith(P.PAYLOAD_PREFIX), (st, ans))
    pd = P.parse_payload(payload)

    def qr_of(ans):
        """The text the answer's QR code holds, read by tools/qr_test.py's own decoder; "" when there is none."""
        q = (ans or {}).get("qr") or {}
        try:
            d = qr_decode(q.get("rows") or [])
        except (DecodeError, Exception) as e:
            return "no QR: %s" % e
        return d["data"].decode("utf-8") if len(q["rows"]) == q.get("size") else "size does not match"
    qtext = qr_of(ans)
    check("the pair answer carries a QR code (size and rows) that decodes to exactly theline://pair/ + the payload",
          qtext == P.QR_PREFIX + payload == P.qr_text(payload), qtext[:60])
    qinfo = qr_decode(ans["qr"]["rows"])
    print("info: the real payload here is %d characters, the QR text %d bytes: version %d, level %s, mask %d (%d x %d)"
          % (len(payload), len(qtext), qinfo["version"], qinfo["level"], qinfo["mask"], ans["qr"]["size"], ans["qr"]["size"]))
    check("parse_payload gives the same dict for the bare payload and the QR text", P.parse_payload(qtext) == pd, "")
    refused_txt = []
    for junk in ("theline://pair/", "theline://pair/" + payload[len(P.PAYLOAD_PREFIX):], "https://example.com/x"):
        try:
            P.parse_payload(junk)
            refused_txt.append(junk[:30])
        except ValueError:
            pass
    check("a text without the LINEPHONE1- marker is refused", not refused_txt, refused_txt)
    check("the answer's expires is the invite's (epoch seconds, about 10 minutes ahead)",
          isinstance(ans.get("expires"), (int, float)) and 500 < ans["expires"] - time.time() <= 601, ans.get("expires"))
    check("payload: relay URL, pin, phone room, phone key, one-use invite",
          pd["relay"] == "http://127.0.0.1:%d" % RELAY_PORT and pd["pin"] == NO_PIN and pd["room"] == room2
          and re.fullmatch(r"[0-9a-f]{64}", pd["key"]) and re.fullmatch(r"[0-9a-f]{20}", pd["invite"])
          and pd["phone_room"] == P.derive(bytes.fromhex(pd["key"]))["room_id"], pd)
    phone_key = pd["key"]
    import keystore   # noqa: E402  (A's keystore, for the room key only: to prove the phone never gets it)
    keystore.DIR = os.path.join(A.data, "local")
    keystore.SERVICE = KEY_SERVICE   # A stores under KEY_SERVICE; on macOS the Keychain service is the lookup key
    rconf = json.load(open(os.path.join(A.data, "local", "relay.json")))
    room_key = keystore.get(rconf["key_ref"])
    check("the room key is a different key and is not in the payload", room_key and room_key != phone_key
          and room_key not in base64.urlsafe_b64decode(payload[len(P.PAYLOAD_PREFIX):] + "==").decode()
          and room_key not in payload, "")
    leaks = [p for p, b in all_bytes(A.data) if phone_key.encode() in b or payload.encode() in b]
    log_now = open(os.path.join(root, "MACA.log"), "rb").read()
    pinfo = A.phone()
    check("the phone key and the payload are in no file of the data folder, not in the log, not in GET /api/phone",
          not leaks and phone_key.encode() not in log_now and payload.encode() not in log_now
          and phone_key not in json.dumps(pinfo) and phone_key not in json.dumps(A.get("/api/state")), leaks)
    pj = json.load(open(os.path.join(A.data, "local", "phone.json")))
    check("local/phone.json holds no key and no token", "key" not in pj and "token" not in pj
          and pj["ask_claude"] is False and pj["sessions"] == [], pj)
    check("paired and on, nothing ticked", pinfo.get("paired") and pinfo.get("on") and pinfo.get("sessions") == [], pinfo)

    # ---- a machine on a version before 1.3.0 knows no [PHONE-...] tag: the page is told which ones
    sdir = os.path.join(A.data, "room", "status")
    os.makedirs(sdir, exist_ok=True)
    planted_status = []
    for name, ver, prov in (("OLDBOX", "1.2.1", "claude_cli"), ("NEWBOX", "1.3.0", "claude_cli"),
                            ("LOCALBOX", "1.2.1", "ollama"), ("NOVER", None, "claude_cli")):
        body = {"machine": name, "agents": {"x_" + name.lower(): {"state": "idle", "name": "X", "provider": prov}}}
        if ver:
            body["version"] = ver
        planted_status.append(os.path.join(sdir, name + ".json"))
        with open(planted_status[-1], "w") as f:
            json.dump(body, f)
    om = A.phone().get("old_machines")
    for pth in planted_status:
        os.remove(pth)
    check("machines before 1.3.0 (or of an unknown version) that run a Claude are named; newer and local-only ones are not",
          om == [{"machine": "NOVER", "version": "unknown"}, {"machine": "OLDBOX", "version": "1.2.1"}], om)
    check("... and none is named once they are gone", A.phone().get("old_machines") == [], A.phone().get("old_machines"))

    phone = FakePhone(qtext).enroll()   # 1.4.0: from what the QR code holds, as the phone app reads it
    check("the fake phone enrolls from the QR code's text with the one-use invite", bool(phone.d.get("token")))
    check("it holds the phone key only", phone.d["key"] == phone_key and room_key not in json.dumps(phone.d))
    check("the phone gets a state event and no lines while nothing is ticked",
          wait_for(lambda: any(ev and ev.get("kind") == "state" for _, ev, _ in phone.pull()))
          and not any(ev and ev.get("kind") == "line" for _, ev, _ in phone.pull()))

    # ---- sessions: S1 ticked, S2 and main not
    s1 = A.post("/api/sessions", {"name": "Phone session", "members": ["claude_t", "local_t"]})["session"]["id"]
    s2 = A.post("/api/sessions", {"name": "Private session", "members": ["claude_t", "local_t"]})["session"]["id"]
    A.post("/api/send", {"text": "MAIN-SECRET-1"})
    A.post("/api/send", {"text": "S2-SECRET-1", "session": s2})
    A.post("/api/send", {"text": "S1-LINE-1", "session": s1})
    c = http.client.HTTPConnection("127.0.0.1", A_PORT, timeout=20)
    c.request("POST", "/api/upload?session=%s&name=notes.txt" % s1, body=b"FILE-CONTENT-SECRET",
              headers={"X-Line-Token": A.token(), "Content-Type": "application/octet-stream"})
    up = json.loads(c.getresponse().read())
    c.close()
    A.post("/api/send", {"text": "S1 with a file", "session": s1, "files": [up["file"]]})
    r = A.post("/api/phone/sessions", {"sessions": [s1]})
    check("tick one session", r.get("ok") and r["phone"]["sessions"] == [s1], r)

    def lines():
        return [ev for _, ev, _ in phone.pull() if ev and ev.get("kind") == "line"]
    check("the phone gets the ticked session's lines", wait_for(lambda: {"S1-LINE-1", "S1 with a file"} <= {e["text"] for e in lines()}),
          [e["text"] for e in lines()])
    check("a state event names the ticked session only", wait_for(lambda: [s["name"] for s in [ev for _, ev, _ in phone.pull()
          if ev and ev.get("kind") == "state"][-1]["sessions"]] == ["Phone session"]))

    def no_leak():
        bad = []
        for seq, ev, it in phone.pull():
            if ev is None:
                bad.append("seq %s does not open with the phone key" % seq)
                continue
            if ev.get("kind") == "line" and not set(ev) <= {"v", "kind", "sid", "id", "author", "ts", "text", "model",
                                                            "human", "via", "re"}:
                bad.append("line keys %s" % sorted(ev))
            if ev.get("kind") == "ack" and not (set(ev) <= {"v", "kind", "re", "ok", "why", "ts"}
                                                and ev.get("why") in (None,) + tuple(P.ACK_WHY)):
                bad.append("ack %s" % sorted(ev))
            txt = json.dumps(ev)
            for s in ("MAIN-SECRET", "S2-SECRET", "FILE-CONTENT-SECRET", "notes.txt", up["file"], room_key, s2,
                      A.data.replace("\\", "\\\\"), "Private session"):
                if s in txt:
                    bad.append("seq %s holds %r" % (seq, s[:20]))
            if ev.get("kind") == "line" and ev.get("sid") != s1:
                bad.append("a line from %s" % ev.get("sid"))
        rk = bytes.fromhex(room_key)
        for it in phone.raw(0):
            blob = base64.b64decode(it["blob"])
            if rk in blob or room_key.encode() in blob or base64.b64encode(rk) in blob:
                bad.append("room key bytes in a blob")
        return bad
    bad = no_leak()
    check("everything in the phone room opens with the phone key and holds no unticked text, no file, no path and no "
          "room-key bytes", not bad, bad)

    # ---- say, with Claude requests off (the default)
    since_before_say = json.load(open(os.path.join(A.data, "local", "phone_state.json")))["since"]
    phone.say(s1, "from phone, asking both", ask=["claude_t", "local_t"])

    def found(text, sid=None):
        return [m for m in A.msgs(sid or s1) if m.get("text") == text]
    check("a phone line lands in the session", wait_for(lambda: found("from phone, asking both")))
    m = (found("from phone, asking both") or [{}])[0]
    check("as the owner's line, marked via phone", m.get("kind") == "human" and m.get("from") == "owner"
          and m.get("via") == "phone" and m.get("machine") == "MACA", m)
    check("Claude requests off: the Claude in ask is dropped, the local model is kept, and the line says so",
          m.get("to") == ["local_t"] and m.get("phone_claude") is False and m.get("phone_dropped") == ["Claude (T)"], m)
    phone.say(s1, "@claude_t from phone by name")
    check("an @name of a Claude in the text is dropped too", wait_for(lambda: found("@claude_t from phone by name")))
    m = (found("@claude_t from phone by name") or [{}])[0]
    check("... and the line says so", m.get("to") == [] and m.get("phone_dropped") == ["Claude (T)"], m)
    check("the phone sees its own line come back", wait_for(lambda: any(e["text"] == "from phone, asking both" for e in lines())))
    # ---- the local hop: a local model's answer to a phone line (Claude requests off) wakes no Claude by @name
    hop_srv = fake_local_model()
    s3 = A.post("/api/sessions", {"name": "Hop session", "members": ["claude_t", "local_hop"]})["session"]["id"]
    A.post("/api/phone/sessions", {"sessions": [s1, s3]})
    time.sleep(2)

    def hop_reply(after_text):
        ms = A.msgs(s3)
        i = next((k for k, m in enumerate(ms) if m.get("text") == after_text), None)
        return next((m for m in ms[i + 1:] if m.get("from") == "local_hop" and m.get("kind") == "ai"), None) if i is not None else None
    phone.say(s3, "HOP from phone", ask=["local_hop"])
    check("local hop: the phone line reaches the local model", wait_for(lambda: hop_reply("HOP from phone"), 40),
          [m.get("text") for m in A.msgs(s3)])
    m = hop_reply("HOP from phone") or {}
    check("local hop: its answer names @claude_t but wakes nobody (to is empty)",
          "@claude_t" in (m.get("text") or "") and m.get("to") == [], m)
    A.post("/api/send", {"text": "HOP typed", "session": s3, "to": ["local_hop"]})
    check("local hop control: a typed line reaches the local model", wait_for(lambda: hop_reply("HOP typed"), 40))
    m = hop_reply("HOP typed") or {}
    check("local hop control: an answer to a typed line still wakes the Claude it names", m.get("to") == ["claude_t"], m)
    A.post("/api/phone/sessions", {"sessions": [s1]})
    hop_srv.shutdown()
    time.sleep(2)
    r = A.post("/api/phone/ask_claude", {"on": True})
    check("switch on", r.get("ok") and r["phone"]["ask_claude"] is True, r)
    phone.say(s1, "from phone, Claude allowed", ask=["claude_t"])
    check("Claude requests on: the phone line asks the Claude like a typed line", wait_for(lambda: found("from phone, Claude allowed")))
    m = (found("from phone, Claude allowed") or [{}])[0]
    check("... no phone_claude mark, via phone kept", m.get("to") == ["claude_t"] and "phone_claude" not in m
          and m.get("via") == "phone", m)
    A.post("/api/phone/ask_claude", {"on": False})
    acc0 = A.phone().get("accepted", 0)
    phone.stop(s1)
    check("stop for a ticked session is accepted", wait_for(lambda: A.phone().get("accepted", 0) == acc0 + 1), A.phone())

    # ---- 1.5.0: acks, and what a line says about itself (human, via, re)
    def acks():
        return [ev for _, ev, _ in phone.pull() if ev and ev.get("kind") == "ack"]

    def ack_for(eid):
        return next((a for a in acks() if a.get("re") == eid), None)

    def bare(a):
        return {k: v for k, v in (a or {}).items() if k != "ts"}

    def line_of(text):
        return next((e for e in lines() if e["text"] == text), None)
    eid_ok, eid_stop = pysecrets.token_hex(16), pysecrets.token_hex(16)
    phone.say(s1, "ACKED from phone", eid=eid_ok)
    check("an accepted say is acked: ok true, re = the phone's event id, no why",
          wait_for(lambda: ack_for(eid_ok)) and bare(ack_for(eid_ok)) == {"v": 1, "kind": "ack", "re": eid_ok, "ok": True}, ack_for(eid_ok))
    ln = wait_for(lambda: line_of("ACKED from phone")) and line_of("ACKED from phone") or {}
    check("its line comes back with re = that id, human true, via phone",
          ln.get("re") == eid_ok and ln.get("human") is True and ln.get("via") == "phone", ln)
    check("the stored line keeps the id (phone_eid)", (found("ACKED from phone") or [{}])[0].get("phone_eid") == eid_ok,
          found("ACKED from phone"))
    A.post("/api/send", {"text": "TYPED on the computer", "session": s1})
    ln = wait_for(lambda: line_of("TYPED on the computer")) and line_of("TYPED on the computer") or {}
    check("a line typed on the computer: human true, no via, no re", ln.get("human") is True and "via" not in ln and "re" not in ln, ln)
    ai = [e for e in lines() if e.get("sid") == s3 and e["text"].startswith("HOP-REPLY")]
    check("an AI's line: human false, no via, no re", len(ai) >= 1 and all(e.get("human") is False and "via" not in e and "re" not in e
                                                                         for e in ai), ai)
    check("every line says human as true or false", all(isinstance(e.get("human"), bool) for e in lines()),
          [e for e in lines() if not isinstance(e.get("human"), bool)])
    phone.stop(s1, eid=eid_stop)
    check("an accepted stop is acked too", wait_for(lambda: ack_for(eid_stop)) and bare(ack_for(eid_stop)) ==
          {"v": 1, "kind": "ack", "re": eid_stop, "ok": True}, ack_for(eid_stop))

    # ---- 1.5.1: one line, two tries (Retry on the phone: a new event id, the same pid)
    pid_t, e1, e2 = pysecrets.token_hex(8), pysecrets.token_hex(16), pysecrets.token_hex(16)
    phone.say(s1, "TWICE by the phone", eid=e1, pid=pid_t)
    phone.say(s1, "TWICE by the phone", eid=e2, pid=pid_t)
    check("a line tried twice (one pid, two event ids): both tries are answered ok",
          wait_for(lambda: ack_for(e1) and ack_for(e2)) and bare(ack_for(e1)) == {"v": 1, "kind": "ack", "re": e1, "ok": True}
          and bare(ack_for(e2)) == {"v": 1, "kind": "ack", "re": e2, "ok": True}, (ack_for(e1), ack_for(e2)))
    time.sleep(1.5)
    check("... the line is in the session once, with the first try's id", [m.get("phone_eid") for m in found("TWICE by the phone")] == [e1],
          found("TWICE by the phone"))
    check("... and comes back to the phone once, naming the first try",
          wait_for(lambda: line_of("TWICE by the phone")) and [e.get("re") for e in lines() if e["text"] == "TWICE by the phone"] == [e1],
          [e for e in lines() if e["text"] == "TWICE by the phone"])

    # ---- refusals
    def count_all():   # system notes of earlier turns (the closed local model port, the switched-off Claude) may still land
        return sum(1 for s in ("main", s1, s2) for m in A.msgs(s) if m.get("kind") != "system")

    def refused(why, send, n=1):
        before, total = dict(A.phone().get("why") or {}), count_all()
        send()
        ok = wait_for(lambda: (A.phone().get("why") or {}).get(why, 0) >= before.get(why, 0) + n)
        time.sleep(0.6)
        return ok and count_all() == total, (before, A.phone().get("why"), total, count_all())
    now = time.time()
    good = {"v": 1, "kind": "say", "sid": s1, "text": "SHOULD-NOT-LAND", "ts": now}
    check("a box sealed with another key is refused (forged)",
          *refused("forged", lambda: phone.send(good, keys=P.derive(pysecrets.token_bytes(32)))))
    check("a box sealed for the other direction is refused (forged)", *refused("forged", lambda: phone.send(good, direction="out")))

    def tampered():
        eid = pysecrets.token_hex(16)
        b = bytearray(base64.b64decode(P.seal(phone.keys, "in", eid, phone.d["device_id"], good)))
        b[20] ^= 1
        phone.post_blob(eid, base64.b64encode(bytes(b)).decode())
    check("a changed box is refused (forged)", *refused("forged", tampered))
    check("an unknown kind is refused", *refused("unknown", lambda: phone.send({"v": 1, "kind": "settings", "sid": s1, "ts": now})))
    check("an unknown key (files) is refused", *refused("bad", lambda: phone.send(dict(good, files=["x"]))))
    check("path-like sids are refused", *refused("sid", lambda: [phone.send(dict(good, sid=x)) for x in
                                                                ("../main", "main/../x", "sessions/" + s1, s1 + "/..")], 4))
    check("an unticked session is refused", *refused("sid", lambda: phone.send(dict(good, sid=s2))))
    check("main, not ticked, is refused", *refused("sid", lambda: phone.send(dict(good, sid="main"))))
    check("an old command is refused", *refused("stale", lambda: phone.send(dict(good, ts=now - 7200))))
    check("a command from the future is refused", *refused("stale", lambda: phone.send(dict(good, ts=now + 3600))))
    check("an empty line is refused", *refused("bad", lambda: phone.send(dict(good, text="   "))))
    check("a line over the typed line's cap (2,000,000 bytes) is refused",
          *refused("too_big", lambda: phone.send(dict(good, text="x" * 2000001, ts=time.time()))))
    check("an ask that is not a list of member ids is refused", *refused("bad", lambda: phone.send(dict(good, ask="claude_t"))))
    check("nothing refused landed anywhere", not any("SHOULD-NOT-LAND" in json.dumps(A.msgs(s)) for s in ("main", s1, s2)))
    eid_no, eid_forged, eid_last = (pysecrets.token_hex(16) for _ in range(3))
    phone.send(dict(good, sid=s2, ts=time.time()), eid=eid_no)
    phone.send(dict(good, ts=time.time()), keys=P.derive(pysecrets.token_bytes(32)), eid=eid_forged)
    phone.send(dict(good, kind="LEAK-KIND-TEXT", ts=time.time()), eid=eid_last)
    check("a refused command is acked: ok false and the short fixed word (sid)",
          wait_for(lambda: ack_for(eid_no)) and bare(ack_for(eid_no)) == {"v": 1, "kind": "ack", "re": eid_no, "ok": False, "why": "sid"},
          ack_for(eid_no))
    check("... an unknown kind too (unknown)", wait_for(lambda: ack_for(eid_last)) and bare(ack_for(eid_last)) ==
          {"v": 1, "kind": "ack", "re": eid_last, "ok": False, "why": "unknown"}, ack_for(eid_last))
    check("a forged box gets no ack (the ack of the command sent after it is already there)", ack_for(eid_forged) is None, ack_for(eid_forged))
    own = {it["id"] for it in phone.raw(0) if it.get("from") == phone.d["device_id"]}
    res = [a.get("re") for a in acks()]
    dump = json.dumps(acks())
    check("every ack names one event this phone sent, at most once, and holds no text of any command",
          res and set(res) <= own and len(res) == len(set(res)) and all(set(a) <= ACK_KEYS and a.get("why") in (None,) + tuple(P.ACK_WHY)
                                                                        for a in acks())
          and not any(x in dump for x in ("SHOULD-NOT-LAND", "LEAK-KIND-TEXT", "ACKED from phone", "from phone")), (len(res), len(own)))

    # ---- replay: the relay serves old events again (cursor lost); the seen ids on disk stop them
    n_before = {t: len(found(t)) for t in ("from phone, asking both", "@claude_t from phone by name", "from phone, Claude allowed")}
    A.stop()
    sp = os.path.join(A.data, "local", "phone_state.json")
    stt = json.load(open(sp))
    stt["since"] = since_before_say
    with open(sp, "w") as f:
        json.dump(stt, f)
    A.start()
    check("after a restart the bridge reads the old events again and refuses every one (replay)",
          wait_for(lambda: (A.phone().get("why") or {}).get("replay", 0) >= 3), A.phone())
    time.sleep(1)
    check("... and no phone line landed twice", {t: len(found(t)) for t in n_before} == n_before == {t: 1 for t in n_before},
          ({t: len(found(t)) for t in n_before}, n_before))
    check("... and a replayed command is not acked again", len([a for a in acks() if a.get("re") in (eid_ok, eid_stop, eid_no)]) == 3,
          [a for a in acks() if a.get("re") in (eid_ok, eid_stop, eid_no)])
    e3 = pysecrets.token_hex(16)
    phone.say(s1, "TWICE by the phone", eid=e3, pid=pid_t)
    check("1.5.1: a third try of that line after the restart is answered ok and still not posted",
          wait_for(lambda: ack_for(e3)) and bare(ack_for(e3)) == {"v": 1, "kind": "ack", "re": e3, "ok": True}
          and time.sleep(1.5) is None and len(found("TWICE by the phone")) == 1, (ack_for(e3), found("TWICE by the phone")))

    # ---- rate
    acc0 = A.phone().get("accepted", 0)
    for i in range(P.RATE + 5):
        phone.say(s1, "burst %d" % i)
    check("more than %d commands a minute: the rest are refused (rate)" % P.RATE,
          wait_for(lambda: (A.phone().get("why") or {}).get("rate", 0) >= 5, 20), A.phone())
    time.sleep(1)
    got = A.phone().get("accepted", 0) - acc0
    burst = [m for m in A.msgs(s1) if str(m.get("text", "")).startswith("burst ")]
    check("... exactly %d of the burst landed" % P.RATE, got == P.RATE and len(burst) == P.RATE, (got, len(burst)))
    check("... and the phone is told which ones were refused (5 acks with why rate)",
          wait_for(lambda: len([a for a in acks() if a.get("why") == "rate"]) == 5), [a for a in acks() if a.get("why") == "rate"])

    # ---- untick
    A.post("/api/phone/sessions", {"sessions": []})
    seq_now = max([s for s, _, _ in phone.pull()] or [0])
    A.post("/api/send", {"text": "S1-AFTER-UNTICK", "session": s1})
    time.sleep(3)
    check("an unticked session sends nothing new", not any(ev and "S1-AFTER-UNTICK" in json.dumps(ev) for _, ev, _ in phone.pull(seq_now)))

    # ---- remove
    A.post("/api/phone/sessions", {"sessions": [s1]})
    time.sleep(2)
    r = A.post("/api/phone/remove", {})
    loc = os.listdir(os.path.join(A.data, "local"))
    keys_json = open(os.path.join(A.data, "local", "keys.json")).read() if "keys.json" in loc else ""
    check("remove: ok, and the relay was told", r.get("ok") and r.get("told_relay") is True, r)
    check("remove leaves no phone file and no phone key in local/", not any(n.startswith("phone") for n in loc)
          and "phone:" not in keys_json, (loc, keys_json[:200]))
    if sys.platform == "darwin":
        kc = keychain_accounts()
        check("remove leaves no phone:k_ / phone:t_ item in the macOS Keychain (the relay items stay)",
              not [a for a in kc if a.startswith("phone:")] and any(a.startswith("relay:") for a in kc), kc)
    check("remove: not paired, not running", r["phone"].get("paired") is False and r["phone"].get("on") is False, r)
    evs = phone.pull()
    check("the phone's last event is \"removed\"", evs and evs[-1][1] and evs[-1][1].get("kind") == "removed", evs[-1:])
    last = evs[-1][0]
    A.post("/api/send", {"text": "S1-AFTER-REMOVE", "session": s1})
    time.sleep(3)
    check("after remove the phone gets nothing new", phone.pull(last) == [])
    me = [d for d in relay.devices() if d["room"] == room2 and d["name"] == "MACA"]
    check("this machine left the phone room (its device is revoked)", me and all(d["revoked"] for d in me), me)
    phone.say(s1, "after remove")
    time.sleep(2)
    check("a line the phone sends after remove lands nowhere", not found("after remove"))
    leaks = [p for p, b in all_bytes(A.data) if phone_key.encode() in b]
    check("the phone key is in no file after remove", not leaks, leaks)

    # ---- a stopped bridge writes no state (Remove deletes the file right after; Pair again reuses the path)
    udir = os.path.join(root, "unit")
    os.makedirs(udir)
    ub = P.Bridge(udir, {"key": "11" * 32, "device_id": "d_unit", "host": "127.0.0.1", "port": DEAD, "pin": NO_PIN,
                         "token": "t"}, {})
    upath = os.path.join(udir, "phone_state.json")
    with ub.lock:
        ub._save()
    wrote = os.path.exists(upath)
    os.remove(upath)
    ub.stop()
    with ub.lock:
        ub.st["since"] = 7
        ub._save()
    check("a stopped bridge writes no state file (a late poll cannot put the old room's state back)",
          wrote and not os.path.exists(upath), (wrote, os.listdir(udir)))

    # ---- pair again (1.4.0): a fresh QR code too, for the new key; the new phone enrolls from it, the old one is dropped
    room4, inv4 = relay.new_room()
    st, ans = A.req("POST", "/api/phone/pair", {"invite": inv4})
    first = (ans or {}).get("payload") or ""
    old_phone = FakePhone(qr_of(ans)).enroll("OLDPHONE") if st == 200 else None
    st2, ans2 = A.req("POST", "/api/phone/pair", {})
    again = (ans2 or {}).get("payload") or ""
    q2 = qr_of(ans2)
    check("pair again: a new payload with a new key, and a new QR code that decodes to exactly theline://pair/ + it",
          st == 200 and st2 == 200 and again and again != first and q2 == P.qr_text(again)
          and P.parse_payload(again)["key"] != P.parse_payload(first)["key"] and ans2["qr"] != ans["qr"], (st, st2, q2[:40]))
    new_phone = FakePhone(q2).enroll("NEWPHONE")
    olds = [d for d in relay.devices() if old_phone and d["id"] == old_phone.d.get("device_id")]
    check("... the new phone enrolls from the new QR code, and the old phone's device is revoked",
          bool(new_phone.d.get("token")) and olds and all(d["revoked"] for d in olds), olds)
    leaks = [p for p, b in all_bytes(A.data) if again.encode() in b or q2.encode() in b]
    check("... and neither the payload nor the QR text is in any file of the data folder or the log",
          not leaks and again.encode() not in open(os.path.join(root, "MACA.log"), "rb").read(), leaks)
    A.post("/api/phone/remove", {})

    # ---- "phone": "never"
    room3, inv3 = relay.new_room()
    w = relay_sync.Wire("127.0.0.1", RELAY_PORT, bytes(16))
    en = w.call("POST", "/v1/enroll", {"invite": inv3, "device": "NEVR"})
    w.close()
    ndata = os.path.join(root, "NEVR")
    os.makedirs(os.path.join(ndata, "local"))
    keystore.DIR = os.path.join(ndata, "local")
    kref, tref = "phone:k_planted", "phone:t_planted"
    keystore.set(kref, pysecrets.token_hex(32))
    keystore.set(tref, en["token"])
    with open(os.path.join(ndata, "local", "phone.json"), "w") as f:
        json.dump({"v": 1, "host": "127.0.0.1", "port": RELAY_PORT, "pin": NO_PIN, "relay_room": room3, "device": "NEVR",
                   "device_id": en["device_id"], "key_ref": kref, "token_ref": tref, "sessions": ["main"],
                   "ask_claude": False}, f)
    N = Server(root, "NEVR", N_PORT, {"phone": "never"})
    st, ans = N.req("GET", "/api/phone")
    check('"phone": "never": GET /api/phone refuses, and says why', st == 403 and "never" in json.dumps(ans), (st, ans))
    codes = [N.req("POST", p, b) for p, b in (("/api/phone/pair", {"invite": "0" * 20}), ("/api/phone/sessions", {"sessions": []}),
                                              ("/api/phone/ask_claude", {"on": True}), ("/api/phone/remove", {}))]
    check('"phone": "never": every POST /api/phone/... refuses with the reason', all(c[0] == 403 and "never" in json.dumps(c[1])
                                                                                   for c in codes), codes)
    time.sleep(4)
    planted = [d for d in relay.devices() if d["id"] == en["device_id"]][0]
    check('"phone": "never": a paired phone.json on disk does not start the bridge (its device never reached the relay)',
          planted["last_seen"] is None and os.path.exists(os.path.join(ndata, "local", "phone.json")), planted)
finally:
    for s in (A, N):
        if s:
            try:
                s.stop()
            except Exception:
                pass
    if relay:
        relay.stop()
    errs = ""
    for n in ("MACA", "NEVR", "relay"):
        p = os.path.join(root, n + ".log")
        if os.path.exists(p):
            errs += open(p, encoding="utf-8", errors="replace").read()
    if "Traceback" in errs:
        print(errs[-3000:])
        failed.append("a traceback in a log")
    shutil.rmtree(root, ignore_errors=True)
    if sys.platform == "darwin":   # the servers stored real Keychain items under KEY_SERVICE: delete every one
        for _ in range(64):
            if subprocess.run(["security", "delete-generic-password", "-s", KEY_SERVICE],
                              capture_output=True).returncode != 0:
                break
        left = keychain_accounts()
        print("Keychain service %r: %d items left after cleanup" % (KEY_SERVICE, len(left)))
        if left:
            failed.append("Keychain items left: %s" % left)

print("\n%d of %d passed" % (len(passed), len(passed) + len(failed)))
sys.exit(1 if failed else 0)
