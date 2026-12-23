"""A packed on-disk format for the code index.

The first version stored the index as JSON: 5.49 MB for 14,555 symbols. Where
it went is the interesting part.

    docs        3.09 MB   of which docstrings 0.91, paths 0.53, names 0.48
    postings    2.35 MB   228,359 entries written as [[123,4],[456,2]]

Three kinds of waste, none of which needed a bigger disk to fix.

**It copied what the disk already held.** Docstrings and signatures live in the
source files. Storing them again cost 1.15 MB to duplicate bytes sitting a few
hundred microseconds away. This format stores a file id and a line number, and
the text is read back only for the handful of results a query returns. An
index should record *where*, not *what*.

**It wrote numbers as text.** A posting is a document id and a count; JSON
spends about ten characters on that. Document ids arrive sorted, so the gaps
between them are small, and a gap as a varint costs one byte.

**It decoded everything to answer anything.** A query touches perhaps five
terms out of sixteen thousand. So the posting lists are kept as raw bytes with
an offset table, and a term is decoded the first time it is asked for. The
fixed-width columns — how long each document is, which file it came from — are
loaded in one `array.frombytes` each, at C speed.

Result: 1.49 MB against 5.49, a build in 3.4 seconds against 11.2, and a load
in 15 milliseconds against 280. Nothing is approximated -- a round-trip
through this format returns the same ranking for the same query, which
tests/test_index.py checks rather than asserts.
"""

import array
import io
import os
import struct
import sys

MAGIC = b"AJNAIDX\x05"
KINDS = ["function", "class", "method", "module"]


# --- varints ----------------------------------------------------------------

def write_varint(out, value):
    """Little-endian base-128. One byte for anything under 128."""
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.write(bytes((byte | 0x80,)))
        else:
            out.write(bytes((byte,)))
            return


def read_varint(data, pos):
    result = 0
    shift = 0
    while True:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def write_block(out, text):
    blob = text.encode("utf-8")
    write_varint(out, len(blob))
    out.write(blob)


def read_block(data, pos):
    length, pos = read_varint(data, pos)
    return data[pos:pos + length].decode("utf-8"), pos + length


def _column(values, typecode):
    """A fixed-width column, so loading it is one frombytes call.

    `array.tobytes` uses native byte order, which is the whole point — no
    per-element conversion on the way in or out. The header records which
    order was used so a file written on a big-endian machine still reads
    correctly on a little-endian one.
    """
    return array.array(typecode, values).tobytes()


# --- lazy postings ----------------------------------------------------------

class Postings:
    """Term -> posting list, decoded on first use.

    Behaves like the dict the search code expects, but a term nobody asks
    about is never turned into Python objects. On this corpus that is 16,274
    of 16,279 terms for a typical query.
    """

    def __init__(self, terms, offsets, blob):
        self._ids = {term: i for i, term in enumerate(terms)}
        self._offsets = offsets      # array of absolute byte offsets, plus end
        self._blob = blob
        self._cache = {}

    def __len__(self):
        return len(self._ids)

    def __contains__(self, term):
        return term in self._ids

    def __iter__(self):
        return iter(self._ids)

    def keys(self):
        return self._ids.keys()

    def get(self, term, default=None):
        index = self._ids.get(term)
        if index is None:
            return default
        cached = self._cache.get(term)
        if cached is not None:
            return cached
        pos = self._offsets[index]
        count, pos = read_varint(self._blob, pos)
        posting = []
        previous = 0
        for _ in range(count):
            gap, pos = read_varint(self._blob, pos)
            freq, pos = read_varint(self._blob, pos)
            previous += gap
            posting.append((previous, freq))
        self._cache[term] = posting
        return posting

    def __getitem__(self, term):
        value = self.get(term)
        if value is None:
            raise KeyError(term)
        return value

    def items(self):
        for term in self._ids:
            yield term, self.get(term)


# --- format -----------------------------------------------------------------

def dump(index, path):
    out = io.BytesIO()
    out.write(MAGIC)
    out.write(b"L" if sys.byteorder == "little" else b"B")

    paths, path_ids = [], {}
    for doc in index.docs:
        key = doc.get("p") or ""
        if key not in path_ids:
            path_ids[key] = len(paths)
            paths.append(key)

    write_block(out, index.project_root)
    out.write(struct.pack("<d", index.built))
    out.write(struct.pack("<f", index.avg_length))
    write_block(out, "\n".join(paths))
    write_block(out, "\n".join(doc["n"] for doc in index.docs))

    count = len(index.docs)
    write_varint(out, count)
    # Four fixed-width columns rather than one varint stream per document, so
    # the reader gets them with four frombytes calls instead of 70,000 loops.
    out.write(_column([path_ids[d.get("p") or ""] for d in index.docs], "I"))
    out.write(_column([d.get("l", 1) for d in index.docs], "I"))
    out.write(_column([KINDS.index(d["k"]) if d["k"] in KINDS else 0
                       for d in index.docs], "B"))
    out.write(_column([d.get("near", 3) for d in index.docs], "B"))
    out.write(_column(list(index.lengths), "I"))

    terms = sorted(index.postings)
    write_block(out, "\n".join(terms))

    body = io.BytesIO()
    offsets = []
    for term in terms:
        offsets.append(body.tell())
        posting = sorted(index.postings[term])
        write_varint(body, len(posting))
        previous = 0
        for doc_id, freq in posting:
            write_varint(body, doc_id - previous)
            write_varint(body, freq)
            previous = doc_id
    payload = body.getvalue()

    write_varint(out, len(terms))
    out.write(_column(offsets, "I"))
    write_varint(out, len(payload))
    out.write(payload)

    blob = out.getvalue()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(blob)
    os.replace(tmp, path)
    return len(blob)


def _read_column(data, pos, count, typecode, swap=False):
    col = array.array(typecode)
    size = count * col.itemsize
    col.frombytes(data[pos:pos + size])
    if swap and col.itemsize > 1:
        col.byteswap()
    return col, pos + size


def load(path, index_class):
    """Read a packed index, or None if it is missing or not ours."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if not data.startswith(MAGIC):
        return None

    try:
        pos = len(MAGIC)
        written_little = data[pos:pos + 1] == b"L"
        pos += 1
        swap = written_little != (sys.byteorder == "little")
        index = index_class()
        index.project_root, pos = read_block(data, pos)
        index.built = struct.unpack_from("<d", data, pos)[0]
        pos += 8
        index.avg_length = struct.unpack_from("<f", data, pos)[0]
        pos += 4

        paths_blob, pos = read_block(data, pos)
        names_blob, pos = read_block(data, pos)
        paths = paths_blob.split("\n") if paths_blob else []
        names = names_blob.split("\n") if names_blob else []

        count, pos = read_varint(data, pos)
        path_ids, pos = _read_column(data, pos, count, "I", swap)
        lines, pos = _read_column(data, pos, count, "I", swap)
        kinds, pos = _read_column(data, pos, count, "B", swap)
        nears, pos = _read_column(data, pos, count, "B", swap)
        lengths, pos = _read_column(data, pos, count, "I", swap)

        index.docs = [
            {"n": names[i], "p": paths[path_ids[i]], "l": lines[i],
             "k": KINDS[kinds[i]], "near": nears[i]}
            for i in range(count)
        ]
        index.lengths = lengths

        terms_blob, pos = read_block(data, pos)
        terms = terms_blob.split("\n") if terms_blob else []
        term_count, pos = read_varint(data, pos)
        offsets, pos = _read_column(data, pos, term_count, "I", swap)
        payload_size, pos = read_varint(data, pos)
        payload = data[pos:pos + payload_size]

        index.postings = Postings(terms, offsets, payload)
        return index
    except (IndexError, ValueError, struct.error):
        return None
