"""The phone page (phone/) end to end in headless Edge: the real relay/relay.py (plain http on 127.0.0.1), an empty phone
room, a real server.py with a throwaway data folder, and phone/ served same-origin with the relay's /v1 through a tiny
reverse proxy inside this test (the relay sends no CORS headers and is not changed).

Ports 5981 to 5984 only, all on 127.0.0.1. No AI is called (accounts_off, the room's Claude off, the local model's
endpoint is a closed port). Every process is hidden; the browser is headless. Skips (exit 0) with a clear line when
Playwright or Edge is missing.

Injection (said in the report too): states the real flow cannot reach (Ask chips, someone answering, an ack with words
the page does not know, a line carrying "re" for a held-back say, an archived session, a session the computer does not
have) come from a second test device enrolled in
the phone room with the relay's own `invite` command. The test holds the payload, so it derives the phone key and
seals real "out" boxes; the page treats them like the computer's. Nothing in phone/ has a test-only path.
"The computer is off" is the test's own proxy answering the phone's POST /v1/events with the relay's OK and passing
nothing on. The computer's real acks (1.5.0: ok true for a line it took, ok false + "sid" for a session that is not
shared) are checked as they come, marked [real].

Run: python3 tools/phone_page_test.py            screenshots go to $PHONE_SHOTS (default: a temp folder)"""
import base64
import http.client
import http.server
import json
import os
import re
import secrets
import shutil
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import phone_bridge as P   # noqa: E402
import relay_sync          # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except Exception:
    print("SKIP phone_page_test: Playwright for Python is not installed")
    sys.exit(0)

RELAY_PORT, A_PORT, PROXY_PORT, DEAD = 5981, 5982, 5983, 5984
HIDDEN = 0x08000000 if os.name == "nt" else 0
KEY_SERVICE = "The Line phone page test " + secrets.token_hex(4)
ENV = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")}
NO_PIN = "00" * 16
PHONE_DIR = os.path.join(HERE, "phone")
SHOTS = os.environ.get("PHONE_SHOTS") or tempfile.mkdtemp(prefix="phone_shots_")
GHOST = "0f0f0f0f"   # a session id the computer does not have: the phone's say there is refused, no line comes back

passed, failed = [], []


def check(name, ok, detail=""):
    (passed if ok else failed).append(name)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)[:500]), flush=True)


def wait_for(fn, t=15.0):
    end = time.time() + t
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


# ---------------------------------------------------------------- relay, server, proxy

class Relay:
    def __init__(self, root):
        self.data = os.path.join(root, "relaydata")
        self.rp = os.path.join(HERE, "relay", "relay.py")
        self.log = open(os.path.join(root, "relay.log"), "w")
        self.proc = subprocess.Popen([sys.executable, self.rp, "serve", "--data", self.data, "--host", "127.0.0.1",
                                      "--port", str(RELAY_PORT), "--plain"], stdout=self.log, stderr=subprocess.STDOUT,
                                     env=ENV, creationflags=HIDDEN)
        wait_for(lambda: relay_sync.Wire("127.0.0.1", RELAY_PORT, bytes(16)).call("GET", "/v1/health").get("ok"), 10)

    def run(self, *args):
        return subprocess.run([sys.executable, self.rp] + list(args) + ["--data", self.data], capture_output=True,
                              text=True, env=ENV, creationflags=HIDDEN)

    def cli(self, *args):
        return json.loads(self.run(*(list(args) + ["--json"])).stdout)

    def new_room(self):
        d = self.cli("new-room")
        return d["room"], d["invite"]

    def devices(self):
        db = sqlite3.connect(os.path.join(self.data, "relay.db"), timeout=10)
        try:
            return [dict(zip(("id", "room", "name", "revoked"), r)) for r in db.execute("SELECT id, room, name, revoked FROM devices")]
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
    def __init__(self, root, machine, port):
        self.root, self.machine, self.port = root, machine, port
        self.data = os.path.join(root, machine)
        os.makedirs(os.path.join(self.data, "local"), exist_ok=True)
        cfg = {"machine": machine, "port": port, "human": {"id": "owner", "name": "Tester"}, "line_log_dir": "",
               "room_claude_enabled": False, "accounts_off": ["openai", "anthropic"],
               "agents": [{"id": "claude_t", "name": "Claude (T)", "machine": machine, "provider": "claude_cli"},
                          {"id": "local_t", "name": "Local (T)", "machine": machine, "provider": "ollama",
                           "endpoint": "http://127.0.0.1:%d" % DEAD, "model": "fake"}]}
        with open(os.path.join(self.data, "config.json"), "w") as f:
            json.dump(cfg, f)
        env = dict(ENV, THE_LINE_DATA=self.data, THE_LINE_KEYCHAIN_SERVICE=KEY_SERVICE)
        self.log = open(os.path.join(root, machine + ".log"), "a")
        self.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")], env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT, creationflags=HIDDEN)
        wait_for(lambda: self.req("GET", "/api/state")[0] == 200, 20)

    def token(self):
        with open(os.path.join(self.data, "local", "page_token")) as f:
            return f.read().strip()

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            c.request(method, path, body=json.dumps(body) if body is not None else None,
                      headers={"Content-Type": "application/json", "X-Line-Token": self.token()})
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


PROXY_ERRORS = []
ENDING = False
SWALLOW = {"on": False, "ids": [], "lose": False, "held": []}
# on: the phone's POST /v1/events gets the relay's OK and goes nowhere (what the phone sees while the computer is off:
#     the relay took it, nothing comes back).
# lose (1.5.1): the phone's POST /v1/events gets a 502 and is kept in "held"; release_held() sends it on to the relay
#     later. What the phone sees when the answer to a POST is lost or slow: "failed", although the line is on its way.


def release_held():
    """Sends the held POSTs on to the relay now, with the phone's own token (their answers go nowhere)."""
    n = 0
    while SWALLOW["held"]:
        path, h, body = SWALLOW["held"].pop(0)
        c = http.client.HTTPConnection("127.0.0.1", RELAY_PORT, timeout=30)
        try:
            c.request("POST", path, body=body, headers=dict(h, **{"Content-Length": str(len(body))}))
            r = c.getresponse()
            r.read()
            n += r.status == 200
        finally:
            c.close()
    return n
STATIC = {"/": "index.html", "/index.html": "index.html", "/style.css": "style.css", "/core.js": "core.js", "/app.js": "app.js"}
TYPES = {"html": "text/html; charset=utf-8", "css": "text/css; charset=utf-8", "js": "text/javascript; charset=utf-8"}


class Proxy(http.server.BaseHTTPRequestHandler):
    """phone/ at /, and /v1/* forwarded to the relay as is: the page and the relay share one origin."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def answer(self, code, body, ctype):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except OSError:   # the page went away (a poll aborted on reload or pause)
            self.close_connection = True

    def forward(self, method):
        path = self.path.split("#")[0]
        if path.startswith("/v1/"):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else None
            if method == "POST" and path.split("?")[0] == "/v1/events" and SWALLOW["on"]:
                try:
                    SWALLOW["ids"].append(json.loads(body)["id"])
                except Exception:
                    pass
                return self.answer(200, b'{"ok":true}', "application/json")
            h = {k: self.headers[k] for k in ("Authorization", "Content-Type") if self.headers.get(k)}
            if method == "POST" and path.split("?")[0] == "/v1/events" and SWALLOW["lose"]:
                SWALLOW["held"].append((path, h, body))
                return self.answer(502, b'{"error":"answer lost"}', "application/json")
            if body is not None:
                h["Content-Length"] = str(len(body))
            c = http.client.HTTPConnection("127.0.0.1", RELAY_PORT, timeout=60)
            try:
                c.request(method, path, body=body, headers=h)
                r = c.getresponse()
                data = r.read()
                return self.answer(r.status, data, r.getheader("Content-Type") or "application/json")
            except OSError as e:
                if not ENDING:   # at teardown the relay stops under a poll that is still open
                    PROXY_ERRORS.append("%s %s %s: %s" % (time.strftime("%H:%M:%S"), method, path.split("?")[0], e.__class__.__name__))
                return self.answer(502, b'{"error":"relay down"}', "application/json")
            finally:
                c.close()
        name = STATIC.get(path.split("?")[0]) if method == "GET" else None
        if not name:
            return self.answer(404, b"not found", "text/plain")
        with open(os.path.join(PHONE_DIR, name), "rb") as f:
            data = f.read()
        return self.answer(200, data, TYPES[name.rsplit(".", 1)[1]])

    def do_GET(self):
        self.forward("GET")

    def do_POST(self):
        self.forward("POST")

    def do_DELETE(self):
        self.forward("DELETE")


class ProxyServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


# ---------------------------------------------------------------- a second device in the phone room (injection)

class Injector:
    """Enrolled in the phone room with an invite from the relay's own CLI; seals "out" boxes with the phone key."""
    def __init__(self, relay, room, payload):
        inv = relay.cli("invite", "--room", room)["invite"]
        w = relay_sync.Wire("127.0.0.1", RELAY_PORT, bytes(16))
        try:
            ans = w.call("POST", "/v1/enroll", {"invite": inv, "device": "TESTDEV"})
        finally:
            w.close()
        self.token, self.dev = ans["token"], ans["device_id"]
        self.keys = P.derive(bytes.fromhex(P.parse_payload(payload)["key"]))

    def wire(self):
        return relay_sync.Wire("127.0.0.1", RELAY_PORT, bytes(16), self.token)

    def push(self, obj):
        eid = secrets.token_hex(16)
        w = self.wire()
        try:
            w.call("POST", "/v1/events", {"id": eid, "blob": P.seal(self.keys, "out", eid, self.dev, obj)})
        finally:
            w.close()

    def out_events(self):
        """Everything sealed for the phone in the room (the computer's and this injector's), opened."""
        w = self.wire()
        try:
            evs = w.call("GET", "/v1/events?after=0&wait=0").get("events") or []
        finally:
            w.close()
        out = []
        for it in evs:
            try:
                out.append(P.open_box(self.keys, "out", it))
            except Exception:
                pass
        return out

    def phone_says(self, phone_dev):
        """[(event id, opened object)] of what the phone posted (opened as "in", like the computer does)."""
        w = self.wire()
        try:
            evs = w.call("GET", "/v1/events?after=0&wait=0").get("events") or []
        finally:
            w.close()
        out = []
        for it in evs:
            if it.get("from") == phone_dev:
                try:
                    out.append((it["id"], P.open_box(self.keys, "in", it)))
                except Exception:
                    out.append((it["id"], None))
        return out


# ---------------------------------------------------------------- the page

IDB = """async () => {
  const db = await new Promise((res, rej) => { const r = indexedDB.open("the-line-phone", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("kv"); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
  const t = db.transaction("kv"), s = t.objectStore("kv");
  const req = (r) => new Promise((res) => { r.onsuccess = () => res(r.result); });
  const keys = await req(s.getAllKeys()), conf = await req(s.get("conf"));
  db.close();
  return { keys: keys.map(String), token: conf ? conf.token : null, encType: conf && conf.enc ? String(conf.enc.constructor.name) : null,
           extractable: conf && conf.enc ? conf.enc.extractable : null, rawKeyFields: conf ? Object.keys(conf).sort() : [] };
}"""

def idb_safe(d):
    """A store dump for a failure line: never the token itself."""
    return dict(d, token=bool(d.get("token")))


NO_SIDEWAYS = """() => { const d = document.documentElement;
  const over = [...document.querySelectorAll('body *')].filter(e => e.offsetParent && e.getBoundingClientRect().right > innerWidth + 1).map(e => e.id || e.className);
  return { sw: d.scrollWidth, cw: d.clientWidth, over: over.slice(0, 5) }; }"""


def main():
    root = tempfile.mkdtemp(prefix="phone_page_test_")
    os.makedirs(SHOTS, exist_ok=True)
    relay = A = httpd = None
    pw = browser = None
    try:
        relay = Relay(root)
        A = Server(root, "MACA", A_PORT)
        check("relay and server up", A.req("GET", "/api/state")[0] == 200)
        room2, inv2 = relay.new_room()
        st, ans = A.req("POST", "/api/phone/pair", {"invite": inv2, "host": "127.0.0.1", "port": RELAY_PORT, "pin": NO_PIN})
        payload = (ans or {}).get("payload") or ""
        check("the computer pairs and shows a payload", st == 200 and payload.startswith(P.PAYLOAD_PREFIX), (st, ans))
        pd = P.parse_payload(payload)

        httpd = ProxyServer(("127.0.0.1", PROXY_PORT), Proxy)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d/" % PROXY_PORT

        try:
            pw = sync_playwright().start()
            browser = pw.chromium.launch(channel="msedge", headless=True)
        except Exception as e:
            print("SKIP phone_page_test: headless Edge could not start (%s)" % str(e).splitlines()[0][:200])
            return "skip"

        phase = {"now": "start"}
        errors = []

        def watch(page, tag):
            page.on("console", lambda m: m.type in ("error", "warning") and errors.append((phase["now"], tag, m.type, m.text)))
            page.on("pageerror", lambda e: errors.append((phase["now"], tag, "pageerror", str(e))))
            page.add_init_script("document.addEventListener('securitypolicyviolation', e => "
                                 "(window.__csp = window.__csp || []).push(e.violatedDirective + ' ' + e.blockedURI));")

        def phone_ctx():
            return browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)

        ctx = phone_ctx()
        page = ctx.new_page()
        watch(page, "phone")

        def shot(name, full=False):
            page.screenshot(path=os.path.join(SHOTS, name + ".png"), full_page=full)

        def sideways(label):
            r = page.evaluate(NO_SIDEWAYS)
            check("no sideways scroll at 390 px: " + label, r["sw"] <= r["cw"] and not r["over"], r)

        def visible(sel, t=15000):
            try:
                page.wait_for_selector(sel, state="visible", timeout=t)
                return True
            except Exception:
                return False

        def text_of(sel):
            return page.eval_on_selector_all(sel, "els => els.map(e => e.textContent)")

        # ---- 1. pair
        page.goto(base)
        check("the page opens on Pair", visible("#pair"))
        csp = page.get_attribute('meta[http-equiv="Content-Security-Policy"]', "content")
        check("strict CSP in a meta tag", csp == "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
              "img-src 'self' data:; base-uri 'none'; form-action 'none'", csp)
        shot("01_pair")
        sideways("Pair")
        page.fill("#code", "hello, not a code")
        page.click("#pairbtn")
        check("junk: plain 'not a pairing code' error", visible("#pairerr") and "not a pairing code" in page.text_content("#pairerr"),
              page.text_content("#pairerr"))
        shot("02_pair_error")
        page.fill("#code", "Here it is:\n theline://pair/" + payload[:40] + "\n" + payload[40:])
        page.click("#pairbtn")
        check("paste the payload (theline://pair/ form, broken across lines) -> paired", visible("#sessions"))
        idb = page.evaluate(IDB)
        html = page.content()
        vals = "".join(page.eval_on_selector_all("textarea,input", "els => els.map(e => e.value)"))
        ls = page.evaluate("() => JSON.stringify(Object.assign({}, localStorage)) + JSON.stringify(Object.assign({}, sessionStorage))")
        secrets_ = [pd["key"], pd["invite"], payload[len(P.PAYLOAD_PREFIX):][:40], idb["token"] or "no-token"]
        check("the input is empty", page.input_value("#code") == "")
        check("nothing secret in the DOM, the fields, localStorage/sessionStorage or the URL",
              idb["token"] and not any(s in html or s in vals or s in ls or s in page.url for s in secrets_) and ls == "{}{}", (ls, page.url))
        check("the store holds a non-extractable CryptoKey, the token, and no raw key or invite",
              idb["encType"] == "CryptoKey" and idb["extractable"] is False and "key" not in idb["rawKeyFields"]
              and "invite" not in idb["rawKeyFields"], idb_safe(idb))
        check("empty sessions: says to tick sessions on the computer", visible("#sempty") and "05 Sync" in page.text_content("#sempty"))
        check("status line: connected", wait_for(lambda: page.text_content("#tstat") == "connected"), page.text_content("#tstat"))
        shot("03_sessions_empty")
        phone_dev = [d["id"] for d in relay.devices() if d["room"] == room2 and d["name"] == "PHONE"][0]

        # ---- 2. tick a session on the computer
        s1 = A.post("/api/sessions", {"name": "Phone session", "members": ["claude_t", "local_t"]})["session"]["id"]
        s2 = A.post("/api/sessions", {"name": "Private session", "members": ["claude_t"]})["session"]["id"]
        A.post("/api/send", {"text": "S1 first line", "session": s1})
        A.post("/api/send", {"text": "PRIVATE-S2", "session": s2})
        r = A.post("/api/phone/sessions", {"sessions": [s1]})
        check("tick one session on the computer", r.get("ok"), r)
        check("it appears on the phone", visible('.srow[data-sid="%s"]' % s1) and "Phone session" in page.text_content('.srow[data-sid="%s"]' % s1))
        check("with its last line as the preview and an unread dot",
              wait_for(lambda: "S1 first line" in page.text_content('.srow[data-sid="%s"] .pv' % s1)
                       and page.query_selector('.srow[data-sid="%s"] .udot' % s1) is not None))
        check("an unticked session never shows", "Private" not in page.text_content("#slist") and "PRIVATE-S2" not in page.content())
        shot("04_sessions")
        sideways("Sessions")
        page.click('.srow[data-sid="%s"]' % s1)
        check("open the chat", visible("#chat") and page.text_content("#tname") == "Phone session")
        tricky = "two  spaces\n\tand a tab\n<b>bold</b><img src=x onerror=alert(1)> " + "long" * 120
        A.post("/api/send", {"text": tricky, "session": s1})
        check("a line typed on the computer shows on the phone", wait_for(lambda: tricky in text_of("#lines .body")), text_of("#lines .body")[-2:])
        check("... whitespace and newlines kept, nothing rendered as HTML",
              page.query_selector("#lines img") is None and page.query_selector("#lines b") is None
              and page.evaluate("() => getComputedStyle(document.querySelector('#lines .body')).whiteSpace") == "pre-wrap")
        check("... with the author and the time", "Tester" in text_of("#lines .meta .name") and all(re.match(r"^\d", t) for t in text_of("#lines .meta .time")),
              text_of("#lines .meta .time"))
        sideways("Chat with a long line")

        # ---- 3. a line from the phone
        page.fill("#msg", "from the phone 1")
        page.click("#sendbtn")
        check("the sent line shows as pending at once", visible("#lines .msg.pend", 3000)
              and "from the phone 1" in text_of("#lines .msg.pend .body"))
        check("the composer is empty after Send", page.input_value("#msg") == "")
        check("it lands on the computer in the session, via phone",
              wait_for(lambda: any(m.get("text") == "from the phone 1" and m.get("via") == "phone" for m in A.msgs(s1))))
        check("the pending mark clears on the phone and the line shows 'via phone'",
              wait_for(lambda: page.query_selector("#lines .msg.pend") is None
                       and any("from the phone 1" == m["body"] and "via phone" in m["meta"] for m in page.eval_on_selector_all(
                           "#lines .msg", "els => els.map(e => ({body: e.querySelector('.body').textContent, meta: e.querySelector('.meta').textContent}))"))))
        shot("05_chat")

        # ---- 4. injected states: answering + Stop, Ask chips (INJECTION)
        inj = Injector(relay, room2, payload)
        ids1 = [i for i, o in inj.phone_says(phone_dev) if o and o.get("text") == "from the phone 1"]
        check("[real] the computer acked the phone's line (ok true, re = the phone's event id), and its line carries that re",
              len(ids1) == 1 and wait_for(lambda: any(e.get("kind") == "ack" and e.get("re") == ids1[0] and e.get("ok") is True
                                                      and "why" not in e for e in inj.out_events())
                                          and any(e.get("kind") == "line" and e.get("re") == ids1[0] and e.get("human") is True
                                                  and e.get("via") == "phone" for e in inj.out_events())),
              (ids1, [e for e in inj.out_events() if e.get("kind") in ("ack", "line")][-4:]))
        sess_s1 = {"sid": s1, "name": "Phone session", "archived": False,
                   "ask": [{"id": "local_t", "name": "Local (T)", "local": True}], "answering": ["Claude (T)"]}
        inj.push({"v": 1, "kind": "state", "sessions": [sess_s1], "ask_claude": False, "ts": time.time()})
        check("[injected] answering: Stop shows, the Ask chips show the session's ask members",
              visible("#stopbtn") and visible("#askrow") and text_of("#chips .chip") == ["Local (T)"], text_of("#chips .chip"))
        check("[injected] the top line says who is answering", "1 answering" in page.text_content("#tstat"), page.text_content("#tstat"))
        shot("06_chat_ask_stop")
        acc0 = A.phone().get("accepted", 0)
        page.click("#stopbtn")
        check("Stop -> the computer's accepted count goes up", wait_for(lambda: A.phone().get("accepted", 0) == acc0 + 1), A.phone())

        # ---- 4b. 1.5.1: one line, two tries. The first try's answer is lost (the phone says failed), Retry is a second
        #          event; then the first try arrives after all. The computer must post the line once.
        def once_says():
            return [(i, o) for i, o in inj.phone_says(phone_dev) if o and o.get("text") == "only once please"]

        def once_room():
            return [m for m in A.msgs(s1) if m.get("text") == "only once please"]
        phase["now"] = "lost"
        SWALLOW["lose"] = True
        page.fill("#msg", "only once please")
        page.click("#sendbtn")
        check("a say whose answer from the relay is lost shows failed, with Retry",
              wait_for(lambda: page.is_visible("#lines .pacts .retry") and "The relay could not be reached." in page.text_content("#lines")),
              page.text_content("#lines")[-200:])
        SWALLOW["lose"] = False
        phase["now"] = "main"
        page.click("#lines .pacts .retry")
        check("Retry: the second try reaches the computer and the line lands", wait_for(lambda: len(once_room()) == 1), once_room())
        check("the first try arrives after all (it was only slow)", release_held() == 1 and wait_for(lambda: len(once_says()) == 2), once_says())
        tries = once_says()
        check("both tries are one line: the same pid (16 hex), two event ids; each exactly v, kind, sid, text, ts, pid",
              len(tries) == 2 and tries[0][0] != tries[1][0] and tries[0][1].get("pid") == tries[1][1].get("pid")
              and re.match(r"^[0-9a-f]{16}$", str(tries[0][1].get("pid"))) is not None
              and all(set(o) == {"v", "kind", "sid", "text", "ts", "pid"} for _, o in tries), tries)
        check("[real] the computer answers both tries ok",
              wait_for(lambda: all(any(e.get("kind") == "ack" and e.get("re") == i and e.get("ok") is True and "why" not in e
                                       for e in inj.out_events()) for i, _ in tries)),
              [e for e in inj.out_events() if e.get("kind") == "ack"][-3:])
        time.sleep(1.5)
        check("[real] ... and the line is in the session once", len(once_room()) == 1, once_room())
        check("the phone shows it once: not pending, not failed, no buttons",
              wait_for(lambda: page.query_selector("#lines .msg[data-pid]") is None and page.query_selector("#lines .pacts") is None
                       and text_of("#lines .body").count("only once please") == 1), text_of("#lines .body")[-3:])

        # ---- 5. a session the computer does not have (INJECTION): late, retry, the real refusal, sent, re, archived
        ghost = {"sid": GHOST, "name": "Ghost session", "archived": False, "ask": [], "answering": []}

        def ghost_state(archived=False):   # pushed again before each step: the computer's own state may come in between
            inj.push({"v": 1, "kind": "state", "sessions": [dict(sess_s1, answering=[]), dict(ghost, archived=archived)],
                      "ask_claude": False, "ts": time.time()})
            if not archived:
                wait_for(lambda: page.is_visible("#composer") or page.is_visible("#slist"), 5)

        def ghost_says(text):
            return [(i, o) for i, o in inj.phone_says(phone_dev) if o and o.get("text") == text]
        ghost_state()
        page.click("#back")
        check("[injected] a second session shows in the list", visible('.srow[data-sid="%s"]' % GHOST))
        page.click('.srow[data-sid="%s"]' % GHOST)
        check("[injected] no Ask row when the session's ask list is empty", visible("#composer") and not page.is_visible("#askrow"))
        check("[injected] no Stop while nobody answers", not page.is_visible("#stopbtn"))
        SWALLOW["on"] = True   # the computer is "off": the relay says OK, no ack and no line come back
        page.fill("#msg", "ghost line 1")
        page.click("#sendbtn")
        check("a say the computer never answers stays pending", visible("#lines .msg.pend"))
        check("after 30 s: 'Not delivered yet. The computer may be off.' with Retry and Discard",
              wait_for(lambda: "Not delivered yet. The computer may be off." in page.text_content("#lines")
                       and page.is_visible("#lines .pacts .retry") and page.is_visible("#lines .pacts .discard"), 45))
        shot("07_pending_late")
        held = list(SWALLOW["ids"])
        SWALLOW["on"] = False   # the computer is "back"
        ghost_state()
        page.click("#lines .pacts .retry")
        check("Retry posted a new event (a new event id), and this one reached the relay",
              wait_for(lambda: len(ghost_says("ghost line 1")) == 1) and len(held) == 1 and ghost_says("ghost line 1")[0][0] != held[0],
              (held, ghost_says("ghost line 1")))
        says = ghost_says("ghost line 1")
        check("the phone's say has exactly v, kind, sid, text, ts, pid", bool(says) and all(set(o) == {"v", "kind", "sid", "text", "ts", "pid"} for _, o in says), says)
        rid1 = says[-1][0] if says else ""
        check("[real] the computer refuses it and tells the phone: an ack, ok false, the short word sid, nothing else",
              wait_for(lambda: any(e.get("kind") == "ack" and e.get("re") == rid1 and e.get("ok") is False and e.get("why") == "sid"
                                   and set(e) == {"v", "kind", "re", "ok", "why", "ts"} for e in inj.out_events())),
              [e for e in inj.out_events() if e.get("kind") == "ack"][-3:])
        check("[real] the line shows refused in the page's own words, with Discard and no Retry",
              wait_for(lambda: "Refused. That session is not shared with the phone (any more)." in page.text_content("#lines")
                       and page.is_visible("#lines .pacts .discard") and not page.is_visible("#lines .pacts .retry")),
              page.text_content("#lines")[-300:])
        shot("08_refused")
        page.click("#lines .pacts .discard")
        check("Discard removes it", wait_for(lambda: page.query_selector("#lines .msg.fail") is None and "ghost line 1" not in page.text_content("#lines")))
        ghost_state()
        del SWALLOW["ids"][:]
        SWALLOW["on"] = True   # held back, so the answers to it below are the injected ones only
        page.fill("#msg", "ghost line 2")
        page.click("#sendbtn")
        wait_for(lambda: len(SWALLOW["ids"]) == 1)
        SWALLOW["on"] = False
        rid = (SWALLOW["ids"] or [""])[0]
        inj.push({"v": 1, "kind": "ack", "re": rid, "ok": False, "why": "<b>WIRE-WORDS-7Q</b>"})
        check("[injected] a refusal with words the page does not know: the words from the wire are never shown",
              wait_for(lambda: "Refused. The computer refused it and gave no reason this page knows." in page.text_content("#lines"))
              and "WIRE-WORDS" not in page.text_content("body") and page.query_selector("#lines b") is None, page.text_content("#lines")[-300:])
        page.click("#lines .pacts .discard")
        wait_for(lambda: "ghost line 2" not in page.text_content("#lines"))
        ghost_state()
        del SWALLOW["ids"][:]
        SWALLOW["on"] = True
        page.fill("#msg", "ghost line 3")
        page.click("#sendbtn")
        wait_for(lambda: len(SWALLOW["ids"]) == 1)
        SWALLOW["on"] = False
        rid = (SWALLOW["ids"] or [""])[0]
        inj.push({"v": 1, "kind": "ack", "re": rid, "ok": True, "ts": time.time()})
        check("[injected] ack ok:true: the line shows 'sent': not pending, no error, no buttons",
              wait_for(lambda: page.query_selector("#lines .msg.pend") is None and text_of("#lines .msg[data-pid] .state") == ["sent"]
                       and page.query_selector("#lines .pacts") is None and page.query_selector("#lines .msg.fail") is None),
              text_of("#lines .msg[data-pid] .state"))
        shot("08b_sent")
        inj.push({"v": 1, "kind": "line", "sid": GHOST, "id": "ghostline3", "author": "Tester", "ts": "2026-12-05T10:00:00.000Z",
                  "text": "ghost line 3 (as stored)", "human": True, "via": "phone", "re": rid})
        check("[injected] a line carrying re clears the sent line it names (even with other text)",
              wait_for(lambda: page.query_selector("#lines .msg[data-pid]") is None and "ghost line 3 (as stored)" in page.text_content("#lines")))
        inj.push({"v": 1, "kind": "line", "sid": GHOST, "id": "ghostai1", "author": "Local (T)", "ts": "not a time",
                  "text": "an AI line", "model": "fake-model 1"})
        check("[injected] the model stamp shows; a time that does not parse shows as is",
              wait_for(lambda: "fake-model 1" in text_of("#lines .meta .model") and "not a time" in text_of("#lines .meta .time")))
        ghost_state(archived=True)
        check("[injected] archived: read-only, no composer", wait_for(lambda: page.is_visible("#ronly") and "Archived" in page.text_content("#ronly")
                                                                      and not page.is_visible("#composer")))
        shot("09_archived")
        sideways("Archived chat")

        # ---- the Ask chips, last of the injected states (the local model's run changes the computer's state after it)
        page.click("#back")
        page.click('.srow[data-sid="%s"]' % s1)
        check("[injected] back in the first session: the Ask chips are there", visible("#askrow"))
        page.click('#chips .chip[data-id="local_t"]')
        check("a chip toggles (aria-pressed)", page.get_attribute('#chips .chip[data-id="local_t"]', "aria-pressed") == "true")
        page.fill("#msg", "asking the local one")
        page.click("#sendbtn")
        check("a line sent with a chip asks that member on the computer",
              wait_for(lambda: any(m.get("text") == "asking the local one" and m.get("to") == ["local_t"] for m in A.msgs(s1))),
              [m for m in A.msgs(s1) if m.get("text") == "asking the local one"])
        check("... and it comes back to the phone (pending cleared) before the untick",
              wait_for(lambda: page.query_selector("#lines .msg.pend") is None and "asking the local one" in text_of("#lines .msg[data-id] .body")))

        # ---- 5b. 1.5.1: the visible height changes (the keyboard): a reader of older lines is not pulled to the end
        for i in range(30):
            A.post("/api/send", {"text": "filler %02d" % i, "session": s1})
        check("30 more lines reach the phone", wait_for(lambda: "filler 29" in page.text_content("#lines"), 30))
        GEO = ("() => { const b = document.getElementById('lines'); return {top: Math.round(b.scrollTop), "
               "gap: Math.round(b.scrollHeight - b.scrollTop - b.clientHeight), h: b.clientHeight, sh: b.scrollHeight, "
               "vvh: document.documentElement.style.getPropertyValue('--vvh').trim(), sy: Math.round(window.scrollY)}; }")
        page.evaluate("() => { const b = document.getElementById('lines'); b.scrollTop = b.scrollHeight; }")
        g0 = page.evaluate(GEO)
        check("the list is longer than the screen and sits at its end", g0["sh"] > g0["h"] + 200 and g0["gap"] < 4 and g0["vvh"] == "844px", g0)
        page.set_viewport_size({"width": 390, "height": 500})   # the keyboard opens: less is visible
        g1 = wait_for(lambda: page.evaluate(GEO)["vvh"] == "500px") and page.evaluate(GEO) or page.evaluate(GEO)
        check("the page takes the visible height, and a reader at the end stays at the end",
              g1["vvh"] == "500px" and g1["h"] < g0["h"] and g1["gap"] < 4 and g1["sy"] == 0, g1)
        page.evaluate("() => { document.getElementById('lines').scrollTop = 0; }")
        page.set_viewport_size({"width": 390, "height": 844})   # the keyboard closes
        g2 = wait_for(lambda: page.evaluate(GEO)["vvh"] == "844px") and page.evaluate(GEO) or page.evaluate(GEO)
        check("a reader of older lines is not pulled down when the visible height changes", g2["vvh"] == "844px" and g2["top"] == 0, g2)
        page.evaluate("() => window.visualViewport.dispatchEvent(new Event('scroll'))")
        time.sleep(0.2)
        g3 = page.evaluate(GEO)
        check("... nor by a scroll of the visual viewport", g3["top"] == 0, g3)
        page.evaluate("() => { const b = document.getElementById('lines'); b.scrollTop = b.scrollHeight - b.clientHeight - 20; }")
        g4 = page.evaluate(GEO)
        page.evaluate("() => window.visualViewport.dispatchEvent(new Event('scroll'))")
        time.sleep(0.2)
        g5 = page.evaluate(GEO)
        check("... not even from 20 px above the end (only a change of the visible height moves the list)",
              g4["gap"] == 20 and g5["top"] == g4["top"], (g4, g5))
        page.evaluate("() => { const b = document.getElementById('lines'); b.scrollTop = b.scrollHeight; }")

        # ---- 6. untick on the computer
        n_lines = len(page.query_selector_all("#lines .msg"))
        A.post("/api/phone/sessions", {"sessions": []})
        check("untick -> read-only 'not shared any more', old lines kept",
              wait_for(lambda: page.is_visible("#ronly") and "Not shared any more" in page.text_content("#ronly")
                       and not page.is_visible("#composer")) and len(page.query_selector_all("#lines .msg")) >= n_lines)
        shot("10_not_shared")
        page.click("#back")
        check("... and marked in the list", "not shared any more" in page.text_content('.srow[data-sid="%s"]' % s1))

        # ---- 7. settings sheet
        page.click("#gear")
        check("settings: relay address, paired time, counts",
              visible("#sheet") and page.text_content("#f-relay") == pd["relay"] and page.text_content("#f-paired")
              and int(page.text_content("#f-recv")) > 0 and page.text_content("#f-bad") == "0",
              (page.text_content("#f-relay"), page.text_content("#f-recv"), page.text_content("#f-bad")))
        check("settings shows no token or key", idb["token"] not in page.text_content("#sheet") and pd["key"] not in page.content())
        shot("11_settings")
        page.click("#forget")
        check("Forget asks first, in the page", visible("#confirm"))
        shot("12_confirm")
        page.click("#confno")
        check("Keep closes the question and keeps the pairing", not page.is_visible("#confirm") and page.evaluate(IDB)["token"])
        page.keyboard.press("Escape")
        check("Escape closes the sheet", wait_for(lambda: not page.is_visible("#sheet")))

        # ---- 8. reload
        def line_ids():
            return page.eval_on_selector_all("#lines .msg[data-id]", "els => els.map(e => e.dataset.id)")
        page.click('.srow[data-sid="%s"]' % s1)
        before = line_ids()
        page.reload()
        check("reload: still paired", visible("#sessions"))
        check("reload: connected within 5 s (the first poll does not wait)", wait_for(lambda: page.text_content("#tstat") == "connected", 5),
              page.text_content("#tstat"))
        page.click('.srow[data-sid="%s"]' % s1)
        visible("#lines .msg")
        time.sleep(2)
        after = line_ids()
        check("reload: the same lines, no duplicates", after == before and len(after) == len(set(after)) and len(after) >= 4, (before, after))
        page.set_viewport_size({"width": 1280, "height": 900})
        time.sleep(0.3)
        shot("15_chat_1280")
        page.set_viewport_size({"width": 390, "height": 844})

        # ---- 9. remove on the computer
        r = A.post("/api/phone/remove", {})
        check("remove on the computer", r.get("ok"), r)
        check("the phone shows Removed", visible("#removed", 20000) and "removed this phone" in page.text_content("#remtext"))
        check("... and its store is empty", wait_for(lambda: page.evaluate(IDB)["keys"] == []), idb_safe(page.evaluate(IDB)))
        shot("13_removed")
        sideways("Removed")

        # ---- 10. the same payload again on a second page: used
        phase["now"] = "reuse"
        ctx2 = phone_ctx()
        p2 = ctx2.new_page()
        watch(p2, "second")
        p2.goto(base)
        p2.wait_for_selector("#pair", state="visible")
        p2.fill("#code", payload)
        p2.click("#pairbtn")
        try:
            p2.wait_for_selector("#pairerr", state="visible", timeout=15000)
            msg = p2.text_content("#pairerr")
        except Exception:
            msg = ""
        check("a used payload gets the plain 'used or run out' error", "already used or has run out" in msg, msg)
        check("... and the field is empty again", p2.input_value("#code") == "")
        csp2 = p2.evaluate("() => window.__csp || []")
        ctx2.close()
        phase["now"] = "main"

        # ---- 11. pair through location.hash, then a revoke at the relay
        room3, inv3 = relay.new_room()
        st, ans = A.req("POST", "/api/phone/pair", {"invite": inv3, "host": "127.0.0.1", "port": RELAY_PORT, "pin": NO_PIN})
        payload3 = (ans or {}).get("payload") or ""
        page.goto("about:blank")
        page.goto(base + "#theline://pair/" + payload3)
        check("a pairing text in location.hash pairs, and the hash is cleared at once",
              visible("#sessions") and "#" not in page.url and payload3[12:40] not in page.url, page.url)
        phone_dev3 = [d["id"] for d in relay.devices() if d["room"] == room3 and d["name"] == "PHONE"][0]
        phase["now"] = "revoke"
        rv = relay.run("revoke", "--device", phone_dev3)
        inj3 = Injector(relay, room3, payload3)
        inj3.push({"v": 1, "kind": "state", "sessions": [], "ask_claude": False, "ts": time.time()})   # wakes the waiting poll
        check("a revoke at the relay (401) -> 'no longer allowed on the relay', store empty",
              rv.returncode == 0 and visible("#removed", 45000) and "no longer allowed on the relay" in page.text_content("#remtext")
              and wait_for(lambda: page.evaluate(IDB)["keys"] == []), (rv.returncode, page.text_content("#remtext")))
        shot("14_revoked")
        phase["now"] = "main"

        # ---- 12. Forget this computer
        st, ans = A.req("POST", "/api/phone/pair", {})
        payload4 = (ans or {}).get("payload") or ""
        page.click("#repair")
        page.fill("#code", payload4)
        page.click("#pairbtn")
        check("Pair again from Removed", visible("#sessions"))
        page.click("#gear")
        page.click("#forget")
        page.click("#confyes")
        check("Forget: back to Pair, store empty", visible("#pair") and wait_for(lambda: page.evaluate(IDB)["keys"] == []), idb_safe(page.evaluate(IDB)))

        # ---- errors and CSP
        csp1 = page.evaluate("() => window.__csp || []")
        check("CSP: no violations", csp1 == [] and csp2 == [], (csp1, csp2))
        expected = [e for e in errors if (e[0] in ("reuse", "revoke") and "status of 401" in e[3]) or (e[0] == "lost" and "status of 502" in e[3])]
        unexpected = [e for e in errors if e not in expected]
        check("0 unexpected console or page errors (only the relay's 401s for the used code and the revoke, and the 502 "
              "this test answers for the lost answer)", not unexpected, unexpected)
        ctx.close()
    finally:
        global ENDING
        ENDING = True
        try:
            if browser:
                browser.close()
            if pw:
                pw.stop()
        except Exception:
            pass
        if httpd:
            httpd.shutdown()
            httpd.server_close()
        if A:
            A.stop()
        if relay:
            relay.stop()
        logs = ""
        for n in ("MACA", "relay"):
            pth = os.path.join(root, n + ".log")
            if os.path.exists(pth):
                logs += open(pth, encoding="utf-8", errors="replace").read()
        if PROXY_ERRORS:
            print("proxy: relay calls that failed: %s" % PROXY_ERRORS[:10])
            print(open(os.path.join(root, "relay.log"), encoding="utf-8", errors="replace").read()[-600:])
        if "Traceback" in logs:
            print(logs[-3000:])
            failed.append("a traceback in a log")
        shutil.rmtree(root, ignore_errors=True)
    return None


if main() == "skip":
    sys.exit(0)
print("\nscreenshots: " + SHOTS)
print("%d of %d passed" % (len(passed), len(passed) + len(failed)))
sys.exit(1 if failed else 0)
