"""End to end: two real server.py processes (temp data folders, scratch ports) share a room through a stand-in relay.
They start a relay room, make a code, join with it, and a line typed on one shows up on the other; a session made on
one shows up on the other; delete and restore follow; no answer the page gets holds the room key or the token; leave
works. No AI members, Voice never on, nothing on the live ports. Run: python3 tools/relay_e2e_test.py"""
import json
import os
import secrets as pysecrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "tools"))
from relay_stub import Stub, serve  # noqa: E402

passed, failed = [], []


def check(name, ok, detail=""):
    (passed if ok else failed).append(name)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)[:300]))


def wait_for(fn, t=10.0):
    end = time.time() + t
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


class Server:
    def __init__(self, root, machine, port):
        self.data, self.port = os.path.join(root, machine), port
        os.makedirs(self.data)
        with open(os.path.join(self.data, "config.json"), "w") as f:
            json.dump({"machine": machine, "port": port, "human": {"id": "owner", "name": "Tester"}, "agents": [],
                       "line_log_dir": "", "room_claude_enabled": False}, f)
        env = dict(os.environ, THE_LINE_DATA=self.data, THE_LINE_KEYCHAIN_SERVICE=KEY_SERVICE)
        self.log = open(os.path.join(root, machine + ".log"), "w")
        self.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")], env=env,
                                     stdout=self.log, stderr=subprocess.STDOUT)
        wait_for(lambda: self.get("/api/state") is not None)

    def token(self):
        with open(os.path.join(self.data, "local", "page_token")) as f:
            return f.read().strip()

    def req(self, method, path, body=None):
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), method=method,
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={"X-Line-Token": self.token(), "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=20) as a:
                raw = a.read().decode()
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
        self.last_raw = raw
        return json.loads(raw)

    def get(self, path):
        try:
            return self.req("GET", path)
        except Exception:
            return None

    def post(self, path, body):
        return self.req("POST", path, body)

    def stop(self):
        try:
            self.post("/api/shutdown", {})
        except Exception:
            pass
        try:
            self.proc.wait(10)
        except Exception:
            self.proc.kill()
        self.log.close()


REAL = "--real" in sys.argv   # the real relay/relay.py with its own TLS certificate, instead of the stand-in
KEY_SERVICE = "The Line relay e2e " + pysecrets.token_hex(4)   # never the live app's Keychain service


class RealRelay:
    """relay/relay.py on 127.0.0.1 with a fresh self-signed certificate, run as a separate process."""
    def __init__(self, root):
        self.data = os.path.join(root, "relaydata")
        os.makedirs(self.data)
        rp = os.path.join(HERE, "relay", "relay.py")
        self.rp = rp
        self.pin = subprocess.run([sys.executable, rp, "make-cert", "--data", self.data, "--ip", "127.0.0.1"],
                                  capture_output=True, text=True, check=True).stdout.strip().splitlines()[-1]
        out = json.loads(subprocess.run([sys.executable, rp, "new-room", "--data", self.data, "--json"],
                                        capture_output=True, text=True, check=True).stdout)
        self.room, self.first_invite = out["room"], out["invite"]
        self.port = 5983
        self.log = open(os.path.join(root, "relay.log"), "w")
        self.proc = subprocess.Popen([sys.executable, rp, "serve", "--data", self.data, "--host", "127.0.0.1",
                                      "--port", str(self.port)], stdout=self.log, stderr=subprocess.STDOUT)
        time.sleep(1.0)

    def invite(self):
        return json.loads(subprocess.run([sys.executable, self.rp, "invite", "--data", self.data, "--room", self.room,
                                          "--json"], capture_output=True, text=True, check=True).stdout)["invite"]

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except Exception:
            self.proc.kill()
        self.log.close()


root = tempfile.mkdtemp(prefix="relay_e2e_")
servers = []
real = None
try:
    if REAL:
        real = RealRelay(root)
        print("real relay.py on 127.0.0.1:%d, TLS, pin %s..." % (real.port, real.pin[:12]))
    stub = Stub()
    srv = serve(stub)
    RHOST_PORT = (real.port if real else srv.server_address[1])
    RPIN = real.pin if real else "00" * 16
    new_invite = (lambda: real.first_invite) if real else stub.invite
    A = Server(root, "MACA", 5981)
    servers.append(A)
    B = Server(root, "WINB", 5982)
    servers.append(B)
    check("both servers up", A.get("/api/state") and B.get("/api/state"))
    check("relay off by default", A.get("/api/relay") == {"on": False})

    inv = new_invite()
    r = A.post("/api/relay", {"action": "new", "host": "127.0.0.1", "port": RHOST_PORT, "pin": RPIN, "invite": inv})
    check("A starts a relay room", r.get("ok") and r["relay"]["on"], r)
    r = A.post("/api/relay", {"action": "new", "host": "127.0.0.1", "port": RHOST_PORT, "pin": RPIN, "invite": inv})
    check("a second start is refused", r.get("ok") is False, r)
    r = A.post("/api/relay", {"action": "code"})
    code = r.get("code") or ""
    check("A makes a code", code.startswith("LINE-"), r)
    r = B.post("/api/relay", {"action": "join", "code": code[:-1] + ("A" if code[-1] != "A" else "B")})
    check("a code with a typo is refused", r.get("ok") is False and "typo" in r.get("problem", ""), r)
    r = B.post("/api/relay", {"action": "join", "code": code})
    check("B joins with the code", r.get("ok") and r["relay"]["on"], r)
    r = B.post("/api/relay", {"action": "join", "code": code})
    check("the same code cannot be used again", r.get("ok") is False, r)

    sys.path.insert(0, HERE)
    os.environ["THE_LINE_KEYCHAIN_SERVICE"] = KEY_SERVICE
    os.environ["THE_LINE_DATA"] = A.data
    import keystore   # noqa: E402  (A's keystore, under the test service)
    conf = json.load(open(os.path.join(A.data, "local", "relay.json")))
    secrets_ = (keystore.get(conf["key_ref"]), keystore.get(conf["token_ref"]))
    check("room key and token are in the keystore", all(secrets_) and len(secrets_[0]) == 64, conf)
    check("F11 both keystore refs carry the device id", conf["key_ref"].endswith(conf["device_id"].replace("_", "")[-16:])
          and conf["token_ref"].endswith(conf["device_id"].replace("_", "")[-16:]), conf)
    check("relay.json holds neither", not any(x in json.dumps(conf) for x in secrets_) and "room_key" not in conf and "token" not in conf, conf)
    for who, s in (("A", A), ("B", B)):
        st = json.dumps(s.get("/api/state")) + json.dumps(s.get("/api/relay")) + json.dumps(s.get("/api/peek") or {})
        check("no key or token in %s's page answers" % who, not any(x in st for x in secrets_))
    pk = A.get("/api/peek") or {}
    check("peek says the relay is on, and nothing more", pk.get("relay") == {"on": True, "problem": False}, pk.get("relay"))
    check("nothing about the relay in the room", not any("relay" in n for _, _, fs in os.walk(os.path.join(A.data, "room")) for n in fs))

    time.sleep(1.5)   # both have indexed their rooms
    A.post("/api/send", {"text": "hello through the relay"})
    check("A's line shows up on B", wait_for(lambda: any(m["text"] == "hello through the relay" for m in B.get("/api/messages"))))
    B.post("/api/send", {"text": "and back from B"})
    check("B's line shows up on A", wait_for(lambda: any(m["text"] == "and back from B" for m in A.get("/api/messages"))))
    m = [x for x in B.get("/api/messages") if x["text"] == "hello through the relay"][0]
    check("the line keeps its machine (MACA)", m.get("machine") == "MACA", m)

    r = A.post("/api/sessions", {"name": "Relay session"})
    sid = (r.get("session") or {}).get("id")
    check("A makes a session", bool(sid), r)
    check("the session shows up on B", wait_for(lambda: any(s["id"] == sid for s in B.get("/api/sessions")["sessions"])))
    A.post("/api/send", {"text": "inside the session", "session": sid})
    check("a session line shows up on B", wait_for(lambda: any(x["text"] == "inside the session"
                                                               for x in B.get("/api/messages?session=" + sid))))
    r = B.post("/api/sessions/%s/delete" % sid, {})
    check("B deletes it", r.get("ok"), r)
    check("the delete reaches A", wait_for(lambda: not any(s["id"] == sid for s in A.get("/api/sessions")["sessions"])))
    r = A.post("/api/sessions/%s/restore" % sid, {})
    check("A restores it", r.get("ok"), r)
    check("the restore reaches B", wait_for(lambda: any(s["id"] == sid for s in B.get("/api/sessions")["sessions"])))
    check("its line came back with it", wait_for(lambda: any(x["text"] == "inside the session"
                                                             for x in B.get("/api/messages?session=" + sid))))
    st = A.get("/api/relay")
    check("A counts what it sent", st["pushed"] > 0 and st["refused"] == 0, st)
    if real:
        blob = b"".join(open(os.path.join(dp, f), "rb").read() for dp, _, fs in os.walk(real.data) for f in fs)
        check("the relay's files hold no plaintext", b"hello through" not in blob and b"Relay session" not in blob
              and b"inside the session" not in blob)
    else:
        check("the relay held only sealed boxes", all(b"hello through" not in __import__("base64").b64decode(e["blob"])
                                                      for e in stub.events))

    r = B.post("/api/relay", {"action": "leave"})
    check("B leaves", r.get("ok") and not r["relay"]["on"], r)
    check("B's peek says the relay is off", (B.get("/api/peek") or {}).get("relay") == {"on": False, "problem": False})
    check("B's relay.json is gone", not os.path.exists(os.path.join(B.data, "local", "relay.json")))
    A.post("/api/send", {"text": "after B left"})
    time.sleep(2)
    check("B gets nothing after leaving", not any(x["text"] == "after B left" for x in B.get("/api/messages")))
finally:
    for s in servers:   # leave first: it removes the keystore items (Keychain on a Mac) this test made
        try:
            s.post("/api/relay", {"action": "leave"})
        except Exception:
            pass
    for s in servers:
        s.stop()
    if real:
        real.stop()
    errs = ""
    for n in ("MACA", "WINB"):
        p = os.path.join(root, n + ".log")
        if os.path.exists(p):
            errs += open(p).read()
    if real and os.path.exists(os.path.join(root, "relay.log")):
        errs += open(os.path.join(root, "relay.log")).read()
    if "Traceback" in errs:
        print(errs[-2000:])
    shutil.rmtree(root, ignore_errors=True)

print("\n%d of %d passed" % (len(passed), len(passed) + len(failed)))
sys.exit(1 if failed else 0)
