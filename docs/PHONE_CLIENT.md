# The phone page (phone/)

This is the phone's own page. It is the body of the future iPhone app: a thin native shell will load it from the app
bundle and give it pinned TLS and the Keychain. Today it also runs as a plain web page, and that is how it is tested.

The computer's side is `phone_bridge.py`. `docs/PHONE.md` says what the computer sends and what it takes back. This
page follows those rules exactly.

## The files

| File | What it is |
|---|---|
| `phone/index.html` | The screens. A strict CSP in a meta tag. No inline script, no inline style. |
| `phone/style.css` | The house theme, dark only. Fonts by name with system fallbacks. Nothing is downloaded. |
| `phone/core.js` | The protocol and the crypto. No DOM. Runs in a browser and in Node 18 or newer. |
| `phone/app.js` | The screens' logic. It puts text on the page with `textContent` only. |

## The screens

1. **Pair**: paste the code, press Pair. Plain errors: not a pairing code, used or run out, relay not reachable.
2. **Sessions**: the shared sessions, the last line, an unread dot, who is answering.
3. **Chat**: the lines, the composer above the keyboard, Ask chips, Stop while someone answers. Read-only when a
   session is archived or no longer shared.
4. **Settings** (a sheet): the relay address, when it was paired, counts, and Forget this computer (asks first).
5. **Removed**: the computer removed this phone, or the relay no longer lets it in. The key is deleted here.

## The two interfaces

A native shell replaces both. It sets them before `app.js` runs:

```js
window.LinePhoneShell = { transport: myTransport, store: myStore };
```

**transport**

```js
transport.call(method, path, body, { token, timeoutMs, signal, relay, pin }) -> Promise<object>
```

- `path` is a relay path such as `/v1/events?after=12&wait=25`. `body` is an object or null.
- `relay` and `pin` come from the pairing code. `token` is missing only for `/v1/enroll`.
- On an HTTP error it throws an Error with `.status` (and `.body` when the answer was JSON).
- When the relay can't be reached it throws with `.network = true`. When `signal` fires it throws with `.aborted = true`.
- The default is `fetch` to this page's own origin. So as a plain web page, the page must be served from the same
  origin as the relay's `/v1` (the CSP allows `connect-src 'self'` only).

**store**

```js
store.get(key) -> Promise<value | undefined>
store.set(key, value) -> Promise
store.delete(key) -> Promise
```

- Values are plain data, plus one CryptoKey object (the `enc` key).
- The default is IndexedDB (database `the-line-phone`, object store `kv`).
- The Node tests use `LineCore.MemoryStore()`.

**The shell hook**

- `window.LinePhone.pair(text)` pairs with any text that holds `LINEPHONE1-...`. A camera scan of the QR code gives
  `theline://pair/LINEPHONE1-...`; the shell hands that text in as is.
- On load, a pairing text in `location.hash` is read once, and the hash is cleared at once with
  `history.replaceState`.

## What is stored on the phone

| Key | What |
|---|---|
| `conf` | relay URL, pin, relay room, phone room id, this phone's device id, the relay token, when it was paired, and the `enc` key as a **non-extractable** AES-GCM CryptoKey |
| `cursor` | the last relay event number this phone holds |
| `lines:<sid>` | that session's lines, at most the last 500 |
| `meta` | session names, shared or not, ask lists, who is answering, unread marks |
| `state` | the newest state event's time |
| `counts` | events received, boxes that did not open |
| `outbox` | lines sent from here that have not come back yet |

The raw phone key and the pairing text are dropped right after pairing. The code field is cleared at once.

New lines are written first, then the cursor. Only then does the next poll use the new cursor. So a crash never skips
a line. Lines are kept once per session and message id.

## What it never does

- It never holds the room key of your machines. It only knows the phone key.
- It never shows a box that does not open. It counts it and skips it.
- It never renders anything as HTML or markdown. Whitespace and newlines are kept.
- It never uses `innerHTML`, `eval`, `alert`, `confirm` or `prompt`.
- It never puts the key, the token, the invite or the pairing code in the URL, `localStorage`, the DOM or the console.
- It sends only `say {v, kind, sid, text, ts, ask?}` and `stop {v, kind, sid, ts}`. Nothing else.
- It loads nothing from the network but its own four files.

## Sending

- A sent line shows as pending ("sending"). When the computer's `ack` for it comes with `ok: true` it shows "sent".
- It clears when the computer sends it back as a line, matched by `re` (1.5.0). A computer before 1.5.0 sends neither
  `re` nor `human`: for it alone the match is the same session and the same text within 2 minutes.
- After 30 s without an ack or its line: "Not delivered yet. The computer may be off." with Retry (a new event id)
  and Discard.
- Every line has its own `pid` (16 hex characters), sent in `say` and the same on every try (1.5.1). The computer
  posts a pid once, so Retry is safe when the first try was only slow or the relay's answer was lost: the second
  try is answered `ok: true` and the line is in the session once. The phone page and the computer are updated
  together: a computer before 1.5.1 refuses a `say` that carries `pid` (`bad`).
- An `ack` with `ok: false` for the newest try marks it refused, with Discard and no Retry. The page shows its own
  sentence for the computer's short word (`REFUSAL_WORDS` in `core.js`), never text that came over the wire. For a
  word it doesn't know: "The computer refused it and gave no reason this page knows."
- A refusal after an `ok: true` for the same line changes nothing. A refusal of an older try doesn't count while a
  newer try is out.
- A refused command with no pending line (a Stop) shows as a notice for 2 minutes.
- A state is taken only when it has a number `ts`, and an older one never replaces a newer one.
- At most 20 commands a minute, like the computer's own limit.

## The connection

- A long poll on `/v1/events` (25 s). The first call after a start or a failure answers at once.
- On failure it waits 2 s, then doubles up to 60 s.
- It pauses while the page is hidden and goes on when it is shown.
- One chain of polls at most (1.5.1). Each start of the loop takes a new number and an older chain ends at its
  next step. Before, a resume that came while the old chain was still writing what it had pulled, or before its
  aborted poll had come back, left two long polls running. A 401/403 still ends the pairing on any chain.
- A `removed` event, or a 401/403 from the relay, deletes everything stored and shows Removed.

## The keyboard (1.5.1)

The page is as tall as what is visible (`--vvh`, from `visualViewport.height`), so the composer sits above the
keyboard.

- When the visible height changes, the list stays at its end only if the reader was at its end. A reader of older
  lines is left where they are. Before, every `visualViewport` resize or scroll pulled the list to the newest line.
- iOS Safari can also scroll the page itself up when the keyboard opens (`visualViewport.offsetTop` above 0). The
  page then scrolls back to the top. This part is written from WebKit's documented behaviour and is **not tested
  on a real iPhone**: headless Edge has no on-screen keyboard and never moves `offsetTop`.

## Tests

```
python3 tools/phone_js_core_test.py     # core.js under Node against phone_bridge.py; skips without node
python3 tools/phone_page_test.py     # the real relay + server.py + headless Edge; skips without Playwright or Edge
```

The page test uses ports 5981 to 5984 on 127.0.0.1. It serves `phone/` and forwards `/v1/*` to the relay through a
small proxy inside the test, so both share one origin. Screenshots go to `$PHONE_SHOTS` (default: a temp folder).

Some states can't be reached with a real computer and no AI: Ask chips, someone answering, a refusal with a word the
page doesn't know, a session the computer doesn't have, an archived session. For those the test enrolls a second
device in the phone room (with the relay's own `invite` command) and seals real `out` boxes with the phone key.
Those checks are marked `[injected]`. "The computer is off" is the test's proxy answering the phone's
`POST /v1/events` with the relay's OK and passing nothing on. "The answer was lost" (1.5.1) is the proxy answering
502 and sending the same request on to the relay later: the phone says failed, Retry sends a second try, the first
one arrives after all, and the line must be in the session once. The computer's real acks are checked as they come,
marked `[real]`. Don't run this test and `tools/relay_e2e_test.py` at the same time: they share ports.

## What a native shell still has to add

- **A pinned-TLS transport**: connect to `relay` from the code and check the certificate's SHA-256 against `pin`
  on every connection, before the token is sent.
- **A Keychain store**: keep `conf` (token and key) in the Keychain. The rest may live in the app's own files.
- **A camera QR scan** that hands `theline://pair/LINEPHONE1-...` to `LinePhone.pair`.
- Pause and resume with the app's own lifecycle, if the web view does not fire `visibilitychange`.
