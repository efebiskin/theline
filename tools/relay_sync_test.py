"""Tests for linecrypt.py and relay_sync.py against an in-process stand-in relay that follows relay/relay.py's wire.
Run: python3 tools/relay_sync_test.py   (no network beyond 127.0.0.1; temp folders only)."""
import base64
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tools"))
import linecrypt as L   # noqa: E402
import relay_sync as R  # noqa: E402

R.SCAN_EVERY = 0.2
R.PULL_WAIT = 2

passed, failed = [], []


def check(name, ok, detail=""):
    (passed if ok else failed).append(name)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)))


from relay_stub import Stub, serve  # noqa: E402


def skip(name, *a):
    print("skip " + name + " (no symlink here)")


def make_link(target, link, folder):
    """A symbolic link; on Windows without the privilege, a junction for a folder. Returns its kind, or None (skip)."""
    try:
        os.symlink(target, link, target_is_directory=folder)
        return "symlink"
    except OSError as e:
        if folder and os.name == "nt":
            import _winapi
            _winapi.CreateJunction(target, link)
            return "junction"
        print("skip  no symlink here (%s): %s" % (e.__class__.__name__, link))
        return None


def wait_for(fn, t=6.0):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


def msg(machine, text):
    return {"id": secrets.token_hex(4), "kind": "human", "from": "robin", "machine": machine, "to": [], "text": text}


# ---------------------------------------------------------------- crypto

h = bytes.fromhex
check("aes256 fips-197", L.aes256_block(h("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"),
                                         h("00112233445566778899aabbccddeeff")).hex() == "8ea2b7ca516745bfeafc49904b496089")
check("gcm case 13", L.AESGCM(bytes(32)).encrypt(bytes(12), b"").hex() == "530f8afbc74536b9a963b4f1c4cb738b")
check("gcm case 14", L.AESGCM(bytes(32)).encrypt(bytes(12), bytes(16)).hex() ==
      "cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919")
K = h("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308")
IV = h("cafebabefacedbaddecaf888")
P = h("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b391aafd255")
C15 = "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f662898015ad"
check("gcm case 15", L.AESGCM(K).encrypt(IV, P).hex() == C15 + "b094dac5d93471bdec1a502270e3cc6c")
check("gcm case 16", L.AESGCM(K).encrypt(IV, P[:60], h("feedfacedeadbeeffeedfacedeadbeefabaddad2")).hex() ==
      C15[:120] + "76fc6ece0f4e1768cddf8853bb2d551b")
check("hkdf rfc5869 case 1", L.hkdf(b"\x0b" * 22, h("000102030405060708090a0b0c"), h("f0f1f2f3f4f5f6f7f8f9"), 42).hex() ==
      "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865")
k = L.new_room_key()
box = L.seal(k, b"hi", b"aad")
check("seal/open", L.open_box(k, box, b"aad") == b"hi")
for name, bad_box, aad in (("flipped tag", box[:-1] + bytes([box[-1] ^ 1]), b"aad"), ("other aad", box, b"x"),
                           ("other key", box, b"aad")):
    try:
        L.open_box(L.new_room_key() if name == "other key" else k, bad_box, aad)
        check("refuses " + name, False)
    except ValueError:
        check("refuses " + name, True)
code = L.pairing_code(k, "198.51.100.7", 443, b"\x11" * 16, b"\x22" * 10)
p = L.parse_pairing_code(code.lower().replace("-", " "))
check("pairing code round trip", p == {"room_key": k, "host": "198.51.100.7", "port": 443, "pin": b"\x11" * 16, "invite": b"\x22" * 10}, p)
check("pairing code length", len(code) <= 160, len(code))
typo = code[:20] + ("A" if code[20] != "A" else "B") + code[21:]
try:
    L.parse_pairing_code(typo)
    check("pairing code typo caught", False)
except ValueError:
    check("pairing code typo caught", True)

# ---------------------------------------------------------------- paths

for good in ("msgs/20261204T000000000Z-LAPTOP-abcd.json", "sessions/ab12cd34/session.json", "trash/ab12cd34/msgs/x.json",
             "files/photo.jpg"):
    check("path ok " + good, R.ok_path(good))
for bad in ("../x", "msgs/../config.json", "status/LAPTOP.json", ".git/config", "msgs/.hidden", "msgs/a.json.tmp",
            "local/page_token", "msgs\\x", "/etc/passwd", "msgs/", "msgs"):
    check("path refused " + bad, not R.ok_path(bad))

# ---------------------------------------------------------------- two machines through the stand-in

tmp = tempfile.mkdtemp(prefix="relaytest_")
try:
    stub = Stub()
    srv = serve(stub)
    port = srv.server_address[1]
    key = L.new_room_key()

    def machine(name):
        room, local = os.path.join(tmp, name, "room"), os.path.join(tmp, name, "local")
        for d in ("msgs", "files", "control", "status"):
            os.makedirs(os.path.join(room, d))
        os.makedirs(local)
        code = L.pairing_code(key, "127.0.0.1", port, R.NO_PIN, bytes.fromhex(stub.invite()))
        conf = R.enroll(L.parse_pairing_code(code), name)
        return room, R.Relay(room, local, name, conf)

    # history before either machine joined: must not be replayed (after=-1)
    old_room, old = machine("OLD")
    old.scan()
    o = msg("OLD", "old history")
    old.push(old.wire(), [("e" * 32, old.seal_event({"v": 1, "op": "put", "path": "msgs/0-OLD-x.json",
                                                     "sha": R.sha(json.dumps(o).encode()), "ver": [1, old.device_id],
                                                     "machine": "OLD", "b": base64.b64encode(json.dumps(o).encode()).decode()}, "e" * 32))])
    roomA, A = machine("LAPTOP")
    roomB, B = machine("DESK")
    write(os.path.join(roomA, "msgs", "pre.json"), msg("LAPTOP", "already shared by git"))
    write(os.path.join(roomB, "msgs", "pre.json"), msg("LAPTOP", "already shared by git"))
    A.start()
    B.start()
    check("both indexed", wait_for(lambda: A.idx is not None and B.idx is not None))
    time.sleep(0.6)
    check("first start sends nothing", A.state["pushed"] == 0 and B.state["pushed"] == 0, (A.state, B.state))
    check("first start skips old relay history", not os.path.exists(os.path.join(roomB, "msgs", "0-OLD-x.json")))

    n1 = "20261204T100000000Z-LAPTOP-aaaa0001.json"
    write(os.path.join(roomA, "msgs", n1), msg("LAPTOP", "hello from the mac"))
    check("message A -> B", wait_for(lambda: os.path.exists(os.path.join(roomB, "msgs", n1))))
    with open(os.path.join(roomA, "msgs", n1), "rb") as f1, open(os.path.join(roomB, "msgs", n1), "rb") as f2:
        check("same bytes", f1.read() == f2.read())
    time.sleep(0.6)
    check("no echo back to A", A.state["applied"] == 0, A.state)

    # session made on B, then deleted (moved to trash) on B
    sdir = os.path.join(roomB, "sessions", "ab12cd34")
    write(os.path.join(sdir, "session.json"), {"id": "ab12cd34", "name": "Relay test"})
    write(os.path.join(sdir, "msgs", "20261204T100001000Z-DESK-bbbb0001.json"), msg("DESK", "in a session"))
    check("session B -> A", wait_for(lambda: os.path.exists(os.path.join(roomA, "sessions", "ab12cd34", "msgs",
                                                                         "20261204T100001000Z-DESK-bbbb0001.json"))))
    write(os.path.join(sdir, "session.json"), {"id": "ab12cd34", "name": "Renamed"})
    check("session.json edit B -> A", wait_for(lambda: "Renamed" in open(os.path.join(roomA, "sessions", "ab12cd34", "session.json")).read()))
    os.makedirs(os.path.join(roomB, "trash"), exist_ok=True)
    shutil.move(sdir, os.path.join(roomB, "trash", "ab12cd34"))
    check("session move reaches A (trash)", wait_for(lambda: os.path.exists(os.path.join(roomA, "trash", "ab12cd34", "session.json"))))
    check("session move reaches A (old place gone)", wait_for(lambda: not os.path.exists(os.path.join(roomA, "sessions", "ab12cd34"))))

    # newer version wins on a mutable file; an older arrival is skipped
    cpath = "control/stop-1.json"
    write(os.path.join(roomA, *cpath.split("/")), {"action": "stop", "agent": "x", "n": 1})
    check("control A -> B", wait_for(lambda: os.path.exists(os.path.join(roomB, *cpath.split("/")))))
    stale = {"v": 1, "op": "put", "path": cpath, "sha": R.sha(b"{}"), "ver": [B.idx["files"][cpath][3] - 1, "zzz"], "machine": "LAPTOP",
             "b": base64.b64encode(b"{}").decode()}
    check("older version skipped", B.apply(stale, "LAPTOP") == "skipped: ours is newer")

    # conflict: same message name, different bytes -> kept ours
    n2 = "20261204T100002000Z-LAPTOP-cccc0001.json"
    write(os.path.join(roomB, "msgs", n2), msg("LAPTOP", "B's copy"))
    time.sleep(0.5)
    before = B.state["refused"]
    write(os.path.join(roomA, "msgs", n2), msg("LAPTOP", "A's different copy"))
    check("conflict refused", wait_for(lambda: B.state["refused"] > before))
    check("conflict kept ours", "B's copy" in open(os.path.join(roomB, "msgs", n2)).read())

    # direct refusals
    body = json.dumps(msg("LAPTOP", "pretending")).encode()
    ev = {"v": 1, "op": "put", "path": "msgs/x-LAPTOP-1.json", "sha": R.sha(body), "ver": [time.time(), "d"],
          "machine": "LAPTOP", "b": base64.b64encode(body).decode()}
    check("message from another machine's device refused", A.apply(dict(ev), "DESK").startswith("refused"))
    ev2 = dict(ev, machine="DESK")
    check("message whose machine field differs refused", A.apply(ev2, "DESK").startswith("refused"))
    check("path escape refused", A.apply(dict(ev, path="../../evil.json"), "LAPTOP") == "refused: path")
    check("status/ refused", A.apply(dict(ev, path="status/DESK.json"), "LAPTOP") == "refused: path")
    check("bad hash refused", A.apply(dict(ev, sha="00" * 32), "LAPTOP").startswith("refused"))
    check("nothing written by refusals", not os.path.exists(os.path.join(roomA, "msgs", "x-LAPTOP-1.json")))

    # a forged box (sealed with another key) through the relay is dropped
    before = A.state["refused"]
    fake = R.Relay(roomB, os.path.join(tmp, "DESK", "local"), "DESK", dict(B.conf, room_key=L.new_room_key().hex()))
    eid = secrets.token_hex(16)
    fbody = json.dumps(msg("DESK", "forged")).encode()
    fake.push(fake.wire(), [(eid, fake.seal_event({"v": 1, "op": "put", "path": "msgs/f-DESK-1.json", "sha": R.sha(fbody),
                                                   "ver": [time.time(), "d"], "machine": "DESK",
                                                   "b": base64.b64encode(fbody).decode()}, eid))])
    check("forged box dropped", wait_for(lambda: A.state["refused"] > before))
    check("forged box wrote nothing", not os.path.exists(os.path.join(roomA, "msgs", "f-DESK-1.json")))

    # a big file stays git-only
    write(os.path.join(roomA, "files", "big.bin"), "x" * (R.MAX_FILE + 1))
    time.sleep(1.0)
    check("file over 1 MB not relayed", not os.path.exists(os.path.join(roomB, "files", "big.bin")))
    check("relay never saw plaintext", all(b"hello from the mac" not in base64.b64decode(e["blob"]) for e in stub.events))

    # ---------------- review of 3c0ccaa (DESK), one test per finding
    now = time.time()

    def put_ev(path, body, machine="DESK", ver=None):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        return {"v": 1, "op": "put", "path": path, "sha": R.sha(body), "ver": ver or [time.time(), "dx"],
                "machine": machine, "b": base64.b64encode(body).decode()}

    # 1: names compare exactly; a lowercase twin is not a machine
    ev = put_ev("msgs/n1-desk-1.json", msg("desk", "twin"), machine="desk")
    check("F1 device named 'desk' refused", A.apply(ev, "desk").startswith("refused"))
    ev = put_ev("msgs/n1-DESK-2.json", msg("desk", "twin"))
    check("F1 line with machine 'desk' from DESK refused", A.apply(ev, "DESK").startswith("refused"))
    import importlib.util
    spec = open(os.path.join(HERE, "server.py")).read()
    check("F1 server.py `here` compares exactly", 'here = str(last.get("machine") or "") == MACHINE' in spec)
    # 2: trailing dot, device names, a name the system would change
    for bad in ("msgs/x-DESK-1.json.", "sessions/ab12cd34/msgs./x.json", "files/NUL", "files/nul.txt", "files/COM1.json",
                "files/LPT9", "files/a ", "files/x-", "msgs/CON.json"):
        check("F2 path refused " + bad, not R.ok_path(bad) and A.apply(put_ev(bad, b"x"), "DESK") == "refused: path")
    # 3: a line is never deleted, outside the trash
    n3 = "20261204T100003000Z-DESK-dddd0001.json"
    write(os.path.join(roomA, "msgs", n3), msg("DESK", "keep me"))
    body3 = open(os.path.join(roomA, "msgs", n3), "rb").read()
    d3 = {"v": 1, "op": "del", "path": "msgs/" + n3, "sha": R.sha(body3), "ver": [time.time(), "dx"], "machine": "DESK"}
    check("F3 delete of a main line refused", A.apply(d3, "DESK").startswith("refused") and os.path.exists(os.path.join(roomA, "msgs", n3)))
    tdir = os.path.join(roomA, "trash", "ee11ee11", "msgs")
    write(os.path.join(tdir, "t.json"), msg("DESK", "in trash"))
    tb = open(os.path.join(tdir, "t.json"), "rb").read()
    A.scan()
    d3t = dict(d3, path="trash/ee11ee11/msgs/t.json", sha=R.sha(tb))
    check("N2 delete of a line inside the trash refused", A.apply(d3t, "DESK").startswith("refused")
          and os.path.exists(os.path.join(tdir, "t.json")))
    d3f = dict(d3, path="trash/ee11ee11/files/a.bin")
    write(os.path.join(roomA, "trash", "ee11ee11", "files", "a.bin"), "attachment")
    d3f["sha"] = R.sha(b'"attachment"')
    A.scan()
    check("N2 delete of an attachment inside the trash refused", A.apply(d3f, "DESK").startswith("refused")
          and os.path.exists(os.path.join(roomA, "trash", "ee11ee11", "files", "a.bin")))
    # N1: a keyword folder in another case is the same folder on Mac and Windows: refused, and classified on lowercase
    os.makedirs(os.path.join(roomA, "sessions", "cc11cc11", "msgs"), exist_ok=True)
    ln = os.path.join(roomA, "sessions", "cc11cc11", "msgs", "20261204T100001000Z-LAPTOP-aaaa0001.json")
    write(ln, msg("LAPTOP", "N1 keep me"))
    A.scan()
    for bad in ("sessions/cc11cc11/MSGS/20261204T100001000Z-LAPTOP-aaaa0001.json", "sessions/cc11cc11/Msgs/new.json",
                "sessions/cc11cc11/FILES/a.bin", "Msgs/x.json", "trash/cc11cc11/msgS/x.json", "Sessions/cc11cc11/session.json"):
        check("N1 path refused " + bad, not R.ok_path(bad) and A.apply(put_ev(bad, msg("DESK", "N1 over")), "DESK") == "refused: path")
    lb = open(ln, "rb").read()
    dn1 = {"v": 1, "op": "del", "path": "sessions/cc11cc11/MSGS/20261204T100001000Z-LAPTOP-aaaa0001.json", "sha": R.sha(lb),
           "ver": [time.time(), "dx"], "machine": "DESK"}
    check("N1 delete through MSGS refused, the line stays", A.apply(dn1, "DESK").startswith("refused")
          and b"N1 keep me" in open(ln, "rb").read())
    check("N1 append_only and is_msg read the lowercase name", R.append_only("sessions/x/MSGS/a.json") and R.is_msg("sessions/x/MSGS/a.json")
          and R.append_only("FILES/a"))
    # N3: nothing older than this machine's index (a replay after a leave, a rejoin or a lost index)
    check("N3 an event from before the index was made is refused",
          A.apply(put_ev("control/n3.json", {"a": 1}, ver=[A.idx["born"] - 400, "dx"]), "DESK").startswith("refused: older"))
    check("N3 a move from before the index was made is refused",
          A.apply({"v": 1, "op": "move", "path": "trash/ee11ee11", "to": "sessions/ee11ee11", "files": {},
                   "ver": [A.idx["born"] - 400, "dx"], "machine": "DESK"}, "DESK").startswith("refused: older"))
    check("N3 a recent event still passes", A.apply(put_ev("control/n3.json", {"a": 2}), "DESK") == "applied")
    # 4: a replayed event id is not applied again; an event older than 30 days is refused
    before_pulled = A.state["pulled"]
    seen_id = next(iter(A.idx["seen"]), None)
    rep = [e for e in stub.events if e["id"] == seen_id]
    if rep:
        with stub.cv:
            stub.events.append(dict(rep[0], seq=len(stub.events) + 1))
            stub.cv.notify_all()
        time.sleep(2.5)
        check("F4 a replayed event id is skipped", A.state["pulled"] == before_pulled, (A.state, before_pulled))
    else:
        check("F4 a replayed event id is skipped (had an applied id)", False, "no applied id on A")
    check("F4 an event older than 30 days refused",
          A.apply(put_ev("control/old.json", {"a": 1}, ver=[now - 31 * 86400, "dx"]), "DESK").startswith("refused: version"))
    # 6: a version far ahead (or not finite) is refused
    for v in (1e18, float("inf"), float("nan"), now + 3600):
        check("F6 version %r refused" % v, A.apply(put_ev("control/f.json", {"a": 1}, ver=[v, "dx"]), "DESK").startswith("refused: version"))
    # 5: one bad event in a batch does not stop the next one, and the batch is not fetched again
    os.makedirs(os.path.join(roomA, "files", "adir"), exist_ok=True)
    bad5 = put_ev("files/boom.bin", b"the write of this one fails")
    good5 = put_ev("msgs/20261204T100005000Z-DESK-eeee0005.json", msg("DESK", "after the bad one"))
    real_write = A._write

    def failing_write(rel, body):   # a disk error, a full disk, a file held open by another program
        if rel == "files/boom.bin":
            raise OSError("simulated write failure")
        return real_write(rel, body)
    A._write = failing_write
    e1, e2 = secrets.token_hex(16), secrets.token_hex(16)
    B.push(B.wire(), [(e1, B.seal_event(bad5, e1)), (e2, B.seal_event(good5, e2))])
    check("F5 the event after a bad one is applied",
          wait_for(lambda: os.path.exists(os.path.join(roomA, "msgs", "20261204T100005000Z-DESK-eeee0005.json"))))
    check("F5 the failed one was counted, not written", not os.path.exists(os.path.join(roomA, "files", "boom.bin")))
    check("F5 a put onto a folder is refused", A.apply(put_ev("files/adir", b"x"), "DESK").startswith("refused")
          and os.path.isdir(os.path.join(roomA, "files", "adir")))
    A._write = real_write
    since5 = A.idx["since"]
    time.sleep(1)
    check("F5 since moved past the batch", A.idx["since"] >= since5 and A.idx["since"] == len(stub.events), (A.idx["since"], len(stub.events)))
    # 7: links are never read, sent or written through
    outside = os.path.join(tmp, "LAPTOP", "local", "tag_secret")
    write(outside, "SECRET-TAG-VALUE")
    file_link = make_link(outside, os.path.join(roomA, "files", "link.txt"), folder=False)
    hard = os.path.join(roomA, "files", "hard.txt")
    os.link(outside, hard)   # a second name for the outside file: Windows makes one without any privilege
    time.sleep(3)
    (check if file_link else skip)("F7 a linked file is not sent", all(b"SECRET-TAG-VALUE" not in base64.b64decode(e["blob"]) for e in stub.events)
          and not os.path.exists(os.path.join(roomB, "files", "link.txt")))
    check("F7 a hard-linked file is not sent", not os.path.exists(os.path.join(roomB, "files", "hard.txt"))
          and "files/hard.txt" not in A.idx["files"])
    if file_link:
        check("F7 a put onto a link is refused", A.apply(put_ev("files/link.txt", b"overwrite"), "DESK").startswith("refused")
              and open(outside).read() == "SECRET-TAG-VALUE")
    check("F7 a put onto a hard link is refused", A.apply(put_ev("files/hard.txt", b"overwrite"), "DESK").startswith("refused")
          and open(outside).read() == "SECRET-TAG-VALUE")
    away = os.path.join(tmp, "away")
    os.makedirs(away)
    os.makedirs(os.path.join(roomA, "sessions"), exist_ok=True)
    os.makedirs(os.path.join(away, "msgs"))
    write(os.path.join(away, "msgs", "20261204T100007000Z-LAPTOP-aaaa0007.json"), msg("LAPTOP", "AWAY-SECRET"))
    kind = make_link(away, os.path.join(roomA, "sessions", "ff00ff00"), folder=True)
    if kind:
        r7 = A.apply(put_ev("sessions/ff00ff00/msgs/x-DESK-1.json", msg("DESK", "escape")), "DESK")
        check("F7 a put through a linked folder (%s) is refused" % kind, r7.startswith("refused")
              and os.listdir(os.path.join(away, "msgs")) == ["20261204T100007000Z-LAPTOP-aaaa0007.json"], r7)
        check("F7 a linked folder (%s) is not walked" % kind, not any(k.startswith("sessions/ff00ff00") for k in A._walk()))
        time.sleep(3)
        check("F7 nothing behind a linked folder (%s) is sent" % kind,
              all(b"AWAY-SECRET" not in base64.b64decode(e["blob"]) for e in stub.events))
    # 10: a file younger than 2 s is not sent yet
    fresh_name = "20261204T100010000Z-LAPTOP-ffff0010.json"
    write(os.path.join(roomA, "msgs", fresh_name), msg("LAPTOP", "fresh"))
    check("F10 a fresh file waits", not any(e["path"].endswith(fresh_name) for e in A.scan()))
    # N4: a file held open for a moment (Windows) is retried, then the event waits for a later pull
    real_replace = os.replace
    flaky = {"n": 0, "always": False}

    def held_replace(a, b):
        if "n4" in str(b) and (flaky["always"] or flaky["n"] < 3):
            flaky["n"] += 1
            raise PermissionError(13, "held by another program", b)
        return real_replace(a, b)
    os.replace = held_replace
    try:
        check("N4 a rename refused 3 times is retried and applied", A.apply(put_ev("control/n4a.json", {"a": 1}), "DESK") == "applied"
              and flaky["n"] == 3)
        flaky["always"] = True
        e4 = secrets.token_hex(16)
        B.push(B.wire(), [(e4, B.seal_event(put_ev("control/n4b.json", {"b": 1}), e4))])
        check("N4 a held file keeps its event for a retry", wait_for(lambda: e4 in A.idx.get("retry", {}))
              and e4 not in A.idx["seen"] and not os.path.exists(os.path.join(roomA, "control", "n4b.json")))
        flaky["always"] = False
        e5 = secrets.token_hex(16)
        B.push(B.wire(), [(e5, B.seal_event(put_ev("control/n4c.json", {"c": 1}), e5))])   # wakes the pull
        check("N4 the held event is applied once the file is free", wait_for(lambda: os.path.exists(os.path.join(roomA, "control", "n4b.json")))
              and e4 in A.idx["seen"] and e4 not in A.idx.get("retry", {}))
    finally:
        os.replace = real_replace
    A.stop()
    B.stop()
    srv.shutdown()

    # 8: what could not be sent is on disk and survives a restart
    roomP, localP = os.path.join(tmp, "P", "room"), os.path.join(tmp, "P", "local")
    for d in ("msgs",):
        os.makedirs(os.path.join(roomP, d))
    os.makedirs(localP)
    confP = dict(B.conf, port=1)   # nothing listens on port 1
    P = R.Relay(roomP, localP, "DESK", confP)
    P.scan()
    write(os.path.join(roomP, "msgs", "p.json"), msg("DESK", "offline"))
    old_fresh, R.FRESH = R.FRESH, 0
    P.start()
    check("F8 unsent changes are kept on disk", wait_for(lambda: os.path.exists(P.pending_path)))
    P.stop()
    time.sleep(0.3)
    check("F8 a restart finds them", len(R.Relay(roomP, localP, "DESK", confP).load_pending()) == 1)
    R.FRESH = old_fresh
    # 9: an answer over the cap is not read
    stub9 = Stub()
    srv9 = serve(stub9)
    big_inv = stub9.invite()
    conf9 = R.enroll({"host": "127.0.0.1", "port": srv9.server_address[1], "pin": R.NO_PIN,
                      "invite": bytes.fromhex(big_inv), "room_key": key}, "LAPTOP")
    w9 = R.Wire("127.0.0.1", srv9.server_address[1], R.NO_PIN, conf9["token"])
    old_cap, R.MAX_ANSWER = R.MAX_ANSWER, 200
    w9.call("POST", "/v1/events", {"id": "a" * 32, "blob": "x" * 500})
    try:
        w9.call("GET", "/v1/events?after=0&wait=0")
        check("F9 an answer over the cap is refused", False)
    except R.RelayError as e:
        check("F9 an answer over the cap is refused", "larger" in str(e), e)
    R.MAX_ANSWER = old_cap
    srv9.shutdown()

    # pinned TLS: right pin connects, wrong pin sends nothing
    if shutil.which("openssl"):
        cert, keyf = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
        r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-keyout", keyf, "-out", cert, "-days", "1", "-subj", "/CN=relay"], capture_output=True)
        if r.returncode == 0:
            import ssl
            stub2 = Stub()
            srv2 = serve(stub2, (cert, keyf))
            der = ssl.PEM_cert_to_DER_cert(open(cert).read())
            pin = hashlib.sha256(der).digest()[:16]
            inv = stub2.invite()
            conf = R.enroll({"host": "127.0.0.1", "port": srv2.server_address[1], "pin": pin,
                             "invite": bytes.fromhex(inv), "room_key": key}, "LAPTOP")
            check("tls with the right pin enrolls", bool(conf["token"]))
            try:
                R.enroll({"host": "127.0.0.1", "port": srv2.server_address[1], "pin": b"\x01" * 16,
                          "invite": bytes.fromhex(stub2.invite()), "room_key": key}, "LAPTOP")
                check("tls wrong pin refused", False)
            except R.RelayError as e:
                check("tls wrong pin refused", "does not match" in str(e), e)
            check("wrong pin sent nothing (invite unused)", len(stub2.invites) == 1, stub2.invites)
            srv2.shutdown()
        else:
            print("skip tls: openssl could not make a certificate")
    try:
        R.Wire("198.51.100.7", 443, R.NO_PIN)
        check("no pin refused away from this computer", False)
    except R.RelayError:
        check("no pin refused away from this computer", True)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n%d of %d passed" % (len(passed), len(passed) + len(failed)))
sys.exit(1 if failed else 0)
