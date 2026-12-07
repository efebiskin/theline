/* The Line phone page: the screens. Everything that came over the wire is put on the page with textContent only.
   Shell hook: a native shell may set window.LinePhoneShell = {transport, store} before this file runs, and calls
   window.LinePhone.pair(text) with a scanned "theline://pair/LINEPHONE1-..." text. A pairing text in location.hash is
   read once on load and the hash is cleared at once. See docs/PHONE_CLIENT.md. */
(function () {
  "use strict";
  var C = window.LineCore;
  var shell = window.LinePhoneShell || {};
  var $ = function (id) { return document.getElementById(id); };

  // a pairing text in the address (#LINEPHONE1-... or #theline://pair/...): taken and cleared before anything else
  var hashText = "";
  if (location.hash && location.hash.indexOf(C.MARKER) >= 0) {
    try { hashText = decodeURIComponent(location.hash.slice(1)); } catch (e) { hashText = location.hash.slice(1); }
    history.replaceState(null, "", location.pathname + location.search);
  }

  var ui = { screen: null, sid: null, picked: {}, sheet: false, note: null };
  var engine = new C.Engine({
    transport: shell.transport || C.FetchTransport(""),
    store: shell.store || C.IdbStore(),
    onChange: function (what) { render(what); },
  });

  // ---------------------------------------------------------------- small helpers

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function show(id) {
    ["pair", "sessions", "chat", "removed"].forEach(function (s) { $(s).hidden = s !== id; });
    ui.screen = id;
    $("back").hidden = id !== "chat";
    $("gear").hidden = !(id === "sessions" || id === "chat");
    if (id !== "chat") engine.viewing = null;
  }
  function when(ts) {
    var t = Date.parse(ts);
    if (!ts || isNaN(t)) return ts || "";
    var d = new Date(t), now = new Date();
    var hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return d.toDateString() === now.toDateString() ? hm : d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + hm;
  }
  function statusWords() {
    return { connected: "connected", connecting: "connecting", reconnecting: "reconnecting", paused: "paused", off: "off" }[engine.status] || engine.status;
  }
  function mine(l) {
    return l.mine || l.via === "phone" || l.human === true || (engine.meta.owner && l.author === engine.meta.owner && l.human !== false);
  }
  function sessionList() {
    var m = engine.meta, out = [];
    m.sids.forEach(function (sid) {
      var s = m.s[sid], ls = engine.lines[sid] || [];
      if (!s.shared && !ls.length) return;
      out.push({ sid: sid, s: s, last: ls[ls.length - 1] || null });
    });
    out.sort(function (a, b) {
      if (a.s.shared !== b.s.shared) return a.s.shared ? -1 : 1;
      return ((b.last && b.last.at) || 0) - ((a.last && a.last.at) || 0);
    });
    return out;
  }

  // ---------------------------------------------------------------- render

  function render(what) {
    if (engine.ended && !engine.conf) {
      if (engine.ended === "forgotten") { engine.ended = null; closeSheet(); showPair(); return; }
      closeSheet();
      showRemoved(engine.ended);
      return;
    }
    if (!engine.conf) return;
    renderTop();
    if (ui.sheet) renderSheet();
    if (what === "status") return;
    if (ui.screen === "sessions") renderSessions();
    else if (ui.screen === "chat") renderChat();
  }

  function renderTop() {
    var live = $("live"), st = engine.status;
    live.className = "ldot" + (st === "connected" ? " on" : st === "reconnecting" ? " bad" : st === "connecting" || st === "paused" ? " wait" : "");
    if (ui.screen === "chat" && ui.sid) {
      var s = engine.meta.s[ui.sid] || {};
      $("tname").textContent = s.name || ui.sid;
      var bits = [statusWords()];
      if (!s.shared) bits.push(s.ever ? "not shared any more" : "waiting for the computer");
      else if (s.archived) bits.push("archived");
      else if (s.answering && s.answering.length) bits.push(s.answering.length + " answering");
      $("tstat").textContent = bits.join(" · ");
    } else {
      $("tname").textContent = "The Line";
      $("tstat").textContent = statusWords();
    }
  }

  function renderSessions() {
    var list = $("slist"), rows = sessionList();
    clear(list);
    $("sempty").hidden = rows.some(function (r) { return r.s.shared; });
    rows.forEach(function (r) {
      var li = el("li"), b = el("button", "srow");
      b.type = "button";
      b.dataset.sid = r.sid;
      b.appendChild(el("span", "nm", r.s.name || r.sid));
      var tags = el("span", "tags");
      if (!r.s.shared) tags.appendChild(el("span", "tag gone", r.s.ever ? "not shared any more" : "waiting"));
      else if (r.s.archived) tags.appendChild(el("span", "tag arch", "archived"));
      if (r.s.unread) { var u = el("span", "udot"); u.setAttribute("role", "img"); u.setAttribute("aria-label", "unread"); tags.appendChild(u); }
      b.appendChild(tags);
      var pv = r.last ? (r.last.author ? r.last.author + ": " : "") + r.last.text.replace(/\s+/g, " ").slice(0, 160) : "No lines yet";
      b.appendChild(el("span", "pv", pv));
      if (r.s.shared && r.s.answering && r.s.answering.length) b.appendChild(el("span", "ans", "answering: " + r.s.answering.join(", ")));
      b.setAttribute("aria-label", (r.s.name || r.sid) + (r.s.unread ? ", unread" : "") + (!r.s.shared ? ", not shared any more" : "") + ". " + pv);
      b.addEventListener("click", function () { openChat(r.sid); });
      li.appendChild(b);
      list.appendChild(li);
    });
  }

  function lineEl(l) {
    var me = mine(l), d = el("div", "msg" + (me ? " me" : ""));
    d.dataset.id = l.id;
    var meta = el("div", "meta");
    meta.appendChild(el("span", "name", l.author || "?"));
    if (l.ts) meta.appendChild(el("span", "time", when(l.ts)));
    if (l.model) meta.appendChild(el("span", "model", l.model));
    if (l.via === "phone" || l.mine) meta.appendChild(el("span", "via", "via phone"));
    d.appendChild(meta);
    d.appendChild(el("div", "body", l.text));
    return d;
  }

  function pendingEl(p) {
    var st = engine.pendingState(p);
    var d = el("div", "msg me" + (st === "pending" ? " pend" : st === "delivered" ? "" : " fail"));
    d.dataset.pid = p.pid;
    var meta = el("div", "meta");
    meta.appendChild(el("span", "name", engine.meta.owner || "You"));
    meta.appendChild(el("span", "via", "via phone"));
    meta.appendChild(el("span", "state", st === "pending" ? "sending" : st === "delivered" ? "sent" : st === "late" ? "not delivered yet" : st === "failed" ? "not sent" : "refused"));
    d.appendChild(meta);
    d.appendChild(el("div", "body", p.text));
    if (st !== "pending" && st !== "delivered") {
      var why = st === "late" ? "Not delivered yet. The computer may be off." : st === "refused" ? "Refused. " + p.why : p.why;
      d.appendChild(el("p", "err", why));
      var acts = el("div", "pacts");
      if (st !== "refused") {
        var r = el("button", "retry", "Retry");
        r.type = "button";
        r.addEventListener("click", function () { engine.retry(p.pid).catch(function (e) { say(e.words || "Could not retry."); }); });
        acts.appendChild(r);
      }
      var x = el("button", "discard", "Discard");
      x.type = "button";
      x.addEventListener("click", function () { engine.discard(p.pid); });
      acts.appendChild(x);
      d.appendChild(acts);
    }
    return d;
  }

  function renderChat() {
    var sid = ui.sid, s = engine.meta.s[sid];
    if (!s) { openSessions(); return; }
    var box = $("lines");
    var stick = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
    clear(box);
    var ls = engine.lines[sid] || [];
    if (!ls.length) box.appendChild(el("div", "empty", "No lines yet."));
    ls.forEach(function (l) { box.appendChild(lineEl(l)); });
    engine.outbox.filter(function (p) { return p.sid === sid; }).forEach(function (p) { box.appendChild(pendingEl(p)); });
    var n = engine.meta.notice;
    if (n && Date.now() - n.at < 120000) box.appendChild(el("div", "notice", n.text));
    if (stick) box.scrollTop = box.scrollHeight;

    var writable = engine.canWrite(sid);
    $("composer").hidden = !writable;
    $("ronly").hidden = writable;
    if (!writable) $("ronly").textContent = !s.shared ? (s.ever ? "Not shared any more. Read only." : "Waiting for the computer. Read only.") : "Archived on the computer. Read only.";
    var chips = $("chips"), ask = s.ask || [];
    clear(chips);
    $("askrow").hidden = !writable || !ask.length;
    var picked = ui.picked[sid] || (ui.picked[sid] = {});
    Object.keys(picked).forEach(function (id) { if (!ask.some(function (a) { return a.id === id; })) delete picked[id]; });
    ask.forEach(function (a) {
      var c = el("button", "chip", a.name);
      c.type = "button";
      c.dataset.id = a.id;
      c.setAttribute("aria-pressed", picked[a.id] ? "true" : "false");
      c.setAttribute("aria-label", "Ask " + a.name + (a.local ? " (local model)" : ""));
      c.addEventListener("click", function () {
        if (picked[a.id]) delete picked[a.id]; else picked[a.id] = true;
        c.setAttribute("aria-pressed", picked[a.id] ? "true" : "false");
      });
      chips.appendChild(c);
    });
    $("stopbtn").hidden = !writable || !(s.answering && s.answering.length);
  }

  // ---------------------------------------------------------------- screens

  function showPair(err) {
    show("pair");
    $("tname").textContent = "The Line";
    $("tstat").textContent = "not paired";
    $("live").className = "ldot";
    $("pairerr").hidden = !err;
    $("pairerr").textContent = err || "";
  }
  function showRemoved(why) {
    show("removed");
    $("tname").textContent = "The Line";
    $("tstat").textContent = "not paired";
    $("live").className = "ldot bad";
    if (why === "revoked") {
      $("remwhy").textContent = "No longer allowed on the relay";
      $("remtext").textContent = "This phone is no longer allowed on the relay. Its key, token and stored lines are deleted here.";
    } else {
      $("remwhy").textContent = "Removed on the computer";
      $("remtext").textContent = "The computer removed this phone. Its key, token and stored lines are deleted here.";
    }
  }
  function openSessions() {
    ui.sid = null;
    show("sessions");
    renderTop();
    renderSessions();
  }
  function openChat(sid) {
    ui.sid = sid;
    show("chat");
    say("");
    engine.markRead(sid);
    renderTop();
    renderChat();
    var box = $("lines");
    box.scrollTop = box.scrollHeight;
  }

  // ---------------------------------------------------------------- pairing

  function pair(text) {
    var btn = $("pairbtn"), input = $("code");
    btn.disabled = true;
    $("pairerr").hidden = true;
    var t = String(text || "");
    input.value = "";   // the code leaves the field at once, whatever happens next
    return engine.pair(t).then(function () {
      t = null;
      btn.disabled = false;
      engine.start();
      openSessions();
      return true;
    }, function (e) {
      t = null;
      btn.disabled = false;
      var words = (e && e.code && C.PAIR_WORDS[e.code]) || C.PAIR_WORDS.not_code;
      showPair(words);
      return false;
    });
  }
  window.LinePhone = Object.freeze({ pair: function (text) { return pair(text); } });

  // ---------------------------------------------------------------- sending

  function say(words, ok) {
    var e = $("senderr");
    e.hidden = !words;
    e.textContent = words || "";
    e.className = "err" + (ok ? " ok" : "");
  }
  function send() {
    var sid = ui.sid, box = $("msg"), text = box.value;
    if (!sid) return;
    var picked = Object.keys(ui.picked[sid] || {});
    say("");
    engine.say(sid, text, picked).then(function () {
      ui.picked[sid] = {};
      renderChat();
    }, function (e) { say(e.words || "Could not send."); });
    if (text.trim()) { box.value = ""; fit(box); }
    $("lines").scrollTop = $("lines").scrollHeight;
  }
  function fit(t) {
    t.style.height = "auto";
    t.style.height = Math.min(t.scrollHeight + 2, Math.round(window.innerHeight * 0.34)) + "px";
  }

  // ---------------------------------------------------------------- settings sheet

  function renderSheet() {
    var c = engine.conf;
    if (!c) return;
    $("f-relay").textContent = c.relay || "";
    $("f-paired").textContent = c.pairedAt ? new Date(c.pairedAt).toLocaleString() : "";
    $("f-conn").textContent = statusWords();
    $("f-recv").textContent = String(engine.counts.received);
    $("f-bad").textContent = String(engine.counts.unopened);
  }
  var lastFocus = null;
  function openSheet() {
    ui.sheet = true;
    lastFocus = document.activeElement;
    $("confirm").hidden = true;
    $("forgetbox").hidden = false;
    renderSheet();
    $("scrim").hidden = false;
    $("sheet").hidden = false;
    $("sheetclose").focus();
  }
  function closeSheet() {
    if (!ui.sheet) return;
    ui.sheet = false;
    $("scrim").hidden = true;
    $("sheet").hidden = true;
    if (lastFocus && lastFocus.focus && document.contains(lastFocus)) lastFocus.focus();
  }

  // ---------------------------------------------------------------- wiring

  $("pairbtn").addEventListener("click", function () { pair($("code").value); });
  $("repair").addEventListener("click", function () { engine.ended = null; showPair(); $("code").focus(); });
  $("back").addEventListener("click", openSessions);
  $("gear").addEventListener("click", openSheet);
  $("sheetclose").addEventListener("click", closeSheet);
  $("scrim").addEventListener("click", closeSheet);
  $("forget").addEventListener("click", function () { $("forgetbox").hidden = true; $("confirm").hidden = false; $("confno").focus(); });
  $("confno").addEventListener("click", function () { $("confirm").hidden = true; $("forgetbox").hidden = false; $("forget").focus(); });
  $("confyes").addEventListener("click", function () { engine.forget(); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && ui.sheet) closeSheet(); });
  $("composer").addEventListener("submit", function (e) { e.preventDefault(); send(); });
  $("msg").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); }
  });
  $("msg").addEventListener("input", function () { fit($("msg")); });
  $("stopbtn").addEventListener("click", function () {
    var b = $("stopbtn");
    b.disabled = true;
    engine.stop(ui.sid).then(function () { say("Stop sent.", true); }, function (e) { say(e.words || "Stop was not sent."); })
      .then(function () { b.disabled = false; });
  });

  // the keyboard: the page is as tall as what is seen, so the composer sits right above it
  var lastVvh = 0;
  function fitViewport() {
    var vv = window.visualViewport, rootEl = document.documentElement;
    if (!vv) return;
    var h = Math.round(vv.height), b = $("lines");
    var atEnd = !!b && b.scrollHeight - b.scrollTop - b.clientHeight < 40;   // measured before the height changes
    var changed = h !== lastVvh;
    lastVvh = h;
    rootEl.style.setProperty("--vvh", h + "px");
    // 1.5.1: iOS Safari can also scroll the page itself up when the keyboard opens (offsetTop > 0): the page is
    // exactly as tall as what is visible, so it goes back to the top and the input sits right above the keyboard.
    if (vv.offsetTop > 0 || window.scrollY > 0) window.scrollTo(0, 0);
    // 1.5.1: the list follows its end only when the visible height changed and the reader was at the end. Before, any
    // visualViewport "scroll" or "resize" pulled a reader of older lines down to the newest one.
    if (changed && atEnd && ui.screen === "chat") b.scrollTop = b.scrollHeight;
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", fitViewport);
    window.visualViewport.addEventListener("scroll", fitViewport);
    fitViewport();
  }

  // the long poll sleeps while the page is hidden
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) engine.pause(); else engine.resume();
  });

  // a pending line turns "not delivered yet" after 30 s
  setInterval(function () {
    if (ui.screen !== "chat" || !ui.sid) return;
    var nodes = document.querySelectorAll("#lines .msg.pend");
    for (var i = 0; i < nodes.length; i++) {
      var p = engine.outbox.filter(function (x) { return x.pid === nodes[i].dataset.pid; })[0];
      if (p && engine.pendingState(p) !== "pending") { renderChat(); return; }
    }
  }, 1000);

  engine.load().then(function (paired) {
    if (paired) {
      if (document.hidden) engine.paused = true;
      engine.start();
      openSessions();
      if (hashText) { hashText = ""; }   // already paired: a second code is ignored, never stored
    } else {
      showPair();
      if (hashText) { var t = hashText; hashText = ""; pair(t); }
    }
  }, function () { showPair("This phone's storage could not be opened."); });
})();
