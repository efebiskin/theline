"""phone/core.js against the computer's own phone_bridge.py: the phone page's protocol and crypto, run under Node.

Checks HKDF, boxes both ways (with the right AAD, and that a wrong direction / room / event id / sender / one flipped
byte does not open), pairing-payload parsing, the exact keys of say and stop, and the engine's rules (dedupe by sid + id,
persist before advance, the 500-line cap, pending lines matched by re or by text, acks, state, removed, revoked).
Standard library only; Python 3.9+. Skips (exit 0) with a clear line when node is missing. No network, no ports.
Run: python3 tools/phone_js_core_test.py"""
import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import linecrypt            # noqa: E402
import phone_bridge as P    # noqa: E402

HIDDEN = 0x08000000 if os.name == "nt" else 0
CORE = os.environ.get("PHONE_CORE_JS") or os.path.join(HERE, "phone", "core.js")
passed, failed = [], []


def check(name, ok, detail=""):
    (passed if ok else failed).append(name)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)[:500]), flush=True)


NODE = shutil.which("node")
if not NODE:
    print("SKIP phone_js_core_test: node is not installed (Node 18 or newer runs phone/core.js)")
    sys.exit(0)

DRIVER = r"""
const C = require(process.argv[2]);
const fs = require("fs");
const spec = JSON.parse(fs.readFileSync(0, "utf8"));
const out = {};
const hexb = (h) => C.unhex(h);

async function main() {
  // 1. HKDF
  out.hkdf = [];
  for (const k of spec.hkdf) {
    const enc = C.hex(await C.hkdfBytes(hexb(k), "enc", 32));
    const keys = await C.deriveKeys(hexb(k));
    out.hkdf.push({ enc, room_id: keys.roomId, extractable: keys.enc.extractable, usages: keys.enc.usages.slice().sort() });
  }
  // 2. boxes sealed in Python, opened here as "out"
  const keys = await C.deriveKeys(hexb(spec.key));
  out.open = [];
  for (const c of spec.open) {
    try { out.open.push({ name: c.name, ok: true, obj: await C.openBox(keys, "out", c.item) }); }
    catch (e) { out.open.push({ name: c.name, ok: false }); }
  }
  // 3. boxes sealed here as "in", opened in Python
  out.sealed = [];
  for (const c of spec.seal) out.sealed.push({ id: c.id, from: c.from, obj: c.obj, blob: await C.seal(keys, "in", c.id, c.from, c.obj) });
  // 4. payload parsing
  out.parse = spec.parse.map((t) => { try { return C.parsePayload(t); } catch (e) { return { error: e.code || "error" }; } });
  // 5. the two commands
  out.cmds = [C.makeSay("main", "hi", [], 1700000000000), C.makeSay("0a1b2c3d", "hi", ["local_t"], 1700000000000), C.makeStop("main", 1700000000000)];
  out.cmd_pid = C.makeSay("main", "hi", [], 1700000000000, "ab12ab12ab12ab12");

  // 6. the engine
  out.eng = await engine();
  process.stdout.write(JSON.stringify(out));
}

function fakeTransport(log, handler) {
  return { call: async (method, path, body, opts) => { log.push({ method, path, body, token: opts && opts.token }); return handler(method, path, body, opts); } };
}

async function engine() {
  const r = {};
  const COMP = "d_" + "c".repeat(16), PH = "d_" + "a".repeat(16);
  const store = C.MemoryStore();
  const log = [];
  let now = Date.now();
  let seqN = 0;
  const T = fakeTransport(log, (m, p, b) => {
    if (p === "/v1/enroll") return { room: "r_" + "1".repeat(16), device_id: PH, token: "tok_" + "9".repeat(40) };
    if (p === "/v1/events" && m === "POST") return { seq: ++seqN, dup: false };
    throw Object.assign(new Error("x"), { status: 500 });
  });
  const E = new C.Engine({ transport: T, store, now: () => now });
  await E.pair(spec.payload_wrapped);
  const conf = await store.get("conf");
  r.pair = { enroll: log[0].body, conf_keys: Object.keys(conf).sort(), extractable: conf.enc.extractable,
             conf_json: JSON.stringify(Object.assign({}, conf, { enc: null })), cursor: await store.get("cursor") };
  const K = { enc: conf.enc, roomId: conf.roomId };
  let seq = 0;
  async function ev(obj, from, idOverride) {
    const id = idOverride || C.randomHex(16);
    return { seq: ++seq, id, from: from || COMP, blob: await C.seal(K, "out", id, from || COMP, obj) };
  }
  const S = "0a1b2c3d";
  const st1 = { v: 1, kind: "state", ts: 100, ask_claude: false, sessions: [{ sid: S, name: "Phone session", archived: false,
               ask: [{ id: "local_t", name: "Local (T)", local: true }], answering: ["Claude (T)"] }] };
  const L = (id, text, extra) => Object.assign({ v: 1, kind: "line", sid: S, id, author: "Tester", ts: "2026-12-05T10:00:00.000Z", text }, extra || {});
  // B: a batch with a duplicate, an own event, a box that does not open and a box for the other direction
  const own = await ev(L("own1", "own"), PH);
  const bad = await ev(L("bad1", "bad"));
  bad.blob = bad.blob.slice(0, 20) + (bad.blob[20] === "A" ? "B" : "A") + bad.blob.slice(21);
  const wrongDir = { seq: ++seq, id: C.randomHex(16), from: COMP };
  wrongDir.blob = await C.seal(K, "in", wrongDir.id, COMP, L("wd1", "wrong direction"));
  const batch1 = [await ev(st1), await ev(L("m1", "first")), await ev(L("m1", "first again")), own, bad, wrongDir, await ev(L("m2", "second", { model: "qwen" }))];
  await E.ingest({ events: batch1, next: seq });
  r.b = { lines: (E.lines[S] || []).map((l) => l.id), stored: ((await store.get("lines:" + S)) || []).map((l) => l.id),
          counts: E.counts, cursor: await store.get("cursor"), after: E.after, seq,
          meta: E.meta.s[S], canWrite: E.canWrite(S) };
  // C: persist before advance
  const afterB = E.after;
  const realSet = store.set;
  store.set = (k, v) => (k.startsWith("lines:") ? Promise.reject(new Error("disk full")) : realSet(k, v));
  const batch2 = [await ev(L("m3", "third"))];
  let threw = false;
  try { await E.ingest({ events: batch2, next: seq }); } catch (e) { threw = true; }
  r.c1 = { threw, after: E.after, cursor: await store.get("cursor"), afterB, mem: (E.lines[S] || []).map((l) => l.id) };
  store.set = realSet;
  await E.ingest({ events: batch2, next: seq });
  r.c2 = { after: E.after, cursor: await store.get("cursor"), stored: ((await store.get("lines:" + S)) || []).map((l) => l.id) };
  // D: say and stop: what goes to the relay
  log.length = 0;
  await E.say(S, "hello there ", ["local_t", "claude_t", "local_t"]);
  await E.say(S, "no ask");
  await E.stop(S);
  r.d = log.filter((x) => x.method === "POST").map((x) => ({ path: x.path, body: x.body, token: x.token }));
  r.d_outbox = E.outbox.map((p) => ({ text: p.text, ask: p.ask, n: p.ids.length, status: E.pendingState(p) }));
  r.d_pids = E.outbox.map((p) => p.pid);
  // E: the line comes back. "hello there" (stripped, no re) matches by text; "no ask" by re
  const sayIds = E.outbox.map((p) => p.ids[0]);
  await E.ingest({ events: [await ev(L("m4", "hello there")), await ev(L("m5", "something else", { re: sayIds[1], via: "phone", human: true }))], next: seq });
  r.e = { outbox: E.outbox.length, mine: (E.lines[S] || []).filter((l) => l.mine).map((l) => l.id), owner: E.meta.owner };
  // late, retry (a new event id), discard
  await E.say(S, "late one");
  now += 31000;
  const p0 = E.outbox[0];
  r.late = E.pendingState(p0);
  await E.retry(p0.pid);
  r.retry = { ids: E.outbox[0].ids.length, distinct: new Set(E.outbox[0].ids).size, state: E.pendingState(E.outbox[0]) };
  // 1.5.1: both tries of that line carry the same pid (the computer posts a pid once)
  r.retry_posts = log.filter((x) => x.method === "POST").slice(-2).map((x) => x.body);
  r.retry_pid = p0.pid;
  // F: acks (1.5.0). A refusal of an older try does not count; of the newest it does, in the page's own words
  await E.ingest({ events: [await ev({ v: 1, kind: "ack", re: E.outbox[0].ids[0], ok: false, why: "session" })], next: seq });
  r.f_old = E.outbox[0].status;
  await E.ingest({ events: [await ev({ v: 1, kind: "ack", re: E.outbox[0].ids[1], ok: false, why: "session" })], next: seq });
  r.f = { status: E.outbox[0].status, why: E.outbox[0].why, words: C.REFUSAL_WORDS.session };
  await E.discard(E.outbox[0].pid);
  r.f_after = { outbox: E.outbox.length, stored: (await store.get("outbox")).length };
  // a why this page does not know: the text from the wire is never shown
  await E.say(S, "wire words");
  await E.ingest({ events: [await ev({ v: 1, kind: "ack", re: E.outbox[0].ids[0], ok: false, why: "<b>call 555</b>" })], next: seq });
  r.f2 = { status: E.outbox[0].status, why: E.outbox[0].why };
  await E.discard(E.outbox[0].pid);
  // ok:true -> delivered (stored), never late, a later refusal does not undo it
  await E.say(S, "taken");
  const tid = E.outbox[0].ids[0];
  await E.ingest({ events: [await ev({ v: 1, kind: "ack", re: tid, ok: true })], next: seq });
  r.f3 = { status: E.outbox[0].status, state: E.pendingState(E.outbox[0]), stored: (await store.get("outbox"))[0].status };
  now += 31000;
  r.f3_late = E.pendingState(E.outbox[0]);
  await E.ingest({ events: [await ev({ v: 1, kind: "ack", re: tid, ok: false, why: "rate" })], next: seq });
  r.f3_after_no = E.outbox[0].status;
  // acks that are not well formed are ignored
  const ign0 = E.counts.ignored;
  await E.ingest({ events: [await ev({ v: 1, kind: "ack", ok: false, why: "sid" }), await ev({ v: 1, kind: "ack", re: tid, ok: "no" })], next: seq });
  r.f4 = { ignored: E.counts.ignored - ign0, status: E.outbox[0].status };
  // an ack for a command with no pending line (a stop): ok shows nothing, a refusal shows a notice in fixed words
  await E.ingest({ events: [await ev({ v: 1, kind: "ack", re: C.randomHex(16), ok: true })], next: seq });
  r.f5_ok = E.meta.notice || null;
  await E.ingest({ events: [await ev({ v: 1, kind: "ack", re: C.randomHex(16), ok: false, why: "evil <i>text</i>" })], next: seq });
  r.f5_no = (E.meta.notice && E.meta.notice.text) || null;
  // the line comes back with re: the delivered line is cleared
  await E.ingest({ events: [await ev(L("m6", "taken", { re: tid, via: "phone", human: true }))], next: seq });
  r.f6 = { outbox: E.outbox.length };
  // a 1.5.0 computer line with the same words as a pending phone line (human, no re) is not taken for it
  await E.say(S, "same words");
  await E.ingest({ events: [await ev(L("m7", "same words", { human: true }))], next: seq });
  r.f7 = { outbox: E.outbox.length, mine: !!((E.lines[S] || []).filter((l) => l.id === "m7")[0] || {}).mine };
  await E.discard(E.outbox[0].pid);
  // a state without a numeric ts is never taken
  const ign1 = E.counts.ignored;
  await E.ingest({ events: [await ev({ v: 1, kind: "state", ask_claude: false, sessions: [] }),
                            await ev({ v: 1, kind: "state", ts: "999", ask_claude: false, sessions: [] })], next: seq });
  r.h0 = { shared: E.meta.s[S].shared, ignored: E.counts.ignored - ign1 };
  // H: an older state is ignored; G: untick
  await E.ingest({ events: [await ev(Object.assign({}, st1, { ts: 50, sessions: [] }))], next: seq });
  r.h = { shared: E.meta.s[S].shared };
  await E.ingest({ events: [await ev(Object.assign({}, st1, { ts: 200, sessions: [] }))], next: seq });
  let refused = null;
  try { await E.say(S, "x"); } catch (e) { refused = e.words; }
  r.g = { shared: E.meta.s[S].shared, ever: E.meta.s[S].ever, canWrite: E.canWrite(S), refused, lines: E.lines[S].length };
  // I: at most 500 lines per session
  const many = [];
  for (let i = 0; i < 510; i++) many.push(await ev(L("n" + i, "line " + i)));
  await E.ingest({ events: many, next: seq });
  const ls = E.lines[S];
  r.i = { after: E.after, n: ls.length, first: ls[0].id, last: ls[ls.length - 1].id, stored: (await store.get("lines:" + S)).length };
  // reload from the store: same state, no duplicates
  const E2 = new C.Engine({ transport: T, store, now: () => now });
  r.reload = { paired: await E2.load(), n: E2.lines[S].length, after: E2.after, deviceId: E2.conf.deviceId };
  // J: removed
  await E.ingest({ events: [await ev(L("z1", "before removed")), await ev({ v: 1, kind: "removed", ts: 300 }), await ev(L("z2", "after removed"))], next: seq });
  r.j = { left: Array.from(store._map.keys()), conf: E.conf, ended: E.ended };
  // K: revoked (a 401 on the long poll)
  const store3 = C.MemoryStore();
  const T3 = fakeTransport([], (m, p) => {
    if (p === "/v1/enroll") return { room: "r_" + "2".repeat(16), device_id: PH, token: "tok3" };
    throw Object.assign(new Error("401"), { status: 401 });
  });
  const E3 = new C.Engine({ transport: T3, store: store3 });
  await E3.pair(spec.payload);
  await new Promise((res) => { E3.onChange = (w) => { if (w === "ended") res(); }; E3.start(); });
  r.k = { left: Array.from(store3._map.keys()), ended: E3.ended };
  // a used / expired invite and an unreachable relay give plain codes
  const codes = [];
  for (const [fail, text] of [[{ status: 401 }, spec.payload], [{ network: true }, spec.payload], [null, spec.payload_expired], [null, "hello"], [null, spec.payload_shortkey]]) {
    const Ex = new C.Engine({ transport: fakeTransport([], () => { throw Object.assign(new Error("x"), fail || {}); }), store: C.MemoryStore() });
    try { await Ex.pair(text); codes.push("paired?"); } catch (e) { codes.push(e.code); }
  }
  r.codes = codes;
  // L (1.5.1): one chain of polls at most, whatever pause / resume / halt / start do and whenever
  const polls = [];
  let revokeOnAbort = false;
  const T4 = { call: (method, path, body, opts) => {
    if (path === "/v1/enroll") return Promise.resolve({ room: "r_" + "3".repeat(16), device_id: PH, token: "tok4" });
    if (method !== "GET") return Promise.resolve({ seq: 1 });
    return new Promise((resolve, reject) => {
      const p = { open: true };
      p.resolve = (v) => { if (p.open) { p.open = false; resolve(v); } };
      polls.push(p);
      if (opts && opts.signal) opts.signal.addEventListener("abort", () => {
        if (!p.open) return;
        p.open = false;
        reject(revokeOnAbort ? Object.assign(new Error("401"), { status: 401 }) : Object.assign(new Error("aborted"), { aborted: true }));
      });
    });
  } };
  const E4 = new C.Engine({ transport: T4, store: C.MemoryStore(), sleep: () => Promise.resolve() });
  await E4.pair(spec.payload);
  const settle = () => new Promise((res) => setTimeout(res, 30));
  const open = () => polls.filter((p) => p.open).length;
  E4.start();
  await settle();
  r.l = { start: open() };
  E4.pause(); E4.resume();            // back to back: the aborted poll has not come back when the new chain starts
  await settle();
  r.l.pause_resume = { open: open(), status: E4.status };
  polls.filter((p) => p.open)[0].resolve({ events: [], next: 0 });
  E4.pause(); E4.resume();            // while the old chain is still working on what it pulled
  await settle();
  r.l.resume_during_ingest = { open: open(), status: E4.status };
  E4.halt(); E4.start();              // the same with halt and start
  await settle();
  r.l.halt_start = { open: open(), status: E4.status };
  const before = polls.length;
  polls.filter((p) => p.open)[0].resolve({ events: [], next: 0 });
  await settle();
  r.l.goes_on = { open: open(), more: polls.length - before, status: E4.status };
  E4.pause();
  await settle();
  r.l.paused = { open: open(), status: E4.status };
  E4.resume();
  await settle();
  r.l.resumed = { open: open(), status: E4.status };
  revokeOnAbort = true;               // an old chain's poll comes back 401 after a new chain began: still the end
  E4.pause(); E4.resume();
  await settle();
  r.l.old_chain_401 = { ended: E4.ended, conf: E4.conf, open: open() };
  // the old chain is in its wait after a failed poll when the new chain starts; then the wait ends
  const polls5 = [], sleeps = [];
  const T5 = { call: (method, path) => {
    if (path === "/v1/enroll") return Promise.resolve({ room: "r_" + "4".repeat(16), device_id: PH, token: "tok5" });
    return new Promise((resolve, reject) => { polls5.push({ open: true, resolve, reject }); });
  } };
  const E5 = new C.Engine({ transport: T5, store: C.MemoryStore(), sleep: () => new Promise((res) => sleeps.push(res)) });
  await E5.pair(spec.payload);
  E5.start();
  await settle();
  polls5[0].open = false;
  polls5[0].reject(Object.assign(new Error("net"), { network: true }));
  await settle();
  const waiting = sleeps.length;
  E5.pause(); E5.resume();
  await settle();
  sleeps.forEach((res) => res());
  await settle();
  r.l.after_backoff = { waiting, status_before: "reconnecting", open: polls5.filter((p) => p.open).length, polls: polls5.length };
  return r;
}
main().catch((e) => { process.stdout.write(JSON.stringify({ crash: String(e && e.stack || e) })); });
"""


def b64std(b):
    return base64.b64encode(b).decode("ascii")


def main():
    tmp = tempfile.mkdtemp(prefix="phone_js_core_test_")
    try:
        drv = os.path.join(tmp, "driver.js")
        with open(drv, "w", encoding="utf-8") as f:
            f.write(DRIVER)
        hk = [secrets.token_hex(32) for _ in range(3)]
        key = bytes.fromhex(hk[0])
        keys = P.derive(key)
        comp, ph = "d_" + "c" * 16, "d_" + "a" * 16
        good_obj = {"v": 1, "kind": "line", "sid": "main", "id": "abc", "author": "Téster", "ts": "x",
                    "text": "héllo \U0001F600\nline two"}

        def item(obj, direction="out", eid=None, sender=comp, k=None):
            eid = eid or secrets.token_hex(16)
            return {"seq": 1, "id": eid, "from": sender, "blob": P.seal(k or keys, direction, eid, sender, obj)}
        good = item(good_obj)
        flipped = dict(good)
        raw = bytearray(base64.b64decode(good["blob"]))
        raw[30] ^= 1
        flipped["blob"] = b64std(bytes(raw))
        other_room = {"enc": keys["enc"], "room_id": secrets.token_hex(16)}
        cases = [("right", good),
                 ("wrong direction", item(good_obj, direction="in")),
                 ("wrong room", item(good_obj, k=other_room)),
                 ("wrong event id", dict(good, id=secrets.token_hex(16))),
                 ("wrong sender", dict(good, **{"from": "d_" + "e" * 16})),
                 ("one flipped byte", flipped),
                 ("another key", item(good_obj, k=P.derive(secrets.token_bytes(32)))),
                 ("not base64", dict(good, blob="%%%"))]
        seal_cases = [{"id": secrets.token_hex(16), "from": ph, "obj": {"v": 1, "kind": "say", "sid": "main", "text": "aé\U0001F600 b", "ts": 1.5}},
                      {"id": secrets.token_hex(16), "from": ph, "obj": {"v": 1, "kind": "stop", "sid": "0a1b2c3d", "ts": 2}}]
        pd = P.pairing_payload("127.0.0.1", 5981, "00" * 16, "r_" + "1" * 16, key, "ab" * 10, int(time.time()) + 600)
        bare = P.payload_text(pd)
        pd_exp = dict(pd, expires=int(time.time()) - 5)
        pd_https = P.pairing_payload("relay.example.net", 443, "11" * 16, "r_" + "1" * 16, key, "ab" * 10)
        https = P.payload_text(pd_https)
        wrapped = "theline://pair/" + bare[:30] + "\n  " + bare[30:]
        junk = ["hello", "", "LINEPHONE1-", "LINEPHONE1-!!!!", "LINEPHONE1-" + base64.urlsafe_b64encode(b"[1,2]").decode().rstrip("=")]
        stricter = ["LINEPHONE1-" + base64.urlsafe_b64encode(b'{"relay":"ftp://x"}').decode().rstrip("="),
                    P.payload_text(dict(pd, key="12"))]   # phone_bridge.parse_payload takes these; a phone must not
        spec = {"hkdf": hk, "key": hk[0], "open": [{"name": n, "item": it} for n, it in cases], "seal": seal_cases,
                "parse": [bare, "theline://pair/" + bare, wrapped, https] + junk + stricter,
                "payload": bare, "payload_wrapped": wrapped, "payload_expired": P.payload_text(pd_exp), "payload_shortkey": stricter[1]}
        pr = subprocess.run([NODE, drv, os.path.abspath(CORE)], input=json.dumps(spec), capture_output=True, text=True,
                            encoding="utf-8", timeout=120, creationflags=HIDDEN)
        try:
            out = json.loads(pr.stdout)
        except ValueError:
            check("node ran the driver", False, pr.stdout[-800:] + pr.stderr[-1500:])
            return
        if "crash" in out:
            check("node ran the driver", False, out["crash"])
            return
        check("node ran the driver", True)

        # 1. HKDF
        want = [{"enc": linecrypt.hkdf(bytes.fromhex(k), P.SALT, b"enc").hex(), "room_id": P.derive(bytes.fromhex(k))["room_id"]} for k in hk]
        got = [{"enc": h["enc"], "room_id": h["room_id"]} for h in out["hkdf"]]
        check("HKDF: enc and room_id equal phone_bridge.derive for 3 keys", got == want, (got, want))
        check("the enc key is a non-extractable AES-GCM key (encrypt/decrypt only)",
              all(h["extractable"] is False and h["usages"] == ["decrypt", "encrypt"] for h in out["hkdf"]), out["hkdf"])

        # 2. Python -> JS
        res = {o["name"]: o for o in out["open"]}
        check("a box sealed in Python (out) opens in JS, same object", res["right"]["ok"] and res["right"]["obj"] == good_obj, res["right"])
        for n, _ in cases[1:]:
            check("a box with %s does NOT open in JS" % n, res[n]["ok"] is False, res[n])

        # 3. JS -> Python
        for s in out["sealed"]:
            it = {"id": s["id"], "from": s["from"], "blob": s["blob"]}
            try:
                obj = P.open_box(keys, "in", it)
            except Exception as e:
                obj = "did not open: %r" % e
            check("a box sealed in JS (in, %s) opens in Python, same object" % s["obj"]["kind"], obj == s["obj"], obj)
            for name, k, d, it2 in (("as out", keys, "out", it), ("with another sender", keys, "in", dict(it, **{"from": comp})),
                                    ("with another event id", keys, "in", dict(it, id=secrets.token_hex(16))),
                                    ("in another room", other_room, "in", it)):
                try:
                    P.open_box(k, d, it2)
                    opened = True
                except Exception:
                    opened = False
                check("... and it does NOT open in Python %s" % name, not opened)
            box = base64.b64decode(s["blob"])
            check("... layout: 12-byte nonce + ciphertext + 16-byte tag, standard base64 with padding",
                  len(box) == 12 + len(json.dumps(s["obj"], ensure_ascii=False, separators=(",", ":")).encode()) + 16
                  and len(s["blob"]) % 4 == 0, len(box))

        # 4. payload parsing
        def py(t):
            try:
                return P.parse_payload(t)
            except Exception:
                return {"error": "error"}
        js = out["parse"]
        check("payload: the bare form equals phone_bridge.parse_payload", js[0] == py(bare), (js[0], py(bare)))
        check("payload: the theline://pair/ form gives the same as the bare form", js[1] == py(bare), js[1])
        check("payload: a theline:// form broken across lines with spaces gives the same", js[2] == py(bare), js[2])
        check("payload: an https relay gives host and port 443 like parse_payload", js[3] == py(https), (js[3], py(https)))
        for t, j in zip(junk, js[4:4 + len(junk)]):
            check("payload: junk %r is refused by both" % t[:30], j.get("error") == "not_code" and "error" in py(t), (j, py(t)))
        check("payload: an ftp relay is refused by the phone (parse_payload is laxer there)", js[4 + len(junk)] == {"error": "not_code"}, js[-2:])

        # 5. commands
        say0, say1, stop = out["cmds"]
        check("say without ask: exactly v, kind, sid, text, ts", set(say0) == {"v", "kind", "sid", "text", "ts"} and say0["ts"] == 1700000000, say0)
        check("say with ask: exactly v, kind, sid, text, ts, ask", set(say1) == {"v", "kind", "sid", "text", "ts", "ask"} and say1["ask"] == ["local_t"], say1)
        check("stop: exactly v, kind, sid, ts", set(stop) == {"v", "kind", "sid", "ts"}, stop)
        need, may = P.KINDS_IN["say"]
        cp = out["cmd_pid"]
        check("say with a pid (1.5.1): exactly v, kind, sid, text, ts, pid", set(cp) == {"v", "kind", "sid", "text", "ts", "pid"}
              and cp["pid"] == "ab12" * 4 and bool(P.PID_OK.match(cp["pid"])), cp)
        check("both kinds pass phone_bridge's own key rule", all(need <= set(c) <= need | may for c in (say0, say1, cp))
              and set(stop) == P.KINDS_IN["stop"][0])

        # 6. engine
        e = out["eng"]
        pr_ = e["pair"]
        check("pair: enroll sends exactly {invite, device: PHONE}", pr_["enroll"] == {"invite": "ab" * 10, "device": "PHONE"}, pr_["enroll"])
        check("pair: the stored enc key is not extractable; no raw key, invite or payload in the stored conf",
              pr_["extractable"] is False and hk[0] not in pr_["conf_json"] and "ab" * 10 not in pr_["conf_json"]
              and "LINEPHONE1" not in pr_["conf_json"] and "key" not in pr_["conf_keys"] and "invite" not in pr_["conf_keys"], pr_)
        b = e["b"]
        check("ingest: dedupe by sid + id, own event skipped, broken and other-direction boxes not shown",
              b["lines"] == ["m1", "m2"] and b["stored"] == ["m1", "m2"], b)
        check("ingest: counts: 2 boxes did not open", b["counts"]["unopened"] == 2, b["counts"])
        check("ingest: the cursor is stored and used", b["cursor"] == b["seq"] and b["after"] == b["seq"], b)
        check("state: name, ask and answering applied; writable", b["meta"]["name"] == "Phone session" and b["meta"]["answering"] == ["Claude (T)"]
              and b["meta"]["ask"] == [{"id": "local_t", "name": "Local (T)", "local": True}] and b["canWrite"] is True, b["meta"])
        c1, c2 = e["c1"], e["c2"]
        check("persist before advance: a failed write does not move the cursor (memory or store)",
              c1["threw"] and c1["after"] == c1["afterB"] and c1["cursor"] == c1["afterB"] and "m3" not in c1["mem"], c1)
        check("... and the same events again land once", c2["stored"] == ["m1", "m2", "m3"] and c2["after"] == c2["cursor"] > c1["afterB"], c2)
        d = e["d"]
        try:
            opened = [P.open_box(keys, "in", {"id": x["body"]["id"], "from": ph, "blob": x["body"]["blob"]}) for x in d]
        except Exception as ex:
            opened = ["did not open: %r" % ex]
        check("say / stop are posted to /v1/events with {id, blob} and the token",
              all(x["path"] == "/v1/events" and set(x["body"]) == {"id", "blob"} and x["token"] for x in d) and len(d) == 3, d)
        check("say: exact keys; ask keeps only the session's ask members, once",
              len(opened) == 3 and set(opened[0]) == {"v", "kind", "sid", "text", "ts", "ask", "pid"} and opened[0]["ask"] == ["local_t"]
              and opened[0]["text"] == "hello there " and set(opened[1]) == {"v", "kind", "sid", "text", "ts", "pid"}
              and set(opened[2]) == {"v", "kind", "sid", "ts"} and opened[2]["kind"] == "stop", opened)
        check("say (1.5.1): each line carries its own pid, 16 hex characters, the one of its outbox entry",
              len(opened) == 3 and [o.get("pid") for o in opened[:2]] == e["d_pids"] and len(set(e["d_pids"])) == 2
              and all(P.PID_OK.match(x) and len(x) == 16 for x in e["d_pids"]), (e["d_pids"], opened))
        check("say: ts is epoch seconds, now", len(opened) == 3 and all(abs(o["ts"] - time.time()) < 60 for o in opened), opened)
        check("sent lines are pending", [x["status"] for x in e["d_outbox"]] == ["pending", "pending"], e["d_outbox"])
        check("pending cleared: by same text (stripped) and by re; both lines marked mine; owner name learned",
              e["e"]["outbox"] == 0 and e["e"]["mine"] == ["m4", "m5"] and e["e"]["owner"] == "Tester", e["e"])
        check("after 30 s without its line: late", e["late"] == "late", e["late"])
        check("retry is a new event id and pending again", e["retry"] == {"ids": 2, "distinct": 2, "state": "pending"}, e["retry"])
        try:
            tries = [P.open_box(keys, "in", {"id": x["id"], "from": ph, "blob": x["blob"]}) for x in e["retry_posts"]]
        except Exception as ex:
            tries = ["did not open: %r" % ex]
        check("retry (1.5.1): the second try is the same line: the same pid and words, another event id and a newer ts",
              len(tries) == 2 and all(isinstance(x, dict) for x in tries) and tries[0]["pid"] == tries[1]["pid"] == e["retry_pid"]
              and tries[0]["text"] == tries[1]["text"] == "late one" and e["retry_posts"][0]["id"] != e["retry_posts"][1]["id"]
              and tries[1]["ts"] - tries[0]["ts"] >= 30, tries)
        check("ack ok:false for an older try does not count while the newest is out", e["f_old"] == "pending", e["f_old"])
        check("ack ok:false for the newest try: refused, in the page's own words for that code",
              e["f"]["status"] == "refused" and e["f"]["why"] == e["f"]["words"] and "archived" in e["f"]["why"], e["f"])
        check("discard removes it (and from the store)", e["f_after"] == {"outbox": 0, "stored": 0}, e["f_after"])
        check("a why the page does not know: the text from the wire is never shown",
              e["f2"]["status"] == "refused" and e["f2"]["why"] and "555" not in e["f2"]["why"] and "<" not in e["f2"]["why"], e["f2"])
        check("ack ok:true: delivered (in the store too), and it never turns late",
              e["f3"] == {"status": "delivered", "state": "delivered", "stored": "delivered"} and e["f3_late"] == "delivered", (e["f3"], e["f3_late"]))
        check("a refusal after an ok does not undo it", e["f3_after_no"] == "delivered", e["f3_after_no"])
        check("an ack without re, or with ok that is not true / false, is ignored", e["f4"] == {"ignored": 2, "status": "delivered"}, e["f4"])
        check("an ack for a command with no pending line: ok shows nothing; a refusal shows a notice, never the wire text",
              e["f5_ok"] is None and e["f5_no"] and "evil" not in e["f5_no"] and "<" not in e["f5_no"], (e["f5_ok"], e["f5_no"]))
        check("the line with re clears the delivered line", e["f6"] == {"outbox": 0}, e["f6"])
        check("a computer line with the same words (human, no re) is not taken for the phone's pending line",
              e["f7"] == {"outbox": 1, "mine": False}, e["f7"])
        check("a state without a numeric ts is never taken", e["h0"] == {"shared": True, "ignored": 2}, e["h0"])
        check("an older state is ignored (the newest wins)", e["h"]["shared"] is True, e["h"])
        g = e["g"]
        check("untick: not shared any more, read-only, old lines kept", g["shared"] is False and g["ever"] is True
              and g["canWrite"] is False and g["refused"] and g["lines"] > 0, g)
        i = e["i"]
        check("at most 500 lines per session, the newest kept (memory and store)", dict(i, after=0) == {"after": 0, "n": 500, "first": "n10", "last": "n509", "stored": 500}, i)
        check("reload: paired again from the store, same lines, same cursor", e["reload"]["paired"] is True and e["reload"]["n"] == 500
              and e["reload"]["after"] == e["i"]["after"] > 0, (e["reload"], e["i"]))
        j = e["j"]
        check("removed: key, token, lines, everything deleted from the store; ended", j["left"] == [] and j["conf"] is None
              and j["ended"] == "removed", j)
        check("a 401 on the long poll: everything deleted; ended as revoked", e["k"] == {"left": [], "ended": "revoked"}, e["k"])
        check("pair errors: used/expired invite, unreachable relay, run-out code, not a code, a short key",
              e["codes"] == ["used", "unreachable", "used", "not_code", "not_code"], e["codes"])
        lp = e["l"]
        check("poll loop (1.5.1): one poll open after start", lp["start"] == 1, lp)
        one = {"open": 1, "status": "connecting"}   # the new chain's first poll is open and not answered: never "connected" or
        #                                               "reconnecting", which only the old chain could have set
        check("poll loop: pause then resume at once (the aborted poll not yet back): still one poll, not two; the old "
              "chain does not touch the status", lp["pause_resume"] == one, lp["pause_resume"])
        check("poll loop: resume while the old chain still works on what it pulled: one poll, status untouched",
              lp["resume_during_ingest"] == one, lp["resume_during_ingest"])
        check("poll loop: halt then start at once: one poll, status untouched", lp["halt_start"] == one, lp["halt_start"])
        check("poll loop: the one chain goes on: an answered poll is followed by exactly one new poll",
              lp["goes_on"] == {"open": 1, "more": 1, "status": "connected"}, lp["goes_on"])
        check("poll loop: paused: no poll open; resumed: one again", lp["paused"] == {"open": 0, "status": "paused"}
              and lp["resumed"]["open"] == 1, (lp["paused"], lp["resumed"]))
        check("poll loop: a 401 that comes back on an old chain still ends the pairing (and no poll stays open)",
              lp["old_chain_401"] == {"ended": "revoked", "conf": None, "open": 0}, lp["old_chain_401"])
        check("poll loop: resume while the old chain waits after a failed poll: when that wait ends, still one poll",
              lp["after_backoff"]["waiting"] == 1 and lp["after_backoff"]["open"] == 1 and lp["after_backoff"]["polls"] == 2, lp["after_backoff"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


main()
print("\n%d of %d passed" % (len(passed), len(passed) + len(failed)))
sys.exit(1 if failed else 0)
