"""qr: a QR Code Model 2 encoder (ISO/IEC 18004), stdlib only (1.4.0). It draws the phone's pairing payload on the
computer's page, so nothing about it may leave this machine: no library to install, no web service.

Byte mode only, versions 1 to 40, levels L, M, Q, H. The smallest version that fits is used, and the mask with the
lowest penalty under the standard's four rules (a forced mask is for tests). Nothing here logs or keeps the data.

  encode(data, level="M", mask=None, min_version=1)
    -> {"version": v, "level": "M", "mask": k, "size": n, "rows": ["0110...", ...]}

rows carry no quiet zone (the drawer adds 4 light modules on every side); "1" is a dark module. ValueError when the
data does not fit version 40 at that level.
"""

LEVELS = {"L": 1, "M": 0, "Q": 3, "H": 2}   # the level's two format bits
_ORDER = "LMQH"

# Error correction codewords per block and number of blocks, by level then version (index 0 unused). ISO 18004 table 9.
_EC_PER_BLOCK = {
    "L": (0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30,
          30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    "M": (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28,
          28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28),
    "Q": (0, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28,
          30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    "H": (0, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30,
          30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
}
_BLOCKS = {
    "L": (0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17,
          18, 19, 19, 20, 21, 22, 24, 25),
    "M": (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29,
          31, 33, 35, 37, 38, 40, 43, 45, 47, 49),
    "Q": (0, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38,
          40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68),
    "H": (0, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45,
          48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81),
}

# GF(256) with the QR polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11d), generator 2.
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(n):
    """The generator polynomial (x - a^0)(x - a^1)...(x - a^(n-1)), highest power first, leading 1 dropped."""
    g = [1]
    for i in range(n):
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            ng[j] ^= c
            ng[j + 1] ^= _mul(c, _EXP[i])
        g = ng
    return g[1:]


def _rs_remainder(data, n):
    gen = _rs_generator(n)
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for j in range(n):
                rem[j] ^= _mul(gen[j], f)
    return rem


def size_of(version):
    return version * 4 + 17


def alignment_positions(version):
    if version == 1:
        return []
    n = version // 7 + 2
    step = 26 if version == 32 else (version * 4 + n * 2 + 1) // (n * 2 - 2) * 2
    last = size_of(version) - 7
    return [6] + sorted(last - i * step for i in range(n - 1))


def raw_codewords(version):
    """Codewords the symbol holds once every function pattern is placed (the remainder bits are what is left over)."""
    bits = (16 * version + 128) * version + 64
    if version >= 2:
        n = version // 7 + 2
        bits -= (25 * n - 10) * n - 55
        if version >= 7:
            bits -= 36
    return bits // 8


def data_codewords(version, level):
    return raw_codewords(version) - _EC_PER_BLOCK[level][version] * _BLOCKS[level][version]


def _count_bits(version):
    return 8 if version <= 9 else 16


def _fits(nbytes, version, level):
    return 4 + _count_bits(version) + 8 * nbytes <= data_codewords(version, level) * 8


def _codewords(data, version, level):
    """Mode, count, data, terminator, padding; then the blocks with their error correction, interleaved."""
    bits = []

    def put(val, n):
        bits.extend((val >> i) & 1 for i in range(n - 1, -1, -1))
    put(4, 4)   # byte mode, 0100
    put(len(data), _count_bits(version))
    for b in data:
        put(b, 8)
    cap = data_codewords(version, level) * 8
    put(0, min(4, cap - len(bits)))
    put(0, -len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < cap // 8:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    nblocks, ec = _BLOCKS[level][version], _EC_PER_BLOCK[level][version]
    raw = raw_codewords(version)
    short = nblocks - raw % nblocks             # the first `short` blocks hold one data codeword fewer
    short_len = raw // nblocks - ec             # data codewords in a short block
    blocks, k = [], 0
    for i in range(nblocks):
        n = short_len + (0 if i < short else 1)
        blocks.append((words[k:k + n], _rs_remainder(words[k:k + n], ec)))
        k += n
    out = []
    for i in range(short_len + 1):
        for d, _ in blocks:
            if i < len(d):
                out.append(d[i])
    for i in range(ec):
        for _, e in blocks:
            out.append(e[i])
    return out


def _format_bits(level, mask):
    data = LEVELS[level] << 3 | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return (data << 10 | rem) ^ 0x5412


def _version_bits(version):
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return version << 12 | rem


MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)


class _Symbol:
    def __init__(self, version):
        self.v = version
        self.n = n = size_of(version)
        self.m = [[0] * n for _ in range(n)]
        self.fn = [[False] * n for _ in range(n)]   # function modules: never data, never masked
        self._function_patterns()

    def set(self, r, c, dark):
        self.m[r][c] = 1 if dark else 0
        self.fn[r][c] = True

    def _function_patterns(self):
        n = self.n
        for i in range(n):   # timing patterns
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        for r0, c0 in ((3, 3), (3, n - 4), (n - 4, 3)):   # finders and their light separators
            for dr in range(-4, 5):
                for dc in range(-4, 5):
                    r, c = r0 + dr, c0 + dc
                    if 0 <= r < n and 0 <= c < n:
                        d = max(abs(dr), abs(dc))
                        self.set(r, c, d not in (2, 4))
        pos = alignment_positions(self.v)
        last = len(pos) - 1
        for i, r0 in enumerate(pos):
            for j, c0 in enumerate(pos):
                if (i, j) in ((0, 0), (0, last), (last, 0)):   # under a finder
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        self.set(r0 + dr, c0 + dc, max(abs(dr), abs(dc)) != 1)
        self.format(0)        # reserve the format areas (real bits go in after the mask is chosen)
        if self.v >= 7:
            bits = _version_bits(self.v)
            for i in range(18):
                dark = (bits >> i) & 1
                a, b = n - 11 + i % 3, i // 3
                self.set(b, a, dark)   # top right block
                self.set(a, b, dark)   # bottom left block

    def format(self, bits):
        n = self.n
        for i in range(6):
            self.set(i, 8, (bits >> i) & 1)
        self.set(7, 8, (bits >> 6) & 1)
        self.set(8, 8, (bits >> 7) & 1)
        self.set(8, 7, (bits >> 8) & 1)
        for i in range(9, 15):
            self.set(8, 14 - i, (bits >> i) & 1)
        for i in range(8):
            self.set(8, n - 1 - i, (bits >> i) & 1)
        for i in range(8, 15):
            self.set(n - 15 + i, 8, (bits >> i) & 1)
        self.set(n - 8, 8, 1)   # the dark module

    def place(self, words):
        """Data bits in the zigzag: column pairs from the right, up then down, skipping the timing column."""
        n, i, total = self.n, 0, len(words) * 8
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    c = right - j
                    upward = ((right + 1) & 2) == 0
                    r = n - 1 - vert if upward else vert
                    if not self.fn[r][c]:
                        if i < total:
                            self.m[r][c] = (words[i >> 3] >> (7 - (i & 7))) & 1
                        i += 1
            right -= 2

    def masked(self, k, level):
        f = MASKS[k]
        out = [row[:] for row in self.m]
        for r in range(self.n):
            for c in range(self.n):
                if not self.fn[r][c] and f(r, c):
                    out[r][c] ^= 1
        bits = _format_bits(level, k)
        save = self.m
        self.m = out
        self.format(bits)
        self.m = save
        return out


def penalty(m):
    """The standard's four rules. Rule 3 counts a 1:1:3:1:1 core with 4 light modules on either side, and the light
    beyond the symbol's edge counts (it is the quiet zone)."""
    n = len(m)
    score = 0
    lines = [list(row) for row in m] + [[m[r][c] for r in range(n)] for c in range(n)]
    for line in lines:
        run, prev = 0, -1
        for v in line:                                  # rule 1: runs of 5 or more
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
        padded = [0] * 4 + line + [0] * 4                # rule 3: finder-like patterns
        for i in range(4, n - 2):
            if padded[i:i + 7] == [1, 0, 1, 1, 1, 0, 1] and (padded[i - 4:i] == [0] * 4 or padded[i + 7:i + 11] == [0] * 4):
                score += 40
    for r in range(n - 1):                              # rule 2: 2x2 blocks of one colour
        a, b = m[r], m[r + 1]
        for c in range(n - 1):
            if a[c] == a[c + 1] == b[c] == b[c + 1]:
                score += 3
    dark = sum(map(sum, m))                             # rule 4: balance of dark and light
    score += 10 * (abs(dark * 20 - n * n * 10) // (n * n))
    return score


def encode(data, level="M", mask=None, min_version=1):
    if isinstance(data, str):
        data = data.encode("utf-8")
    data = bytes(data)
    level = str(level).upper()
    if level not in LEVELS:
        raise ValueError("level: L, M, Q or H")
    if mask is not None and mask not in range(8):
        raise ValueError("mask: 0 to 7")
    version = next((v for v in range(max(1, int(min_version)), 41) if _fits(len(data), v, level)), None)
    if version is None:
        raise ValueError("too long for a QR code at level %s: %d bytes" % (level, len(data)))
    sym = _Symbol(version)
    sym.place(_codewords(data, version, level))
    if mask is None:
        best = min(range(8), key=lambda k: (penalty(sym.masked(k, level)), k))
    else:
        best = mask
    m = sym.masked(best, level)
    return {"version": version, "level": level, "mask": best, "size": sym.n,
            "rows": ["".join("1" if v else "0" for v in row) for row in m]}
