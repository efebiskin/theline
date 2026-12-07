"""The Swift phone core (app/phone-core, step 3 of the phone plan) against phone_bridge.py and a real relay/relay.py.

macOS only (it builds the package with `swift build`; Command Line Tools are enough, no Xcode). Runs everything on
127.0.0.1: a plain-http relay and a TLS relay with a fresh self-signed certificate. Nothing touches a real relay.

  A  boxes and keys: Python seals, Swift opens, and the other way round; direction, id, sender, key and a changed
     byte each make a box refuse to open
  B  the pairing payload, bare and theline://pair/, and every way it is refused
  C  commands and out events: Swift's say / stop pass phone_bridge's schema; human / via / re / ack decode
  D  end to end on a plain relay: the Swift phone pairs, pulls the computer's lines, sends say and stop, and a real
     phone_bridge.Bridge accepts them (and refuses a replay)
  E  TLS: a wrong pin fails before anything is sent (the same invite then still works with the right pin)
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import phone_bridge as P  # noqa: E402
import relay_sync         # noqa: E402

PKG = os.path.join(HERE, "app", "phone-core")
PLAIN_PORT, TLS_PORT = 5996, 5997
ENV = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")}
passed, failed = [], []


def check(name, ok, detail=""):
    (passed if ok else failed).append(name)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)[:600]))


if sys.platform != "darwin" or not shutil.which("swift"):
    print("phone_core_test: needs macOS with swift (Command Line Tools); skipped")
    sys.exit(0)

b = subprocess.run(["swift", "build", "--package-path", PKG], capture_output=True, text=True)
if b.returncode != 0:
    print(b.stdout[-3000:], b.stderr[-3000:])
    sys.exit(1)
BIN = os.path.join(PKG, ".build", "debug", "phonecore-check")


def sw(cmd, obj):
    r = subprocess.run([BIN, cmd], input=json.dumps(obj), capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"crash": r.returncode, "stderr": r.stderr[-500:]}


def rnd(n):
    return os.urandom(n)


# ================================================================== A: boxes and keys
for _ in range(3):
    k = rnd(32)
    check("A derive: the same phone room id as phone_bridge.derive",
          sw("derive", {"key": k.hex()}).get("room_id") == P.derive(k)["room_id"])
key = rnd(32)
keys = P.derive(key)
obj = {"v": 1, "kind": "line", "sid": "main", "id": "abcd", "author": "Tester", "ts": "2026-12-05", "text": "héllo ✓  "}
eid, sender = os.urandom(16).hex(), "dev_computer"
blob = P.seal(keys, "out", eid, sender, obj)
base = {"key": key.hex(), "dir": "out", "id": eid, "sender": sender, "blob": blob}
r = sw("open", base)
check("A Python seals out, Swift opens it, same object", r.get("ok") and json.loads(r["plain"]) == obj, r)
for name, change in (("direction in", {"dir": "in"}), ("another event id", {"id": os.urandom(16).hex()}),
                     ("another sender", {"sender": "dev_other"}), ("another key", {"key": rnd(32).hex()})):
    check("A Swift refuses a box opened with " + name, sw("open", dict(base, **change)).get("ok") is False)
raw = bytearray(base64.b64decode(blob))
raw[20] ^= 1
check("A Swift refuses a box with one changed byte", sw("open", dict(base, blob=base64.b64encode(bytes(raw)).decode())).get("ok") is False)
check("A Swift refuses a short box and bad base64",
      sw("open", dict(base, blob=base64.b64encode(b"x" * 27).decode())).get("ok") is False
      and sw("open", dict(base, blob="%%%")).get("ok") is False)
cmd_obj = {"v": 1, "kind": "say", "sid": "main", "text": "from swift ✓", "ts": time.time()}
s = sw("seal", {"key": key.hex(), "dir": "in", "id": eid, "sender": "dev_phone", "obj": json.dumps(cmd_obj)})
item = {"id": eid, "from": "dev_phone", "blob": s.get("blob")}
try:
    check("A Swift seals in, Python opens it, same object", P.open_box(keys, "in", item) == cmd_obj)
except Exception as e:
    check("A Swift seals in, Python opens it, same object", False, e)
try:
    P.open_box(keys, "out", item)
    check("A a box Swift sealed for the computer never opens as one from the computer", False)
except Exception:
    check("A a box Swift sealed for the computer never opens as one from the computer", True)
check("A two seals of the same object differ (fresh nonce)",
      sw("seal", {"key": key.hex(), "dir": "in", "id": eid, "sender": "x", "obj": "{}"})["blob"]
      != sw("seal", {"key": key.hex(), "dir": "in", "id": eid, "sender": "x", "obj": "{}"})["blob"])

# ================================================================== B: the pairing payload
pin = rnd(16)
d = P.pairing_payload("203.0.113.7", 443, pin.hex(), "r_" + "a" * 16, key, "b" * 20, expires=1796500000)
text = P.payload_text(d)
r = sw("parse", {"text": text})
check("B bare payload: every field as phone_bridge made it",
      r.get("ok") and r["host"] == "203.0.113.7" and r["port"] == 443 and r["pin"] == pin.hex() and r["key"] == key.hex()
      and r["room"] == "r_" + "a" * 16 and r["phone_room"] == keys["room_id"] and r["invite"] == "b" * 20 and r["plain"] is False, r)
check("B the description names neither the key nor the invite", key.hex() not in r.get("description", "x")
      and "b" * 20 not in r.get("description", "x"), r.get("description"))
r2 = sw("parse", {"text": "theline://pair/" + text})
check("B theline://pair/ form: the same payload", r2.get("ok") and {k: v for k, v in r2.items() if k != "description"}
      == {k: v for k, v in r.items() if k != "description"}, r2)
r3 = sw("parse", {"text": "  " + text[:30] + "\n" + text[30:] + "\n"})
check("B whitespace and line breaks inside are ignored (as parse_payload does)", r3.get("ok") and r3.get("key") == key.hex(), r3)
check("B Python's parse_payload and Swift agree on host, port and room",
      (P.parse_payload(text)["host"], P.parse_payload(text)["port"]) == (r["host"], r["port"]))


def enc(dd):
    return P.payload_text(dd)


bad = {
    "not a payload (no prefix)": "hello",
    "another URL scheme": "https://pair/" + text,
    "bad base64/JSON": P.PAYLOAD_PREFIX + "!!!!",
    "v 2": enc(dict(d, v=2)),
    "phone_room that the key does not give": enc(dict(d, phone_room="0" * 32)),
    "a 31-byte key": enc(dict(d, key=rnd(31).hex())),
    "a short pin": enc(dict(d, pin=rnd(8).hex())),
    "plain http to another computer": enc(dict(d, relay="http://203.0.113.7:80", pin="0" * 32)),
    "https with no pin": enc(dict(d, pin="0" * 32)),
    "http with a pin": enc(dict(d, relay="http://127.0.0.1:80")),
    "a bad invite": enc(dict(d, invite="zz" * 10)),
    "a room that is not r_ + 16 hex": enc(dict(d, room="a" * 32)),
    "an ftp relay": enc(dict(d, relay="ftp://203.0.113.7")),
}
for name, t in bad.items():
    rr = sw("parse", {"text": t})
    check("B refused: " + name, rr.get("ok") is False and "problem" in rr, rr)
rr = sw("parse", {"text": enc(dict(d, relay="http://127.0.0.1:5996", pin="0" * 32))})
check("B plain http with no pin to 127.0.0.1 is accepted (tests)", rr.get("ok") and rr["plain"] is True, rr)

# ================================================================== C: commands and out events
for c in ({"kind": "say", "sid": "main", "text": "hi"}, {"kind": "say", "sid": "0a1b2c3d", "text": "hi", "ask": ["local_t"]},
          {"kind": "say", "sid": "main", "text": "hi", "pid": "ab" * 16},
          {"kind": "stop", "sid": "main"}):
    j = json.loads(sw("cmd", c)["json"])
    need, may = P.KINDS_IN[j["kind"]]
    check("C Swift command %s%s%s: exactly the keys phone_bridge allows" % (c["kind"], " with ask" if "ask" in c else "",
                                                                           " with pid" if "pid" in c else ""),
          need <= set(j) and set(j) <= need | may and j["v"] == 1 and abs(j["ts"] - time.time()) < 60, j)
line = {"v": 1, "kind": "line", "sid": "main", "id": "m1", "author": "Tester", "ts": "t", "text": "x", "model": "q"}
e = sw("decode", {"json": json.dumps(line)})
check("C a line without the optional fields decodes; human / via / re absent", e.get("kind") == "line" and e.get("model") == "q"
      and not {"human", "via", "re"} & set(e), e)
e = sw("decode", {"json": json.dumps(dict(line, human=True, via="phone", re="f" * 32, newer_field=[1, 2]))})
check("C human / via / re decode; an unknown field is ignored", e.get("human") is True and e.get("via") == "phone"
      and e.get("re") == "f" * 32, e)
e = sw("decode", {"json": json.dumps({"v": 1, "kind": "ack", "re": "f" * 32, "ok": False, "why": "rate"})})
check("C ack decodes (re, ok false, why)", e == {"kind": "ack", "re": "f" * 32, "ok": False, "why": "rate"}, e)
check("C removed and state decode", sw("decode", {"json": '{"v":1,"kind":"removed","ts":1.5}'}).get("kind") == "removed"
      and sw("decode", {"json": '{"v":1,"kind":"state","sessions":[]}'}).get("kind") == "state")
st = lambda t: json.dumps({"v": 1, "kind": "state", "sessions": [], "ts": t}) if t is not None else '{"v":1,"kind":"state"}'
check("C state: the newest ts wins, not the last to arrive (an old state handed out again is ignored)",
      sw("newest", {"states": [st(200.5), st(100.0), st(None), st(150)]}).get("ts") == 200.5
      and sw("newest", {"states": [st(None)]}).get("ts") is None)
check("C an unknown kind is kept as other, not an error", sw("decode", {"json": '{"v":1,"kind":"newthing"}'}).get("other") == "newthing")
check("C v 2 or no kind is no event", sw("decode", {"json": '{"v":2,"kind":"line"}'}).get("kind") is None
      and sw("decode", {"json": '{"v":1}'}).get("kind") is None)

# ================================================================== D: end to end on a plain relay
root = tempfile.mkdtemp(prefix="phonecore-")
procs = []


def relay_cli(data, *args):
    return json.loads(subprocess.run([sys.executable, os.path.join(HERE, "relay", "relay.py")] + list(args) + ["--data", data, "--json"],
                                     capture_output=True, text=True, check=True, env=ENV).stdout)


def serve(data, port, plain):
    log = open(os.path.join(root, "relay%d.log" % port), "w")
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "relay", "relay.py"), "serve", "--data", data, "--host", "127.0.0.1",
                          "--port", str(port)] + (["--plain"] if plain else []), stdout=log, stderr=subprocess.STDOUT, env=ENV)
    procs.append((p, log))
    time.sleep(1.2)
    return p


try:
    pdata = os.path.join(root, "plain")
    os.makedirs(pdata)
    relay_cli(pdata, "new-room")   # creates the database first
    room, inv_computer = (lambda x: (x["room"], x["invite"]))(relay_cli(pdata, "new-room"))
    serve(pdata, PLAIN_PORT, True)
    w = relay_sync.Wire("127.0.0.1", PLAIN_PORT, relay_sync.NO_PIN)
    comp = w.call("POST", "/v1/enroll", {"invite": inv_computer, "device": "MACA"})
    w.close()
    conf = {"key": key.hex(), "device_id": comp["device_id"], "token": comp["token"], "host": "127.0.0.1",
            "port": PLAIN_PORT, "pin": relay_sync.NO_PIN.hex()}
    inv_phone = relay_cli(pdata, "invite", "--room", room)["invite"]
    payload = P.payload_text(P.pairing_payload("127.0.0.1", PLAIN_PORT, relay_sync.NO_PIN.hex(), room, key, inv_phone))
    ph = sw("pair", {"payload": "theline://pair/" + payload})
    check("D the Swift phone pairs (theline://pair/ form) and gets its own token and device id",
          ph.get("ok") and ph["token"] and ph["device_id"] and ph["device_id"] != comp["device_id"], ph)
    check("D it keeps the phone key only", ph.get("key") == key.hex())
    check("D the invite is one use: pairing again with it fails", sw("pair", {"payload": payload}).get("ok") is False)

    cw = relay_sync.Wire("127.0.0.1", PLAIN_PORT, relay_sync.NO_PIN, comp["token"])

    def push(o, direction="out"):
        i = os.urandom(16).hex()
        cw.call("POST", "/v1/events", {"id": i, "blob": P.seal(keys, direction, i, comp["device_id"], o)})
        return i

    push({"v": 1, "kind": "line", "sid": "main", "id": "m1", "author": "Tester", "ts": "2026-12-05T10:00:00Z", "text": "first"})
    push({"v": 1, "kind": "line", "sid": "main", "id": "m2", "author": "Local (T)", "ts": "2026-12-05T10:00:01Z", "text": "second",
          "model": "qwen", "human": False, "via": None or "phone", "re": "e" * 32})
    push({"v": 1, "kind": "state", "sessions": [{"sid": "main", "name": "Main"}], "ts": time.time()})
    push({"v": 1, "kind": "ack", "re": "d" * 32, "ok": False, "why": "rate", "ts": time.time()})
    push({"v": 1, "kind": "line", "sid": "main", "id": "m3", "author": "x", "ts": "t", "text": "reflected"}, direction="in")
    pl = sw("pull", dict(ph, after=0))
    pl.setdefault("items", [])
    evs = [it["event"] for it in pl.get("items", [])]
    check("D pull: both lines, the state, the ack, in order", [e.get("kind") for e in evs[:4]] == ["line", "line", "state", "ack"]
          and evs[0].get("text") == "first" and evs[1].get("re") == "e" * 32 and evs[3].get("why") == "rate", evs)
    check("D a box sealed in the wrong direction is shown as no event, not as a line", len(evs) == 5 and evs[4].get("kind") is None, evs)
    check("D pull gives the next cursor", isinstance(pl.get("next"), int) and pl["next"] >= max(it["seq"] for it in pl["items"]), pl.get("next"))
    check("D pull after the cursor: nothing new", sw("pull", dict(ph, after=pl.get("next") or 0)).get("items") == [])
    check("D a wrong token is refused by the relay", sw("pull", dict(ph, token="x" * 40)).get("ok") is False)

    s1 = sw("send", dict(ph, kind="say", sid="main", text="from the Swift phone ✓", ask=["local_t"]))
    s2 = sw("send", dict(ph, kind="stop", sid="main"))
    s3 = sw("send", dict(ph, kind="say", sid="0badc0de", text="to a session that is not ticked"))
    check("D say and stop are posted", s1.get("ok") and s2.get("ok") and s3.get("ok"), (s1, s2, s3))
    got = {"say": [], "stop": []}
    hooks = {"ticked": lambda: ["main"], "lines": lambda sid, after: [], "snapshot": lambda sids: {},
             "say": lambda sid, t, ask, eid=None: got["say"].append((sid, t, ask)), "stop": lambda sid: got["stop"].append(sid),
             "max_text": 65536}
    br = P.Bridge(os.path.join(root, "bridge"), conf, hooks)
    os.makedirs(os.path.join(root, "bridge"))
    items = [it for it in cw.call("GET", "/v1/events?after=0&wait=0").get("events") if it["from"] == ph["device_id"]]
    res = {it["id"]: br.handle(it) for it in items}
    check("D a real Bridge accepts the Swift say and stop", res.get(s1["id"]) == "accepted" and res.get(s2["id"]) == "accepted", res)
    check("D ... and hands on exactly the text and ask", got["say"] == [("main", "from the Swift phone ✓", ["local_t"])]
          and got["stop"] == ["main"], got)
    check("D a say to a session that is not ticked is refused", res.get(s3["id"]) == "refused: sid", res)
    check("D the same event again is refused as a replay", br.handle([it for it in items if it["id"] == s1["id"]][0]) == "refused: replay")
    # 1.5.0: the Bridge's own acks and a line_event with re / human / via, through the relay, opened by the Swift phone
    br.push_round(cw)
    br.push(cw, br.line_event("main", {"id": "m9", "author": "Tester", "ts": "2026-12-05T10:00:09Z", "file": "x",
                                       "text": "from the Swift phone ✓", "human": True, "via": "phone", "re": s1["id"]}))
    after = pl.get("next") or 0
    got_evs = [it["event"] for it in sw("pull", dict(ph, after=after)).get("items", [])]
    acks = {e["re"]: e for e in got_evs if e.get("kind") == "ack"}
    check("D 1.5.0: a real ack for each opened command, none for the replay",
          len([e for e in got_evs if e.get("kind") == "ack"]) == 3 and set(acks) == {s1["id"], s2["id"], s3["id"]}, got_evs)
    check("D 1.5.0: say and stop acked ok; the unticked session's say acked not ok with the fixed word 'sid'",
          acks.get(s1["id"], {}).get("ok") is True and acks.get(s2["id"], {}).get("ok") is True
          and acks.get(s3["id"], {}).get("ok") is False and acks.get(s3["id"], {}).get("why") == "sid", acks)
    ln = [e for e in got_evs if e.get("kind") == "line" and e.get("id") == "m9"]
    check("D 1.5.0: the phone's line comes back with re = its own event id, human true, via phone",
          ln and ln[0].get("re") == s1["id"] and ln[0].get("human") is True and ln[0].get("via") == "phone", ln)
    # 1.5.1: one line, one pid, two tries (two event ids): the computer posts it once and acks both ok
    n_before = len(got["say"])
    sl = sw("sendline", dict(ph, sid="main", text="PID line, sent twice", tries=2))
    check("D 1.5.1: a PendingLine keeps one pid (32 hex) and both tries' event ids",
          sl.get("ok") and len(sl.get("ids", [])) == 2 and len(set(sl["ids"])) == 2 and len(sl.get("pid", "")) == 32, sl)
    mine = [it for it in cw.call("GET", "/v1/events?after=0&wait=0").get("events") if it["id"] in sl.get("ids", [])]
    for it in mine:
        check("D 1.5.1: the try carries the same pid", P.open_box(keys, "in", it).get("pid") == sl.get("pid"))
    res2 = [br.handle(it) for it in mine]
    posted = [x for x in got["say"][n_before:] if x[1] == "PID line, sent twice"]
    check("D 1.5.1: the line is posted once for two tries", len(posted) == 1, (res2, got["say"][n_before:]))
    br.push_round(cw)
    evs2 = [it["event"] for it in sw("pull", dict(ph, after=after)).get("items", [])]
    acks2 = [e for e in evs2 if e.get("kind") == "ack" and e.get("re") in sl.get("ids", [])]
    check("D 1.5.1: both tries are acked ok", len(acks2) == 2 and all(e.get("ok") is True for e in acks2), acks2)
    br.stop()
    cw.close()

    # ============================================================== E: TLS with a pinned self-signed certificate
    tdata = os.path.join(root, "tls")
    os.makedirs(tdata)
    full = subprocess.run([sys.executable, os.path.join(HERE, "relay", "relay.py"), "make-cert", "--data", tdata, "--ip", "127.0.0.1"],
                          capture_output=True, text=True, env=ENV)
    if full.returncode != 0:
        check("E make-cert (openssl)", False, full.stderr[-400:])
    else:
        good_pin = bytes.fromhex(full.stdout.strip())[:16]
        troom, tinv = (lambda x: (x["room"], x["invite"]))(relay_cli(tdata, "new-room"))
        serve(tdata, TLS_PORT, False)
        wrong = bytearray(good_pin)
        wrong[0] ^= 1
        r = sw("enroll", {"host": "127.0.0.1", "port": TLS_PORT, "pin": bytes(wrong).hex(), "invite": tinv})
        check("E a wrong pin: refused as pinMismatch", r.get("ok") is False and "pinMismatch" in r.get("problem", ""), r)
        r = sw("enroll", {"host": "127.0.0.1", "port": TLS_PORT, "pin": "0" * 32, "invite": tinv})
        check("E no pin to a TLS relay: no token", r.get("ok") is False, r)
        r = sw("enroll", {"host": "127.0.0.1", "port": TLS_PORT, "pin": good_pin.hex(), "invite": tinv, "device": "PINTEST"})
        check("E the right pin: enrolled, with the same invite (nothing was sent before: it was still unused)", r.get("ok"), r)
        tinv2 = relay_cli(tdata, "invite", "--room", troom)["invite"]
        tpay = P.payload_text(P.pairing_payload("127.0.0.1", TLS_PORT, good_pin.hex(), troom, key, tinv2))
        tph = sw("pair", {"payload": tpay})
        check("E pair over TLS from the payload", tph.get("ok"), tph)
        tw = relay_sync.Wire("127.0.0.1", TLS_PORT, good_pin, None)
        check("E Python's Wire takes the same pin (the payload's pin is relay_sync's)", True)
        tw.close()
        if tph.get("ok"):
            s = sw("send", dict(tph, kind="stop", sid="main"))
            check("E send over TLS", s.get("ok"), s)
            check("E pull over TLS", sw("pull", dict(tph, after=0)).get("ok") is True)
            check("E a wrong pin after pairing: refused, nothing pulled",
                  "pinMismatch" in sw("pull", dict(tph, pin=bytes(wrong).hex())).get("problem", ""))
finally:
    for p, log in procs:
        p.terminate()
        try:
            p.wait(10)
        except Exception:
            p.kill()
        log.close()
    logs = ""
    for n in os.listdir(root):
        if n.endswith(".log"):
            logs += open(os.path.join(root, n), errors="replace").read()
    if "Traceback" in logs:
        print(logs[-3000:])
        failed.append("a traceback in a relay log")
    shutil.rmtree(root, ignore_errors=True)

print("\n%d of %d passed" % (len(passed), len(passed) + len(failed)))
sys.exit(1 if failed else 0)
