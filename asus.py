# SPDX-License-Identifier: MPL-2.0
"""ASUS: which sensor is on which input of the board's NCT679x, NCT6701D or IT86x5E.

The module 062a6204 (HWMSensorInterface) has 40 bytes per sensor: kind (1 temperature, 2 fan, 3 voltage; 2 bytes), number of a text (2),
the input (2), zero (2), voltage divider (two times 8, resistors to the supply and to ground), where the sensor is (4; 1 is the board's
sensor chip, see ELSEWHERE for the others), zero (4).
Setup has 29 bytes per sensor: kind (1), number of the same text (2), ... at 0x0B the number of the question that shows the sensor.
The question's own text is the sensor's name. Where a board has no such question, the name is the text just before.

The boards whose names come from program code instead of these tables are not read here (100 to 300 series and X299, about 100 boards)."""
import re
import struct

from bios import Sensor, texts

MAKER = "ASUS"
BRANCH = "asus-board-names"
SERVER = "https://dlcdnets.asus.com/pub/ASUS/mb/BIOS/"
PROVIDER, SETUP, FANS = "062a6204", "899407d7", "1bde79a3"
KINDS = {1: "temperature", 2: "fan", 3: "voltage"}
ELSEWHERE = {2: "on the embedded controller", 3: "on the embedded controller", 5: "in the DIMM", 6: "in the chipset", 7: "in the CPU", 9: "in the DIMM", 10: "in the DIMM"}
COOLER = 4                                                          # ROG RYUJIN on USB: in the table of 426 boards, but not a part of the board


def board_names(mods):
    """The name in the text that the BIOS shows at the start: ASUS PRIME H310M-A R2.0 ACPI BIOS Revision 2209."""
    return sorted({n.decode().strip() for m in mods for n in re.findall(rb"ASUS ([ -~]{3,60}?) ACPI BIOS Revision", m.body)})


def records(body):
    """The longest run of 40-byte sensor records."""
    best, at = [], 0
    while at < len(body) - 40:
        end = at
        while end + 40 <= len(body):
            kind, text = struct.unpack_from("<HH", body, end)
            reader, zero = struct.unpack_from("<II", body, end + 32)
            if kind not in KINDS or not 0x20 < text < 0x8000 or reader > 15 or zero or body[end + 6:end + 8] != b"\0\0":
                break
            end += 40
        if (end - at) // 40 > len(best):
            best = [body[i:i + 40] for i in range(at, end, 40)]
        at = end if end - at >= 240 else at + 4
    return best


def questions(setup, first):
    """{(kind, text): question} from Setup's 29-byte rows; first is the first sensor's (kind, text)."""
    best = {}
    for m in re.finditer(re.escape(struct.pack("<BH", *first)), setup):
        at, rows = m.start(), {}
        while at + 29 <= len(setup) and setup[at] in KINDS:
            rows[struct.unpack_from("<BH", setup, at)] = struct.unpack_from("<H", setup, at + 11)[0]
            at += 29
        if len(rows) > len(best):
            best = rows
    return best


def labels(setup, wanted, words):
    """{question: its texts} from the form entries: kind of entry, length, text, help, question."""
    found = {}
    for m in re.finditer(rb"[\x05\x07\x1c][\x0e-\x3f\x8e-\xbf]", setup[:-8]):
        text, help_text, question = struct.unpack_from("<HHH", setup, m.start() + 2)
        if question in wanted and text in words and help_text in words and words[text].strip():
            found.setdefault(question, set()).add((text == help_text, words[text].strip()))
    # chance matches in other data: a sensor's entry has the same text for name and help
    return {q: sorted(n for same, n in v if same == any(s for s, _ in v)) for q, v in found.items()}


def doubled(body):
    """The voltage inputs that this module doubles, because the chip halves them itself. Empty: the divider has the full factor."""
    for m in re.finditer(rb"A?[\xb8-\xbf](....)[@-O]?\x0f\xa3", body, re.S):                      # mov reg,inputs; bt inputs,input
        inputs = struct.unpack("<I", m[1])[0]
        if inputs & 0x18C == 0x18C and inputs < 1 << 17:
            return {i for i in range(17) if inputs >> i & 1}
    if m := re.search(rb"\x3c[\2\3]\x74.(?:\x3c.\x74.){4,}", body, re.S):                          # cmp al,3; je ...; cmp al,7; je ...
        return {2, *m[0][1::4]}
    if m := re.search(rb"\x80\xf9[\2\3]\x74.(?:\x80\xf9.\x74.){4,}", body, re.S):                  # the same with cl
        return {2, *m[0][2::5]}
    return set()


def outputs(mods):
    """The output of every fan header, CPU fan first: records of the module that controls the fans (header (4), bank of the output's registers (1))."""
    banks, best = {1: 0, 2: 1, 3: 2, 8: 3, 9: 4, 10: 5, 11: 6}, []
    for body in (m.body for m in mods if str(m.guid).startswith(FANS)):
        for m in re.finditer(rb"(?=\0\0\0\0\x02)", body[0x200:]):
            for step in range(8, 96, 4):
                found, at = [], m.start() + 0x200
                while at + 8 <= len(body):
                    header, bank = struct.unpack_from("<IB", body, at)
                    if header != len(found) or bank not in banks or banks[bank] in found:
                        break
                    found.append(banks[bank])
                    at += step
                if len(found) > len(best):
                    best = found
    return best if len(best) > 1 else []


# source of a temperature: its place in LibreHardwareMonitor's list, which depends on the chip
TEMPERATURES = {0x10: 2, 0x11: 1, 0x12: 3, 0x13: 4, 0x14: 5, 0x15: 6, 0x20: 2}
NCT6798D = {0x52: 0, 0x16: 8, 0x57: 13, 0x61: 10, 0x65: 24}
NCT6701D = {0x52: 26, 0x7C: 24}
ITE_FANS = {0x0D: 0, 0x0E: 1, 0x0F: 2, 0x80: 3, 0x82: 4, 0x93: 5}
SERIES_800 = re.compile(r"(?<![A-Z0-9])(X870|B850|B840|Z890|B860|H810|Q870|W880|CROSSHAIR 2006)")


def read(mods):
    """{chip: [Sensor]}; chip is "NCT679x", "NCT6701D" or "IT8665E". Empty if this is no BIOS of these boards."""
    providers = [m.body for m in mods if str(m.guid).startswith(PROVIDER) and len(m.body) < 400000]
    setups = [m.body for m in mods if str(m.guid).startswith(SETUP) or m.name == "Setup"]
    body = max(providers, key=lambda b: len(records(b)), default=b"")
    if not setups or len(rows := records(body)) < 6:
        return {}
    words, setup = max(((texts(s), s) for s in setups), key=lambda x: len(x[0]))
    rows = [(*struct.unpack_from("<HH", r), r[4], r[5], *struct.unpack_from("<QQI", r, 16)) for r in rows]
    asked = questions(setup, (rows[0][0], rows[0][1]))
    names = labels(setup, set(asked.values()), words)
    half = doubled(body)
    fans = [(a, b) for kind, _, a, b, *_, reader in rows if kind == 2 and reader == 1]
    ite = any(a in (0x0D, 0x0E, 0x0F) for a, _ in fans)
    number_first = ite or bool(fans) and fans[0][0] == fans[0][1] + 1             # older versions: the number first, fans with both register numbers
    new, w890 = bool(SERIES_800.search(board := " ".join(board_names(mods)))), "W890" in board
    chip = "IT8665E" if ite else "NCT6701D" if new else "NCT679x"
    out, headers = [], []
    for kind, text, a, b, top, bottom, reader in rows:
        name = " / ".join(names.get(asked.get((kind, text)), ())) or words.get(text - 1, "").strip()
        kind = KINDS[kind]
        code = a if number_first and (kind != "fan" or ite) else b
        factor = None
        if kind == "voltage":
            factor = (1 + top / bottom if bottom else 1) * (2 if code in half else 1)
        if reader != 1:
            if reader != COOLER:
                out.append(Sensor(kind, name, None, factor, ELSEWHERE.get(reader, "on another chip")))
            continue
        if kind == "voltage" and "SIO VIN" in name:
            continue                                                # the BIOS has no name for it either
        if kind == "fan":
            place = ITE_FANS.get(code) if ite else (code - 0x3A) // 2
            headers.append((name, place))
        elif ite:
            place = code - (0x20 if kind == "voltage" else 0x29)
            place = None if place == 15 else place                  # 2F: the chip's own 3.3 V
        elif kind == "voltage":
            place = code if code < 15 else None
        elif code in (0x52, 0x71) and w890:
            out.append(Sensor(kind, name, None, note="nobody has reported this board's chip yet, and the place depends on it"))
            continue
        elif code == 0x71:
            place = 21 if new else "peci"
        else:
            place = (NCT6701D if new else NCT6798D if half else {}).get(code, TEMPERATURES.get(code))
        out.append(Sensor(kind, name, place, factor, "" if place is not None else "LibreHardwareMonitor doesn't read this input"))
    controlled = [(n, p) for n, p in headers if "Optional" not in n]              # CPU_OPT follows the CPU fan's output
    order = [p for n, p in controlled if p == 1] + [p for n, p in controlled if p != 1]
    if not ite and outputs(mods) == order:
        out += [Sensor("control", n, p) for n, p in controlled]
    return {chip: out}


# ------------------------------------------------------------------ the same names in LibreHardwareMonitor's words
VOLTAGES = {
    "CPU Core": "Vcore", "VDDCR CPU": "Vcore", "CPU Core0": "Vcore #1", "CPU Core1": "Vcore #2", "12V": "+12V", "5V": "+5V", "3.3V": "+3.3V",
    "DRAM": "DIMM", "DRAM Voltage AB": "DIMM A/B", "DRAM Voltage CD": "DIMM C/D", "Memory Controller": "CPU Memory Controller",
    "CPU VDDIO / MC": "CPU VDDIO Memory", "CHIPSET Standby": "Chipset Standby", "CPU SOC": "CPU SoC", "CPU VSOC": "CPU SoC",
    "CPU System Agent/CPU VCCIO": "CPU System Agent / VCCIO", "CHIPSET1 1.0V": "Chipset #1 1.0V", "VDD_11_S3 / MC": "VDD 1.1V S3 / MC",
    "1.8V_RUN": "1.8V", "Vcore 1.8V IN": "CPU Input 1.8V", "VCCD HV0 1.14V IN / MC": "VCCD HV0", "VCCD HV1 1.14V IN / MC": "VCCD HV1"}
FAN_NAMES = {"AIO PUMP": "AIO Pump", "AIO_PUMP": "AIO Pump", "Water Pump+": "Water Pump", "W_PUMP+": "Water Pump"}
SUPPLIES = {"NCT679x": {0: "Vcore", 2: "AVSB", 3: "+3.3V", 7: "+3V Standby", 8: "CMOS Battery"}, "IT8665E": {7: "+3V Standby", 8: "CMOS Battery"}}
SUPPLIES["NCT6701D"] = SUPPLIES["NCT679x"]
BUILT_IN = {}
LABELS = {"NCT679x": "NCT6798D"}


def explained(kind, place, found, chip):
    """Entries that LibreHardwareMonitor has and the BIOS table doesn't."""
    if chip == "NCT6701D" and (kind, place, found.name) == ("temperature", 22, "CPU"):
        return "the same as 21, for older BIOS versions"
    if kind == "control":
        return "the BIOS doesn't say which output this is"
    return ""


ALSO = {"peci": (21, 22)}                                                   # its number, on boards that LibreHardwareMonitor had before
WORDS = {"vrm thermistor": "vrm", "vtt": "+3.3v", "cpu termination": "+3.3v", "3vcc": "+3.3v", "imc vdd": "memory controller", "cpu core": "cpu package", "pch": "chipset",
         "thermistor sensor": "t_sensor", "chassis fan 1": "chassis fan", "waterpump": "water pump", "peci 0": "cpu package", "system": "motherboard",
         "cpu calibrated": "cpu", "peci 0 calibrated": "cpu"}                # what owners called the same sensor


def plain(name):
    name = name.lower().replace("#", "")
    return WORDS.get(name, name)


def in_lhm(kind, name, names, chip):
    """What the sensor is called in LibreHardwareMonitor."""
    name = re.split(r" (?:Voltage|Speed) / (?:VF|BCLK|Conf|Pre-cursor|Post-cursor)", name)[0].strip()
    name = re.sub(r" (Speed|Voltage|Temperature)$", "", name).strip()
    if kind == "voltage":
        return VOLTAGES.get(name, name)
    if kind == "temperature":
        return {"MotherBoard": "Motherboard", "VRM Thermistor": "VRM"}.get(name, name)
    name = name.split(" / ")[-1].strip()
    if m := re.fullmatch(r"RAD(\dA) Fan", name):
        return f"Radiator Fan #{m[1]}"
    if m := re.fullmatch(r"(Chassis Fan|Radiator Fan|Front Fan|Rear Fan|Water Pump\+|W_PUMP\+)[ _](\d)", name):
        return ("Water Pump" if "ump" in m[1].lower() else m[1]) + f" #{m[2]}"
    return FAN_NAMES.get(name, name)
