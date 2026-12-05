"""Memory and a short, fixed list of actions for a local model in The Line.

Standard library only (Python 3.9). Nothing here runs unless the agent's entry in this machine's
config.json lists the action by name under "tools", and server.py only offers them in a turn that
the owner's own typed message started. Every action that ran is reported to the room by server.py.

Deliberately absent: delete, move, write, send, shell. A local model asks for one of the actions
below or it does nothing.
"""
import os
import re
import subprocess
import sys
import threading
import time

MAX_FILE = 40000        # characters of one file handed back to the model
MAX_MEMORY = 60000      # characters of memory files put in front of every turn
MAX_TURN_TEXT = 120000  # characters all actions together may hand back in one turn
MAX_TIMERS = 10
SCREEN_ACTIONS = ("open_app", "open_link")   # these show on this machine's screen
KEY_FILE = re.compile(r"(\.env$|\.env\.|\.pem$|\.key$|\.p12$|\.pfx$|\.kdbx$|id_rsa|id_ed25519)", re.I)
KEY_WORD = re.compile(r"(credential|secret|token|password)", re.I)
# The owner's rule (2026-12-02): no Photos, no Notes. The local model may not open these apps.
# (Their libraries are outside the read folders, so it could never read them anyway.)
# The owner's rule (2026-12-03): the local model never sees the texts. Messages is banned by name, and the folder
# that holds the texts is refused below even if someone later widens the read folders.
# The owner's rule (2026-12-03): Mail and its folders as well ("for now": this one may be lifted later).
BANNED_APPS = ("photos", "notes", "photobooth", "messages", "iphonemirroring", "mail")   # mirroring shows the phone, texts included
BANNED_PATHS = ("/Library/Messages", "/Library/Group Containers/group.com.apple.notes", "/Pictures/Photos Library",
                "/Library/Containers/com.apple.MobileSMS", "/Library/Containers/com.apple.Notes",
                "/Library/Application Support/MobileSync",      # phone backups hold texts and photos
                "/Library/Mail/", "/Library/Containers/com.apple.mail/", "/Library/Group Containers/group.com.apple.mail/",
                ".photoslibrary/")                               # any photo library, wherever it lies
_timers = []


def secret_name(part):
    """True for a path part that must not be read or listed: anything hidden (.git, .env, .ssh),
    key files, and names with a key word in them. A plain .md note may have such a word in its name
    (feedback_secrets.md is a rule about secrets, not a secret)."""
    if part.startswith("."):
        return True
    if KEY_FILE.search(part):
        return True
    return bool(KEY_WORD.search(part)) and not part.lower().endswith(".md")

SPECS = {
    "read_file": ("Read one text file from {{O}}'s notes folders and return its contents.",
                  {"path": {"type": "string", "description": "Path of a file inside the notes folders"}}, ["path"]),
    "list_folder": ("List the files in one of {{O}}'s notes folders.",
                    {"path": {"type": "string"}}, ["path"]),
    "search_notes": ("Search {{O}}'s notes for a word or phrase. Returns matching lines with their file names.",
                     {"query": {"type": "string"}}, ["query"]),
    "open_app": ("Open an application on this Mac by its name.",
                 {"name": {"type": "string"}}, ["name"]),
    "open_link": ("Open a web link in the browser. Only links {{O}} wrote in the message that started this turn can be opened.",
                  {"url": {"type": "string"}}, ["url"]),
    "set_timer": ("Start a timer. When it ends, a notification sounds on the Mac and a note appears in the chat.",
                  {"minutes": {"type": "number"}, "label": {"type": "string"}}, ["minutes"]),
}


def specs(names, owner="the owner"):
    """The actions as the model server wants them. {{O}} in a description is the owner's name."""
    out = []
    for n in names or []:
        if n in SPECS:
            d, props, req = SPECS[n]
            d = d.replace("{{O}}", owner)
            out.append({"type": "function", "function": {
                "name": n, "description": d,
                "parameters": {"type": "object", "properties": props, "required": req}}})
    return out


def _real(p):
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(p))))


def _allowed(path, roots):
    """The real path, or None when it is outside every root or looks like a key file."""
    rp = _real(path)
    if any(b.lower() in (rp + os.sep).lower().replace("\\", "/") for b in BANNED_PATHS) or os.path.basename(rp).lower().startswith("chat.db"):
        return None   # the owner's texts, notes and photos: never, whatever the read folders are
    for r in roots:
        rr = _real(r)
        if rp == rr or rp.startswith(rr + os.sep):
            rel = os.path.relpath(rp, rr)
            if any(secret_name(part) for part in rel.split(os.sep) if part != os.curdir):
                return None
            return rp
    return None


def memory_text(files, roots):
    """The agent's memory files joined, for the system prompt. Files outside the roots are skipped."""
    parts, used = [], 0
    for f in files or []:
        rp = _allowed(f, roots)
        if not rp or not os.path.isfile(rp):
            continue
        try:
            with open(rp, encoding="utf-8", errors="replace") as h:
                t = h.read(MAX_MEMORY - used)
        except OSError:
            continue
        parts.append("=== %s ===\n%s" % (f, t))
        used += len(t)
        if used >= MAX_MEMORY:
            break
    return "\n\n".join(parts)


def _read_file(a, ctx):
    rp = _allowed(a.get("path", ""), ctx["roots"])
    if not rp:
        return False, "Refused: that path is outside the notes folders (%s) or looks like a key file." % ", ".join(ctx["roots"])
    if not os.path.isfile(rp):
        return False, "No such file: %s" % a.get("path")
    with open(rp, encoding="utf-8", errors="replace") as h:
        t = h.read(MAX_FILE + 1)
    return True, t[:MAX_FILE] + ("\n[cut at %d characters]" % MAX_FILE if len(t) > MAX_FILE else "")


def _list_folder(a, ctx):
    rp = _allowed(a.get("path", ""), ctx["roots"])
    if not rp or not os.path.isdir(rp):
        return False, "Refused or not a folder: %s" % a.get("path")
    names = sorted(n for n in os.listdir(rp) if not secret_name(n))
    return True, "\n".join((n + "/") if os.path.isdir(os.path.join(rp, n)) else n for n in names[:400]) or "(empty)"


def _search_notes(a, ctx):
    q = str(a.get("query", "")).strip().lower()
    if len(q) < 2:
        return False, "Give a word or phrase of at least 2 characters."
    hits = []
    for r in ctx["roots"]:
        rr = _real(r)
        for base, dirs, files in os.walk(rr):
            # every folder and file goes through _allowed(), like read_file and list_folder: the hard bans
            # hold here too, and a link that points outside the notes folders is not followed
            dirs[:] = [d for d in dirs if not secret_name(d) and _allowed(os.path.join(base, d), ctx["roots"])]
            for n in files:
                if not n.lower().endswith((".md", ".txt")) or secret_name(n):
                    continue
                p = os.path.join(base, n)
                if not _allowed(p, ctx["roots"]):
                    continue
                try:
                    with open(p, encoding="utf-8", errors="replace") as h:
                        for i, line in enumerate(h, 1):
                            if q in line.lower():
                                hits.append("%s:%d: %s" % (os.path.relpath(p, rr), i, line.strip()[:300]))
                                if len(hits) >= 40:
                                    return True, "\n".join(hits) + "\n[first 40 matches]"
                except OSError:
                    pass
    return True, "\n".join(hits) or "No match for %r." % q


def _app_key(name):
    n = str(name).strip().lower()
    return re.sub(r"[^a-z0-9]", "", n[:-4] if n.endswith(".app") else n)


def _open_app(a, ctx):
    name = str(a.get("name", "")).strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9 .+&'-]{0,48}$", name):
        return False, "Refused: not a plain application name."
    key = _app_key(name)
    if "." in (name[:-4] if name.lower().endswith(".app") else name):
        return False, "Refused: give the application's plain name."
    if key in BANNED_APPS:
        return False, "Refused: %s has banned %s for the local model." % (ctx.get("owner") or "the owner", name)
    allowed = [_app_key(x) for x in (ctx.get("apps_allowed") or [])]
    if key not in allowed:   # a ban list always misses something; only named apps open
        return False, "Refused: %s is not on the list of apps the local model may open (%s)." % (
            name, ", ".join(ctx.get("apps_allowed") or []) or "the list is empty")
    if sys.platform != "darwin":
        return False, "Opening apps is only set up on the Mac."
    r = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=20)
    return (True, "Opened %s." % name) if r.returncode == 0 else (False, "Could not open %s: %s" % (name, r.stderr.strip()[:200]))


def _open_link(a, ctx):
    url = str(a.get("url", "")).strip()
    m = re.match(r"^https?://([A-Za-z0-9.-]+)(?::\d+)?(/[^\s]*)?$", url)
    if not m or len(url) > 500:
        return False, "Refused: not a plain http(s) link."
    his = [u.rstrip(".,;:!?)]}'\"") for u in re.findall(r"https?://[^\s<>]+", ctx.get("human_text", ""))]
    if url not in his:
        return False, "Refused: only a link that %s wrote in the message that started this turn can be opened, exactly as written." % (ctx.get("owner") or "the owner")
    if sys.platform != "darwin":
        return False, "Opening links is only set up on the Mac."
    r = subprocess.run(["open", url], capture_output=True, text=True, timeout=20)
    return (True, "Opened %s." % url) if r.returncode == 0 else (False, "Could not open it: %s" % r.stderr.strip()[:200])


def _set_timer(a, ctx):
    try:
        minutes = float(a.get("minutes"))
    except (TypeError, ValueError):
        return False, "Give the minutes as a number."
    if not 0 < minutes <= 24 * 60:
        return False, "A timer must be between a moment and 24 hours."
    label = re.sub(r"[\r\n]+", " ", str(a.get("label") or "Timer"))[:80]
    _timers[:] = [x for x in _timers if x.is_alive()]
    if len(_timers) >= MAX_TIMERS:
        return False, "There are already %d timers running; that is the limit." % MAX_TIMERS
    ends = time.strftime("%H:%M", time.localtime(time.time() + minutes * 60))

    def ring():
        ctx["note"]("Timer finished: %s." % label)
        if sys.platform == "darwin":
            try:
                subprocess.run(["osascript", "-e", "on run a", "-e",
                                'display notification (item 1 of a) with title "Timer finished" sound name "Glass"',
                                "-e", "end run", label], capture_output=True, timeout=20)
            except Exception:
                pass

    t = threading.Timer(minutes * 60, ring)
    t.daemon = True
    t.start()
    _timers.append(t)
    return True, "Timer set for %g minutes (ends %s): %s. It is lost if the app is restarted before then." % (minutes, ends, label)


ACTIONS = {"read_file": _read_file, "list_folder": _list_folder, "search_notes": _search_notes,
           "open_app": _open_app, "open_link": _open_link, "set_timer": _set_timer}


def run(name, args, ctx):
    """Carry out one action. Returns (ok, text for the model). ctx: roots, human_text, note(text), enabled."""
    if name not in ACTIONS or name not in ctx.get("enabled", []):
        return False, "There is no action called %r here. Available: %s." % (name, ", ".join(ctx.get("enabled", [])) or "none")
    budget = ctx.get("budget") or [MAX_TURN_TEXT]
    if budget[0] <= 0:
        return False, "No more can be read in this turn: the limit of %d characters is used up. Answer with what you have." % MAX_TURN_TEXT
    try:
        ok, text = ACTIONS[name](args if isinstance(args, dict) else {}, ctx)
    except Exception as e:
        return False, "The action failed (%s)." % e.__class__.__name__
    if len(text) > budget[0]:
        text = text[:budget[0]] + "\n[cut: this turn's reading limit is reached]"
    budget[0] -= len(text)
    return ok, text


def describe(name, args):
    """One short line for the room about an action that ran."""
    a = args if isinstance(args, dict) else {}
    key = {"read_file": "path", "list_folder": "path", "search_notes": "query", "open_app": "name",
           "open_link": "url", "set_timer": "minutes"}.get(name, "")
    v = re.sub(r"\s+", " ", str(a.get(key, "")))[:120]
    return "%s(%s)" % (name, v)
