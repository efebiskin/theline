"""A stand-in phone for The Line's phone bridge (1.3.0). It holds ONLY what a phone holds: the phone key and its own
relay token from the pairing payload. Never the room key. Tests use the FakePhone class; by hand:

  python3 tools/fake_phone.py pair  --state DIR    reads the pairing payload from stdin, enrolls, keeps key + token in DIR
  python3 tools/fake_phone.py pull  --state DIR    prints what the phone room holds for the phone, opened
  python3 tools/fake_phone.py say   --state DIR SID TEXT [--ask ID ...]
  python3 tools/fake_phone.py stop  --state DIR SID

DIR is the phone's own storage (a temp folder): never under room/, never in git. Nothing is logged.
"""
import argparse
import json
import os
import secrets
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import phone_bridge as P  # noqa: E402
import relay_sync         # noqa: E402


class FakePhone:
    def __init__(self, payload=None, saved=None):
        if saved:
            self.d = dict(saved)
        else:
            self.d = P.parse_payload(payload)
        self.keys = P.derive(bytes.fromhex(self.d["key"]))

    def wire(self):
        return relay_sync.Wire(self.d["host"], self.d["port"], bytes.fromhex(self.d["pin"]), self.d.get("token"))

    def enroll(self, name="PHONE"):
        w = self.wire()
        try:
            ans = w.call("POST", "/v1/enroll", {"invite": self.d["invite"], "device": name})
        finally:
            w.close()
        self.d["token"], self.d["device_id"] = ans["token"], ans["device_id"]
        self.d.pop("invite", None)
        return self

    def raw(self, after=0, wait=0):
        """The phone room's events after seq `after`, as the relay hands them (sealed)."""
        w = self.wire()
        try:
            return w.call("GET", "/v1/events?after=%d&wait=%d" % (after, wait), timeout=wait + 15).get("events") or []
        finally:
            w.close()

    def pull(self, after=0):
        """[(seq, opened event or None, item)] for everything after seq `after`, own events left out. None = a box that
        does not open as an event from the computer."""
        out = []
        for it in self.raw(after):
            if it.get("from") == self.d.get("device_id"):
                continue
            try:
                ev = P.open_box(self.keys, "out", it)
            except Exception:
                ev = None
            out.append((it["seq"], ev, it))
        return out

    def send(self, obj, keys=None, direction="in", eid=None):
        """Seal obj (default: with the phone key, for the computer) and post it. Returns the relay's answer."""
        eid = eid or secrets.token_hex(16)
        blob = P.seal(keys or self.keys, direction, eid, self.d["device_id"], obj)
        return self.post_blob(eid, blob)

    def post_blob(self, eid, blob):
        w = self.wire()
        try:
            return w.call("POST", "/v1/events", {"id": eid, "blob": blob})
        finally:
            w.close()

    def say(self, sid, text, ask=None, ts=None, eid=None, pid=None):
        """eid: the event id to use (32 hex), so a test can look for the ack and the line that name it.
        pid (1.5.1): the line's own id (16 hex), the same on every try of one line."""
        obj = {"v": 1, "kind": "say", "sid": sid, "text": text, "ts": time.time() if ts is None else ts}
        if ask is not None:
            obj["ask"] = list(ask)
        if pid is not None:
            obj["pid"] = pid
        return self.send(obj, eid=eid)

    def stop(self, sid, eid=None):
        return self.send({"v": 1, "kind": "stop", "sid": sid, "ts": time.time()}, eid=eid)


def main(argv=None):
    a = argparse.ArgumentParser(prog="fake_phone.py")
    a.add_argument("cmd", choices=("pair", "pull", "say", "stop"))
    a.add_argument("--state", required=True, help="the phone's own folder (temp): key and token live here")
    a.add_argument("rest", nargs="*")
    a.add_argument("--ask", action="append", default=[])
    o = a.parse_args(argv)
    path = os.path.join(o.state, "phone.json")
    if o.cmd == "pair":
        ph = FakePhone(sys.stdin.read().strip()).enroll()
        os.makedirs(o.state, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(ph.d, f)
        print("paired")
        return 0
    with open(path, encoding="utf-8") as f:
        ph = FakePhone(saved=json.load(f))
    if o.cmd == "pull":
        for seq, ev, _ in ph.pull():
            print(seq, json.dumps(ev, ensure_ascii=False) if ev is not None else "(a box that does not open)")
    elif o.cmd == "say":
        print(ph.say(o.rest[0], " ".join(o.rest[1:]), o.ask or None))
    else:
        print(ph.stop(o.rest[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
