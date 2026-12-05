# Apps: how another app plugs into The Line (0.19.0)

The Line's **Apps** view (the button at the top of the sidebar) shows your other apps on this computer in one
place: every app that answers the contract below. Each tile shows what the app itself reports, and **Open** opens the
app's own page in a new browser tab.

The rule that shapes everything: **read-only, one direction.** The Line asks; it never tells an app anything.

## The contract: `GET /api/app/info`

An app plugs in by answering one GET request:

```
GET http://127.0.0.1:<port>/api/app/info
```

with JSON:

```json
{
  "name": "Ledger",
  "version": "2.4.1",
  "status": "ok",
  "status_text": "All accounts read 2 min ago",
  "panels": [
    {"title": "Open orders", "value": 3, "unit": "orders", "as_of": "2026-12-04T17:42:10Z", "source": "orders table"},
    {"title": "Last sync", "value": "done", "unit": null, "as_of": "2026-12-04T17:40:00Z", "source": "sync log"}
  ],
  "open_path": "/"
}
```

| Field | Type | Rule |
|---|---|---|
| `name` | string, up to 60 | What the app calls itself. The tile's title is the name in config.json; a different one is shown as "reports itself as". |
| `version` | string, up to 40, or null | null shows "version not reported". |
| `status` | `"ok"`, `"warn"` or `"down"` | Required. Anything else makes the answer a problem. lime = ok, amber = warn, red = down. |
| `status_text` | string, up to 200, or null | One line in the app's own words. |
| `panels` | list | The first 6 with a `title` are shown; the page says how many more were left out. |
| `panels[].title` | string, up to 60 | Required for a panel. |
| `panels[].value` | number or string (up to 80), or null | **null means "not reported" and is shown as that, never as 0.** true/false, lists, objects, NaN and Infinity are treated as null. |
| `panels[].unit` | string, up to 24, or null | Shown after the value. |
| `panels[].as_of` | string, up to 40 (an ISO 8601 time) | When the value was true. Shown as "as of"; missing shows "a time it did not report". |
| `panels[].source` | string, up to 80 | Where the value came from (a table, a route, a file name). |
| `open_path` | string | A path on the app itself, like `/` or `/dashboard`. Anything that is not a plain path (`//host`, `http://...`, a backslash) becomes `/`. |

Text is cleaned before it is shown: line breaks become spaces; control, zero-width and text-direction characters are
dropped. The page writes every value as text, never as HTML.

**No fake numbers.** An app reports only what it measured, with its time. If it does not know a value it sends null,
and The Line says "not reported". The Line never fills a gap, never sums, never invents a default.

## What The Line does, and never does

The Line, for every app:

- sends **GET requests only**, to the address in config.json plus one fixed path (`/api/app/info`). Never POST,
  PUT, PATCH or DELETE;
- only to a **loopback address**: `127.0.0.1`, `::1` or `localhost` (localhost is connected as 127.0.0.1, so no name
  lookup or hosts file can send it elsewhere). Any other url is refused with the reason, and never asked;
- with a **5 s limit** for the whole request (a watchdog ends a slow or dripping answer at 5 s) and a **256 KB cap**
  (a larger answer is not read);
- with **no cookie, no page key, no API key, no Authorization header** and no body. The headers are Host, Accept,
  User-Agent (`TheLine/<version>`) and Connection: close;
- does **not follow redirects**;
- **never reads an app's files** (not its database, not its .env, not its logs): only its HTTP answer;
- **never passes an AI's text to an app**, and never passes an app's answer to an AI: app data is in no AI's prompt,
  rules or notes, in no room file, status file or peek. It lives only in the server's memory for 15 s;
- asks an app only while the Apps view is open on a page (the page reads `GET /api/apps` once on open, then every
  15 s; answers are reused for 15 s, so two open pages do not double the requests).

**Apps that hold keys follow the same rule.** An app that holds API or broker keys plugs in exactly like the rest:
read-only out, nothing in. The Line never sends an order, a setting or a key to it; its keys stay in its own process
and its own .env, and its info answer must not contain a key, an account number or a password. A tile that shows a
money figure shows it with its time and its source like any other.

## config.json

In the data folder's config.json (read again at every check, so adding or removing an app needs no restart):

```json
"apps": [
  {"id": "myapp", "name": "My app", "url": "http://127.0.0.1:5300"},
  {"id": "ledger", "name": "Ledger", "url": "http://127.0.0.1:5301"}
]
```

| Key | Rule |
|---|---|
| `id` | 1 to 32 lowercase letters, digits, `-` or `_`, first a letter or digit; unique. |
| `name` | What the tile says (up to 60). |
| `url` | `http://` + `127.0.0.1`, `[::1]` or `localhost` + `:port`, and nothing else (no path, query, user name or password). |
| `adapter` | Leave it out. The Line has no adapters: a line that names one (anything but empty or null) is refused. |

At most 12 apps are read. A line that breaks a rule shows as a tile in state **refused** with the reason, and nothing
is sent to it.

## `GET /api/apps` (The Line's own route)

Guarded like `/api/accounts`: the page key (`X-Line-Token`), a loopback Host and a loopback caller; otherwise 403
and no app is asked. Answer:

```json
{"apps": [
   {"id": "myapp", "name": "My app", "url": "http://127.0.0.1:5300", "adapter": null,
    "state": "running", "checked_at": "2026-12-04T17:42:11.020Z",
    "info": {"name": "...", "version": "2.4.1", "status": "warn", "status_text": "...", "panels": [...],
             "panels_left_out": 0, "open_path": "/dashboard"},
    "open_url": "http://127.0.0.1:5300/dashboard"},
   {"id": "ledger", "name": "Ledger", "url": "http://127.0.0.1:5301", "adapter": null,
    "state": "not running", "why": "Nothing answers at http://127.0.0.1:5301.", "checked_at": "..."}
 ],
 "problem": null, "cache_seconds": 15, "version": "0.19.0"}
```

`state` is `running` (with `info` and `open_url`), `not running` (nothing listens on that port), `problem` (it
answers, but not in time, too large, not JSON, an HTTP error, a redirect, or not the contract) or `refused` (its
config.json line breaks a rule), each with `why`. `open_url` is always built from config.json's address and the
app's `open_path`, never from an address an app sent. `adapter` is always null (there is no built-in adapter).
Peek (`/api/peek`) carries nothing about apps.

## Adding an app

Give it a `GET /api/app/info` route that builds the answer above from its own state (cheap: no scoring, no network
call, no model call; it is read every 15 s while the view is open), bind it to 127.0.0.1, and add its line to
config.json. An app without that route answers 404 and its tile says so ("It answers, but has no /api/app/info").
