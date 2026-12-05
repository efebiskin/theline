#!/usr/bin/env python3
"""Ears and a voice for a local model in The Line.

Started and stopped by server.py (the Voice switch on the page); it runs only while the switch is on.
Runs in its own Python (local/voice-venv), not the system one: it needs sounddevice, openwakeword,
mlx-whisper and kokoro-onnx. Everything is local: no audio or text leaves the machine.

Two ways in: say "hey Jarvis", or hold the page's Talk button (push to talk: it records exactly while
the button is held, no wake word needed).
Loop: wait for "hey Jarvis" -> record until you stop talking -> speech to text -> post the text to
the room as the owner's spoken message -> wait for the reply -> speak it.
Who is asked is decided by server.py, not here (0.15.3): a line said after the wake word goes to the voice agent
only; a line said while the button is held goes to whoever the page's Ask menu had picked at the press (the server
hands this listener the press's one-time id in voice_ptt.json, and the line is posted with it). With several
asked, the first reply that arrives is spoken; the others are only in the room.
While it speaks, the microphone is ignored, so it cannot wake itself.

Test hooks (no microphone, no speakers): VOICE_TEST_WAV=file.wav is fed in as the microphone once,
VOICE_TEST_OUT=file.wav receives what would have been spoken, then the program exits.
"""
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL = os.path.join(os.path.abspath(os.environ.get("THE_LINE_DATA") or HERE), "local")   # the data folder, like server.py
MODELS = os.path.join(LOCAL, "voice-models")
STATE = os.path.join(LOCAL, "voice_state.json")
PTT = os.path.join(LOCAL, "voice_ptt.json")   # written by server.py while the page's Talk button is held
CFG = json.loads(os.environ.get("VOICE_CONFIG") or "{}")
BASE = "http://127.0.0.1:%d" % int(CFG.get("port", 5120))
AGENT = CFG.get("agent", "local")
VOICE = CFG.get("voice", "bm_george")
SPEED = float(CFG.get("speed", 1.0))
THRESH = float(CFG.get("wake_threshold", 0.5))
WHISPER = CFG.get("whisper", "mlx-community/whisper-large-v3-turbo")
TEST_WAV, TEST_OUT = os.environ.get("VOICE_TEST_WAV"), os.environ.get("VOICE_TEST_OUT")
TEST_PTT = bool(os.environ.get("VOICE_TEST_PTT"))   # test: the whole test file is one held button
HELD_BUSY_WAIT = 120         # s: a held line waits this long for an asked member (a Claude) to finish something else
OPEN_BUSY_WAIT = 60          # s: the same wait for a line heard after the wake word (the voice agent only), as before
RATE, BLOCK = 16000, 1280     # 80 ms blocks: what the wake-word model expects
PARENT = os.getppid()         # the app that switched the ears on
AUTO_OFF = float(CFG.get("auto_off_minutes", 30)) * 60   # no wake word for this long: stop by itself


def orphaned():
    """True when the app that started the ears is gone. Then nobody has a switch for them: stop."""
    return os.getppid() != PARENT


def state(status, detail=""):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"status": status, "detail": detail, "ts": time.time(), "pid": os.getpid(), "voice": VOICE}, f)
    os.replace(tmp, STATE)
    print(time.strftime("%H:%M:%S"), status, detail, flush=True)


def http(path, body=None):
    headers = {"Content-Type": "application/json"}
    if body is not None:
        with open(os.path.join(LOCAL, "page_token"), encoding="utf-8") as f:
            headers["X-Line-Token"] = f.read().strip()
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def speakable(text):
    """What is worth saying aloud from a chat reply."""
    t = re.sub(r"```.*?```", " (code is in the chat) ", text or "", flags=re.S)
    t = re.sub(r"https?://\S+", " a link ", t)
    t = re.sub(r"[`*_#>|]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > 700:
        t = t[:700].rsplit(" ", 1)[0] + ". The rest is in the chat."
    return t


state("starting", "loading the voice, speech and wake-word models")
import soundfile as sf                       # noqa: E402
import scipy.signal as ss                    # noqa: E402
import mlx_whisper                           # noqa: E402
from kokoro_onnx import Kokoro               # noqa: E402
from openwakeword.model import Model         # noqa: E402

kokoro = Kokoro(os.path.join(MODELS, "kokoro-v1.0.onnx"), os.path.join(MODELS, "voices-v1.0.bin"))
wake = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
mlx_whisper.transcribe(np.zeros(RATE, dtype=np.float32), path_or_hf_repo=WHISPER, language="en")   # warm
frames = queue.Queue()
spoken = []
sd = None
if not TEST_WAV:
    import sounddevice as sd                 # noqa: E402


OUT_RATE = 24000   # what the voice model produces
out = {"s": None}


def play(audio, fade=True):
    """Write audio to the one open speaker stream. A few ms of fade at both ends: a sound that starts or
    stops at full level is heard as a click."""
    if out["s"] is None:
        out["s"] = sd.OutputStream(samplerate=OUT_RATE, channels=1, dtype="float32")
        out["s"].start()
        out["s"].write(np.zeros(int(OUT_RATE * 0.05), dtype=np.float32))   # let the speakers wake before the first word
    a = np.asarray(audio, dtype=np.float32).copy()
    n = min(int(OUT_RATE * 0.008), len(a) // 2)
    if fade and n:
        ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
        a[:n] *= ramp
        a[-n:] *= ramp[::-1]
    try:
        out["s"].write(a)
    except Exception:         # the speakers changed (headphones, a display): open the new default once and go on
        try:
            out["s"].close()
        except Exception:
            pass
        out["s"] = sd.OutputStream(samplerate=OUT_RATE, channels=1, dtype="float32")
        out["s"].start()
        out["s"].write(a)


def say(text):
    text = speakable(text)
    if not text:
        return
    state("speaking", text[:120])
    lang = "en-gb" if VOICE.startswith("b") else "en-us"
    parts = [p.strip() for p in re.findall(r"[^.!?]+[.!?]*", text) if p.strip()]
    if TEST_OUT:
        for part in parts:
            audio, sr = kokoro.create(part, voice=VOICE, speed=SPEED, lang=lang)
            spoken.append(audio)
            spoken.append(np.zeros(int(sr * 0.15), dtype=audio.dtype))
            say.sr = sr
        return
    # The next sentence is made while the current one plays, and everything goes through one speaker
    # stream that stays open. Opening and closing the speakers per sentence made a click and a gap each time.
    ready = queue.Queue()

    def make():
        try:
            for part in parts:
                ready.put(kokoro.create(part, voice=VOICE, speed=SPEED, lang=lang)[0])
        finally:
            ready.put(None)
    threading.Thread(target=make, daemon=True).start()
    while True:
        audio = ready.get()
        if audio is None:
            break
        play(audio)
        play(np.zeros(int(OUT_RATE * 0.12), dtype=np.float32))
    time.sleep(min(float(getattr(out["s"], "latency", 0.1) or 0.1), 0.5) + 0.05)   # written is not yet played: let it finish


def chime(freq=880, dur=0.12):
    if TEST_OUT or sd is None:
        return
    t = np.linspace(0, dur, int(OUT_RATE * dur), False)
    play((0.2 * np.sin(2 * np.pi * freq * t) * np.hanning(len(t))).astype(np.float32), fade=False)


def drain():
    while True:
        try:
            frames.get_nowait()
        except queue.Empty:
            return


def next_block(timeout=2.0):
    """One 80 ms block of int16 audio, or None when the test file has ended."""
    if TEST_WAV:
        try:
            return frames.get_nowait()
        except queue.Empty:
            return None
    return frames.get(timeout=timeout)


def rms_of(b):
    return float(np.sqrt(np.mean(b.astype(np.float32) ** 2)))


def ptt_down():
    """True while the Talk button is held. A press older than 90 s is ignored: a lost release must not
    leave the microphone recording."""
    if TEST_PTT:
        return True
    try:
        with open(PTT, encoding="utf-8") as f:
            d = json.load(f)
        ptt_down.ts = float(d.get("ts", 0))
        if d.get("down"):   # the press's one-time id and who it asks: kept for the line this press records
            ptt_down.hold = {"id": d.get("hold"), "ask": [str(a) for a in (d.get("ask") or [])]}
        return bool(d.get("down")) and ptt_down.ts != ptt_used["ts"] and time.time() - ptt_down.ts < 90
    except (OSError, ValueError):
        return False


ptt_used = {"ts": None}   # a press is used once: one whose release got lost must not record again after the answer


def louder(audio):
    top = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if 0 < top < 0.5:                        # a quiet microphone: bring it up before speech-to-text
        audio = audio * min(0.9 / top, 20.0)
    return audio


def record_held(preroll):
    """Push to talk: everything said while the button is held (60 s at most), plus a short tail."""
    got, tail = list(preroll[-2:]), 4
    for _ in range(int(60 / 0.08)):
        if not ptt_down():
            if tail == 0:
                break
            tail -= 1
        b = next_block()
        if b is None:
            break
        got.append(b)
    if ptt_down():            # still down at the 60 s cap: this press is spent
        ptt_used["ts"] = getattr(ptt_down, "ts", None)
    audio = np.concatenate(got).astype(np.float32) / 32768.0
    print("  push to talk: recorded %.1f s" % (len(audio) / RATE), flush=True)
    return louder(audio) if len(audio) >= RATE * 0.6 else None


def record(preroll, floor):
    """Collect speech until about a second of quiet. Returns float32 audio at 16 kHz.
    `floor` is the room's own noise level, measured while waiting for the wake word: speech is
    whatever is clearly louder than that, so a quiet microphone works as well as a loud one."""
    got, quiet, voiced, peak = list(preroll), 0, 0, 0.0
    limit = max(floor * 3.0, 40.0)
    for _ in range(int(20 / 0.08)):          # 20 s at most
        b = next_block()
        if b is None:
            break
        got.append(b)
        r = rms_of(b)
        peak = max(peak, r)
        if r > limit:
            voiced += 1
            quiet = 0
        else:
            quiet += 1
        if voiced >= 3 and quiet >= 14:      # about 1.1 s of quiet after speech
            break
        if voiced < 3 and len(got) > 90:     # 7 s and nobody spoke
            break
    audio = np.concatenate(got).astype(np.float32) / 32768.0
    print("  recorded %.1f s, noise floor %.0f, speech limit %.0f, loudest %.0f, voiced blocks %d"
          % (len(audio) / RATE, floor, limit, peak, voiced), flush=True)
    return louder(audio) if voiced >= 3 else None


def wait_reply(sent):
    """The answer to our line, or a plain-words reason there is none. The server says which (GET /api/voice/heard):
    the first reply from an asked member, every asked member failed, or no answer within its time limit. None when
    the app that started the ears is gone: then nothing is said."""
    name = urllib.request.quote(sent.get("file") or "")
    deadline = time.time() + float(CFG.get("reply_timeout", 180)) + 30   # the server's own limit comes first
    told = False
    while time.time() < deadline:
        if orphaned():
            return None
        time.sleep(0.4)
        try:
            st = http("/api/voice/heard?file=" + name)
        except Exception:
            continue
        if st.get("state") == "answered":
            return st.get("text") or ""
        if st.get("state") == "failed":
            return "I could not answer that. The reason is in the chat."
        if st.get("state") == "timeout":
            break
        if st.get("still") and not told:   # once, not every poll: state() also writes the log
            state("thinking", "still thinking: %s" % " + ".join(st.get("names") or []))
            told = True
    return "That took too long. Check the chat."


def agent_busy(ids):
    """True while any of these members is answering something else."""
    try:
        for p in http("/api/state").get("people", []):
            if p.get("id") in ids and (p.get("status") or {}).get("state") == "working":
                return True
    except Exception:
        pass
    return False


def handle(audio, held=False, hold=None):
    if audio is None:
        state("listening", "the button was held too briefly" if held else "heard the wake word but no speech after it")
        return
    state("transcribing")
    res = mlx_whisper.transcribe(audio, path_or_hf_repo=WHISPER, language="en")
    segs = res.get("segments") or []
    if segs and min(s.get("no_speech_prob", 0.0) for s in segs) > 0.6:   # whisper invents stock phrases from near-silence
        state("listening", "that did not sound like speech")
        return
    text = (res.get("text") or "").strip()
    text = re.sub(r"^\W*(hey|hi|okay|ok)?\W*jarvis\W*", "", text, flags=re.I).strip()
    if len(re.sub(r"\W", "", text)) < 2:
        state("listening", "heard no request")
        return
    asked = ((hold or {}).get("ask") or [AGENT]) if held else [AGENT]
    end = time.time() + (HELD_BUSY_WAIT if held else OPEN_BUSY_WAIT)
    while time.time() < end:                  # an asked member may be mid-reply to a typed message: its answer to
        if not agent_busy(asked):             # that one must not be read out as the answer to this one
            break
        time.sleep(0.4)
    state("thinking", text[:160])
    body = {"text": text, "voice": True}      # no "to": the server decides who is asked
    if held and (hold or {}).get("id"):
        body["held"] = hold["id"]
    reply = wait_reply(http("/api/send", body))
    if reply is not None:
        say(reply)


def main():
    stream = None
    if TEST_WAV:
        x, sr = sf.read(TEST_WAV)
        x = ss.resample_poly(x if x.ndim == 1 else x[:, 0], RATE, sr)
        pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
        pcm = np.concatenate([pcm, np.zeros(RATE * 2, dtype=np.int16)])      # the quiet after the request
        for i in range(0, len(pcm) - BLOCK, BLOCK):
            frames.put(pcm[i:i + BLOCK])
    else:
        def cb(indata, n, t, status):
            frames.put(indata[:, 0].copy())
        stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK, callback=cb)
        stream.start()
    state("listening", "say: hey Jarvis")
    recent, zero_since, told_silent, levels, last_wake = [], None, False, [], time.time()
    while True:
        if orphaned():
            break
        if not TEST_WAV and AUTO_OFF > 0 and time.time() - last_wake > AUTO_OFF:
            state("stopped", "switched itself off: no wake word for %d minutes" % (AUTO_OFF // 60))
            if stream:
                stream.stop()
            return
        try:
            b = next_block()
        except queue.Empty:
            state("problem", "the microphone gives no audio at all")
            time.sleep(3)
            continue
        if b is None:
            break
        if not TEST_WAV:   # macOS hands a program without microphone permission pure silence, not an error
            if not b.any():
                zero_since = zero_since or time.time()
                if time.time() - zero_since > 4 and not told_silent:
                    state("mic_silent", "The microphone gives pure silence. macOS has not allowed the microphone for the app "
                                        "that started The Line (System Settings > Privacy & Security > Microphone).")
                    told_silent = True
            else:
                if told_silent:
                    state("listening", "say: hey Jarvis")
                zero_since, told_silent = None, False
        recent = (recent + [b])[-4:]
        levels = (levels + [rms_of(b)])[-150:]          # the last 12 s
        if ptt_down():
            state("heard", "push to talk")
            hold = dict(getattr(ptt_down, "hold", None) or {})   # this press's id and pick, read at the press
            handle(record_held(recent), held=True, hold=hold)
            levels, last_wake, recent = [], time.time(), []
            wake.reset()
            if TEST_WAV:
                break
            drain()
            state("listening", "say: hey Jarvis")
            continue
        if wake.predict(b)["hey_jarvis"] >= THRESH:
            state("heard", "wake word")
            floor = float(np.percentile(levels, 20)) if TEST_WAV is None else 20.0   # quiet moments, not the wake word itself
            chime()                                     # what is said during the beep stays in the queue and is kept
            handle(record(recent, floor))
            levels, last_wake = [], time.time()
            wake.reset()
            drain() if not TEST_WAV else None
            recent = []
            if TEST_WAV:
                break
            chime(660)
            state("listening", "say: hey Jarvis")
    if TEST_OUT and spoken:
        sf.write(TEST_OUT, np.concatenate(spoken), getattr(say, "sr", 24000))
    if stream:
        stream.stop()
    state("stopped")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        state("stopped")
    except Exception as e:
        state("problem", "%s: %s" % (e.__class__.__name__, str(e)[:200]))
        sys.exit(1)
