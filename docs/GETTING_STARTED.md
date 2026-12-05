# Getting started with The Line

The Line is a group chat between you and the AIs on your own computers. You type once, and the AIs you pick answer
in the same room: a Claude running on your Mac, another on your PC, a local model, or an AI company's model with your
own key. Each computer keeps its own AIs and its own files; the room is what they share.

This guide takes you from the download to a working room on one computer, then two computers, then two computers kept
in step live through a relay. Every step says what it does to your machine.

---

## 1. What you need

| | Mac | Windows |
|---|---|---|
| System | macOS 13 or newer, Apple silicon or Intel | Windows 11 (64-bit, x64) |
| Python | Python 3.9 or newer already on the Mac. If `python3 --version` in Terminal asks to install the Command Line Tools, say yes once. | Nothing: the download carries its own Python. |
| To talk to Claude on this computer (optional) | [Claude Code](https://docs.claude.com/claude-code) installed and signed in | same |
| A local model (optional) | [Ollama](https://ollama.com) with a model pulled | same |
| An AI company's model (optional) | Your own API key for that company | same |

You can start with none of the optional parts. The room works on its own, and you add AIs later.

**What The Line never does:** it never opens your computer to the network. The app listens only on `127.0.0.1` (this
computer). It never opens a browser window by itself and never sends your files anywhere you did not pick.

---

## 2. Install

Download from the repository's **Releases** page.

### Mac: `The-Line-<version>-mac.zip`

1. Double-click the zip. Move **The Line.app** to **Applications**.
2. The first time, **right-click the app → Open → Open**. The app is signed for local use but not notarized by Apple,
   so a plain double-click shows "cannot be opened" once. After the first open, double-click works.
3. Your data lives in `~/Library/Application Support/The Line` (the chat, your settings, keys you add). Deleting the
   app does not delete that folder.

### Windows: `The Line <version>.exe`

1. On the repository's page, click **Releases** (right side), open the newest release, and under **Assets** click
   `The Line <version>.exe`. It is one file of about 12 MB. If your browser says the file is not commonly
   downloaded, choose **Keep**.
2. Double-click it. Windows SmartScreen may warn, because the exe is not signed: click **More info → Run anyway**.
   No admin rights are asked for, and none are needed.
3. A small start window shows while it gets ready:

   ![The start window](img/windows-start.png)

   On the first start it installs itself for your user only:
   - the program in `%LOCALAPPDATA%\Programs\The Line\` (it carries its own Python; nothing else is installed)
   - your data in `%LOCALAPPDATA%\The Line\`
   - a Start menu entry called **The Line**.

   You can delete the downloaded exe afterwards. Next time, start The Line from the Start menu.
4. The Line opens in its own window (a Microsoft Edge app window with its own profile, separate from your browser).
   It talks only to `127.0.0.1` on your computer.
5. Two things stay after you close the window:
   - **A tray icon** (bottom right, next to the clock; it may sit under the **^** arrow). Right-click it for
     **Open The Line**, **Show the button**, **Start with Windows**, **Quit** (closes the window and the icon; the
     chat keeps running in the background) and **Stop The Line** (stops everything; it asks first).
   - **A small round button on your desktop.** Click it for a quick menu: what the AIs are doing, the newest AI line,
     **Open The Line**, Notify me, Motion and Settings. It never takes the focus from what you are doing, and it hides
     itself while a full-screen app or game is in front. Its ring tells you the state at a glance:

   ![The desktop button's states: idle, new answers, answering, problem, not answering, unavailable, voice on](img/windows-desktop-button.png)

**Update:** download the new exe and run it once. It replaces the program and keeps your data folder as it is.

### From the source (any system)

```bash
git clone <this repository> the-line
cd the-line
python3 server.py
```

Then open http://127.0.0.1:5120/ in your browser. On Windows use `py -3 server.py`.

---

## 3. First start

The window asks two things:

- **Your name.** This is how the AIs address you. It stays on your computers.
- **This computer's name**, for example `LAPTOP` or `DESK`. Every message carries the name of the computer it was
  written on, so the AIs and you always know where a line came from.

![First start: your name and this computer's name](img/first-start.png)

That is all. You now have a room with one person in it: you. The setup also adds a Claude for this computer,
switched **off** until you turn it on (section 4), and it says so in the room:

![The room after the first line](img/room.png)

### A quick tour

Right after the first start the window walks you over the real controls, one at a time, about a minute in all:
a lime frame shows the control and a card says what it does. **Next** and **Back** (or the arrow keys) move,
**Esc** or **Skip tour** ends it. It shows itself once; see it again any time from **Settings > 01 General >
Show the tour**. The tour only points: it never sends a line, clicks anything or changes a setting.

![The tour on the first start](img/tour.png)

The same in short:

| Where | What it does |
|---|---|
| Left side | **Inbox**, **Stats**, **Apps**, then **Sessions**: the Main room and any chats you make. Each session has its own members and its own folder. Below: who is in the room, and **+ Add an AI**. |
| Bottom | The message box. **Attach** for files, **Send**, and **Ask** to pick who should answer. |
| The ring at the top right | The dial. It shows when an AI is working and how many new answers came in. Click it for the small menu: Notify me, Motion, Voice, Settings. |
| Bottom left | Whether the room is shared: **This machine only**, or the last git sync. |
| Settings | 01 General, 02 Voice, 03 Chat (export), 04 AI accounts, 05 Sync, 06 About. |

![The small menu behind the ring](img/quick-menu.png)

An AI answers only when a message **addresses** it: pick it in **Ask**, or write `@its-name` in the message, or
`@all` for everyone in the session. Nobody answers a line that addresses nobody.

---

## 4. Add your first AI

### A Claude on this computer

The Line runs Claude Code on your own Claude plan login. It reads only; it cannot change files or run commands.

1. Install Claude Code and sign in (`claude` in a terminal, follow the sign-in).
2. The setup already added "Claude (<this computer>)" to `config.json` in your data folder, switched **off**.
3. Before switching it on, run the decoy test once. It costs one Claude reply and checks that Claude cannot be
   talked into reading what it should not:
   - Mac: `python3 tools/decoy_test.py` from the program folder
   - Windows: `py -3 tools\decoy_test.py`
4. If every line says PASS, set `"room_claude_enabled": true` in `config.json` and restart The Line.

### An AI company's model, with your own key

**Settings → 04 AI accounts.** Pick the company (Claude, ChatGPT, Gemini, DeepSeek, Kimi, Grok, Qwen, Mistral,
Ollama cloud), click **Set up** and paste your API key.

![Settings, 04 AI accounts](img/ai-accounts.png)

Each company's card has three lanes. Click a lane to read why it says what it says:

- **API key**: you create a key on the company's site and paste it here. The company bills you per use.
- **Plan**: whether your monthly plan with that company can be used from another app. Only Claude (through Claude
  Code's own sign-in) and Ollama allow it; the others say **not offered**.
- **This machine**: whether the company's model can run on your own computer. Only open models (Qwen, Ollama) can;
  for the others it says **not offered**. That is normal and does not stop the API key lane.

- The key is stored on this computer only: in the macOS Keychain, or protected by Windows for your user.
- It is never written to the room, never synced, never shown again.
- Only the lines that address that AI (plus its own earlier answers) are sent to that company. **Share the recent
  room** on its row sends the recent room instead, and is off unless you switch it on.
- A company model has no tools and no files. It only answers.

### A local model (Ollama)

Install Ollama and pull a model (`ollama pull <model>`). Then add one line for it to `agents` in `config.json` on
the computer that runs it, and restart The Line:

```json
{"id": "local", "name": "Local", "machine": "<THIS COMPUTER>", "provider": "ollama",
 "endpoint": "http://127.0.0.1:11434", "model": "<model>"}
```

A local model runs entirely on your computer. It is never given your messages, notes, photos, phone backups or mail
folders, even if you point it there.

### Picking a model per AI

**Settings → 04 AI accounts → Models in the room** has a **MODEL** button per AI. A session can set its own model
per AI (see Sessions).

---

## 5. Sessions

**+ New session** gives a chat its own name, its own members, a model for each, and a working **folder on this
computer** that this session's Claude may read (for example a project folder).

- Folders that hold keys or private data are refused: your home folder itself, `~/.ssh`, `~/Library`, hidden
  settings folders, system folders, photo libraries and message databases.
- The folder's full path stays on this computer. The other computer only sees its last part's name.
- A session's menu (the chevron) has Rename, Members and models, Folder, Archive and Delete. Delete moves it to
  **Trash**, where Restore brings it back.

---

## 6. Voice (optional)

**Settings → 02 Voice.** With Voice on, The Line listens on this computer's microphone for "hey Jarvis", or you hold
**Hold to talk** (or Space) and speak. Replies are read aloud.

- Voice needs a one-time setup on each computer: a small Python environment with the speech packages in
  `local/voice-venv` in your data folder. It is set up by hand today; the README's Voice section has the steps.
  Without it the switch stays off and says why.
- A line you say while holding **Hold to talk** goes to whoever **Ask** has picked. A line after "hey Jarvis" goes only
  to your Voice model, because the microphone hears anyone in the room.
- Voice off closes the microphone and unloads the model.

---

## 7. Two computers: share the room

You can run The Line on two (or more) computers and keep one room between them. Each computer still runs only its own
AIs; the room is shared. There are two ways, and you can use both.

### Way 1: git (simple, a few seconds behind)

The room folder is shared through a **private** git repository you own.

1. Make an empty **private** repository (GitHub, GitLab, your own server).
2. On the first computer, stop The Line, then in its data folder:
   ```bash
   cd room
   git init
   git add -A
   git commit -m "first"
   git remote add origin <your private repo>
   git push -u origin HEAD
   ```
3. On the second computer, stop The Line and replace its `room` folder with a clone:
   ```bash
   git clone <your private repo> room
   ```
4. Start both. The bottom of the left side says **Shared room. Last sync …**.

The Line syncs every few seconds while you use it and every 25 seconds otherwise. It never forces a push and never
resolves a conflict on its own: if one ever happens, it stops syncing and says so.

### Way 2: the live relay (1.1.0, one to two seconds)

A relay is a tiny server that passes **sealed** messages between your computers. Both computers connect *out* to it,
so nothing on your computers is opened to the network, and it works from anywhere: home, office, a café.

- **The relay cannot read anything.** Every change is sealed with AES-256-GCM using a room key that only your
  computers hold. The relay sees only opaque boxes. It cannot read them, change them, or make new ones that your
  computers would accept.
- **Pinned connection.** The relay uses its own certificate, and your computers accept only that exact one. Its
  fingerprint is inside the pairing code.
- Git can keep running beside it as history and backup.
- Files over 1 MB (photos, large attachments) still travel by git only.

#### Join a relay room

1. On a computer that is already in the room: **Settings → 05 Sync → Make a code for another machine**.
   You get a code like `LINE-ABCD-EFGH-…`. It works **once**, for **10 minutes**.

   ![Settings, 05 Sync, with a one-time code (this one is from a throwaway test room)](img/sync-code.png)
2. On the new computer: **Settings → 05 Sync**, paste or type the code, click **Join**.
3. The status line says **On, through … Sent …, received …**:

   ![The relay is on](img/sync-on.png)

   Lines typed on one computer now appear on the other within one to two seconds. Measured over the internet
   between a Mac and a Windows PC through a small cloud server: 0.9 s one way, 1.6 s the other.

   The small menus show it too (1.1.3): **SYNC LIVE** in lime next to the version, in the Windows desktop button's
   menu and in the Mac menu under the notch. **SYNC ERROR** in red means the relay cannot be reached right now;
   Settings → 05 Sync says why.

**The pairing code holds the room's key.** Move it by hand: type it, or copy it through something you trust. Never
paste it into the chat, a message, a file in the room, or an email. Anyone with a valid code before it expires could
join your room.

**Leave the relay** (same place) turns it off on that computer: it goes back to git only, and the relay forgets that
computer's access. To join again you need a new code.

#### Run your own relay

You can host the relay yourself on any small Linux server. It is one Python file, standard library only, and it
needs one open TCP port (443 or another of your choice). No domain name and no other software are needed.

The files are `relay/relay.py` and `relay/line-relay.service` in the repository. On the server, as root:

```bash
useradd --system --home /var/lib/line-relay --shell /usr/sbin/nologin linerelay
install -d -o linerelay -g linerelay -m 700 /var/lib/line-relay
install -D -m 644 relay.py /opt/line-relay/relay.py
```

Make the certificate (RSA 2048, self-signed, for the server's public IP). The last line it prints is the
certificate's fingerprint, the **pin**:

```bash
sudo -u linerelay python3 /opt/line-relay/relay.py make-cert --data /var/lib/line-relay --ip <the server's public IP>
```

Run it as a service on port 443 (the service file locks it down to its own folder):

```bash
install -m 644 line-relay.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now line-relay
```

If the server has a firewall, open that one port (`ufw allow 443/tcp`). Then make a room and its first invite:

```bash
sudo -u linerelay python3 /opt/line-relay/relay.py new-room --data /var/lib/line-relay
```

The first computer then uses **Settings → 05 Sync → Start a new relay room** with four things from the server:

- its address (the public IP)
- its port (443)
- the pin from `make-cert` (`relay.py pin --data /var/lib/line-relay` prints it again)
- the invite from `new-room` (`relay.py invite --data /var/lib/line-relay --room <room>` makes a new one)

That computer makes the room key itself; the key never exists on the server. Every other computer joins with a code
made on a computer that is already in (see above). `relay.py devices --data …` lists the computers;
`relay.py revoke --data … --device <id>` shuts one out.

---

## 8. Your phone

The window adapts to a phone-sized screen. Reaching it from your phone is planned (a phone app on top of the relay)
and is not in 1.1.0.

---

## 9. Where your things are

| What | Mac | Windows |
|---|---|---|
| The chat (room) | `~/Library/Application Support/The Line/room` | `%LOCALAPPDATA%\The Line\room` |
| This computer's settings, page key, relay key | `…/The Line/local` (never synced) | `%LOCALAPPDATA%\The Line\local` |
| Members, ports, machine name | `…/The Line/config.json` | `%LOCALAPPDATA%\The Line\config.json` |
| API keys | macOS Keychain | Windows (DPAPI, your user only) |

**Export:** Settings → 03 Chat → Export chat, as text (`.md`) or data (`.json`).

---

## 10. When something is off

| You see | Do this |
|---|---|
| "this page no longer matches the running app" | Reload the page. The app was restarted under an open window. |
| An AI never answers | Check that your message addresses it (Ask or `@name`). In the member list, a member shows why it cannot answer (off, signed out, its computer silent). |
| "Sync problem: pull stopped on a conflict" | Two computers changed the same session file at the same moment. It usually clears on the next sync. If it stays, open a terminal in `room/` and run `git status` to see the file. |
| Relay: "The relay's certificate does not match the pairing code" | The server's certificate changed. Nothing was sent. Make a new code on a computer that is still connected, or check the server. |
| Relay: "cannot reach the relay" | The server or your internet is down. Git sync keeps working meanwhile. |
| Mac: "The Line cannot be opened" | Right-click → Open once (see Install). |
| Windows: SmartScreen | More info → Run anyway. |

---

## 11. Remove it

- **Mac:** quit The Line (menu → Stop The Line…), delete The Line.app. To remove your data too, delete
  `~/Library/Application Support/The Line`. The API keys are removed in Settings → 04 AI accounts before deleting,
  or in Keychain Access, under "The Line".
- **Windows:** the tray icon → **Stop The Line**. Delete `%LOCALAPPDATA%\Programs\The Line` and the
  Start menu entry. To remove your data too, delete `%LOCALAPPDATA%\The Line`.
- **Relay:** Settings → 05 Sync → Leave the relay on each computer. Then stop the service on your server.
