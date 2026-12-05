"""AI accounts: members of the room that run at an AI company, reached with the owner's API key.

Standard library only, Python 3.9+.

    VENDORS                   the nine companies, each with three lanes (key, plan, this_machine)
    VENDOR_IDS                the "provider" values in config.json that route a member here
    vendor_table()            the table as the page shows it (with key_present per vendor)
    chat(agent, messages, timeout, stop) -> (ok, text, problem)
    list_models(agent)        -> (ok, names, total, problem): the company's own model list (0.15.4)

Request shapes, base URLs, model presets and the lane reasons are ported from an earlier project
of the owner (presets as of 2026-11-08). They were checked against fake servers only, never against
a real company.

A cloud member is TEXT ONLY: chat() sends the messages it is given and nothing else. No tools, no
files, no memory, no actions, whatever the agent's config says. server.run_cloud builds those
messages from the room's text alone.
"""
import http.client
import json
import re
import socket
import urllib.parse

import keystore

# Lane states: "offered" or "not_offered". "how" says what an offered lane means on this page:
#   "here"      set up on this page (the key lane)
#   "described" exists outside this page; the reason says where
_MACHINE_NOT_OFFERED = ("Not offered in this version: for this machine The Line lists only Ollama and Qwen "
                        "through Ollama.")


def _key_lane(company, extra=""):
    return {"state": "offered", "how": "here",
            "reason": "Your own %s API key, billed per use by %s.%s" % (company, company, extra)}


def _lane(state, reason, how=""):
    return {"state": state, "how": how, "reason": reason}


VENDORS = [
    {"id": "anthropic", "label": "Claude", "company": "Anthropic", "wire": "anthropic",
     "base_url": "https://api.anthropic.com",
     "presets": ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5", "claude-fable-5-2"],
     "key_hint": "Create a key in the Anthropic Console (API keys).",
     "lanes": {"key": _key_lane("Anthropic"),
               "plan": _lane("offered", "This is the room Claude on this machine (Claude Code sign-in). It is "
                                        "already a member of the room and stays as it is; nothing is set up here.",
                             "described"),
               "this_machine": _lane("not_offered", _MACHINE_NOT_OFFERED)}},
    {"id": "openai", "label": "ChatGPT", "company": "OpenAI", "wire": "openai",
     "base_url": "https://api.openai.com/v1",
     "presets": ["gpt-6.1-sol", "gpt-6-astra", "gpt-6.1-terra", "gpt-6-luna"],
     "key_hint": "Create a key on the OpenAI platform (API keys).",
     "lanes": {"key": _key_lane("OpenAI"),
               "plan": _lane("not_offered", "The Codex app can read every file on this computer even in "
                                            "read-only mode, so it needs its own file-access test first."),
               "this_machine": _lane("not_offered", _MACHINE_NOT_OFFERED)}},
    {"id": "gemini", "label": "Gemini", "company": "Google", "wire": "gemini",
     "base_url": "https://generativelanguage.googleapis.com/v1beta",
     "presets": ["gemini-flash-latest", "gemini-3.8-flash", "gemini-4-argon", "gemini-3.5-flash-lite",
                 "gemini-3.1-pro-preview"],
     "key_hint": "Create a Gemini API key in Google AI Studio.",
     "lanes": {"key": _key_lane("Google"),
               "plan": _lane("not_offered", "Google doesn't allow other apps to use your Google AI Pro/Ultra "
                                            "sign-in. Use a Gemini API key from Google AI Studio."),
               "this_machine": _lane("not_offered", _MACHINE_NOT_OFFERED)}},
    {"id": "deepseek", "label": "DeepSeek", "company": "DeepSeek", "wire": "openai",
     "base_url": "https://api.deepseek.com",
     "presets": ["deepseek-flash", "deepseek-v4-pro"],
     "key_hint": "Create a key on the DeepSeek platform.",
     "lanes": {"key": _key_lane("DeepSeek"),
               "plan": _lane("not_offered", "DeepSeek has no membership: API key only."),
               "this_machine": _lane("not_offered", _MACHINE_NOT_OFFERED)}},
    {"id": "moonshot", "label": "Kimi", "company": "Moonshot AI", "wire": "openai",
     "base_url": "https://api.moonshot.ai/v1",
     "presets": ["kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3"],
     "key_hint": "Create a key on the Kimi platform.",
     "lanes": {"key": _key_lane("Moonshot AI"),
               "plan": _lane("not_offered", "Moonshot limits Kimi Code memberships to personal, interactive use. "
                                            "For agents that run on their own, use a Kimi API key."),
               "this_machine": _lane("not_offered", _MACHINE_NOT_OFFERED)}},
    {"id": "xai", "label": "Grok", "company": "xAI", "wire": "openai",
     "base_url": "https://api.x.ai/v1",
     "presets": ["grok-4.7", "grok-4.6", "grok-4.5", "grok-4.3"],
     "key_hint": "Create a key in the xAI console.",
     "lanes": {"key": _key_lane("xAI"),
               "plan": _lane("not_offered", "Not tested in this version: use an xAI API key."),
               "this_machine": _lane("not_offered", _MACHINE_NOT_OFFERED)}},
    {"id": "qwen", "label": "Qwen", "company": "Alibaba Cloud", "wire": "openai",
     "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
     "presets": ["qwen3.8-flash", "qwen3.8-max", "qwen3.7-plus"],
     "key_hint": "Create a pay-as-you-go key in Alibaba Cloud Model Studio (Singapore region).",
     "lanes": {"key": _key_lane("Alibaba Cloud"),
               "plan": _lane("not_offered", "Not tested in this version: use a Model Studio API key. Coding Plan "
                                            "keys are refused: Alibaba forbids using them from apps."),
               "this_machine": _lane("offered", "Qwen's open models run on this computer through Ollama: add one "
                                                "as a local member (provider ollama in config.json).", "described")}},
    {"id": "mistral", "label": "Mistral", "company": "Mistral AI", "wire": "openai",
     "base_url": "https://api.mistral.ai/v1",
     "presets": ["mistral-small-latest", "codestral-latest", "ministral-14b-latest"],
     "key_hint": "Create a pay-as-you-go key in the Mistral console.",
     "lanes": {"key": _key_lane("Mistral AI"),
               "plan": _lane("not_offered", "Mistral asks apps to use a pay-as-you-go API key from its console."),
               "this_machine": _lane("not_offered", _MACHINE_NOT_OFFERED)}},
    # id "ollama_cloud", not "ollama": "ollama" is already the provider of the local members
    {"id": "ollama_cloud", "label": "Ollama", "company": "Ollama", "wire": "openai",
     "base_url": "https://ollama.com/v1",
     "presets": ["kimi-k3", "glm-5.3", "deepseek-v4.1-flash", "mistral-large-4", "gemma4:31b"],
     "key_hint": "Create an API key on ollama.com.",
     "lanes": {"key": _key_lane("Ollama", " The model runs on Ollama's servers, not on this computer."),
               "plan": _lane("offered", "Your signed-in Ollama app on this machine. Its cloud models are added as "
                                        "local members (provider ollama in config.json); nothing is set up here.",
                             "described"),
               "this_machine": _lane("offered", "Ollama on this computer: the local members already in the room "
                                                "(provider ollama in config.json).", "described")}},
]
VENDOR_BY_ID = {v["id"]: v for v in VENDORS}
VENDOR_IDS = frozenset(VENDOR_BY_ID)
LOOPBACK = ("127.0.0.1", "localhost", "::1")
MAX_ANSWER = 2 * 1024 * 1024   # bytes read from a company's answer at most
# A model name as the page may set it (0.15.4) and as a company's model list is filtered: letters and digits first,
# then letters, digits and . _ : / @ + -, at most 100 characters.
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}$")
LIST_TIMEOUT = 15              # s: a company's model list
LIST_BYTES = 1024 * 1024       # bytes read from a model list at most
LIST_MAX = 300                 # names kept from one list at most


def key_ref(vendor_id):
    return "vendor:" + vendor_id


def share_notice(vendor_id, share_room):
    """What goes to the company, as the switch "Share the recent room" on a member's row says it."""
    company = VENDOR_BY_ID[vendor_id]["company"]
    if share_room:
        return "The recent messages of the room, other AIs' answers included, are sent to %s." % company
    return "Only your messages to it and its own answers are sent to %s." % company


def notice(vendor_id):
    v = VENDOR_BY_ID[vendor_id]
    return ("It answers only when you address it. When %s is addressed, only your messages to it and its own answers "
            "are sent to %s. The switch Share the recent room on its row sends the recent room as well."
            % (v["label"], v["company"]))


def vendor_table():
    out = []
    for v in VENDORS:
        row = {k: v[k] for k in ("id", "label", "company", "presets", "key_hint", "lanes")}
        row["key_present"] = keystore.has(key_ref(v["id"]))
        row["notice"] = notice(v["id"])
        out.append(row)
    return out


def endpoint(agent, vendor):
    """(base address, note) for one member's requests. A company's key only ever goes to that company's own
    address. A "base_url" in config.json is used only when its host is this machine (127.0.0.1, localhost,
    ::1: the self-test's fake company); any other value is ignored and `note` says so in plain words."""
    own = vendor["base_url"].rstrip("/")
    custom = str(agent.get("base_url") or "").strip()
    if not custom:
        return own, None
    u = urllib.parse.urlparse(custom)
    if u.scheme in ("http", "https") and (u.hostname or "").lower() in LOOPBACK:
        return custom.rstrip("/"), None
    return own, ("Its base_url in config.json is not on this machine, so it is ignored: requests go to %s's own "
                 "address." % vendor["company"])


def member_problem(agent):
    """None when a cloud member can be asked; otherwise the reason, in plain words."""
    v = VENDOR_BY_ID.get(agent.get("provider"))
    if not v:
        return "Unknown company %r in config.json" % agent.get("provider")
    if not keystore.has(key_ref(v["id"])):
        return "No %s API key is stored on this machine. Add one under AI accounts." % v["company"]
    if not (agent.get("model") or "").strip():
        return "No model is set for it in config.json"
    return None


# ---------------------------------------------------------------- the three wire formats

# Claude families that think unless told otherwise (ported from providers/anthropic.py): their
# max_tokens needs room for the thinking, or the answer comes back empty.
_THINKING_RE = re.compile(r"(?:^|[^a-z0-9])claude-(?:(?:fable|mythos)(?![a-z0-9])|(?:opus|sonnet|haiku)-(\d+)(?![0-9]))")
REPLY_TOKENS = 4000       # a chat reply
THINKING_HEADROOM = 16000  # the same headroom the reference adapters add for thinking models


def _thinks(model):
    g = _THINKING_RE.search(str(model or "").lower())
    return bool(g) and (g.group(1) is None or int(g.group(1)) >= 5)


def _split(messages):
    system = "\n\n".join(str(m["content"]) for m in messages if m.get("role") == "system")
    rest = [{"role": "assistant" if m.get("role") == "assistant" else "user", "content": str(m["content"])}
            for m in messages if m.get("role") != "system"]
    return system, rest


def build_request(vendor, model, key, messages):
    """(path suffix, headers, body) for one call. Text only: there is no field for tools here."""
    wire = vendor["wire"]
    system, rest = _split(messages)
    if wire == "anthropic":
        body = {"model": model, "max_tokens": REPLY_TOKENS + (THINKING_HEADROOM if _thinks(model) else 0),
                "messages": rest}
        if system:
            body["system"] = system
        if _thinks(model):
            body["output_config"] = {"effort": "medium"}
        return "/v1/messages", {"x-api-key": key, "anthropic-version": "2023-06-01"}, body
    if wire == "gemini":
        model = model[len("models/"):] if model.startswith("models/") else model
        body = {"contents": [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                             for m in rest],
                "generationConfig": {"maxOutputTokens": REPLY_TOKENS + THINKING_HEADROOM}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        # the key goes in a header, never in the URL (URLs end up in more places than headers)
        return "/models/%s:generateContent" % urllib.parse.quote(model, safe=".-_:"), {"x-goog-api-key": key}, body
    body = {"model": model, "messages": ([{"role": "system", "content": system}] if system else []) + rest}
    if vendor["id"] == "qwen":
        body["enable_thinking"] = False   # Qwen3.x think by default; a chat reply does not wait for that
    return "/chat/completions", {"Authorization": "Bearer " + key}, body


def parse_reply(vendor, data):
    """(text, problem) from a 200 answer."""
    wire = vendor["wire"]
    if wire == "anthropic":
        if data.get("stop_reason") == "refusal":
            return "", "%s declined to answer (stop_reason refusal)." % vendor["company"]
        return "".join(str(b.get("text", "")) for b in data.get("content") or []
                       if isinstance(b, dict) and b.get("type") == "text"), None
    if wire == "gemini":
        cands = data.get("candidates") or []
        first = cands[0] if cands and isinstance(cands[0], dict) else {}
        if not first and (data.get("promptFeedback") or {}).get("blockReason"):
            return "", "%s blocked the request (%s)." % (vendor["company"], data["promptFeedback"]["blockReason"])
        parts = (first.get("content") or {}).get("parts") or []
        return "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict) and not p.get("thought")), None
    choices = data.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
    content = msg.get("content")
    if isinstance(content, list):   # some compatible servers return parts
        content = "".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in content)
    return str(content or ""), None


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def usage_of(vendor, data):
    """0.17.0: the token counts a 200 answer reports in its own usage field, as reported (never computed): Anthropic's
    usage, Gemini's usageMetadata, the chat-completions usage. No money: none of these states a cost in money, so no
    cost is read. None when the answer has no counts."""
    wire, out = vendor["wire"], {}
    if wire == "anthropic":
        u, fields = data.get("usage"), (("input_tokens", "input"), ("output_tokens", "output"),
                                         ("cache_read_input_tokens", "cache_read"), ("cache_creation_input_tokens", "cache_write"))
    elif wire == "gemini":
        u, fields = data.get("usageMetadata"), (("promptTokenCount", "input"), ("candidatesTokenCount", "output"),
                                                ("cachedContentTokenCount", "cache_read"))
    else:
        u, fields = data.get("usage"), (("prompt_tokens", "input"), ("completion_tokens", "output"))
        details = u.get("prompt_tokens_details") if isinstance(u, dict) else None
        if isinstance(details, dict) and _count(details.get("cached_tokens")) is not None:
            out["cache_read"] = details["cached_tokens"]
    if not isinstance(u, dict):
        return None
    for src, dst in fields:
        if _count(u.get(src)) is not None:
            out[dst] = u[src]
    return dict(out, source="company:" + vendor["id"]) if out else None


def _error_text(data, raw):
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err.get("type") or err)
    if err:
        return str(err)
    if isinstance(data, dict) and data.get("message"):
        return str(data["message"])
    return raw.decode("utf-8", "replace").strip()


class _Hangup:
    """What server.stop_agent gets as the turn's connection. Its shutdown + close did not end the wait on
    Windows (measured on a Windows 11 PC: the full 6 s of a slow answer): the response's file object holds the socket,
    so close() never reached the system. Here close() detaches the handle and closes it for real."""

    def __init__(self, conn):
        self.conn = conn

    @property
    def sock(self):
        return self.conn.sock

    def close(self):
        s = self.conn.sock
        if s is not None:
            try:
                fd = s.detach()
                if fd is not None and fd >= 0:
                    socket.socket(fileno=fd).close()
            except Exception:
                pass
        try:
            self.conn.close()
        except Exception:
            pass


def clean_names(names):
    """Model names as the page may show them: only MODEL_RE names, each once, sorted, at most LIST_MAX.
    Returns (kept, how many valid names there were before the cap)."""
    seen = sorted({str(n) for n in names if isinstance(n, str) and MODEL_RE.match(n)})
    return seen[:LIST_MAX], len(seen)


def list_request(vendor, key):
    """(path suffix, headers) of a company's own model-list endpoint, on the base its chat requests use."""
    wire = vendor["wire"]
    if wire == "anthropic":
        return "/v1/models?limit=1000", {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if wire == "gemini":
        return "/models?pageSize=1000", {"x-goog-api-key": key}   # the key in a header, never in the URL
    return "/models", {"Authorization": "Bearer " + key}


def parse_list(vendor, data):
    """The raw names in a 200 answer of a model-list endpoint (not yet filtered)."""
    if vendor["wire"] == "gemini":
        out = []
        for m in data.get("models") or []:
            if not isinstance(m, dict):
                continue
            ways = m.get("supportedGenerationMethods")
            if isinstance(ways, list) and "generateContent" not in ways:
                continue   # an embedding model and the like: chat() could not use it
            name = str(m.get("name") or "")
            out.append(name[len("models/"):] if name.startswith("models/") else name)
        return out
    return [m.get("id") for m in data.get("data") or [] if isinstance(m, dict)]


def list_models(agent):
    """The member's company's own list of models. Returns (ok, names, total, problem). One GET to the same base address
    chat() uses (the company's own, or one on this machine), with the stored key; LIST_TIMEOUT s; at most LIST_BYTES
    read; names filtered by MODEL_RE, at most LIST_MAX. The key is never in the answer, a problem text or the URL."""
    vendor = VENDOR_BY_ID.get(agent.get("provider"))
    if not vendor:
        return False, [], 0, "Unknown company %r in config.json" % agent.get("provider")
    base, _ = endpoint(agent, vendor)
    u = urllib.parse.urlparse(base)
    if u.scheme not in ("https", "http") or not u.hostname:
        return False, [], 0, "base_url %r in config.json is not a web address" % base
    if u.scheme == "http" and u.hostname not in LOOPBACK:
        return False, [], 0, "base_url must be https (plain http only to this machine)"
    try:
        key = keystore.get(key_ref(vendor["id"]))
    except Exception as e:
        return False, [], 0, keystore.redact("The stored %s key could not be read: %s" % (vendor["company"], e))
    if not key:
        return False, [], 0, "No %s API key is stored on this machine. Add one under AI accounts." % vendor["company"]
    path, headers = list_request(vendor, key)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.hostname, u.port, timeout=LIST_TIMEOUT)
    try:
        conn.request("GET", (u.path or "") + path, headers=headers)
        r = conn.getresponse()
        raw = r.read(LIST_BYTES + 1)
        status = r.status
    except (socket.timeout, TimeoutError):
        return False, [], 0, "No answer from %s within %s s." % (u.hostname, LIST_TIMEOUT)
    except Exception as e:
        return False, [], 0, keystore.redact("No answer from %s (%s)." % (u.hostname, e.__class__.__name__))
    finally:
        try:
            conn.close()
        except Exception:
            pass
    if len(raw) > LIST_BYTES:
        return False, [], 0, "%s sent a model list larger than 1 MB, so it was dropped." % vendor["company"]
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        data = None
    if status != 200:
        why = re.sub(r"\s+", " ", _error_text(data if isinstance(data, dict) else {}, raw))[:300]
        return False, [], 0, keystore.redact("%s answered %d: %s" % (vendor["company"], status, why or "no reason given"))
    if not isinstance(data, dict):
        return False, [], 0, "%s sent a model list that is not JSON." % vendor["company"]
    names, total = clean_names(parse_list(vendor, data))
    return True, names, total, None


def chat(agent, messages, timeout, stop):
    """One answer from the member's company. Returns (ok, text, problem).

    `stop` is the dict server.running holds for this turn: the open connection is put in
    stop["conn"], so a click on Stop (server.stop_agent) shuts the socket and ends the wait, and
    stop["stopped"] set before the request means no request is made."""
    vendor = VENDOR_BY_ID.get(agent.get("provider"))
    if not vendor:
        return False, "", "Unknown company %r in config.json" % agent.get("provider")
    model = (agent.get("model") or "").strip()
    if not model:
        return False, "", "No model is set for it in config.json"
    base, _ = endpoint(agent, vendor)   # the company's own address, or one on this machine
    u = urllib.parse.urlparse(base)
    if u.scheme not in ("https", "http") or not u.hostname:
        return False, "", "base_url %r in config.json is not a web address" % base
    if u.scheme == "http" and u.hostname not in LOOPBACK:   # a key never travels unencrypted off this machine
        return False, "", "base_url must be https (plain http only to this machine)"
    try:
        key = keystore.get(key_ref(vendor["id"]))
    except Exception as e:
        return False, "", keystore.redact("The stored %s key could not be read: %s" % (vendor["company"], e))
    if not key:
        return False, "", "No %s API key is stored on this machine. Add one under AI accounts." % vendor["company"]
    path, headers, body = build_request(vendor, model, key, messages)
    headers["Content-Type"] = "application/json"
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.hostname, u.port, timeout=timeout)
    if stop is not None:
        if stop.get("stopped"):
            return False, "", "stopped"
        stop["conn"] = _Hangup(conn)
    where = u.hostname
    try:
        conn.request("POST", (u.path or "") + path, body=json.dumps(body).encode("utf-8"), headers=headers)
        r = conn.getresponse()
        raw = r.read(MAX_ANSWER + 1)   # never more than 2 MB into memory, whatever the other side sends
        status = r.status
    except (socket.timeout, TimeoutError):
        return False, "", "No answer from %s within %s s." % (where, timeout)
    except Exception as e:
        if stop is not None and stop.get("stopped"):
            return False, "", "stopped"
        return False, "", keystore.redact("No answer from %s (%s)." % (where, e.__class__.__name__))
    finally:
        try:
            conn.close()
        except Exception:
            pass
    if len(raw) > MAX_ANSWER:
        return False, "", "%s sent an answer larger than 2 MB, so it was dropped." % vendor["company"]
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        data = {}
    if status != 200:
        why = re.sub(r"\s+", " ", _error_text(data, raw))[:300]
        return False, "", keystore.redact("%s answered %d: %s" % (vendor["company"], status, why or "no reason given"))
    if not isinstance(data, dict):
        return False, "", "%s sent an answer that is not JSON." % vendor["company"]
    text, problem = parse_reply(vendor, data)
    if problem:
        return False, "", keystore.redact(problem)
    if stop is not None:   # 0.17.0: the reported token counts travel back in the turn's dict, beside the connection
        u = usage_of(vendor, data)
        if u:
            stop["usage"] = u
    return True, keystore.redact(text.strip()), None
