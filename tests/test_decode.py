"""Making sense of the bytes a proxy shows you.

Echo Mirage, Burp's raw tab and Wireshark all hand over bytes, and half the
time those bytes are a wrapper rather than the message: base64 around gzip
around JSON is ordinary, and each layer alone looks like noise. The usual
conclusion is "it's encrypted", when it was three decompress calls away.

Two things decide whether a tool like this is worth having, and both are
pinned here. It has to peel the whole way down rather than one step. And it
must never *claim* -- a format is named only when its own header says so,
because a confident wrong name sends somebody down a road that does not
exist, which is worse than a hexdump and an honest "not decoded".
"""

import base64
import bz2
import gzip
import json
import os
import sys
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import decode                            # noqa: E402


def as_hex(raw):
    return " ".join("%02x" % b for b in raw)


class PeelingTest(unittest.TestCase):
    """All the way down, not one step."""

    def test_base64_around_gzip_around_json(self):
        body = json.dumps({"user": "kiran", "role": "admin"}).encode()
        blob = base64.b64encode(gzip.compress(body)).decode()
        said = "\n".join(decode.explain(blob))
        self.assertIn("gzip", said)
        self.assertIn('"role": "admin"', said)

    def test_zlib_and_bzip2_are_opened_too(self):
        for pack, name in ((zlib.compress, "zlib"), (bz2.compress, "bzip2")):
            said = "\n".join(decode.explain(as_hex(pack(b'{"ok":true}'))))
            self.assertIn(name, said)
            self.assertIn("true", said)

    def test_a_jwt_gives_up_its_payload(self):
        """The middle part is what anybody looking at a login wants."""
        head = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=")
        body = base64.urlsafe_b64encode(
            b'{"sub":"kiran","role":"SuperAdmin"}').rstrip(b"=")
        token = b".".join([head, body, b"sig"]).decode()
        said = "\n".join(decode.explain(token))
        self.assertIn("SuperAdmin", said)

    def test_url_encoding_comes_off(self):
        said = "\n".join(decode.explain("user%3Dkiran%26role%3Dadmin"))
        self.assertIn("user=kiran&role=admin", said)

    def test_utf16_stops_looking_like_noise(self):
        """A null between every letter, which a hexdump makes unreadable."""
        said = "\n".join(decode.explain(as_hex("login ok".encode("utf-16-le"))))
        self.assertIn("utf-16", said)
        self.assertIn("login ok", said)

    def test_it_stops_rather_than_spinning(self):
        layers, _inner = decode.peel(b"plain text here, nothing wrapped")
        self.assertEqual(layers, [])


class HexInputTest(unittest.TestCase):
    """The shapes a hex dump actually arrives in."""

    def test_plain_pairs(self):
        raw, how = decode.from_text("48 54 54 50")
        self.assertEqual(raw, b"HTTP")
        self.assertEqual(how, "hex")

    def test_an_offset_column_is_dropped(self):
        raw, _how = decode.from_text("0000  48 54 54 50")
        self.assertEqual(raw, b"HTTP")

    def test_the_ascii_gutter_does_not_double_the_data(self):
        """Its letters are valid hex characters, so a naive strip reads the
        gutter as more bytes and silently returns twice the message."""
        raw, _how = decode.from_text(
            "0000  48 54 54 50 2f 31 2e 31   HTTP/1.1")
        self.assertEqual(raw, b"HTTP/1.1")

    def test_several_lines_join_up(self):
        raw, _how = decode.from_text("48 54\n54 50")
        self.assertEqual(raw, b"HTTP")

    def test_plain_text_is_left_as_text(self):
        _raw, how = decode.from_text("hello there")
        self.assertEqual(how, "text")


class ProtobufTest(unittest.TestCase):
    """The format most often dismissed as encrypted because it is not text."""

    def test_fields_are_readable_without_a_schema(self):
        blob = bytes([0x08, 0x96, 0x01, 0x12, 0x05]) + b"kiran"
        fields = decode.protobuf_fields(blob)
        self.assertEqual(fields[0], (1, "varint", 150))
        self.assertEqual(fields[1], (2, "bytes", "kiran"))

    def test_it_refuses_bytes_that_are_not_protobuf(self):
        self.assertIsNone(decode.protobuf_fields(b"\xff\xff\xff\xff"))

    def test_a_truncated_message_is_refused_not_half_read(self):
        self.assertIsNone(decode.protobuf_fields(bytes([0x12, 0x40]) + b"ab"))


class HonestyTest(unittest.TestCase):
    """What it says when it does not know.

    This matters more than the decoding. A confident wrong name sends
    somebody looking for a format that was never there; a hexdump and "not
    decoded" costs them nothing.
    """

    def test_random_bytes_are_not_given_a_name(self):
        said = "\n".join(decode.explain(as_hex(bytes(range(200, 240)))))
        self.assertIn("not decoded", said)
        self.assertIn("may be encrypted", said)

    def test_the_bytes_are_still_shown(self):
        said = "\n".join(decode.explain(as_hex(bytes(range(200, 216)))))
        self.assertIn("c8 c9 ca", said)

    def test_a_known_header_is_named_even_when_it_cannot_be_opened(self):
        """Truncated gzip: the header says gzip, the data will not open."""
        said = "\n".join(decode.explain(as_hex(b"\x1f\x8b\x08\x00broken")))
        self.assertIn("gzip", said)

    def test_a_tls_record_is_recognised(self):
        """Seeing this means the capture is below TLS and needs the keys."""
        self.assertEqual(decode.looks_like(b"\x16\x03\x01\x02\x00\x01"),
                         "tls-record")

    def test_java_serialisation_is_recognised(self):
        self.assertEqual(decode.looks_like(b"\xac\xed\x00\x05sr\x00"),
                         "java-serialized")

    def test_an_empty_blob_says_so(self):
        self.assertEqual(decode.looks_like(b""), "empty")


class NotBase64Test(unittest.TestCase):
    """Every letter of English is a valid base64 character.

    So "hellothere" decodes happily into nonsense, and the first version of
    this reported plain prose as base64 -- the confident wrong answer the
    rest of the file exists to avoid. Real base64 gives itself away: a
    length that is a multiple of four, padding, or a mix of case and digits
    that prose does not have.
    """

    def test_words_are_not_base64(self):
        for words in ("hello there", "please decode this", "loginfailed"):
            _raw, how = decode.from_text(words)
            self.assertEqual(how, "text", words)

    def test_real_base64_still_is(self):
        blob = base64.b64encode(b'{"user":"kiran","role":"admin"}').decode()
        _raw, how = decode.from_text(blob)
        self.assertEqual(how, "base64")

    def test_padding_is_enough_on_its_own(self):
        self.assertTrue(decode.plausibly_base64("aGVsbG8gd29ybGQ="))

    def test_too_short_to_tell_is_refused(self):
        self.assertFalse(decode.plausibly_base64("abc"))


if __name__ == "__main__":
    unittest.main()
