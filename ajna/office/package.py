"""Opening the zip-of-XML formats safely, and reading their XML.

Both Office Open XML and OpenDocument are zip archives. A zip can claim a
small size and inflate to gigabytes, and XML can declare entities that
expand without bound, so every member is read through a cap and any XML
carrying a DOCTYPE is refused: none of these formats ever needs one.
"""

import os
import posixpath
import xml.etree.ElementTree as ET
import zipfile

from . import OfficeError

MAX_MEMBER = 64 * 1024 * 1024        # one part, inflated
MAX_TOTAL = 256 * 1024 * 1024        # everything read from one archive


def local(tag):
    """'{namespace}name' -> 'name'. These formats are read by local name:
    the namespaces vary between Strict and Transitional OOXML and between
    producers, and nothing here depends on telling them apart."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def attr(element, name, default=None):
    """An attribute by local name, whatever namespace it carries."""
    if element is None:
        return default
    value = element.get(name)
    if value is not None:
        return value
    for key, value in element.attrib.items():
        if local(key) == name:
            return value
    return default


def rel_id(element):
    """The r:id of an element. Not `attr(element, "id")`: <p:sldId> has both
    a plain numeric `id` and the namespaced relationship id, and the plain
    one would win."""
    for key, value in element.attrib.items():
        if key.endswith("}id"):
            return value
    return element.get("id")


def children(element, name):
    return [c for c in element if local(c.tag) == name]


def child(element, name):
    for c in element:
        if local(c.tag) == name:
            return c
    return None


def descendants(element, name):
    return [e for e in element.iter() if local(e.tag) == name]


class Archive:
    """A zip archive whose members are read through a size budget."""

    def __init__(self, path):
        self.path = path
        try:
            self.zip = zipfile.ZipFile(path)
        except zipfile.BadZipFile:
            raise OfficeError(
                "%s is not a valid document: it should be a zip archive and "
                "is not (renamed from another format, or damaged)" % path)
        except OSError as exc:
            raise OfficeError("cannot open %s: %s" % (path, exc))
        self.names = set(self.zip.namelist())
        self._lower = {n.lower(): n for n in self.names}
        self.spent = 0

    def close(self):
        self.zip.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def has(self, name):
        return name in self.names or name.lower() in self._lower

    def bytes(self, name):
        real = name if name in self.names else self._lower.get(name.lower())
        if real is None:
            raise OfficeError("%s has no part %s" % (self.path, name))
        info = self.zip.getinfo(real)
        if info.file_size > MAX_MEMBER:
            raise OfficeError("%s: part %s is too large to open safely"
                              % (self.path, name))
        if self.spent + info.file_size > MAX_TOTAL:
            raise OfficeError("%s expands past %d MB; refusing to read more"
                              % (self.path, MAX_TOTAL // (1024 * 1024)))
        with self.zip.open(real) as fh:
            data = fh.read(MAX_MEMBER + 1)
        if len(data) > MAX_MEMBER:
            raise OfficeError("%s: part %s is too large to open safely"
                              % (self.path, name))
        self.spent += len(data)
        return data

    def stream(self, name):
        """The part as a file object, for parts too big to hold as one tree
        (a 20,000-row sheet parsed whole peaked at 112 MB)."""
        real = name if name in self.names else self._lower.get(name.lower())
        if real is None:
            raise OfficeError("%s has no part %s" % (self.path, name))
        info = self.zip.getinfo(real)
        if info.file_size > MAX_MEMBER or self.spent + info.file_size > MAX_TOTAL:
            raise OfficeError("%s: part %s is too large to open safely"
                              % (self.path, name))
        self.spent += info.file_size
        # A zip member never yields more than its declared size.
        return self.zip.open(real)

    def xml(self, name):
        return parse_xml(self.bytes(name), "%s:%s" % (self.path, name))

    def maybe_xml(self, name):
        return self.xml(name) if self.has(name) else None

    def rels(self, part):
        """The relationships of `part`: {id: (type, absolute target)}."""
        folder, base = posixpath.split(part)
        rels_name = posixpath.join(folder, "_rels", base + ".rels")
        tree = self.maybe_xml(rels_name)
        found = {}
        if tree is None:
            return found
        for rel in tree:
            if local(rel.tag) != "Relationship":
                continue
            if rel.get("TargetMode") == "External":
                continue
            target = rel.get("Target", "")
            if target.startswith("/"):
                resolved = target.lstrip("/")
            else:
                resolved = posixpath.normpath(posixpath.join(folder, target))
            found[rel.get("Id")] = (rel.get("Type", "").rsplit("/", 1)[-1],
                                    resolved)
        return found


def refuse_doctype(data, where="document"):
    head = data[:4096].lstrip()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in data[:65536]:
        raise OfficeError("%s declares a DOCTYPE, which no office format "
                          "uses; refusing to parse it" % where)


def parse_xml(data, where="document"):
    refuse_doctype(data, where)
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise OfficeError("%s is damaged: %s" % (where, exc))


def escape(text):
    """Text for an XML element body or attribute, minus characters XML 1.0
    cannot hold at all (they would make Word refuse the whole file)."""
    text = "".join(ch for ch in str(text)
                   if ch in "\t\n\r" or ord(ch) >= 0x20)
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def write_zip(path, parts):
    """Write an archive from {name: str|bytes}, [Content_Types].xml first,
    which is where Office looks for it."""
    tmp = path + ".tmp"
    order = sorted(parts, key=lambda n: (n != "[Content_Types].xml",
                                         n != "mimetype", n))
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in order:
            data = parts[name]
            if isinstance(data, str):
                data = data.encode("utf-8")
            # OpenDocument requires `mimetype` first and stored, not deflated.
            method = zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED
            zf.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), data,
                        compress_type=method)
    os.replace(tmp, path)
