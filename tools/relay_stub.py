"""A stand-in relay with relay/relay.py's wire, in memory, plain http on 127.0.0.1 or TLS with a given cert. Tests only."""
import hashlib
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Stub:
    def __init__(self):
        self.events, self.invites, self.devices = [], {}, {}   # devices: token_sha -> (id, name)
        self.cv = threading.Condition()

    def invite(self):
        inv = secrets.token_bytes(10).hex()
        self.invites[inv] = time.time() + 600
        return inv


def make_handler(stub):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def out(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def who(self):
            a = self.headers.get("Authorization", "")
            if not a.startswith("Bearer "):
                return None
            return stub.devices.get(hashlib.sha256(a[7:].encode()).hexdigest())

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_POST(self):
            if self.path == "/v1/enroll":
                b = self.body()
                if stub.invites.pop(b.get("invite"), 0) < time.time():
                    return self.out(403, {"problem": "invite unknown, used or expired"})
                tok, did = secrets.token_hex(24), "d" + secrets.token_hex(4)
                stub.devices[hashlib.sha256(tok.encode()).hexdigest()] = (did, b.get("device"))
                return self.out(200, {"device_id": did, "token": tok})
            me = self.who()
            if not me:
                return self.out(401, {"problem": "no token"})
            b = self.body()
            if self.path == "/v1/invites":
                return self.out(200, {"invite": stub.invite(), "expires": time.time() + 600})
            if self.path == "/v1/events":
                with stub.cv:
                    for e in stub.events:
                        if e["id"] == b["id"]:
                            return self.out(200 if e["blob"] == b["blob"] else 409, {"seq": e["seq"]})
                    seq = len(stub.events) + 1
                    stub.events.append({"seq": seq, "id": b["id"], "from": me[0], "from_name": me[1], "blob": b["blob"]})
                    stub.cv.notify_all()
                return self.out(200, {"seq": seq})
            return self.out(404, {})

        def do_GET(self):
            me = self.who()
            if not me:
                return self.out(401, {"problem": "no token"})
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            after, wait = int(q["after"][0]), int(q["wait"][0])
            with stub.cv:
                if after < 0:
                    return self.out(200, {"events": [], "next": len(stub.events)})
                end = time.time() + wait
                while len(stub.events) <= after and time.time() < end:
                    stub.cv.wait(end - time.time())
                evs = stub.events[after:]
            return self.out(200, {"events": evs, "next": after + len(evs)})
    return H


def serve(stub, tls=None):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(stub))
    if tls:
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*tls)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


