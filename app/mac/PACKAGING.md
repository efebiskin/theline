# Packaging the Mac app

Everything here uses tools already on the Mac (the Swift compiler from the command line tools, `ditto`,
`codesign`, `shasum`). `build.sh` never downloads or installs anything.

## Builds

| Command | Output |
|---|---|
| `./build.sh` | `build/The Line.app`, clone mode (runs the clone it was built from) |
| `./build.sh --bundle` | `build/bundle/The Line.app`, carries its own program files; data in `~/Library/Application Support/The Line` |
| `./build.sh --bundle --python <dir>` | the same, plus the Python at `<dir>` copied into `Contents/Resources/python` |
| `./build.sh --bundle --zip` | also `build/The-Line-<version>-mac.zip`; prints its size and SHA-256 |
| `--test` | adds the test hooks (`LINE_TEST_*`); never a build to hand out (`--zip --test` is refused) |

`LINE_PYTHON_DIR=<dir>` works the same as `--python <dir>`.

## Python

The app's server is `server.py`, so the app needs a Python 3.9 or newer.

**Python inside the app (optional).** Only if a relocatable Python is already on disk. `--python <dir>` checks that
`<dir>/bin/python3` runs, is 3.9 or newer and has `ssl` and `sqlite3`. If so, the whole folder is copied with `ditto`
into `Contents/Resources/python` and its version is written to `Info.plist` as `LinePython`. If not, the build says why
and goes on without one. A relocatable Python's own binaries must already carry a signature (Apple Silicon refuses
unsigned code); `build.sh` does not re-sign files inside it.

**Which Python the app uses.** At start, the bundled app takes the first of these that exists and reports 3.9 or newer:

1. `Contents/Resources/python/bin/python3` (inside the app)
2. `/Library/Developer/CommandLineTools/usr/bin/python3`
3. `$(xcode-select -p)/usr/bin/python3`, then `/usr/bin/python3`, both only when `xcode-select -p` succeeds
4. `/opt/homebrew/bin/python3`, `/usr/local/bin/python3`
5. `/Library/Frameworks/Python.framework/Versions/Current/bin/python3` (python.org installer)

`/usr/bin/python3` is never run on a Mac without developer tools: there it is a stub that opens Apple's
"install the command line tools" dialog. The choice is written to `local/macapp.log` in the data folder.
If none is found the window says "The Line needs Python 3.9 or newer on this Mac." with a Quit button, and nothing is
started.

Clone mode is unchanged: it runs `python3` from a login shell, like `Start The Line.command`.

## Handing the zip to another Mac

The app is signed ad-hoc only (there is no Developer ID). On this Mac it opens normally. On another Mac, after the zip
is downloaded and unpacked, the first open shows Gatekeeper's warning that "The Line" cannot be opened because Apple
cannot check it. To open it anyway:

- right-click (or Control-click) The Line.app, choose **Open**, then **Open** again in the dialog; or
- try to open it once, then go to **System Settings → Privacy & Security**, scroll to the message about The Line and
  press **Open Anyway**.

After that it opens normally. Removing this warning needs a Developer ID signature and Apple notarization, which
needs a paid Apple Developer account (99 USD a year). That is the owner's decision; nothing here assumes it.

Check a package: `shasum -a 256 The-Line-<version>-mac.zip` must match the SHA-256 the build printed.

## Test hooks (`--test` builds only)

| Variable | Effect |
|---|---|
| `LINE_TEST_DATA=<dir>` | data folder instead of Application Support |
| `LINE_TEST_PYTHON=<file>` | writes the chosen interpreter path (or `none`) and quits; no window, no server |
| `LINE_TEST_NO_SYSTEM_PYTHON=1` | skips every candidate except the one inside the app |
| `LINE_TEST_PAGE=<file>` | writes the first page's text to `<file>` and a picture to `<file>.png`, then quits (does not stop a server it started) |
| `LINE_TEST_OWN=<file>` | writes `own`, `foreign` or `started` after the ownership check, then quits (stops a server it started) |
| `LINE_TEST_PEEK=<file>` | the notch's reads return this JSON file (a fake `/api/peek`) instead of asking the server; the ownership check still runs first |
| `LINE_TEST_SUM=<file>` | after the second notch read (window counted as not in front) writes two lines, the dial's count and the session a LATEST click opens (`window` = no session), then quits |
| `LINE_TEST_NOTCH=<prefix>` | after 4 s writes the notch and menu pictures `<prefix>-<name>.png` (incl. `open-sessions`, `menu-sessions`, `menu-sessions-many`); does not quit, kill it by pid |
