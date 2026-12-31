# SPDX-License-Identifier: MPL-2.0
"""MSI: which sensor is on which input of the board's NCT6687D, NCT6687DR or NCT679x.

The names are in the module Setup, the inputs in the module SioProtocol (800 series: HardwareMonitorCoreDxe, see inputs_800).
Both use the same sensor number:

  Setup, 12 bytes per sensor: 0, 0x100 + number (0x000 + number: not on this board), number of the text, kind (0 voltage, 1 and 2 fan,
  5 temperature), 0, an ID. The BIOS of the first AM4 boards, the 100 and 200 series and X99 has no such table. There the monitor page is a
  list of text items, and a small function for each fan and temperature gives the number.

  SioProtocol, NCT6687D: voltages 32 bytes each (register on page 1, mV per step, flags, offset), temperatures 8 bytes (kind, register),
  fans 0x44 bytes (registers of the duty and of the speed).
  SioProtocol, NCT679x: voltages 32 or 40 bytes (register in bank 4, mV per step, flags, offset), temperatures 8 bytes (kind, register),
  fans 3 to 5 bytes (bank of the control registers, registers of the speed).
"""
import re
import struct

from bios import Sensor, texts

MAKER = "MSI"
BRANCH = "msi-board-names"                                          # LibreHardwareMonitor with these names, until they are merged
SERVER = "https://download.msi.com/bos_exe/mb/"
SIO = "3a19c267-0170-4de3-9d2d-45b248ea14cd"
FANS = re.compile(r"(PUMP|System|JAF|W Flow|Chipset|MOS) \d")
LEA = re.compile(rb"\x48\x8d[\x05\x0d\x15\x1d\x35\x3d](....)", re.S)     # lea reg, [table]


def board_names(mods):
    """MSI writes the board's name and number into the SMBIOS modules: PRO Z690-A WIFI (MS-7D25).
    In the 800 series ObmProtocol has the names of all boards that use the file."""
    out = set()
    for m in mods:
        if m.name in ("AMITSE", "Type2RW", "ObmProtocol") or re.search("(?i)smbios|dmi", m.name):
            out |= {n.decode().strip() for n in re.findall(rb"[A-Z0-9][ -~]{1,50} ?\(MS-7[0-9A-F]{3}\)", m.body)}
    return sorted(n for n in out if "To be filled" not in n)


# ------------------------------------------------------------------ names: Setup
def name_table(setup, words):
    """[(number, name, kind)] from the 12-byte table; numbers from 0x100 on are in use on this board."""
    for hit in re.finditer(rb"(?=\0\0.[\0\1]..[\0-\x08]\0\0\0..\0\0.[\0\1]..[\0-\x08]\0\0\0)", setup, re.S):
        at, rows = hit.start(), []
        while at + 12 <= len(setup):
            zero, number, text, kind, zero2, _ = struct.unpack_from("<6H", setup, at)
            if zero or zero2 or number >> 8 not in (0, 1) or text not in words or kind > 8:
                break
            rows.append((number, words[text].strip(), kind))
            at += 12
        if len(rows) >= 14 and {0, 1, 5} <= {r[2] for r in rows}:
            last = max(i for i, r in enumerate(rows) if r[2] == 0)   # behind the last voltage come the page's other texts
            return rows[:last + 1]
    return None


ITEM = re.compile(rb"\x03\x08(..)..(..)", re.S)                      # a text item of the page: its name, the text of its value
HIDDEN = re.compile(rb"\x0a\x82\x45\x0a\x01\0{7}((?:\x03\x08.{6})+)\x29\x02", re.S)      # items inside "suppress if TRUE"
# mov eax,text; mov [rbx+2],kind; mov [rbx],ax; mov ecx,number (or xor ecx,ecx), and the same from an older compiler
FILL = (re.compile(rb"\xb8(?P<t>..)\0\0\xc6\x43\x02(?P<k>[\x02\x03])\x66\x89\x03(?:\x33\xc9|\xb9(?P<n>.)\0\0\0)", re.S),
        re.compile(rb"\x41\xbb(?P<t>..)\0\0(?:\x33\xc9|\xb9(?P<n>.)\0\0\0)\x66\x44\x89\x1b\xc6\x43\x02(?P<k>[\x02\x03])", re.S))


def name_page(setup, words):
    """The same list from the page's text items and the functions that fill them (boards without the 12-byte table)."""
    def u16(b):
        return struct.unpack("<H", b)[0]
    named, hidden = {}, set()
    for m in ITEM.finditer(setup):
        name, value = u16(m[1]), u16(m[2])
        if name in words and words.get(value) == "N/A":
            named.setdefault(value, words[name].strip())
    for m in HIDDEN.finditer(setup):
        hidden |= {u16(i[2]) for i in ITEM.finditer(m[1])}
    rows = []
    for m in (m for pattern in FILL for m in pattern.finditer(setup)):
        if (value := u16(m["t"])) in named:
            rows.append((0x100 * (value not in hidden) + (m["n"][0] if m["n"] else 0), named[value], 5 if m["k"] == b"\2" else 1))

    def is_volt(value, number):
        name = named.get(value, "")
        return number < 32 and re.search(r"(?i)volt|vdd|/ ?\d|core|dram|\dV|^CPU|PCH|SOC", name) and not re.search("Temp|Speed", name)
    best = []                                                       # the voltages: the longest list of (text, number) that are on the page
    for start in range(0, len(setup) - 8, 2):
        if setup[start + 3] or setup[start + 7] or not is_volt(*struct.unpack_from("<HH", setup, start)):
            continue
        at, found = start, []
        while at + 4 <= len(setup) and is_volt(*struct.unpack_from("<HH", setup, at)):
            found.append(struct.unpack_from("<HH", setup, at))
            at += 4
        if len(found) > max(1, len(best)) and len({n for _, n in found}) == len(found):
            best = found
    rows += [(0x100 * (v not in hidden) + n, named[v], 0) for v, n in best]
    return [(n, one_word(name), kind) for n, name, kind in rows] if len(rows) > len(best) else None


def one_word(name):
    """The names of the page in the words of the 12-byte table: "SYS 1 fan Speed(RPM)" is "System 1"."""
    name = re.sub(r" ?(Speed\(RPM\)|Voltage|Temperature)$", "", name).strip()
    if m := re.fullmatch(r"(?i)CPU fan ?(\d?)", name):
        return "CPU " + (m[1] or "1")
    if m := re.fullmatch(r"(?i)SYS ?(\d?) ?fan ?(\d?)", name):
        return "System " + (m[1] or m[2])
    return {"PUMP FAN": "PUMP 1", "SYS": "System", "VCC3V": "3VCC"}.get(name.upper(), name)


# ------------------------------------------------------------------ inputs: SioProtocol
def loaded(body):
    """The module as it is in memory. In most files the sections are at the same place, in some newer ones they are packed closer."""
    pe = struct.unpack_from("<I", body, 60)[0] if body[:2] == b"MZ" else 0
    if not pe or body[pe:pe + 4] != b"PE\0\0":
        return body
    count, first = struct.unpack_from("<H", body, pe + 6)[0], pe + 24 + struct.unpack_from("<H", body, pe + 20)[0]
    out = bytearray(body[:first + 40 * count])
    for size, address, stored, at in (struct.unpack_from("<4I", body, first + 40 * i + 8) for i in range(count)):
        out.extend(bytes(max(0, address + max(size, stored) - len(out))))
        out[address:address + stored] = body[at:at + stored]
    return bytes(out)


def pointers(body):
    """The places that the code loads the address of."""
    for m in LEA.finditer(body):
        at = m.end() + struct.unpack("<i", m[1])[0]
        if 0 < at < len(body) - 64:
            yield at


VOLTS = re.compile(rb"\x20\0{7}\x18\0{7}.{16}\x22\0{7}[\x02-\x20]\0{7}", re.S)         # register 0x20 with 24 mV per step, then 0x22

FIRST = re.compile(rb"(?=\0{5}...(?:.{4}[\x02\x04\x06]...){2})", re.S)                             # temperatures: register 0, 2, 4, 6


def inputs_6687(body):
    """voltages {number: (input, factor)}, temperatures {number: input}, fans {number: (input, output)} of the NCT6687D.
    LibreHardwareMonitor's input: voltages (register - 0x20) / 2, temperatures register / 2, fans (register - 0x140) / 2, outputs register - 0x160."""
    def volt_rows(at):
        out = []
        while len(out) < 20 and at + 32 <= len(body):
            register, millivolts, flags, _ = struct.unpack_from("<QQQq", body, at)
            if register > 0xFF or not 0 < millivolts < 1000 or flags > 0xFFFFFFFFFF:
                break
            out.append((register, millivolts))
            at += 32
        return out

    def temp_rows(at):
        return [struct.unpack_from("<IB", body, at + 8 * i) for i in range(8)]
    volts, temps, fans = [], [], []
    if len(found := [m.start() for m in VOLTS.finditer(body)]) == 1:                    # some versions don't load the table's address directly
        volts = volt_rows(found[0])
    for at in pointers(body):
        if not volts and at < len(body) - 640 and [r for r, _ in volt_rows(at)[:4]] == [0x20, 0x22, 0x24, 0x26]:
            volts = volt_rows(at)
        if not temps and [r for _, r in temp_rows(at)[:4]] == [0, 2, 4, 6]:
            temps = temp_rows(at)
    if not temps:
        starts = (m.start() for m in FIRST.finditer(body, 0, len(body) - 64))
        temps = next((rows for rows in map(temp_rows, starts) if [r for _, r in rows[:4]] == [0, 2, 4, 6]), [])
    if m := re.search(rb"\x48\x6b.\x44\x48\x8d[\x05\x0d\x15\x1d\x35\x3d](....)\x80\x7c.\x04\xee", body, re.S):      # imul reg,0x44; lea; cmp [..+4],0xEE
        at = m.end(1) + struct.unpack("<i", m[1])[0]
        fans = [body[at + 0x44 * i:at + 0x44 * (i + 1)] for i in range(13)]
    if not fans or not re.fullmatch(rb"\x01[\x40-\x5e]\x01[\x41-\x5f]", fans[0][0x30:0x34]):
        raise ValueError("no table of the fans found, please report this BIOS")
    out = {}, {}, {}
    for n, (register, millivolts) in enumerate(volts):
        out[0][n] = ((register - 0x20) // 2 if register <= 0x30 else None, millivolts / 2)
    for n, (other, register) in enumerate(temps):
        if not other:
            out[1][n] = register // 2
    for n, row in enumerate(fans):
        if len(row) == 0x44 and row[4] != 0xEE:
            high, low, duty = (int.from_bytes(row[i:i + 2], "big") for i in (0x30, 0x32, 0x12))
            out[2][n] = ((high - 0x140) // 2 if 0x140 <= high <= 0x15E and low == high + 1 else None, duty - 0x160 if 0x160 <= duty <= 0x167 else None)
    return out


BANKS = {1: 0, 2: 1, 3: 2, 8: 3, 9: 4, 10: 5, 11: 6}                                      # bank of the control registers: output
SPEEDS = {0xC0: 0, 0xC2: 1, 0xC4: 2, 0xC6: 3, 0xC8: 4, 0xCA: 5, 0xCE: 6}                  # register of the speed, 4C0 and on: input
SOURCES = {0x90: 2, 0x91: 1, 0x92: 3, 0x93: 4, 0x94: 5, 0x95: 6}                          # SYSTIN, CPUTIN, AUXTIN0 to 3
TEMPS = re.compile(rb"([\1\2])\0\0\0\0\0\0[\0-\xff]((?:\0\0\0\0[\x90-\x95]\0\0[\0-\xff]){5,6})(?=\0\0\0\0|\0\xae\xfe)", re.S)


def inputs_679x(body):
    """The same for the NCT679x. Input "pch" is register 400, whose place in LibreHardwareMonitor's list depends on the chip; None is TSI."""
    fans, volts, temps = [], [], []
    for step in (5, 4, 3):
        for start in range(len(body) - 4 * step):
            if body[start:start + 3] != b"\x02\xc2\xc3" or body[start + step] not in BANKS or body[start + step + 1] not in SPEEDS:
                continue
            at, found = start, []
            while body[at] in BANKS and body[at + 1] in SPEEDS and body[at + 2] == body[at + 1] + 1 and (body[at], body[at + 1]) not in found:
                found.append((body[at], body[at + 1]))
                at += step
            if len(found) > max(1, len(fans)):
                fans = found
        if fans:
            break
    for step in (40, 32):
        for at in range(0, len(body) - 3 * step, 4):
            if all(0x80 <= body[at + step * k] <= 0x8F and body[at + step * k + 1:at + step * k + 8] == b"\0" * 7 and 0 < body[at + step * k + 8] <= 250 for k in range(3)):
                while at + step <= len(body):
                    register, millivolts = struct.unpack_from("<QQ", body, at)
                    if not 0x80 <= register <= 0x8F or not 0 < millivolts <= 400:
                        break
                    volts.append((register, millivolts))
                    at += step
                break
        if volts:
            break
    if volts and min(v for _, v in volts) == 2:                     # some versions count in steps of 2 mV instead of 8
        volts = [(r, 4 * v) for r, v in volts]
    if m := TEMPS.search(body):
        temps = [0 if m[1] == b"\1" else None] + [SOURCES[r] for r in m[2][4::8]]
        if body[m.end() + 4:m.end() + 8] == b"\0\0\0\x56":
            temps.append("pch")
    return ({n: (r - 0x80, v / 8) for n, (r, v) in enumerate(volts)}, dict(enumerate(temps)),
            {n: (SPEEDS[s], BANKS[b]) for n, (b, s) in enumerate(fans)})


# ------------------------------------------------------------------ 800 series: HardwareMonitorCoreDxe
CHIP = 1                                                            # device number of the NCT6687DR; the others are I2C chips, DIMMs, the CPU
ROUTED = {0x0D: 0x20, 0x0E: 0x31, 0x10: 0x46, 0x19: 0x38, 0x1A: 0x39}      # number of a temperature source: its value in register 1A0 to 1A6
ONE_NAME = {"Chipset SOC": "Chipset"}


def inputs_800(body, words):
    """[Sensor] of the 800 series. The module has these tables, all numbers little endian:

      names        10 bytes: sensor number (4), flag (4), number of the text (2); one table each for voltages, temperatures and fans
      links         5 bytes: sensor number (4), key (1); one table for voltages, one for temperatures
      voltages   0x25 bytes: key (1), device (4), input (1), at 0x0F multiplier (2), divisor (2)
      temperatures 0x21 bytes: key (1), device (4), source (1)
      fans       0x27 bytes: sensor number (4), kind (1), device (4), channel (1), on this board (1)
      routing       4 bytes: register 1A0, 1A1 ... (2, big endian), 0x80, source; the place in this list is the input
    """
    def u32(at):
        return int.from_bytes(body[at:at + 4], "little")

    def u16(at):
        return int.from_bytes(body[at:at + 2], "little")

    def tables(size, is_row, least):
        """Every run of at least so many rows of this size."""
        at, out = 0, []
        while at < len(body) - size:
            end = at
            while end <= len(body) - size and is_row(end):
                end += size
            if end - at >= least * size:
                out.append(range(at, end, size))
                at = end
            else:
                at += 1
        return out
    names = [{u32(r): words[u16(r + 8)] for r in rows} for rows in tables(10, lambda r: 0 < u32(r) & 0x7FFFFFFF < 0x40 and u32(r + 4) < 2 and u16(r + 8) in words, 4)]
    fan_names = {}
    for table in names:
        if table.get(1) == "CPU Fan 1" or table.get(0x16) == "EZ Conn Fan":
            fan_names |= table
    volt_names = next((t for t in names if "System 12V" in t.values()), {})
    temp_names = next((t for t in names if t.get(1) == "CPU Core" and len(t) > 9), {})
    links = [{u32(r): body[r + 4] for r in rows} for rows in tables(5, lambda r: 0 < u32(r) < 0x20 and 0 < body[r + 4] < 0x40, 4)]

    def volt_row(r):
        return 0 < body[r] < 0x40 and 0 < u32(r + 1) < 0x40 and body[r + 5] < 16 and 0 < u16(r + 15) < 100 and 0 < u16(r + 17) < 100
    volts = next(({body[r]: r for r in rows} for rows in tables(0x25, volt_row, 5) if u16(rows[0] + 15) == 12), {})
    temps = next(({body[r]: r for r in rows} for rows in tables(0x21, lambda r: 0 < body[r] < 0x40 and 0 < u32(r + 1) < 0x40 and not any(body[r + 0x11:r + 0x15]) and body[r + 0x17] < 2, 4)
                  if u32(rows[0] + 1) == CHIP and {body[r] for r in rows} != set(volts)), {})
    fans = next((rows for rows in tables(0x27, lambda r: 0 < u32(r) < 0x20 and body[r + 4] in (1, 2) and 0 < u32(r + 5) < 0x40 and body[r + 10] < 2, 2) if u32(rows[0]) == 1), [])
    routed = re.search(rb"\x01\xa0\x80(.)" + b"".join(rb"\x01%c\x80(.)" % (0xA0 + i) for i in range(1, 16)), body, re.S)
    routed = [g[0] for g in routed.groups()] if routed else []
    out = []
    volt_links = next((t for t in links if t.get(1) in volts and u16(volts[t[1]] + 15) == 12), {})
    temp_links = next((t for t in links if t is not volt_links and 1 in t and set(t.values()) <= set(temps)), {})
    for number, key in volt_links.items():
        if number in volt_names and key in volts:
            r = volts[key]
            own = u32(r + 1) == CHIP
            out.append(Sensor("voltage", ONE_NAME.get(volt_names[number], volt_names[number]), body[r + 5] if own else None, u16(r + 15) / u16(r + 17), "" if own else "on another chip"))
    for number, key in temp_links.items():
        if number in temp_names:
            r = temps[key]
            source = ROUTED.get(body[r + 5], body[r + 5])
            place = routed.index(source) if u32(r + 1) == CHIP and source in routed else None
            note = "on another chip" if place is None else f"input {place}, which LibreHardwareMonitor doesn't read" if place > 6 else ""
            out.append(Sensor("temperature", temp_names[number], None if note else place, note=note))
    for r in fans:
        if body[r + 10] and u32(r) in fan_names:
            channel = body[r + 9]                                   # 0 to 7: speed in register 140 + 2 * channel; from 10 on: 140 + 2 * (channel - 10)
            place = channel if channel < 8 else channel - 10 if channel < 20 else 35 - channel      # LibreHardwareMonitor counts the last six down
            own = u32(r + 5) == CHIP
            out.append(Sensor("fan", fan_names[u32(r)], place if own else None, note="" if own else "on another chip"))
            if own:
                out.append(Sensor("control", fan_names[u32(r)], place))
    return out


# ------------------------------------------------------------------ both together
def read(mods):
    """{chip: [Sensor]}; chip is "NCT6687D", "NCT6687DR" or "NCT679x". Empty if this is no BIOS of these boards."""
    setups = sorted((m.body for m in mods if m.name == "Setup"), key=len, reverse=True)
    sio = next((m.body for m in mods if str(m.guid) == SIO), None)
    core = max((m.body for m in mods if m.name == "HardwareMonitorCoreDxe"), key=len, default=None)
    if not setups or not (sio or core):
        return {}
    words = texts(setups[0])
    if not sio:
        return {"NCT6687DR": inputs_800(core, words)}
    chip = "NCT6687D" if any(m.name.startswith("NCT6687DPeiInit") for m in mods) else "NCT679x"
    table = name_table(setups[0], words) or name_page(setups[0], words)
    sio = loaded(sio)
    volts, temps, fans = inputs_6687(sio) if chip == "NCT6687D" else inputs_679x(sio)
    out = []
    for number, name, kind in table or []:
        if number < 0x100 or not name or re.match("modify|DRAM t[A-Z]", name):        # tRTP and others are settings of the memory
            continue
        number -= 0x100
        if kind in (1, 2) and re.search(r"\d ?V$|VCC$", name):      # X299: the 12 V, 5 V and 3.3 V supplies have a fan's kind
            kind = 0
        elif kind == 0 and FANS.fullmatch(name):                    # small boards: the first system fan has a voltage's kind
            kind = 2
        if kind in (1, 2):
            speed, output = fans.get(number, (None, None))
            out.append(Sensor("fan", name, speed, note="" if speed is not None else "on another chip"))
            if output is not None:
                out.append(Sensor("control", name, output))
        elif kind == 0:
            place, factor = volts.get(number, (None, None))
            out.append(Sensor("voltage", name, place, factor, "" if place is not None else "on another chip"))
        elif kind == 5 and (number or name in ("CPU", "CPU Core")):
            place = temps.get(number)
            out.append(Sensor("temperature", name, place, note="" if place is not None else "on another chip or not linked to an input"))
    return {chip: out}


# ------------------------------------------------------------------ the same names in LibreHardwareMonitor's words
VOLTAGES = {
    "System 12V": "+12V", "System/12V": "+12V", "System 5V": "+5V", "System/5V": "+5V", "System 3.3V": "+3.3V", "System/3.3V": "+3.3V", "3VCC": "+3.3V",
    "CPU Core": "Vcore", "Cpu Core": "Vcore", "VCC Core": "Vcore", "CPU NB": "CPU Northbridge/SoC", "CPU NB/SOC": "CPU Northbridge/SoC", "VDD_SoC": "CPU Northbridge/SoC",
    "DRAM": "DIMM", "CPU IO": "CPU I/O", "CPU IO 2": "CPU I/O #2", "CPU SA": "CPU System Agent", "VCC SA": "CPU System Agent", "CPU 1P8": "CPU 1.8V",
    "VDD MISC": "CPU VDD MISC", "VNNAON": "CPU VNNAON", "CHIPSET Core": "Chipset", "CPU SOCKET": "CPU Socket", "PCH Voltage": "PCH",
    "CPU GT Voltage": "CPU Graphics", "Internal GPU": "CPU Graphics", "UNCORE": "CPU Uncore"}
TEMPERATURES = {"MOS": "VRM MOS", "CHIPSET": "Chipset", "PCIE": "PCIe", "T_SEN 1": "Thermistor Sensor #1", "T_SEN 2": "Thermistor Sensor #2"}
SUPPLIES = {"NCT679x": {2: "AVCC", 3: "+3.3V", 7: "+3V Standby", 8: "CMOS Battery", 9: "CPU Termination"},
            "NCT6687D": {8: "+3.3V", 9: "CPU Termination", 10: "VRef", 11: "+3V Standby", 12: "AVSB", 13: "CMOS Battery"}}     # inside the chip
SUPPLIES["NCT6687DR"] = SUPPLIES["NCT6687D"]
BUILT_IN = {"NCT6687D": {0: 12, 1: 5, 4: 2}, "NCT6687DR": {0: 12, 1: 5, 4: 2}}          # LibreHardwareMonitor multiplies these inputs in Nct677X.cs
LABELS = {"NCT679x": "NCT6795D"}                                    # one of the chips that share their settings in SuperIOHardware.cs


def chip_of(chip, board):
    """LibreHardwareMonitor tells the NCT6687DR of the 800 series from the NCT6687D by the board's name (LpcIO.cs). H810 isn't in its list."""
    return "NCT6687D" if chip == "NCT6687DR" and "H810" in board else chip


def on_purpose(sensor, found, chip):
    """Why LibreHardwareMonitor's settings are not those of the BIOS in these cases, or ""."""
    if sensor.name == "CPU Core" and sensor.factor == 12:
        return "the BIOS multiplies the Vcore by 12, which can't be right for a voltage of about 1 V"
    if chip == "NCT6687D" and sensor.kind == "voltage" and sensor.input == 8:
        return "input 8 is the chip's own 3.3 V supply"
    return ""


def in_lhm(kind, name, names, chip):
    """What the sensor is called in LibreHardwareMonitor; names: all names of this kind on the board."""
    if kind == "voltage":
        if name == "CPU VTT" and chip == "NCT679x":
            return "CPU Termination"
        if m := re.fullmatch(r"DRAM(?: CH_| )?([A-D])(/[A-D])?", name):         # one input for two channels: boards with four channels need the letters
            four = any(re.match("DRAM(?: CH_| )?C", n) for n in names)
            return "DIMM " + ("A/B" if m[1] in "AB" else "C/D") if four else "DIMM"
        return VOLTAGES.get(name, name)
    if kind == "temperature":
        if m := re.fullmatch(r"PCIE[ _](\d)", name):
            return f"PCIe Slot #{m[1]}"
        if m := re.fullmatch(r"M\.2 (\d)", name):
            return f"M.2 #{m[1]}"
        if name in ("Chipset A", "Chipset B"):
            return "Chipset" if "Chipset B" not in names else "Chipset #" + "12"[name == "Chipset B"]
        return TEMPERATURES.get(name, name)
    base = re.sub(r" ?Fan ?(?=\d|$)", " ", name).strip()                        # CPU Fan 1, CPU 1 -> CPU 1
    if base == "CPU2 fan":                                                    # X99
        return "CPU Fan #2"
    if base in ("CPU 1", "CPU"):
        return "CPU Fan"
    if m := re.fullmatch(r"PUMP(?:_SYS)? (\d)", base):
        return "Pump Fan" if sum(n.startswith("PUMP") for n in names) == 1 else f"Pump Fan #{m[1]}"
    if m := re.fullmatch(r"(CPU|System|SYS) (\d)", base):
        return f"{'CPU' if m[1] == 'CPU' else 'System'} Fan #{m[2]}"
    if re.fullmatch(r"JAF( 1)?|EZ Conn", base):
        return "EZ-Connect Fan"
    if m := re.fullmatch(r"(Chipset|MOS)( 1)?", base):
        return {"Chipset": "Chipset Fan", "MOS": "VRM MOS Fan"}[m[1]]
    return "Water Flow" if re.fullmatch(r"W[ _]F(low|LOW) ?1?", base) else name
