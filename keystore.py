"""Where The Line keeps the API keys of the AI accounts.

Standard library only, Python 3.9+.

    set(ref, value)   store a key (ref is "vendor:<id>")
    has(ref)          True when a key is stored; decodes nothing
    delete(ref)       forget it; True when there was one
    get(ref)          the key itself. Only accounts.chat calls this.
    redact(text)      text with every key this process has handled removed

Windows: DPAPI, current-user scope (CryptProtectData through ctypes); the wrapped value is kept in
local/keys.json. Only this Windows user on this machine can unwrap it.
macOS: the login Keychain, generic-password items of service "The Line" (Security.framework
through ctypes, ported from an earlier project of the owner); local/keys.json only lists
which refs exist. Other systems: the value itself in local/keys.json, file mode 600.

Nothing here logs, prints or returns a key except get(). An error names the step, never a value.
"""
import base64
import ctypes
import json
import os
import re
import sys
import threading

# local/ of the data folder: THE_LINE_DATA when set (the installed app), else next to this file. Tests point it elsewhere.
DIR = os.path.join(os.path.abspath(os.environ.get("THE_LINE_DATA") or os.path.dirname(os.path.abspath(__file__))), "local")
SERVICE = os.environ.get("THE_LINE_KEYCHAIN_SERVICE") or "The Line"   # tests that run a real server set their own
REF_RE = re.compile(r"^[a-z0-9_]{1,32}:[a-z0-9_]{1,32}$")
_lock = threading.Lock()
_seen = set()   # every key value this process stored or read, so redact() can remove it anywhere


def scheme():
    if os.name == "nt":
        return "dpapi"
    if sys.platform == "darwin":
        return "keychain"
    return "plain"


def _path():
    return os.path.join(DIR, "keys.json")


def _load():
    try:
        with open(_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d):
    os.makedirs(DIR, exist_ok=True)
    tmp = _path() + ".tmp"
    # 0o600 from the first byte: there is no moment when another user could read the file
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, _path())
    try:
        os.chmod(_path(), 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------- Windows: DPAPI

def _dpapi(data, protect):
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_wchar_p if protect else ctypes.POINTER(ctypes.c_wchar_p),
                   ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                   ctypes.POINTER(DATA_BLOB)]
    fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    ok = fn(ctypes.byref(blob_in), None, None, None, None, 0x01, ctypes.byref(blob_out))   # 0x01: never show a prompt
    if not ok:
        raise OSError("DPAPI %s failed (error %d)" % ("protect" if protect else "unprotect", ctypes.GetLastError()))
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


# ---------------------------------------------------------------- macOS: the login Keychain

class KeychainError(Exception):
    pass


_kc = {"obj": None}


class _Keychain:
    """Security.framework's SecItem calls for generic-password items of SERVICE. Every CF object
    made here is released after the call; the secret bytes go to CFDataCreate and nowhere else."""
    NOT_FOUND = -25300
    DUPLICATE = -25299

    def __init__(self):
        sec = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.sec, self.cf = sec, cf
        vp, cp, lng = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long
        for lib, name, args, res in (
                (cf, "CFStringCreateWithCString", [vp, cp, ctypes.c_uint32], vp),
                (cf, "CFDataCreate", [vp, cp, lng], vp),
                (cf, "CFDictionaryCreateMutable", [vp, lng, vp, vp], vp),
                (cf, "CFDictionarySetValue", [vp, vp, vp], None),
                (cf, "CFDataGetLength", [vp], lng),
                (cf, "CFDataGetBytePtr", [vp], vp),
                (cf, "CFRelease", [vp], None),
                (sec, "SecItemAdd", [vp, vp], ctypes.c_int32),
                (sec, "SecItemCopyMatching", [vp, ctypes.POINTER(vp)], ctypes.c_int32),
                (sec, "SecItemUpdate", [vp, vp], ctypes.c_int32),
                (sec, "SecItemDelete", [vp], ctypes.c_int32)):
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, res
        self.k = {n: ctypes.c_void_p.in_dll(sec, n).value for n in (
            "kSecClass", "kSecClassGenericPassword", "kSecAttrService", "kSecAttrAccount", "kSecValueData",
            "kSecReturnData", "kSecMatchLimit", "kSecMatchLimitOne")}
        self.k["kCFBooleanTrue"] = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue").value
        self.kcb = ctypes.addressof(ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
        self.vcb = ctypes.addressof(ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))

    def _keep(self, ref, refs, what):
        if not ref:
            raise KeychainError("Keychain %s failed" % what)
        refs.append(ref)
        return ref

    def _dict(self, refs):
        return self._keep(self.cf.CFDictionaryCreateMutable(None, 0, self.kcb, self.vcb), refs, "dictionary")

    def _query(self, account, refs, data=None, read=False):
        k, cf = self.k, self.cf
        q = self._dict(refs)
        cf.CFDictionarySetValue(q, k["kSecClass"], k["kSecClassGenericPassword"])
        for key, text in (("kSecAttrService", SERVICE), ("kSecAttrAccount", account)):
            s = self._keep(cf.CFStringCreateWithCString(None, text.encode("utf-8"), 0x08000100), refs, "string")
            cf.CFDictionarySetValue(q, k[key], s)
        if data is not None:
            cf.CFDictionarySetValue(q, k["kSecValueData"], self._keep(cf.CFDataCreate(None, data, len(data)), refs, "data"))
        if read:
            cf.CFDictionarySetValue(q, k["kSecReturnData"], k["kCFBooleanTrue"])
            cf.CFDictionarySetValue(q, k["kSecMatchLimit"], k["kSecMatchLimitOne"])
        return q

    def _release(self, refs):
        for ref in reversed(refs):
            self.cf.CFRelease(ref)
        del refs[:]

    def put(self, account, data):
        refs = []
        try:
            status = int(self.sec.SecItemAdd(self._query(account, refs, data=data), None))
        finally:
            self._release(refs)
        if status == self.DUPLICATE:   # already there: update it in place
            try:
                attrs = self._dict(refs)
                self.cf.CFDictionarySetValue(attrs, self.k["kSecValueData"],
                                             self._keep(self.cf.CFDataCreate(None, data, len(data)), refs, "data"))
                status = int(self.sec.SecItemUpdate(self._query(account, refs), attrs))
            finally:
                self._release(refs)
        if status != 0:
            raise KeychainError("Keychain write failed (OSStatus %d)" % status)

    def read(self, account):
        refs, result = [], ctypes.c_void_p()
        try:
            status = int(self.sec.SecItemCopyMatching(self._query(account, refs, read=True), ctypes.byref(result)))
        finally:
            self._release(refs)
        if status == self.NOT_FOUND or (status == 0 and not result.value):
            return None
        if status != 0:
            raise KeychainError("Keychain read failed (OSStatus %d)" % status)
        try:
            n = int(self.cf.CFDataGetLength(result.value))
            return ctypes.string_at(self.cf.CFDataGetBytePtr(result.value), n) if n > 0 else b""
        finally:
            self.cf.CFRelease(result.value)

    def delete(self, account):
        refs = []
        try:
            status = int(self.sec.SecItemDelete(self._query(account, refs)))
        finally:
            self._release(refs)
        if status not in (0, self.NOT_FOUND):
            raise KeychainError("Keychain delete failed (OSStatus %d)" % status)
        return status == 0


def _keychain():
    if _kc["obj"] is None:
        try:
            _kc["obj"] = _Keychain()
        except (OSError, AttributeError, ValueError, TypeError) as e:
            raise KeychainError("the Keychain could not be opened (%s)" % e.__class__.__name__)
    return _kc["obj"]


# ---------------------------------------------------------------- the four calls

def _check(ref):
    if not REF_RE.match(str(ref or "")):
        raise ValueError("bad key reference")


def set(ref, value):   # noqa: A001 (the name the brief asks for)
    _check(ref)
    value = str(value or "")
    if not value:
        raise ValueError("empty key")
    with _lock:
        _seen.add(value)
        d = _load()
        how = scheme()
        if how == "dpapi":
            d[ref] = "dpapi:" + base64.b64encode(_dpapi(value.encode("utf-8"), True)).decode("ascii")
        elif how == "keychain":
            _keychain().put(ref, value.encode("utf-8"))
            d[ref] = "keychain"
        else:
            d[ref] = "plain:" + value
        _save(d)


def has(ref):
    _check(ref)
    return ref in _load()


def delete(ref):
    _check(ref)
    with _lock:
        d = _load()
        if ref not in d:
            return False
        if str(d[ref]) == "keychain":
            _keychain().delete(ref)
        d.pop(ref, None)
        _save(d)
        return True


def get(ref):
    """The key, or None. Called only by accounts.chat, right before a request to that company."""
    _check(ref)
    stored = str(_load().get(ref) or "")
    if stored.startswith("dpapi:"):
        value = _dpapi(base64.b64decode(stored[6:]), False).decode("utf-8")
    elif stored == "keychain":
        raw = _keychain().read(ref)
        value = raw.decode("utf-8") if raw is not None else None
    elif stored.startswith("plain:"):
        value = stored[6:]
    else:
        value = None
    if value:
        _seen.add(value)
    return value or None


# Shapes of keys from these companies, removed even when this process never saw the value
# (a provider can echo part of a key back in an error).
_KEY_SHAPES = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|sk-ant-[A-Za-z0-9_\-]{8,}|AIza[0-9A-Za-z_\-]{20,}|xai-[A-Za-z0-9]{8,})")


def redact(text):
    text = str(text or "")
    for v in sorted(_seen, key=len, reverse=True):
        if v:
            text = text.replace(v, "[key removed]")
    return _KEY_SHAPES.sub("[key removed]", text)
