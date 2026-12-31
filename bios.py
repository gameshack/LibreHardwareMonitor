# SPDX-License-Identifier: MPL-2.0
"""Takes a BIOS file apart: firmware volumes, modules, texts. Nothing in it is executed, everything happens in memory."""
import collections
import io
import lzma
import re
import struct
import uuid
import zipfile
import zlib

import lzhuf

LZMA = {uuid.UUID("ee4e5898-3914-4259-9d6e-dc7bd79403cf"), uuid.UUID("bd9921ea-ed91-404a-8b2f-b4d724747c8c")}
SMBIOS = uuid.UUID("daf4bf89-ce71-4917-b522-c89d32fbc59f")          # AMI's static SMBIOS table
Module = collections.namedtuple("Module", "guid name body")
# one line of the hardware monitor page. input: where LibreHardwareMonitor has it (None: it doesn't read it), factor: for voltages
Sensor = collections.namedtuple("Sensor", "kind name input factor note", defaults=(None, ""))
KINDS = ("voltage", "temperature", "fan", "control")


def u24(b, at):
    return int.from_bytes(b[at:at + 3], "little")


def _like_sections(data):
    size = u24(data, 0)
    return len(data) >= 4 and 4 <= size <= len(data) and data[3] in (1, 2, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1B, 0x1C)


def _sections(data, at, end, guid, name, out):
    """Collects the modules in data[at:end]; packed sections are unpacked on the way."""
    bodies = []
    while at + 4 <= end:
        size, kind, head = u24(data, at), data[at + 3], 4
        if size == 0xFFFFFF:
            size, head = struct.unpack_from("<I", data, at + 4)[0], 8
        if size < head or at + size > end:
            break
        body = data[at + head:at + size]
        if kind == 0x15:                                            # the module's name
            name = body.decode("utf-16-le", "ignore").rstrip("\0")
        elif kind in (0x10, 0x12) or kind == 0x18 and guid == SMBIOS:
            bodies.append(body)
        elif kind == 0x17:
            _volumes(body, out)
        elif kind == 0x01 and len(body) > 5:                        # unpacked size, method, data
            inner = body[5:]
            if body[4] == 2:
                inner = lzma.decompress(inner, format=lzma.FORMAT_ALONE)
            elif body[4] == 1:                                      # older images, up to about 2018
                inner = lzhuf.efi(inner, _like_sections)
            _sections(inner, 0, len(inner), guid, name, out)
        elif kind == 0x02:                                          # packed or signed, told apart by a GUID
            inner = body[struct.unpack_from("<H", body, 16)[0] - head:]
            if uuid.UUID(bytes_le=body[:16]) in LZMA:
                inner = lzma.decompress(inner, format=lzma.FORMAT_ALONE)
            _sections(inner, 0, len(inner), guid, name, out)
        at += size + 3 & ~3 if at % 4 == 0 else size
        at = at + 3 & ~3
    out += [Module(guid, name or "", b) for b in bodies]


def _volumes(data, out):
    at = 0
    while (sig := data.find(b"_FVH", at)) >= 0:
        base, at = sig - 0x28, sig + 4
        if base < 0:
            continue
        size, head, ext = struct.unpack_from("<Q", data, base + 0x20)[0], *struct.unpack_from("<H2xH", data, base + 0x30)
        if not 0x48 <= head <= size or base + size > len(data):
            continue
        pos, end = base + head, base + size
        if ext:
            pos = max(pos, base + ext + struct.unpack_from("<I", data, base + ext + 16)[0])
        pos = pos + 7 & ~7
        while pos + 24 <= end and data[pos:pos + 24] != b"\xff" * 24:
            guid, length, first = uuid.UUID(bytes_le=data[pos:pos + 16]), u24(data, pos + 20), 24
            if data[pos + 19] & 1:
                length, first = struct.unpack_from("<Q", data, pos + 24)[0], 32
            if length < first or pos + length > end:
                break
            if data[pos + 18] not in (0x01, 0xF0):                  # raw data, padding
                _sections(data, pos + first, pos + length, guid, None, out)
            pos = pos + length + 7 & ~7
        at = end


def image_of(blob):
    """The BIOS image in a zip as downloaded (its largest file), or blob itself."""
    while blob[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            blob = z.read(max(z.infolist(), key=lambda i: i.file_size))
    return blob


def modules(blob):
    image, out = image_of(blob), []
    _volumes(image, out)
    for hit in re.finditer(rb"\x78[\x01\x5e\x9c\xda]", image):         # AMD boards: the first volume that runs is packed with zlib
        if hit.start() % 16 == 0:
            try:
                volume = zlib.decompressobj().decompress(image[hit.start():hit.start() + 0x1000000], 0x2000000)
            except zlib.error:
                continue
            if b"_FVH" in volume:
                _volumes(volume, out)
    return list(dict.fromkeys(out))


def texts(setup):
    """{number: text} of the English texts in the module Setup (UEFI string package)."""
    best = {}
    for hit in re.finditer(rb"\x04\x34\x00\x00\x00\x34\x00\x00\x00", setup):
        at = hit.start() - 3
        end, pos = at + u24(setup, at), at + 0x34
        if setup[at + 0x2E:at + 0x30].lower() != b"en" or end > len(setup):
            continue
        out, number = {}, 1

        def wide(p):
            e = p
            while setup[e:e + 2] not in (b"\0\0", b""):
                e += 2
            return setup[p:e].decode("utf-16-le", "replace").strip(), e + 2
        while pos < end:
            block = setup[pos]
            if block == 0x14:
                out[number], pos = wide(pos + 1)
                number += 1
            elif block == 0x16:
                count, pos = struct.unpack_from("<H", setup, pos + 1)[0], pos + 3
                for _ in range(count):
                    out[number], pos = wide(pos)
                    number += 1
            elif block == 0x10:
                e = setup.index(b"\0", pos + 1)
                out[number], number, pos = setup[pos + 1:e].decode("latin-1").strip(), number + 1, e + 1
            elif block == 0x20:
                out[number], number, pos = out.get(struct.unpack_from("<H", setup, pos + 1)[0], ""), number + 1, pos + 3
            elif block == 0x21:
                number, pos = number + struct.unpack_from("<H", setup, pos + 1)[0], pos + 3
            elif block == 0x22:
                number, pos = number + setup[pos + 1], pos + 2
            elif block == 0x30:
                pos += setup[pos + 2]
            else:
                break
        if len(out) > len(best):
            best = out
    return best


def _statements(data, at, end):
    """[(kind, content, opens a block)] of the form language in data[at:end], or None if it isn't valid."""
    out, depth = [], 0
    while at < end:
        length = data[at + 1] & 0x7F if at + 1 < end else 0
        if length < 2 or at + length > end:
            return None
        opens = data[at + 1] >> 7
        out.append((data[at], data[at + 2:at + length], opens))
        depth += opens - (data[at] == 0x29)                         # 29 ends a block
        if depth < 0:
            return None
        at += length
    return out if not depth else None


def _always(statements):
    """Whether the condition at the start of statements is always true (True), never (False) or depends on something (None)."""
    stack = []
    for kind, _, _ in statements:
        if kind in (0x46, 0x47, 0x52, 0x53):                        # true, false, zero, one
            stack.append(kind in (0x46, 0x53))
        elif kind == 0x17 and stack:                                # not
            stack.append(not stack.pop())
        elif kind in (0x15, 0x16) and len(stack) > 1:               # and, or
            b, a = stack.pop(), stack.pop()
            stack.append(a and b if kind == 0x15 else a or b)
        elif kind in (0x12, 0x13, 0x14, 0x22, 0x5E) or 0x2A <= kind <= 0x59 or 0x60 <= kind <= 0x64:
            return None                                             # asks for a setting
        else:
            break
    return stack[0] if len(stack) == 1 else None


def lines(setup, words):
    """{number of the text on the right: (text on the left, shown)} of Setup's pages. A line that is always hidden has shown = False."""
    out = {}
    for hit in re.finditer(rb"(?=\x02\x0e[\x97\xa7\xb7\xc7])", setup):
        at = hit.start() - 3
        size = u24(setup, at) if at >= 0 else 0
        statements = _statements(setup, at + 4, at + size) if 30 <= size <= len(setup) - at else None
        blocks = []
        for n, (kind, content, opens) in enumerate(statements or ()):
            if kind == 0x03 and len(content) >= 6:                  # a line of text
                left, _, right = struct.unpack_from("<3H", content)
                if left in words and right in words and left != right:
                    hidden = blocks.count(True), blocks.count(None)
                    if right not in out or hidden < out[right][1]:
                        out[right] = (words[left].strip(), hidden)
            if opens:
                blocks.append(_always(statements[n + 1:]) if kind in (0x0A, 0x1E) else False)       # hide if, disable if
            if kind == 0x29 and blocks:
                blocks.pop()
    return {number: (text, not hidden[0]) for number, (text, hidden) in out.items()}
