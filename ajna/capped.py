"""Read at most N bytes without allocating N bytes.

`fh.read(cap)` on a regular file allocates `cap` bytes before it reads, then
shrinks the result to what was there. A 64 MB safety cap therefore cost 64 MB
of memory to read a 1 KB file -- measured: 67 MB peak. The PDF reader's
200 MB cap made a 300 KB PDF peak at 210 MB, and the code index paid 400 KB
per source file, thousands of times.

So: ask the file how big it is, and read exactly that (plus one byte, so a
file that grew past the cap is still caught). Streams that cannot say how
big they are, such as an HTTP response, are read in modest chunks instead.
"""

import io
import os

CHUNK = 256 * 1024


def read(fh, cap):
    """Up to `cap` + 1 bytes from `fh`: a result longer than `cap` means the
    source was over the limit."""
    remaining = None
    try:
        remaining = os.fstat(fh.fileno()).st_size - fh.tell()
    except (OSError, AttributeError, ValueError, io.UnsupportedOperation):
        remaining = None
    if remaining is not None and remaining >= 0:
        return fh.read(min(remaining, cap) + 1)
    parts = []
    got = 0
    while got <= cap:
        chunk = fh.read(min(CHUNK, cap + 1 - got))
        if not chunk:
            break
        parts.append(chunk)
        got += len(chunk)
    return b"".join(parts)


def read_path(path, cap):
    with open(path, "rb") as fh:
        return read(fh, cap)
