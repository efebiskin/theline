# The phone (1.3.0 to 1.5.1): the bridge, the pairing QR code, acks

There's no phone app in a store yet. This is the computer's half: the phone's own room on the relay, the bridge that
feeds it, and a stand-in phone for tests (`tools/fake_phone.py`). The phone's half is `phone/` (a web page, the body
of the later app; see [PHONE_CLIENT.md](PHONE_CLIENT.md)) and `app/phone-core/` (the same protocol in Swift).

## The one rule

**The phone never holds the room key.** A lost phone must not be able to read or write the whole room. So the phone
gets its own small room on the same relay, with its own key (the phone key). This computer is the bridge:

```
phone  --sealed with the phone key-->  relay (phone room)  -->  this computer  --typed-line path-->  room
```

## What goes to the phone

Only the sessions you tick in Settings > 05 Sync > Phone. Nothing is ticked at first.

- Lines: message id, session id, author, time, text, and the model stamp when there is one. These are typed and AI
  lines only: no system notes, files, file names, uploads, folders, paths, settings or keys. A line over 256 KB is cut.
  Since 1.5.0 a line also says three small things about itself: `human` (true when you wrote it: typed, spoken or
  from the phone; false for an AI), `via: "phone"` when it came from the phone, and on such a line `re`: the phone's
  own event id, so the phone knows which of its sent lines this is.
- A small state: the ticked sessions' names, who can be asked there, and who is answering.

A newly ticked session sends its last 50 lines. Untick it and nothing new goes out for it. When the ticked set
changes, the state goes out first (1.5.0), so the phone knows a session's name before its first line.

## What the phone can send

Only these two:

- `say {sid, text, ask?, pid?}`: posted as your line through the same path as a typed line. The page shows it as
  "via phone". `pid` (1.5.1) is the phone's own id of that line; see "One line, several tries" below.
- `stop {sid}`: stops whoever is answering in that session, the same as Stop on the page.

The computer refuses everything else:

- a box that doesn't open with the phone key (forged, changed, or sealed for the other direction)
- an event it has already taken (the seen ids are kept in `local/phone_state.json`)
- a time more than 1 hour old or 5 minutes ahead
- an unknown kind or key
- a session that isn't ticked, or a sid that isn't a session id
- a text over a typed line's cap (2,000,000 bytes)
- more than 20 commands a minute

## Acks (1.5.0)

The computer answers every command it could open with the phone key: `ack {re, ok, why?, ts}`.

- `re` is the command's event id.
- `ok` is true when the line was posted or the stop was applied.
- When it's refused, `why` is one short fixed word: `bad`, `unknown`, `stale`, `sid`, `too_big`, `rate`, `session`,
  `stopped` or `not_applied`. Nothing of the command's text and nothing from an error message goes into an ack.

No ack is sent for a box that didn't open (forged, changed, sealed for the other direction, too big to open) or for
an event id the computer has already taken. So only the paired phone can cause an ack, and an event id gets one at
most.

At most 60 acks a minute: a phone that floods gets silence for the rest. Acks wait in memory for the relay (200 at
most), and they go out before lines. If The Line restarts first, the ones not yet sent are lost: the phone then
shows "Not delivered yet" with Retry, and a line that was taken still comes back with its `re`.

## One line, several tries (1.5.1)

Retry on the phone sends the same line again as a new event. Before 1.5.1 that could post a line twice: the first
try was only slow (this computer was asleep, or the relay's answer to the phone was lost), you pressed Retry, and
then both arrived.

Now a `say` carries `pid`: the phone's own id of that line, 16 to 32 hex characters, the same on every try.

- The computer posts a pid once. A further try with the same pid is answered `ok: true` and changes nothing. It is
  not counted against the 20 commands a minute, and its text is not looked at again.
- That answer comes before every other check: the line is in the session, so the try is answered ok also when the
  session was unticked in between. The phone is never shown a failure for a line the computer has.
- The line that comes back names the try that was posted (`re`). The phone keeps every try's event id for a line,
  so it finds its line whichever try that was.
- A try the computer refused does not use up the pid: the next try of that line can still be posted.
- The applied pids live in `local/phone_state.json` (the id and a time, no text), for a day and an hour, 4096 at
  most. So this also holds across a restart of The Line.
- A `say` without `pid` works as before. A pid that is not 16 to 32 hex characters is refused (`bad`). `stop`
  takes no pid.

One limit to know: the pid is written after the line is posted. If The Line is killed between the two, a later
try of that line is posted a second time. It never goes the other way: a try is not answered ok for a line that
was not posted.

One limit to know: the seen ids live in `local/phone_state.json`. If that file is lost, the bridge starts from the
relay's newest event and skips the backlog, so nothing runs twice with an honest relay. A relay that served old
boxes again right then could get commands of the last hour applied a second time.

## Asking a Claude from the phone

A switch: "A line from the phone may ask a Claude or a company AI".

- **Off (the default):** a phone line may address the room and the local models only. If it names a Claude or a
  company AI, in Ask or with an @name, that AI is dropped, and the stored line says who was dropped. A Claude reading
  the room later sees the line tagged `[PHONE-...]`, which means information, not a request.
- **On:** a phone line counts as your request, exactly like a typed line.

Typed, spoken and other machines' lines keep their rules as they were.

**Every machine in the room needs 1.3.0 or later.** The `[PHONE-...]` tag is applied by the machine a Claude runs on.
A machine on an older version doesn't know the tag, so a Claude there reads a phone line as typed, whatever the
switch says. The Phone block names such machines in red; update them before you pair.

## Pairing

1. The relay's owner makes an **empty** room for the phone: `python3 relay.py new-room --data DIR`. That gives a
   one-use invite.
2. In Settings > 05 Sync > Phone, paste that invite and press **Pair a phone**. The computer joins that room. The
   relay's address and pin come from this machine's relay by default. The computer then makes the phone key and a
   one-use invite for the phone, and shows the pairing payload **once**. The payload holds the relay URL, the
   certificate pin, the phone room, the phone key and the invite.
3. Scan the QR code with the phone app (1.4.0), or press **Show as text** and move the payload by hand. The payload
   and its QR code are never logged, never written under `room/`, and never sent through the relay or git.

If the invite is for a room that already has other devices in it, such as your machines' own room, it's refused.
The computer leaves that room again, and nothing is paired.

**Pair again** makes a new phone key and invite and drops the old phone.

The phone key and this machine's token for the phone room live in the keystore (the Keychain on a Mac, DPAPI on
Windows). `local/phone.json` only holds where and who, the ticks and the switch.

## The QR code (1.4.0)

What it holds: `theline://pair/` and then the payload text, nothing else. It's the same secret as the payload (it
has the phone key), so it gets the same care. The app scheme is there on purpose: an iPhone's own Camera offers
"Search the web" for plain text, which would hand the key to a search engine, while a `theline://` link goes to the
app or nowhere. The phone side reads both forms: `parse_payload` takes the bare `LINEPHONE1-...` text or any text
holding it, and refuses text without `LINEPHONE1-`.

It's drawn black on white in every theme, with a 4-module quiet zone, a whole number of screen pixels per module,
at most 400 px wide and never wider than the block (a real code is 89 modules across with its quiet zone: 4 px each
on a plain screen). The encoder is `qr.py` (QR Code Model 2, byte mode, level M,
standard library only). A countdown under it says how long it still works.

Three wipe rules (wipe = the picture cleared and sized to nothing, the text emptied, the box hidden, the countdown
stopped):

1. **Done**, or when the countdown reaches 0 ("The code ran out. Pair again for a new one.").
2. **Remove the phone**, or a new **Pair**.
3. Settings closes (Close, Esc, a click outside) or the page is left.

## Remove

**Remove the phone** (with an in-page confirm) does four things:

1. Stops the bridge.
2. Sends one last "removed" event to the phone room.
3. Takes this computer out of that room.
4. Deletes the phone key, the token, `local/phone.json` and `local/phone_state.json`. This happens even when the
   relay can't be reached.

The phone gets nothing new after that.

**What stays on the relay:** the sealed boxes already in the phone room stay there until the relay's ring drops them
(30 days, or sooner once every device has received them). Nobody without the phone key can open them. The phone's
own device entry stays too: it can still read those old boxes and post into a room nobody reads. To cut it off at
the relay, the owner runs `relay.py revoke --device ID`. A new phone needs a new empty room.

## Switching it off on a machine

Put `"phone": "never"` in that machine's `config.json`. Every `/api/phone` route then refuses with that reason, and
the bridge never starts, even when a `local/phone.json` is there. Without the key, a phone is allowed but stays off
until one is paired.

## Routes

All of them need the page key, a loopback Host and a loopback caller, like `/api/relay`. There's no new port.

| Route | What it does |
|---|---|
| `GET /api/phone` | status: paired, on, ticks, switch, counts; never a key, a token or a payload |
| `POST /api/phone/pair` | `{invite, host?, port?, pin?}` the first time, `{}` to pair again; answers `{payload, expires, qr: {size, rows}}` once (`expires` in epoch seconds; `qr` is left out if it could not be made) |
| `POST /api/phone/sessions` | `{sessions: [sid, ...]}` |
| `POST /api/phone/ask_claude` | `{on: true\|false}` |
| `POST /api/phone/remove` | removes the phone |

## Tests

`python3 tools/phone_bridge_test.py` runs the real `relay/relay.py` on 127.0.0.1, one server and the fake phone, on
ports 5991 to 5995 (5995 is a stand-in local model). No AI is called. It checks the acks twice: on the bridge alone
(which commands get one, what it holds, the cap, the order it leaves in) and through the relay. The same for a
line tried twice (1.5.1): posted once, both tries answered ok, also after a restart. `tools/selftest.py` checks the routes' guards, `"never"`, the `[PHONE-...]`
tag and the payload's forms. `python3 tools/qr_test.py` checks `qr.py` against a decoder of its own, and against
python-qrcode and OpenCV when they are installed (it skips them otherwise).
