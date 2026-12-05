"""linecrypt: sealed boxes for The Line relay. AES-256-GCM in pure Python, standard library only.

The relay carries only what seal() makes; it never holds a key. AES-GCM (not ChaCha20) because the clients that may
follow, iOS CryptoKit and browser WebCrypto, both have it built in. Checked in tools/selftest.py against the
McGrew-Viega GCM test vectors (AES-256 cases 13 to 16) and the FIPS-197 AES-256 example.

Box layout: nonce (12 random bytes) || ciphertext || tag (16 bytes). Same as CryptoKit's AES.GCM.SealedBox.combined.
Random 96-bit nonces: keep well under 2**32 boxes per key (a room makes a few thousand a day).
"""
import base64
import hashlib
import hmac
import os
import struct

# ---------------------------------------------------------------- AES-256 block cipher (encryption only: GCM needs no decrypt)


def _make_sbox():
    sbox = [0] * 256
    p = q = 1
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)   # p * 3 in GF(2^8)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09                                             # q / 3
        x = q ^ (((q << 1) | (q >> 7)) & 0xFF) ^ (((q << 2) | (q >> 6)) & 0xFF) \
            ^ (((q << 3) | (q >> 5)) & 0xFF) ^ (((q << 4) | (q >> 4)) & 0xFF)
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    return sbox


_S = _make_sbox()


def _xt(a):
    a <<= 1
    return (a ^ 0x11B) if a & 0x100 else a


def _ror(w, n):
    return ((w >> n) | (w << (32 - n))) & 0xFFFFFFFF


_TE0 = [(_xt(s) << 24) | (s << 16) | (s << 8) | (_xt(s) ^ s) for s in _S]
_TE1 = [_ror(w, 8) for w in _TE0]
_TE2 = [_ror(w, 16) for w in _TE0]
_TE3 = [_ror(w, 24) for w in _TE0]


def _sub_word(w):
    return (_S[w >> 24] << 24) | (_S[(w >> 16) & 255] << 16) | (_S[(w >> 8) & 255] << 8) | _S[w & 255]


def _expand(key):
    if len(key) != 32:
        raise ValueError("AES-256 needs a 32-byte key")
    w = list(struct.unpack(">8I", key))
    rcon = 1
    for i in range(8, 60):
        t = w[i - 1]
        if i % 8 == 0:
            t = _sub_word(((t << 8) & 0xFFFFFFFF) | (t >> 24)) ^ (rcon << 24)
            rcon = _xt(rcon)
        elif i % 8 == 4:
            t = _sub_word(t)
        w.append(w[i - 8] ^ t)
    return w


def _encrypt_block(rk, block):
    s0, s1, s2, s3 = struct.unpack(">4I", block)
    s0 ^= rk[0]; s1 ^= rk[1]; s2 ^= rk[2]; s3 ^= rk[3]
    T0, T1, T2, T3 = _TE0, _TE1, _TE2, _TE3
    k = 4
    for _ in range(13):
        t0 = T0[s0 >> 24] ^ T1[(s1 >> 16) & 255] ^ T2[(s2 >> 8) & 255] ^ T3[s3 & 255] ^ rk[k]
        t1 = T0[s1 >> 24] ^ T1[(s2 >> 16) & 255] ^ T2[(s3 >> 8) & 255] ^ T3[s0 & 255] ^ rk[k + 1]
        t2 = T0[s2 >> 24] ^ T1[(s3 >> 16) & 255] ^ T2[(s0 >> 8) & 255] ^ T3[s1 & 255] ^ rk[k + 2]
        t3 = T0[s3 >> 24] ^ T1[(s0 >> 16) & 255] ^ T2[(s1 >> 8) & 255] ^ T3[s2 & 255] ^ rk[k + 3]
        s0, s1, s2, s3 = t0, t1, t2, t3
        k += 4
    S = _S
    o0 = ((S[s0 >> 24] << 24) | (S[(s1 >> 16) & 255] << 16) | (S[(s2 >> 8) & 255] << 8) | S[s3 & 255]) ^ rk[56]
    o1 = ((S[s1 >> 24] << 24) | (S[(s2 >> 16) & 255] << 16) | (S[(s3 >> 8) & 255] << 8) | S[s0 & 255]) ^ rk[57]
    o2 = ((S[s2 >> 24] << 24) | (S[(s3 >> 16) & 255] << 16) | (S[(s0 >> 8) & 255] << 8) | S[s1 & 255]) ^ rk[58]
    o3 = ((S[s3 >> 24] << 24) | (S[(s0 >> 16) & 255] << 16) | (S[(s1 >> 8) & 255] << 8) | S[s2 & 255]) ^ rk[59]
    return struct.pack(">4I", o0, o1, o2, o3)


def aes256_block(key, block):
    """One AES-256 block. For the FIPS-197 check only."""
    return _encrypt_block(_expand(key), block)

# ---------------------------------------------------------------- GCM


_R = 0xE1 << 120


def _ghash_tables(h):
    """T[i][b] = (byte b at position i, all else zero) * H in GF(2^128), GCM bit order."""
    v = [0] * 128
    x = h
    for j in range(128):
        v[j] = x
        x = (x >> 1) ^ _R if x & 1 else x >> 1
    tables = []
    for i in range(16):
        t = [0] * 256
        for b in range(1, 256):
            hb = b.bit_length() - 1                 # highest set bit of b: value 1 << hb
            t[b] = t[b ^ (1 << hb)] ^ v[8 * i + (7 - hb)]
        tables.append(t)
    return tables


def _ghash(tables, aad, ct):
    y = 0
    for data in (aad, ct):
        n = len(data)
        if n % 16:
            data = data + b"\0" * (16 - n % 16)
        for off in range(0, len(data), 16):
            y ^= int.from_bytes(data[off:off + 16], "big")
            z = 0
            for i in range(16):
                z ^= tables[i][(y >> (8 * (15 - i))) & 255]
            y = z
    y ^= (len(aad) * 8 << 64) | (len(ct) * 8)
    z = 0
    for i in range(16):
        z ^= tables[i][(y >> (8 * (15 - i))) & 255]
    return z


def _ctr(rk, j0, data):
    n = len(data)
    if not n:
        return b""
    prefix, ctr = j0[:12], struct.unpack(">I", j0[12:])[0]
    blocks = []
    for i in range((n + 15) // 16):
        ctr = (ctr + 1) & 0xFFFFFFFF
        blocks.append(_encrypt_block(rk, prefix + struct.pack(">I", ctr)))
    ks = b"".join(blocks)[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(ks, "big")).to_bytes(n, "big")


class AESGCM:
    """AES-256-GCM with a 12-byte nonce and a 16-byte tag."""

    def __init__(self, key):
        self._rk = _expand(bytes(key))
        self._t = _ghash_tables(int.from_bytes(_encrypt_block(self._rk, b"\0" * 16), "big"))

    def _tag(self, nonce, aad, ct):
        j0 = nonce + b"\0\0\0\1"
        s = _ghash(self._t, aad, ct)
        return (s ^ int.from_bytes(_encrypt_block(self._rk, j0), "big")).to_bytes(16, "big")

    def encrypt(self, nonce, data, aad=b""):
        """ciphertext || tag"""
        if len(nonce) != 12:
            raise ValueError("nonce must be 12 bytes")
        ct = _ctr(self._rk, nonce + b"\0\0\0\1", bytes(data))
        return ct + self._tag(nonce, bytes(aad), ct)

    def decrypt(self, nonce, data, aad=b""):
        if len(nonce) != 12 or len(data) < 16:
            raise ValueError("box too short")
        ct, tag = bytes(data[:-16]), bytes(data[-16:])
        if not hmac.compare_digest(tag, self._tag(nonce, bytes(aad), ct)):
            raise ValueError("box failed its check (wrong key, or changed on the way)")
        return _ctr(self._rk, nonce + b"\0\0\0\1", ct)

# ---------------------------------------------------------------- boxes, keys, pairing code


def seal(key, data, aad=b""):
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, aad)


def open_box(key, box, aad=b""):
    """The plaintext, or ValueError when the box is short, forged, changed or sealed with another key or aad."""
    if len(box) < 28:
        raise ValueError("box too short")
    return AESGCM(key).decrypt(box[:12], box[12:], aad)


def new_room_key():
    return os.urandom(32)


def hkdf(ikm, salt, info, length=32):
    """RFC 5869 HKDF-SHA256 (same as CryptoKit's HKDF<SHA256>.deriveKey)."""
    prk = hmac.new(salt or b"\0" * 32, ikm, hashlib.sha256).digest()
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def derive(room_key):
    """What one room key gives: enc seals events; room_id (16 bytes, hex) goes into every box's AAD."""
    salt = b"the-line/v1"
    return {"enc": hkdf(room_key, salt, b"enc"), "room_id": hkdf(room_key, salt, b"room-id", 16).hex()}


def event_aad(room_id, event_id, sender):
    """A box opens only for this room, this event id and this sending device: it cannot be replayed under another."""
    return ("the-line|%s|%s|%s" % (room_id, event_id, sender)).encode("utf-8")


# Pairing code: LINE-XXXX-... base32 of
#   1 byte version (1) | 32 room key | 16 certificate pin (first 16 bytes of SHA-256 of the relay's DER certificate;
#   all zero = plain http on this computer, tests only) | 10 invite | 2 port | host (UTF-8, up to 63 bytes)
# plus 4 check characters. The owner moves it by hand once; it never goes into room/, git, logs, chat or the relay.
PAIR_VERSION = 1


def _b32(b):
    return base64.b32encode(b).decode("ascii").rstrip("=")


def _check(payload):
    return _b32(hashlib.sha256(b"the-line/pair/v1" + payload).digest())[:4]


def pairing_code(room_key, host, port, pin, invite):
    host_b = str(host).encode("utf-8")
    if len(room_key) != 32 or len(pin) != 16 or len(invite) != 10 or not 0 < int(port) < 65536 or not 0 < len(host_b) < 64:
        raise ValueError("bad pairing parts")
    payload = bytes([PAIR_VERSION]) + room_key + pin + invite + int(port).to_bytes(2, "big") + host_b
    s = _b32(payload) + _check(payload)
    return "LINE-" + "-".join(s[i:i + 4] for i in range(0, len(s), 4))


def parse_pairing_code(code):
    """{"room_key", "host", "port", "pin", "invite"}, or ValueError with a plain reason. Spaces, dashes and case do
    not matter; 0, 1 and 8 are read as O, I and B, since people copy codes by hand."""
    s = "".join(ch for ch in str(code or "").upper() if ch.isalnum())
    if s.startswith("LINE"):
        s = s[4:]
    s = s.replace("0", "O").replace("1", "I").replace("8", "B")
    if len(s) < 100:
        raise ValueError("That code is too short to be a pairing code (%d characters after LINE)." % len(s))
    body, check = s[:-4], s[-4:]
    try:
        payload = base64.b32decode(body + "=" * (-len(body) % 8))
    except Exception:
        raise ValueError("That is not a pairing code (it has characters a code never has).")
    if not hmac.compare_digest(check, _check(payload)):
        raise ValueError("The code has a typo: its last 4 characters do not match the rest.")
    if payload[0] != PAIR_VERSION or len(payload) < 62:
        raise ValueError("This pairing code is from another version of The Line.")
    try:
        host = payload[61:].decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("That is not a pairing code.")
    return {"room_key": payload[1:33], "pin": payload[33:49], "invite": payload[49:59],
            "port": int.from_bytes(payload[59:61], "big"), "host": host}
