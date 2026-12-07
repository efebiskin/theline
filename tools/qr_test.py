"""qr.py (1.4.0) against a decoder of its own: the decoder below shares no table or algorithm with qr.py (its own
data-codeword and block tables, alignment table, GF(256), format and version checks, zigzag and de-interleave), so a
mistake in qr.py cannot hide behind the same mistake here. Then python-qrcode (exact modules under the same mask) and
OpenCV's detector (a real reader, on a rendered picture) when they are installed; neither is needed, and nothing is
installed. Stdlib only, Python 3.9. Run: python3 tools/qr_test.py"""
import hashlib
import os
import random
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import qr   # noqa: E402

passed, failed = [], []


def check(name, ok, detail=""):
    (passed if ok else failed).append(name)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)[:400]), flush=True)


# ---------------------------------------------------------------- the independent decoder

# Data codewords per version (1 to 40) for L, M, Q, H: ISO/IEC 18004 table 7, typed here as the standard prints it.
DATA_CW = [
    (19, 16, 13, 9), (34, 28, 22, 16), (55, 44, 34, 26), (80, 64, 48, 36), (108, 86, 62, 46),
    (136, 108, 76, 60), (156, 124, 88, 66), (194, 154, 110, 86), (232, 182, 132, 100), (274, 216, 154, 122),
    (324, 254, 180, 140), (370, 290, 206, 158), (428, 334, 244, 180), (461, 365, 261, 197), (523, 415, 295, 223),
    (589, 453, 325, 253), (647, 507, 367, 283), (721, 563, 397, 313), (795, 627, 445, 341), (861, 669, 485, 385),
    (932, 714, 512, 406), (1006, 782, 568, 442), (1094, 860, 614, 464), (1174, 914, 664, 514), (1276, 1000, 718, 538),
    (1370, 1062, 754, 596), (1468, 1128, 808, 628), (1531, 1193, 871, 661), (1631, 1267, 911, 701),
    (1735, 1373, 985, 745), (1843, 1455, 1033, 793), (1955, 1541, 1115, 845), (2071, 1631, 1171, 901),
    (2191, 1725, 1231, 961), (2306, 1812, 1286, 986), (2434, 1914, 1354, 1054), (2566, 1992, 1426, 1096),
    (2702, 2102, 1502, 1142), (2812, 2216, 1582, 1222), (2956, 2334, 1666, 1276),
]
# Error correction blocks per version for L, M, Q, H (table 9).
NBLOCKS = [
    (1, 1, 1, 1), (1, 1, 1, 1), (1, 1, 2, 2), (1, 2, 2, 4), (1, 2, 4, 4), (2, 4, 4, 4), (2, 4, 6, 5), (2, 4, 6, 6),
    (2, 5, 8, 8), (4, 5, 8, 8), (4, 5, 8, 11), (4, 8, 10, 11), (4, 9, 12, 16), (4, 9, 16, 16), (6, 10, 12, 18),
    (6, 10, 17, 16), (6, 11, 16, 19), (6, 13, 18, 21), (7, 14, 21, 25), (8, 16, 20, 25), (8, 17, 23, 25),
    (9, 17, 23, 34), (9, 18, 25, 30), (10, 20, 27, 32), (12, 21, 29, 35), (12, 23, 34, 37), (12, 25, 34, 40),
    (13, 26, 35, 42), (14, 28, 38, 45), (15, 29, 40, 48), (16, 31, 43, 51), (17, 33, 45, 54), (18, 35, 48, 57),
    (19, 37, 51, 60), (19, 38, 53, 63), (20, 40, 56, 66), (21, 43, 59, 70), (22, 45, 62, 74), (24, 47, 65, 77),
    (25, 49, 68, 81),
]
# Alignment pattern centres (annex E).
ALIGN = [
    [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50],
    [6, 30, 54], [6, 32, 58], [6, 34, 62], [6, 26, 46, 66], [6, 26, 48, 70], [6, 26, 50, 74], [6, 30, 54, 78],
    [6, 30, 56, 82], [6, 30, 58, 86], [6, 34, 62, 90], [6, 28, 50, 72, 94], [6, 26, 50, 74, 98],
    [6, 30, 54, 78, 102], [6, 28, 54, 80, 106], [6, 32, 58, 84, 110], [6, 30, 58, 86, 114], [6, 34, 62, 90, 118],
    [6, 26, 50, 74, 98, 122], [6, 30, 54, 78, 102, 126], [6, 26, 52, 78, 104, 130], [6, 30, 56, 82, 108, 134],
    [6, 34, 60, 86, 112, 138], [6, 30, 58, 86, 114, 142], [6, 34, 62, 90, 118, 146], [6, 30, 54, 78, 102, 126, 150],
    [6, 24, 50, 76, 102, 128, 154], [6, 28, 54, 80, 106, 132, 158], [6, 32, 58, 84, 110, 136, 162],
    [6, 26, 54, 82, 110, 138, 166], [6, 30, 58, 86, 114, 142, 170],
]
LEVEL_OF_BITS = {1: "L", 0: "M", 3: "Q", 2: "H"}
COL = "LMQH"

# GF(256) by multiplication tables built from the shift-and-reduce definition (no log tables, unlike qr.py).
def _gf_mul_slow(a, b):
    p = 0
    while b:
        if b & 1:
            p ^= a
        a <<= 1
        if a & 0x100:
            a ^= 0x11D
        b >>= 1
    return p


ALPHA_POW = [1]
for _ in range(600):
    ALPHA_POW.append(_gf_mul_slow(ALPHA_POW[-1], 2))


def poly_mod(value, gen, gen_deg, total_bits):
    for i in range(total_bits - 1, gen_deg - 1, -1):
        if value >> i & 1:
            value ^= gen << (i - gen_deg)
    return value


def format_cells(n):
    """(row, col) of format bits 14 down to 0, both copies, read the way ISO 18004 figure 25 draws them."""
    one = [(8, c) for c in (0, 1, 2, 3, 4, 5, 7)] + [(8, 8), (7, 8)] + [(r, 8) for r in (5, 4, 3, 2, 1, 0)]
    two = [(r, 8) for r in range(n - 1, n - 8, -1)] + [(8, c) for c in range(n - 8, n)]
    return one, two


def function_map(n, version):
    f = [[False] * n for _ in range(n)]

    def box(r0, c0, h, w):
        for r in range(max(0, r0), min(n, r0 + h)):
            for c in range(max(0, c0), min(n, c0 + w)):
                f[r][c] = True
    box(0, 0, 9, 9)            # finder, separator and format (top left)
    box(0, n - 8, 9, 8)        # finder, separator and format (top right)
    box(n - 8, 0, 8, 9)        # finder, separator, format and the dark module (bottom left)
    box(6, 0, 1, n)
    box(0, 6, n, 1)
    cs = ALIGN[version - 1]
    for r in cs:
        for c in cs:
            if (r, c) in ((6, 6), (6, cs[-1]), (cs[-1], 6)):
                continue
            box(r - 2, c - 2, 5, 5)
    if version >= 7:
        box(0, n - 11, 6, 3)
        box(n - 11, 0, 3, 6)
    return f


def unmask_bit(k, i, j):
    """True where mask k flips the module at row i, column j (table 10)."""
    if k == 0:
        return (i + j) % 2 == 0
    if k == 1:
        return i % 2 == 0
    if k == 2:
        return j % 3 == 0
    if k == 3:
        return (i + j) % 3 == 0
    if k == 4:
        return ((i // 2) + (j // 3)) % 2 == 0
    if k == 5:
        return ((i * j) % 2) + ((i * j) % 3) == 0
    if k == 6:
        return (((i * j) % 2) + ((i * j) % 3)) % 2 == 0
    return (((i + j) % 2) + ((i * j) % 3)) % 2 == 0


class DecodeError(Exception):
    pass


def decoded(rows):
    """decode()'s bytes, or the reason it failed (a check fails on it instead of the run stopping)."""
    try:
        return decode(rows)["data"]
    except DecodeError as e:
        return "DecodeError: %s" % e


def decode(rows):
    """{"version", "level", "mask", "data"} from rows of "0"/"1" (no quiet zone); DecodeError when anything is off."""
    n = len(rows)
    m = [[ch == "1" for ch in r] for r in rows]
    if any(len(r) != n for r in m) or (n - 17) % 4 or not 21 <= n <= 177:
        raise DecodeError("not a square of a QR size")
    version = (n - 17) // 4
    words = []
    for cells in format_cells(n):
        v = 0
        for r, c in cells:
            v = v << 1 | m[r][c]
        words.append(v ^ 0x5412)
    if words[0] != words[1]:
        raise DecodeError("the two format copies differ")
    fmt = words[0]
    if poly_mod(fmt, 0x537, 10, 15):
        raise DecodeError("format BCH check failed")
    level, mask = LEVEL_OF_BITS[fmt >> 13], fmt >> 10 & 7
    if not m[n - 8][8]:
        raise DecodeError("no dark module")
    if version >= 7:
        for block in ((lambda i: (i // 3, n - 11 + i % 3)), (lambda i: (n - 11 + i % 3, i // 3))):
            v = 0
            for i in range(17, -1, -1):
                r, c = block(i)
                v = v << 1 | m[r][c]
            if poly_mod(v, 0x1F25, 12, 18) or v >> 12 != version:
                raise DecodeError("version info check failed")
    fn = function_map(n, version)
    bits = []
    col, up = n - 1, True
    while col > 0:
        if col == 6:
            col -= 1
        order = range(n - 1, -1, -1) if up else range(n)
        for r in order:
            for c in (col, col - 1):
                if not fn[r][c]:
                    bits.append(m[r][c] ^ unmask_bit(mask, r, c))
        up = not up
        col -= 2
    total = len(bits) // 8
    cw = [int("".join("1" if b else "0" for b in bits[i * 8:i * 8 + 8]), 2) for i in range(total)]
    li = COL.index(level)
    ndata, nb = DATA_CW[version - 1][li], NBLOCKS[version - 1][li]
    if (total - ndata) % nb:
        raise DecodeError("blocks do not divide the error correction codewords")
    ec = (total - ndata) // nb
    nlong = ndata % nb
    short = ndata // nb
    blocks = [[] for _ in range(nb)]
    k = 0
    for i in range(short + 1):
        for b in range(nb):
            if i < short or b >= nb - nlong:
                blocks[b].append(cw[k])
                k += 1
    for i in range(ec):
        for b in range(nb):
            blocks[b].append(cw[k])
            k += 1
    for b, blk in enumerate(blocks):
        for j in range(ec):
            s, a = 0, ALPHA_POW[j]
            for c in blk:
                s = _gf_mul_slow(s, a) ^ c
            if s:
                raise DecodeError("block %d: syndrome %d is not zero" % (b, j))
    data = []
    for blk in blocks:
        data.extend(blk[:len(blk) - ec])
    stream = "".join(format(x, "08b") for x in data)
    if stream[:4] != "0100":
        raise DecodeError("not byte mode: " + stream[:4])
    nlen = 8 if version < 10 else 16
    count = int(stream[4:4 + nlen], 2)
    at = 4 + nlen
    if at + 8 * count > len(stream):
        raise DecodeError("count runs past the data")
    out = bytes(int(stream[at + 8 * i:at + 8 * i + 8], 2) for i in range(count))
    at += 8 * count
    pos = min(at + 4, len(stream))          # the terminator: up to four 0 bits
    pos2 = pos + (-pos % 8)                 # then 0 bits to the byte boundary
    if stream[at:pos2].strip("0"):
        raise DecodeError("no terminator")
    pads = [int(stream[i:i + 8], 2) for i in range(pos2, len(stream), 8)]
    if pads != [(0xEC, 0x11)[i % 2] for i in range(len(pads))]:
        raise DecodeError("pad codewords are not EC 11 ...")
    return {"version": version, "level": level, "mask": mask, "data": out}


def capacity(version, level):
    """The most bytes that fit this version at this level (byte mode)."""
    return DATA_CW[version - 1][COL.index(level)] - (2 if version < 10 else 3)


def payload_like(n, seed):
    """n bytes like the pairing payload's text: theline://pair/LINEPHONE1- then base64url characters."""
    rnd = random.Random(seed)
    head = b"theline://pair/LINEPHONE1-"
    abc = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    body = bytes(rnd.choice(abc) for _ in range(max(0, n - len(head))))
    return (head + body)[:n]


def run():
    # ---------------------------------------------------------------- (a) round trip through the decoder
    bad = []
    for level in "LM":
        for v in range(1, 41):
            for n in sorted({capacity(v, level), (capacity(v - 1, level) + 1) if v > 1 else 1}):
                data = os.urandom(n)
                q = qr.encode(data, level)
                try:
                    d = decode(q["rows"])
                    if (d["data"], d["version"], d["level"], d["mask"]) != (data, v, level, q["mask"]) or q["version"] != v:
                        bad.append((level, v, n, q["version"], d["version"]))
                except DecodeError as e:
                    bad.append((level, v, n, str(e)))
    check("(a) every version 1 to 40 at L and M, at the smallest and the largest length that lands there, decodes "
          "back to the same bytes, version, level and mask (format BCH, every block's syndromes zero, padding)", not bad, bad)
    bad = []
    for level in "QH":
        for v in (1, 2, 3, 6, 7, 9, 10, 11, 15, 20, 26, 27, 33, 39, 40):
            data = os.urandom(capacity(v, level))
            q = qr.encode(data, level)
            try:
                d = decode(q["rows"])
                if d["data"] != data or d["version"] != v or d["level"] != level:
                    bad.append((level, v))
            except DecodeError as e:
                bad.append((level, v, str(e)))
    check("(a) a sample of versions at Q and H decodes back the same", not bad, bad)
    bad = []
    for v in (1, 2, 7, 10, 23, 40):
        for k in range(8):
            for level in ("M", "H") if v in (2, 23) else ("M",):
                data = os.urandom(capacity(v, level) // 2 + 1)
                q = qr.encode(data, level, mask=k, min_version=v)
                try:
                    d = decode(q["rows"])
                    if d["data"] != data or d["mask"] != k or q["mask"] != k or d["version"] != v:
                        bad.append((v, k, level))
                except DecodeError as e:
                    bad.append((v, k, level, str(e)))
    check("(a) all 8 forced masks at versions 1, 2, 7, 10, 23 and 40 decode back the same", not bad, bad)
    empty = qr.encode(b"", "M")
    check("(a) empty data: version 1, decodes to nothing", empty["version"] == 1 and decoded(empty["rows"]) == b"", empty["version"])
    s = "Pair çöğ → phone"
    check("(a) a str goes in as UTF-8", decoded(qr.encode(s, "Q")["rows"]) == s.encode("utf-8"))
    errs = []
    for args in ((os.urandom(capacity(40, "L") + 1), "L"), (os.urandom(capacity(40, "H") + 1), "H")):
        try:
            qr.encode(*args)
            errs.append("no error")
        except ValueError:
            pass
    for kw in ({"level": "X"}, {"mask": 8}):
        try:
            qr.encode(b"x", **kw)
            errs.append(kw)
        except ValueError:
            pass
    check("(a) one byte past version 40 (L and H), an unknown level and mask 8 are ValueError", not errs, errs)
    ok_fit = qr.encode(os.urandom(capacity(40, "L")), "L")["version"] == 40
    check("(a) exactly version 40's capacity at L still fits (2953 bytes)", ok_fit and capacity(40, "L") == 2953)

    # ---------------------------------------------------------------- (b) structure
    bad = []
    for v in (1, 2, 6, 7, 8, 13, 14, 21, 28, 32, 35, 40):
        q = qr.encode(os.urandom(capacity(v, "M")), "M")
        n, rows = q["size"], q["rows"]
        if n != 17 + 4 * v or len(rows) != n:
            bad.append((v, "size"))
            continue
        g = lambda r, c: rows[r][c] == "1"   # noqa: E731
        for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):
            for dr in range(7):
                for dc in range(7):
                    ring = max(abs(dr - 3), abs(dc - 3))
                    if g(r0 + dr, c0 + dc) != (ring != 2):
                        bad.append((v, "finder", r0, c0, dr, dc))
        seps = [(7, c) for c in range(8)] + [(r, 7) for r in range(8)] + [(7, n - 1 - c) for c in range(8)] \
            + [(r, n - 8) for r in range(8)] + [(n - 8, c) for c in range(8)] + [(n - 1 - r, 7) for r in range(8)]
        if any(g(r, c) for r, c in seps):
            bad.append((v, "separator"))
        for i in range(8, n - 8):
            if g(6, i) != (i % 2 == 0) or g(i, 6) != (i % 2 == 0):
                bad.append((v, "timing", i))
        if not g(n - 8, 8):
            bad.append((v, "dark module"))
        cs = ALIGN[v - 1]
        centres = [(r, c) for r in cs for c in cs if (r, c) not in ((6, 6), (6, cs[-1]), (cs[-1], 6))]
        if qr.alignment_positions(v) != cs:
            bad.append((v, "alignment positions", qr.alignment_positions(v)))
        for r, c in centres:
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    if g(r + dr, c + dc) != (max(abs(dr), abs(dc)) != 1):
                        bad.append((v, "alignment", r, c))
        if v >= 7:
            want = v << 12 | poly_mod(v << 12, 0x1F25, 12, 18)
            for i in range(18):
                b = bool(want >> i & 1)
                if g(i // 3, n - 11 + i % 3) != b or g(n - 11 + i % 3, i // 3) != b:
                    bad.append((v, "version bit", i))
    check("(b) finders, separators, timing, dark module, alignment patterns at the table's places, version info "
          "(BCH 18,6, v7 and up), at 12 versions", not bad, bad[:10])
    vbits = {7: 0x07C94, 8: 0x085BC, 10: 0x0A4D3, 20: 0x149A6, 32: 0x209D5, 40: 0x28C69}
    check("(b) version info words equal the standard's annex D values (7, 8, 10, 20, 32, 40)",
          all(qr._version_bits(v) == w for v, w in vbits.items()), {v: hex(qr._version_bits(v)) for v in vbits})
    fbits = {("M", 0): 0x5412, ("L", 0): 0x77C4, ("H", 7): 0x083B, ("Q", 3): 0x3A06}
    check("(b) format words equal the standard's annex C values (M0, L0, H7, Q3)",
          all(qr._format_bits(lv, k) == w for (lv, k), w in fbits.items()), {k: hex(qr._format_bits(*k)) for k in fbits})

    # ---------------------------------------------------------------- (d) python-qrcode: the same modules under the same mask
    try:
        import qrcode
        import qrcode.util as qu
    except Exception as e:
        print("skipped: python-qrcode is not installed here (%s)" % e.__class__.__name__)
        qrcode = None
    if qrcode:
        lv = {"L": qrcode.constants.ERROR_CORRECT_L, "M": qrcode.constants.ERROR_CORRECT_M,
              "Q": qrcode.constants.ERROR_CORRECT_Q, "H": qrcode.constants.ERROR_CORRECT_H}

        def theirs(data, v, level, k=None):
            """python-qrcode's modules in byte mode at version v; with k None, under the mask it picks itself."""
            o = qrcode.QRCode(version=v, error_correction=lv[level], mask_pattern=k, border=0)
            o.add_data(qu.QRData(data, mode=qu.MODE_8BIT_BYTE))
            if k is None:
                return theirs(data, v, level, o.best_mask_pattern())
            o.make(fit=False)
            return ["".join("1" if x else "0" for x in r) for r in o.modules], k
        bad, cases = [], 0
        for v in (1, 2, 3, 5, 7, 9, 10, 14, 20, 26, 27, 32, 36, 40):
            for level in "LMQH":
                for k in range(8):
                    if (v + k + COL.index(level)) % 3 and v not in (1, 7, 40):
                        continue
                    data = os.urandom(capacity(v, level))
                    q = qr.encode(data, level, mask=k)
                    rows, _ = theirs(data, v, level, k)
                    cases += 1
                    if rows != q["rows"] or q["version"] != v:
                        bad.append((v, level, k))
        check("(d) python-qrcode builds exactly the same modules under the same mask (%d version x level x mask cases)" % cases,
              not bad, bad)
        diff, same = [], 0
        for i, (v, level) in enumerate([(v, lv_) for v in (1, 2, 4, 7, 10, 16, 25, 40) for lv_ in "LMQH"]):
            data = os.urandom(capacity(v, level) - i % 5)
            q = qr.encode(data, level)
            rows, k = theirs(data, v, level)
            if k == q["mask"]:
                same += 1
                if rows != q["rows"]:
                    diff.append((v, level, "same mask, other modules"))
            else:
                diff.append((v, level, "mask", q["mask"], "theirs", k))
        moved = [d for d in diff if d[2] != "mask"]
        check("(d) with the mask chosen automatically: never other modules under the same mask", not moved, moved)
        # Why the automatic mask can differ (measured 2026-12-05, 32 of 32 cases explained): python-qrcode scores each
        # mask with the format bits, version bits and dark module left light (makeImpl(test=True)), and counts rule 3
        # only inside the symbol. qr.py scores the real symbol and counts the light beyond the edge (the quiet zone).
        # Both are valid symbols; only the penalty, never a module under a given mask, differs.
        print("info: automatic mask agrees with python-qrcode in %d of %d cases; differs in: %s" % (same, same + len(diff),
              [d for d in diff if d[2] == "mask"] or "none"))

    # ---------------------------------------------------------------- (e) OpenCV reads the rendered picture
    try:
        import cv2
        import numpy as np
    except Exception as e:
        print("skipped: OpenCV (cv2) or numpy is not installed here (%s)" % e.__class__.__name__)
        cv2 = None
    if cv2:
        def picture(rows, px):
            n = len(rows) + 8
            img = np.full((n * px, n * px), 255, dtype=np.uint8)
            for r, row in enumerate(rows):
                for c, ch in enumerate(row):
                    if ch == "1":
                        img[(r + 4) * px:(r + 5) * px, (c + 4) * px:(c + 5) * px] = 0
            return img
        bad = []
        for n, level, px in ((5, "M", 8), (60, "M", 6), (180, "Q", 6), (430, "M", 6), (430, "M", 8), (900, "L", 6)):
            data = payload_like(n, n)
            q = qr.encode(data, level)
            got, _, _ = cv2.QRCodeDetector().detectAndDecode(picture(q["rows"], px))
            if got != data.decode("ascii"):
                bad.append((n, level, px, q["version"], got[:30]))
        check("(e) OpenCV's QRCodeDetector reads back 5, 60, 180, 430 (twice) and 900 bytes from rendered pictures "
              "(quiet zone 4, 6 and 8 px modules)", not bad, bad)

    # ---------------------------------------------------------------- (c) known answers (pinned after (d) and (e) passed)
    known = {
        ("hello", "M", None): KNOWN[0],
        ("theline://pair/LINEPHONE1-abc", "M", None): KNOWN[1],
        ("", "L", 0): KNOWN[2],
        ("0123456789" * 7, "Q", 3): KNOWN[3],
        ("x" * 300, "L", 5): KNOWN[4],
        ("x" * 300, "H", None): KNOWN[5],
        (payload_like(430, 7).decode(), "M", None): KNOWN[6],
        (payload_like(2000, 3).decode(), "M", 6): KNOWN[7],
        ("çöğ", "Q", 7): KNOWN[8],
    }
    got = []
    for data, level, mask in known:
        q = qr.encode(data, level, mask=mask)
        got.append((q["version"], q["mask"], hashlib.sha256("\n".join(q["rows"]).encode()).hexdigest()))
    check("(c) %d known answers (version, mask, SHA-256 of the rows) are unchanged" % len(known),
          got == list(known.values()), [(i, g) for i, (g, w) in enumerate(zip(got, known.values())) if g != w])


# (version, mask, SHA-256 of the rows joined by newlines) for the cases in (c). Pinned on 2026-12-05 after (a), (d) and
# (e) passed on this machine (python-qrcode 8.2 equal module for module, OpenCV 4.13 reading them back).
KNOWN = [
    (1, 7, "683921f56b2988dd454e5f08cc85d949682bd846d510fe13aa028a95d1427918"),
    (3, 5, "f4e8068e02cbf27b98877a6357d57029596626c7190463d6f77a8b0221f80963"),
    (1, 0, "4ce260f1891fd1b827103e74ba1bc3c445e9a9c336d6d5a0e03656ccb28da00e"),
    (6, 3, "c2f2831c5629a9a73946953e8e9f0ea6c4df202a3ab7531663e8af191dfd63d3"),
    (11, 5, "58c406cc390a51a7bb3249c31340f0737f79ecade99707e2ff6aa0cc163f5c29"),
    (18, 3, "35221a7ade91b7313273d9b40a5426f60ceb5de2eed8a4e45d4891de1a9d04b5"),
    (16, 4, "241689d4b9095525160f5fcd476551889962292a7c0dfa114e38112232b8d5b3"),
    (38, 6, "1b3ebe530e137ea2dd4600c6764883a2c2b26dfda28e4f8c6ec0750b4df7011c"),
    (1, 7, "210630170e77310146fc0ef28ebd60f533abf085095240b4619e697928192c32"),
]

if __name__ == "__main__":
    run()
    print("\n%d of %d passed" % (len(passed), len(passed) + len(failed)))
    sys.exit(1 if failed else 0)
