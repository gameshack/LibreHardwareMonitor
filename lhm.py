# SPDX-License-Identifier: MPL-2.0
"""What LibreHardwareMonitor shows for a board, read from its source code.

Identification.cs turns the board's name into a Model. SuperIOHardware.cs has a switch over the chip, inside it one over the maker and one over
the model, with lines like v.Add(new Voltage("+12V", 0)). This file walks through these switches the way the program does."""
import collections
import re

Shown = collections.namedtuple("Shown", "name factor hidden")               # one sensor in LibreHardwareMonitor
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\n]*|/\*.*?\*/|[{}();:]|[^"{}();:/]+|/', re.S)


class Reader:
    """The statements of a piece of C#: ("do", text), ("switch", on, [(labels, statements)]), ("if", condition, then, otherwise), ("for", head, statements)."""
    def __init__(self, text):
        self.tokens = [t for t in TOKEN.findall(text) if not t.startswith(("//", "/*")) and t.strip()]
        self.at = 0

    def peek(self):
        return self.tokens[self.at].strip() if self.at < len(self.tokens) else ""

    def until(self, stops):
        """The text up to one of the stops outside of brackets; the stop is taken too."""
        out, depth = [], 0
        while self.at < len(self.tokens):
            t = self.tokens[self.at]
            self.at += 1
            if depth == 0 and t in stops:
                return " ".join("".join(out).split())
            depth += t in ("(", "{")
            depth -= t in (")", "}")
            out.append(t)
        return " ".join("".join(out).split())

    def bracket(self):
        self.until("(")
        return self.until(")")

    def block(self):
        if self.peek() == "{":
            self.at += 1
            out = []
            while self.peek() != "}" and self.at < len(self.tokens):
                out.append(self.statement())
            self.at += 1
            return out
        return [self.statement()]

    def statement(self):
        word = re.match(r"\w*", self.peek())[0]
        if self.peek() == "{":
            return ("if", "true", self.block(), [])
        if word == "switch" and self.peek() == "switch":
            on, sections, labels = self.bracket(), [], []
            self.until("{")
            while self.peek() != "}":
                if re.match(r"(case|default)\b", self.peek()):
                    label = self.until(":")
                    if sections and not sections[-1][1]:
                        sections[-1][0].append(label)
                    else:
                        sections.append(([label], []))
                else:
                    sections[-1][1].append(self.statement())
            self.at += 1
            return ("switch", on, sections)
        if word in ("if", "for", "foreach", "while") and self.peek() == word:
            head, then, otherwise = self.bracket(), self.block(), []
            if self.peek() == "else" or self.peek().startswith("else "):
                self.tokens[self.at] = self.tokens[self.at].strip()[4:]
                if not self.tokens[self.at].strip():
                    self.at += 1
                otherwise = self.block()
            return (word, head, then, otherwise)
        return ("do", self.until(";"))


def arguments(text):
    """Splits "a, f(b, c), d" at the outer commas."""
    out, depth, quoted = [""], 0, False
    for c in text:
        quoted ^= c == '"'
        depth += not quoted and c in "([{"
        depth -= not quoted and c in ")]}"
        if c == "," and not depth and not quoted:
            out.append("")
        else:
            out[-1] += c
    return [x.strip() for x in out]


class Settings:
    """settings(chip, maker, model) gives {(kind, input): Shown}. An input that depends on the chip is a word: pch, peci, TSENSOR, SMBUSMASTER0."""
    ADD = re.compile(r"[vtfc]\.Add\(new (Voltage|Temperature|Fan|Control)\((.*)\)\)$", re.S)
    PLACES = {"GetNuvotonPchIndex(superIO)": "pch", "GetNuvotonPeciIndex(superIO)": "peci"}
    SOURCES = {"PECI0": 0, "CPUTIN": 1, "SYSTIN": 2, "AUXTIN0": 3, "AUXTIN1": 4, "AUXTIN2": 5, "AUXTIN3": 6}          # the same on all chips but one

    def __init__(self, source):
        self.methods = {}
        for m in re.finditer(r"private static (?:void|bool) ((?:Try)?Get\w+)\s*\((?:[^()]|\([^()]*\))*\)\s*(?=\{)", source):
            reader = Reader(source[m.end():self.end_of(source, m.end())])
            self.methods[m[1]] = reader.block()

    @staticmethod
    def end_of(source, at):
        end = source.find("\n    }", at)
        return end + 6 if end > 0 else len(source)

    def __call__(self, chip, maker, model):
        self.now = {"superIO.Chip": "Chip." + chip, "manufacturer": "Manufacturer." + maker, "model": "Model." + model}
        self.names, self.out = {}, {}
        self.run(self.methods["GetBoardSpecificConfiguration"], {})
        return self.out

    def true(self, condition):
        """Conditions on chip, maker and model: x == A, x != A, x is A or B, x is not (A or B), a method of its own that tries to find the board, and
        several of these with &&. Anything else counts as false."""
        if condition == "true":
            return True
        if " && " in condition:
            return all(self.true(part) for part in condition.split(" && "))
        if (m := re.match(r"(TryGet\w+)\(", condition)) and m[1] in self.methods:
            self.answer = ""
            self.run(self.methods[m[1]], {})
            return self.answer == "return true"
        m = re.fullmatch(r"(superIO\.Chip|manufacturer|model) (==|!=|is not|is) \(?([\w. ]+?)\)?", condition)
        if not m:
            return False
        return (self.now[m[1]] in m[3].split(" or ")) == (m[2] in ("==", "is"))

    def fits(self, label, value):
        if label == "default":
            return True
        value_of, _, when = label[5:].partition(" when ")
        return value in value_of.split(" or ") and (not when or self.true(when))

    def run(self, statements, local):
        """"break" or "return" when one of these ended the statements."""
        for s in statements:
            if s[0] == "do":
                if s[1].split(" ")[0] in ("break", "return"):
                    self.answer = s[1]
                    return s[1].split(" ")[0]
                self.do(s[1], local)
            elif s[0] == "switch":
                value = str(local[s[1]]) if s[1] in local else self.now.get(s[1])
                for labels, inside in sorted(s[2], key=lambda x: "default" in x[0]):
                    if any(self.fits(label, value) for label in labels):
                        if self.run(inside, local) == "return":
                            return "return"
                        break
            elif s[0] == "if":
                if ended := self.run(s[2] if self.true(s[1]) else s[3], local):
                    return ended
            elif s[0] == "for" and (m := re.match(r"int i = (\d+); i < (\w+(?:\.\w+)*)\.Length", s[1])):
                count = len(self.names.get(m[2], ())) if m[2] in self.names else 16
                for i in range(int(m[1]), count):
                    self.run(s[2], {**local, "i": i})
        return ""

    def do(self, text, local):
        if m := re.match(r"(string\[\] \w+ = )model switch \{(.*)\}$", text, re.S):      # one list or another, depending on the board
            for boards, names in re.findall(r"([\w. ]+?) => (\[[^\]]*\])", m[2]):
                if boards.strip() == "_" or self.now["model"] in boards.strip().split(" or "):
                    text = m[1] + names
                    break
        if m := re.match(r"string (\w+) = model switch \{(.*)\}$", text, re.S):                    # one name or another, depending on the board
            for boards, name in re.findall(r'([\w. ]+?) => "([^"]*)"', m[2]):
                if boards.strip() == "_" or self.now["model"] in boards.strip().split(" or "):
                    self.names[m[1]] = name
                    break
        elif m := re.match(r"(?:string\[\] )?(\w+) = (?:new\[\] |new string\[\] )?[\[{](.*)[\]}]$", text, re.S):
            self.names[m[1]] = [x.strip('"') if x != "null" else None for x in arguments(m[2]) if x]
        elif m := self.ADD.match(text):
            name, place, *rest = arguments(m[2])
            if (x := re.fullmatch(r"(\w+)\[i\]", name)) and "i" in local:
                name = self.names[x[1]][local["i"]]
            elif (x := re.fullmatch(r'"([^"]*)" \+ \(i \+ (\d+)\)', name)) and "i" in local:
                name = x[1] + str(local["i"] + int(x[2]))
            elif (x := re.fullmatch(r"(\w+)\[(\d+)\]", name)) and x[1] in self.names:
                name = self.names[x[1]][int(x[2])]
            elif isinstance(self.names.get(name), str):
                name = self.names[name]
            else:
                name = name.strip('"')
            place = self.PLACES.get(place, local.get(place, place))
            rest = [re.sub(r"^[a-z]+: ", "", x) for x in rest]                    # ri: 4 is the same as 4
            numbers = [float(x.rstrip("fF")) for x in rest if re.fullmatch(r"-?[\d.]+[fF]?", x)]
            factor = 1 + numbers[0] / numbers[1] if len(numbers) > 1 and numbers[1] else 1.0
            if name is not None:
                self.out[m[1].lower(), int(place) if str(place).isdigit() else place] = Shown(name, factor, "true" in rest)
        elif m := re.match(r'AddNuvotonTemperature\(superIO, t, "([^"]+)", NuvotonTemperature\.(\w+)\)$', text):
            self.out["temperature", self.SOURCES.get(m[2], m[2])] = Shown(m[1], 1.0, False)
        elif (m := re.match(r"(Get\w+)\(", text)) and m[1] in self.methods:
            self.run(self.methods[m[1]], {})


def models(identification):
    """{board name in lower case: Model}; a name that ends in * stands for all names that start like this."""
    out, waiting = {}, []
    for line in identification.split("\n"):
        if m := re.search(r'name\.(Equals|StartsWith)\("([^"]+)"', line):
            waiting.append(m[2].lower() + "*" * (m[1] == "StartsWith"))
        elif m := re.search(r"return Model\.(\w+);", line):
            for name in waiting:
                out.setdefault(name, m[1])
            waiting = []
    return out


def model_of(names, known):
    """The Model of the first name that LibreHardwareMonitor knows, or None."""
    for name in (n.lower() for n in names):
        if name in known:
            return known[name]
        for start, model in known.items():
            if start.endswith("*") and name.startswith(start[:-1]):
                return model
    return None
