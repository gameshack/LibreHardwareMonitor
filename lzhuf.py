# SPDX-License-Identifier: MPL-2.0
"""Unpacks the LZ77 and Huffman format of older firmware: EFI 1.1 and Tiano compression, and -lh5- of LHA archives (stdlib only).

An EFI section starts with this header: packed size and unpacked size, 4 bytes each. All three formats are the same
but for the width of one field: 4 bits in EFI 1.1 and -lh5-, 5 bits in Tiano. EFI images don't say which one they use, so efi() tries both.
"""
import struct

NC, CBIT = 510, 9           # literals and match lengths
NT, TBIT = 19, 5            # code lengths of the code lengths
SHORTEST = 253              # a match of n bytes is symbol n + 253


class Broken(ValueError):
    pass


def table(lengths, only=None):
    """(bits to look at, [symbol << 5 | length]) for canonical Huffman codes; only: the one symbol that needs no bits."""
    if only is not None:
        return 0, [only << 5]
    most = max(lengths, default=0)
    if not most:
        raise Broken("empty code table")
    out = []
    for n in range(1, most + 1):
        for symbol, length in enumerate(lengths):
            if length == n:
                out += [symbol << 5 | n] * (1 << most - n)
    if len(out) != 1 << most:
        raise Broken("code table doesn't fill up")
    return most, out


def decode(data, size, pbit=4):
    """The unpacked bytes; pbit: 4 for EFI 1.1 and -lh5-, 5 for Tiano."""
    words = struct.unpack(f">{len(data) // 4 + 5}I", bytes(data) + bytes(20 - len(data) % 4))
    spare = 32 * len(words) - 8 * len(data)     # zero bits added after the data
    acc, have, at = 0, 0, 0             # the bits read ahead, their number, the next word

    def bits(n):
        nonlocal acc, have, at
        if have < n:
            if at >= len(words):
                raise Broken("end of data")
            acc, have, at = (acc & (1 << have) - 1) << 32 | words[at], have + 32, at + 1
        have -= n
        return acc >> have & (1 << n) - 1

    def lengths_of_lengths(count, width, special):
        n = bits(width)
        if n == 0:
            return table((), bits(width))
        if n > count:
            raise Broken("too many codes")
        out = []
        while len(out) < n:
            c = bits(3)
            if c == 7:
                while bits(1):
                    c += 1
                    if c > 16:
                        raise Broken("code too long")
            out.append(c)
            if len(out) == special:
                out += [0] * bits(2)
        return table(out)

    def symbol(t):
        nonlocal have
        most, codes = t
        if not most:
            return codes[0] >> 5
        v = codes[bits(most)]
        have += most - (v & 31)
        return v >> 5

    out = bytearray()
    while len(out) < size:
        left = bits(16) or 65536
        t = lengths_of_lengths(NT, TBIT, 3)
        n = bits(CBIT)
        if n == 0:
            chars = table((), bits(CBIT))
        else:
            lengths = []
            while len(lengths) < n:
                c = symbol(t)
                if c > 2:
                    lengths.append(c - 2)
                else:
                    lengths += [0] * (1 if c == 0 else bits(4) + 3 if c == 1 else bits(CBIT) + 20)
            if len(lengths) > NC:
                raise Broken("too many codes")
            chars = table(lengths)
        places = lengths_of_lengths((1 << pbit) - 1, pbit, None)
        cbits, ccodes = chars
        pbits, pcodes = places
        cmask, pmask = (1 << cbits) - 1, (1 << pbits) - 1
        while left:                     # the loop that takes the time, so nothing is called in it
            left -= 1
            if have < 48:
                if at < len(words):
                    acc, have, at = (acc & (1 << have) - 1) << 32 | words[at], have + 32, at + 1
                elif have <= 0:
                    raise Broken("end of data")
                if have < 48 and at < len(words):
                    acc, have, at = acc << 32 | words[at], have + 32, at + 1
            v = ccodes[(acc >> have - cbits if have >= cbits else acc << cbits - have) & cmask]
            have -= v & 31
            v >>= 5
            if v < 256:
                out.append(v)
            else:
                p = pcodes[(acc >> have - pbits if have >= pbits else acc << pbits - have) & pmask]
                have -= p & 31
                p >>= 5
                if p > 1:
                    have -= p - 1
                    if have < 0:
                        raise Broken("end of data")
                    p = (1 << p - 1) + (acc >> have & (1 << p - 1) - 1)
                n, p = v - SHORTEST, p + 1
                if p > len(out):
                    raise Broken("match before the start")
                if n <= p:
                    out += out[len(out) - p:len(out) - p + n] if n < p else out[-p:]
                else:
                    piece = bytes(out[-p:])
                    out += (piece * (n // p + 1))[:n]
            if len(out) >= size:
                break
        if have + 32 * (len(words) - at) < spare:
            raise Broken("end of data")
    return bytes(out[:size])


def efi(body, good=lambda b: True):
    """What an EFI compressed section holds (body: from its size header on), with the first format that unpacks and that good() likes."""
    if len(body) < 8:
        raise Broken("no header")
    packed, size = struct.unpack_from("<II", body)
    if packed > len(body) - 8 or not size or size > 1 << 28:
        raise Broken("sizes don't fit")
    why = None
    for pbit in (4, 5):
        try:
            out = decode(body[8:8 + packed], size, pbit)
        except (Broken, IndexError) as e:
            why = why or e
            continue
        if good(out):
            return out
        why = why or Broken("unpacks, but isn't what was expected")
    raise Broken(str(why))

