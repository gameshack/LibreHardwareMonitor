# SPDX-License-Identifier: MPL-2.0
"""Follows a function of a BIOS module step by step, against a pretended sensor chip. The computer doesn't execute any of it.

Only what the sensor functions use is here: whole-number instructions, and in/out for the chip's ports. An unknown instruction raises Stop.
Needs capstone, which turns the bytes into instructions: python -m pip install capstone"""
import struct

try:
    import capstone
    from capstone import x86
except ImportError:
    capstone = None

MASK = (1 << 64) - 1
STACK = 0x20000000
REGISTERS = {name: (number, width) for width, names in (
    (64, "rax rbx rcx rdx rsi rdi rbp rsp r8 r9 r10 r11 r12 r13 r14 r15"),
    (32, "eax ebx ecx edx esi edi ebp esp r8d r9d r10d r11d r12d r13d r14d r15d"),
    (16, "ax bx cx dx si di bp sp r8w r9w r10w r11w r12w r13w r14w r15w"),
    (8, "al bl cl dl sil dil bpl spl r8b r9b r10b r11b r12b r13b r14b r15b")) for number, name in enumerate(names.split())}
HIGH = {"ah": 0, "bh": 1, "ch": 2, "dh": 3}
CONDITIONS = ("e", "ne", "b", "ae", "a", "be", "l", "ge", "g", "le", "s", "ns")
NOTHING = ("nop", "int3", "sti", "cli", "pushfq", "popfq", "cld", "pause", "lfence", "mfence")
SECOND_CHIP = 0x10000                                               # added to the register numbers of an NCT668x


class Stop(Exception):
    """This can't be followed."""


def signed(value, width):
    return value - (1 << width) if value >> width - 1 & 1 else value


def sections(body):
    """[(size in memory, address, size in the file, place in the file)] of a program."""
    pe = struct.unpack_from("<I", body, 60)[0]
    count, first = struct.unpack_from("<H", body, pe + 6)[0], pe + 24 + struct.unpack_from("<H", body, pe + 20)[0]
    return [struct.unpack_from("<4I", body, first + 40 * i + 8) for i in range(count)]


class Machine:
    """chip(register) gives the byte that the pretended chip has there. For an NCT679x the register is bank << 8 | index, for an NCT668x
    SECOND_CHIP | page << 8 | index. reads collects the registers the program asked for."""
    def __init__(self, body, chip):
        if not capstone:
            raise SystemExit("Following the code of this BIOS needs capstone: python -m pip install capstone")
        self.body, self.chip, self.sections = body, chip, sections(body)
        self.decoder = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
        self.decoder.detail = True
        self.known, self.clock, self.timer = {}, 0, 0
        self.reset()

    def reset(self):
        self.registers, self.memory, self.reads, self.ports, self.bank, self.compared = [0] * 16, {}, [], {}, 0, (0, 0, 64)
        self.registers[7] = STACK

    def place(self, address):
        """Where in the file an address is."""
        for _, start, size, at in self.sections:
            if start <= address < start + size:
                return at + address - start
        raise Stop("address")

    def instruction(self, address):
        if address not in self.known:
            at = self.place(address)
            self.known[address] = next(self.decoder.disasm(self.body[at:at + 16], address, 1), None)
        if self.known[address] is None:
            raise Stop("no instruction")
        return self.known[address]

    def register(self, name):
        if name in HIGH:
            return self.registers[HIGH[name]] >> 8 & 255
        if name not in REGISTERS:
            raise Stop(name)
        number, width = REGISTERS[name]
        return self.registers[number] & (1 << width) - 1

    def set_register(self, name, value):
        if name in HIGH:
            number = HIGH[name]
            self.registers[number] = self.registers[number] & ~0xFF00 | (value & 255) << 8
            return
        if name not in REGISTERS:
            raise Stop(name)
        number, width = REGISTERS[name]
        value &= (1 << width) - 1
        self.registers[number] = value if width >= 32 else self.registers[number] & ~((1 << width) - 1) & MASK | value

    def address(self, i, o):
        out = o.mem.disp
        if o.mem.base:
            out += i.address + i.size if i.reg_name(o.mem.base) == "rip" else self.register(i.reg_name(o.mem.base))
        if o.mem.index:
            out += self.register(i.reg_name(o.mem.index)) * o.mem.scale
        return out & MASK

    def load(self, address, size):
        if all(address + k in self.memory for k in range(size)):
            return sum(self.memory[address + k] << 8 * k for k in range(size))
        if address < 0x1000000:
            try:
                at = self.place(address)
                return int.from_bytes(self.body[at:at + size], "little")
            except Stop:
                pass
        return sum(self.memory.get(address + k, 0) << 8 * k for k in range(size))

    def store(self, address, value, size):
        for k in range(size):
            self.memory[address + k] = value >> 8 * k & 255

    def get(self, i, o):
        if o.type == x86.X86_OP_IMM:
            return o.imm & MASK
        return self.register(i.reg_name(o.reg)) if o.type == x86.X86_OP_REG else self.load(self.address(i, o), o.size)

    def put(self, i, o, value):
        if o.type == x86.X86_OP_REG:
            self.set_register(i.reg_name(o.reg), value)
        else:
            self.store(self.address(i, o), value, o.size)

    def holds(self, condition):
        """x86 condition from the last comparison, kept as (a, b, width)."""
        a, b, width = self.compared
        sa, sb = signed(a, width), signed(b, width)
        negative = signed(a - b & (1 << width) - 1, width) < 0
        return {"e": a == b, "ne": a != b, "b": a < b, "ae": a >= b, "a": a > b, "be": a <= b, "l": sa < sb, "ge": sa >= sb,
                "g": sa > sb, "le": sa <= sb, "s": negative, "ns": not negative}[condition]

    def call(self, address, argument, limit=3000):
        """Follows a function and the functions it calls until it returns."""
        self.reset()
        self.registers[2] = argument
        back = []
        for _ in range(limit):
            i = self.instruction(address)
            if i.mnemonic in ("ret", "repz ret"):
                if not back:
                    return
                address = back.pop()
            elif i.mnemonic == "call":
                back.append(address + i.size)
                address = self.get(i, i.operands[0])
                self.place(address)
            else:
                address = self.step(i)
        raise Stop("too long")

    def step(self, i):
        """One instruction other than call and ret. Returns the address of the next."""
        m, o, following = i.mnemonic, i.operands, i.address + i.size
        width = o[0].size * 8 if o else 64
        mask = (1 << width) - 1
        if m[0] == "j":
            if o[0].type != x86.X86_OP_IMM or m != "jmp" and m[1:] not in CONDITIONS:
                raise Stop(m)
            return o[0].imm if m == "jmp" or self.holds(m[1:]) else following
        if m in NOTHING:
            pass
        elif m == "rdtsc":                                          # the clock takes big steps, so waiting loops end at once
            self.clock += 1 << 44
            self.set_register("eax", self.clock)
            self.set_register("edx", self.clock >> 32)
        elif m == "push":
            self.registers[7] -= 8
            self.store(self.registers[7], self.get(i, o[0]), 8)
        elif m == "pop":
            self.put(i, o[0], self.load(self.registers[7], 8))
            self.registers[7] += 8
        elif m in ("mov", "movabs", "movzx"):
            self.put(i, o[0], self.get(i, o[1]))
        elif m in ("movsx", "movsxd"):
            self.put(i, o[0], signed(self.get(i, o[1]), o[1].size * 8))
        elif m == "lea":
            self.put(i, o[0], self.address(i, o[1]))
        elif m == "xchg":
            a, b = self.get(i, o[0]), self.get(i, o[1])
            self.put(i, o[0], b)
            self.put(i, o[1], a)
        elif m in ("add", "sub", "and", "or", "xor", "cmp", "test"):
            a, b = self.get(i, o[0]), self.get(i, o[1]) & mask
            result = {"add": a + b, "sub": a - b, "cmp": a - b, "and": a & b, "test": a & b, "or": a | b, "xor": a ^ b}[m] & mask
            self.compared = (a, b, width) if m in ("cmp", "sub") else (result, 0, width)
            if m not in ("cmp", "test"):
                self.put(i, o[0], result)
        elif m in ("inc", "dec", "neg", "not"):
            a = self.get(i, o[0])
            result = {"inc": a + 1, "dec": a - 1, "neg": -a, "not": ~a}[m] & mask
            self.put(i, o[0], result)
            self.compared = (result, 0, width)
        elif m in ("shl", "sal", "shr", "sar"):
            a, count = self.get(i, o[0]), (self.get(i, o[1]) if len(o) > 1 else 1) & 63
            result = (a << count if m in ("shl", "sal") else a >> count if m == "shr" else signed(a, width) >> count) & mask
            self.put(i, o[0], result)
            self.compared = (result, 0, width)
        elif m == "imul" and len(o) > 1:
            a, b = (signed(self.get(i, x), x.size * 8) for x in o[-2:])
            self.put(i, o[0], a * b)
        elif m in ("mul", "imul"):
            a, b = self.registers[0] & mask, self.get(i, o[0])
            self.wide(width, a * b if m == "mul" else signed(a, width) * signed(b, width))
        elif m in ("div", "idiv"):
            by = self.get(i, o[0])
            if not by:
                raise Stop("division by 0")
            low, high = {8: ("al", "ah"), 16: ("ax", "dx"), 32: ("eax", "edx"), 64: ("rax", "rdx")}[width]
            value = self.register("ax") if width == 8 else self.register(high) << width | self.register(low)
            self.set_register(low, value // by)
            self.set_register(high, value % by)
        elif m in ("cwd", "cdq", "cqo"):
            low, high, size = {"cwd": ("ax", "dx", 16), "cdq": ("eax", "edx", 32), "cqo": ("rax", "rdx", 64)}[m]
            self.set_register(high, -(self.register(low) >> size - 1 & 1))
        elif m == "cdqe":
            self.set_register("rax", signed(self.register("eax"), 32))
        elif m == "cwde":
            self.set_register("eax", signed(self.register("ax"), 16))
        elif m.startswith(("cmov", "set")):
            condition = m[4:] if m[0] == "c" else m[3:]
            if condition not in CONDITIONS:
                raise Stop(m)
            if m[0] == "s":
                self.put(i, o[0], int(self.holds(condition)))
            elif self.holds(condition):
                self.put(i, o[0], self.get(i, o[1]))
            elif width == 32:
                self.put(i, o[0], self.get(i, o[0]))                # also clears the upper half
        elif m == "bt":
            self.compared = (0, self.get(i, o[0]) >> self.get(i, o[1]) % width & 1, width)
        elif m in ("sbb", "adc"):
            a, b, carry = self.get(i, o[0]), self.get(i, o[1]) & mask, int(self.compared[0] < self.compared[1])
            result = (a - b - carry if m == "sbb" else a + b + carry) & mask
            self.put(i, o[0], result)
            self.compared = (a, b + carry, width) if m == "sbb" else (result, 0, width)
        elif m == "out":
            self.write_port(self.get(i, o[0]) & 0xFFFF, self.get(i, o[1]) & 255)
        elif m == "in":
            self.put(i, o[0], self.read_port(self.get(i, o[1]) & 0xFFFF))
        else:
            raise Stop(m)
        return following

    def wide(self, width, value):
        if width == 8:
            self.set_register("ax", value)
            return
        low, high = {16: ("ax", "dx"), 32: ("eax", "edx"), 64: ("rax", "rdx")}[width]
        self.set_register(low, value)
        self.set_register(high, value >> width)

    def write_port(self, port, value):
        """NCT668x: page to port A20, index to A21, data at A22. NCT679x: index to a port, data at the one after it, bank in index 4E."""
        if port in (0xA20, 0xA21):
            self.ports[port] = value
        elif port == 0xA22:
            pass
        elif port - 1 not in self.ports:
            self.ports[port] = value
        elif self.ports[port - 1] == 0x4E:
            self.bank = value

    def read_port(self, port):
        if 0xA20 <= port <= 0xA22:
            register = SECOND_CHIP | self.ports.get(0xA20, 0) << 8 | self.ports.get(0xA21, 0)
        elif port - 1 not in self.ports:                            # a timer: it has to move on, or waiting loops never end
            self.timer += 0x10001
            return self.timer & 0xFFFFFFFF
        elif self.ports[port - 1] == 0x4E:
            return self.bank
        else:
            register = (self.bank & 15) << 8 | self.ports[port - 1]
        self.reads.append(register)
        return self.chip(register)
