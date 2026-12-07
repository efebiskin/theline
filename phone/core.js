/* The Line phone page: the protocol and the crypto (no DOM). Runs in a browser (WebCrypto, IndexedDB through a store)
   and in Node >= 18 (globalThis.crypto.subtle) for tests. The computer's side is phone_bridge.py; docs/PHONE.md and
   docs/PHONE_CLIENT.md say the rules in words.

   Two interfaces, so a native shell can swap them:
     transport.call(method, path, body, {token, timeoutMs, signal, relay, pin}) -> Promise<json object>
         throws an Error with .status (HTTP code) and .body for an HTTP error, .network = true when the relay could not
         be reached, .aborted = true when signal fired. relay and pin come from the pairing payload.
     store.get(key) -> Promise<value|undefined>, store.set(key, value) -> Promise, store.delete(key) -> Promise
         values are structured-clone data plus one CryptoKey (the non-extractable "enc" key).
*/
(function (root) {
  "use strict";

  var C = root.crypto && root.crypto.subtle ? root.crypto : null;
  var enc8 = new TextEncoder(), dec8 = new TextDecoder("utf-8", { fatal: true });

  var MARKER = "LINEPHONE1-";
  var SALT = "the-line/phone/v1";
  var SID_OK = /^(main|[0-9a-f]{8})$/;
  var AID_OK = /^[A-Za-z0-9_]{1,32}$/;
  var EVENT_ID = /^[0-9a-f]{32}$/;
  var MAX_TEXT = 2000000;       // UTF-8 bytes of one say (the computer's typed-line cap)
  var MAX_ASK = 20;
  var KEEP_LINES = 500;         // per session, on the phone
  var RATE = 20, RATE_WINDOW = 60000;
  var MATCH_MS = 120000;        // a say comes back as a line within this (when it carries no "re")
  var LATE_MS = 30000;          // a say without its line after this: "Not delivered yet"
  var WAIT = 25;                // long poll, seconds

  // ---------------------------------------------------------------- bytes

  function hex(b) {
    var s = "";
    for (var i = 0; i < b.length; i++) s += (b[i] < 16 ? "0" : "") + b[i].toString(16);
    return s;
  }
  function unhex(s) {
    if (typeof s !== "string" || s.length % 2 || /[^0-9a-f]/.test(s)) throw new Error("not hex");
    var b = new Uint8Array(s.length / 2);
    for (var i = 0; i < b.length; i++) b[i] = parseInt(s.substr(i * 2, 2), 16);
    return b;
  }
  function b64(bytes) {
    var s = "", CH = 0x8000;
    for (var i = 0; i < bytes.length; i += CH) s += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
    return btoa(s);
  }
  function unb64(s) {
    if (typeof s !== "string" || !/^[A-Za-z0-9+/]*={0,2}$/.test(s) || s.length % 4) throw new Error("not base64");
    var bin = atob(s), b = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) b[i] = bin.charCodeAt(i);
    return b;
  }
  function unb64url(s) {
    s = s.replace(/-/g, "+").replace(/_/g, "/");
    while (s.length % 4) s += "=";
    return unb64(s);
  }
  function randomHex(n) {
    var b = new Uint8Array(n);
    C.getRandomValues(b);
    return hex(b);
  }
  function utf8len(s) { return enc8.encode(s).length; }

  // ---------------------------------------------------------------- keys and boxes

  function hkdfBase(ikm) {
    return C.subtle.importKey("raw", ikm, "HKDF", false, ["deriveBits", "deriveKey"]);
  }
  function hkdfParams(info) {
    return { name: "HKDF", hash: "SHA-256", salt: enc8.encode(SALT), info: enc8.encode(info) };
  }
  /** RFC 5869 HKDF-SHA256 bytes, salt "the-line/phone/v1" (tests compare it with linecrypt.hkdf). */
  function hkdfBytes(ikm, info, length) {
    return hkdfBase(ikm).then(function (k) { return C.subtle.deriveBits(hkdfParams(info), k, length * 8); })
      .then(function (bits) { return new Uint8Array(bits); });
  }
  /** {enc: non-extractable AES-GCM CryptoKey, roomId: 32 hex} from the 32-byte phone key. */
  function deriveKeys(phoneKey) {
    var base;
    return hkdfBase(phoneKey).then(function (k) {
      base = k;
      return C.subtle.deriveKey(hkdfParams("enc"), base, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
    }).then(function (encKey) {
      return C.subtle.deriveBits(hkdfParams("room-id"), base, 128).then(function (bits) {
        return { enc: encKey, roomId: hex(new Uint8Array(bits)) };
      });
    });
  }
  function aad(roomId, direction, eventId, sender) {
    return enc8.encode("the-line-phone|" + direction + "|" + roomId + "|" + eventId + "|" + sender);
  }
  /** base64 of nonce(12) || AES-256-GCM(ciphertext || tag(16)) of the JSON of obj. */
  function seal(keys, direction, eventId, sender, obj) {
    var nonce = new Uint8Array(12);
    C.getRandomValues(nonce);
    var data = enc8.encode(JSON.stringify(obj));
    return C.subtle.encrypt({ name: "AES-GCM", iv: nonce, additionalData: aad(keys.roomId, direction, eventId, sender), tagLength: 128 },
      keys.enc, data).then(function (ct) {
      var box = new Uint8Array(12 + ct.byteLength);
      box.set(nonce, 0);
      box.set(new Uint8Array(ct), 12);
      return b64(box);
    });
  }
  /** The object inside a relay item's box, sealed for `direction`; rejects when it does not open. */
  function openBox(keys, direction, item) {
    return Promise.resolve().then(function () {
      var box = unb64(String(item.blob || ""));
      if (box.length < 28) throw new Error("box too short");
      return C.subtle.decrypt({ name: "AES-GCM", iv: box.subarray(0, 12),
        additionalData: aad(keys.roomId, direction, String(item.id || ""), String(item.from || "")), tagLength: 128 },
        keys.enc, box.subarray(12));
    }).then(function (pt) { return JSON.parse(dec8.decode(new Uint8Array(pt))); });
  }

  // ---------------------------------------------------------------- pairing payload

  function PairError(code, message) {
    var e = new Error(message || code);
    e.code = code;
    return e;
  }
  var PAIR_WORDS = {
    not_code: "That is not a pairing code from The Line. Copy the whole code from the computer (Settings, 05 Sync, Phone).",
    used: "This code was already used or has run out. Make a new one on the computer: Settings, 05 Sync, Phone, Pair again.",
    unreachable: "The relay could not be reached. Check the connection and try again.",
    busy: "The relay is busy with too many tries from here. Wait a few minutes and try again.",
    refused: "The relay did not take this code. Make a new one on the computer and try again.",
    paired: "This phone is already paired. Forget this computer first (Settings).",
  };

  // 1.5.0: the computer's refusal words (phone_bridge._refuse's fixed set) in plain words. Only these are ever shown:
  // a "why" that is not in the set shows the last line, never the text that came over the wire.
  var REFUSAL_WORDS = {
    sid: "That session is not shared with the phone (any more).",
    session: "That session is archived or gone on the computer.",
    stale: "The line was over an hour old when the computer got it, or this phone's clock is more than 5 minutes off.",
    rate: "The computer took 20 commands in the last minute. Wait a moment.",
    too_big: "The line is too long for the computer.",
    stopped: "The phone was being removed or paired again on the computer.",
    not_applied: "The computer could not apply it.",
    bad: "The computer did not understand it. The phone page and the computer may be different versions.",
    unknown: "The computer did not understand it. The phone page and the computer may be different versions.",
  };
  function refusalWords(why) {
    return (typeof why === "string" && Object.prototype.hasOwnProperty.call(REFUSAL_WORDS, why)) ? REFUSAL_WORDS[why]
      : "The computer refused it and gave no reason this page knows.";
  }

  /** The payload object from any text holding "LINEPHONE1-..." (bare, theline://pair/..., broken across lines).
      Throws PairError("not_code"). Adds host and port like phone_bridge.parse_payload. */
  function parsePayload(text) {
    var s = String(text == null ? "" : text).replace(/\s+/g, "");
    var at = s.indexOf(MARKER);
    if (at < 0) throw PairError("not_code");
    var m = /^[A-Za-z0-9_-]+/.exec(s.slice(at + MARKER.length));
    if (!m) throw PairError("not_code");
    var d;
    try { d = JSON.parse(dec8.decode(unb64url(m[0]))); } catch (e) { throw PairError("not_code"); }
    if (!d || typeof d !== "object" || Array.isArray(d) || typeof d.relay !== "string") throw PairError("not_code");
    var u;
    try { u = new URL(d.relay); } catch (e) { throw PairError("not_code"); }
    if (u.protocol !== "https:" && u.protocol !== "http:") throw PairError("not_code");
    d.host = u.hostname.replace(/^\[|\]$/g, "").toLowerCase();
    d.port = u.port ? parseInt(u.port, 10) : (u.protocol === "https:" ? 443 : 80);
    return d;
  }
  /** parsePayload plus the checks a phone needs before it spends the invite. */
  function checkPayload(d, now) {
    if (d.v !== 1 || typeof d.key !== "string" || !/^[0-9a-f]{64}$/.test(d.key) || typeof d.invite !== "string"
        || !/^[0-9a-f]{20}$/.test(d.invite) || typeof d.phone_room !== "string" || !/^[0-9a-f]{32}$/.test(d.phone_room)
        || typeof d.pin !== "string" || !/^[0-9a-f]*$/.test(d.pin)) throw PairError("not_code");
    if (typeof d.expires === "number" && isFinite(d.expires) && d.expires * 1000 < now) throw PairError("used");
    return d;
  }

  // ---------------------------------------------------------------- the two commands (exactly these keys)

  /** pid (1.5.1): this line's own id, 16 hex characters, the same on every try of it. The computer posts a pid once:
      a Retry of a line whose first try was only slow is answered ok and not posted a second time. */
  function makeSay(sid, text, ask, nowMs, pid) {
    var o = { v: 1, kind: "say", sid: sid, text: text, ts: nowMs / 1000 };
    if (ask && ask.length) o.ask = ask.slice();
    if (pid) o.pid = pid;
    return o;
  }
  function makeStop(sid, nowMs) {
    return { v: 1, kind: "stop", sid: sid, ts: nowMs / 1000 };
  }

  // ---------------------------------------------------------------- default store / transport

  function MemoryStore() {
    var m = new Map();
    return {
      get: function (k) { return Promise.resolve(m.get(k)); },
      set: function (k, v) { m.set(k, v); return Promise.resolve(); },
      delete: function (k) { m.delete(k); return Promise.resolve(); },
      _map: m,
    };
  }

  function IdbStore(name) {
    name = name || "the-line-phone";
    var dbp = null;
    function db() {
      if (!dbp) {
        dbp = new Promise(function (res, rej) {
          var r = root.indexedDB.open(name, 1);
          r.onupgradeneeded = function () { r.result.createObjectStore("kv"); };
          r.onsuccess = function () { res(r.result); };
          r.onerror = function () { rej(r.error); };
        });
      }
      return dbp;
    }
    function tx(mode, fn) {
      return db().then(function (d) {
        return new Promise(function (res, rej) {
          var t = d.transaction("kv", mode), st = t.objectStore("kv"), out;
          var r = fn(st);
          if (r) r.onsuccess = function () { out = r.result; };
          t.oncomplete = function () { res(out); };
          t.onerror = t.onabort = function () { rej(t.error); };
        });
      });
    }
    return {
      get: function (k) { return tx("readonly", function (s) { return s.get(k); }); },
      set: function (k, v) { return tx("readwrite", function (s) { return s.put(v, k); }); },
      delete: function (k) { return tx("readwrite", function (s) { return s.delete(k); }); },
    };
  }

  /** fetch to `base` + path (base "" = this page's own origin). A plain web page is served next to the relay's /v1
      (same origin); a native shell gives its own transport that goes to opts.relay with the pinned certificate. */
  function FetchTransport(base) {
    base = base || "";
    return {
      call: function (method, path, body, opts) {
        opts = opts || {};
        var ctl = new AbortController(), timer = null, outer = opts.signal;
        var onAbort = function () { ctl.abort(); };
        if (outer) { if (outer.aborted) ctl.abort(); else outer.addEventListener("abort", onAbort); }
        if (opts.timeoutMs) timer = setTimeout(function () { ctl.abort(); }, opts.timeoutMs);
        var h = { "Accept": "application/json" };
        if (body != null) h["Content-Type"] = "application/json";
        if (opts.token) h["Authorization"] = "Bearer " + opts.token;
        return fetch(base + path, { method: method, headers: h, body: body != null ? JSON.stringify(body) : undefined,
          signal: ctl.signal, cache: "no-store", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer" })
          .then(function (r) {
            return r.text().then(function (t) {
              var j = null;
              try { j = t ? JSON.parse(t) : {}; } catch (e) { j = null; }
              if (!r.ok) { var e = new Error("HTTP " + r.status); e.status = r.status; e.body = j; throw e; }
              if (!j || typeof j !== "object") { var e2 = new Error("not JSON"); e2.network = true; throw e2; }
              return j;
            });
          }, function (err) {
            var e = new Error(outer && outer.aborted ? "aborted" : "network");
            if (outer && outer.aborted) e.aborted = true; else e.network = true;
            throw e;
          })
          .finally(function () { if (timer) clearTimeout(timer); if (outer) outer.removeEventListener("abort", onAbort); });
      },
    };
  }

  // ---------------------------------------------------------------- the engine

  function clone(x) { return x == null ? x : JSON.parse(JSON.stringify(x)); }
  function str(x, n) { return typeof x === "string" ? x.slice(0, n) : ""; }

  /** One paired computer. opts: {transport, store, now?: () => ms, onChange?: (what) => void, sleep?: (ms, signal) => Promise}.
      Everything the UI shows comes from here; nothing here touches the DOM. */
  function Engine(opts) {
    this.transport = opts.transport;
    this.store = opts.store;
    this.now = opts.now || function () { return Date.now(); };
    this.onChange = opts.onChange || function () {};
    this.sleep = opts.sleep || function (ms, signal) {
      return new Promise(function (res) {
        var t = setTimeout(res, ms);
        if (signal) signal.addEventListener("abort", function () { clearTimeout(t); res(); }, { once: true });
      });
    };
    this.reset();
  }
  Engine.prototype.reset = function () {
    this.conf = null;          // {relay, pin, room, roomId, deviceId, token, pairedAt}
    this.keys = null;          // {enc: CryptoKey, roomId}
    this.after = 0;
    this.lines = {};           // sid -> [line]
    this.meta = { sids: [], s: {}, owner: "" };   // s: sid -> {name, shared, ever, archived, ask, answering, unread}
    this.lastState = null;
    this.counts = { received: 0, unopened: 0, ignored: 0 };
    this.outbox = [];          // [{pid, sid, text, ask, ids: [event ids], sentAt, status: pending|delivered|failed|refused, why}]
    this.recent = [];
    this.status = "off";       // off | connecting | connected | reconnecting
    this.ended = null;         // null | "removed" | "revoked" | "forgotten"
    this.running = false;
    this.paused = false;
    this.ctl = null;
    this.viewing = null;
    this.q = Promise.resolve();
  };
  /** Runs fn after every earlier locked step: ingest, outbox writes and read marks never interleave. */
  Engine.prototype.locked = function (fn) {
    var r = this.q.then(fn);
    this.q = r.catch(function () {});
    return r;
  };

  Engine.prototype.load = function () {
    var self = this, st = this.store;
    return st.get("conf").then(function (conf) {
      if (!conf || !conf.enc || !conf.token) return false;
      self.conf = { relay: conf.relay, pin: conf.pin, room: conf.room, roomId: conf.roomId, deviceId: conf.deviceId,
        token: conf.token, pairedAt: conf.pairedAt };
      self.keys = { enc: conf.enc, roomId: conf.roomId };
      return Promise.all([st.get("cursor"), st.get("meta"), st.get("state"), st.get("counts"), st.get("outbox")]).then(function (r) {
        self.after = typeof r[0] === "number" ? r[0] : 0;
        if (r[1] && r[1].s) self.meta = r[1];
        self.lastState = r[2] || null;
        if (r[3]) self.counts = r[3];
        self.outbox = Array.isArray(r[4]) ? r[4] : [];
        return Promise.all(self.meta.sids.map(function (sid) {
          return st.get("lines:" + sid).then(function (l) { self.lines[sid] = Array.isArray(l) ? l : []; });
        }));
      }).then(function () { return true; });
    });
  };

  Engine.prototype.call = function (method, path, body, extra) {
    var o = { token: this.conf && this.conf.token, relay: this.conf && this.conf.relay, pin: this.conf && this.conf.pin };
    for (var k in (extra || {})) o[k] = extra[k];
    return this.transport.call(method, path, body, o);
  };

  /** Pair with the text holding a pairing code. Resolves when paired and stored; rejects with PairError. The raw key
      and the text are dropped here: only the non-extractable CryptoKey and the token are kept. */
  Engine.prototype.pair = function (text) {
    var self = this, d, raw, keys;
    if (this.conf) return Promise.reject(PairError("paired"));
    return Promise.resolve().then(function () {
      d = checkPayload(parsePayload(text), self.now());
      text = null;
      raw = unhex(d.key);
      return deriveKeys(raw);
    }).then(function (k) {
      raw.fill(0);
      keys = k;
      if (k.roomId !== d.phone_room) throw PairError("not_code");
      return self.transport.call("POST", "/v1/enroll", { invite: d.invite, device: "PHONE" }, { relay: d.relay, pin: d.pin, timeoutMs: 20000 })
        .catch(function (e) {
          if (e && e.code) throw e;
          if (e && e.status === 401) throw PairError("used");
          if (e && e.status === 429) throw PairError("busy");
          if (e && e.status) throw PairError("refused");
          throw PairError("unreachable");
        });
    }).then(function (ans) {
      if (!ans || typeof ans.token !== "string" || typeof ans.device_id !== "string" || !ans.token) throw PairError("refused");
      var conf = { relay: d.relay, pin: d.pin, room: String(ans.room || d.room || ""), roomId: keys.roomId,
        deviceId: ans.device_id, token: ans.token, pairedAt: self.now(), enc: keys.enc };
      d = null;
      self.reset();
      return Promise.all([self.store.set("cursor", 0), self.store.set("meta", self.meta), self.store.set("counts", self.counts),
        self.store.set("outbox", [])]).then(function () { return self.store.set("conf", conf); }).then(function () {
        self.conf = { relay: conf.relay, pin: conf.pin, room: conf.room, roomId: conf.roomId, deviceId: conf.deviceId,
          token: conf.token, pairedAt: conf.pairedAt };
        self.keys = { enc: conf.enc, roomId: conf.roomId };
        self.onChange("paired");
      });
    });
  };

  /** Deletes everything this phone stored for the computer. */
  Engine.prototype.wipe = function () {
    var st = this.store, sids = (this.meta && this.meta.sids) || [];
    var keys = ["conf", "cursor", "meta", "state", "counts", "outbox"].concat(sids.map(function (s) { return "lines:" + s; }));
    return st.delete("conf").then(function () {   // first: a wipe cut short still leaves the phone unpaired
      return Promise.all(keys.map(function (k) { return st.delete(k); }));
    });
  };
  /** Removed, revoked or forgotten: stop, then delete everything stored (after any locked step in progress, so no
      write lands after the wipe). inLock: the caller already holds the lock (ingest). */
  Engine.prototype.end = function (why, inLock) {
    var self = this;
    if (!this.conf) return this.q;
    this.halt();
    this.conf = null;   // every later write is skipped from here on
    this.ended = why;
    var go = function () {
      return self.wipe().then(function () {
        self.reset();
        self.ended = why;
        self.onChange("ended");
      });
    };
    return inLock ? go() : this.locked(go);
  };
  Engine.prototype.forget = function () { return this.end("forgotten"); };

  // ---- in: one relay answer

  Engine.prototype.validLine = function (ev) {
    if (!SID_OK.test(String(ev.sid)) || typeof ev.text !== "string" || typeof ev.id !== "string") return null;
    var l = { sid: ev.sid, id: ev.id.slice(0, 64), author: str(ev.author, 60), ts: str(ev.ts, 40), text: ev.text };
    if (typeof ev.model === "string" && ev.model) l.model = ev.model.slice(0, 100);
    if (typeof ev.human === "boolean") l.human = ev.human;
    if (ev.via === "phone") l.via = "phone";
    if (typeof ev.re === "string" && EVENT_ID.test(ev.re)) l.re = ev.re;
    return l;
  };

  /** Applies one GET /v1/events answer. Persist before advance: the lines, state, counts and outbox are written
      first, then the cursor, and only then does this.after move. Resolves "ok" or "ended". */
  Engine.prototype.ingest = function (ans) {
    var self = this;
    return this.locked(function () { return self.ingestNow(ans); });
  };
  Engine.prototype.ingestNow = function (ans) {
    var self = this;
    if (!this.conf) return Promise.resolve("ended");
    var events = ans && Array.isArray(ans.events) ? ans.events : [];
    var lines = {}, touched = {}, meta = clone(this.meta), counts = clone(this.counts), outbox = clone(this.outbox);
    var state = this.lastState, ended = null, last = this.after;
    function linesOf(sid) {
      if (!touched[sid]) { touched[sid] = true; lines[sid] = (self.lines[sid] || []).slice(); }
      return lines[sid];
    }
    function metaOf(sid) {
      if (!meta.s[sid]) { meta.s[sid] = { name: sid === "main" ? "Main" : sid, shared: false, ever: false, archived: false, ask: [], answering: [], unread: false }; meta.sids.push(sid); }
      return meta.s[sid];
    }
    var chain = Promise.resolve();
    events.forEach(function (item) {
      chain = chain.then(function () {
        if (ended || !item || typeof item !== "object") return;
        if (typeof item.seq === "number" && item.seq > last) last = item.seq;
        if (String(item.from) === self.conf.deviceId) return;   // our own say / stop
        return openBox(self.keys, "out", item).then(function (ev) {
          counts.received++;
          if (!ev || typeof ev !== "object" || ev.v !== 1) { counts.ignored++; return; }
          if (ev.kind === "removed") { ended = "removed"; return; }
          if (ev.kind === "line") {
            var l = self.validLine(ev);
            if (!l) { counts.ignored++; return; }
            var arr = linesOf(l.sid);
            for (var i = 0; i < arr.length; i++) if (arr[i].id === l.id) return;   // dedupe by sid + id
            l.at = self.now();
            // a say of ours coming back: by re. A computer before 1.5.0 sends neither re nor human: for it alone,
            // same sid + same text within 2 minutes. (1.5.0 always sends human, and re on every phone line, so a line
            // typed on the computer with the same words is never taken for ours.)
            for (var j = 0; j < outbox.length; j++) {
              var p = outbox[j];
              var hit = l.re ? p.ids.indexOf(l.re) >= 0
                : (l.human === undefined && p.sid === l.sid && p.text.trim() === l.text.trim() && Math.abs(l.at - p.sentAt) <= MATCH_MS);
              if (hit) { l.mine = true; if (l.author) meta.owner = l.author; outbox.splice(j, 1); break; }
            }
            arr.push(l);
            if (arr.length > KEEP_LINES) arr.splice(0, arr.length - KEEP_LINES);
            var m = metaOf(l.sid);
            if (self.viewing !== l.sid && !l.mine) m.unread = true;
            return;
          }
          if (ev.kind === "state") {
            if (!Array.isArray(ev.sessions)) { counts.ignored++; return; }
            // the newest by the computer's own ts wins, never the newest arrival: a relay can hand an old sealed
            // state out again, and it opens (same key). A state without a numeric ts is never taken.
            if (typeof ev.ts !== "number" || !isFinite(ev.ts)) { counts.ignored++; return; }
            if (state && typeof state.ts === "number" && ev.ts < state.ts) return;
            state = { ts: ev.ts, ask_claude: ev.ask_claude === true };
            var listed = {};
            ev.sessions.forEach(function (s) {
              if (!s || !SID_OK.test(String(s.sid))) return;
              listed[s.sid] = true;
              var m2 = metaOf(s.sid);
              m2.name = str(s.name, 120) || s.sid;
              m2.shared = true; m2.ever = true; m2.archived = s.archived === true;
              m2.ask = (Array.isArray(s.ask) ? s.ask : []).filter(function (a) { return a && AID_OK.test(String(a.id)); })
                .slice(0, MAX_ASK).map(function (a) { return { id: a.id, name: str(a.name, 60) || a.id, local: a.local === true }; });
              m2.answering = (Array.isArray(s.answering) ? s.answering : []).filter(function (n) { return typeof n === "string"; })
                .map(function (n) { return n.slice(0, 60); });
            });
            meta.sids.forEach(function (sid) {
              if (!listed[sid]) { var m3 = meta.s[sid]; m3.shared = false; m3.answering = []; m3.ask = []; }
            });
            return;
          }
          if (ev.kind === "ack") {   // 1.5.0: the computer's answer to one command of ours (re = its event id)
            if (typeof ev.re !== "string" || typeof ev.ok !== "boolean") { counts.ignored++; return; }
            for (var k = 0; k < outbox.length; k++) {
              if (outbox[k].ids.indexOf(ev.re) < 0) continue;
              // ok: the computer has the line, whatever this page thought of that try (its line follows, with re).
              // not ok: only the newest try counts (a retry is a new event id), and never after an ok.
              if (ev.ok) { outbox[k].status = "delivered"; delete outbox[k].why; }
              else if (outbox[k].status !== "delivered" && outbox[k].ids[outbox[k].ids.length - 1] === ev.re) {
                outbox[k].status = "refused"; outbox[k].why = refusalWords(ev.why);
              }
              return;
            }
            if (!ev.ok) meta.notice = { at: self.now(), text: "The computer refused a command. " + refusalWords(ev.why) };
            return;
          }
          counts.ignored++;
        }, function () { counts.unopened++; });   // a box that does not open: counted, never shown
      });
    });
    return chain.then(function () {
      if (ended) return self.end(ended, true).then(function () { return "ended"; });
      var next = typeof ans.next === "number" && ans.next >= 0 ? Math.max(ans.next, last) : last;
      if (!self.conf) return "ended";
      if (self.viewing && meta.s[self.viewing]) meta.s[self.viewing].unread = false;
      var writes = Object.keys(touched).map(function (sid) { return self.store.set("lines:" + sid, lines[sid]); });
      writes.push(self.store.set("meta", meta), self.store.set("counts", counts), self.store.set("outbox", outbox));
      if (state !== self.lastState) writes.push(self.store.set("state", state));
      return Promise.all(writes).then(function () {
        if (!self.conf) return "ended";
        return self.store.set("cursor", next);
      }).then(function (r) {
        if (r === "ended" || !self.conf) return "ended";
        Object.keys(touched).forEach(function (sid) { self.lines[sid] = lines[sid]; });
        self.meta = meta; self.counts = counts; self.outbox = outbox; self.lastState = state;
        self.after = next;
        if (events.length) self.onChange("events");
        return "ok";
      });
    });
  };

  // ---- the long poll

  /** One GET /v1/events. wait 0 answers at once (the first call after a start or a failure, so "connected" shows
      without sitting through a long poll). */
  Engine.prototype.pollOnce = function (signal, wait) {
    var self = this;
    wait = wait == null ? WAIT : wait;
    return this.call("GET", "/v1/events?after=" + this.after + "&wait=" + wait, null, { timeoutMs: (wait + 15) * 1000, signal: signal })
      .then(function (ans) { return self.ingest(ans); });
  };
  Engine.prototype.setStatus = function (s) {
    if (this.status !== s) { this.status = s; this.onChange("status"); }
  };
  Engine.prototype.start = function () {
    if (this.running || !this.conf) return;
    this.running = true;
    this.loop();
  };
  Engine.prototype.loop = function () {
    var self = this, backoff = 2000, quick = true;
    // 1.5.1: one chain of polls at most. Each loop() takes a new number; a chain with an older number ends at its
    // next step. Without it, resume() (or halt() then start()) while the old chain was still writing what it had
    // pulled, or before its aborted poll had come back, left two long polls running for good.
    var gen = self.gen = (self.gen || 0) + 1;
    self.setStatus("connecting");
    function step() {
      if (!self.running || gen !== self.gen) return;
      if (self.paused) { self.setStatus("paused"); return; }   // resume() calls loop() again
      self.ctl = new AbortController();
      var ctl = self.ctl;
      var wait = quick ? 0 : WAIT;
      quick = false;
      self.pollOnce(ctl.signal, wait).then(function (r) {
        backoff = 2000;
        if (r === "ended" || gen !== self.gen) return;
        self.setStatus("connected");
        step();
      }, function (e) {
        if (!self.running) return;
        if (e && (e.status === 401 || e.status === 403)) { self.end("revoked"); return; }   // true for any chain
        if (gen !== self.gen) return;
        if (e && e.aborted && self.paused) { step(); return; }
        self.setStatus("reconnecting");
        quick = true;
        var wait = backoff;
        backoff = Math.min(backoff * 2, 60000);
        self.sleep(wait, ctl.signal).then(step);
      });
    }
    step();
  };
  Engine.prototype.halt = function () {
    this.running = false;
    if (this.ctl) this.ctl.abort();
    this.setStatus("off");
  };
  Engine.prototype.pause = function () {
    if (this.paused) return;
    this.paused = true;
    if (this.ctl) this.ctl.abort();
  };
  Engine.prototype.resume = function () {
    if (!this.paused) return;
    this.paused = false;
    if (this.running) this.loop();
  };

  // ---- out

  Engine.prototype.rateOk = function () {
    var now = this.now();
    this.recent = this.recent.filter(function (t) { return now - t < RATE_WINDOW; });
    if (this.recent.length >= RATE) return false;
    this.recent.push(now);
    return true;
  };
  Engine.prototype.canWrite = function (sid) {
    var m = this.meta.s[sid];
    return !!(m && m.shared && !m.archived);
  };
  Engine.prototype.post = function (obj) {
    var self = this, eid = randomHex(16);
    return seal(this.keys, "in", eid, this.conf.deviceId, obj).then(function (blob) {
      return self.call("POST", "/v1/events", { id: eid, blob: blob }, { timeoutMs: 30000 });
    }).then(function () { return eid; });
  };
  /** Sends a line. Resolves the outbox entry. Rejects with Error(.words) for what the page shows at once. */
  Engine.prototype.say = function (sid, text, ask) {
    var self = this;
    text = String(text || "");
    function no(w) { var e = new Error(w); e.words = w; return Promise.reject(e); }
    if (!this.canWrite(sid)) return no("This session is read-only here.");
    if (!text.trim()) return no("Write something first.");
    if (utf8len(text) > MAX_TEXT) return no("That is too long for one line (2,000,000 bytes at most).");
    var allowed = (this.meta.s[sid].ask || []).map(function (a) { return a.id; });
    ask = (ask || []).filter(function (a, i, all) { return allowed.indexOf(a) >= 0 && all.indexOf(a) === i; });
    if (!this.rateOk()) return no("That is 20 commands in a minute. Wait a moment.");
    var p = { pid: randomHex(8), sid: sid, text: text, ask: ask, ids: [], sentAt: this.now(), status: "pending" };
    return this.send(p, true);
  };
  /** Writes the outbox with fn applied to a copy of it (locked; nothing once the phone is unpaired). */
  Engine.prototype.editOutbox = function (fn) {
    var self = this;
    return this.locked(function () {
      if (!self.conf) return null;
      var ob = clone(self.outbox), r = fn(ob);
      return self.store.set("outbox", ob).then(function () { self.outbox = ob; self.onChange("outbox"); return r; });
    });
  };
  Engine.prototype.send = function (p, isNew) {
    var self = this, obj = makeSay(p.sid, p.text, p.ask, this.now(), p.pid), keys = this.keys, dev = this.conf.deviceId;
    var eid = randomHex(16), now = this.now();
    return this.editOutbox(function (ob) {
      var q = isNew ? null : ob.filter(function (x) { return x.pid === p.pid; })[0];
      if (!q) { q = clone(p); ob.push(q); }
      q.ids.push(eid); q.sentAt = now; q.status = "pending"; delete q.why;
      return q;
    }).then(function (q) {
      if (!q) return null;
      return seal(keys, "in", eid, dev, obj).then(function (blob) {
        return self.call("POST", "/v1/events", { id: eid, blob: blob }, { timeoutMs: 30000 });
      }).then(function () { return q; }, function (e) {
        if (e && (e.status === 401 || e.status === 403)) return self.end("revoked").then(function () { return null; });
        return self.editOutbox(function (ob) {
          var x = ob.filter(function (y) { return y.pid === q.pid; })[0];
          if (x && x.ids[x.ids.length - 1] === eid) { x.status = "failed"; x.why = "The relay could not be reached."; }
          return x;
        });
      });
    });
  };
  Engine.prototype.retry = function (pid) {
    var p = this.outbox.filter(function (x) { return x.pid === pid; })[0];
    if (!p) return Promise.resolve(null);
    if (!this.canWrite(p.sid)) return Promise.reject(Object.assign(new Error("read-only"), { words: "This session is read-only here." }));
    if (!this.rateOk()) return Promise.reject(Object.assign(new Error("rate"), { words: "That is 20 commands in a minute. Wait a moment." }));
    return this.send(p);   // a retry is a new event id with the same pid: the computer posts the line once
  };
  Engine.prototype.discard = function (pid) {
    return this.editOutbox(function (ob) {
      for (var i = ob.length - 1; i >= 0; i--) if (ob[i].pid === pid) ob.splice(i, 1);
    });
  };
  Engine.prototype.stop = function (sid) {
    var self = this;
    if (!this.canWrite(sid)) return Promise.reject(Object.assign(new Error("read-only"), { words: "This session is read-only here." }));
    if (!this.rateOk()) return Promise.reject(Object.assign(new Error("rate"), { words: "That is 20 commands in a minute. Wait a moment." }));
    return this.post(makeStop(sid, this.now())).catch(function (e) {
      if (e && (e.status === 401 || e.status === 403)) { self.end("revoked"); return null; }
      throw Object.assign(new Error("net"), { words: "The relay could not be reached. Stop was not sent." });
    });
  };
  /** "pending" | "late" (30 s without its line or an ack) | "delivered" (the computer took it) | "failed" | "refused" */
  Engine.prototype.pendingState = function (p) {
    if (p.status !== "pending") return p.status;
    return this.now() - p.sentAt > LATE_MS ? "late" : "pending";
  };
  Engine.prototype.markRead = function (sid) {
    var self = this;
    this.viewing = sid;
    var m = sid && this.meta.s[sid];
    if (!m || !m.unread) return Promise.resolve();
    return this.locked(function () {
      if (!self.conf || !self.meta.s[sid]) return;
      var meta = clone(self.meta);
      meta.s[sid].unread = false;
      return self.store.set("meta", meta).then(function () { self.meta = meta; self.onChange("read"); });
    });
  };

  var LineCore = {
    MARKER: MARKER, SID_OK: SID_OK, EVENT_ID: EVENT_ID, KEEP_LINES: KEEP_LINES, LATE_MS: LATE_MS, MATCH_MS: MATCH_MS,
    hex: hex, unhex: unhex, b64: b64, unb64: unb64, randomHex: randomHex,
    hkdfBytes: hkdfBytes, deriveKeys: deriveKeys, aad: aad, seal: seal, openBox: openBox,
    parsePayload: parsePayload, checkPayload: checkPayload, PairError: PairError, PAIR_WORDS: PAIR_WORDS,
    REFUSAL_WORDS: REFUSAL_WORDS, refusalWords: refusalWords,
    makeSay: makeSay, makeStop: makeStop,
    MemoryStore: MemoryStore, IdbStore: IdbStore, FetchTransport: FetchTransport, Engine: Engine,
  };
  root.LineCore = LineCore;
  if (typeof module !== "undefined" && module.exports) module.exports = LineCore;
})(typeof globalThis !== "undefined" ? globalThis : this);
