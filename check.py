#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Compares LibreHardwareMonitor's sensor names for a Gigabyte board with the sensor table in the board's BIOS.

  python check.py FILE                        a BIOS from Gigabyte's website, any version: the zip as downloaded, or the file in it.
                                              The board's name is in the BIOS, nothing else is needed
  python check.py "Z790 AORUS XTREME"         downloads that board's BIOS from Gigabyte's server
  python check.py --random 3                  the same for three boards by chance
  --branch NAME                               a branch of github.com/gameshack/LibreHardwareMonitor instead of LibreHardwareMonitor's master
  --lhm DIR                                   a local checkout of LibreHardwareMonitor instead

Needs Python 3.9 or newer. The voltage factors are small functions in the BIOS; to work them out, install the disassembler
capstone (pip install capstone). Without it only the names are compared.
Nothing from the BIOS is executed or installed. The file is read in memory.

How it works: a BIOS image is a set of UEFI firmware volumes. The module GenericComponentSmmEntry has a table with one row per
sensor: the chip, the input on that chip, what it is (voltage, temperature, fan), the number of a text, and for voltages the
function that turns the raw value into millivolts. The texts are in the module Setup.
"""
import argparse
import collections
import concurrent.futures
import csv
import hashlib
import io
import lzma
import os
import random
import re
import struct
import sys
import urllib.request
import uuid
import zipfile

try:
    import capstone
except ImportError:
    capstone = None

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = "https://raw.githubusercontent.com/{}/LibreHardwareMonitor/{}/"
DEPENDS = "(depends on the model)"
FOLDER = "LibreHardwareMonitorLib/Hardware/Motherboard/"
KINDS = {1: "voltage", 2: "temperature", 3: "fan"}


# ------------------------------------------------------------------ the BIOS image: volumes, files, sections
LZMA = {uuid.UUID("ee4e5898-3914-4259-9d6e-dc7bd79403cf"), uuid.UUID("bd9921ea-ed91-404a-8b2f-b4d724747c8c")}
SMBIOS = uuid.UUID("daf4bf89-ce71-4917-b522-c89d32fbc59f")        # AMI's static SMBIOS table


def u24(b, at):
    return int.from_bytes(b[at:at + 3], "little")


def sections(data, at, end, guid, name, out):
    """Collects (file GUID, name, body) of the modules in data[at:end]; packed sections are unpacked on the way."""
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
            volumes(body, out)
        elif kind == 0x01 and body[4:5] == b"\0":                   # "compressed" with method 0: not compressed
            sections(body, 5, len(body), guid, name, out)
        elif kind == 0x02:                                          # packed or signed, told apart by a GUID
            inner = body[struct.unpack_from("<H", body, 16)[0] - head:]
            if uuid.UUID(bytes_le=body[:16]) in LZMA:
                inner = lzma.decompress(inner, format=lzma.FORMAT_ALONE)
            sections(inner, 0, len(inner), guid, name, out)
        at += size + 3 & ~3 if at % 4 == 0 else size
        at = at + 3 & ~3
    out += [(guid, name, b) for b in bodies]


def volumes(data, out):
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
                sections(data, pos + first, pos + length, guid, None, out)
            pos = pos + length + 7 & ~7
        at = end


def image_of(blob):
    """The BIOS image in Gigabyte's zip (its largest file), or blob itself."""
    if blob[:2] != b"PK":
        return blob
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        return z.read(max(z.infolist(), key=lambda i: i.file_size))


def modules(image):
    out, seen = [], set()
    volumes(image, out)
    for guid, name, body in out:
        if (key := (guid, name, body)) not in seen:
            seen.add(key)
            yield key


def board_names(table):
    """The board names in AMI's SMBIOS table (structures of type 2, string 5 in LibreHardwareMonitor's words: Product)."""
    at, out = 16, []
    while at + 4 <= len(table):
        kind, length = table[at], table[at + 1]
        end = table.find(b"\0\0", at + length)
        if length < 4 or end < 0:
            break
        texts = table[at + length:end].split(b"\0")
        if kind == 2 and length > 5 and 0 < table[at + 5] <= len(texts):
            out.append(texts[table[at + 5] - 1].decode("latin-1").strip())
        at = end + 2
    return out


# ------------------------------------------------------------------ the sensor table
class Module:
    """A 64-bit PE image: reads by address."""

    def __init__(self, body):
        pe = struct.unpack_from("<I", body, 0x3C)[0]
        count, optional = struct.unpack_from("<H", body, pe + 6)[0], struct.unpack_from("<H", body, pe + 20)[0]
        self.parts = []
        for i in range(count):
            va, size, raw = struct.unpack_from("<III", body, pe + 24 + optional + 40 * i + 12)
            self.parts.append((va, body[raw:raw + size]))

    def read(self, fmt, at):
        for va, data in self.parts:
            if at is not None and va <= at and at + struct.calcsize(fmt) <= va + len(data):
                return struct.unpack_from(fmt, data, at - va)
        return None

    def pointer(self, at):
        v = self.read("<Q", at)
        return v[0] if v and self.read("<Q", v[0]) else None


def descriptor(m, at):
    """(functions, rows, number of the text) of a sensor, or None if there is none at this address."""
    p = m.read("<3Q", at) if at and not at & 7 else None
    text = m.read("<I", p[2]) if p else None
    if not text or not 0 < text[0] < 0x10000 or not m.read("<Q", p[0]) or not m.pointer(p[1]):
        return None
    return p[0], p[1], text[0]


def find_table(m):
    """The longest list of (sensor number, descriptor) pairs that ends with a number above all others."""
    best = (4, None)
    for va, data in m.parts:
        words = struct.unpack_from(f"<{len(data) // 8}Q", data)
        i = 0
        while i + 1 < len(words):
            j, top = i, 0
            while j + 1 < len(words) and words[j] < 0x400 and descriptor(m, words[j + 1]):
                top, j = max(top, words[j]), j + 2
            if (j - i) // 2 > best[0] and j < len(words) and top < words[j] & 0xFFFFFFFF < 0x400 and words[j] & 0xFFFFFFFF >= 0x80:
                best = ((j - i) // 2, va + 8 * i)
            i = j if j > i + 2 else i + 1
    return best


def millivolts(m, at, raw=100_000):
    """What the function at this address makes of a raw value: its few arithmetic instructions are followed on paper. rdx points
    to the value. None if it does anything else."""
    part = {n: n for n in ("rax", "rcx", "rdx", "r8", "r9", "r10", "r11")}
    part.update(eax="rax", ecx="rcx", edx="rdx", r8d="r8", r9d="r9", r10d="r10", r11d="r11")
    regs, pointers, value = dict.fromkeys(part.values(), 0), {"rdx"}, raw
    code = next((d[at - va:at - va + 96] for va, d in m.parts if va <= at < va + len(d)), b"")

    def get(x):
        if hit := re.fullmatch(r"dword ptr \[(\w+)\]", x):
            return value if part.get(hit[1]) in pointers else None
        if hit := re.fullmatch(r"\[(\w+)(?: \+ (\w+)(?:\*(\d))?)?\]", x):
            index = regs[part[hit[2]]] if hit[2] in part else int(hit[2] or "0", 0)
            return regs[part[hit[1]]] + index * int(hit[3] or 1)
        return None if part.get(x) in pointers else regs[part[x]] if x in part else int(x, 0) if re.fullmatch(r"-?(0x)?[0-9a-f]+", x) else None

    for _, _, op, args in capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64).disasm_lite(code, at):
        a = [x.strip() for x in args.split(",")] if args else []
        if op == "ret":
            return value
        if op in ("nop", "int3"):
            continue
        if op == "mov" and a[0] in part and part.get(a[1]) in pointers:
            pointers.add(part[a[0]])
            continue
        if op == "mov" and a[0].startswith("dword ptr") and part.get(a[0][11:-1]) in pointers:
            if (value := get(a[1])) is None:
                return None
            continue
        if op == "mul":
            if (x := get(a[0])) is None or "rax" in pointers:
                return None
            product = (regs["rax"] & 0xFFFFFFFF) * (x & 0xFFFFFFFF)
            regs["rax"], regs["rdx"] = product & 0xFFFFFFFF, product >> 32
            pointers -= {"rax", "rdx"}
            continue
        if a[0] not in part:
            return None
        old, new = get(a[0]), [get(x) for x in a[1:]]
        if op == "xor" and a[0] == a[1]:
            result = 0
        elif None in new or op not in ("mov", "lea", "imul", "add", "sub", "shr", "shl") or old is None and op not in ("mov", "lea") and len(a) < 3:
            return None
        else:
            result = {"mov": lambda: new[0], "lea": lambda: new[0], "imul": lambda: new[0] * (new[1] if len(new) > 1 else old), "add": lambda: old + new[0],
                      "sub": lambda: old - new[0], "shr": lambda: (old & 0xFFFFFFFF) >> new[0], "shl": lambda: old << new[0]}[op]()
        regs[part[a[0]]] = result & 0xFFFFFFFF
        pointers.discard(part[a[0]])
    return None


def texts(setup):
    """{number: text} of the English texts in the module Setup (UEFI string package)."""
    best = {}
    for hit in re.finditer(rb"\x04\x34\x00\x00\x00\x34\x00\x00\x00", setup):
        at = hit.start() - 3
        end, pos = at + u24(setup, at), at + 0x34
        if not setup[at + 0x2E:at + 0x30].lower() == b"en" or end > len(setup):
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


def bios_table(blob):
    """(board names, {(chip, kind, input): (name, factor)}); chip is 1 or 2, factor None if it can't be worked out."""
    found = collections.defaultdict(list)
    for guid, name, body in modules(image_of(blob)):
        found["smbios" if guid == SMBIOS else name].append(body)
    names = [n for t in found["smbios"] for n in board_names(t)]
    for body in found["GenericComponentSmmEntry"]:
        m = Module(body)
        count, at = find_table(m)
        if at is None:
            continue
        rows = []
        for i in range(count):
            number, where = m.read("<I4xQ", at + 16 * i)
            functions, lines, text = descriptor(m, where)
            for k in range(8):
                line = m.pointer(lines + 8 * k)
                v = m.read("<QI", line) if line else None
                if not v or v[0] & 0xFF == 0xFE:
                    break
                if kind := KINDS.get(v[1] >> 4 & 15):
                    convert = m.pointer(m.pointer(functions) + 8) if kind == "voltage" else None
                    rows.append((number, v[1] & 15, kind, v[0], text, millivolts(m, convert) if convert and capstone else None))
        words = max((texts(s) for s in found["Setup"]), key=lambda t: sum(r[4] in t for r in rows), default={})
        core = next(r for r in rows if r[0] == 0)                   # sensor 0 is the CPU core voltage: it is on the first chip
        out = {}
        for _, chip, kind, n, text, mv in sorted(rows, key=lambda r: r[0]):
            step = core[5] if chip == core[1] else 1_100_000        # the second chip counts in steps of 11 mV
            name = re.sub(" Temperature$" if kind == "temperature" else " Speed$" if kind == "fan" else "$^", "", words.get(text, f"text {text}"))
            out.setdefault((1 if chip == core[1] else 2, kind, n), (name, round(mv / step, 3) if mv and step else None))
        return names, out
    return names, {}


# ------------------------------------------------------------------ what LibreHardwareMonitor says
def lhm_boards(identification):
    """{board name in lower case: model}"""
    out, waiting = {}, []
    for line in identification.splitlines():
        if m := re.match(r'\s*case var _ when name\.Equals\("([^"]+)"', line):
            waiting.append(m[1])
        elif m := re.match(r"\s*return Model\.(\w+);", line):
            out.update({n.lower(): m[1] for n in waiting})
            waiting = []
    return out


def lhm_names(source):
    """{model: {(chip, kind, input): (name, factor, hidden)}} from the Gigabyte parts of GetIteConfigurationsB (first chip) and C (second)."""
    out, chip, ours, models, open_list, condition = {}, None, False, [], False, False
    for line in source.splitlines():
        line = line.split("//")[0]
        if m := re.search(r"static void (\w+)\(", line):
            chip = {"GetIteConfigurationsB": 1, "GetIteConfigurationsC": 2}.get(m[1])
        elif m := re.match(r"\s*case Manufacturer\.(\w+):", line):
            ours = m[1] == "Gigabyte"
        elif not chip or not ours:
            continue
        elif m := re.match(r"\s*case Model\.(\w+):", line):
            models = models + [m[1]] if open_list else [m[1]]
            open_list = True
        elif re.match(r"\s*(if|else)\b", line):
            open_list, condition = False, True
        elif condition and line.strip() == "}":
            condition = False
        elif m := re.match(r'\s*([vtf])\.Add\(new \w+\(model .*, (\d+)\)\);', line):
            for model in models:
                out.setdefault(model, {})[chip, {"v": "voltage", "t": "temperature", "f": "fan"}[m[1]], int(m[2])] = (DEPENDS, 1.0, False)
        elif m := re.match(r'\s*([vtf])\.Add\(new \w+\("([^"]+)", (\d+)(.*)\)\);', line):
            open_list = False
            kind = {"v": "voltage", "t": "temperature", "f": "fan"}[m[1]]
            numbers = [float(x.strip(" fF")) for x in m[4].split(",") if re.fullmatch(r"\s*[\d.]+[fF]?\s*", x)]
            for model in models:
                factor = 1 + numbers[0] / numbers[1] if len(numbers) > 1 else 1.0
                out.setdefault(model, {})[chip, kind, int(m[3])] = (DEPENDS if condition else m[2], factor, "true" in m[4])
        elif re.match(r"\s*(break;|default:)", line):
            models, open_list, condition = [], False, False
    return out


# ------------------------------------------------------------------ Gigabyte's words in LibreHardwareMonitor's
VOLTAGES = {
    "CPU VCORE": "Vcore", "INTERNAL CPU VCORE": "Vcore", "P-CORE/E-CORE VOLTAGE": "Vcore", "CPU VCORE0": "Vcore #1", "CPU VCORE1": "Vcore #2",
    "CPU VCORE SOC": "Vcore SoC", "VCORE SOC": "Vcore SoC", "CPU VCORE MISC": "Vcore Misc", "CPU VAXG": "iGPU VAXG", "CPU VCCSA": "CPU System Agent",
    "CPU VCCIN AUX": "CPU Input Auxiliary", "CPU VDDP": "VDDP", "DRAM VOLTAGE": "DIMM", "VDD2 CPU": "CPU VDD2", "CPU MESH VOLTAGE": "CPU Mesh", "CHIPSET CORE": "Chipset Core", "CHIPSET CORE 2.5V": "Chipset Core +2.5V",
    "PCH 1.8V": "PCH +1.8V", "PCH 0.82V": "PCH +0.82V", "CPU VDD18": "CPU VDD 1.8V", "CPU VDD18 S5": "CPU VDD 1.8V S5",
    "PM VCC18": "PM VCC 1.8V", "PM VDD1V": "PM VDD 1V", "PM_CLDO12": "PM CLDO 1.2V", "PM_2V5": "PM 2.5V"}
TEMPERATURES = {
    "SYSTEM 1": "System #1", "SYSTEM 2": "System #2", "2ND SYSTEM": "System #2", "VRM_TEMP1": "VRM MOS #1", "VRM_TEMP2": "VRM MOS #2", "VSOC MOS": "VSoC MOS",
    "PCIEX16": "PCIe x16", "PCIEX8": "PCIe x8", "PCIEX4": "PCIe x4", "PCIEX4_1": "PCIe x4 #1", "PCIEX16_1": "PCIe x16 #1", "PCIEX16_2": "PCIe x16 #2",
    "EC_TEMP": "External", "EC_TEMP1": "External #1", "EC_TEMP2": "External #2"}
FANS = {"SYSTEM": "System Fan", "SYS": "System Fan", "PT": "PCH Fan", "PCH": "PCH Fan", "CPU OPT": "CPU Optional Fan", "MOS": "MOS Fan", "HPWR": "HPWR Fan", "MOS FAN1": "MOS Fan #1"}
# where LibreHardwareMonitor's name differs from the table on purpose: (name in the table, name in LHM): why
ON_PURPOSE = {
    ("DRAM Voltage", "CPU System Agent"): "Setup's health page shows CPU VCCSA",
    ("DRAM Voltage", "VCCFAFIVRA"): "Setup's health page shows VCCFAFIVRA",
    ("SYS_FAN3", "PCH Fan"): "Setup calls this header PCH_FAN",
    ("SYS_FAN2", "PCH Fan"): "Setup calls this header PCH_FAN",
    ("CPU VRIN", "CPU System Agent"): "CPUs of the 100 series have no VRIN; owners read 1.07 to 1.31 V",
    ("CPU Vcore", "CPU VRIN"): "VRIN with all CPUs of the X299 but two"}
# words that LibreHardwareMonitor uses on boards it has known for longer: what they are called on the new ones
OLD_WORDS = {
    "igpu": "iGPU VAXG", "vaxg": "iGPU VAXG", "cpu vccgt": "iGPU VAXG", "igpu vagx": "iGPU VAXG", "vsoc": "Vcore SoC", "cpu vcore": "Vcore", "cpu vcore soc": "Vcore SoC", "cpu nb/soc": "Vcore SoC",
    "ddr": "DIMM", "vddq": "DIMM", "dram": "DIMM", "cpu vddio memory": "DIMM", "cpu vddio": "DIMM", "vccio": "CPU VCCIO", "vccsa": "CPU System Agent", "vddp": "VDDP", "cpu vddp": "VDDP",
    "ddr vtt": "DDR VTT A/B", "ddrvtt ab": "DDR VTT A/B", "dimm a/b vtt": "DDR VTT A/B", "ddr vpp": "DDR VPP A/B", "ddrvpp ab": "DDR VPP A/B", "dimm i/o": "CPU VDD2",
    "chipset": "PCH", "chipset core": "PCH Core", "chipset +1.8v": "PCH +1.8V", "chipset +0.82v": "PCH +0.82V", "vrm": "VRM MOS", "system": "System #1",
    "system fan": "System Fan #1", "ec": "External #1", "pcie x4 #1": "PCIe x4", "vcore misc": "Vcore Misc", "cpu misc": "Vcore Misc"}
CHIP_ITSELF = {7: "+3V Standby", 8: "CMOS Battery", 9: "AVCC3"}       # inputs inside the chip, on every board


def translate(kind, name):
    text = re.sub(r"\s+", " ", name).strip()
    upper = text.upper()
    if kind == "voltage":
        if m := re.fullmatch(r"DRAM CHANNEL (\S+) VOLTAGE", upper):
            return f"DIMM {m[1]}"
        if m := re.fullmatch(r"DDR(VPP|VTT) (?:CHANNEL )?([A-F/]+)(?: VOLTAGE)?", upper):
            return f"DDR {m[1]} {m[2]}"
        return VOLTAGES.get(upper, text)
    if kind == "temperature":
        return TEMPERATURES.get(re.sub(r"^PCIE X", "PCIEX", upper).replace("EC_TEMP ", "EC_TEMP"), text)
    text = re.sub(r"\s+", " ", upper.replace("_", " "))
    pump = " / Pump" if "PUMP" in text else ""
    text = re.sub(r"\s*/?\s*PUMP( FAN)?$", "", text)
    if m := re.fullmatch(r"(?:SYS FAN|SYSTEM FAN|SYSTEM|FAN) ?(\d(?:A/B|[AB])?)(?: FAN)?|(\d)(?:ST|ND|RD|TH) SYSTEM FAN", text):
        return f"System Fan #{m[1] or m[2]}{pump}"
    text = re.sub(r" FAN$", "", text)
    return FANS.get(text, text + " Fan") + (pump if text != "CPU OPT" else "")


def plain(name):
    """One word for each meaning, for boards that LibreHardwareMonitor has known for longer."""
    text = re.sub(r" / Pump$", "", name).lower()
    return OLD_WORDS.get(text, text).lower()


def compare(table, names):
    """[(chip, kind, input, name in the BIOS, factor, name in LHM, factor, result)]"""
    out = []
    for key in sorted(table.keys() | names.keys(), key=lambda k: (k[0], list(KINDS.values()).index(k[1]), k[2])):
        chip, kind, n = key
        bios, factor = table.get(key, (None, None))
        lhm, scale, hidden = names.get(key, (None, 1.0, False))
        if hidden and not bios:
            continue                                                # neither has a name for it
        want = translate(kind, bios) if bios else None
        numbered = lhm and re.fullmatch(r"(Voltage|Temperature|Fan|Sensor) #\d+|VIN\d", lhm)
        if not bios:
            result = "supply inside the chip" if kind == "voltage" and CHIP_ITSELF.get(n) == lhm else "not in the BIOS table"
        elif chip == 2 and kind == "fan" and n > 2:
            result = "third chip, LHM doesn't read it"
        elif kind == "voltage" and n > 9:
            result = "not an input that LHM reads"
        elif not lhm:
            result = "MISSING"
        elif lhm == DEPENDS:
            result = "see the code"
        elif numbered:
            result = "only numbered"
        elif why := ON_PURPOSE.get((bios, lhm)):
            result = f"on purpose: {why}"
        elif lhm == want or kind == "voltage" and want == "DIMM" and re.fullmatch(r"DIMM [A/BC]+", lhm) or kind == "fan" and want == lhm + " / Pump":
            result = "same"
        elif plain(lhm) == plain(want):
            result = "same, older words"
        else:
            result = "DIFFERENT"
        if result.startswith("same") and factor and abs(factor / scale - 1) > 0.01:
            result = "DIFFERENT FACTOR"
        out.append((chip, kind, n, bios or "", factor if kind == "voltage" else None, lhm or "", scale if kind == "voltage" and lhm else None, result))
    return out


# ------------------------------------------------------------------ the program
def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "sensor-name-check/1.0"}), timeout=120) as r:
        return r.read()


def source(folder, branch, name):
    if folder:
        with open(os.path.join(folder, FOLDER, name), encoding="utf-8-sig") as f:
            return f.read()
    return get((SOURCE.format("gameshack", branch) if branch else SOURCE.format("LibreHardwareMonitor", "master")) + FOLDER + name).decode("utf-8-sig")


def number(x):
    return "" if x is None else f"{x:.3f}".rstrip("0").rstrip(".")


def show(rows):
    counts = collections.Counter()
    chip = None
    for c, kind, n, bios, factor, lhm, scale, result in rows:
        if c != chip:
            print(f"\n  {'first' if c == 1 else 'second'} chip{'':17}{'BIOS':27}{'':8}{'LibreHardwareMonitor':25}")
            chip = c
        print(f"    {kind:12}{n:3}   {bios:27}{'x ' + number(factor) if factor else '':8}{lhm:25}{'x ' + number(scale) if scale else '':8}{result}")
        counts[result.split(":")[0]] += 1
    print("\n  " + "; ".join(f"{v} {k}" for k, v in counts.most_common()))
    return counts


def one_file(args):
    row, path = args
    with open(path, "rb") as f:
        blob = f.read()
    return row, hashlib.sha256(blob).hexdigest(), *bios_table(blob)


def everything(boards, folder, names, models, out, workers):
    """--folder: all boards from downloaded files; writes the tables that are in inputs/."""
    jobs = [(r, os.path.join(folder, r["File"])) for r in boards]
    counts, bad, per_group, wrong_name = collections.Counter(), [], collections.defaultdict(list), []
    with concurrent.futures.ProcessPoolExecutor(workers) as pool:
        for row, sha, smbios, table in pool.map(one_file, jobs, chunksize=4):
            if row["SHA-256"] and sha != row["SHA-256"]:
                bad.append((row["Board"], "other file"))
            if row["Board"].lower() not in {n.lower() for n in smbios}:
                wrong_name.append((row["Board"], row["BIOS"], smbios))
            for line in compare(table, names.get(models[row["Board"].lower()], {})):
                counts[line[-1].split(":")[0]] += 1
                if line[-1].isupper() or line[-1] in ("not in the BIOS table", "only numbered"):
                    bad.append((row["Board"], row["BIOS"], *line))
                per_group[row["Group"]].append((row["Board"], row["BIOS"], *line))
    for group, lines in per_group.items():
        with open(os.path.join(out, group + ".csv"), "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(("Board", "BIOS", "Chip", "Kind", "Input", "Name in the BIOS", "Factor", "Name in LHM", "Factor in LHM", "Result"))
            w.writerows((*x[:6], number(x[6]), x[7], number(x[8]), x[9]) for x in lines)
    return counts, bad, wrong_name


def check(blob, boards, models, names):
    """Prints the comparison for one BIOS. False if something is different or can't be read."""
    try:
        smbios, table = bios_table(blob)
    except (struct.error, lzma.LZMAError, zipfile.BadZipFile, ValueError) as e:
        smbios, table = [], {}
        print(f"  the file can't be read: {e}")
    print(f"  board name in the BIOS: {', '.join(smbios) or 'not found'}")
    if not table:
        print("  no sensor table found. Is this a Gigabyte BIOS for a board from the 100 series, AM4 or newer?")
        return False
    model = next((models[n.lower()] for n in smbios if n.lower() in models), None)
    if not model:
        print("  LibreHardwareMonitor doesn't know this board. This is what the BIOS says:")
    elif not any(r["Board"].lower() == n.lower() for r in boards for n in smbios):
        print("  LibreHardwareMonitor knew this board before. Its settings weren't made from the BIOS table.")
    counts = show(compare(table, names.get(model, {})))
    wrong = sum(v for k, v in counts.items() if k.isupper()) if model else 0
    if model:
        print("  Result: " + (f"{wrong} differences" if wrong else "no differences"))
    return not wrong


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", nargs="*", metavar="FILE or BOARD")
    p.add_argument("--random", type=int, metavar="N")
    p.add_argument("--branch", metavar="NAME")
    p.add_argument("--lhm", metavar="DIR")
    p.add_argument("--folder", help=argparse.SUPPRESS)
    p.add_argument("--out", help=argparse.SUPPRESS)
    p.add_argument("--jobs", type=int, default=os.cpu_count(), help=argparse.SUPPRESS)
    a = p.parse_args()
    with open(os.path.join(HERE, "boards.csv"), encoding="utf-8", newline="") as f:
        boards = list(csv.DictReader(f))
    if not (a.what or a.random or a.folder):
        p.print_help()
        return 2
    files = [w for w in a.what if os.path.isfile(w)]
    rows = random.sample(boards, a.random) if a.random else []
    for wanted in (w for w in a.what if w not in files):
        found = [r for r in boards if r["Board"].lower() == wanted.lower()]
        if not found:
            close = sorted({r["Board"] for r in boards if wanted.lower() in r["Board"].lower()})
            sys.exit(f"{wanted} is neither a file nor a name in boards.csv." + (f" Similar names: {', '.join(close[:20])}" if close else ""))
        rows += found
    models, names = lhm_boards(source(a.lhm, a.branch, "Identification.cs")), lhm_names(source(a.lhm, a.branch, "SuperIOHardware.cs"))
    if a.folder:
        counts, bad, wrong = everything(boards, a.folder, names, models, a.out, a.jobs)
        print(counts, *bad, "names:", *wrong, sep="\n")
        return 0
    if not capstone:
        print("capstone isn't installed, so voltage factors aren't compared (pip install capstone)")
    good = True
    for path in files:
        print(f"\n{path}")
        with open(path, "rb") as f:
            good &= check(f.read(), boards, models, names)
    for row in rows:
        print(f"\n{row['Board']} ({row['Revision']}), BIOS {row['BIOS']}: {row['Link']}")
        try:
            blob = get(row["Link"])
        except OSError as e:
            print(f"  not downloaded: {e}. Gigabyte removes old versions. Any other version from the board's support page works too: python check.py FILE")
            good = False
            continue
        print("  SHA-256 as in boards.csv" if hashlib.sha256(blob).hexdigest() == row["SHA-256"] else "  not the file that boards.csv was made from (other SHA-256)")
        good &= check(blob, boards, models, names)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
