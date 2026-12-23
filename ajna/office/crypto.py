"""RC4 and AES, for reading PDFs protected by the standard security handler.

Most "secured" PDFs are not secret at all: they open without a password and
only restrict printing or copying. Their content is still encrypted, with
RC4 or AES and a key derived from an empty password, so a reader that cannot
decrypt cannot read the most ordinary bank statement or e-book. The standard
library has hashlib but no ciphers, so both are here. Speed is not the point
-- a few megabytes of AES in pure Python is seconds, not minutes -- and
correctness is checked in the tests against the FIPS-197 vectors.
"""

import hashlib


def rc4(key, data):
    s = list(range(256))
    j = 0
    klen = len(key)
    for i in range(256):
        j = (j + s[i] + key[i % klen]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray(len(data))
    i = j = 0
    for n, byte in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out[n] = byte ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


# --- AES -----------------------------------------------------------------

def _tables():
    sbox = [0] * 256
    p = q = 1
    while True:
        # p *= 3 in GF(2^8); q /= 3, so q stays p's multiplicative inverse.
        p = (p ^ (p << 1) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q
        for shift in (1, 2, 3, 4):
            x ^= ((q << shift) | (q >> (8 - shift))) & 0xFF
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    inv = [0] * 256
    for i, v in enumerate(sbox):
        inv[v] = i

    def mul(a, b):
        r = 0
        while b:
            if b & 1:
                r ^= a
            a = ((a << 1) ^ (0x1B if a & 0x80 else 0)) & 0xFF
            b >>= 1
        return r

    muls = {k: [mul(i, k) for i in range(256)] for k in (2, 3, 9, 11, 13, 14)}
    return sbox, inv, muls


SBOX, INV_SBOX, _M = _tables()
_M2, _M3, _M9, _M11, _M13, _M14 = (_M[k] for k in (2, 3, 9, 11, 13, 14))


def _expand(key):
    nk = len(key) // 4
    if len(key) not in (16, 24, 32):
        raise ValueError("AES key must be 16, 24 or 32 bytes")
    rounds = nk + 6
    words = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (rounds + 1)):
        temp = list(words[i - 1])
        if i % nk == 0:
            temp = temp[1:] + temp[:1]
            temp = [SBOX[b] for b in temp]
            temp[0] ^= rcon
            rcon = ((rcon << 1) ^ (0x1B if rcon & 0x80 else 0)) & 0xFF
        elif nk > 6 and i % nk == 4:
            temp = [SBOX[b] for b in temp]
        words.append([a ^ b for a, b in zip(words[i - nk], temp)])
    return [sum(words[4 * r:4 * r + 4], []) for r in range(rounds + 1)]


def _ror(word, n):
    return ((word >> n) | (word << (32 - n))) & 0xFFFFFFFF


# T-tables: SubBytes, ShiftRows and MixColumns folded into four lookups per
# column. Byte-at-a-time AES made an AES-256 PDF take five seconds to open
# (its key derivation runs ~8000 block encryptions); words make it ~4x faster.
_TE0 = [(_M2[SBOX[x]] << 24) | (SBOX[x] << 16) | (SBOX[x] << 8) | _M3[SBOX[x]]
        for x in range(256)]
_TE1 = [_ror(w, 8) for w in _TE0]
_TE2 = [_ror(w, 16) for w in _TE0]
_TE3 = [_ror(w, 24) for w in _TE0]
_TD0 = [(_M14[INV_SBOX[x]] << 24) | (_M9[INV_SBOX[x]] << 16)
        | (_M13[INV_SBOX[x]] << 8) | _M11[INV_SBOX[x]] for x in range(256)]
_TD1 = [_ror(w, 8) for w in _TD0]
_TD2 = [_ror(w, 16) for w in _TD0]
_TD3 = [_ror(w, 24) for w in _TD0]


def _words(round_key):
    return [int.from_bytes(bytes(round_key[4 * c:4 * c + 4]), "big") for c in range(4)]


def _inv_mix_word(w):
    a0, a1, a2, a3 = (w >> 24) & 255, (w >> 16) & 255, (w >> 8) & 255, w & 255
    return ((_M14[a0] ^ _M11[a1] ^ _M13[a2] ^ _M9[a3]) << 24
            | (_M9[a0] ^ _M14[a1] ^ _M11[a2] ^ _M13[a3]) << 16
            | (_M13[a0] ^ _M9[a1] ^ _M14[a2] ^ _M11[a3]) << 8
            | (_M11[a0] ^ _M13[a1] ^ _M9[a2] ^ _M14[a3]))


class _Key:
    """Round keys as words, for encryption and (InvMixColumns-transformed,
    the "equivalent inverse cipher") for decryption."""

    def __init__(self, key):
        rounds = [_words(rk) for rk in _expand(key)]
        self.enc = rounds
        last = len(rounds) - 1
        self.dec = [rounds[last]] + [[_inv_mix_word(w) for w in rounds[r]]
                                     for r in range(last - 1, 0, -1)] + [rounds[0]]


def _enc_words(k, s0, s1, s2, s3):
    rk = k.enc
    s0 ^= rk[0][0]; s1 ^= rk[0][1]; s2 ^= rk[0][2]; s3 ^= rk[0][3]
    for r in range(1, len(rk) - 1):
        w = rk[r]
        t0 = _TE0[s0 >> 24] ^ _TE1[(s1 >> 16) & 255] ^ _TE2[(s2 >> 8) & 255] ^ _TE3[s3 & 255] ^ w[0]
        t1 = _TE0[s1 >> 24] ^ _TE1[(s2 >> 16) & 255] ^ _TE2[(s3 >> 8) & 255] ^ _TE3[s0 & 255] ^ w[1]
        t2 = _TE0[s2 >> 24] ^ _TE1[(s3 >> 16) & 255] ^ _TE2[(s0 >> 8) & 255] ^ _TE3[s1 & 255] ^ w[2]
        t3 = _TE0[s3 >> 24] ^ _TE1[(s0 >> 16) & 255] ^ _TE2[(s1 >> 8) & 255] ^ _TE3[s2 & 255] ^ w[3]
        s0, s1, s2, s3 = t0, t1, t2, t3
    w = rk[-1]
    S = SBOX
    return (((S[s0 >> 24] << 24) | (S[(s1 >> 16) & 255] << 16) | (S[(s2 >> 8) & 255] << 8) | S[s3 & 255]) ^ w[0],
            ((S[s1 >> 24] << 24) | (S[(s2 >> 16) & 255] << 16) | (S[(s3 >> 8) & 255] << 8) | S[s0 & 255]) ^ w[1],
            ((S[s2 >> 24] << 24) | (S[(s3 >> 16) & 255] << 16) | (S[(s0 >> 8) & 255] << 8) | S[s1 & 255]) ^ w[2],
            ((S[s3 >> 24] << 24) | (S[(s0 >> 16) & 255] << 16) | (S[(s1 >> 8) & 255] << 8) | S[s2 & 255]) ^ w[3])


def _dec_words(k, s0, s1, s2, s3):
    rk = k.dec
    s0 ^= rk[0][0]; s1 ^= rk[0][1]; s2 ^= rk[0][2]; s3 ^= rk[0][3]
    for r in range(1, len(rk) - 1):
        w = rk[r]
        t0 = _TD0[s0 >> 24] ^ _TD1[(s3 >> 16) & 255] ^ _TD2[(s2 >> 8) & 255] ^ _TD3[s1 & 255] ^ w[0]
        t1 = _TD0[s1 >> 24] ^ _TD1[(s0 >> 16) & 255] ^ _TD2[(s3 >> 8) & 255] ^ _TD3[s2 & 255] ^ w[1]
        t2 = _TD0[s2 >> 24] ^ _TD1[(s1 >> 16) & 255] ^ _TD2[(s0 >> 8) & 255] ^ _TD3[s3 & 255] ^ w[2]
        t3 = _TD0[s3 >> 24] ^ _TD1[(s2 >> 16) & 255] ^ _TD2[(s1 >> 8) & 255] ^ _TD3[s0 & 255] ^ w[3]
        s0, s1, s2, s3 = t0, t1, t2, t3
    w = rk[-1]
    S = INV_SBOX
    return (((S[s0 >> 24] << 24) | (S[(s3 >> 16) & 255] << 16) | (S[(s2 >> 8) & 255] << 8) | S[s1 & 255]) ^ w[0],
            ((S[s1 >> 24] << 24) | (S[(s0 >> 16) & 255] << 16) | (S[(s3 >> 8) & 255] << 8) | S[s2 & 255]) ^ w[1],
            ((S[s2 >> 24] << 24) | (S[(s1 >> 16) & 255] << 16) | (S[(s0 >> 8) & 255] << 8) | S[s3 & 255]) ^ w[2],
            ((S[s3 >> 24] << 24) | (S[(s2 >> 16) & 255] << 16) | (S[(s1 >> 8) & 255] << 8) | S[s0 & 255]) ^ w[3])


def _split(block):
    n = int.from_bytes(block, "big")
    return (n >> 96) & 0xFFFFFFFF, (n >> 64) & 0xFFFFFFFF, (n >> 32) & 0xFFFFFFFF, n & 0xFFFFFFFF


def _join(words):
    a, b, c, d = words
    return ((a << 96) | (b << 64) | (c << 32) | d).to_bytes(16, "big")


def aes_encrypt_block(key, block):
    return _join(_enc_words(_Key(key), *_split(block)))


def aes_decrypt_block(key, block):
    return _join(_dec_words(_Key(key), *_split(block)))


def aes_cbc_encrypt(key, iv, data):
    """No padding: `data` must be a multiple of 16 bytes."""
    k = _Key(key)
    prev = int.from_bytes(iv, "big")
    out = bytearray()
    mask = 0xFFFFFFFF
    for i in range(0, len(data), 16):
        x = int.from_bytes(data[i:i + 16], "big") ^ prev
        a, b, c, d = _enc_words(k, (x >> 96) & mask, (x >> 64) & mask, (x >> 32) & mask, x & mask)
        prev = (a << 96) | (b << 64) | (c << 32) | d
        out += prev.to_bytes(16, "big")
    return bytes(out)


def aes_cbc_decrypt(key, data, iv=None, unpad=True):
    """PDF convention: the IV is the first 16 bytes of the data unless given."""
    k = _Key(key)
    if iv is None:
        iv, data = data[:16], data[16:]
    usable = len(data) - len(data) % 16
    out = bytearray()
    prev = int.from_bytes(iv, "big")
    mask = 0xFFFFFFFF
    for i in range(0, usable, 16):
        x = int.from_bytes(data[i:i + 16], "big")
        a, b, c, d = _dec_words(k, (x >> 96) & mask, (x >> 64) & mask, (x >> 32) & mask, x & mask)
        out += ((((a << 96) | (b << 64) | (c << 32) | d) ^ prev).to_bytes(16, "big"))
        prev = x
    if unpad and out:
        pad = out[-1]
        if 1 <= pad <= 16 and out.endswith(bytes([pad]) * pad):
            del out[-pad:]
    return bytes(out)


# --- the PDF standard security handler ------------------------------------

PAD = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")


class Decryptor:
    """Decrypts strings and streams of one document, for the empty user
    password. Raises ValueError when the document needs a real password."""

    def __init__(self, encrypt, file_id, password=b""):
        self.v = int(encrypt.get("V", 0) or 0)
        self.r = int(encrypt.get("R", 0) or 0)
        filt = str(encrypt.get("Filter", "Standard"))
        if filt != "Standard":
            raise ValueError("uses the %s security handler (certificate or "
                             "DRM), which only its own software can open" % filt)
        self.string_method = self.stream_method = "RC4"
        self.encrypt_metadata = encrypt.get("EncryptMetadata", True) is not False
        length = int(encrypt.get("Length", 40) or 40)

        if self.v >= 4:
            filters = encrypt.get("CF") or {}
            self.stream_method = _method(filters, encrypt.get("StmF", "Identity"))
            self.string_method = _method(filters, encrypt.get("StrF", "Identity"))
            for name in (encrypt.get("StmF"), encrypt.get("StrF")):
                cf = filters.get(str(name)) if name else None
                if isinstance(cf, dict) and cf.get("Length"):
                    n = int(cf["Length"])
                    length = n * 8 if n <= 32 else n
            if self.v == 4:
                length = 128

        o = _bytes(encrypt.get("O"))
        u = _bytes(encrypt.get("U"))
        if self.r >= 5:
            self.key = self._key_r6(password, u, _bytes(encrypt.get("UE")))
        else:
            p = int(encrypt.get("P", 0)) & 0xFFFFFFFF
            n = 5 if self.r == 2 else max(5, length // 8)
            self.key = self._key_r4(password, o, p, file_id, n)
            if not self._user_ok(u, file_id):
                raise ValueError("needs a password to open")

    def _key_r4(self, password, o, p, file_id, n):
        h = hashlib.md5((password + PAD)[:32])
        h.update(o[:32])
        h.update(p.to_bytes(4, "little"))
        h.update(file_id)
        if self.r >= 4 and not self.encrypt_metadata:
            h.update(b"\xff\xff\xff\xff")
        key = h.digest()
        if self.r >= 3:
            for _ in range(50):
                key = hashlib.md5(key[:n]).digest()
        return key[:n]

    def _user_ok(self, u, file_id):
        if self.r == 2:
            return rc4(self.key, PAD) == u[:32]
        h = hashlib.md5(PAD + file_id).digest()
        out = rc4(self.key, h)
        for i in range(1, 20):
            out = rc4(bytes(b ^ i for b in self.key), out)
        return out[:16] == u[:16]

    def _key_r6(self, password, u, ue):
        password = password[:127]
        validation, key_salt = u[32:40], u[40:48]
        if self._hash(password, validation) != u[:32]:
            raise ValueError("needs a password to open")
        intermediate = self._hash(password, key_salt)
        return aes_cbc_decrypt(intermediate, ue[:32], iv=b"\x00" * 16, unpad=False)

    def _hash(self, password, salt):
        k = hashlib.sha256(password + salt).digest()
        if self.r == 5:
            return k
        i = 0
        while True:
            k1 = (password + k) * 64
            e = aes_cbc_encrypt(k[:16], k[16:32], k1)
            k = (hashlib.sha256, hashlib.sha384, hashlib.sha512)[sum(e[:16]) % 3](e).digest()
            i += 1
            if i >= 64 and e[-1] <= i - 32:
                return k[:32]

    def _object_key(self, num, gen, aes):
        if self.r >= 5:
            return self.key
        h = hashlib.md5(self.key + num.to_bytes(4, "little")[:3]
                        + gen.to_bytes(4, "little")[:2] + (b"sAlT" if aes else b""))
        return h.digest()[:min(len(self.key) + 5, 16)]

    def _run(self, method, num, gen, data):
        if method == "None":
            return data
        if method in ("AESV2", "AESV3"):
            if len(data) < 32:
                return b""
            return aes_cbc_decrypt(self._object_key(num, gen, True), data)
        return rc4(self._object_key(num, gen, False), data)

    def string(self, num, gen, data):
        return self._run(self.string_method, num, gen, data)

    def stream(self, num, gen, data):
        return self._run(self.stream_method, num, gen, data)


def _method(filters, name):
    name = str(name)
    if name == "Identity":
        return "None"
    cf = filters.get(name)
    cfm = str(cf.get("CFM", "None")) if isinstance(cf, dict) else "None"
    return {"V2": "RC4", "AESV2": "AESV2", "AESV3": "AESV3"}.get(cfm, "None")


def _bytes(value):
    if isinstance(value, bytes):
        return value
    if value is None:
        return b""
    return str(value).encode("latin-1", "replace")
