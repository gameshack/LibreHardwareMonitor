# SPDX-License-Identifier: MPL-2.0
"""ASRock and NZXT (whose BIOS is ASRock's): which sensor is on which input of the board's NCT679x, NCT6683D or NCT6686D.

There is no table with the inputs. The page "H/W Monitor" in Setup is filled by program code, in two forms:
- one long function reads all inputs and hands each value to a display routine: value in rcx, kind in dl (1 voltage, 3 fan, 4 temperature, older
  boards 2), number of the text in r8, decimals in r9
- one small function per sensor. A list has their addresses, and right behind it are 24 bytes per sensor with text (2), kind (2), decimals (8)

This file follows that code (x86.py) against a pretended chip that answers 40 to everything, then 100. The registers read before a value is shown
are the input, and the two values give the factor. The names are the ones on the page.

Some registers only pass on a temperature that the chip's setup has selected. The module NCT6791DPeiInit or NCT6796DPeiInit has these selections.
Many boards from AM4 and LGA1700 don't have their own name in the BIOS. For these, boards.csv or --board gives it."""
import re
import struct

import x86
from bios import Sensor, lines, texts

MAKER = "ASRock"
SERVER = "https://download.asrock.com/BIOS/"
SETUP = "899407d7"
RECORD, LOADED = 0x10000000, 0x60000000                             # made-up addresses: where a sensor's function puts its value, what pointers in the module point to
KINDS = {1: "voltage", 3: "fan", 4: "temperature"}
SUPPLIES = {"NCT679x": {2: "AVCC", 3: "+3.3V", 7: "+3V Standby", 8: "CMOS Battery"}}
BUILT_IN = {"NCT6683D": {0: 12, 1: 5, 4: 2}, "NCT6686D": {0: 12, 1: 5, 4: 2}}           # LibreHardwareMonitor multiplies these inputs in Nct677X.cs
LABELS = {"NCT679x": "NCT6796D"}                                    # one of the chips that share their settings in SuperIOHardware.cs
# where LibreHardwareMonitor has these temperatures. The last three depend on the chip
PLACES = {"PECI0": 0, "CPUTIN": 1, "SYSTIN": 2, "AUXTIN0": 3, "AUXTIN1": 4, "AUXTIN2": 5, "AUXTIN3": 6, "TSENSOR": "TSENSOR", "SMBUSMASTER0": "SMBUSMASTER0"}
ALSO = {"TSENSOR": (7, 8), "SMBUSMASTER0": (8, 9, 17)}              # their numbers, on boards that LibreHardwareMonitor had before
SOURCES = {0x490: "SYSTIN", 0x491: "CPUTIN", 0x492: "AUXTIN0", 0x493: "AUXTIN1", 0x494: "AUXTIN2", 0x495: "AUXTIN3", 0x4A2: "TSENSOR",
           0x409: "SMBUSMASTER0"}                                   # 409 is the CPU's own reading, which the chip also has as SMBUSMASTER0
SELECTED = {0x027: 0x621, 0x150: 0x622, 0x670: 0xC26}               # registers that pass on what is selected in another one
NUMBERS = {1: "SYSTIN", 2: "CPUTIN", 3: "AUXTIN0", 8: "SMBUSMASTER0"}
START = re.compile(rb"[\xc3\xcc](?:\x66?\x90|\xcc|\x0f\x1f[\x00\x40\x44].{0,2}?)*(?=\x48\x8b\xc4|\x48\x89[\x4c\x54\x5c\x6c\x74]|\x40[\x53-\x57]|"
                   rb"\x48\x83\xec|\x48\x81\xec|\x4c\x8b\xdc|[\x53-\x57]\x48|\x4c\x89|\x44\x88|\x88)", re.S)       # how functions begin


def board_names(mods):
    """The module iFlashPei has "@B650M-HDV/M.2"."""
    names = {n.decode() for m in mods if m.name == "iFlashPei" for n in re.findall(rb"@([ -~]{3,59})", m.body) if re.search(rb"\d", n)}
    return sorted(names)


def maker_of(name):
    return "NZXT" if re.match(r"N[579] ", name) else MAKER


class Page(x86.Machine):
    """Follows the long function and notes which registers it read before each call of the display routine."""
    routine = None

    def follow(self, start, pointers, words, limit=40000):
        self.reset()
        self.registers[2], found, back, address = RECORD, [], [], start
        for where, value in pointers.items():
            self.store(where, value, 8)
        for _ in range(limit):
            i = self.instruction(address)
            if i.mnemonic == "ret":
                if not back:
                    break
                address = back.pop()[0]
            elif i.mnemonic == "call":
                target = self.called(i, words, found)
                if target is None or len(back) > 3:
                    self.registers[0], address = 0, i.address + i.size
                else:
                    back.append((i.address + i.size, list(self.registers)))
                    address = target
            else:
                try:
                    address = self.step(i)
                except x86.Stop:                                    # a routine that isn't understood counts as "did nothing"
                    if not back:
                        raise
                    address, self.registers = back.pop()
                    self.registers[0] = 0
        return found

    def called(self, i, words, found):
        """Adds (text, kind, value, registers) if this call shows a sensor. Otherwise returns the address to go on at, or None to skip the call."""
        try:
            target = self.get(i, i.operands[0])
        except x86.Stop:
            target = None
        text, kind, read = self.registers[8] & 0xFFFF, self.registers[3] & 255, tuple(dict.fromkeys(self.reads))
        if read and text in words and kind not in KINDS and (kind := self.kind_of(words[text])):
            found.append((text, kind, 0, read))                     # older boards: kind 2, and some fans through a second routine
            self.reads = []
            return None
        if read and kind in KINDS and (text in words or target is not None and target == self.routine):
            if text in words:
                self.routine = target
                found.append((text, kind, self.registers[2] & 0xFFFFFFFF, read))
            self.reads = []                                         # a text that isn't on a page: only forget its registers
            return None
        if target is not None:
            try:
                self.place(target)
            except x86.Stop:
                return None
        return target

    def kind_of(self, text):
        """The kind by the text, if the registers read last are that kind's."""
        last = [r & 0xFFFF for r in self.reads[-2:]]
        if re.search("Fan|FAN|PUMP|Pump", text) and all(0x4C0 <= r <= 0x4CF or 0x140 <= r <= 0x15F and self.reads[-1] >= x86.SECOND_CHIP for r in last):
            return 3
        return 4 if "Temperature" in text and last[-1] in (0x027, 0x40A, 0x490, 0x491, 0x492, 0x493, 0x494, 0x495, 0x151, 0x671, 0x4A2) else 0


def chip(answer):
    return lambda register: 0 if register >> 8 == 0x104 else answer          # page 4 of the NCT668x: settings, not readings


def line_through(low, high):
    """(slope, value at 0) from the values for 40 and 100."""
    low, high = x86.signed(low & 0xFFFFFFFF, 32), x86.signed(high & 0xFFFFFFFF, 32)
    return (high - low) / 60, low - 40 * (high - low) / 60


def long_function(setup, words):
    """First form. [(kind, text, registers, slope, offset)]"""
    _, first, size, at = x86.sections(setup)[0]
    code = setup[at:at + size]
    starts = [m.end() for m in START.finditer(code)] + [size]
    calls = {}
    for m in re.finditer(b"\xe8", code[:-5]):
        calls.setdefault(m.start() + 5 + struct.unpack_from("<i", code, m.start() + 1)[0], []).append(m.start())
    second = set()                                                  # calls of the routines that read the NCT668x (port A20)
    for m in re.finditer(rb"[\xb8-\xbf]\x20\x0a\0\0", code):
        if near := [t for t in calls if 0 <= t <= m.start() < t + 0x160]:
            second.update(calls[max(near)])
    weight = {start: code[start:end].count(0xEE) + 4 * sum(start <= c < end for c in second) for start, end in zip(starts, starts[1:])}
    order = []                                                      # functions with many port writes (EE is out dx, al)
    for start in sorted((s for s, w in weight.items() if w >= 20), key=lambda s: -weight[s]):
        k = starts.index(start)
        order += [start, *starts[max(0, k - 3):k][::-1]]            # START also matches inside a function, then one of the three before is the real one
    rows, helper = [], x86.Machine(setup, None)
    for start in order:
        if len(rows) >= 12:
            break
        try:
            pointers = {}
            for i in helper.decoder.disasm(setup[at + start:at + start + 120], first + start):
                for o in i.operands:
                    if i.mnemonic == "mov" and o.type == x86.x86.X86_OP_MEM and o.mem.base and i.reg_name(o.mem.base) == "rip":
                        pointers[i.address + i.size + o.mem.disp] = LOADED + 4096 * len(pointers)
            runs = []
            for answer in (40, 100):
                page = Page(setup, chip(answer))
                page.follow(first + start, pointers, words)         # the first time it only finds the display routine
                runs.append(page.follow(first + start, pointers, words))
        except x86.Stop:
            continue
        have = {row[1] for row in rows}
        rows += [(a[1], a[0], b[3], *line_through(a[2], b[2])) for a, b in zip(*runs) if a[0] == b[0] and a[0] not in have]
    return rows


def small_functions(setup, words):
    """Second form. [(kind, text, registers, slope, offset)]"""
    parts, rows = x86.sections(setup), []
    _, first, size, _ = parts[0]

    def is_code(at):
        return at + 8 <= len(setup) and first <= struct.unpack_from("<Q", setup, at)[0] < first + size

    def sensor(at):
        if at + 24 > len(setup):
            return None
        text, kind, zero, zero2, decimals = struct.unpack_from("<HHIQQ", setup, at)
        return (text, kind) if kind in KINDS and text and zero == zero2 == 0 and decimals < 4 else None
    for _, _, length, at in parts[1:]:
        end, at = at + length, at + 7 & ~7
        while at < end - 8:
            count = 0
            while is_code(at + 8 * count):
                count += 1
            if count < 2:
                at += 8 * (count + 1)
                continue
            behind = at + 8 * count
            while behind < at + 8 * count + 16 and setup[behind:behind + 8] == bytes(8):
                behind += 8
            for k in range(count):
                if not (known := sensor(behind + 24 * k)):
                    break
                text, kind = known
                values = []
                for answer in (40, 100) if text in words else ():
                    machine = x86.Machine(setup, chip(answer))
                    try:
                        machine.call(struct.unpack_from("<Q", setup, at + 8 * k)[0], RECORD)
                    except x86.Stop:
                        break
                    values.append(machine.load(RECORD, 8))
                if len(values) == 2 and machine.reads:
                    rows.append((kind, text, tuple(dict.fromkeys(machine.reads)), *line_through(*values)))
            at += 8 * count
    return rows


def selections(mods):
    """{selection register: number of the source} from the table [index, and, or] that the chip's setup writes; index 4E is the bank."""
    out = {}
    for m in (m for m in mods if m.name in ("NCT6791DPeiInit", "NCT6796DPeiInit")):
        shift = struct.unpack_from("<Q", m.body, 16)[0] + struct.unpack_from("<H", m.body, 6)[0] - 40
        bank = 0
        for hit in re.finditer(rb"\x8a\x86(....)", m.body, re.S):   # mov al,[esi+table] ... cmp esi,length
            at, length = struct.unpack("<I", hit[1])[0] - shift, re.search(rb"\x83\xfe(.)\x72", m.body[hit.start():hit.start() + 64], re.S)
            for k in range(at, at + length[1][0], 3) if length and 0 <= at < len(m.body) else ():
                index, _, value = m.body[k:k + 3]
                if index == 0x4E:
                    bank = value & 15
                elif bank << 8 | index in SELECTED.values():
                    out[bank << 8 | index] = value & 31
    return out


def place_679x(kind, name, registers, selected, intel):
    """(input, note) in LibreHardwareMonitor."""
    if kind == "fan":
        number = (registers[-2] - 0x4C0) // 2
        return (6 if number == 7 else number) if 0 <= number <= 7 else None, ""
    if kind == "voltage":
        number = registers[-1] - 0x480
        return (number, "") if 0 <= number <= 14 else (None, f"LibreHardwareMonitor doesn't read register {registers[-1]:03X}")
    first = registers[-1] if registers[-1] in SOURCES else registers[0]
    if first in SOURCES:
        return PLACES[SOURCES[first]], ""
    if (number := selected.get(SELECTED.get(first))) in NUMBERS:
        return PLACES[NUMBERS[number]], ""
    if first == 0x027:                                              # nothing selected: owners of an A320M-HDV and a B450 Pro4 found SYSTIN there
        return PLACES["SYSTIN"], ""
    if first == 0x150 and intel and name == "CPU":                  # owners of four Intel boards found PECI 0
        return PLACES["PECI0"], ""
    return None, f"register {first:03X} passes on another input, the BIOS doesn't say which"


def place_668x(kind, registers):
    first, last = registers[0] & 0xFFFF, registers[-1] & 0xFFFF
    if kind == "fan":
        return (registers[-2] & 0xFFFF) - 0x140 >> 1, ""
    if kind == "temperature":
        return first - 0x100 >> 1, ""
    return (last - 0x120 >> 1, "") if 0x120 <= last <= 0x130 else (None, f"LibreHardwareMonitor doesn't read register {last:03X}")


def read(mods):
    """{chip: [Sensor]}"""
    setup = max((m.body for m in mods if m.guid.hex.startswith(SETUP) and m.body[:2] == b"MZ"), key=len, default=b"")
    if not setup or not any(m.name.startswith(("ASRock", "iFlashPei")) for m in mods):
        return {}
    page = lines(setup, texts(setup))
    words = {number: text for number, (text, _) in page.items()}
    rows = long_function(setup, words)
    rows += [r for r in small_functions(setup, words) if r[1] not in {x[1] for x in rows}]
    selected = selections(mods)
    intel = not any(m.name.startswith("Amd") for m in mods)
    second = "NCT6686D" if any(m.name.startswith("NCT6686D") for m in mods) else "NCT6683D"
    main = "NCT5585D" if any(m.name.startswith("NCT5585D") for m in mods) else "NCT679x"
    unnamed = [r for r in rows if r[0] == 3 and [x & 0xFFFF for x in r[2][:2]] == [0x4C2, 0x4C3] and len(r[2]) == 4 and r[2][0] < x86.SECOND_CHIP]
    out = {}
    if unnamed and not any(words[r[1]].startswith("CPU Fan 1") for r in rows):          # small AM4 boards: its text wasn't followed
        out[main] = [Sensor("fan", "CPU Fan 1", 1)]
    for kind, text, registers, slope, offset in rows:
        name, visible = page[text]
        if not visible:                                             # read, but not on this board's page
            continue
        name, kind = re.sub(r" (Speed|Voltage|voltage|Temperature)$", "", name).strip(), KINDS[kind]
        if registers[0] >= x86.SECOND_CHIP:
            where, note = place_668x(kind, registers)
            factor, which = slope / 16, second                      # steps of 16 mV
        else:
            where, note = place_679x(kind, name, registers, selected, intel)
            factor, which = slope / 8, main                         # steps of 8 mV
        if kind == "temperature" and where is not None and slope:   # tenths of a degree. Older boards show it in another way, slope is 0 there
            if abs(slope / 10 - 1) > 0.02:
                note = f"the BIOS shows {slope / 10:g} times this"
            if offset:
                where, note = None, f"the BIOS adds {offset / 10:g} degrees, LibreHardwareMonitor can't"
        out.setdefault(which, []).append(Sensor(kind, name, where, factor if kind == "voltage" else None, note))
    return out


# ------------------------------------------------------------------ the same names in LibreHardwareMonitor's words
VOLTAGES = {
    "CPU Vcore": "Vcore", "VCore": "Vcore", "+ 12.00V": "+12V", "12V": "+12V", "+ 5.00V": "+5V", "5V": "+5V", "+ 3.30V": "+3.3V", "3.3V": "+3.3V",
    "DRAM": "DIMM", "Vmemory": "DIMM", "VDD_CPU": "CPU VDD", "VDDP": "CPU VDDP", "CPU VDDCR_SOC": "CPU SoC", "CPU_VDDCR_SOC": "CPU SoC",
    "VDDCR_SOC": "CPU SoC", "PREM_VDDCR_SOC": "CPU SoC (PREM_VDDCR_SOC)", "Vcore NB": "CPU SoC", "VDD_MISC": "VDD Misc", "+1.8V PROC": "CPU 1.8V",
    "+1.05V PROC": "CPU 1.05V", "+0.82V PCH": "Chipset 0.82V", "+1.05V PCH": "Chipset 1.05V", "+1.05V_PCH": "Chipset 1.05V",
    "+1.05V_PCH voltage": "Chipset 1.05V", "PCH": "Chipset 1.05V", "+1.05V_ALW": "+1.05V Standby", "+1.05V_RUN": "+1.05V",
    "VCCIN_AUX": "CPU Input Auxiliary", "VCCIN AUX": "CPU Input Auxiliary", "VCCSA": "CPU System Agent", "ATX+5VSB": "+5V Standby",
    "ATX5VSB": "+5V Standby", "VCCSFR": "CPU PLL", "CPU Vcore Input": "CPU Input", "VCCIO": "CPU I/O"}
FANS = {
    "AIO_PUMP Fan": "AIO Pump", "AIO_PUMP": "AIO Pump", "W_PUMP": "Water Pump", "SB_FAN1": "Chipset Fan", "SB FAN": "Chipset Fan",
    "MOS FAN 1": "MOS Fan", "MOS Fan 1": "MOS Fan", "VRM Fan 1": "VRM Fan", "CPU Fan 2(M.2 Fan)": "CPU Fan #2", "CPU_FAN": "CPU Fan",
    "MOS FAN": "MOS Fan"}
TEMPERATURES = {
    "M/B": "Motherboard", "SB": "Chipset", "T_SENSOR1": "T_Sensor #1", "T_SENSOR2": "T_Sensor #2", "T_SENSOR3": "T_Sensor #3", "VR": "VRM"}


def in_lhm(kind, name, names, chip):
    """What the sensor is called in LibreHardwareMonitor."""
    if kind == "voltage":
        return VOLTAGES.get(name, name)
    if kind == "temperature":
        return TEMPERATURES.get(name, name)
    if m := re.fullmatch(r"(Chassis|CPU) Fan (\d)", name):
        return f"{m[1]} Fan #{m[2]}"
    if m := re.fullmatch(r"(?:SYS_FAN|System Fan )(\d)", name):          # NZXT
        return f"System Fan #{m[1]}"
    if m := re.fullmatch(r"NZXT[_ ]8-PIN(\d)", name):
        return f"NZXT 8-Pin #{m[1]}"
    return FANS.get(name, name)


def plain(name):
    name = re.sub(r"^chassis #", "chassis fan #", re.sub(r"^(cpu fan) #1$", r"\1", name.lower()))
    return {"cpu core": "cpu", "cpu pump": "cpu fan #2", "cpu fan #2 / pump": "cpu fan #2"}.get(name, name)


def on_purpose(sensor, found, chip):
    if chip == "NCT5585D":
        return "LibreHardwareMonitor needs to know this chip by the board's name, these settings are not part of the pull request"
    return ""


def explained(kind, place, found, chip):
    """Entries that LibreHardwareMonitor has and the BIOS page doesn't."""
    if kind == "control":
        return "the page has no outputs. An output has the number of its fan input"
    return ""
