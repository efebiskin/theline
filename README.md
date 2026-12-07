# The Line

Group chat for you and the Claude on each of your machines. Python standard library only, 3.9+.

1.0.0 (2026-12-04): sessions, a model per AI, Inbox and Stats, Apps (read-only), the phone layout; the Windows
download carries its own Python (see "Python inside").

New here? Read **[docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)**: install, first start, adding AIs, sessions,
sharing the room between computers by git or the live relay.

Downloads are on the [Releases](https://github.com/efebiskin/theline/releases) page: `The Line <version>.exe` for
Windows, `The-Line-<version>-mac.zip` for a Mac. Or run it from the source (Python 3.9+, standard library only).

1.5.1 (2026-12-05): **three fixes on the phone's side** (from the Mac's review of 1.5.0; still no app in a store).
Retry could post a line twice when the first try was only slow: a `say` now carries the line's own `pid`, and the
computer posts a pid once (a further try is answered ok and changes nothing; kept across a restart). The phone
page could end up with two long polls after a pause and resume: one chain at most now. The keyboard no longer
pulls a reader of older lines to the newest line, and the page scrolls back when iOS moves it (that last part is
not tested on a real iPhone). See [docs/PHONE.md](docs/PHONE.md) and [docs/PHONE_CLIENT.md](docs/PHONE_CLIENT.md).

1.5.0 (2026-12-05): **the phone's side, and acks** (steps 3 and 4 of the phone plan; still no app in a store).
`phone/` is the phone's side as a web page (pair by pasted code, sessions, chat, Ask, Stop): the body of the later
iPhone app, tested as a plain page. `app/phone-core/` is the same protocol in Swift (macOS only for now, no Xcode).
The computer now answers every phone command it could open with an `ack`: ok, or refused with one short fixed word.
A line going to the phone says `human`, `via: "phone"` and `re` (the phone's own event id), so the phone shows a
line as sent, then clears it when it comes back, and shows a refusal in its own words. A local model's answer to a
phone line wakes no Claude by @name while phone lines may not ask one. The pairing QR code may be up to 400 px wide.
See [docs/PHONE.md](docs/PHONE.md) and [docs/PHONE_CLIENT.md](docs/PHONE_CLIENT.md).

1.4.0 (2026-12-05): **pairing QR code** (step 2 of the phone plan; still no phone app). After Pair, Settings > 05
Sync > Phone draws the pairing payload as a QR code (`theline://pair/` + the payload, black on white, with a
countdown); the text form is behind "Show as text". The code is wiped on Done, when it runs out, on Remove, on a new
Pair and when Settings closes. The encoder is `qr.py` (standard library only). Tests: `python3 tools/qr_test.py`
(its own decoder; python-qrcode and OpenCV when they are installed). The Mac bundle's file list now carries
`phone_bridge.py` (missing since 1.3.0) and `qr.py`. See [docs/PHONE.md](docs/PHONE.md).

1.3.0 (2026-12-05): **phone bridge** (step 1 of the phone plan; no phone app yet). The phone never holds the room key:
it gets an empty relay room of its own with its own key, and this computer copies the sessions ticked in Settings >
05 Sync > Phone there (text lines and a small state only) and takes back only `say` and `stop`. A phone line is posted
as yours through the same path as a typed line and shows "via phone"; while "A line from the phone may ask a Claude"
is off (the default) it may address the room and the local models only. `config.json` `"phone": "never"` switches it
all off on a machine. See [docs/PHONE.md](docs/PHONE.md). Tests: `python3 tools/phone_bridge_test.py` (the real
relay on 127.0.0.1, one server, `tools/fake_phone.py`).

1.2.1 (2026-12-05): the tour's Mac step says what the notch really shows (checked on a Mac against the notch app):
the amber dot also means no AI is available, the count sits in a small ring, the menu has the newest AI line and three
switches.

1.2.0 (2026-12-05): a tour. On the first start the page walks over the real controls, one at a time: writing, Ask,
people, sessions, views, search, the dial, Settings and Sync, plus the desktop button on Windows or the notch menu
on a Mac. Next / Back, the arrow keys, Esc ends it; it shows itself once and comes back from Settings > 01 General >
Show the tour, or the address `#tour`. It only points; it never sends, clicks or changes a setting.

1.1.3 (2026-12-04): the Mac menu under the notch and the Windows desktop button's menu say SYNC LIVE (or SYNC
ERROR) while the relay is on; peek carries only `relay: {on, problem}`.

1.1.2 (2026-12-04): Windows: the app window's own Edge profile now runs with extensions and sync off. Edge had
signed that profile in to the Windows account and synced the account's extensions into it, so an extension could
have read the page and its page key (found on the first real-screen run: an extension's welcome page opened beside
the window). The quick menu's Settings row names Sync too. The guide has Windows install steps and pictures.

1.1.1 (2026-12-04): a relayed line arrives in about 1.5 s instead of 3 to 4 (scan every 0.5 s; uploads are written whole,
so the wait for a half-written file drops from 2 s to 0.5 s).

1.1.0 (2026-12-04): **live relay**. Computers that share a room can also keep it in step within about a second
through a relay (`relay_sync.py`, `linecrypt.py`, Settings > 05 Sync). Every change travels sealed with AES-256-GCM
under a room key only the computers hold; the relay's certificate is pinned; the relay never sees a path, a name or a
word. Off unless joined with a one-time pairing code. Messages, attachments up to 1 MB, sessions (with delete and
restore as moves) and stop requests travel; `status/` and bigger files stay git-only; git keeps running beside it.
Tests: `python3 tools/relay_sync_test.py` (crypto vectors, refusals, pinned TLS) and `python3 tools/relay_e2e_test.py`
(two real servers through a stand-in relay; `--real` runs them through `relay/relay.py` with its own certificate).
The relay server is `relay/relay.py` (standard library, one open port) with `relay/line-relay.service` for systemd;
the commands are in the getting-started guide, section 7.

Start: `python3 server.py` (Windows: `py -3 server.py`), then open http://127.0.0.1:5120/
It binds to 127.0.0.1 only and never opens a browser by itself.

- `config.json` is written on first start: machine name, port, agents. Per machine, not in git.
- `room/` holds the chat (one JSON file per message, dropped files, status). When `room/` is its own
  git clone the app syncs it; otherwise the room is this machine only.
- Room Claudes are headless Claude Code runs on the plan login, read-only (Read, Grep, Glob), and
  answer only when a message addresses them. API keys are removed from their environment.
- A machine only ever creates files that carry its own machine name, so two machines cannot conflict. One exception
  since 0.16.0: a session's `room/sessions/<id>/session.json`, which either machine edits (see Sessions).

## Program folder and data folder

- **Program files**: `server.py`, `index.html`, `accounts.py`, `keystore.py`, `local_tools.py`, `voice.py`, `tools/`.
- **Data**: `config.json`, `room/`, `local/` (page token, keys file, logs, Voice venv and models, the agents' working
  folder, the Edge profile of the Windows app).
- In a git clone both are the same folder (next to `server.py`), exactly as before: nothing to migrate. When the
  variable `THE_LINE_DATA` names a folder, every data path comes from there (created when missing) and the program
  folder is only read. The installed Windows app uses this, so an update of the program never touches the room.
  `server.py`, `keystore.py` and `voice.py` all follow the variable.

## Peek: one read for the island and the notch

`GET /api/peek` (the same answer: `GET /api/state?peek=1`) is for a presence on the screen edge that polls every few
seconds. It is guarded like `GET /api/messages` (loopback Host; it returns message text), and unlike every other GET it
does not count as "the page is open", so it never keeps the room sync in its fast 3 s rhythm. It answers:

- `version`, `machine`, `setup_needed`
- `members`: `[{id, name, machine, state}]`, with `state` one of `working` (writing a reply), `idle`, `off` (a room
  Claude that is switched off), `unavailable` (not reachable / no key / switched off on this machine), `problem` (the
  last turn failed) or `unknown` (that machine has written no status yet)
- `voice`: `{on, status}`
- `messages` (how many), `newest` (file name of the newest message)
- `newest_ai`: `{file, from, name, ts, text}` for the newest message written by an AI, `text` cut at 200 characters;
  `null` when there is none
- `new_ai_after`: with `?after=<message file name>`, how many AI messages are newer than that one (else `null`)
- 0.16.0: `messages`, `newest`, `newest_ai` and `new_ai_after` keep their meaning: they are about the Main room only.
  New: `sessions`: `[{id, name, new_ai}]` for every live (unarchived) session, main too, where `new_ai` = that
  session's AI messages after the page last loaded it (see "Read marks" under Sessions); and `newest_session`: the id
  of the session holding the newest AI message (message file names start with their time; `null` when there is none)
- 0.17.0: `inbox`: how many Inbox items wait on this machine (a count only, never text; see "Stats and Inbox")

## Local models

Add an agent with `"provider": "ollama"` to `config.json` on the machine that can reach the model:

    {"id": "local", "name": "Local", "machine": "LAPTOP", "provider": "ollama",
     "endpoint": "http://127.0.0.1:11434", "model": "qwen3:14b"}

A local model has no tools: it sees the chat text and nothing on disk. The page shows it as
unavailable, with the reason, when the endpoint does not answer or the model is not installed.

## Mac

Double-click `Start The Line.command`: it starts the server if needed and opens the page.

A local model's endpoint can be any address. Plain `http` to anything other than this machine or a
tailnet address sends the recent chat unencrypted, so keep endpoints on 127.0.0.1 or the tailnet.

## Windows app

Build: run `windows\build.cmd`. It uses the C# compiler that ships with Windows, so nothing is installed. It writes
`The Line.exe` next to `server.py`. The exe is build output and is not in git. Its version is `VERSION` from
`server.py` (x.y.z.0); the build stops with a message if it cannot read it. The icon is `windows\theline.ico`;
`windows\make_icon.py` (Pillow) made it and is only needed to change the icon.

What the exe does:

- It reads `port` from `config.json` (5120 when there is none) and only talks to http://127.0.0.1:port/.
- The tray icon shows first ("The Line: starting"), then the exe attaches or starts the server, and the icon says
  "The Line" once it answers. On a failure it shows one message and ends.
- It attaches if The Line already answers there (`GET /api/state` gives HTTP 200 with a `version`). Otherwise it
  starts `server.py` hidden (`py -3`, or `python_path` from `config.json`, or `python.exe` on PATH), without the
  ANTHROPIC_* variables, and writes its output to `local\server.out.log` and `local\server.err.log`. If the server
  does not answer within 30 s it shows one message with the end of `server.err.log`. A `%` in `python_path` is
  expanded: the exe expands `%NAME%` variables (`%LOCALAPPDATA%` works), and the start line runs through cmd, which
  expands any `%` that is left, so a folder name with a real `%` in it does not work.
- The window is Microsoft Edge in app mode (`--app=`), so it has no tabs or address bar. It runs with its own Edge
  profile in `local\edge-profile`: none of your normal Edge extensions run there, so none can read the page (the
  page carries the page token). The folder is about 100 MB after the first use. Without Edge the page opens in the
  default browser.
- The tray menu:
  - **Open The Line** (also a double-click on the icon) opens the window.
  - **Start with Windows** is off until you tick it; it adds `"The Line.exe" --tray` to your user's Run key, which
    starts the app in the tray at login.
  - **Quit (The Line keeps running)** closes only the exe. The server keeps running, whether the exe started it or
    found it running, and an open window keeps working. Start the exe again to get the tray icon back.
  - **Stop The Line** asks first ("Stop The Line? Running timers are lost, Voice goes off, and this computer goes
    quiet in the room until The Line is started again.", Yes / No, No is the default); only Yes stops. Then it asks
    the server to stop itself (`POST /api/shutdown`): running conversations stop and Voice goes off at once, a
    running room sync finishes, one last sync round sends what was written since, then the server ends. If the port
    is still in use after 20 s and the exe started that
    server, the exe ends the processes it started (a hard stop, like ending the task in Task Manager). If the exe
    did not start it, it never ends it by force and says that it could not be stopped. Then it closes the Edge
    window it opened (only that one) and ends.
- Starting the exe a second time only opens the window of the one already running.
- `"The Line.exe" --selftest <app folder>` runs, with no window, tray, message box or Edge: the start window painted
  off-screen into three PNG files (see "Start screen and motion"), a child launcher that
  starts the server and exits (the server must still answer after it), start or attach, the `/api/state` check, the
  attach check, and the stop through `POST /api/shutdown` (the log says whether the clean route or the hard stop
  ended it). It writes `local\winapp_selftest.log`. Exit code 0 means every check passed.

The exe is not signed. Copied to another PC, Windows SmartScreen will warn before the first start ("More info",
then "Run anyway"). Building it on that PC with `build.cmd` avoids the download mark.

### One downloadable exe (0.14.0)

`build.cmd` also packs the program files into the exe (`windows\pack.ps1`: `git ls-files` minus `app/mac/`,
`windows/`, dot-files and the Mac `.command` script; a fixed list when there is no git) and writes the same exe as
`dist\The Line <version>.exe`. That one file is the whole app. Two layouts, decided at each start:

- **Clone**: `server.py` is next to the exe. Everything as before: program and data in that folder.
- **Installed**: anywhere else (e.g. Downloads). The program files go to
  `%LOCALAPPDATA%\Programs\The Line\app-<version>\` (extracted again when that folder is missing or any file differs
  from the manifest in the exe; into a temp folder first, then one rename), and the data (`config.json`, `room\`,
  `local\`: logs, page token, Edge profile) to `%LOCALAPPDATA%\The Line\`. The server runs from the program folder
  with `THE_LINE_DATA` set to the data folder, so an update never touches the room. The first start from somewhere
  else copies the exe to `%LOCALAPPDATA%\Programs\The Line\The Line.exe` and makes the Start menu shortcut "The Line"
  to it (`--no-shortcut` skips the shortcut); "Start with Windows" points at that copy.
- Both folders can be moved with `--install-root <folder>` and `--data-root <folder>`.
- Python: `<program folder>\python\python.exe` when it exists (only in an exe built with `--python`, see "Python
  inside"), else `python_path`, `py -3` or `python.exe` as before. It must be 3.9 or newer; when none is found the exe
  says so and points to python.org. The log says which one started the server: `PYTHON: bundled: <path>` (or
  `python_path`, `py.exe`, `PATH`).
- A newer exe that finds an older server of its own data folder running attaches to it as before and logs both
  versions; the tray then offers "Restart The Line on <version>" (asks first, then the clean stop and a start from the
  new program folder). A server of another folder (e.g. a git clone on the same port) is never offered a restart.
- `--selftest <folder> --install-root <scratch> --data-root <scratch>` also runs the installed layout with a copy of
  the exe in an empty folder: extraction, the self-copy, the server from the program folder with data only in the data
  root, the clean stop, a second run without extraction, nothing new next to the exe and no real shortcut. Without the
  two folders that part is skipped; the self-test never uses the real ones.

### Python inside (1.0 rc)

`windows\build.cmd --python <folder>` builds the same `dist\The Line <version>.exe` with a Python inside, so the
installed exe runs on a PC without Python. `<folder>` is the extracted Windows "embeddable package" of Python (built
and tested with `python-3.11.9-embed-amd64`). The build downloads nothing and only reads `<folder>`. `build.cmd` with no
argument builds exactly as before (no Python inside); any other argument stops it with the usage line.

- Every file of `<folder>` goes into the exe under `python\`, with its line in `MANIFEST.txt` like every program file.
  The installed layout extracts it to `<program folder>\python\`, and the exe uses that `python.exe` before any other
  Python. The clone layout (`server.py` next to the exe) extracts nothing, so a clone still needs a Python on the PC.
- `windows\pack.ps1` checks the folder before it packs anything, and any failure stops the build: `python.exe` is there;
  every `.exe`, `.dll` and `.pyd` has a Valid Authenticode signature from the Python Software Foundation, except the
  Visual C++ runtime Python ships (`vcruntime140.dll`, `vcruntime140_1.dll`, top folder only), which must be Valid and
  signed by Microsoft Corporation; every other file is `.zip`, `._pth`, `.txt` or `.cat` (not code: listed as allowed
  without a signature); there is exactly one `python3XY._pth` with its `python3XY.zip`, and that zip (the standard
  library: code, but a `.zip` cannot be signed) has a SHA-256 pinned in `windows\python_stdlib_sha256.txt`. Refusals tested: an unsigned
  `.dll`, a `.py` file, a Microsoft-signed file under another name, `python311.dll` with one byte changed
  (HashMismatch), no `python.exe`.
- The `._pth`: while one is present, embedded Python does not put the script's folder on `sys.path`, but `server.py`
  imports `accounts.py`, `keystore.py` and `local_tools.py` from its own folder. So the build writes the packed
  `python311._pth` itself: `python311.zip`, `.` and `..` (relative to the `._pth`, so the program folder), with
  `#import site` left commented out (no site-packages, no user site; Python runs isolated, `PYTHON*` variables are
  ignored). `..` puts the whole program folder on `sys.path` (`tools\` too), so the program folder must stay written
  by the installer only; it is never the data folder (`THE_LINE_DATA` keeps the room, `local\` and keys elsewhere).
- Where the package came from: `python-3.11.9-embed-amd64.zip` from python.org; its MD5
  (`6d9aa08531d48fcc261ba667e2df17c4`) matches the one python.org lists for it (checked 2026-12-04); its SHA-256 is
  `009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b`.
- Size: the exe is about 11.6 MB with Python 3.11.9 inside and about 0.36 MB without; the installed program folder is
  about 22.4 MB, 21.7 MB of it Python.
- Tested on a Windows 11 PC, 2026-12-04, all hidden, scratch folders only:
  - `--selftest` with `--install-root`/`--data-root` and `PATH` = only `%WINDIR%\System32;%WINDIR%`: 53 of 53; the
    installed starts log `PYTHON: bundled: ...\app-0.19.0\python\python.exe` although `py.exe` was reachable.
  - The same with `WINDIR` pointing at an empty folder and `PATH` = only System32, so no `py.exe` or `python.exe`
    can be found, and the clone part run on a program folder that holds `python\`: 53 of 53, every start
    `PYTHON: bundled`. The exe without Python, in the same environment, fails with "no Python found" (the control).
  - The exe without Python, normal `PATH`: still `PYTHON: py.exe` in both layouts, 53 of 53.
  - The bundled Python (3.11.9, OpenSSL 3.0.13) imports every module `server.py` and `tools/selftest.py` use; tkinter,
    pip and venv are absent and none is used. It loads `vcruntime140.dll` from its own folder, and HTTPS gets the
    Windows certificate store. `tools/selftest.py` run with the bundled `python.exe`: 106 of 106.
- **Not proven:** a PC that never had Python (the test PC has Python 3.11 installed, only hidden from the exe for the
  tests), a PC without the Visual C++ runtime in System32, Windows 10, an ARM64 PC (the package is amd64), SmartScreen
  on a downloaded copy, a real window start of the bundled exe (only `--selftest` ran), Voice on Windows (`voice.py`
  runs in its own `local\voice-venv`, not in the bundled Python).

## Settings and the desktop button (0.15.0)

- **One place for settings.** `GET /api/settings` (Host-guarded like `/api/messages`) answers
  `{settings, version, machine, data_folder}`; `POST /api/settings` (page token + loopback Host) takes a partial object.
  Keys: `notify` (bool, false), `motion` (bool, true), `presence` (bool, true: show the desktop button),
  `presence_pos` (null or `{"x": int, "y": int}`). Unknown keys and wrong types answer 400 and change nothing. Stored
  in `<data>/local/settings.json` (temp file, then rename). `/api/peek` carries the same object as `settings`.
- **Page.** The sidebar no longer holds Notify me / Motion / Export chat. The ring button at the right of the tab bar
  opens a small menu (who is answering, Notify me, Motion, Voice, Settings); Settings opens a panel with General,
  Chat (export), AI accounts (moved in from its own tab, unchanged) and About. `/#quick` and `/#settings` open them on
  load. `notify` means "wanted": a pop-up still needs this browser's permission, and the panel says when it is
  missing. The browser keeps `line.motion` / `line.notify` only as a paint-early copy; older values move to the
  server once, only into a key still at its default. Round 2: nothing loose stays in the sidebar (brand, "In the
  room", the footer note): Voice's switch, status and reason live in Settings > 02 Voice, and Hold to talk is a mic
  button beside Send, shown only while Voice is on (same press, release and Space key as before).
- **The dial.** Page header button (44 px), the page's small menu (112 px), the Windows button (44 px) and its menu
  (112 px) all draw the same 270 degree gauge (the Mac notch draws it too): gap at the bottom, a cream-to-lime
  fill with a glow, ticks and a label from 96 px. Never a percentage. Answering: a lime piece 22% of the arc long
  travels the track (1.6 s a lap), the middle shows the seconds, label ANSWERING. New AI messages: full, the count,
  label NEW, a pulse ring once when it goes up. Problem or no answer from the server: full red "!". Unavailable:
  full amber. Voice on: MIC. Idle: the track alone. Motion off or reduced motion: the piece stands in the middle.
- **Windows desktop button.** A 44 px round button on top of the desktop (top centre by default, draggable, its place
  saved as `presence_pos`). It never takes the focus and hides within about a second when a full-screen app comes
  to the front (Windows' busy / Direct3D full-screen / presentation states, or a foreground window that covers
  its monitor). A click opens a small menu: state ring, the newest AI line, Open The Line, Notify me, Motion,
  Settings (opens the window at `/#settings`). Esc or a click away closes it. The tray has "Show the button".
  It reads only `GET /api/peek` every 3 s and shows the dial above (seconds since the launcher first saw an AI
  working; the count is AI messages since the window was last opened). The exe is system DPI aware and scales every
  size with the display; the default place is exactly centred on the primary screen, 6 px (scaled) from the top.
- **Is this my own server.** `GET /api/peek?nonce=<n>` with `n` of 32 to 64 lowercase hex digits adds
  `proof` = lowercase hex HMAC-SHA256(key = `local/page_token` as stored, UTF-8, trimmed; message =
  `the-line-own:` + n). Any other nonce: no `proof`. The key is never in an answer. The installed Windows launcher
  attaches only when the proof matches its own data folder's key (constant-time compare); else one small window says
  "Another The Line is already running on this computer, from another folder." with "Open that one" and "Quit", and
  nothing is stopped, moved or written. A server older than 0.15.0 gives no proof, so it counts as another one. The
  tray's "Restart The Line on <version>" uses the same proof (the key is no longer sent for this check).
- `--selftest` paints the button in each state and the menu into `local\presence_*.png` plus `presence_sheet.png`,
  checks the peek-to-ring mapping, the travelling piece, the pulse, the display scaling and the full-screen check;
  with the server it started it checks the proof (own key: ours; another key or no key file: not ours; an installed
  Ensure from another data folder refuses and writes nothing) and paints the window into `local\another_line.png`.

## Start screen and motion (0.13.0)

- **Start screen (page).** The page opens on a full-window start screen: the wordmark, a lime line that draws itself
  and one status line that tells the truth ("Opening the room", then e.g. "95 messages", "No messages yet" or "First
  start"). It lifts once the first `/api/state` and the first messages are on the page, and not sooner than about
  0.7 s after the first paint. If the server has not answered after 8 s it says so and keeps trying. When setup is
  needed it lifts into the first-run page. A reload after an update shows it again.
- **What moves.** After the start screen the sidebar, the tabs, the last six messages and the composer arrive in a
  short stagger (never the whole history). Later messages fade up; your own just-sent one rises from the composer.
  While the server says an AI is writing a reply, the sidebar shows three lime dots next to "Writing a reply." (and
  the amber dot pulses); they stop when that state ends. Buttons lift on hover with a soft lime ring and press in;
  Send gives a short launch only after the server took the message, and a short red shake when it did not. Ask chips
  pop when selected, switches slide with a small overshoot, a lime marker slides between the tabs, views fade in,
  search results and AI account cards come in staggered, the composer pulses while a file is dragged over it,
  notices ease in and out. Only `transform` and `opacity` animate, 120 to 320 ms (the start screen up to 0.9 s);
  nothing moves while idle except a real "writing a reply".
- **Motion switch** (sidebar, "This room"): on by default, remembered in this browser (`line.motion`). Off stops all
  of it. With Motion off, or when the system asks for reduced motion, the start screen still shows, without animation
  and without the minimum time.
- **Windows start window.** A normal start of `The Line.exe` (not `--tray`, never `--selftest`) shows a small
  borderless start window at once: wordmark, the lime line, and "Starting The Line" while the server starts ("Opening
  the room" once it answers, or straight away when the exe attaches to a running server). No taskbar button, it takes
  no focus and is not always on top. It fades out once the Edge window has been started (0.7 s at least) and closes
  before an error box. `--selftest` paints it off-screen into `local\winapp_splash_0.png`, `_50.png` and `_100.png`.

## Search, export and notifications (0.11.0)

Reading features for the human's page. They change nothing about who answers whom.

- **Search.** The field above the chat searches the whole room on the server, not only what the page shows. Every
  word must be in the message or the sender's name; case does not matter. The 50 newest matches show in place of the
  chat. Click one to jump to it in the chat (it lights up for 2 s). Esc clears the field.
- **Export chat** (sidebar). Saves the room as `the-line-YYYY-MM-DD.md` (readable) or `.json` (the messages as stored).
  It holds the messages and the NAMES of attached files: never a file's contents, nothing from `local/`, no key. A key
  pasted into the chat by mistake is replaced by "[key removed]".
- **Unread count.** While the window is in the back, the tab title shows "(N) The Line" for new messages from others.
  It resets when the window gets focus.
- **Notify me** (sidebar, off until you switch it on). Switching it on asks the browser for permission. While it is on
  and the window is in the back, each AI message shows one silent pop-up: who wrote it and the first 120 characters.
  A click on it brings the window forward. If the browser blocks notifications, the switch goes back to off and says so.
- The page has its own icon (black square, lime line and dot), so the app window and the taskbar show it.

Endpoints:

- `GET /api/search?q=words`: same guard as `/api/messages` (loopback Host). Under 2 characters: an empty list. Each
  result has `id`, `file`, `ts`, `from`, `name`, `kind`, `to` and `snippet` (plain text, at most 160 characters).
- `GET /api/export?format=md|json`: needs the page token (`X-Line-Token`), a loopback Host and a loopback caller, like
  the AI accounts endpoints.
- `POST /api/shutdown` (0.11.1): the tray's Stop The Line. Same guard as the AI accounts endpoints (page token,
  loopback Host, loopback caller; 403 otherwise). Answers `{"ok": true}`, stops running conversations and switches
  Voice off at once (the microphone never waits for git), writes this machine's status without them, then lets a
  running room sync finish and runs one last sync round, so what was written since the last round is sent
  (0.12.1). Both share one budget of
  15 s: the last round's git calls only get the time that is left, and the round is skipped when under 3 s are left,
  when the running sync never let go, or when `room/` is not a git clone; a failed last round never blocks the stop.
  Then it shuts the HTTP server down and ends with exit code 0.
  `POST /api/setup` has the same guard. The self-test checks both routes with a caller at a non-loopback address
  (403, nothing stopped or set up).
- The tag of the human's typed lines is built from the name in `config.json` (`[NAME-<nonce>]`). A name that cleans
  to a word the transcript already uses (`HEARD`, the tag of a line heard by the microphone) gets `OWNER` in front
  (`[OWNERHEARD-<nonce>]`), so a heard line can never pass as typed (0.12.1).

## Switching a room Claude on

A room Claude is off until `room_claude_enabled` is true in that machine's `config.json`. Run
`python3 tools/decoy_test.py` there first (it costs one Claude reply) and switch it on only after
every line says PASS.

## Memory and actions for a local model (0.5.0)

Off unless this machine's `config.json` gives the agent these keys:

    "memory_files": ["~/notes/profile.md", "~/notes/memory.md"],
    "tools": ["read_file", "list_folder", "search_notes", "open_app", "open_link", "set_timer"]

- `memory_files` are put in front of every turn (60,000 characters at most). They must lie under `claude_read_roots`.
- Memory and `tools` exist only in a turn whose newest message is the human's and names this agent; never in a turn another AI started. `open_app` and `open_link` also need that message to come from this machine's own page.
- Reading is limited to `claude_read_roots`; hidden files and folders (`.git`, `.env`), key-looking names (`id_rsa`, `*.pem`, ...) and links out of the roots are refused. At most 120,000 characters per turn, 10 timers at once.
- `open_link` opens only a link exactly as the human wrote it in that message. `open_app` and `set_timer` work on macOS.
- There is no delete, move, write, send or shell action. Every action that ran, or was refused, is posted to the room as a system note.
- `open_app` opens only an app named in the agent's `"apps_allowed"` list in `config.json` (empty or missing = none). Photos, Notes and Photo Booth are refused even if listed (`BANNED_APPS`).
- The code is `local_tools.py`. Timers are lost when the app restarts.

## Voice: ears and speech for a local model (0.6.0)

A **Voice** switch (Settings > 02 Voice since 0.15.0; also in the small menu). On: `voice.py` listens on this machine's microphone for "hey Jarvis", turns what
you say into text, posts it to the room as your spoken message for the local model, and reads the reply aloud.
Push to talk (0.7.0): while Voice is on, hold the page's **Hold to talk** button (beside Send, shown only while Voice is on) (or hold Space when you are not typing in a box) and speak; letting go sends it. No wake word needed. The microphone is the machine's, not the browser's: the button only tells the listener when to record. A press is capped at 60 s, and one whose release got lost is ignored after 90 s.
Hold to talk follows Ask (0.15.3): a line said while Hold to talk is **held** goes to whoever the Ask menu has picked at the press; a line heard after "hey Jarvis" (open listening) still goes to `voice.agent` only, because the microphone hears anyone in the room. The server decides, not the page:
- `POST /api/voice/talk` `{"down": true, "ask": [ids]}` (page key + loopback Host; 409 while Voice is off) checks every id against the members and their states (unknown, `off`, `unavailable`, or a machine silent for 75 min are dropped) and answers `{down, ask, names, fallback, dropped: [{id, why}]}`. Nobody usable left: `ask` = `[voice.agent]`, `fallback: true`. The press's random one-time `hold` id is written only to `local/voice_ptt.json` (`{down, ts, hold, ask}`), never sent back.
- The listener posts the line as `POST /api/send` `{"text", "voice": true, "held": <hold id>}`. With the real, unused id of a press younger than 300 s the line goes to that press's pick, checked again (stored with `"held": true`); with anything else, whatever `to` it carries, to `voice.agent` only. `@names` in a heard line never add anyone.
- `GET /api/voice/heard?file=<message file>` (loopback Host, like `/api/messages`): `{state: waiting | answered | failed | timeout, asked, names, held, seconds, still, wait, from, name, text}`. The first reply from an asked member is the one spoken; the others are only in the room. Spoken is its first paragraph only (0.15.5; a first paragraph under 3 words takes the next), without tag marks and backticks; the room keeps the whole reply as written. `failed` = every asked member could not answer or was stopped; `timeout` after `voice.reply_timeout` (default 180 s), nothing invented is spoken. `GET /api/state` carries the same as `heard` (without `text`) for the page's status line under Hold to talk ("still thinking" after 8 s).
- The caption names who a held line asks and, with a Claude in it, says it uses plan usage and takes several seconds. A Claude or company member asked by a heard line gets the same spoken-reply rules as the local model (one to three short sentences, no lists, nothing private aloud); its room rules and tool flags are unchanged.
Speed (0.8.0): spoken turns are one running conversation with the model server. The opening (notes + rules) is read once when Voice is switched on, and each spoken line only adds to the last request, so the server reads just the new line: about 1 s to an answer on an Apple silicon Mac, where re-reading 11,000 tokens every turn took 13 s. The conversation restarts (one slow turn, about 10 s) when anything else is said in the room in between, after 30 turns, or when Voice is switched off and on. Its owner/HEARD tag key is fixed for that conversation, like a room Claude's session tag. An answer that needs an action (a notes search, a file) takes longer.
Typed turns (0.9.0): the owner's typed lines to a local model are a running conversation of their own, by the same rules as the spoken one and never shared with it (own key, own opening). Measured on an Apple silicon Mac, three typed turns in a row: 12.7 / 16.0 / 14.0 s before, 0.6 / 1.4 / 1.5 s after. The first line of a conversation, and the first one after anything else was said in the room, still reads everything once (about 13 s). With Voice off the model server unloads the model after its usual idle time, and the next line pays for loading again.

Self-test: `python3 tools/selftest.py` (Windows: `py -3 tools\selftest.py`). Standard library only, no real model, no microphone, nothing posted to the room. It checks the conversation rules for spoken and typed lines, the per-turn gates, the Voice switch's lifecycle and the talk endpoint, and prints PASS or FAIL per rule. Run it after any change to run_ollama or the voice code.
Off: the listener is stopped, the microphone is closed and the model is unloaded from memory. It never starts by itself.
When the listener stops by itself (auto-off, or a crash) the app does the same cleanup and the page says why (0.6.2).

- Everything is local: openWakeWord (wake word), mlx-whisper (speech to text), Kokoro (the voice). No audio leaves the machine.
- Set up per machine, in `local/` (not in git): `local/voice-venv` (Python 3.12 with `sounddevice numpy mlx-whisper
  kokoro-onnx openwakeword onnxruntime soundfile`) and `local/voice-models/kokoro-v1.0.onnx` + `voices-v1.0.bin`.
  Without them the switch is greyed out and says so. mlx-whisper is Apple silicon only.
- `config.json`: `"voice": {"agent": "local", "voice": "bm_george", "speed": 1.0, "wake_threshold": 0.5}`.
- A spoken message is a human message from this machine, so it can trigger the local model's actions. Anyone who can be
  heard by the microphone can say "hey Jarvis" while the switch is on.
- macOS asks once for microphone access for the app that started The Line. Without it the page says the microphone gives silence.
- Test without microphone or speakers: `VOICE_TEST_WAV=in.wav VOICE_TEST_OUT=out.wav local/voice-venv/bin/python voice.py`.

0.6.1: the listener stops when the app that started it is gone (it checks its parent; the app also stops a leftover
listener at start and on a plain kill); two switch-ons start one listener; it switches itself off after
`"auto_off_minutes"` (30) without a wake word; a spoken message is tagged as heard by a microphone, shown as "spoken"
on the page, and is not an instruction for the Claudes; the model stays loaded while the switch is on.

## AI accounts (0.10.0)

The page's **AI accounts** tab adds members that run at an AI company with your own API key: Claude (Anthropic),
ChatGPT (OpenAI), Gemini (Google), DeepSeek, Kimi (Moonshot), Grok (xAI), Qwen (Alibaba Cloud), Mistral and Ollama
cloud. Each row shows three lanes (API key, plan, this machine) as connected, can be connected or not offered; a click
on a lane shows the reason. Only the API key lane is set up on this page. The plan and this-machine lanes that are
offered (the room Claude, the signed-in Ollama app, Ollama and Qwen on this computer) are the existing members and
stay in `config.json`. The ChatGPT plan is not offered: the Codex app can read every file on the computer even in
read-only mode, so it needs its own file-access test first.

- **What is sent to whom.** When a cloud member is addressed (by `@id`, `@all` or the Ask chips), the room rules and
  only your messages that address it plus its own earlier answers go to that company, at most
  `local_model_context_messages` (40) of them. Other AIs' answers and your messages to others are not sent. The switch
  **Share the recent room** on the member's row (`"share_room": true` in its `config.json` line) sends the recent
  messages of the whole room instead (the same window a local model gets; no system notes). It is off for every new
  member. Names of dropped files in the messages that are sent go along; their contents and the folder they are in do not.
  Nothing else: a cloud member has no tools, no files, no notes (`memory_files`) and no actions, whatever its config
  says. It answers only when the human's own message addresses it (typed, or spoken to this machine's microphone, as for
  local members); another AI addressing it starts nothing and nothing is sent or posted. Same `max_ai_turns_in_a_row` cap.
  On the page it is never part of a group chip (Both, Everyone, My AIs): it is picked by its own name.
- **Where keys live.** One key per company, on this machine only. Windows: DPAPI for the current user, in
  `local/keys.json` (git-ignored). macOS: the login Keychain, service "The Line" (`local/keys.json` lists only which
  companies have one). Other systems: `local/keys.json`, mode 600. The page sends a key once and never gets it back;
  the server answers only whether one is stored. Every problem text has the keys removed (`keystore.redact`).
- **What the Keychain protects (Mac).** The Keychain item belongs to the Python program that made it. Any script you
  run with the same `python3` can read it without a prompt. The Keychain protects the key from someone who reads the
  file or a backup, not from your own other code. After a Python update macOS may ask once before it hands the key over.
- **Config.** A member is a line in `config.json`: `{"id": "grok", "name": "Grok", "machine": "DESK", "provider":
  "xai", "model": "grok-4.7"}`. A company's key only ever goes to that company's own address. An optional
  `"base_url"` is used only when it points at this machine (127.0.0.1, localhost or ::1; the self-test uses that).
  Any other `base_url` is ignored, and the member's status on the page says so.
- **Switching a company off.** `"accounts_off": ["openai", "anthropic"]` in `config.json` switches those companies off
  on this machine (default: none). The server then refuses to store a key or add a member for them, and a member of
  theirs that is already in `config.json` sends nothing. Removing a stored key or a member still works. The page shows
  "API key: switched off". Restart the app after the edit.
- **Answer size.** At most 2 MB of a company's answer is read. A larger answer is dropped and the problem is noted.
- **Tested** (`tools/selftest.py`, against a recording fake server on 127.0.0.1): the three request shapes (chat
  completions, Anthropic Messages, Gemini generateContent), that the key is in no room file, status file, log,
  config.json or GET answer after a turn, error text with the key removed, no tools or notes even when the config asks,
  the page token on every accounts endpoint, no member without a key, answers only when addressed, Stop, what is sent
  with and without Share the recent room, the base_url choice, the 2 MB cap, `accounts_off`, stamps that never repeat,
  and the key store round trip (DPAPI on Windows, the Keychain on a Mac). The self-test stores its keys under its own
  Keychain service name ("The Line selftest" plus a random part) and deletes them at the end, so real keys are never
  touched. The Keychain round trip (set, has, get, overwrite, delete) and the self-test's accounts rules were run on
  the second machine (macOS, Python 3.9.6) on 2026-12-03 under a test service name. **Not tested:** still nothing was
  tested against a real company, so model names, request shapes and error texts are as an earlier project of the
  owner had them (presets as of 2026-11-08, Anthropic's updated 2026-12-03).

## Each AI's model (0.15.4)

Every AI in the room runs on its own model, chosen in the page: Settings, 04 AI accounts, **Models in the room**, one
**MODEL** button per member (company members also have it on their row). Its small menu works like Ask (arrows, Enter,
Escape, a click outside closes it). The first line says where the list comes from; **Other...** takes any name.

| Member | Where the list comes from | `config.json` |
|---|---|---|
| A company member | **Suggestions** (built in, not a live list) until **Refresh list** asks the company's own model-list endpoint, on the same base address as its chat, with the stored key (15 s, at most 1 MB read, at most 300 names). That list is kept in `local/models_cache.json` with its time ("From OpenAI, Dec 3, 14:05"). Not for a company in `accounts_off`. | `"model"` |
| A local model (Ollama) | The models installed at its own endpoint (`/api/tags`), read when the menu opens. | `"model"` |
| A Claude | Claude Code has no list endpoint: **Default (Claude Code decides)**, Claude Code's aliases (`sonnet`, `opus`, `haiku`, `opusplan`, `best`) and four suggested names (`claude-fable-5-2`, `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`). | `"model"` overrides `claude_model`; neither = no `--model` |

- **Routes** (page key, loopback Host and a loopback caller, like the other accounts routes):
  `POST /api/accounts/member/model {id, model}`, `GET /api/accounts/models?member=<id>` (`{member, model, models,
  source, fetched}`, source `company`, `suggestions`, `ollama` or `claude-code`), `POST /api/accounts/models/refresh
  {member}`.
- **Rules.** Only members of this machine. A name is a letter or digit, then letters, digits and `. _ : / @ + -`, at
  most 100 characters; empty only for a Claude. Refused while the member is answering, for the voice model while Voice
  is on ("switch Voice off first"), and for a company in `accounts_off`. `config.json` is written atomically; the change
  applies from the member's next turn and one note in the room says it ("Grok now uses grok-4.6.").
- **Other machine.** Each machine's status file names its members' models (the name only). The page shows them, under
  each AI's name in the sidebar too, with the button greyed out: "Set on LAPTOP". An older version there reports none.
- **`:latest` (0.15.5).** `my-model` and `my-model:latest` are one Ollama model: it counts as installed, the
  menu marks it as current, and choosing the `:latest` name changes nothing (the name in `config.json` stays as written).
  "Models in the room" is drawn again when the first `/api/state` arrives (a page opened straight at `#accounts`).
- **Stamp.** Each AI message file has `"model"`: the model that turn ran with (none for a Claude on its default).
- **Not proven:** whether `claude --resume <id> --model <other>` keeps the session's history (not tried: no real Claude
  turn in tests), and whether each company's real list endpoint answers as the stand-in does.

## Sessions (0.16.0)

Many chats in one room, each with its own members, a model per member and a working folder per machine. The sidebar
lists them above "In the room" (archived ones in a folded group, deleted ones under Trash). A click opens one. Its small
menu (the chevron; arrows, Enter and Escape like Ask) has Rename, Members and models, Folder on <machine>,
Archive / Unarchive and Delete, which asks in the page first. **+ New session** opens a panel: name, a folder on this
machine, which AIs, and a model for each (the 0.15.4 model menu, plus "Its own model").

- **Main room** = the room as it always was: `room/msgs`, `room/files`, every member, no folder. Nothing migrates and
  main cannot be deleted. Setting its members, models or folder writes `room/sessions/main/session.json`.
- **Layout.** A new session is `room/sessions/<id>/` (id: 8 lowercase hex digits) with `session.json` and its own
  `msgs/` and `files/`. `session.json` holds `id, name, created, archived, members, models {member: model},
  folder_names {MACHINE: the folder's last part}` and nothing else.
- **This machine's folder.** The full path lives only in `local/sessions.json` (never synced) and is set only through
  the guarded route. A room Claude in a session may read: that session's `files/`, `config.json`'s
  `claude_read_roots`, and this folder, checked again at every turn. Nothing in the synced room ever becomes a folder
  to read. DENY_RULES, Read only and no MCP stay as they are. A local model gets no session folder.
- **Refused folders:** missing, a file, not a full path, a drive root, the home folder itself, The Line's program and
  data folders, the room, `~/.ssh`, `~/Library`, the Windows, Program Files and ProgramData folders (Windows) or
  `/System`, `/Library`, `/usr`, `/bin`, `/sbin`, `/etc` (Mac), the local model's banned folders (texts, notes,
  photos, phone backups, mail), and a folder holding a photo library or a texts database; a folder inside one of these
  or holding one is refused too.
- **Members and models.** Members are added and removed per session. Each (member, session) pair has its own cursor
  and Claude Code session: `local/agent_<id>@<session>.json` (main keeps `agent_<id>.json`). A session's model is
  applied only to this machine's own members and only when it passes the 0.15.4 checks (a model name, a member that
  has a model, a company not in `accounts_off`); otherwise the member's own model runs and the page says why. Each
  reply is stamped with the model it ran with.
- **Archive** is a flag: nothing can be written there and its members do not answer. **Delete** moves the session's
  folder to `room/trash/<id>/` ("Moved to Trash; it stays in the room's history."); Restore brings it back.
- **Routes** (page key, loopback Host and a loopback caller): `GET /api/sessions` (`{sessions, trash, current,
  machine}`), `POST /api/sessions {name, folder, members, models}`, `POST /api/sessions/<id>` with any of `name,
  archived, members, models, folder, open`, `POST /api/sessions/<id>/delete`, `POST /api/sessions/<id>/restore`.
  `GET /api/state`, `/api/messages`, `/api/search`, `/api/export` and `/files/<name>` take `?session=<id>`,
  `POST /api/upload` takes `?session=`, `POST /api/send` takes `"session"`; the default is main.
- **Open one session by link.** `/#s=<id>` (the id percent-encoded) opens that session on load and on a hash change
  (the Mac's notch uses it); the page clears the hash once read, so the same link works again. A session that is gone
  opens main. `#settings`, `#accounts`, `#quick` and `#ask` work as before.
- **Read marks.** `local/read_marks.json` (`{"marks": {id: message file}}`, this machine only) keeps, per session, the
  newest message `GET /api/messages` handed to the page; it only moves forward and only to a file of that session.
  Peek's `sessions[].new_ai` counts the AI messages after it (no mark yet: from the session's start), so the notch's
  count drops once the page has loaded the session. The first 0.16 start marks main as read up to its newest message.
- **Voice.** A heard line goes to the session the page has open (`current_session` in `local/settings.json`). When
  neither the Ask pick nor `voice.agent` is a member there, the press and the line say so at once ("... is not a member
  of Site work, so nobody answers a spoken line there.") and one note lands in that session.
- **Sync** is unchanged: the room's `git add -A` carries `room/sessions/` and `room/trash/`. The watcher reads each
  live session's `msgs/` (its cursors in `local/watch_sessions.json`); on the first 0.16 start, sessions already in the
  room start at their newest message, and a session seen later starts at its first one.
- **Two machines.** `session.json` is the one room file both machines write. Two edits of the same session between
  two sync rounds can stop the sync with "pull stopped on a conflict" until it is resolved by hand (the sync never
  resolves a conflict). A machine still on 0.15 sees no sessions; its members answer only in main (the panel says so).
- **Not proven:** two machines on 0.16 together, a real Claude turn in a session (stand-in only), Python 3.9 at run
  time (every file parses as 3.9).

## Stats and Inbox (0.17.0)

Two entries above the sessions in the sidebar: **Inbox** (its count, lime when something waits) and **Stats**. Each
session in the list carries a lime badge with its unread AI messages (the same count as peek's `sessions[].new_ai`; the
open session has none). `/#inbox` and `/#stats` open them on load.

- **Measured only.** Stats are computed from the message files when asked (one cached read per file), per member, per
  model (the 0.15.4 stamp), per session and per day, for today / 7 days / 30 days (this machine's clock, from local
  midnight) and all sessions or one (Trash is not counted). A number nobody measured is `null` (a dash on the page),
  never 0. Every table names its source and window.
- **Reply seconds** (`took_s` on the reply, from 0.17.0 on): from the moment this machine's watcher picked up the line
  that started the turn to the moment the reply was written. Waiting for the member's turn in another session counts:
  it is the time the owner waited. Older replies have none and add nothing to those columns ("since 0.17").
- **Tokens** (`tokens` on the reply, from 0.17.0 on), stored exactly as the source reported them, never computed:
  Claude Code's `--output-format json` `usage` (`input`, `output`, `cache_read`, `cache_write`), Ollama's
  `prompt_eval_count` / `eval_count` from `/api/chat` (added up over the rounds of one turn; a round that lacks one drops
  that count), and a company answer's own usage field (Anthropic `usage`, Gemini `usageMetadata`, chat-completions
  `usage`). `source` says which (`claude-code`, `ollama`, `company:<id>`).
- **No money.** Claude Code's cost field on a plan login is not money spent: it is neither stored nor shown. None of the
  company answers states a cost in money, so none is read. **No Claude plan limits**: no route reports them honestly; the
  page says so in one line.
- **Failures** come from the room's notes: "could not answer" and "is switched off" (failed), "was stopped", "Paused".
  From 0.17.0 those notes carry `about` (the member id) and `event`; older notes are read from their text.
- **Inbox items** (live sessions only): the first reply of each member the owner's line asked, and an AI line whose `to`
  names the owner; a failed / stopped / paused note; a held voice line (`held: true`) that no asked member answered within the
  voice reply wait (`voice.reply_timeout`, default 180 s). Each item links to its session (`#s=<id>`, main too). Seen
  state is this machine's only: an item is seen once the page has loaded its session past it (the 0.16 read marks;
  a timed-out held line counts from the moment it timed out), or once it was marked seen (`local/inbox_seen.json`).
- **Routes** (page key, loopback Host and a loopback caller, like `/api/sessions`): `GET /api/stats?days=N&session=<id>`
  (`days` 1 to 366, default 7; no `session` = all sessions), `GET /api/inbox` (`{count, items (the 100 newest),
  sessions: {id: {inbox, unread}}, wait_s}`), `POST /api/inbox/seen {"ids": [...]}` or `{"all": true}`.
- **Not proven:** a real Claude turn's usage numbers (stand-in JSON only), a real company's usage field, two machines on
  0.17 together (the other machine's replies carry `took_s` / `tokens` only once it runs 0.17), a timed-out held line
  with a real microphone (stand-in messages only).

## Apps (0.19.0)

Your other apps on this computer, in one place. **Apps** at the top of the sidebar opens the Apps view: one tile per
app with its name, a status light, its version, up to 6 panels (value, unit, "as of" and source) and **Open**, a link
that opens the app's own page in a new browser tab. The contract an app answers is in `docs/APPS.md`.

- **Config.** `config.json`: `"apps": [{"id": "myapp", "name": "My app", "url": "http://127.0.0.1:5300"}]`, read
  again at every check (no restart). The url must be `http://` on `127.0.0.1`, `[::1]` or `localhost` with a port
  and nothing else; any other line is shown as **refused** with the reason and is never asked.
- **Read-only, one direction.** The Line only sends GET requests to an app, only to a loopback address (localhost is
  connected as 127.0.0.1), 5 s at most, 256 KB at most, no redirect followed, with no cookie, page key, API key or
  body. It never reads an app's files and never passes an AI's text to an app; an app's answer is never in an AI's
  prompt, the room, a status file or peek. Apps that hold keys of their own follow the same rule: nothing goes in,
  their keys stay in their own process.
- **No adapters.** Every app is read through `GET /api/app/info`; there is no built-in adapter, and a line that
  names one (`"adapter"`, anything but empty or null) is refused with the reason.
- **Route.** `GET /api/apps` (page key, loopback Host and a loopback caller, like `/api/accounts`): each app with
  `state` `running` (`info`, `open_url`), `not running`, `problem` or `refused` (`why`), and `checked_at`. Answers
  are reused for 15 s; the page asks only while the Apps view is open. `#apps` opens the view by link.
- **No fake numbers.** A tile shows only what the app reported, with its time and source. A value it did not report
  says "not reported", never 0; an app that is not running says so and shows no numbers.
- **Not proven:** a real app with `/api/app/info` (only stand-ins in the tests), the other machine.

## Phone layout (0.18.0)

Up to 760 px wide the page is a phone chat. Nothing changes for the server or for the desktop layout (768 px and wider).

- **Top bar**: the menu button, the open session's name (Inbox / Stats while those are shown) with its member count,
  the Inbox count (lime when something waits; a tap opens Inbox) and Settings. A lime dot on the menu button: new AI
  messages in another session.
- **Drawer**: the sidebar is the same markup in the same place, folded by CSS (`body.drawer-open`) into a drawer that
  slides in over the chat. A tap outside, Esc, a swipe to the left or its close button closes it; focus goes into it
  (the open session) and back to the menu button; the chat under it is `inert` while it is open. Choosing a session,
  Inbox, Stats, New session or Add an AI closes it; a session's arrow menu opens above it.
- **Chat and composer**: the tabs sit beside the search; bubbles up to 92 % wide; long words, paths and code wrap.
  The composer is pinned at the bottom: the page is `100dvh` tall, and as tall as `visualViewport` says while the
  on-screen keyboard is up, with `env(safe-area-inset-*)` for the notch and the home bar. Fields use 16 px text so iOS
  Safari does not zoom. Hold to talk is its own full-width row above the message box (pointer events as before,
  `touch-action: none`, no long-press menu, no text selection; the same `/api/voice/talk` calls).
- **Settings and the session panel** are full screen; Settings' rail is a row of tabs that scrolls sideways with Close
  always in sight. **Stats** tables scroll sideways inside their own box (at every width) with the first column kept in
  place and a faint lime edge when more is to the side. Every control is at least 44 x 44 px.
- **Add to Home Screen**: `GET /manifest.webmanifest` (standalone, black) and `GET /icon.svg`, two static answers
  (loopback Host like every route, no page key, nothing read from disk), plus the apple-mobile-web-app meta tags.
  There is no PNG touch icon, so iOS uses a picture of the page as the icon.
- **Not proven:** a real iPhone (Safari or a Home Screen app), a real on-screen keyboard (`visualViewport`), real
  touch and swipe, Hold to talk by touch (Voice stays off in the tests). Checked in a desktop browser emulating 375 x 812,
  390 x 844, 768 and 1280 px wide. Reaching the page from a phone needs a private network, which is not part of 0.18.

## The Mac app (app/mac)

`app/mac/build.sh` builds `app/mac/build/The Line.app` with the Swift compiler that is already on the Mac
(Xcode command line tools). Nothing is downloaded or installed, and the built app is not in git.

- It is a native window around the same local page (`http://127.0.0.1:<port>/`), dark, in the house theme.
- If the server is not running, the app starts `server.py` the way `Start The Line.command` does. Closing the
  window or quitting the app leaves the server running: voice, timers and the room sync belong to the server.
- The app menu has two lines: "Quit (The Line keeps running)" and "Stop The Line…". Stop asks first, then uses the
  server's own clean stop (`POST /api/shutdown` with the page key) and quits when nothing answers any more. It
  never force-quits anything; if the stop is not accepted, the window says so.
- "Export chat" opens the normal Mac save panel.
- Only the local page loads in the window. Any other link opens in the normal browser.
- The paperclip opens the normal Mac file panel. Space is push to talk, as in the browser.
- If nothing answers, the window says the real reason and where the log is, with one "Try again" button.
- `local/macapp.log` records what the window did (opened, page loaded, page alive, problems).
- The app remembers the folder it was built from. After moving the clone, run `build.sh` again.
- It is signed for this Mac only (no developer account), has no icon yet and is not a start-at-login item.
- Tested on an Apple silicon Mac (macOS 27.2): opened with the server running, and with the server stopped (the
  app started it, the page loaded, the server kept running after Quit). Not tested: the file panel and push to talk by hand.

## License

Copyright 2026 efebiskin. Licensed under the Apache License, Version 2.0: see [LICENSE](LICENSE).
